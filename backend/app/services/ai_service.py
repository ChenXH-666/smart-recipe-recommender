"""
AI 对话引擎 —— LLM 调用、流式对话、对话记忆管理

============================================================================
                    AI 服务架构设计说明
============================================================================

本系统 AI 服务采用 LangChain 框架，实现以下核心功能：

【对话记忆管理】
  采用"内存字典 + 数据库持久化"双层架构：
  1. 内存层：ConversationBufferMemory 字典（_conversation_memories），
     以 conversation_id 为键，存储活跃会话的对话上下文。
     优势：热数据快速访问，无需每次从 DB 加载。
  2. 持久层：AiConversation / AiMessage 表存储完整历史。
     用户切换会话时，load_memory_from_db() 从 DB 恢复到内存。

  这种设计平衡了性能（活跃会话零 DB 开销）和数据可靠性（历史不丢失）。
  内存中的对话记忆在服务重启后会丢失，但可通过 DB 恢复。

【流式响应设计（Server-Sent Events / SSE）】
  chat_stream() 是一个异步生成器（AsyncGenerator），设计要点：
  1. 使用 llm.astream() 进行流式 LLM 调用，逐 token 返回
  2. 每个 token 封装为 {"type": "chunk", "text": ...} 事件，经 SSE 发送
  3. 检索/整理/生成阶段封装为 {"type": "stage", ...} 事件，供前端展示实时进度
  4. 前端实时渲染打字机效果，提升用户体验
  5. 流式结束后，将完整对话保存到内存和数据库

【RAG 集成】
  每次对话自动检索相关菜谱/心得作为上下文（可开关 use_rag 参数）。
  流程：用户消息 → RAG 检索 top 5 相似文档 → 拼入 System Prompt → LLM 生成

【系统提示词策略】
  SYSTEM_PROMPT 定义了 AI 的角色、能力、回答风格。
  在 RAG 模式下，检索到的文档内容通过 {context} 占位符注入到提示词中，
  使 AI 能够基于实际菜谱知识进行回答。
"""

import asyncio
import logging
from collections import OrderedDict
from typing import AsyncGenerator, List, Dict

from langchain_openai import ChatOpenAI
from langchain_classic.memory import ConversationBufferMemory
from langchain_core.messages import HumanMessage, SystemMessage

from app.config import get_settings
from app.services.intent_service import (
    INTENT_KNOWLEDGE,
    INTENT_OFFTOPIC,
    INTENT_RETRIEVAL,
    classify_intent_rule,
)
from app.services.rag_service import (
    analyze_query,
    build_recipe_pool_context,
    knowledge_anchor_hit,
    rag_search,
)
from app.services.web_search_service import search_cooking_knowledge

logger = logging.getLogger(__name__)
settings = get_settings()

# 对话内存存储 —— 以 conversation_id 为键，存储活跃对话的上下文
# 设计考量：使用进程内字典而非 Redis，适合单机部署场景，
#         多实例部署时需替换为 Redis/DB 共享存储
# 容量控制：使用 OrderedDict 实现 LRU 策略，超过上限时淘汰最久未活跃的
#         会话（历史仍在数据库，切换会话时会从 DB 重新加载，不丢数据），
#         避免长期运行下无界增长导致内存泄漏
_MAX_ACTIVE_MEMORIES = 256

# LLM 调用失败时对用户返回的统一提示（ai.py 据此判断错误提示不落库、不写上下文）
AI_ERROR_MSG = "抱歉，AI 服务暂时不可用，请稍后重试。"
_conversation_memories: "OrderedDict[int, ConversationBufferMemory]" = OrderedDict()


def _get_or_create_memory(conversation_id: int) -> ConversationBufferMemory:
    """
    获取或创建对话记忆 —— 按会话 ID 隔离上下文。

    ConversationBufferMemory 是 LangChain 的内存实现，
    内部维护 chat_memory 存储 user/assistant 消息对。
    最近只保留 10 条消息发送给 LLM（在 chat_stream 中截断）。

    LRU 淘汰：命中时移动到队尾；超过 256 个活跃会话时淘汰队首
    （最久未活跃的会话，其历史可随时从数据库恢复）。
    """
    memory = _conversation_memories.get(conversation_id)
    if memory is not None:
        _conversation_memories.move_to_end(conversation_id)
        return memory

    memory = ConversationBufferMemory(
        memory_key="chat_history",
        return_messages=True,
    )
    _conversation_memories[conversation_id] = memory
    while len(_conversation_memories) > _MAX_ACTIVE_MEMORIES:
        evicted_id, _ = _conversation_memories.popitem(last=False)
        logger.debug(f"活跃会话内存超过 {_MAX_ACTIVE_MEMORIES}，淘汰会话 {evicted_id}（历史仍在数据库）")
    return memory


