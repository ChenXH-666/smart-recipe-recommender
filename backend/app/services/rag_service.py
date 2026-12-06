"""
RAG (Retrieval-Augmented Generation) 服务 —— 向量构建、混合检索、向量同步

============================================================================
                      RAG 架构设计说明
============================================================================

本系统的 RAG 实现采用"混合召回 + 两阶段检索 + LLM 增强"架构：

【整体流程】
  用户提问 → 查询改写（可选：无实体词查询经 LLM 补全菜名/食材实体，与原查询双路召回 RRF 融合）
          → 混合召回（双路并行 + RRF 融合；含预算/人数约束的查询退化为纯向量，见下）
          ├─ 向量通道：Embedding 向量化 → Chroma 余弦相似度检索（语义泛化）
          └─ 关键词通道：BM25 评分检索（字面精确匹配，如菜名/食材整词命中）
          → RRF 排名融合（score = Σ 1/(k + rank_i)，k=60）
          → Rerank 交叉编码精排（α×精排分 + (1-α)×召回位置分融合）
          → 拼接上下文 → LLM 生成回答

  即"两级检索"（Two-Stage Retrieval）架构（前置可选查询改写）：
    - 前置查询改写：对"快手家常菜""减脂晚餐"这类不含实体词的口语化查询，
      LLM 先改写为含库内真实菜名/食材的检索表达，与原查询双路召回后 RRF 融合
      （改写不替换原查询，原召回能力始终保留；改写失败/幻觉菜名自动回退原查询）；
    - 第零级混合召回：向量双塔（BGE-M3）与 BM25 关键词两路并行——
      前者擅长语义泛化（"下饭菜"≈米饭配菜），后者擅长字面精确
      （"红烧肉"整词命中），RRF 只按名次融合、规避两路分数量纲
      不可比的问题，互补补全召回盲区；
    - 第一级粗排：双塔 bi-encoder（BGE-M3 embedding），向量离线预建、毫秒级
      扫全库，负责"快而全"地捞出候选（召回率优先）；
    - 第二级精排：交叉编码 cross-encoder（bge-reranker-v2-m3），将查询与每条
      候选拼成文本对送入模型逐对细读打分，词级交互带来更高精度，负责"准而贵"
      地重排小候选集。精排失败/超时自动降级为纯召回排序，主链路可用性不受影响。

【组件说明】
  1. Embedding 模型：使用 SiliconFlow 的 BGE-M3 模型（BAAI/bge-m3）
     - BGE-M3 是 BAAI 开源的多语言 embedding 模型，支持中英文
     - 输出 1024 维向量，对语义相似度计算效果好
     - 通过 API 调用，而非本地部署，降低硬件要求

  2. 向量数据库：Chroma（本地持久化存储）
     - 轻量级开源向量数据库，适合中小规模项目
     - 数据持久化到磁盘（chroma_db/ 目录），重启不丢失
     - 使用余弦相似度进行 top-K 检索 → 返回语义最相关的文档片段

  3. BM25 关键词通道（混合检索第二路）：
     - 对 Chroma 全量分块构建内存 BM25 索引（标题×3、标签×2、正文×1 字段加权）
     - 中文无分词器场景采用字符 bigram + 单字 token（"红烧肉"→红烧/烧肉/红/烧/肉）
     - 高频字由 BM25 的 IDF 自动降权，无需人工停用词表
     - 索引随向量同步/删除/重建自动失效重建（_invalidate_kw_index）
     - 约束类查询（预算/人数）跳过本通道：查询含"预算100元""三个人"等约束时，
       检索信号在约束条件而非字面词项，BM25 只会对"东北""家常"等泛词大面积字面
       命中、挤掉语义命中的确切菜谱（RAG_HYBRID_CONSTRAINT_SKIP_KEYWORD，默认开启）

  4. 文档分块策略（Chunking）：
     - 使用 RecursiveCharacterTextSplitter 递归分割
     - chunk_size=500：每块约 500 字符，含完整上下文但不过长
     - chunk_overlap=50：相邻块重叠 50 字符，防止关键信息被截断
     - 分隔符优先级：段落 > 换行 > 中文句号 > 逗号 > 空格
       这样能优先在自然语义边界处切割

  5. 查询改写（Query Rewriting，可选前置，RAG_QUERY_REWRITE=true）：
     - 触发判定：查询与全库菜名无 ≥3 字连续片段命中即视为"无实体词"
       （复用 BM25 索引构建时生成的菜名 n-gram 词表，零额外扫描开销）
     - 改写：LLM 将口语化需求补全为含具体菜名/食材的检索表达，保留预算等约束
     - 校验：改写结果须含库内真实菜名（≥3 字命中，防幻觉菜名）且保留原预算金额
       （硬校验仅覆盖预算金额；人数等其余约束依赖提示词保留、未强制校验）
     - 融合：改写查询与原查询各自召回后经 RRF 排名融合（原查询能力始终保留）
     - 降级：未触发/调用失败/超时/校验不过 → 静默回退原查询，不影响主链路

【数据同步机制】
  - 菜谱/心得创建时自动同步到向量库（实时增量）
  - 全量重建函数 rebuild_vectorstore() 用于初始化或数据修复
  - 全量重建支持断点续传：按批次编码，每批次成功后记录 checkpoint，失败终止并保留进度
  - 先 upsert 新分块，成功后再清理过期分块，失败不主动删除原分块

【文档数据结构】
  每条向量文档包含：
    - content: 拼装后的菜谱/心得文本（标题+描述+标签+食材+步骤）
    - metadata: source_type(recipe/cooking_note), source_id, title, tags
  检索时可利用 metadata 进行过滤（如只搜菜谱、只搜心得）
"""

import os
import re
import json
import math
import logging
import threading
import requests
from typing import List, Dict, Optional, Tuple, Iterable

from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.embeddings import Embeddings
from langchain_community.vectorstores import Chroma
import chromadb
from chromadb.config import Settings as ChromaSettings

from app.config import get_settings
from app.services.intent_service import (
    INTENT_KNOWLEDGE,
    INTENT_RETRIEVAL,
    VALID_INTENTS,
    classify_intent_rule,
    has_retrieval_demand,
)
from app.utils.text_match import keyword_match_score, tokenize_query

logger = logging.getLogger(__name__)
settings = get_settings()

# 全局 Chroma 向量存储实例（单例模式，避免重复初始化）
# _vs_lock：初始化互斥锁。向量同步跑在 BackgroundTasks 线程池、对话 RAG
# 检索跑在 asyncio.to_thread 线程池，多个线程可能同时首次触发
# get_vectorstore() 的"检查-初始化"序列；无锁时竞态会各建一个 Chroma
# 包装对象。锁开销为纳秒级（仅初始化路径竞争一次），检索热路径直接命中
# 已初始化实例、不进锁。
_vectorstore: Optional[Chroma] = None
_vs_lock = threading.Lock()

# 同进程写入与清理串行，避免两次更新相互删除分块。
_vs_write_lock = threading.Lock()

# 文本分割器 —— 在中文语义边界处进行切割
_text_splitter = RecursiveCharacterTextSplitter(
    chunk_size=settings.RAG_CHUNK_SIZE,
    chunk_overlap=settings.RAG_CHUNK_OVERLAP,
    separators=["\n\n", "\n", "。", "，", "；", " ", ""],
)


class SiliconFlowEmbeddings(Embeddings):
    """SiliconFlow 嵌入接口：校验失败即抛错，不以零向量覆盖有效索引。"""

    def __init__(self):
        self.api_url = settings.EMBEDDING_API_URL
        self.api_key = settings.EMBEDDING_API_KEY
        self.model = settings.EMBEDDING_MODEL

    def _embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []

        batch_size = settings.RAG_EMBEDDING_BATCH_SIZE
        if batch_size <= 0:
            batch_size = len(texts)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        dimension = 1024 if self.model == "BAAI/bge-m3" else None
        all_embeddings: List[List[float]] = []
        for start in range(0, len(texts), batch_size):
            batch = texts[start:start + batch_size]
            response = requests.post(
                self.api_url, json={"model": self.model, "input": batch},
                headers=headers, timeout=30,
            )
            response.raise_for_status()
            items = response.json()["data"]
            if not isinstance(items, list) or len(items) != len(batch):
                raise ValueError("Embedding 响应条数与输入不匹配")
            indices = [item.get("index") if isinstance(item, dict) else None for item in items]
            if (any(type(index) is not int for index in indices)
                    or sorted(indices) != list(range(len(batch)))):
                raise ValueError("Embedding 响应索引必须完整且唯一")
            for item in sorted(items, key=lambda item: item["index"]):
                vector = item.get("embedding")
                if not isinstance(vector, list) or not vector:
                    raise ValueError("Embedding 向量必须为非空数组")
                if dimension is None:
                    dimension = len(vector)
                if len(vector) != dimension:
                    raise ValueError(f"Embedding 向量维度不匹配，期望 {dimension}")
                if any(type(value) not in (int, float) or not math.isfinite(value)
                       for value in vector):
                    raise ValueError("Embedding 向量必须由有限数值组成")
                if not any(vector):
                    raise ValueError("Embedding 不接受零向量")
                all_embeddings.append(vector)
        return all_embeddings

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return self._embed(texts)

    def embed_query(self, text: str) -> List[float]:
        return self._embed([text])[0]


def _get_embedding_model():
    """获取 Embedding 模型实例（工厂函数，方便后续切换模型）"""
    return SiliconFlowEmbeddings()


