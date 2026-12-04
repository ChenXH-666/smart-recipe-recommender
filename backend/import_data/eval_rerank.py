"""
Rerank 精排评测脚本 v6 —— 论文实验：召回模式（向量/混合/约束跳过/查询改写）× 融合权重 α 扫描

遵循 rag-eval 科研评测规范（.trae/skills/rag-eval）：
  - 基线 + 消融 + 参数敏感性三合一：
      召回模式 ∈ {vector: 纯向量召回（原链路）,
                  hybrid: 混合召回（向量+BM25，RRF 融合）,
                  hybrid_fix: 混合召回 + 约束类查询跳过关键词通道（修复约束组回退）,
                  hybrid_rw: 混合召回 + 查询改写（无实体词查询经 LLM 改写后双查询召回 RRF 融合）,
                  hybrid_rw_fix: 混合召回 + 查询改写 + 约束跳过（修复约束组回退）,
                  hybrid_rw_fix_rq: 混合召回 + 查询改写 + 约束跳过 + 改写式精排（精排查询=改写文本，消融对照）,
                  hybrid_rw_fix_rqm: 混合召回 + 查询改写 + 约束跳过 + 拼接式精排（精排查询=原查询＋改写文本，生产默认全链路）,
                  hyde: HyDE 基线（LLM 生成假设答案 → 假设答案嵌入 → 纯向量召回 → 统一截断评测；
                        不在默认模式内，须显式 --modes 指定）}
      α ∈ {0, 0.3, 0.5, 0.7, 1.0}，α=0 即纯召回排序基线，α=1 即纯精排消融，中间为融合。
  - 同池复用：按实际召回参数缓存有序池与菜谱快照；仅精排查询不同的模式共享召回。
  - 同分复用：按实际精排查询、有序池及文档快照缓存分数，各 α 在本地重算；
    查询改写同样每条查询只调 1 次 LLM，所有模式共用同一改写结果；
    不同召回模式产出**相同候选池**时复用同一份精排结果（如约束跳过模式与纯向量模式
    在约束查询上池完全一致），避免精排 API 抖动污染对照（同分复用原则的延伸）；
    改写式精排（_rq 模式）因精排查询不同，与其它模式不复用。
  - 分层汇报：全量平均 + 命中子集（相关菜已进候选池的查询）+ 按查询类型分组，
    把"第一级召回失败"与"排序质量差"两类问题分开。
  - 论文输出：结果同时打印并保存为 Markdown（可直接粘进论文）与 JSON（复算用），
    并附"查询改写记录"（触发与否 / 改写文本 / LLM 耗时，作为改写效果的直接证据）。
  - 数据一致性：文档/论文引用时**以同一次运行的结果为准**。默认一次跑完全部召回模式，
    输出文件即为该批数据。跨运行存在精排服务打分抖动：全量指标约 ±0.05，仅 3~6 条
    查询的分组指标可达 ±0.1（实测同一配置的全量 R@12 在 0.688~0.738 间波动），
    故不同日期的结果不应混用，也不宜据小组指标的微小差值下结论。

用法（先 conda activate food；须访问真实 Chroma 与 SiliconFlow/LLM，须先停后端）：
    cd backend
    python import_data/eval_rerank.py --dump-titles          # 打印库内菜名（标注辅助）
    python import_data/eval_rerank.py                        # 全模式实验（默认含修复对照）
    python import_data/eval_rerank.py -k 12                  # 改截断 K
    python import_data/eval_rerank.py --alphas 0,0.5         # 只跑部分 α
    python import_data/eval_rerank.py --modes vector,hybrid   # 只跑旧对照（复现历史结果）
    python import_data/eval_rerank.py --modes vector,hybrid,hybrid_fix --out-prefix eval_constraint
                                                              # 约束回退修复对照实验
    python import_data/eval_rerank.py --modes hybrid,hybrid_rw --out-prefix eval_rewrite
                                                              # 混合召回 vs 查询改写对照
    python import_data/eval_rerank.py --diagnose --out-prefix eval_scenario
                                                              # 阶段诊断：逐条输出相关菜在通道/
                                                              # 单查询RRF/双查询融合/池/精排的名次
    python import_data/eval_rerank.py --out-prefix eval_hybrid  # 指定输出文件名前缀
    python import_data/eval_rerank.py --split dev            # 只跑 dev 划分（条目 split 字段，缺省计 dev）
    python import_data/eval_rerank.py --cases queries50.json --split test \
        --modes vector,hybrid_rw_fix_rqm,hyde                # test 集一次性报告（含 HyDE 基线）
    # 使用 --split / hyde 模式 / 外部 --cases 且未显式指定 --out-prefix 时，输出前缀
    # 自动带运行日期与配置名（如 eval_rerank_20261202_1530_test_hyde），绝不覆盖旧存档。

评测集格式（category ∈ exact/cuisine/scenario/budget；split ∈ dev/test，缺省计 dev）：
    [{"category": "exact", "query": "...", "relevant_titles": ["..."], "split": "dev"}]

指标：Recall@K / MRR / NDCG@K / 池命中数。K 默认取生产候选池上限
（RAG_CHAT_MAX_DISHES），保证评测与线上链路一致。
"""