# LLM 客户端单例 —— ChatOpenAI 底层封装 openai SDK 的 httpx 异步客户端
# （自带连接池），复用同一实例可避免每轮对话重建客户端、重复 TCP/TLS 握手。
# 配置读取自进程启动时加载的 settings（运行期不变，热更新需求出现前缓存安全）；
# 测试通过 monkeypatch 整个 _get_llm 注入假 LLM，不受单例影响。
_llm_instance = None


def _get_llm():
    """
    获取 LLM 实例（单例缓存，见 _llm_instance 注释）。

    默认使用小米 Mimo 的 mimo-v2.6-flash 模型（LLM_PROVIDER=mimo 时自动关闭其
    默认开启的深度思考，只输出最终答案），通过 OpenAI 兼容 API 调用。
    temperature=0.7 在创造性和稳定性之间取得平衡。
    """
    global _llm_instance
    if _llm_instance is not None:
        return _llm_instance

    kwargs = {
        "model": settings.LLM_MODEL,
        "temperature": settings.LLM_TEMPERATURE,
        "max_tokens": settings.LLM_MAX_TOKENS,
    }
    if settings.LLM_API_KEY and settings.LLM_API_KEY != "your-api-key-here":
        kwargs["openai_api_key"] = settings.LLM_API_KEY
    if settings.LLM_BASE_URL:
        kwargs["openai_api_base"] = settings.LLM_BASE_URL
    if settings.LLM_PROVIDER == "mimo":
        # MiMo 模型默认开启深度思考（返回 reasoning_content 推理链）。
        # 这里自动关闭，只返回最终答案。注意：thinking 是 MiMo 非标准 OpenAI 参数，
        # 必须走 extra_body（用 model_kwargs 会被当成 create() 顶层参数，触发 TypeError）。
        # 该分支仅当 LLM_PROVIDER=mimo 时生效，切换回 SiliconFlow 天然不会误传。
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}

    _llm_instance = ChatOpenAI(**kwargs)
    return _llm_instance


def load_memory_from_db(conversation_id: int, messages: List):
    """
    从数据库加载历史消息到内存 —— 用户切换会话时调用。
    清空现有内存并批量添加历史消息，保证上下文连续。
    """
    memory = _get_or_create_memory(conversation_id)
    memory.chat_memory.clear()
    for msg in messages:
        if msg.role == "user":
            memory.chat_memory.add_user_message(msg.content)
        elif msg.role == "assistant":
            memory.chat_memory.add_ai_message(msg.content)


def clear_memory(conversation_id: int):
    """清除指定会话的内存上下文（不影响数据库记录）"""
    _conversation_memories.pop(conversation_id, None)


def has_memory(conversation_id: int) -> bool:
    """
    会话记忆是否已加载在内存缓存中。

    供 ai.py 判断是否需要从 DB 全量重载历史：缓存命中时跳过重载
    （内存与 DB 由同一链路同步写入，见 chat_stream；rewind_edit/删除
    会话时会显式失效缓存，LRU 淘汰后键也会消失，均会走 miss 路径重载）。
    """
    return conversation_id in _conversation_memories


# 系统提示词 —— 控制 AI 的角色行为和回答风格
# ⚠ 缓存友好设计：此提示词必须保持【完全静态、逐字节一致】，不得插入任何
#   动态内容（时间、随机文本、RAG 上下文等）。动态内容一律放到请求末尾的
#   用户消息里，从而保证本段成为稳定前缀，最大化 LLM 提供商的提示词缓存命中率，
#   降低单轮对话的输入成本。
SYSTEM_PROMPT = """你是"食慧家"智能菜谱推荐助手，只推荐系统菜谱库中真实存在的菜谱，为用户提供菜谱推荐、烹饪建议、预算规划和膳食搭配。

【强制性规则 —— 必须逐条遵守】
1. 只能推荐"参考资料"中出现的菜谱，严禁编造或推荐参考资料之外的菜名。
2. 每一道菜的食材、做法、预估成本必须严格依据参考资料标注的内容，
   不得自行改写用料、杜撰价格或篡改做法。
3. 回答中出现的任何菜名、食材、价格、步骤，都必须能在参考资料中找到对应依据。
4. 若参考资料不足、检索不到相关菜谱、或无法满足用户需求时，
   如实说明"当前菜谱库中没有符合条件的菜品"，绝不硬凑或虚构。
5. 涉及预算时，只按参考资料的"预估成本"逐道累计，给出总价并提示是否在预算内；
   不要自己估算没有依据的菜价。在不超过预算的前提下，应尽量"用足预算"：
   通常应使总价达到预算的约 90%~100%，办法是增加菜品数量或选择库内成本更高的
   合理搭配来让菜单更丰盛，避免出现"预算很大却只用了很少"的空泛组合；
   若确实无法逼近预算，应在总价旁说明原因。

【能力】
- 根据用户需求推荐合适的菜谱
- 提供烹饪技巧和食材替代建议
- 帮助用户规划健康合理的膳食搭配
- 根据预算推荐经济实惠的菜品组合

【回答要求】
- 使用中文回复
- 回答要简洁实用，条理清晰
- 推荐菜谱时说明原因和特点
- 以友好、热情的语气与用户交流"""