def get_vectorstore() -> Chroma:
    """
    获取或初始化 Chroma 向量库。
    采用全局单例模式，整个应用生命周期内只初始化一次，
    避免重复加载索引文件的开销。初始化由 _vs_lock 互斥保护
    （多线程首次并发触发的双重检查），已初始化后的读取不加锁。

    使用 chromadb.PersistentClient 直接管理持久化，绕过 LangChain
    对 persist_directory 的封装，避免部分版本组合下数据无法落盘的问题。
    """
    global _vectorstore
    if _vectorstore is None:
        with _vs_lock:
            if _vectorstore is None:
                # CHROMA_PERSIST_DIR 现在是**绝对路径**（如 F:/chroma_db），
                # 因为 ChromaDB 1.5.9 Rust 绑定不支持中文路径。
                # 若是相对路径（兼容旧配置回退），则相对于 app 目录。
                if os.path.isabs(settings.CHROMA_PERSIST_DIR):
                    persist_dir = settings.CHROMA_PERSIST_DIR
                else:
                    persist_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), settings.CHROMA_PERSIST_DIR)
                persist_dir = os.path.abspath(persist_dir)
                os.makedirs(persist_dir, exist_ok=True)
                logger.info(f"Chroma 持久化目录: {persist_dir}")

                client = chromadb.PersistentClient(
                    path=persist_dir,
                    settings=ChromaSettings(anonymized_telemetry=False),
                )
                _vectorstore = Chroma(
                    client=client,
                    embedding_function=_get_embedding_model(),
                )
    return _vectorstore


def _build_recipe_text(recipe) -> str:
    """
    将菜谱对象拼装为结构化文本，用于 embedding。
    包含：标题、简介、标签、食材列表、烹饪步骤摘要。
    文本越结构化，embedding 质量越高，检索越精准。
    """
    parts = [f"菜谱：{recipe.title}"]
    if recipe.description:
        parts.append(f"简介：{recipe.description}")

    # 预估成本 —— 确保 RAG 上下文携带真实价格，避免模型自行估白菜价
    if getattr(recipe, "estimated_cost", None):
        parts.append(f"预估成本：{recipe.estimated_cost}元")

    # 标签
    tags = [t.tag.name for t in recipe.tags] if hasattr(recipe, 'tags') and recipe.tags else []
    if tags:
        parts.append(f"标签：{'、'.join(tags)}")

    # 食材
    if hasattr(recipe, 'ingredients') and recipe.ingredients:
        ings = [f"{ri.ingredient.name}({ri.quantity or ''})" for ri in recipe.ingredients if ri.ingredient]
        parts.append(f"食材：{'、'.join(ings)}")

    # 步骤摘要
    if hasattr(recipe, 'steps') and recipe.steps:
        step_texts = [f"步骤{s.step_number}：{s.instruction}" for s in sorted(recipe.steps, key=lambda x: x.step_number)]
        parts.append("；".join(step_texts))

    return "\n".join(parts)


def _build_note_text(note) -> str:
    """将烹饪心得拼装为结构化文本"""
    return f"烹饪心得：{note.title}\n{note.content}"


def _delete_chunks_by_prefix(vs, source_type: str, source_id: int):
    vs._collection.delete(where={"$and": [
        {"source_type": source_type}, {"source_id": source_id},
    ]})


def _upsert_source_chunks(vs, source_type, source_id, chunks, metadatas, ids):
    old_ids = set(vs._collection.get(
        where={"$and": [{"source_type": source_type}, {"source_id": source_id}]},
        include=[],
    )["ids"])
    # add_texts 先完成整组嵌入再 upsert；失败时不删除原分块。
    vs.add_texts(chunks, metadatas=metadatas, ids=ids)
    stale_ids = sorted(old_ids - set(ids))
    if stale_ids:
        vs._collection.delete(ids=stale_ids)


def remove_from_chroma(source_type: str, source_id: int):
    """
    从向量库移除指定来源的所有分块 —— 供软删除/审核驳回时调用。

    保证向量库与 MySQL 状态一致：菜谱/心得被删除或驳回后，
    RAG 检索不再返回该内容（与 rebuild_vectorstore 只收录
    approved 且未删除内容的语义对齐）。

    同样走 _vs_write_lock：否则"删除"与并发的"同步"交错时，
    同步方的 add 可能落在删除之后，把已删除内容写回向量库。
    """
    try:
        with _vs_write_lock:
            vs = get_vectorstore()
            _delete_chunks_by_prefix(vs, source_type, source_id)
        logger.info(f"已从向量库移除 {source_type} {source_id} 的全部分块")
    except Exception as e:
        logger.error(f"从向量库移除 {source_type} {source_id} 失败: {e}")
        raise
    finally:
        _invalidate_kw_index()


def sync_recipe_to_chroma_by_id(recipe_id: int):
    """
    后台同步入口：按 ID 加载菜谱并同步向量库（供 FastAPI BackgroundTasks 使用）。

    为什么不直接把 ORM 对象丢给后台任务：请求结束后依赖注入的 session 已关闭，
    对象处于 detached 状态，而向量同步需要读取 tags/ingredients/steps 关系属性，
    未预加载的关系在 detached 状态下访问会抛 DetachedInstanceError。
    本函数自建独立 session 并带预加载重新查询，任务完全自包含。

    作为 BackgroundTasks 的同步函数由 Starlette 放入线程池执行，
    Embedding API 耗时（1~3 秒）不再阻塞审核/创建接口的响应。
    """
    from app.models import Recipe, RecipeTag, RecipeIngredient
    from sqlalchemy.orm import joinedload
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        recipe = (
            db.query(Recipe)
            .options(
                joinedload(Recipe.tags).joinedload(RecipeTag.tag),
                joinedload(Recipe.ingredients).joinedload(RecipeIngredient.ingredient),
                joinedload(Recipe.steps),
            )
            .filter(Recipe.id == recipe_id, Recipe.is_deleted == 0)
            .first()
        )
        # 执行时复查状态：任务排队后菜谱可能已被驳回（审核 remove 与旧同步任务
        # 的先后不受锁外顺序保证），非 approved 内容一律不入库，且顺手清掉
        # 可能残留的旧分块（如 approve 后又被 reject 的竞态残留）
        if recipe and recipe.status == "approved":
            sync_recipe_to_chroma(recipe)
        elif recipe:
            remove_from_chroma("recipe", recipe_id)
            logger.warning(f"后台同步菜谱 {recipe_id}：状态为 {recipe.status}，已改为移除分块")
        else:
            logger.warning(f"后台同步菜谱 {recipe_id} 到向量库：菜谱不存在或已删除，跳过")
    except Exception as e:
        logger.error(f"后台同步菜谱 {recipe_id} 到向量库失败: {e}")
    finally:
        db.close()


def sync_cooking_note_to_chroma_by_id(note_id: int):
    """后台同步入口：按 ID 加载心得并同步向量库（与菜谱后台同步同构）"""
    from app.models import CookingNote
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        note = db.query(CookingNote).filter(
            CookingNote.id == note_id, CookingNote.is_deleted == 0
        ).first()
        # 执行时复查可见性：任务排队后心得可能已转私密，私密内容不入向量库
        if note and note.is_public:
            sync_cooking_note_to_chroma(note)
        elif note:
            remove_from_chroma("cooking_note", note_id)
            logger.warning(f"后台同步心得 {note_id}：已转私密，已改为移除分块")
        else:
            logger.warning(f"后台同步心得 {note_id} 到向量库：心得不存在或已删除，跳过")
    except Exception as e:
        logger.error(f"后台同步心得 {note_id} 到向量库失败: {e}")
    finally:
        db.close()


def sync_recipe_to_chroma(recipe):
    """串行写入菜谱新分块，成功后才清理多余的旧分块。"""
    try:
        with _vs_write_lock:
            vs = get_vectorstore()
            text = _build_recipe_text(recipe)

            tags_str = "、".join([t.tag.name for t in recipe.tags]) if hasattr(recipe, 'tags') and recipe.tags else ""

            # 分块并生成多段向量文档
            chunks = _text_splitter.split_text(text)
            ids = [f"recipe_{recipe.id}_{i}" for i in range(len(chunks))]
            metadatas = [
                {
                    "source_type": "recipe",
                    "source_id": recipe.id,
                    "title": recipe.title,
                    "tags": tags_str,
                }
                for _ in chunks
            ]

            _upsert_source_chunks(vs, "recipe", recipe.id, chunks, metadatas, ids)
        logger.info(f"已同步菜谱 {recipe.id} ({recipe.title}) 到向量库，共 {len(chunks)} 块")
    except Exception as e:
        logger.error(f"同步菜谱到向量库失败: {e}")
        raise
    finally:
        _invalidate_kw_index()


def sync_cooking_note_to_chroma(note):
    """将烹饪心得同步到向量库（与菜谱同步逻辑一致）"""
    try:
        with _vs_write_lock:
            vs = get_vectorstore()
            text = _build_note_text(note)

            chunks = _text_splitter.split_text(text)
            ids = [f"note_{note.id}_{i}" for i in range(len(chunks))]
            metadatas = [
                {
                    "source_type": "cooking_note",
                    "source_id": note.id,
                    "title": note.title,
                    "tags": "",
                }
                for _ in chunks
            ]

            _upsert_source_chunks(vs, "cooking_note", note.id, chunks, metadatas, ids)
        logger.info(f"已同步心得 {note.id} ({note.title}) 到向量库，共 {len(chunks)} 块")
    except Exception as e:
        logger.error(f"同步心得向量库失败: {e}")
        raise
    finally:
        _invalidate_kw_index()


# ============================================================================
# 混合检索（Hybrid Search）：BM25 关键词通道 + RRF 排名融合
# ============================================================================

# BM25 标准参数：k1 控制词频饱和（越大高频词增益越持久），b 控制文档长度归一化
_BM25_K1 = 1.5
_BM25_B = 0.75


