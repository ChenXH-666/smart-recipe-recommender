"""AI 助手

安全设计：
  - 创建会话后立即校验 conv.id 是否生成成功
  - get_db 使用请求生命周期（FastAPI 0.136.3 在流结束后关闭），回复保存使用独立事务
  - 生成器内部捕获所有异常，避免 SSE 中断导致前端无 [DONE] 标记
  - AI 回复保存失败不阻断响应（已发送给客户端的内容无法回滚）
  - /chat 按客户端 IP 限流（20次/分钟）：每轮对话消耗 Embedding/Rerank/LLM
    三类外部 API 额度，防止恶意刷接口造成成本失控
"""

import json
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.database import get_db, SessionLocal
from app.models import AiConversation, AiMessage
from app.schemas.ai import AiChatRequest, RewindEditRequest
from app.schemas.common import SuccessResponse
from app.core.deps import get_current_user
from app.core.rate_limit import rate_limit
from app.services.ai_service import (
    chat_stream, load_memory_from_db, clear_memory, has_memory, AI_ERROR_MSG,
)
from app.utils.recipe_diet import get_restriction_set

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/chat", dependencies=[Depends(rate_limit(20, 60, "ai_chat"))])
async def ai_chat(
    data: AiChatRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """流式 AI 对话（SSE）

    安全：
      - 创建会话后立即校验 conv.id，避免后续操作使用 None
      - 生成器内部异常捕获，确保 SSE 始终以 [DONE] 结束
      - 按客户端 IP 限流（20次/分钟）：每轮对话都会消耗 Embedding/Rerank/LLM
        三类外部 API 额度，需防止恶意刷接口造成成本失控
    """
    # 创建或获取会话
    conversation_id = data.conversation_id
    if conversation_id:
        conv = db.query(AiConversation).filter(
            AiConversation.id == conversation_id,
            AiConversation.user_id == current_user.id,
        ).first()
        if not conv:
            raise HTTPException(status_code=404, detail="会话不存在")
    else:
        # 创建新会话
        title = data.message[:50] + ("..." if len(data.message) > 50 else "")
        conv = AiConversation(
            user_id=current_user.id,
            title=title,
        )
        db.add(conv)
        db.commit()
        db.refresh(conv)
        # 防御：检查 conv.id 是否成功生成
        if not conv.id:
            db.rollback()
            raise HTTPException(status_code=500, detail="会话创建失败")
        conversation_id = conv.id

    # 从数据库加载历史消息到内存 —— 仅缓存未命中时执行。
    # 命中即跳过：内存与 DB 由同一链路同步维护（本轮用户消息在下方先写 DB、
    # AI 回复流结束后同时写 DB 与 memory；rewind_edit/删除会话显式清缓存；
    # LRU 淘汰后键消失，自然回到 miss 路径），跳过可省去每轮对话一次
    # 全量历史查询 + memory 重建（长会话时逐轮开销线性增长）。
    if not has_memory(conversation_id):
        messages = db.query(AiMessage).filter(
            AiMessage.conversation_id == conversation_id
        ).order_by(AiMessage.created_at.asc(), AiMessage.id.asc()).all()
        load_memory_from_db(conversation_id, messages)

    # 保存用户消息（在返回响应前完成，此时 session 仍有效）
    user_msg = AiMessage(
        conversation_id=conversation_id,
        role="user",
        content=data.message,
    )
    db.add(user_msg)
    # 同步刷新会话 updated_at：会话列表按此字段倒序，
    # 插入 AiMessage 不会触发 AiConversation 的行更新（onupdate 不生效），
    # 不显式赋值则排序恒等于创建时间
    conv.updated_at = datetime.now()
    db.commit()

    # get_db 在整个流期间有效；独立 session 仅用于隔离回复保存事务
    # 忌口过滤：将当前用户忌口标签传入，供 RAG 候选剔除触忌口的菜谱
    restriction_set = get_restriction_set(current_user)

    async def event_stream():
        full_response = ""
        llm_failed = False
        try:
            async for event in chat_stream(
                data.message,
                conversation_id,
                db=db,
                restriction_set=restriction_set,
            ):
                # 阶段状态：单独作为结构化事件下发，不进入回答正文
                if isinstance(event, dict) and event.get("type") == "stage":
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                    continue
                # 兼容纯文本 chunk（测试桩/旧实现）与结构化 chunk 两种形式
                chunk = event.get("text", "") if isinstance(event, dict) else event
                full_response += chunk
                # SSE 格式：对内容做 JSON 编码防止换行破坏协议
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
        except Exception as e:
            logger.exception(f"AI 流式对话失败: {e}")
            llm_failed = True
            yield f"data: {json.dumps(AI_ERROR_MSG, ensure_ascii=False)}\n\n"

        # 失败提示不落库：错误提示若写入消息表，缓存 miss 重建 memory 时
        # 会重新进入对话上下文污染语义（前端已实时展示该提示，无需持久化）
        # LLM 流中途失败：ai_service 会先流出部分正文、再以 AI_ERROR_MSG 收尾。
        # 剥掉错误尾缀后仅把真实生成的正文落库（与 memory 中保留的内容一致）；
        # 一字未出则整体跳过
        if full_response.endswith(AI_ERROR_MSG):
            full_response = full_response[:-len(AI_ERROR_MSG)]
            if not full_response.strip():
                llm_failed = True

        # 使用独立 session 保存 AI 回复（保存失败不影响已发送给客户端的响应）
        if not llm_failed:
            if not full_response.strip():
                full_response = "（AI 未返回有效内容）"
            sse_db = None
            try:
                sse_db = SessionLocal()
                ai_msg = AiMessage(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=full_response,
                )
                sse_db.add(ai_msg)
                # 独立 session 中同样需显式刷新会话 updated_at（见上方注释）
                sse_db.execute(
                    update(AiConversation)
                    .where(AiConversation.id == conversation_id)
                    .values(updated_at=datetime.now())
                )
                sse_db.commit()
            except Exception:
                logger.exception("保存 AI 回复失败，会话 %s", conversation_id)
                clear_memory(conversation_id)
                if sse_db is not None:
                    try:
                        sse_db.rollback()
                    except Exception:
                        logger.exception("回滚 AI 回复失败，会话 %s", conversation_id)
                yield f"data: {json.dumps('回答已生成，但保存失败，请稍后重试。', ensure_ascii=False)}\n\n"
            finally:
                if sse_db is not None:
                    try:
                        sse_db.close()
                    except Exception:
                        logger.exception("关闭 AI 回复会话失败，会话 %s", conversation_id)

        yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Conversation-Id": str(conversation_id),
        },
    )