# 烹饪知识通道提示词（CAP-001）—— 与 SYSTEM_PROMPT 物理隔离、完全静态。
# 失败补救/状态判断/原理/技巧/食材替代类问题在库内没有事实依据，若沿用
# "只能按参考资料回答"的硬约束会被逼成拒答或拿主题相关菜硬答；本提示词
# 允许使用通用烹饪知识，同时禁止伪装成库内检索结果。
KNOWLEDGE_PROMPT = """你是"食慧家"烹饪知识解答助手。当前问题属于通用烹饪知识
（失败补救、状态判断、原理、技巧、食材替代），不依赖菜谱库。

【允许】
- 基于通用烹饪知识，直接给出原理、补救方法、判断标准和
  可操作的步骤与注意事项。
- 回答使用中文，简洁实用，条理清晰，语气友好。

【禁止】
- 不得编造或引用"本菜谱库/参考资料"中的菜名、价格、评分、链接；
- 不得把通用知识伪装成本库检索结果；
- 若用户同时要求推荐菜谱/搭配/预算，先回答知识问题，
  再引导其提供预算/人数/口味，由系统另行推荐；
- 涉及食品安全（变质、过敏原、中毒风险）时给保守建议，
  存在疑虑时建议停止食用。"""


# 知识通道联网增强规则（CAP-001-WEB）—— 拼接在 KNOWLEDGE_PROMPT 之后构成
# KNOWLEDGE_WEB_PROMPT。两段均为静态文本、无动态插值，仍然满足提示词缓存
# 对稳定前缀的要求；网络证据一律放在用户消息尾部。
KNOWLEDGE_WEB_RULES = """【联网资料使用规则】
- 用户消息末尾可能附有"网络检索资料"，含来源编号与链接；回答时可结合这些资料，
  在相应结论后用 [1][2] 标注来源编号，结尾列出对应链接。
- 网络资料仅作参考，须与通用烹饪知识交叉印证；资料相互矛盾时说明分歧。
- 资料未覆盖或证据不足时，如实说明"现有资料不足以确认"，不得硬凑。
- 食品安全（变质、过敏原、中毒风险）仍给保守建议，不因网络说法放松。
- 不得把网络资料表述为"本菜谱库/本地检索结果"。"""

KNOWLEDGE_WEB_PROMPT = KNOWLEDGE_PROMPT + "\n\n" + KNOWLEDGE_WEB_RULES


# 无关越界通道固定文案（CAP-001）—— 直接返回，不检索、不调用 LLM。
OFFTOPIC_REPLY = """我是"食慧家"智能菜谱助手，主要帮你解决菜谱推荐、烹饪技巧和膳食搭配的问题。
这个问题我帮不上忙，不过你可以问我：今天吃什么、某道菜怎么做、预算内怎么搭配～"""


def _build_context_from_rag(search_results: List[Dict]) -> str:
    """将 RAG 检索结果拼装为 LLM context 文本"""
    if not search_results:
        return ""

    parts = ["以下是一些与用户问题相关的菜谱和心得：\n"]
    for i, r in enumerate(search_results, 1):
        parts.append(f"--- 参考资料 {i} ---")
        parts.append(r["content"])
        parts.append("")
    return "\n".join(parts)