def _bm25_tokens(text: str) -> List[str]:
    """
    BM25 分词：ASCII 字母/数字串按整词（小写），中文按「单字 + 相邻二元组」。

    中文没有空格分隔，无分词器场景下的经典做法是字符 bigram：
      "红烧肉" → 红、红烧、烧、烧肉、肉
    bigram 保证字面精确匹配（"红烧" 命中 "红烧排骨"），单字保留短查询
    （单字查询"鱼"）与部分命中能力；高频字由 BM25 的 IDF 自动降权，
    无需人工停用词表。查询与文档用同一分词函数，保证两端 token 对齐。
    """
    tokens: List[str] = []
    buf = ""
    for ch in text or "":
        if ch.isascii() and ch.isalnum():
            buf += ch.lower()
        else:
            if buf:
                tokens.append(buf)
                buf = ""
            # 仅保留 CJK 基本区汉字，其余（标点/空白/emoji）一律丢弃
            if "\u4e00" <= ch <= "\u9fff":
                tokens.append(ch)
    if buf:
        tokens.append(buf)

    out: List[str] = []
    prev_single = ""
    for t in tokens:
        if len(t) == 1:
            out.append(t)
            if prev_single:
                out.append(prev_single + t)  # 相邻单字组成 bigram
            prev_single = t
        else:
            out.append(t)
            prev_single = ""
    return out


# BM25 内存索引（全量分块），随向量库写操作自动失效重建
_kw_index: Optional[Dict] = None
_kw_index_lock = threading.Lock()


def _invalidate_kw_index():
    """BM25 索引失效：任何向量库写操作（同步/删除/重建）后调用，下次查询时重建。"""
    global _kw_index
    with _kw_index_lock:
        _kw_index = None


def _build_kw_index(vs) -> Optional[Dict]:
    """
    扫描 Chroma 全量分块，构建内存 BM25 倒排索引。

    索引文本 = 标题×3 + 标签×2 + 分块正文 —— 字段加权让标题命中（菜名精确
    匹配的核心信号）获得最高词频、标签次之、正文完整参与以覆盖食材/步骤词。

    返回结构：
      terms:    {词项: [(doc_idx, tf), ...]} 倒排表
      doc_len:  各文档 token 数（BM25 长度归一化用）
      avgdl:    平均文档长度
      docs/metas: 分块正文与元数据快照
      title_ngrams: 全库菜名的 3~12 字 n-gram 集合（查询改写的实体词判定与校验用）
    """
    raw = vs._collection.get(include=["documents", "metadatas"])
    docs = raw.get("documents") or []
    metas = raw.get("metadatas") or []
    terms: Dict[str, List[tuple]] = {}
    doc_len: List[int] = []
    # 菜名词表：判定查询是否含实体词、校验改写结果是否含库内真实菜名（见 plan_query_rewrite）。
    # 只收录菜谱分块的标题（心得标题如"新手必学的三道家常菜"含泛词，会误判查询"已含实体词"）。
    title_ngrams: set = set()
    recipe_titles: set = set()
    for idx, doc in enumerate(docs):
        meta = metas[idx] or {}
        title = str(meta.get("title") or "").strip() if meta.get("source_type") == "recipe" else ""
        if title:
            recipe_titles.add(title)
        for n in range(REWRITE_MIN_ENTITY_LEN, _TITLE_NGRAM_MAX + 1):
            if n > len(title):
                break
            for i in range(len(title) - n + 1):
                title_ngrams.add(title[i:i + n])
        text = (
            str(meta.get("title") or "") * 3
            + str(meta.get("tags") or "") * 2
            + (doc or "")
        )
        toks = _bm25_tokens(text)
        doc_len.append(len(toks))
        tf: Dict[str, int] = {}
        for t in toks:
            tf[t] = tf.get(t, 0) + 1
        for t, c in tf.items():
            terms.setdefault(t, []).append((idx, c))
    avgdl = (sum(doc_len) / len(doc_len)) if doc_len else 0.0
    logger.info(
        f"BM25 关键词索引构建完成：{len(docs)} 个分块、{len(terms)} 个词项"
    )
    return {
        "terms": terms,
        "doc_len": doc_len,
        "avgdl": avgdl,
        "docs": docs,
        "metas": metas,
        "title_ngrams": title_ngrams,
        "recipe_titles": recipe_titles,
    }


def _get_kw_index(vs) -> Optional[Dict]:
    """获取 BM25 索引（懒加载 + 双重检查锁，与向量库单例同款并发保护）。"""
    global _kw_index
    if _kw_index is None:
        with _kw_index_lock:
            if _kw_index is None:
                _kw_index = _build_kw_index(vs)
    return _kw_index


def _bm25_keyword_search(
    vs, query: str, top_k: int, filter_source_type: Optional[str]
) -> List[Dict]:
    """
    关键词通道：BM25 评分排序返回 top_k 个分块（返回结构与 rag_search 一致）。

    IDF 基于全库统计（含心得分块，词项稀有度评估更准）；评分阶段按
    filter_source_type 过滤候选，与向量通道的 filter 语义保持一致。
    """
    index = _get_kw_index(vs)
    if not index or not index["docs"]:
        return []

    q_terms = set(_bm25_tokens(query))
    if not q_terms:
        return []

    terms = index["terms"]
    doc_len = index["doc_len"]
    metas = index["metas"]
    n_docs = len(doc_len)
    avgdl = index["avgdl"] or 1.0

    scores: Dict[int, float] = {}
    for term in q_terms:
        postings = terms.get(term)
        if not postings:
            continue
        df = len(postings)
        idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
        for doc_idx, tf in postings:
            if filter_source_type:
                meta = metas[doc_idx] or {}
                if meta.get("source_type") != filter_source_type:
                    continue
            denom = tf + _BM25_K1 * (1.0 - _BM25_B + _BM25_B * doc_len[doc_idx] / avgdl)
            scores[doc_idx] = scores.get(doc_idx, 0.0) + idf * tf * (_BM25_K1 + 1.0) / denom

    if not scores:
        return []
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]
    return [
        {
            "content": index["docs"][doc_idx],
            "source_type": (index["metas"][doc_idx] or {}).get("source_type", ""),
            "source_id": (index["metas"][doc_idx] or {}).get("source_id", 0),
            "title": (index["metas"][doc_idx] or {}).get("title", ""),
            "tags": (index["metas"][doc_idx] or {}).get("tags", ""),
        }
        for doc_idx, _ in ranked
    ]


def _rrf_fuse(rank_lists: List[List[str]], k: int) -> List[str]:
    """
    Reciprocal Rank Fusion：把多路有序列表融合成一个排序列表。

      RRF(d) = Σ  1 / (k + rank_i(d))
      其中 rank_i(d) 是文档 d 在第 i 路列表中的名次（从 1 开始），k 为平滑常数。

    只依赖名次不依赖分数 —— 双塔余弦相似度（-1~1）与 BM25 分（无界）
    量纲不可比，RRF 规避了分数归一化问题，是混合检索的标准融合方法
    （业界 k 通常取 60）。未在任一路出现的文档不参与融合。
    """
    scores: Dict[str, float] = {}
    for ranked in rank_lists:
        for rank, key in enumerate(ranked, 1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda x: scores[x], reverse=True)


def _chunk_key(content: str, source_id, source_type: str) -> str:
    """分块融合键：source_type + source_id + 正文（三要素唯一定位一个分块）"""
    return f"{source_type}#{source_id}#{content}"


def _hybrid_search(
    vs, query: str, top_k: int, filter_source_type: Optional[str]
) -> List[Dict]:
    """
    混合检索主流程：向量语义召回 + BM25 关键词召回 → RRF 排名融合。

    双通道互补：
      - 向量通道（BGE-M3）擅长语义泛化（"下饭菜" ≈ 好吃的米饭配菜）；
      - 关键词通道（BM25）擅长字面精确（菜名"红烧肉"、食材"排骨"整词命中），
        补回语义检索对专名/精确字面查询的召回盲区。

    两路各取 top_k，RRF（k=RAG_HYBRID_RRF_K）融合后截断 top_k。
    任一通道失败仅退化为另一通道的排序，不抛异常、不中断主链路。
    """
    search_filter = {"source_type": filter_source_type} if filter_source_type else None

    # ① 向量通道（沿用 Chroma 余弦相似度检索）
    v_docs = []
    try:
        v_docs = vs.similarity_search(query, k=top_k, filter=search_filter)
    except Exception as e:
        logger.error(f"混合检索-向量通道失败（本轮仅用关键词通道）: {e}")

    # ② 关键词通道（BM25 内存索引）
    kw_results = []
    try:
        kw_results = _bm25_keyword_search(vs, query, top_k, filter_source_type)
    except Exception as e:
        logger.error(f"混合检索-关键词通道失败（本轮仅用向量通道）: {e}")

    if not v_docs and not kw_results:
        return []

    # 分块键只算一遍：v_map 的键序即向量通道排名序（供 RRF 融合与回填共用）
    v_map = {
        _chunk_key(
            d.page_content,
            (d.metadata or {}).get("source_id", 0),
            (d.metadata or {}).get("source_type", ""),
        ): d
        for d in v_docs
    }
    kw_map = {
        _chunk_key(r["content"], r["source_id"], r["source_type"]): r for r in kw_results
    }
    fused = _rrf_fuse([list(v_map), list(kw_map)],
                      k=settings.RAG_HYBRID_RRF_K)[:top_k]

    # 融合结果回填：同键优先用向量通道的 Document（保证与 Chroma 实时状态一致），
    # 仅关键词通道命中的分块用 BM25 索引快照。
    results = []
    for key in fused:
        if key in v_map:
            meta = v_map[key].metadata or {}
            results.append({
                "content": v_map[key].page_content,
                "source_type": meta.get("source_type", ""),
                "source_id": meta.get("source_id", 0),
                "title": meta.get("title", ""),
                "tags": meta.get("tags", ""),
            })
        else:
            results.append(kw_map[key])
    return results