import sys
import json
import math
import time
import argparse
import logging
import hashlib
import requests
from copy import deepcopy
from contextlib import ExitStack
from pathlib import Path
from datetime import datetime

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from app.config import get_settings
from app.database import SessionLocal
from app.models import Recipe
from app.services.rag_service import (
    rag_search,
    get_vectorstore,
    _single_query_recall,
    _merge_ranked_results,
    _bm25_keyword_search,
    _rerank_pool_scores,
    _build_rerank_document,
    _fusion_sorted_pool,
    _get_popular_recipe_ids,
    _extract_budget,
    plan_query_rewrite,
    query_has_library_entity,
    REWRITE_MIN_ENTITY_LEN,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("eval_rerank")
settings = get_settings()

DEFAULT_CASES = Path(__file__).parent / "eval_rerank_cases.json"

# 参数敏感性扫描点：0=基线（纯召回序），1=纯精排（消融），中间=融合
DEFAULT_ALPHAS = [0.0, 0.3, 0.5, 0.7, 1.0]

# 召回模式：vector=纯向量（原链路），hybrid=混合召回（向量+BM25，RRF 融合），
# hybrid_fix=混合召回+约束类查询跳过关键词通道（修复约束组回退），
# hybrid_rw=混合召回+查询改写（改写查询与原查询双路召回，RRF 融合），
# hybrid_rw_fix=混合召回+查询改写+约束跳过（生产默认全链路），
# hybrid_rw_fix_rq=精排打分查询取改写文本（消融对照），
# hybrid_rw_fix_rqm=精排打分查询取「原查询＋改写文本」拼接（场景查询修复，生产默认）
DEFAULT_MODES = ["vector", "hybrid", "hybrid_rw", "hybrid_fix", "hybrid_rw_fix",
                 "hybrid_rw_fix_rq", "hybrid_rw_fix_rqm"]

# 模式 → rag_search 参数（skip_kw_constraint 显式传入保证对照不受环境配置影响）
# rerank_query：精排打分查询来源——"rewritten"=改写文本（消融）、"merged"=原查询＋改写文本（生产）
MODE_CONFIG = {
    "vector": {"hybrid": False},
    "hybrid": {"hybrid": True, "skip_kw_constraint": False},
    "hybrid_fix": {"hybrid": True, "skip_kw_constraint": True},
    "hybrid_rw": {"hybrid": True, "skip_kw_constraint": False, "rewrite": True},
    "hybrid_rw_fix": {"hybrid": True, "skip_kw_constraint": True, "rewrite": True},
    "hybrid_rw_fix_rq": {"hybrid": True, "skip_kw_constraint": True, "rewrite": True,
                         "rerank_query": "rewritten"},
    "hybrid_rw_fix_rqm": {"hybrid": True, "skip_kw_constraint": True, "rewrite": True,
                          "rerank_query": "merged"},
    # HyDE 基线：假设答案嵌入后纯向量召回；精排/融合/预算/截断与其余模式共用同一链路，
    # 精排打分查询仍用原查询（HyDE 只替换召回文本，不改变下游评测口径）。
    "hyde": {"hybrid": False, "hyde": True},
}

CATEGORY_CN = {
    "exact": "精确型（菜名）",
    "cuisine": "类别型（菜系/主题）",
    "scenario": "场景意图型",
    "budget": "约束型（预算）",
}

MODE_CN = {
    "vector": "纯向量召回",
    "hybrid": "混合召回（向量+BM25，RRF）",
    "hybrid_fix": "混合召回+约束跳过（修复）",
    "hybrid_rw": "混合召回+查询改写（双查询 RRF）",
    "hybrid_rw_fix": "混合召回+查询改写+约束跳过",
    "hybrid_rw_fix_rq": "混合召回+查询改写+约束跳过+改写式精排（对照）",
    "hybrid_rw_fix_rqm": "混合召回+查询改写+约束跳过+拼接式精排（生产默认）",
    "hyde": "HyDE 基线（假设答案嵌入→向量召回）",
}


# ------------------------------ 检索质量指标 ------------------------------

def recall_at_k(ranked: list, relevant: set, k: int) -> float:
    if not relevant:
        return 0.0
    return len(set(ranked[:k]) & relevant) / len(relevant)


def mrr(ranked: list, relevant: set) -> float:
    for i, item in enumerate(ranked, 1):
        if item in relevant:
            return 1.0 / i
    return 0.0


def ndcg_at_k(ranked: list, relevant: set, k: int) -> float:
    dcg = sum(
        1.0 / math.log2(i + 1)
        for i, item in enumerate(ranked[:k], 1)
        if item in relevant
    )
    ideal_hits = min(len(relevant), k)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1))
    return dcg / idcg if idcg > 0 else 0.0


def evaluate_ordering(ranked_ids: list, id2title: dict, relevant_ids: set, k: int) -> dict:
    ranked = [id2title[rid] for rid in ranked_ids if rid in id2title]
    relevant = {id2title[rid] for rid in relevant_ids if rid in id2title}
    return {
        "recall": recall_at_k(ranked, relevant, k),
        "mrr": mrr(ranked, relevant),
        "ndcg": ndcg_at_k(ranked, relevant, k),
        "hits": len(set(ranked) & relevant),
        "rel_total": len(relevant),
    }


# ------------------------------ 生产链路复现 ------------------------------

def get_base_pool(query: str, db, hybrid: bool = False, rewritten_query: str = None,
                  skip_kw_constraint: bool = None, recall_query: str = None):
    """第一级：召回 + 去重 + 热门兜底（与生产 build_recipe_pool_context 一致）。

    hybrid=False 走纯向量召回（原链路）；hybrid=True 走混合召回
    （向量 + BM25 双通道，RRF 融合）—— 通过 rag_search 的 hybrid 参数
    显式控制，不受 RAG_HYBRID_SEARCH 环境配置影响，保证对照实验可比。

    rewritten_query 非空时，按生产链路执行"改写查询二次召回 + 双查询 RRF 融合"；
    改写文本由调用方每条查询只计算一次并注入（rewrite=False 保证不重复触发 LLM）。

    skip_kw_constraint 显式控制约束类查询（预算/人数）是否跳过关键词通道
    （None=读配置）；对照实验用 True/False 区分"修复前/后"，不受环境配置影响。

    recall_query 非空时仅替换送入召回的文本（HyDE 假设答案）；预算提取、精排打分
    与指标计算仍使用原 query，保证各模式下游评测口径一致。缺省 None 行为不变。

    返回 (pool, recipes)；pool 为召回原序的菜谱 ID 列表（不被后续排序修改）。
    """
    try:
        results = rag_search(
            recall_query if recall_query is not None else query,
            top_k=settings.RAG_CHAT_RECALL_K,
            filter_source_type="recipe", hybrid=hybrid,
            rewrite=False, rewritten_query=rewritten_query,
            skip_kw_constraint=skip_kw_constraint,
        )
    except Exception as exc:
        logger.error("评测召回失败（降级为热门兜底）: %s", type(exc).__name__)
        results = []
    pool, seen = [], set()
    for r in results:
        rid = r.get("source_id")
        if rid and rid not in seen:
            seen.add(rid)
            pool.append(rid)
    # 先过滤残留的隐藏/删除/不存在 ID，不能让它们挤占热门兜底额度。
    if pool:
        visible_ids = {
            rid for (rid,) in db.query(Recipe.id).filter(
                Recipe.id.in_(pool),
                Recipe.status == "approved",
                Recipe.is_deleted == 0,
            ).all()
        }
        pool = [rid for rid in pool if rid in visible_ids]

    if len(pool) < settings.RAG_CHAT_MAX_DISHES:
        fill = _get_popular_recipe_ids(
            db, limit=settings.RAG_CHAT_MAX_DISHES + 16, exclude=set(pool)
        )
        for rid in fill:
            if rid not in seen:
                seen.add(rid)
                pool.append(rid)
            if len(pool) >= settings.RAG_CHAT_MAX_DISHES + 8:
                break

    # 与生产一致预加载标签/食材链路，避免精排文档构建时的 N+1 惰性查询
    recipes = _load_recipes(db, pool)
    # 热门补齐和最终加载之间也可能下架；精排与指标中都不能残留不可见 ID。
    pool = [rid for rid in pool if rid in recipes]
    return pool, recipes