@router.post("/conversations/{conv_id}/rewind-edit")
def rewind_edit(
    conv_id: int,
    data: RewindEditRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """重答编辑：编辑指定用户消息，删除其后所有消息，并重建该会话的上下文。

    这是"任意位置重新作答"（方案 B，不保留旧分支）：
      - 只允许编辑 user 消息；
      - 保留该条之前的所有消息，删除该条及其后的所有消息；
      - 重建内存上下文到被编辑消息之前，供前端随后重新发送并生成新回答。
    数据库无需新增分支字段，旧后续消息被物理删除，维护成本低。
    """
    conv = db.query(AiConversation).filter(
        AiConversation.id == conv_id,
        AiConversation.user_id == current_user.id,
    ).first()
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")

    msgs = db.query(AiMessage).filter(
        AiMessage.conversation_id == conv_id
    ).order_by(AiMessage.created_at.asc(), AiMessage.id.asc()).all()

    target = next((m for m in msgs if m.id == data.message_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="消息不存在")
    if target.role != "user":
        raise HTTPException(status_code=400, detail="只能编辑用户消息")

    idx = msgs.index(target)

    # 删除该条及其后的所有消息（旧后续不保留）
    # 用批量 Query.delete（synchronize_session=False），比逐对象 db.delete 更可靠地落库
    ids_to_delete = [m.id for m in msgs[idx:]]
    if ids_to_delete:
        db.query(AiMessage).filter(
            AiMessage.id.in_(ids_to_delete)
        ).delete(synchronize_session=False)
    conv.updated_at = datetime.now()
    db.commit()

    # 重建内存上下文到被编辑消息之前
    clear_memory(conv_id)
    kept = msgs[:idx]
    load_memory_from_db(conv_id, kept)

    return {
        "conversation_id": conv_id,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in kept
        ],
    }


@router.delete("/conversations/{conv_id}", response_model=SuccessResponse)
def delete_conversation(
    conv_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """删除对话会话"""
    conv = db.query(AiConversation).filter(
        AiConversation.id == conv_id,
        AiConversation.user_id == current_user.id,
    ).first()
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")

    clear_memory(conv_id)
    db.delete(conv)
    db.commit()
    return SuccessResponse(message="删除成功")