def _keyword_match_score(query: str, content: str, title: str = "", tags: str = "") -> float:
    """
    RAG 兜底检索的关键词打分（向量搜索失败时的兜底，见 _fallback_metadata_search）。

    权重：整词命中 标题 3.0 / 标签 1.5 / 正文 0.8；2~3 字 n-gram 近似命中 0.6 / 0.3 / 0.15。
    打分逻辑与推荐侧兜底共用一份（app/utils/text_match.py），仅字段与权重不同。
    """
    return keyword_match_score(
        tokenize_query(query),
        exact_fields=[(title, 3.0), (tags, 1.5), (content, 0.8)],
        ngram_fields=[(title, 0.6), (tags, 0.3), (content, 0.15)],
    )


def _fallback_metadata_search(
    vs, query: str, top_k: int, filter_source_type: Optional[str]
) -> List[Dict]:
    """
    兜底检索：当向量搜索失败（API 挂掉、库中没有数据等）时，
    直接从 Chroma 的 metadata 中拉取候选文档，再用关键词评分排序。
    """
    try:
        # 先按 source_type 过滤拿一批候选
        where = {"source_type": filter_source_type} if filter_source_type else {}
        try:
            raw = vs._collection.get(where=where, include=["documents", "metadatas"])
        except Exception:
            raw = vs._collection.get(include=["documents", "metadatas"])

        docs = raw.get("documents") or []
        metas = raw.get("metadatas") or []
        if not docs:
            return []

        # 关键词评分排序
        scored = []
        for doc, meta in zip(docs, metas):
            meta = meta or {}
            title = str(meta.get("title", ""))
            tags = str(meta.get("tags", ""))
            score = _keyword_match_score(query, doc or "", title, tags)
            if score > 0:
                scored.append((score, doc, meta))

        scored.sort(key=lambda x: x[0], reverse=True)
        scored = scored[:top_k]

        return [
            {
                "content": doc,
                "source_type": meta.get("source_type", ""),
                "source_id": meta.get("source_id", 0),
                "title": meta.get("title", ""),
                "tags": meta.get("tags", ""),
            }
            for _, doc, meta in scored
        ]
    except Exception as e:
        logger.error(f"兜底关键词搜索也失败: {e}")
        return []


# ============================================================================
# 查询改写（Query Rewriting）：无实体词查询 → LLM 补全实体词 → 双查询召回 RRF 融合
# ============================================================================

# 判定"含实体词"的最小连续命中长度：查询与库内菜名存在 ≥N 字连续片段即视为
# 已含实体词（"清蒸鲈鱼的做法"命中菜名"清蒸鲈鱼"），不再触发改写。
# 2 字命中（"家常""潮汕"）过泛、不足以定位具体菜品，仍视为无实体词。
REWRITE_MIN_ENTITY_LEN = 3
# 菜名 n-gram 最长长度（覆盖库内最长菜名），用于"最长命中"检测与改写结果校验
_TITLE_NGRAM_MAX = 12
# 改写结果长度上限（字符）：检索表达宜短，超长说明模型跑题（输出解释/整段菜单）
_REWRITE_MAX_CHARS = 80

# 改写提示词 —— 目标是"检索表达"而非回答：聚焦具体菜名、保留约束、控制长度。
# 并列菜名过多会分散 embedding/BM25 权重（诊断：4 菜名并列时相关菜在改写路召回仅 21 名，
# 融合后被挤出候选池）；对照 1~2 与 2~4 两档聚焦程度后采用 1~2（消融对照见评测记录）
_REWRITE_SYSTEM_PROMPT = (
    "你是菜谱检索系统的查询改写助手。用户会给你一句口语化的找菜需求（通常不含具体菜名），"
    "请把它改写为一条以具体菜名为主的检索短语句：聚焦 1~2 个中国家庭常见、菜谱库中很可能"
    "存在的具体菜名或主食材（如“西红柿炒鸡蛋”“清蒸鲈鱼”），保留原句中的口味、场景、忌口、"
    "预算金额、人数等约束信息。要求：\n"
    "1. 只输出改写后的检索语句本身（一行，不超过 60 字），不要解释、不要编号、不要 Markdown；\n"
    "2. 菜名宜少而准：并列菜名越多越会分散检索权重，只列 1~2 个最贴合的菜名，不要罗列清单；\n"
    "3. 原句中的预算等数值（如“预算100元”）必须原样保留；\n"
    "4. 不要输出生僻菜品，优先大众家常菜名。"
)


def _get_title_ngrams() -> set:
    """全库菜名 n-gram 词表（取自 BM25 索引，懒构建、随向量库写操作自动失效）"""
    try:
        index = _get_kw_index(get_vectorstore())
    except Exception as e:
        logger.warning(f"菜名词表获取失败（按无实体词处理）: {e}")
        return set()
    return (index or {}).get("title_ngrams") or set()


def _max_title_match_len(text: str, title_ngrams: set) -> int:
    """
    文本与全库菜名的最长连续命中长度（从最长 n-gram 起向短匹配，命中即返回）。

    词表仅收录 ≥3 字 n-gram，故返回值只有两种含义：≥3 = 命中的具体长度，
    0 = 无有效命中（含仅 2 字泛词命中的情况）。用于两项判定：
      ① 原查询 ≥3 = 已含实体词、无需改写；0 = 无实体词、触发改写
      ② 改写结果 ≥3 = 至少含一个库内真实菜名（防幻觉菜名污染检索）
    """
    if not text or not title_ngrams:
        return 0
    for n in range(min(_TITLE_NGRAM_MAX, len(text)), REWRITE_MIN_ENTITY_LEN - 1, -1):
        for i in range(len(text) - n + 1):
            if text[i:i + n] in title_ngrams:
                return n
    return 0


def query_has_library_entity(query: str) -> bool:
    """查询是否已含库内实体词（与菜名 ≥3 字连续命中）—— 查询改写的触发判定"""
    return _max_title_match_len(query, _get_title_ngrams()) >= REWRITE_MIN_ENTITY_LEN


def _call_rewrite_llm(query: str) -> str:
    """
    调用 LLM 完成一次查询改写（OpenAI 兼容 /chat/completions，同步 requests 调用）。

    与对话链路共用 LLM 配置（LLM_PROVIDER / LLM_MODEL / LLM_API_KEY / LLM_BASE_URL）；
    mimo 需在请求体传 thinking.type=disabled（与 ai_service 走 extra_body 等价），
    避免返回推理链。失败抛异常，由 plan_query_rewrite 统一兜底。
    """
    url = settings.LLM_BASE_URL.rstrip("/") + "/chat/completions"
    payload = {
        "model": settings.LLM_MODEL,
        "messages": [
            {"role": "system", "content": _REWRITE_SYSTEM_PROMPT},
            {"role": "user", "content": f"用户需求：{query}"},
        ],
        "temperature": 0.2,   # 改写要稳定可复现，不做发散创作
        "max_tokens": 128,
    }
    if settings.LLM_PROVIDER == "mimo":
        payload["thinking"] = {"type": "disabled"}
    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {settings.LLM_API_KEY}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=settings.RAG_QUERY_REWRITE_TIMEOUT,
    )
    resp.raise_for_status()
    choices = (resp.json().get("choices") or [])
    if not choices:
        return ""
    return (choices[0].get("message") or {}).get("content") or ""


def _clean_rewrite_text(text: str) -> str:
    """清洗改写输出：取首个非空行、去包裹引号与"改写结果："类前缀，并截断超长内容"""
    for line in (text or "").splitlines():
        line = line.strip().strip("\"'“”`。").strip()
        if line:
            line = re.sub(r"^(改写结果|检索语句|改写后|查询语句|查询)[:：]\s*", "", line)
            return line[:_REWRITE_MAX_CHARS].strip()
    return ""


def _validate_rewrite(rewritten: str, original: str) -> bool:
    """改写至少包含一个完整库内菜名，并保留可解析且数值相同的预算。"""
    index = _get_kw_index(get_vectorstore())
    titles = (index or {}).get("recipe_titles") or set()
    if not any(title in rewritten for title in titles):
        return False
    budget = _extract_budget(original)
    if budget is not None and _extract_budget(rewritten) != budget:
        return False
    return True


def plan_query_rewrite(query: str) -> Optional[str]:
    """
    查询改写总入口：触发判定 → LLM 改写 → 校验 → 返回可用改写（None = 回退原查询）。

    整条链路静默容错：未触发（查询已含实体词）、未配置 Key、超时/网络失败、
    输出为空或与原查询相同、校验不过，任一情况均返回 None，由调用方回退原查询，
    不抛异常、不阻塞主链路。已含实体词的查询不产生任何 LLM 调用开销。
    """
    if not query or not query.strip():
        return None
    try:
        if query_has_library_entity(query):
            logger.debug(f"查询已含库内实体词，跳过改写：{query}")
            return None
        if not settings.LLM_API_KEY:
            logger.warning("查询改写跳过：未配置 LLM_API_KEY")
            return None

        rewritten = _clean_rewrite_text(_call_rewrite_llm(query))
        if not rewritten:
            logger.warning(f"查询改写返回空内容，回退原查询：{query}")
            return None
        if rewritten == query.strip():
            return None
        if not _validate_rewrite(rewritten, query):
            logger.warning(f"查询改写未通过校验（幻觉菜名/约束丢失），回退原查询：{rewritten}")
            return None
        logger.info(f"查询改写生效：{query} → {rewritten}")
        return rewritten
    except Exception as e:
        logger.warning(f"查询改写失败，回退原查询: {e}")
        return None


# ============================================================================
# 意图分类与查询改写合并（CAP-001 阶段 2）
# ============================================================================