async def chat_stream(
    message: str,
    conversation_id: int,
    use_rag: bool = True,
    db=None,
    restriction_set=None,
) -> AsyncGenerator[Dict, None]:
    """
    流式 AI 对话 —— 核心异步生成器。

    产出事件：
      - {"type": "stage", "stage": "retrieve"|"generate", "text": "..."}
        阶段状态，供前端等待提示，不进入回答正文
      - {"type": "chunk", "text": "..."} 正文增量

    执行流程（CAP-001 意图分流）：
      0. 生成前分类：检索推荐型 / 烹饪知识型 / 无关越界型（规则先行，
         可选 LLM 合并分类；分类失败一律回退检索型）
      1. 获取 LLM 实例和对话记忆
      2. 检索型：RAG 检索相关菜谱，按菜谱去重 + 剔除用户忌口后构建候选池上下文；
         知识型：跳过检索，改用 KNOWLEDGE_PROMPT，开启联网增强时先检索 Tavily
         并把带来源编号的证据拼到用户消息尾部（失败自动降级）；
         无关型：固定文案直接返回
      3. 构建消息列表：[系统提示词(静态前缀) + 历史消息(最近10轮) + 当前用户消息]
      4. 调用 llm.astream() 流式生成，逐 token yield
      5. 流式结束后，将完整对话保存到 memory

    设计考量：
      - 三类通道使用彼此独立的静态提示词，禁止在同一段提示词里写条件分支，
        否则"只能按资料回答"与"可用通用知识回答"两条矛盾指令会让行为漂移
      - 只保留最近 10 条历史消息（约 5 轮问答），避免 context 窗口溢出和 token 浪费
      - 系统提示词保持静态稳定前缀以便提示词缓存命中；动态内容放用户消息尾部
      - RAG 失败不影响主流程，降级为纯 LLM 回答
      - RAG 检索（含同步 Embedding/Rerank/分类 HTTP 调用）经 asyncio.to_thread
        放入线程池执行，不阻塞事件循环，检索期间其他接口正常服务
      - restriction_set：当前用户忌口标签集合，RAG 候选会先被程序剔除触忌口的菜谱
      - db：用于加载候选菜谱与忌口过滤；为空时退回旧的分块拼接逻辑
      - 流式输出时逐字符 yield，前端实现打字机效果
    """
    memory = _get_or_create_memory(conversation_id)

    # ---- 0) 意图分流（CAP-001）----
    # 仅在 RAG 对话链路启用；关闭 AI_INTENT_ENABLED 即完全回到旧行为。
    # 阶段 2 的 LLM 分类是同步 HTTP 调用，必须放入线程池，避免阻塞事件循环。
    intent = INTENT_RETRIEVAL
    rewritten_query = None
    rewrite_precomputed = False
    if use_rag and settings.AI_INTENT_ENABLED:
        try:
            if settings.AI_INTENT_LLM_ENABLED:
                intent, rewritten_query = await asyncio.to_thread(analyze_query, message)
                # LLM 已顺带完成改写分析：检索型直接复用结果（None 也代表"无需改写"），
                # 避免 build_recipe_pool_context 内部再次调用改写 LLM
                rewrite_precomputed = intent == INTENT_RETRIEVAL
            else:
                intent = classify_intent_rule(message)
            logger.debug(f"意图分类：{message} → {intent}")
        except Exception as e:
            # 分类器异常必须保守回退检索通道，保证旧行为不退化
            logger.warning(f"意图分类失败，回退检索通道: {e}")
            intent, rewritten_query, rewrite_precomputed = INTENT_RETRIEVAL, None, False

        # 阶段 3（可选）：知识型再做一次锚点检索，库内确有高分心得覆盖则升级回检索
        if intent == INTENT_KNOWLEDGE and settings.AI_INTENT_ANCHOR_RECALL:
            try:
                if await asyncio.to_thread(knowledge_anchor_hit, message):
                    logger.info(f"知识锚点命中库内心得，升级回检索通道：{message}")
                    intent, rewritten_query, rewrite_precomputed = INTENT_RETRIEVAL, None, False
            except Exception as e:
                logger.warning(f"知识锚点校验异常，保持知识通道: {e}")

    # 无关越界：固定文案直接返回，不检索、不调 LLM（不占用 Embedding/LLM 额度）
    if intent == INTENT_OFFTOPIC:
        memory.chat_memory.add_user_message(message)
        memory.chat_memory.add_ai_message(OFFTOPIC_REPLY)
        yield {"type": "chunk", "text": OFFTOPIC_REPLY}
        return

    knowledge_mode = intent == INTENT_KNOWLEDGE

    # 知识通道联网增强（CAP-001-WEB）—— 仅知识型、总开关开启且已配置 Key 时触发；
    # 检索推荐型 / 无关越界型 / use_rag=False 基线一律不进入（通道隔离）。
    # 同步 HTTP（Tavily 搜索 + 精排）放入线程池，不阻塞事件循环。
    knowledge_evidence = ""
    if knowledge_mode and settings.AI_KNOWLEDGE_WEB_SEARCH_ENABLED and settings.TAVILY_API_KEY:
        yield {"type": "stage", "stage": "web_search", "text": "正在检索网络资料…"}
        knowledge_evidence = await asyncio.to_thread(
            search_cooking_knowledge, message
        ) or ""

    # RAG 检索 —— 召回较多候选，按菜谱去重并剔除用户忌口后，输出紧凑候选池
    # ⚠ build_recipe_pool_context 内部含同步 HTTP 调用（查询改写 10s + Embedding 最长 30s +
    #   Rerank 10s），直接在事件循环里执行会阻塞全站所有请求数十秒；用 asyncio.to_thread
    #   放入线程池执行，期间其他用户的请求正常处理。db 会话在工作线程中独占使用
    #   （事件循环线程此期间不触碰该会话），符合 SQLAlchemy 单线程会话约束。
    # 知识型问题跳过候选池检索：库内只有正常做法，主题锚点会被误当事实依据。
    context = ""
    if use_rag and not knowledge_mode:
        # 检索阶段状态先于阻塞的线程池调用产出，前端可立即显示"正在召回…"
        yield {"type": "stage", "stage": "retrieve", "text": "正在从菜谱库召回相关菜谱…"}
    if use_rag and not knowledge_mode and db is not None:
        context = await asyncio.to_thread(
            build_recipe_pool_context,
            db,
            message,
            restriction_set=restriction_set,
            rewritten_query=rewritten_query,
            rewrite_precomputed=rewrite_precomputed,
        )
    elif use_rag and not knowledge_mode:
        # 兜底：无 db 时退回旧的分块拼接（仅测试/异常场景），同样放入线程池
        search_results = await asyncio.to_thread(
            rag_search, message, top_k=settings.RAG_TOP_K * 2
        )
        context = _build_context_from_rag(search_results)

    # 构建消息列表 —— 缓存友好顺序：
    #   系统提示词（完全静态、稳定前缀）→ 历史 → 动态内容（RAG 上下文 + 用户问题）
    #   动态内容全部放末尾，保证稳定前缀逐字节一致，最大化提示词缓存命中率
    if knowledge_mode:
        system_prompt = KNOWLEDGE_WEB_PROMPT if knowledge_evidence else KNOWLEDGE_PROMPT
    else:
        system_prompt = SYSTEM_PROMPT
    messages = [SystemMessage(content=system_prompt)]

    # 添加历史对话（截断最近 10 条消息，避免 token 浪费）
    history = memory.chat_memory.messages
    messages.extend(history[-10:])

    # 当前用户消息；RAG 上下文 / 网络证据并入用户消息尾部（若有）
    user_content = message
    if context:
        user_content = (
            "参考资料（菜谱库检索结果，请只基于这些资料推荐，"
            "食材、做法、价格均以此为准，不要在资料之外编造菜品）：\n\n"
            f"{context}\n\n"
            f"用户问题：{message}"
        )
    elif knowledge_evidence:
        user_content = (
            f"{message}\n\n"
            "网络检索资料（供参考，结论需标注来源编号）：\n"
            f"{knowledge_evidence}"
        )
    messages.append(HumanMessage(content=user_content))

    # 流式输出（无关越界已在上面直接返回，不构造/调用 LLM 客户端）
    llm = _get_llm()
    full_response = ""
    yield {"type": "stage", "stage": "generate", "text": "正在生成回答…"}
    try:
        async for chunk in llm.astream(messages):
            if chunk.content:
                full_response += chunk.content
                yield {"type": "chunk", "text": chunk.content}
    except Exception as e:
        # 完整异常只写日志；对用户仅返回通用提示，
        # 避免把内部 URL / API Key 片段等信息泄露到前端
        logger.exception(f"LLM 调用失败: {e}")
        # 已流出的部分正文是真实模型输出，保留进上下文；错误提示本身不进 memory，
        # 否则后续每轮都会把"AI 服务暂时不可用"当作历史回答发给模型，污染语义
        if full_response.strip():
            memory.chat_memory.add_user_message(message)
            memory.chat_memory.add_ai_message(full_response)
        yield {"type": "chunk", "text": AI_ERROR_MSG}
        return

    # 保存到 memory（用于后续对话上下文）
    memory.chat_memory.add_user_message(message)
    memory.chat_memory.add_ai_message(full_response)