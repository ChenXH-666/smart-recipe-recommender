"""
生成链路延迟剖析（只读 harness，不改业务主链路）。

对真实 chat_stream 各阶段计时，定位耗时瓶颈：
  - 查询改写 plan_query_rewrite（一次 LLM 调用）
  - 检索 rag_search（内含 Embedding HTTP + 向量 + BM25 + RRF）
  - Embedding SiliconFlowEmbeddings.embed_query（rag_search 的子项，单独计）
  - 精排 _rerank_pool_scores（HTTP）
  - LLM 生成 = 端到端 − 上述检索阶段（chat_stream 中检索在线程池、生成在事件循环）
  - 首包延迟：请求起点到第一个非空 chunk（RAG 开含检索；减去检索≈LLM首token）

用法（conda activate food；须真实 MySQL/Chroma/SiliconFlow/Mimo）：
    cd backend
    python import_data/eval_latency.py --repeats 2
"""
import os
for _k in ("NO_PROXY", "no_proxy"):
    if _k in os.environ:
        os.environ[_k] = "localhost,127.0.0.1"

import sys
import time
import json
import asyncio
import argparse
import logging
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent.parent))
import warnings
warnings.filterwarnings("ignore")

from app.config import get_settings
from app.database import SessionLocal
import app.services.ai_service as ai_service
import app.services.rag_service as rag_service
from app.services.ai_service import chat_stream, clear_memory

logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")
settings = get_settings()

PHASE = {}


def _wrap(mod, name):
    orig = getattr(mod, name)
    def w(*a, **k):
        t = time.perf_counter()
        try:
            return orig(*a, **k)
        finally:
            PHASE[name] = PHASE.get(name, 0.0) + (time.perf_counter() - t)
    setattr(mod, name, w)


_wrap(rag_service, "plan_query_rewrite")
_wrap(rag_service, "rag_search")
_wrap(rag_service, "_rerank_pool_scores")

# Embedding 子项计时（类级 patch，向量库持有的实例同样生效）
_orig_embed_query = rag_service.SiliconFlowEmbeddings.embed_query
def _timed_embed_query(self, text):
    t = time.perf_counter()
    try:
        return _orig_embed_query(self, text)
    finally:
        PHASE["embed_query"] = PHASE.get("embed_query", 0.0) + (time.perf_counter() - t)
rag_service.SiliconFlowEmbeddings.embed_query = _timed_embed_query


QUERIES = [
    ("精确做法(不改写)", "清蒸鲈鱼的做法"),
    ("场景意图(触发改写)", "下班后30分钟搞定的快手家常菜"),
    ("预算菜单(约束跳过)", "50元两个人的晚餐"),
    ("菜系主题", "推荐几道东北家常宴客菜"),
    ("食材替代", "做红烧肉没有料酒可以用什么代替"),
    ("短做法", "西红柿炒鸡蛋怎么做"),
]


async def _gen(query, conv, use_rag, db):
    t0 = time.perf_counter()
    first = None
    parts = []
    async for event in chat_stream(query, conv, use_rag=use_rag, db=db):
        # 只以正文 chunk 计算首 token；stage 状态事件不计入延迟与回答文本
        if event.get("type") != "chunk":
            continue
        text = event.get("text", "")
        if text and first is None:
            first = time.perf_counter() - t0
        parts.append(text)
    total = time.perf_counter() - t0
    return "".join(parts), total, first


def run_one(query, use_rag, db, conv):
    PHASE.clear()
    ans, total, first = asyncio.run(_gen(query, conv, use_rag, db))
    clear_memory(conv)
    rw = PHASE.get("plan_query_rewrite", 0.0)
    rs = PHASE.get("rag_search", 0.0)
    rr = PHASE.get("_rerank_pool_scores", 0.0)
    emb = PHASE.get("embed_query", 0.0)
    retrieval = rw + rs + rr
    llm = max(total - retrieval, 0.0) if use_rag else total
    return {
        "query": query, "condition": "rag_on" if use_rag else "rag_off",
        "total_s": round(total, 2),
        "first_chunk_s": round(first, 2) if first else None,
        "rewrite_s": round(rw, 2),
        "rag_search_s": round(rs, 2),
        "embed_s": round(emb, 2),
        "rerank_s": round(rr, 2),
        "retrieval_s": round(retrieval, 2),
        "llm_s": round(llm, 2),
        "llm_first_token_s": round(max((first or 0) - retrieval, 0), 2) if use_rag else (round(first, 2) if first else None),
        "answer_chars": len(ans),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--out-prefix", default="eval_latency_results")
    args = ap.parse_args()

    db = SessionLocal()
    results = []
    conv = 990001
    print(f"延迟剖析 | {len(QUERIES)} 查询 × {{开,关}} × {args.repeats} 次 | 模型 {settings.LLM_MODEL}")
    for label, q in QUERIES:
        for cond in ("rag_on", "rag_off"):
            for rep in range(args.repeats):
                conv += 1
                r = run_one(q, cond == "rag_on", db, conv)
                r["label"] = label
                r["repeat"] = rep + 1
                results.append(r)
                print(f"  {label} | {cond} #{rep+1} | 总{r['total_s']}s "
                      f"改写{r['rewrite_s']} 检索{r['rag_search_s']}(嵌入{r['embed_s']}) "
                      f"精排{r['rerank_s']} LLM{r['llm_s']} 首包{r['first_chunk_s']} 字{r['answer_chars']}")
    db.close()

    out = Path(__file__).parent / f"{args.out_prefix}.json"
    out.write_text(json.dumps({
        "meta": {"created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                 "model": settings.LLM_MODEL, "repeats": args.repeats},
        "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    # 汇总：按条件平均
    print("\n=== 按条件平均（秒）===")
    for cond in ("rag_on", "rag_off"):
        rs = [r for r in results if r["condition"] == cond]
        n = len(rs)
        avg = lambda k: round(sum(r[k] for r in rs) / n, 2)
        print(f"  {cond}: 总{avg('total_s')} | 改写{avg('rewrite_s')} 检索{avg('rag_search_s')} "
              f"嵌入{avg('embed_s')} 精排{avg('rerank_s')} LLM{avg('llm_s')} | "
              f"LLM占比{round(sum(r['llm_s'] for r in rs)/sum(r['total_s'] for r in rs)*100,1)}%")
    print(f"\n结果已保存：{out}")


if __name__ == "__main__":
    main()