# 合并分析提示词 —— 完全静态，保证提示词缓存命中；动态问题放用户消息。
# 一次调用同时产出意图与改写，避免"分类一次 + 改写一次"的双倍 LLM 开销。
_INTENT_ANALYZE_SYSTEM_PROMPT = (
    "你是菜谱系统的查询分析器。请判断用户问题属于哪一类，并在需要时给出检索改写。\n"
    "分类定义：\n"
    "- retrieval：答案事实依据必须来自菜谱库（查菜名/做法、推荐菜品、预算菜单、膳食搭配）；\n"
    "- knowledge：与做菜相关，但问的是失败补救、状态判断、原理原因、烹饪技巧、食材替代等"
    "通用烹饪知识，菜谱库中没有对应知识；\n"
    "- offtopic：与做菜无关。\n"
    "判定规则：\n"
    "1. 含推荐、几道、菜谱、菜单、预算、搭配、吃什么、怎么做、做法、正宗等诉求 → retrieval"
    "（否决优先，即使同时问知识）；\n"
    "2. 问补救、状态、原理、技巧、替代，且不含上述诉求 → knowledge；\n"
    "3. 与做菜完全无关 → offtopic。\n"
    "改写规则（仅 retrieval 且原问题不含具体菜名时需要）：改写为一条以 1~2 个中国家庭常见、"
    "菜谱库中很可能存在的具体菜名或主食材为主的检索短句，保留预算金额、人数等约束，"
    "不超过 60 字，不要解释。\n"
    '只输出严格 JSON，不要输出其他文字：{"intent":"retrieval|knowledge|offtopic",'
    '"rewrite":"检索短句或null"}'
)


def _call_analyze_llm(query: str) -> str:
    """
    调用 LLM 完成一次合并分析（意图分类 + 可选改写），同步 requests 调用。

    复用查询改写的 LLM 配置与容错模式；mimo 需传 thinking.type=disabled。
    失败抛异常，由 analyze_query 统一兜底。
    """
    url = settings.LLM_BASE_URL.rstrip("/") + "/chat/completions"
    payload = {
        "model": settings.LLM_MODEL,
        "messages": [
            {"role": "system", "content": _INTENT_ANALYZE_SYSTEM_PROMPT},
            {"role": "user", "content": f"用户问题：{query}"},
        ],
        "temperature": 0.1,   # 分类/改写要稳定可复现
        "max_tokens": 160,
    }
    if settings.LLM_PROVIDER == "mimo":
        payload["thinking"] = {"type": "disabled"}
    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {settings.LLM_API_KEY}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=settings.AI_INTENT_LLM_TIMEOUT,
    )
    resp.raise_for_status()
    choices = (resp.json().get("choices") or [])
    if not choices:
        return ""
    return (choices[0].get("message") or {}).get("content") or ""


def _parse_analyze_output(raw: str) -> Optional[Tuple[str, Optional[str]]]:
    """解析合并分析输出；JSON 非法、intent 非三值之一、rewrite 类型错误 → None"""
    text = re.sub(r"^```(?:json)?|```$", "", (raw or "").strip(), flags=re.MULTILINE).strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    intent = data.get("intent")
    if not isinstance(intent, str) or intent not in VALID_INTENTS:
        return None
    rewrite = data.get("rewrite")
    if rewrite is not None and not isinstance(rewrite, str):
        rewrite = None
    return intent, rewrite


def analyze_query(query: str) -> Tuple[str, Optional[str]]:
    """
    合并意图分类与查询改写（CAP-001 阶段 2）：返回 (intent, rewritten_query)。

    与 plan_query_rewrite 的区别：本函数无论问题是否含库内实体词都要分类，
    因此总会产生一次 LLM 调用；但只有 retrieval 且原问题不含实体词时才采纳
    改写（保持旧改写触发条件，避免无谓改写影响检索质量）。

    契约与回退（与实施规划 §4.3 一致）：
      - 输出须为严格 JSON；解析失败 / intent 非法 / 超时 / 网络异常
        → ("retrieval", None)，走旧检索链路；
      - retrieval 的改写仍须通过 _validate_rewrite（库内真实菜名、预算金额），
        否则丢弃改写、保留原查询；
      - LLM 判 knowledge 但规则判定含推荐诉求 → 以规则为准回到 retrieval
        （混合意图保护），并按旧逻辑补一次 query rewrite；
      - 未配置 LLM_API_KEY 时不发请求，退回规则分类（阶段 1 信号不丢失）。
    """
    if not query or not query.strip():
        return INTENT_RETRIEVAL, None
    if not settings.LLM_API_KEY:
        logger.warning("意图分类跳过 LLM：未配置 LLM_API_KEY，回退规则分类")
        return classify_intent_rule(query), None

    try:
        parsed = _parse_analyze_output(_call_analyze_llm(query))
        if parsed is None:
            logger.warning(f"意图分类输出无法解析，保守回退检索通道：{query}")
            return INTENT_RETRIEVAL, None
        intent, rewrite = parsed

        if intent == INTENT_KNOWLEDGE and has_retrieval_demand(query):
            logger.info(f"混合意图保护：LLM 判知识型但含推荐诉求，改判检索型：{query}")
            return INTENT_RETRIEVAL, plan_query_rewrite(query)

        if intent != INTENT_RETRIEVAL:
            logger.debug(f"意图分类：{query} → {intent}")
            return intent, None

        # 已含实体词的查询保持旧行为：不触发改写
        if query_has_library_entity(query):
            return INTENT_RETRIEVAL, None

        cleaned = _clean_rewrite_text(rewrite or "")
        if not cleaned or cleaned == query.strip():
            return INTENT_RETRIEVAL, None
        if not _validate_rewrite(cleaned, query):
            logger.warning(f"合并分类的改写未通过校验，丢弃改写：{cleaned}")
            return INTENT_RETRIEVAL, None
        logger.info(f"合并分析生效：{query} → retrieval｜{cleaned}")
        return INTENT_RETRIEVAL, cleaned
    except Exception as e:
        logger.warning(f"意图分类失败，保守回退检索通道: {e}")
        return INTENT_RETRIEVAL, None


def _effective_rerank_query(query: str, rewritten: Optional[str]) -> str:
    """
    精排打分用的查询文本：改写生效且 RAG_RERANK_QUERY_REWRITE 开启时，用
    「原查询 ＋ 改写文本」拼接（否则一律用原查询）。

    动机（阶段诊断证据）：口语化原查询会让交叉编码器对真正相关的菜给出偏低分——
    "下班后30分钟搞定的快手家常菜"的相关菜 西红柿炒鸡蛋 用原查询打 0.57（终序 19）、
    用含菜名的改写文本打 0.97（终序 3）；改写文本提供菜名字面/语义匹配信号。

    为何拼接而非只用改写文本：改写聚焦 1~2 个菜名后，若精排只看改写文本，类别型
    查询会被这几个菜名主导、其余同类菜被压低——"候选池完全相同、仅精排打分查询不同"
    的单变量对照中，改写式类别组 MRR 0.500、低于拼接式 0.583（详见评测记录）。
    """
    if rewritten and settings.RAG_RERANK_QUERY_REWRITE:
        return f"{query} {rewritten}"
    return query


def _merge_ranked_results(primary: List[Dict], secondary: List[Dict], top_k: int) -> List[Dict]:
    """
    双查询召回结果融合：原查询与改写查询两路召回列表经 RRF 合并。

    与混合检索共用同一套 RRF 机制（只看名次，避免两路分数量纲不可比）；
    原查询结果始终参与融合，改写只在其名次基础上补充新候选、或提升双路共同
    命中的候选，不会替换掉原查询的召回能力（"全量指标不退化"的结构性保障）。
    同一分块被两路同时召回时以原查询的结果记录为准（保真）。
    """
    if not secondary:
        return primary
    if not primary:
        return secondary

    def _key(r: Dict) -> str:
        return _chunk_key(r["content"], r["source_id"], r["source_type"])

    fused = _rrf_fuse(
        [[_key(r) for r in primary], [_key(r) for r in secondary]],
        k=settings.RAG_HYBRID_RRF_K,
    )[:top_k]
    lookup: Dict[str, Dict] = {}
    for r in secondary:
        lookup.setdefault(_key(r), r)
    for r in primary:
        lookup[_key(r)] = r
    return [lookup[key] for key in fused]


# 约束类查询判定：含明确预算金额（"预算100元""300块以内"）或用餐人数（"三个人""5人份"）
# 的查询。这类查询的检索信号在约束条件本身而非字面词项——BM25 关键词通道只会对
# "东北""家常"等泛类别词大面积字面命中，把同类无关菜推入前排、经 RRF 融合后挤掉
# 向量通道语义命中的确切菜谱（评测：约束组 R@12 明显回退即此成因，见 PRD.md 5.4 节）。
# 故约束类查询跳过关键词通道、退化为纯向量召回（RAG_HYBRID_CONSTRAINT_SKIP_KEYWORD）。
# 预算判定复用 _extract_budget 的严格正则（"5块排骨"等量词不误判、"30分钟"等时长不触发）。
# 判定基于查询文本，对改写查询同样成立的前提是"改写文本仍含该约束"：预算金额在
# _validate_rewrite 硬校验下必然保留、跳过必然生效；人数依赖提示词保留，若被改写
# 丢弃则改写路径不跳过、继续双通道（含具体菜名时 BM25 为正贡献，无回退证据）。
_SERVING_PATTERN = re.compile(
    r"[一两二三四五六七八九十\d]+\s*个?\s*人\s*(?:份|餐|食|吃)?"
)


def query_has_explicit_constraint(query: str) -> bool:
    """查询是否含明确的预算/人数约束 —— 混合召回跳过关键词通道的触发判定"""
    if not query:
        return False
    if _extract_budget(query) is not None:
        return True
    return bool(_SERVING_PATTERN.search(query))