def _load_recipes(db, pool: list) -> dict:
    """按池内 ID 预加载菜谱对象（joinedload 标签/食材链路，避免精排文档构建 N+1）"""
    from app.models import RecipeTag, RecipeIngredient
    from sqlalchemy.orm import joinedload, selectinload
    return {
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


def finalize_pool(query: str, pool: list, recipes: dict, scores, alpha: float,
                  limit: int = None) -> list:
    """第二级（按指定 α）：分数融合 → 预算分组 → 截断前 K（与生产一致）。

    生产分支语义：融合生效（有分数且 α>0）→ 预算分组组内保持融合相关度序；
    未融合（scores 为 None 或 α=0）→ 组内按成本升序（与生产基线一致，
    保证实验 α=0 行完全等于"关闭精排"的线上行为）。

    limit 缺省取生产上限 RAG_CHAT_MAX_DISHES；诊断模式传 len(pool) 可拿未截断全序。
    """
    applied = bool(scores) and alpha > 0
    p = list(pool)
    if applied:
        p = _fusion_sorted_pool(p, recipes, scores, alpha=alpha)

    budget = _extract_budget(query)
    if budget is not None:
        def _cost(rid: int) -> float:
            r = recipes.get(rid)
            return float(r.estimated_cost) if r and r.estimated_cost else float("inf")

        in_ids = [rid for rid in p if _cost(rid) <= budget]
        over_ids = [rid for rid in p if _cost(rid) > budget]
        if applied:
            p = in_ids + over_ids
        else:
            p = sorted(in_ids, key=_cost) + sorted(over_ids, key=_cost)

    return p[: (limit if limit is not None else settings.RAG_CHAT_MAX_DISHES)]


# ------------------------------ HyDE 基线（假设答案召回） ------------------------------

# HyDE（Hypothetical Document Embeddings）：先让 LLM 写一段"假设的菜谱库文档"，
# 再嵌入该文档做纯向量召回，缓解口语化查询与库内文档的语义鸿沟。
# 假设答案允许含库内不存在的菜名——它只作为检索向量使用，不进入生成上下文，
# 也不参与忌口/预算规则；每次生成的全文均写入存档（hyde_records）以供复核。
HYDE_SYSTEM_PROMPT = (
    "你是菜谱知识库的文档撰写器。给定用户的做菜需求，写一段假设的菜谱库文档片段，"
    "使其在语义上能够回答该需求：给出 1~3 道最可能符合需求的中国家常菜菜名、"
    "主要食材、口味与做法特点，并说明适合的场景或预算。"
    "只输出这段文档正文本身（80~200 字），不要解释、不要标题、不要列表符号。"
    "菜名应为常见中式家常菜，允许与真实库内菜名不同。"
)
HYDE_TEMPERATURE = 0.2      # 与查询改写一致：稳定可复现，不做发散创作
HYDE_MAX_TOKENS = 256
HYDE_TIMEOUT = 30           # 假设答案比改写长，超时放宽到 30s（嵌入调用同量级）
HYDE_MAX_CHARS = 600        # 截断上限，约束嵌入输入长度


def _call_hyde_llm(query: str) -> str:
    """调用 LLM 生成一段假设答案（OpenAI 兼容 /chat/completions，同步 requests）。

    与查询改写/对话链路共用 LLM 配置；mimo 传 thinking.type=disabled 关闭推理链。
    失败抛异常，由 plan_hyde 统一兜底为原查询向量召回。
    """
    url = settings.LLM_BASE_URL.rstrip("/") + "/chat/completions"
    payload = {
        "model": settings.LLM_MODEL,
        "messages": [
            {"role": "system", "content": HYDE_SYSTEM_PROMPT},
            {"role": "user", "content": f"用户需求：{query}"},
        ],
        "temperature": HYDE_TEMPERATURE,
        "max_tokens": HYDE_MAX_TOKENS,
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
        timeout=HYDE_TIMEOUT,
    )
    resp.raise_for_status()
    choices = (resp.json().get("choices") or [])
    if not choices:
        return ""
    return (choices[0].get("message") or {}).get("content") or ""


def plan_hyde(query: str) -> dict:
    """每条查询只生成一次假设答案，所有 α 复用；失败/未配置时回退原查询向量召回。

    返回记录字典（answer 为 None 表示回退），全文与耗时均入存档。
    """
    t0 = time.perf_counter()
    record = {"query": query, "answer": None, "status": "", "latency_ms": 0.0}
    if not settings.LLM_API_KEY:
        record["status"] = "未配置 LLM Key，回退原查询向量召回"
    else:
        try:
            answer = _call_hyde_llm(query).strip()[:HYDE_MAX_CHARS]
        except Exception as exc:
            record["status"] = f"生成失败（{type(exc).__name__}），回退原查询向量召回"
        else:
            if answer:
                record["answer"] = answer
                record["status"] = "假设答案生成成功"
            else:
                record["status"] = "输出为空，回退原查询向量召回"
    record["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return record


# ------------------------------ 阶段诊断（--diagnose） ------------------------------

def _recipe_rank(results: list, rid: int) -> int:
    """有序结果中目标菜谱「按菜谱去重」后的名次（1 起；未出现返回 0）"""
    seen, rank = set(), 0
    for r in results:
        sid = r.get("source_id")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        rank += 1
        if sid == rid:
            return rank
    return 0


def _chunk_rank(results: list, rid: int) -> int:
    """有序结果中目标菜谱首个分块的名次（chunk 级，1 起；未出现返回 0）"""
    for i, r in enumerate(results, 1):
        if r.get("source_id") == rid:
            return i
    return 0


def _fmt_rank(v: int) -> str:
    return str(v) if v else "—"


def _fmt_score(scores, pool: list, rid: int) -> str:
    if rid not in pool:
        return "—"
    if not scores:
        return "降级"
    s = scores.get(rid)
    return f"{s:.4f}" if s is not None else "未打分(>32)"


def _vector_channel_results(vs, query: str, top_k: int) -> list:
    """向量通道原始结果（与 _hybrid_search 内调用一致，供通道级名次诊断）"""
    try:
        docs = vs.similarity_search(query, k=top_k, filter={"source_type": "recipe"})
    except Exception as e:
        logger.error(f"诊断-向量通道失败: {e}")
        return []
    return [
        {
            "content": d.page_content,
            "source_type": (d.metadata or {}).get("source_type", ""),
            "source_id": (d.metadata or {}).get("source_id", 0),
        }
        for d in docs
    ]


def run_diagnose(db, args, cases: list, id2title: dict, title2id: dict, k: int,
                 metadata: dict = None) -> None:
    """
    逐阶段诊断（只读）：还原每道相关菜在检索链路中的名次变化路径——
    向量/BM25 通道 → 单查询 RRF → 双查询融合（未截断全序）→ 40 池去重 →
    精排（原查询 / 改写查询两种打分视角）→ 融合终序（α=0.5）。

    复用生产同款函数、不改生产代码：单查询召回用 _single_query_recall，
    双查询融合用 _merge_ranked_results（top_k 放大到 10**6 即得生产截断前的全序）。
    名次均为「按菜谱去重」后的菜谱级名次（融合列另附 chunk 级名次），
    定位"相关菜在哪一步丢失"（通道漏召 / 融合挤占 / 池截断 / 精排未打分）。
    结果落盘 {out_prefix}_diagnose.md/.json。
    """
    vs = get_vectorstore()
    recall_k = settings.RAG_CHAT_RECALL_K
    alpha = 0.5
    records = []
    lines = [
        f"# 检索阶段诊断（自动生成：{datetime.now().strftime('%Y-%m-%d %H:%M')}）",
        "",
        f"生产链路复现：混合召回（向量+BM25，RRF k={settings.RAG_HYBRID_RRF_K}）"
        f"＋约束跳过（读配置）＋查询改写（触发才调 LLM）；召回上限 {recall_k} 分块、"
        f"精排上限 {settings.RERANK_MAX_CANDIDATES} 道、终序 α={alpha}。",
        "名次口径：除「融合全序」列注明 chunk 级外，其余均为按菜谱去重后的菜谱级名次"
        "（chunk=同菜多分块未折叠；菜谱=折叠后）；「—」=该阶段未出现。",
        "",
    ]

    for case in cases:
        query = case["query"]
        category = case.get("category", "")
        relevant_ids = []
        for title in case.get("relevant_titles", []):
            rid = title2id.get(title)
            if rid is None:
                logger.warning(f"诊断标注菜名不在库内，已忽略：{title}")
            else:
                relevant_ids.append(rid)
        if not relevant_ids:
            continue

        triggered = not query_has_library_entity(query)
        rewritten = plan_query_rewrite(query)

        primary = _single_query_recall(vs, query, recall_k, "recipe", True)
        secondary = (
            _single_query_recall(vs, rewritten, recall_k, "recipe", True)
            if rewritten else []
        )
        v_primary = _vector_channel_results(vs, query, recall_k)
        kw_primary = _bm25_keyword_search(vs, query, recall_k, "recipe")
        v_secondary = _vector_channel_results(vs, rewritten, recall_k) if rewritten else []
        kw_secondary = (
            _bm25_keyword_search(vs, rewritten, recall_k, "recipe") if rewritten else []
        )

        # 双查询融合：生产在融合后即截断 recall_k，此处放大 top_k 取未截断全序
        fused_full = (
            _merge_ranked_results(primary, secondary, 10 ** 6) if secondary else primary
        )
        pool, seen = [], set()
        for r in fused_full[:recall_k]:
            rid = r.get("source_id")
            if rid and rid not in seen:
                seen.add(rid)
                pool.append(rid)

        recipes = _load_recipes(db, pool)
        scores_orig = _rerank_pool_scores(query, pool, recipes)
        scores_rw = _rerank_pool_scores(rewritten, pool, recipes) if rewritten else None
        order_orig = finalize_pool(query, pool, recipes, scores_orig, alpha, limit=len(pool))
        order_rw = (
            finalize_pool(query, pool, recipes, scores_rw, alpha, limit=len(pool))
            if scores_rw else []
        )

        dishes = []
        for rid in relevant_ids:
            dishes.append({
                "recipe_id": rid,
                "title": id2title.get(rid, f"#{rid}"),
                "orig_vector": _recipe_rank(v_primary, rid),
                "orig_bm25": _recipe_rank(kw_primary, rid),
                "orig_rrf": _recipe_rank(primary, rid),
                "rw_vector": _recipe_rank(v_secondary, rid),
                "rw_bm25": _recipe_rank(kw_secondary, rid),
                "rw_rrf": _recipe_rank(secondary, rid),
                "fused_chunk": _chunk_rank(fused_full, rid),
                "fused_recipe": _recipe_rank(fused_full, rid),
                "pool": pool.index(rid) + 1 if rid in pool else 0,
                "rerank_orig": scores_orig.get(rid) if scores_orig else None,
                "rerank_rw": scores_rw.get(rid) if scores_rw else None,
                "final_orig": order_orig.index(rid) + 1 if rid in order_orig else 0,
                "final_rw": order_rw.index(rid) + 1 if rid in order_rw else 0,
            })

        records.append({
            "query": query, "category": category, "triggered": triggered,
            "rewritten": rewritten, "dishes": dishes,
        })

        hits = sum(1 for d in dishes if 0 < d["final_orig"] <= k)
        lines += [
            f"## 查询「{query}」",
            "",
            f"- 类型：{category}；改写触发：{'是' if triggered else '否'}；"
            f"改写文本：{rewritten or '—'}",
            f"- 相关菜进入最终前 {k}：{hits}/{len(dishes)}",
            "",
            "| 相关菜 | 原·向量 | 原·BM25 | 原·单RRF | 改写·向量 | 改写·BM25 | 改写·单RRF | "
            "融合全序 chunk/菜谱 | 40池 | 精排(原) | 精排(改写) | 终序α=.5(原) | 终序α=.5(改写) |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for d in dishes:
            rid = d["recipe_id"]
            lines.append(
                f"| {d['title']} | {_fmt_rank(d['orig_vector'])} | {_fmt_rank(d['orig_bm25'])} | "
                f"{_fmt_rank(d['orig_rrf'])} | {_fmt_rank(d['rw_vector'])} | "
                f"{_fmt_rank(d['rw_bm25'])} | {_fmt_rank(d['rw_rrf'])} | "
                f"{_fmt_rank(d['fused_chunk'])}/{_fmt_rank(d['fused_recipe'])} | "
                f"{_fmt_rank(d['pool'])} | {_fmt_score(scores_orig, pool, rid)} | "
                f"{_fmt_score(scores_rw, pool, rid)} | {_fmt_rank(d['final_orig'])} | "
                f"{_fmt_rank(d['final_rw'])} |"
            )
        lines.append("")

    diag_md, diag_json = _output_paths(args.out_prefix, diagnose=True)
    text = "\n".join(lines)
    print(text)
    _write_outputs(diag_md, diag_json, text,
                   {"metadata": metadata, "records": records})
    print(f"诊断结果已保存：{diag_md}\n               {diag_json}\n")


# ------------------------------ 输出渲染 ------------------------------

def fmt(x: float) -> str:
    return f"{x:.3f}"


def config_label(mode: str, alpha: float) -> str:
    """行标签：召回模式 × 融合权重"""
    a_part = (
        "基线（α=0）" if alpha == 0.0
        else "纯精排（α=1）" if alpha == 1.0
        else f"融合（α={alpha}）"
    )
    return f"{MODE_CN[mode]}｜{a_part}"


def render_main_table(rows_per_key: dict, keys: list, k: int, subset_name: str) -> str:
    """渲染主结果表（Markdown）。rows_per_key: (mode, alpha) → [row,...]（行=指标字典）"""
    lines = [
        f"**{subset_name}**",
        "",
        f"| 方法（召回模式 × α） | Recall@{k} | MRR | NDCG@{k} |",
        "|---|---|---|---|",
    ]
    for key in keys:
        rows = rows_per_key.get(key) or []
        if not rows:
            continue
        n = len(rows)
        avg = {m: sum(r["metrics"][m] for r in rows) / n
               for m in ("recall", "mrr", "ndcg")}
        lines.append(
            f"| {config_label(*key)} | {fmt(avg['recall'])} | {fmt(avg['mrr'])} | {fmt(avg['ndcg'])} |"
        )
    return "\n".join(lines)


def render_category_table(all_rows: list, keys: list, k: int) -> str:
    """渲染分组分析表：行=召回模式×α，列=各查询类型的三指标。"""
    cats = [c for c in ("exact", "cuisine", "scenario", "budget")
            if any(r["category"] == c for r in all_rows)]
    header = "| 方法（召回模式 × α） |"
    sep = "|---|"
    for c in cats:
        header += f" {CATEGORY_CN[c]} R@{k}/MRR/NDCG |"
        sep += "---|"
    lines = [header, sep]
    for key in keys:
        mode, alpha = key
        rows_k = [r for r in all_rows
                  if r["mode"] == mode and r["alpha"] == alpha]
        if not rows_k:
            continue
        cells = []
        for c in cats:
            cr = [r for r in rows_k if r["category"] == c]
            if not cr:
                cells.append("—")
                continue
            m = len(cr)
            avg = {metric: sum(r["metrics"][metric] for r in cr) / m
                   for metric in ("recall", "mrr", "ndcg")}
            cells.append(f"{fmt(avg['recall'])} / {fmt(avg['mrr'])} / {fmt(avg['ndcg'])}")
        lines.append(f"| {config_label(mode, alpha)} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def render_detail_table(all_rows: list, keys: list, k: int) -> str:
    """逐条明细（含池命中诊断）：各召回模式统一取 α=0.5（未扫描该点则取首个 α）。"""
    alphas = {key[1] for key in keys}
    show_alpha = 0.5 if 0.5 in alphas else (keys[0][1] if keys else 0.0)
    show = [key for key in keys if key[1] == show_alpha]
    if not show:
        show = keys[:2]
    header = f"| 查询 | 类型 | 池命中/总相关 |"
    sep = "|---|---|---|"
    for key in show:
        short = f"{key[0]}/α={key[1]}"
        header += f" R@{k}({short}) | MRR({short}) | NDCG({short}) |"
        sep += "---|---|---|"
    lines = [header, sep]
    first_key = show[0]
    for r in [x for x in all_rows
              if x["mode"] == first_key[0] and x["alpha"] == first_key[1]]:
        cells = [
            r["query"], r["category"],
            f"{r['metrics']['hits']}/{r['metrics']['rel_total']}",
        ]
        for key in show:
            m = next((x["metrics"] for x in all_rows
                      if x["query"] == r["query"] and x["mode"] == key[0]
                      and x["alpha"] == key[1]), None)
            cells.append(fmt(m["recall"]) if m else "—")
            cells.append(fmt(m["mrr"]) if m else "—")
            cells.append(fmt(m["ndcg"]) if m else "—")
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


# ------------------------------ 复现信息与输出保护 ------------------------------

# 只输出显式白名单，禁止序列化整个 Settings（包含 Key、数据库口令及服务 URL）。
SETTINGS_ALLOWLIST = (
    "EMBEDDING_MODEL", "LLM_PROVIDER", "LLM_MODEL",
    "LLM_TEMPERATURE", "LLM_MAX_TOKENS",
    "RAG_CHAT_RECALL_K", "RAG_CHAT_MAX_DISHES",
    "RAG_CHUNK_SIZE", "RAG_CHUNK_OVERLAP",
    "RAG_HYBRID_SEARCH", "RAG_HYBRID_RRF_K",
    "RAG_HYBRID_CONSTRAINT_SKIP_KEYWORD",
    "RAG_QUERY_REWRITE", "RAG_QUERY_REWRITE_TIMEOUT", "RAG_RERANK_QUERY_REWRITE",
    "RERANK_ENABLED", "RERANK_MODEL", "RERANK_TIMEOUT",
    "RERANK_MAX_CANDIDATES", "RERANK_ALPHA",
)
SHARED_RECALL_MODES = {"hybrid_rw_fix", "hybrid_rw_fix_rq", "hybrid_rw_fix_rqm"}


def _json_hash(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_run_metadata(args, cases, modes, alphas) -> dict:
    code_files = [Path(__file__), project_root / "app/services/rag_service.py",
                  project_root / "app/config.py", project_root / "app/models/__init__.py"]
    code_hashes = {
        path.relative_to(project_root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in code_files
    }
    return {
        "schema_version": 1,
        "created_at": datetime.now().astimezone().isoformat(),
        "settings": {name: getattr(settings, name) for name in SETTINGS_ALLOWLIST},
        "models": {"embedding": settings.EMBEDDING_MODEL, "rerank": settings.RERANK_MODEL,
                   "rewrite": settings.LLM_MODEL, "rewrite_provider": settings.LLM_PROVIDER},
        "code_sha256": _json_hash(code_hashes),
        "code_files_sha256": code_hashes,
        "cases_file": str(Path(args.cases)),
        "cases_file_sha256": hashlib.sha256(Path(args.cases).read_bytes()).hexdigest(),
        "cases_sha256": _json_hash(cases),
        "split": args.split,
        "out_prefix": args.out_prefix,
        "k": args.k, "alphas": alphas, "modes": modes,
        "mode_config": {mode: deepcopy(MODE_CONFIG[mode]) for mode in modes},
        "diagnose": args.diagnose,
        **({"hyde": {"system_prompt": HYDE_SYSTEM_PROMPT,
                     "temperature": HYDE_TEMPERATURE,
                     "max_tokens": HYDE_MAX_TOKENS,
                     "timeout_s": HYDE_TIMEOUT,
                     "max_chars": HYDE_MAX_CHARS}} if "hyde" in modes else {}),
    }


def _output_paths(prefix: str, diagnose: bool = False):
    suffix = "diagnose" if diagnose else "results"
    base = Path(__file__).parent
    return (base / f"{prefix}_{suffix}.md", base / f"{prefix}_{suffix}.json")


def ensure_new_output_prefix(prefix: str) -> None:
    """在数据库/向量库/LLM 操作前检查整个实验前缀，旧结果绝不覆盖。"""
    for diagnose in (False, True):
        for path in _output_paths(prefix, diagnose):
            if path.exists() or path.is_symlink():
                raise FileExistsError(f"拒绝覆盖旧实验：{path}；请使用新的 --out-prefix")


def _write_outputs(md_path, json_path, text, payload) -> None:
    # 即使运行途中有人创建同名结果，独占创建仍不会截断旧文件。
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    for path in (md_path, json_path):
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"拒绝覆盖旧实验：{path}")
    with ExitStack() as stack:
        md_file = stack.enter_context(md_path.open("x", encoding="utf-8"))
        json_file = stack.enter_context(json_path.open("x", encoding="utf-8"))
        md_file.write(text)
        json_file.write(encoded)


def _candidate_snapshot(pool, recipes) -> list:
    """记录实际文档与预算成本，支持离线复算并防止同 ID 不同内容误复用。"""
    return [
        {"recipe_id": rid, "title": recipes[rid].title,
         "estimated_cost": (float(recipes[rid].estimated_cost)
                            if recipes[rid].estimated_cost is not None else None),
         "document": _build_rerank_document(recipes[rid])}
        for rid in pool
    ]


# ------------------------------ 主流程 ------------------------------

def dump_titles(db) -> None:
    recipes = (
        db.query(Recipe)
        .filter(Recipe.status == "approved", Recipe.is_deleted == 0)
        .order_by(Recipe.id)
        .all()
    )
    print(f"\n库内已上架菜谱共 {len(recipes)} 道：\n")
    for r in recipes:
        cost = f"{r.estimated_cost}元" if r.estimated_cost else "待定"
        print(f"  [{r.id:>4}] {r.title}（成本：{cost}）")
    print()


def load_cases(path: Path) -> list:
    if not path.exists():
        print(f"评测集文件不存在：{path}")
        sys.exit(1)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description="混合召回 + Rerank 精排论文评测（召回模式 × α 扫描）")
    parser.add_argument("--cases", type=str, default=str(DEFAULT_CASES))
    parser.add_argument("--split", type=str, choices=["all", "dev", "test"], default="all",
                        help="按条目 split 字段过滤查询集（dev/test 划分；未标注 split 的条目计为 dev；"
                             "默认 all 不过滤，行为与原版本一致）")
    parser.add_argument("--dump-titles", action="store_true")
    parser.add_argument("-k", type=int, default=settings.RAG_CHAT_MAX_DISHES)
    parser.add_argument("--alphas", type=str, default=",".join(str(a) for a in DEFAULT_ALPHAS),
                        help="逗号分隔的 α 扫描点（默认 0,0.3,0.5,0.7,1.0）")
    parser.add_argument("--modes", type=str, default=",".join(DEFAULT_MODES),
                        help="逗号分隔的召回模式（vector=纯向量，hybrid=混合+RRF，"
                             "hybrid_fix=混合+约束跳过，hybrid_rw=混合+查询改写，"
                             "hybrid_rw_fix=混合+查询改写+约束跳过，"
                             "hybrid_rw_fix_rq=精排查询取改写文本，"
                             "hybrid_rw_fix_rqm=精排查询取原查询＋改写文本，"
                             "hyde=HyDE 假设答案向量召回基线；默认全模式，不含 hyde）")
    parser.add_argument("--out-prefix", type=str, default=None,
                        help="结果文件名前缀（约束修复实验建议 eval_constraint，"
                             "改写实验建议 eval_rewrite，避免覆盖旧结果）；缺省时：默认参数运行沿用 "
                             "eval_rerank，使用 --split/hyde/外部 --cases 时自动带运行日期与配置名")
    parser.add_argument("--diagnose", action="store_true",
                        help="阶段诊断模式：逐条输出相关菜在通道/单查询RRF/双查询融合/池/精排各阶段的"
                             "名次，落盘 {out_prefix}_diagnose.md/.json（不含指标汇总）")
    args = parser.parse_args()
    try:
        alphas = list(dict.fromkeys(float(x) for x in args.alphas.split(",") if x.strip()))
    except ValueError:
        parser.error("--alphas 必须是逗号分隔的数值")
    modes = list(dict.fromkeys(m.strip() for m in args.modes.split(",") if m.strip()))
    if args.k <= 0:
        parser.error("-k 必须为正整数")
    if not alphas or any(not math.isfinite(a) or not 0 <= a <= 1 for a in alphas):
        parser.error("--alphas 必须非空且位于 [0, 1]")
    if not modes:
        parser.error("--modes 不能为空")
    for m in modes:
        if m not in MODE_CN:
            parser.error(f"未知召回模式：{m}（可选 vector / hybrid / hybrid_fix / "
                         f"hybrid_rw / hybrid_rw_fix / hybrid_rw_fix_rq / hybrid_rw_fix_rqm / hyde）")

    # 输出前缀：默认参数运行沿用 eval_rerank（行为不变）；启用 S7 新特性
    # （dev/test 划分、HyDE 基线、外部查询集）且未显式指定前缀时，自动带运行日期与配置名。
    external_cases = Path(args.cases).resolve() != DEFAULT_CASES.resolve()
    if args.out_prefix is None:
        if args.split != "all" or "hyde" in modes or external_cases:
            parts = ["eval_rerank", datetime.now().strftime("%Y%m%d_%H%M")]
            if args.split != "all":
                parts.append(args.split)
            if "hyde" in modes:
                parts.append("hyde")
            if external_cases:
                parts.append("extcases")
            args.out_prefix = "_".join(parts)
        else:
            args.out_prefix = "eval_rerank"

    if not args.dump_titles:
        try:
            ensure_new_output_prefix(args.out_prefix)
        except FileExistsError as exc:
            parser.error(str(exc))
    result_md, result_json = _output_paths(args.out_prefix)
    if not args.dump_titles:
        cases = load_cases(Path(args.cases))
        if args.split != "all":
            cases = [c for c in cases if c.get("split", "dev") == args.split]
            if not cases:
                parser.error(f"--split {args.split} 过滤后无查询"
                             f"（未标注 split 的条目计为 dev；请检查评测集文件）")
        metadata = build_run_metadata(args, cases, modes, alphas)

    db = SessionLocal()
    try:
        if args.dump_titles:
            dump_titles(db)
            return

        approved = (
            db.query(Recipe)
            .filter(Recipe.status == "approved", Recipe.is_deleted == 0)
            .all()
        )
        id2title = {r.id: r.title for r in approved}
        title2id = {r.title: r.id for r in approved}

        k = args.k
        if args.diagnose:
            run_diagnose(db, args, cases, id2title, title2id, k, metadata=metadata)
            return
        keys = [(m, a) for m in modes for a in alphas]
        print(f"\n评测集：{len(cases)} 条查询 | 截断 K={k} | 召回模式：{modes} | "
              f"α 扫描：{alphas} | 精排模型：{settings.RERANK_MODEL}\n")

        all_rows = []          # 每条 (query, category, mode, alpha, metrics)
        rerank_fail = 0        # 精排未生效（降级）的 (查询, 模式) 数
        rerank_reused = 0      # 同池复用精排分次数（不重复调 API）
        scores_cache = {}      # (query, 精排查询, pool) → 精排分数，同查询同池复用避免 API 抖动污染对照
        cat_stat = {c: 0 for c in CATEGORY_CN}
        # 池级命中：相关菜是否进入【截断前】候选池（与 α 无关，按召回模式分别判定）
        pool_hit_queries = {m: set() for m in modes}
        rw_records = []        # 查询改写记录：触发与否 / 改写文本 / LLM 耗时
        need_rewrite = any(MODE_CONFIG[m].get("rewrite") for m in modes)
        hyde_records = []      # HyDE 假设答案记录：全文 / 状态 / LLM 耗时（每次生成均入存档）
        need_hyde = "hyde" in modes

        for case in cases:
            query = case["query"]
            category = case.get("category", "scenario")
            cat_stat[category] = cat_stat.get(category, 0) + 1
            relevant_ids = set()
            for title in case.get("relevant_titles", []):
                rid = title2id.get(title)
                if rid is None:
                    logger.warning(f"标注菜名不在库内，已忽略：{title}")
                else:
                    relevant_ids.add(rid)
            if not relevant_ids:
                logger.warning(f"查询「{query}」无有效标注，跳过")
                continue

            # 查询改写：每条查询只调 1 次 LLM，所有模式复用同一改写结果（rewrite 模式专用）
            rewritten = None
            if need_rewrite:
                triggered = not query_has_library_entity(query)
                t0 = time.perf_counter()
                rewritten = plan_query_rewrite(query)
                elapsed_ms = (time.perf_counter() - t0) * 1000
                status = ("改写成功" if rewritten
                          else "未触发（已含实体词）" if not triggered
                          else "回退原查询（失败/校验未过）")
                rw_records.append({
                    "query": query, "category": category, "triggered": triggered,
                    "status": status, "rewritten": rewritten,
                    "latency_ms": round(elapsed_ms, 1),
                })

            # HyDE：每条查询只生成一次假设答案，所有 α 复用；失败回退原查询向量召回
            hyde_record = None
            if need_hyde:
                hyde_record = plan_hyde(query)
                hyde_record["category"] = category
                hyde_records.append(hyde_record)

            # 同分复用：每个召回模式各取一次召回池与精排分数，各 α 本地重算；
            # 候选池与其他模式完全相同时复用同一份精排结果（如约束跳过模式与
            # 纯向量模式在约束类查询上池一致），消除精排 API 抖动对对照的干扰
            for mode in modes:
                cfg = MODE_CONFIG[mode]
                # HyDE 模式：召回文本替换为假设答案（生成失败/回退时用原查询）；
                # 其余模式召回文本即原查询，行为不变。
                recall_query = None
                if cfg.get("hyde") and hyde_record and hyde_record["answer"]:
                    recall_query = hyde_record["answer"]
                pool, recipes = get_base_pool(
                    query, db,
                    hybrid=cfg["hybrid"],
                    rewritten_query=(rewritten if cfg.get("rewrite") else None),
                    skip_kw_constraint=cfg.get("skip_kw_constraint"),
                    recall_query=recall_query,
                )
                if set(pool) & relevant_ids:
                    pool_hit_queries[mode].add(query)
                # 精排打分查询：rewritten=仅改写文本；merged=原查询+改写文本拼接
                # （保留类别词信号，避免精排被聚焦的 1~2 个菜名主导）；其余用原查询。
                # 缓存键含精排查询与候选池，同查询同池才复用（消抖）
                rq_mode = cfg.get("rerank_query")
                if rq_mode == "rewritten" and rewritten:
                    rerank_q = rewritten
                elif rq_mode == "merged" and rewritten:
                    rerank_q = f"{query} {rewritten}"
                else:
                    rerank_q = query
                pool_key = (query, rerank_q, tuple(pool))
                if pool_key in scores_cache:
                    scores = scores_cache[pool_key]
                    rerank_reused += 1
                else:
                    scores = _rerank_pool_scores(rerank_q, pool, recipes)
                    scores_cache[pool_key] = scores
                if not scores:
                    rerank_fail += 1

                for alpha in alphas:
                    final = finalize_pool(query, pool, recipes, scores, alpha)
                    metrics = evaluate_ordering(final, id2title, relevant_ids, k)
                    all_rows.append({
                        "query": query, "category": category, "mode": mode,
                        "alpha": alpha, "metrics": metrics,
                    })

        valid_queries = {r["query"] for r in all_rows}
        n = len(valid_queries)
        if n == 0:
            print("没有可评测的查询")
            return

        # ---- 汇总：全量 / 命中子集（截断前池命中，与 α 无关） ----
        rows_per_key_full = {
            key: [r for r in all_rows if (r["mode"], r["alpha"]) == key]
            for key in keys
        }
        rows_per_key_hit = {
            key: [r for r in all_rows
                  if (r["mode"], r["alpha"]) == key and r["query"] in pool_hit_queries[r["mode"]]]
            for key in keys
        }

        md = [
            f"# 混合召回 + Rerank 精排实验结果（自动生成：{datetime.now().strftime('%Y-%m-%d %H:%M')}）",
            "",
            f"评测集 {n} 条查询（" + "、".join(
                f"{CATEGORY_CN[c]} {cat_stat[c]} 条"
                for c in ("exact", "cuisine", "scenario", "budget") if cat_stat.get(c)
            ) + f"）；截断 K={k}；精排模型 {settings.RERANK_MODEL}。",
            "召回模式：" + " / ".join(MODE_CN[m] for m in modes)
            + f"（RRF k={settings.RAG_HYBRID_RRF_K}；查询改写触发条件：与全库菜名无 "
              f"{REWRITE_MIN_ENTITY_LEN} 字以上连续命中）。",
            f"融合公式：最终分 = α×精排分 + (1−α)×召回位置分。",
        ]
        if args.split != "all" or external_cases:
            md.insert(3, f"查询集划分：--split {args.split}（未标注 split 的条目计为 dev）；"
                         f"评测集文件：{Path(args.cases).name}。")
        if any("_fix" in m for m in modes):
            md.append(
                "约束跳过（修复）：含预算金额/用餐人数的查询（"
                "query_has_explicit_constraint 判定）在混合召回中跳过 BM25 关键词通道、"
                "退化为纯向量召回（RAG_HYBRID_CONSTRAINT_SKIP_KEYWORD）；"
                "改写查询同样含该约束时一并跳过。"
            )
        if any(m.endswith("_rq") or m.endswith("_rqm") for m in modes):
            md.append(
                "改写式精排（场景查询修复）：改写生效时精排打分查询取改写文本（_rq）或"
                "「原查询＋改写文本」拼接（_rqm）而非原查询（未触发/回退仍用原查询）"
                "——口语化原查询会让交叉编码给相关菜低分、压出前 K（RAG_RERANK_QUERY_REWRITE）。"
            )
        if "hyde" in modes:
            md.append(
                "HyDE 基线：LLM 生成假设答案（temperature=0.2，每次生成全文见 JSON 存档 "
                "hyde_records）→ 假设答案嵌入 → 纯向量召回；精排打分查询仍用原查询，"
                "融合/预算/截断与其余模式共用同一链路。生成失败或未配置 Key 时回退原查询向量召回。"
            )
        md += [
            "",
            "## 1. 主结果（全量）",
            "",
            render_main_table(rows_per_key_full, keys, k, "全量平均"),
            "",
            f"## 2. 主结果（命中子集，相关菜已进入候选池的查询，按召回模式分别判定）",
            "",
        ]
        for m in modes:
            md.append(render_main_table(
                {key: rows for key, rows in rows_per_key_hit.items() if key[0] == m},
                [key for key in keys if key[0] == m], k,
                f"{MODE_CN[m]}（命中 {len(pool_hit_queries[m])}/{n} 条）",
            ))
            md.append("")
        md += [
            f"## 3. 参数敏感性（α 扫描，全量）",
            "",
            render_main_table(rows_per_key_full, keys, k, "α 扫描（同表 1，用于曲线绘制）"),
            "",
            f"## 4. 分组分析（各查询类型，全量）",
            "",
            render_category_table(all_rows, keys, k),
            "",
            f"## 5. 逐条明细（各召回模式 α={0.5 if 0.5 in alphas else alphas[0]} 对照）",
            "",
            render_detail_table(all_rows, keys, k),
            "",
            "## 6. 诊断",
            "",
        ]
        recall_fail = {m: n - len(pool_hit_queries[m]) for m in modes}
        md.append(f"- 精排未生效（API 失败/降级）：{rerank_fail}/{n * len(modes)} 次"
                  f"{'（超过 10%，建议排查后重跑）' if rerank_fail > n * len(modes) * 0.1 else ''}"
                  f"；同池复用精排结果 {rerank_reused} 次（未重复调用 API）。")
        for m in modes:
            tag = MODE_CN[m]
            if recall_fail[m]:
                md.append(f"- {tag}：相关菜未进入候选池 {recall_fail[m]}/{n} 条（第一级召回失败，"
                          f"截断前池判定，精排无法补救）。")
            else:
                md.append(f"- {tag}：相关菜未进入候选池 0/{n} 条，第一级召回全部成功。")
        md.append("")

        # ---- 查询改写记录（hybrid_rw 模式；触发与否 / 改写文本 / LLM 耗时） ----
        md += ["## 7. 查询改写记录", ""]
        if rw_records:
            trig = [r for r in rw_records if r["triggered"]]
            ok = [r for r in rw_records if r["rewritten"]]
            lat = [r["latency_ms"] for r in ok]
            md.append(
                f"- 触发改写判定：{len(trig)}/{len(rw_records)} 条"
                f"（其余查询已含库内菜名实体词，跳过、零 LLM 调用开销）；"
                f"改写成功 {len(ok)} 条、回退原查询 {len(trig) - len(ok)} 条。"
            )
            if lat:
                md.append(
                    f"- 改写 LLM 调用耗时（仅成功条数）：平均 {sum(lat) / len(lat):.0f} ms，"
                    f"区间 {min(lat):.0f}~{max(lat):.0f} ms"
                    f"（该开销位于召回前置，同步计入 AI 对话首包延迟）。"
                )
            md += ["", "| 查询 | 类型 | 是否触发 | 结果 | 改写文本 | LLM 耗时(ms) |",
                   "|---|---|---|---|---|---|"]
            for r in rw_records:
                md.append(
                    f"| {r['query']} | {r['category']} | {'是' if r['triggered'] else '否'} | "
                    f"{r['status']} | {r['rewritten'] or '—'} | {r['latency_ms']:.0f} |"
                )
        else:
            md.append("（本次未包含 hybrid_rw 模式，无查询改写记录）")
        md.append("")

        # ---- HyDE 假设答案记录（hyde 模式；全文入 JSON 存档，MD 仅截断显示） ----
        if need_hyde:
            md += ["## 8. HyDE 假设答案记录", ""]
            ok = [r for r in hyde_records if r["answer"]]
            lat = [r["latency_ms"] for r in ok]
            md.append(
                f"- 假设答案生成成功 {len(ok)}/{len(hyde_records)} 条，"
                f"其余回退原查询向量召回；每次生成的假设答案全文均写入 JSON 存档 hyde_records。"
            )
            if lat:
                md.append(
                    f"- 假设答案 LLM 调用耗时（仅成功条数）：平均 {sum(lat) / len(lat):.0f} ms，"
                    f"区间 {min(lat):.0f}~{max(lat):.0f} ms。"
                )
            md += ["", "| 查询 | 类型 | 结果 | 假设答案（前 80 字，全文见 JSON） | LLM 耗时(ms) |",
                   "|---|---|---|---|---|"]
            for r in hyde_records:
                shown = (r["answer"] or "—").replace("\n", " ")
                if len(shown) > 80:
                    shown = shown[:80] + "…"
                md.append(
                    f"| {r['query']} | {r['category']} | {r['status']} | {shown} | "
                    f"{r['latency_ms']:.0f} |"
                )
            md.append("")

        text = "\n".join(md)
        print(text)
        payload = {"metadata": metadata, "rows": all_rows, "rewrite_records": rw_records}
        if need_hyde:
            payload["hyde_records"] = hyde_records
        _write_outputs(result_md, result_json, text, payload)
        print(f"结果已保存：{result_md}\n               {result_json}\n")
    finally:
        db.close()


if __name__ == "__main__":
    main()