def _single_query_recall(
    vs, query: str, top_k: int, filter_source_type: Optional[str], hybrid: bool,
    skip_kw_constraint: Optional[bool] = None,
) -> List[Dict]:
    """单查询召回段（混合检索或纯向量 + 多级降级兜底），即 rag_search 的原始实现。

    skip_kw_constraint：约束类查询是否跳过关键词通道（None 读配置，供评测对照）。
    """
    skip_flag = (
        settings.RAG_HYBRID_CONSTRAINT_SKIP_KEYWORD
        if skip_kw_constraint is None else skip_kw_constraint
    )
    if hybrid and skip_flag and query_has_explicit_constraint(query):
        # 约束类查询（预算/人数）：关键词通道无有效字面信号、负贡献，
        # 退化为纯向量召回（评测中 2/3 条预算查询由"相关菜在池"退化为 0 命中）
        logger.info(f"约束类查询跳过关键词通道，退化为纯向量召回: {query}")
        hybrid = False

    if hybrid:
        try:
            results = _hybrid_search(vs, query, top_k, filter_source_type)
        except Exception as e:
            logger.error(f"混合检索异常，退回纯向量链路: {e}")
        else:
            if results:
                return results
            # 双通道均已执行过：向量通道不再重复检索，直接走 metadata 关键词兜底
            logger.warning("混合检索无结果，切换为关键词兜底搜索")
            return _fallback_metadata_search(vs, query, top_k, filter_source_type)

    search_filter = None
    if filter_source_type:
        search_filter = {"source_type": filter_source_type}

    try:
        docs = vs.similarity_search(query, k=top_k, filter=search_filter)
    except Exception as e:
        logger.error(f"Chroma 向量搜索失败（将使用关键词兜底）: {e}")
        return _fallback_metadata_search(vs, query, top_k, filter_source_type)

    if not docs:
        logger.warning("向量搜索无结果，切换为关键词兜底搜索")
        return _fallback_metadata_search(vs, query, top_k, filter_source_type)

    results = []
    for doc in docs:
        meta = doc.metadata or {}
        results.append({
            "content": doc.page_content,
            "source_type": meta.get("source_type", ""),
            "source_id": meta.get("source_id", 0),
            "title": meta.get("title", ""),
            "tags": meta.get("tags", ""),
        })
    return results


def rag_search(query: str, top_k: int = None, filter_source_type: str = None,
               hybrid: Optional[bool] = None, rewrite: Optional[bool] = None,
               rewritten_query: Optional[str] = None,
               skip_kw_constraint: Optional[bool] = None) -> List[Dict]:
    """
    RAG 检索核心函数（查询改写 + 混合召回 + 多级降级容错）。

    【主流程】（RAG_HYBRID_SEARCH=true，默认）
      0. 可选查询改写（RAG_QUERY_REWRITE=true，默认）：查询不含实体词时经 LLM
         改写为含具体菜名/食材的检索表达，与原查询双路召回后 RRF 融合；
         未触发/失败/校验不过则静默回退原查询（见 plan_query_rewrite）
      1. 双路召回并行：向量语义检索（BGE-M3 + Chroma 余弦相似度）
         与 BM25 关键词检索，各取 top_k 个候选分块
      2. RRF 排名融合：score(d) = Σ 1/(k + rank_i(d))，只看名次不看分数，
         规避两路分数量纲不可比问题；融合后截断 top_k
      3. 可选按 source_type 过滤（两路通道过滤语义一致）
      4. 约束类查询（含预算金额/用餐人数）跳过关键词通道、退化为纯向量召回：
         约束词与"东北""家常"等泛类别词的字面命中会把同类无关菜推入前排，
         经融合后挤掉语义命中的确切菜谱（见 query_has_explicit_constraint）；
         改写查询若同样含该约束（改写保留预算信息）则一并跳过

    【降级链路】
      - 查询改写失败/超时/校验不过：回退原查询（不中断、不抛异常）
      - 任一召回通道失败：退化为单通道排序（不中断、不抛异常）
      - 混合检索双通道均无结果：直接走 metadata 关键词兜底，不重复向量检索
      - 混合检索整体异常/关闭：回退纯向量检索（原链路）
      - 纯向量也无结果：兜底 metadata + 关键词 n-gram 评分
      - 保证任何情况下都不会抛异常导致接口 500

    hybrid / rewrite 可显式覆盖配置（供评测对照实验使用）；
    缺省分别读 RAG_HYBRID_SEARCH / RAG_QUERY_REWRITE。
    skip_kw_constraint 控制约束类查询是否跳过关键词通道（None 读配置
    RAG_HYBRID_CONSTRAINT_SKIP_KEYWORD，供"修复前后"对照实验显式覆盖）。
    rewritten_query 用于注入已算好的改写结果（评测中每条查询只调一次 LLM，
    多个对照模式复用同一改写，避免重复调用引入抖动与成本）。
    返回每个结果包含 content（文档内容）、source_type、source_id、title、tags。
    """
    if top_k is None:
        top_k = settings.RAG_TOP_K
    if hybrid is None:
        hybrid = settings.RAG_HYBRID_SEARCH
    if rewritten_query is None and rewrite is None:
        rewrite = settings.RAG_QUERY_REWRITE
    if rewritten_query is None and rewrite:
        rewritten_query = plan_query_rewrite(query)

    vs = get_vectorstore()
    results = _single_query_recall(
        vs, query, top_k, filter_source_type, hybrid, skip_kw_constraint
    )

    # 改写查询二次召回：与原查询结果 RRF 融合（原查询召回能力始终保留）
    if rewritten_query and rewritten_query != query:
        try:
            extra = _single_query_recall(
                vs, rewritten_query, top_k, filter_source_type, hybrid,
                skip_kw_constraint,
            )
            results = _merge_ranked_results(results, extra, top_k)
        except Exception as e:
            logger.error(f"改写查询召回失败（沿用原查询结果）: {e}")
    return results


def _get_popular_recipe_ids(db, limit: int, exclude: Optional[Iterable[int]] = None) -> List[int]:
    """兜底候选：取已上架、未删除的热门菜谱（按收藏/浏览量降序）"""
    from app.models import Recipe
    excluded = list(exclude or [])
    q = db.query(Recipe.id).filter(
        Recipe.status == "approved",
        Recipe.is_deleted == 0,
    )
    if excluded:
        q = q.filter(Recipe.id.notin_(excluded))
    rows = q.order_by(
        Recipe.favorite_count.desc(),
        Recipe.view_count.desc(),
    ).limit(limit).all()
    return [r[0] for r in rows]


# 预算解析：识别"预算500 / 500元左右 / 300块以内 / 花150元"等表达。
# 注意"块"单独出现常为量词（"5块排骨""3块冰糖"），兜底模式只认"元"；
# "块"须搭配预算/花费语境或范围词，避免量词误判为货币。
_BUDGET_PATTERNS = [
    re.compile(r"预算\s*[是约大概为]?[约大概]{0,2}\s*(\d+)\s*(?:元|块|rmb)?", re.I),
    re.compile(r"(\d+)\s*(?:元|块)\s*(?:左右|上下|以[内下])"),
    re.compile(r"(?:花|花费|消费|价格|成本|预算)[^\d]{0,4}(\d+)\s*(?:元|块)", re.I),
    re.compile(r"(\d+)\s*元"),
]


def _extract_budget(text: str) -> Optional[int]:
    """从用户消息中提取预算金额（元），解析不到返回 None"""
    if not text:
        return None
    for pat in _BUDGET_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        try:
            v = int(m.group(1))
        except (TypeError, ValueError):
            continue
        if 0 < v < 100000:
            return v
    return None


def _build_rerank_document(recipe) -> str:
    """
    为精排模型拼装单道菜谱的紧凑描述文本（标题｜标签｜食材｜简介）。

    与喂给 LLM 的候选池格式保持同源信息，让精排"看到"的菜谱画像
    与最终上下文一致；控制长度以减小 rerank 请求载荷与延迟。
    """
    tags = "、".join(
        [t.tag.name for t in (recipe.tags or [])]
    ) if getattr(recipe, "tags", None) else ""
    ings = [
        f"{ri.ingredient.name}({ri.quantity or ''})"
        for ri in (getattr(recipe, "ingredients", None) or [])
        if getattr(ri, "ingredient", None)
    ][:6]
    parts = [recipe.title]
    if tags:
        parts.append(f"标签：{tags}")
    if ings:
        parts.append(f"食材：{'、'.join(ings)}")
    desc = (recipe.description or "").strip().replace("\n", " ")
    if desc:
        parts.append(f"简介：{desc[:80]}")
    return "｜".join(parts)


def _rerank_texts(query: str, documents: List[str]) -> Optional[List[float]]:
    """
    调用 Rerank API 对「查询-文本」对打分，返回与 documents 对齐的分数列表。

    供菜谱候选精排（_rerank_pool_scores）与知识锚点校验（knowledge_anchor_hit）
    共用同一套请求构造、响应校验与降级策略。以下任一情况返回 None：
      - 配置关闭（RERANK_ENABLED=false）或未配置 API Key
      - 文档为空
      - 请求超时 / 网络异常 / 接口返回格式非法
    """
    if not settings.RERANK_ENABLED:
        return None
    api_key = settings.rerank_api_key
    if not api_key:
        logger.warning("Rerank 未配置 API Key，跳过精排（降级为召回排序）")
        return None
    if not documents:
        return None

    try:
        resp = requests.post(
            settings.RERANK_API_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": settings.RERANK_MODEL,
                "query": query,
                "documents": documents,
                "top_n": len(documents),   # 全部候选都要打分（重排而非截断）
                "return_documents": False,
            },
            timeout=settings.RERANK_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list) or len(results) != len(documents):
            raise ValueError("精排结果数量与候选数量不一致")
        scores: List[Optional[float]] = [None] * len(documents)
        for item in results:
            if not isinstance(item, dict):
                raise ValueError("精排结果必须为对象")
            idx = item.get("index")
            score = item.get("relevance_score")
            if type(idx) is not int or not 0 <= idx < len(documents):
                raise ValueError("精排索引无效")
            if scores[idx] is not None:
                raise ValueError("精排索引重复")
            if type(score) not in (int, float) or not math.isfinite(score):
                raise ValueError("精排分数必须是有限数值")
            scores[idx] = float(score)
        if any(s is None for s in scores):
            raise ValueError("精排结果缺少部分候选分数")
        return scores
    except Exception as e:
        logger.warning(f"Rerank 精排失败，降级为召回排序: {e}")
        return None


def _rerank_pool_scores(
    query: str, pool: List[int], recipes: Dict[int, "Recipe"]
) -> Optional[Dict[int, float]]:
    """
    调用 Rerank API 对候选菜谱池做交叉编码精排（两阶段检索第二级）。

    入参 pool 为召回+去重后的有序菜谱 ID 列表，recipes 为 ID → 菜谱对象映射。
    将「查询 + 每道候选菜的紧凑描述」拼成文本对送 bge-reranker-v2-m3 逐对打分，
    返回 {菜谱ID: 相关度分}；按分数降序重排即得精排结果。

    【降级策略】以下任一情况返回 None，调用方自动退回召回原序，主链路不受影响：
      - 配置关闭（RERANK_ENABLED=false）或未配置 API Key
      - 候选不足 2 道（无重排意义）
      - 请求超时 / 网络异常 / 接口返回异常
    """
    if not settings.RERANK_ENABLED:
        return None

    if not settings.rerank_api_key:
        logger.warning("Rerank 未配置 API Key，跳过精排（降级为召回排序）")
        return None

    # 只精排前 RERANK_MAX_CANDIDATES 道（超出部分保持召回原序沉底）
    candidates = [rid for rid in pool if rid in recipes][
        : settings.RERANK_MAX_CANDIDATES
    ]
    if len(candidates) < 2:
        return None

    documents = [_build_rerank_document(recipes[rid]) for rid in candidates]
    scores = _rerank_texts(query, documents)
    if scores is None:
        return None
    # 可观测性：日志确认精排生效及重排规模（测试/排障时便于核对）
    logger.info(
        f"Rerank 精排生效：已对 {len(scores)} 道候选按相关度重排"
        f"（候选池共 {len(pool)} 道）"
    )
    return dict(zip(candidates, scores))


def _fusion_sorted_pool(
    pool: List[int], recipes: Dict[int, "Recipe"], scores: Dict[int, float],
    alpha: Optional[float] = None,
) -> List[int]:
    """
    分数融合排序：结合 Embedding 召回位置分与 Rerank 相关分，重排候选池。

    动机：双塔 Embedding 在菜名/食材等精确匹配上排序稳定；而交叉编码 reranker
    未经菜谱领域适配时，纯精排重排可能"推翻"粗排已有好序（把相关菜挤出前 K，
    导致 Recall/MRR 下降）。融合排序取两者之长：

        最终分 = α × rerank_score + (1-α) × recall_pos
        recall_pos = 1 / (送入精排的候选序号 + 1)（召回越靠前分越高）

    RERANK_ALPHA 控制权重：0=纯召回序（精排不生效），1=纯精排序（原行为），
    默认 0.5 让精排做微调——高相关度菜仍能上浮，但不会整体推翻粗排好序。

    未获得精排分数或超出精排上限的候选（热门兜底菜）保持沉底与原相对序。

    alpha 可显式传入覆盖配置（供参数扫描实验使用）；缺省读 RERANK_ALPHA。
    """
    if alpha is None:
        alpha = settings.RERANK_ALPHA
    if not scores or alpha <= 0:
        return pool
    if alpha >= 1:
        return sorted(pool, key=lambda rid: -scores.get(rid, float("-inf")))

    # 送入精排的候选顺序 = pool 召回序，作为位置分基准
    candidates = [rid for rid in pool if rid in recipes][
        : settings.RERANK_MAX_CANDIDATES
    ]
    pos_score = {rid: 1.0 / (i + 1) for i, rid in enumerate(candidates)}

    def _fusion_score(rid: int) -> float:
        if rid not in scores or rid not in pos_score:
            return float("-inf")
        return alpha * scores[rid] + (1 - alpha) * pos_score[rid]

    return sorted(pool, key=_fusion_score, reverse=True)


# 知识锚点检索的分块数：只做"库内是否确有对应知识"的校验，取小值控制延迟。
_ANCHOR_TOP_K = 8


def knowledge_anchor_hit(query: str) -> bool:
    """
    CAP-001 阶段 3：知识型问题的锚点检索校验。

    知识型分类后仅召回 cooking_note 心得分块（不注入上下文），经 Rerank 打分；
    最高分 >= AI_INTENT_ANCHOR_THRESHOLD 时说明库内确有覆盖该问题的知识，
    可升级回检索通道。锚点结果刻意不注入上下文，避免主题锚点被模型误当事实依据
    （这正是 CAP-001 的根因之一）。

    任何异常/无结果/精排不可用一律返回 False，保持知识通道，不影响主链路。
    """
    if not query or not query.strip():
        return False
    try:
        results = rag_search(
            query,
            top_k=_ANCHOR_TOP_K,
            filter_source_type="cooking_note",
            rewrite=False,   # 锚点校验不再触发一次改写 LLM 调用
        )
        texts = [r.get("content") or "" for r in results if r.get("content")]
        if not texts:
            return False
        scores = _rerank_texts(query, texts)
        if not scores:
            return False
        best = max(scores)
        logger.info(
            f"知识锚点校验：最高分 {best:.3f}"
            f"（阈值 {settings.AI_INTENT_ANCHOR_THRESHOLD}）"
        )
        return best >= settings.AI_INTENT_ANCHOR_THRESHOLD
    except Exception as e:
        logger.warning(f"知识锚点校验失败（保持知识通道）: {e}")
        return False


def build_recipe_pool_context(
    db,
    query: str,
    max_dishes: int = None,
    restriction_set=None,
    rewritten_query: Optional[str] = None,
    rewrite_precomputed: bool = False,
) -> str:
    """构建经可见性、忌口和预算处理的紧凑候选上下文；忌口全拒绝时仅返回安全说明。

    rewritten_query / rewrite_precomputed：意图分流（CAP-001 阶段 2）开启后，
    chat_stream 已通过一次合并 LLM 调用得到分类与改写结果；此时传
    rewrite_precomputed=True 直接复用（rewritten_query 可为 None），不再重复
    调用 plan_query_rewrite。默认 False 保持旧行为不变。
    """
    from app.utils.recipe_diet import filter_recipe_ids
    from app.models import Recipe, RecipeTag, RecipeIngredient
    from sqlalchemy.orm import joinedload, selectinload

    if max_dishes is None:
        max_dishes = settings.RAG_CHAT_MAX_DISHES
    recall_k = settings.RAG_CHAT_RECALL_K

    # 查询改写前置到池构建（改写文本随后用作精排打分查询，见 _effective_rerank_query）；
    # 结果注入 rag_search 并置 rewrite=False，避免其内部重复触发一次 LLM 调用
    if rewrite_precomputed:
        pass  # 调用方已完成合并分析，可能改写为 None，不再重复调用 LLM
    elif settings.RAG_QUERY_REWRITE:
        rewritten_query = plan_query_rewrite(query)
    else:
        rewritten_query = None

    # ---- 1) 候选池：向量召回 + 热门兜底补足（①②）----
    # 最外层兜底：rag_search 内部各通道已有降级，但 get_vectorstore() 初始化失败
    # （磁盘损坏/占用）等会穿透到这里——不追加这层 try，整轮对话会以错误收尾；
    # 吞掉后走下方热门兜底，对话退化为"基于热门菜推荐"而非直接不可用
    try:
        results = rag_search(query, top_k=recall_k, filter_source_type="recipe",
                             rewrite=False, rewritten_query=rewritten_query)
    except Exception as e:
        logger.error(f"RAG 召回整体失败（降级为热门兜底）: {e}")
        results = []
    pool: List[int] = []
    seen: set = set()
    for r in results:
        rid = r.get("source_id")
        if rid and rid not in seen:
            seen.add(rid)
            pool.append(rid)
    # 向量库可能残留待审核/已删除内容：先校验召回 ID 的可见性，
    # 避免无效 ID 占满候选池、挤掉后面的热门兜底
    if pool:
        visible_ids = {
            rid for (rid,) in db.query(Recipe.id).filter(
                Recipe.id.in_(pool),
                Recipe.status == "approved",
                Recipe.is_deleted == 0,
            ).all()
        }
        pool = [rid for rid in pool if rid in visible_ids]
    # 召回为空/过少 → 用热门菜谱补齐，保证有可锚定的库内菜
    if len(pool) < max_dishes:
        fill = _get_popular_recipe_ids(
            db, limit=max_dishes + 16, exclude=set(pool)
        )
        for rid in fill:
            if rid not in seen:
                seen.add(rid)
                pool.append(rid)
            if len(pool) >= max_dishes + 8:  # 预留忌口过滤腾挪空间
                break
    if not pool:
        return ""

    # ---- 1.5) Rerank 精排：按语义相关度重排候选池（①.5）----
    # 菜谱对象在这里加载一次，供精排打分与后续拼上下文共用；
    # joinedload/selectinload 预加载标签与食材链路，避免精排文档构建与
    # 上下文拼接时逐菜谱惰性加载（N+1：每轮对话数百条 SQL → 3 条）。
    # 精排失败返回 None → 跳过重排，pool 保持召回原序（降级）。
    recipes = {
        r.id: r for r in db.query(Recipe)
        .options(
            joinedload(Recipe.tags).joinedload(RecipeTag.tag),
            selectinload(Recipe.ingredients).joinedload(RecipeIngredient.ingredient),
        )
        .filter(
            Recipe.id.in_(pool),
            Recipe.status == "approved",
            Recipe.is_deleted == 0,
        )
        .all()
    }
    # 二次校验：池中只保留实际加载到的可见菜谱
    pool = [rid for rid in pool if rid in recipes]
    if not pool:
        return ""
    rerank_scores = _rerank_pool_scores(
        _effective_rerank_query(query, rewritten_query), pool, recipes
    )
    # fusion_applied：精排拿到分数且权重 > 0 才算融合生效。
    # α=0 时即使精排成功也不改变排序（含预算组内成本升序），保证
    # "RERANK_ALPHA=0" 与 "关闭精排" 的链路行为完全一致（评测基线可比）。
    fusion_applied = bool(rerank_scores) and settings.RERANK_ALPHA > 0
    if fusion_applied:
        # 分数融合排序：embedding 召回位置分 + rerank 相关分加权，
        # 精排只微调不推翻粗排好序（RERANK_ALPHA=0 纯召回序，=1 纯精排序）
        pool = _fusion_sorted_pool(pool, recipes, rerank_scores)

    notes: List[str] = []
    restrict_list = sorted(restriction_set) if restriction_set else []
    if restrict_list:
        allowed_set = filter_recipe_ids(db, pool, restriction_set)
        pool = [rid for rid in pool if rid in allowed_set]
        if not pool:
            # 候选全部触忌口 → 安全优先于"不空池"：绝不把触忌口的菜交还给模型
            # （模型可能漏看备注、用户可能忽略提示），返回仅含安全说明的上下文，
            # 由模型明确拒绝推荐，而不是"推荐并附备注"
            return (
                "（检索到的候选菜谱全部触碰用户忌口/过敏原"
                f"（{', '.join(restrict_list)}），出于安全考虑已全部剔除。）\n"
                "请明确告知用户：当前菜谱库中没有不触碰其忌口/过敏原的安全候选，"
                "本次不做菜品推荐；不要罗列或暗示任何含相关食材的菜，也不要编造"
                "库外菜名。可建议用户调整忌口设置或更换需求后重试。"
            )
    if not pool:
        return ""

    # ---- 3) 预算感知排序：预算内靠前，超预算靠后（②）----
    budget = _extract_budget(query)
    if budget is not None:
        def _cost(rid: int) -> float:
            r = recipes.get(rid)
            return float(r.estimated_cost) if r and r.estimated_cost else float("inf")

        in_ids = [rid for rid in pool if _cost(rid) <= budget]
        over_ids = [rid for rid in pool if _cost(rid) > budget]
        if fusion_applied:
            # 融合生效：预算分组依旧优先，组内保持融合相关度序
            pool = in_ids + over_ids
        else:
            # 未融合（关闭/α=0/降级）：保持原逻辑，组内按成本升序
            pool = sorted(in_ids, key=_cost) + sorted(over_ids, key=_cost)
        notes.append(
            f"用户预算约为 {budget} 元。请在不超过预算的前提下尽量用足预算"
            f"（总价建议达约 {int(budget * 0.9)}~{budget} 元），"
            "可通过多选几道菜、或优先选用库内成本更高的合理搭配来丰盛菜单；"
            "总价只依据上表标注的成本逐道累计，不要自估。"
        )

    # ---- 4) 取前 max_dishes 道（菜谱对象已在 1.5 步加载）----
    pool = pool[:max_dishes]

    # ---- 5) 拼紧凑文本（信息密度优先，不粘贴冗长步骤）----
    lines = []
    for i, rid in enumerate(pool, 1):
        r = recipes.get(rid)
        if r is None:
            continue
        tags = "、".join(
            [t.tag.name for t in (r.tags or [])]
        ) if getattr(r, "tags", None) else ""
        ings = [
            f"{ri.ingredient.name}({ri.quantity or ''})"
            for ri in (getattr(r, "ingredients", None) or [])
            if getattr(ri, "ingredient", None)
        ][:6]
        cost = f"{r.estimated_cost}元" if r.estimated_cost else "待定"
        desc = (r.description or "").strip().replace("\n", " ")
        if len(desc) > 60:
            desc = desc[:60] + "…"
        lines.append(
            f"菜{i}｜{r.title}｜成本：{cost}\n"
            f"食材：{'、'.join(ings) if ings else '—'}\n"
            f"标签：{tags if tags else '—'}\n"
            f"简介：{desc if desc else '—'}"
        )
    body = "\n\n".join(lines)
    if notes:
        body += "\n\n" + "\n".join(notes)
    return body


def _get_checkpoint_path() -> str:
    """获取断点文件绝对路径"""
    if os.path.isabs(settings.CHROMA_PERSIST_DIR):
        persist_dir = settings.CHROMA_PERSIST_DIR
    else:
        persist_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), settings.CHROMA_PERSIST_DIR
        )
    os.makedirs(persist_dir, exist_ok=True)
    checkpoint = settings.RAG_CHECKPOINT_FILE
    if os.path.isabs(checkpoint):
        return checkpoint
    return os.path.join(persist_dir, os.path.basename(checkpoint))


def _load_checkpoint_ids() -> set:
    """加载已完成的文档 ID 集合"""
    path = _get_checkpoint_path()
    if not os.path.exists(path):
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return set(data.get("done_ids", []))
    except Exception as e:
        logger.warning(f"加载 checkpoint 失败: {e}，将重新全量重建")
        return set()


def _save_checkpoint_ids(done_ids: set):
    path = _get_checkpoint_path()
    temporary_path = path + ".tmp"
    with open(temporary_path, "w", encoding="utf-8") as f:
        json.dump({"done_ids": sorted(done_ids)}, f, ensure_ascii=False, indent=2)
    os.replace(temporary_path, path)


def _clear_checkpoint():
    path = _get_checkpoint_path()
    if os.path.exists(path):
        os.remove(path)


def rebuild_vectorstore(db_session=None, resume: bool = True):
    """串行分批 upsert，全部成功后才清理过期分块；失败保留断点。"""
    if db_session is None:
        return
    with _vs_write_lock:
        try:
            _rebuild_vectorstore(db_session, resume)
        except Exception:
            logger.exception("向量库重建未完成，保留旧分块和已有断点")
            raise
        finally:
            _invalidate_kw_index()


def _rebuild_vectorstore(db_session, resume):
    from app.models import Recipe, CookingNote, RecipeTag, RecipeIngredient
    from sqlalchemy.orm import joinedload, selectinload

    vs = get_vectorstore()
    embedding_model = _get_embedding_model()
    existing_ids = set(vs._collection.get(
        where={"source_type": {"$in": ["recipe", "cooking_note"]}}, include=[],
    )["ids"])
    if resume:
        done_ids = _load_checkpoint_ids() & existing_ids
    else:
        _clear_checkpoint()
        done_ids = set()

    target_ids = set()
    pending_texts = []
    pending_metadatas = []
    pending_ids = []

    # 菜谱
    recipes = (
        db_session.query(Recipe)
        .options(
            joinedload(Recipe.tags).joinedload(RecipeTag.tag),
            selectinload(Recipe.ingredients).joinedload(RecipeIngredient.ingredient),
            selectinload(Recipe.steps),
        )
        .filter(Recipe.status == "approved", Recipe.is_deleted == 0)
        .all()
    )
    for recipe in recipes:
        text = _build_recipe_text(recipe)
        chunks = _text_splitter.split_text(text)
        tags_str = "、".join([t.tag.name for t in recipe.tags]) if recipe.tags else ""
        for i, chunk in enumerate(chunks):
            doc_id = f"recipe_{recipe.id}_{i}"
            target_ids.add(doc_id)
            if doc_id in done_ids:
                continue
            pending_texts.append(chunk)
            pending_metadatas.append({
                "source_type": "recipe",
                "source_id": recipe.id,
                "title": recipe.title,
                "tags": tags_str,
            })
            pending_ids.append(doc_id)

    # 烹饪心得
    notes = db_session.query(CookingNote).filter(
        CookingNote.is_public == 1,
        CookingNote.is_deleted == 0,
    ).all()
    for note in notes:
        text = _build_note_text(note)
        chunks = _text_splitter.split_text(text)
        for i, chunk in enumerate(chunks):
            doc_id = f"note_{note.id}_{i}"
            target_ids.add(doc_id)
            if doc_id in done_ids:
                continue
            pending_texts.append(chunk)
            pending_metadatas.append({
                "source_type": "cooking_note",
                "source_id": note.id,
                "title": note.title,
                "tags": "",
            })
            pending_ids.append(doc_id)

    batch_size = settings.RAG_EMBEDDING_BATCH_SIZE
    if batch_size <= 0:
        batch_size = len(pending_ids) or 1
    done_ids.intersection_update(target_ids)
    for start in range(0, len(pending_ids), batch_size):
        end = start + batch_size
        batch_ids = pending_ids[start:end]
        batch_texts = pending_texts[start:end]
        embeddings = embedding_model.embed_documents(batch_texts)
        vs._collection.upsert(
            embeddings=embeddings, documents=batch_texts,
            metadatas=pending_metadatas[start:end], ids=batch_ids,
        )
        done_ids.update(batch_ids)
        _save_checkpoint_ids(done_ids)
        _invalidate_kw_index()
        logger.info(f"向量库重建进度：{min(end, len(pending_ids))}/{len(pending_ids)}")

    # 清理失败也保留断点，重试只需完成尾部清理，不必再次调用 Embedding。
    stale_ids = sorted(existing_ids - target_ids)
    if stale_ids:
        vs._collection.delete(ids=stale_ids)
    _clear_checkpoint()
    logger.info(f"向量库重建完成：本次共编码 {len(pending_ids)} 个文档块")