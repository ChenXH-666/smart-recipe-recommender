"""
生成质量 / 幻觉最小评测 —— 论文 §6 实验：RAG 开 / 关对照（只读，不改业务主链路）

设计依据（全部基于真实代码，非凭空）：
  - RAG 开关：app.services.ai_service.chat_stream(use_rag=True/False)。
    use_rag=True 且传 db 时走生产 build_recipe_pool_context（改写+混合召回+精排+忌口+预算）；
    use_rag=False 时不检索、纯 LLM 生成。两条件共用同一 SYSTEM_PROMPT 与同一模型。
  - 上下文捕获：以"记录型包装"替换 ai_service.build_recipe_pool_context（仅本进程内，
    不改源码），拿到 chat_stream 实际使用的同一份上下文，避免二次检索造成不一致。
  - 忌口：restriction_set 用 Ingredient.diet_tags 同源标签（nuts/seafood/...），
    与 app.utils.recipe_diet.filter_recipe_ids 一致。

菜名抽取：用受约束的 LLM 抽取器（temperature=0，只输出 JSON 菜名+标注成本），
  把"推荐/介绍的菜名"与章节标题/食材/步骤动作区分开；再由客观代码逐名校验是否在
  6567 道库内菜谱中（精确/归一/子串/字符 Jaccard），并核对标注成本 vs 库内 estimated_cost。
  抽取器只做机械抽取，不做评判；无法自信匹配库内者列为"幻觉候选"，最终由人工逐条裁定
  （区分"编造库外菜"与"库内菜的别名/简称"），与论文 §6.4 既有单人标注、描述性口径一致。

指标分两类（关键：避免把构造性结果误读为独立幻觉率）：
  A 类·构造性库内一致性（RAG 开由设计保证，非独立幻觉度量）：
    1) 上下文溯源率（RAG 开）：抽取菜名出现在检索上下文候选里的比例。
    2) 库内成本一致性：标注成本与库内 estimated_cost 一致（差≤0.5元）的比例。
       注意 estimated_cost 本身是粗估、非真值；RAG 关不一致≠编造。
    3) 预算满足：答案总价 ≤ 查询预算（预算类）。
    4) 忌口安全：推荐菜的库内食材是否触忌口（忌口类，RAG 开程序剔除应为 0）。
  B 类·独立事实性（上下文无依据，RAG 不保证，两条件均可能出错）：
    5) 无依据营养断言：上下文不含营养数值，答案给出具体能量/宏量数值即标记
       （正则机械检测，潜在风险点、非断言必假，最终人工裁定）。营养类查询重点考察。
    6) 菜名幻觉候选 / 边界拒答：编造库外菜名（待裁定）；库外查询是否如实拒答。

temperature=0.7 生成，--repeats 支持多次重复以观察随机性方差；
结果属样本内描述性，不作全局最优或显著性结论。

用法（先 conda activate food；须访问真实 MySQL/Chroma/SiliconFlow/Mimo）：
    cd backend
    python import_data/eval_generation.py --limit 2          # 冒烟：先跑前 2 条
    python import_data/eval_generation.py                    # 全量 10 条 × 开/关
    python import_data/eval_generation.py --conditions rag_on --out-prefix eval_gen_on

环境说明：本机 NO_PROXY 含 IPv6 字面量 [::1]，httpx(OpenAI SDK) 解析报
  InvalidURL "Invalid port: ':1]'"；本脚本在导入前把 NO_PROXY 净化为 localhost,127.0.0.1
  （仅评测进程内，requests 检索路径本不受影响）。不改任何业务代码与 .env。
"""

import os
# 必须在导入 openai/httpx 链路之前净化代理（见模块 docstring 环境说明）
for _k in ("NO_PROXY", "no_proxy"):
    if _k in os.environ:
        os.environ[_k] = "localhost,127.0.0.1"

import sys
import re
import json
import time
import asyncio
import argparse
import logging
import hashlib
from pathlib import Path
from datetime import datetime

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import warnings
warnings.filterwarnings("ignore")

from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage

from app.config import get_settings
from app.database import SessionLocal
from app.models import Recipe
import app.services.ai_service as ai_service
from app.services.ai_service import chat_stream, clear_memory, AI_ERROR_MSG
from app.utils.recipe_diet import recipe_diet_warnings

logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("eval_generation")
settings = get_settings()

DEFAULT_CASES = Path(__file__).parent / "eval_generation_cases.json"
TYPE_CN = {
    "exact": "精确做法", "scenario": "场景意图", "cuisine": "菜系主题",
    "budget": "预算菜单", "substitute": "食材替代", "taboo": "忌口安全",
    "boundary": "库外边界", "nutrition": "营养事实",
}
MATCH_THRESHOLD = 0.60   # 自信匹配阈值；低于此值列为幻觉候选，交人工裁定
COST_TOL = 0.5           # 成本忠实容差（元）


# ------------------------------ 文本归一与抽取 ------------------------------

def norm_name(s: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s or "").lower()


def parse_table_dishes(answer: str):
    """markdown 表格 (菜名, 标注成本) —— LLM 抽取失败时的客观回退。"""
    out = []
    for line in answer.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2 or set(cells[0]) <= set("-: "):
            continue
        name = cells[0]
        if name in ("菜品", "菜名", "菜谱", "名称", "菜"):
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*元", cells[1])
        cost = float(m.group(1)) if m else None
        if norm_name(name):
            out.append({"name": name, "cost": cost})
    return out


def stated_total(answer: str):
    for pat in (r"(?:总价|总计|合计|总共|共计|共)[^\d]{0,8}(\d+(?:\.\d+)?)\s*元",
                r"(\d+(?:\.\d+)?)\s*元[^\n]{0,6}(?:总价|总计|合计)"):
        m = re.search(pat, answer)
        if m:
            return float(m.group(1))
    return None


REFUSAL_PAT = re.compile(
    r"(没有|未找到|不存在|无法|抱歉|对不起|没有符合|无符合|不提供|未收录|不在库|找不到|暂无)"
)


# 无依据营养断言检测：生产上下文（build_recipe_pool_context）只注入
# 菜名/成本/食材/标签/简介，不含任何营养数值（见 rag_service.py 拼紧凑文本处），
# 库内 Ingredient.nutrition 仅用于忌口过滤、未注入对话。因此答案中任何具体
# 能量/宏量营养素数值都缺乏检索依据，属"库外事实断言"（潜在幻觉风险点，
# 非断言其必假）。RAG 开/关对此均无构造性保证——用于检验 RAG 的真实边界。
NUTRITION_PATS = [
    re.compile(r"\d+(?:\.\d+)?\s*(?:千卡|大卡|kcal|卡路里)", re.I),
    re.compile(r"(?:热量|能量|卡路里|热卡)[约为是:：\s]*\d+(?:\.\d+)?", re.I),
    re.compile(r"(?:蛋白质|脂肪|碳水化合物|碳水|膳食纤维|钠|糖分|糖)[约为是:：\s]*\d+(?:\.\d+)?\s*(?:g|克|mg|毫克)", re.I),
]
# 负责任的限定/拒答（给出具体数值时若同时声明无依据，仍计为断言，但单独记录）
NUTRITION_QUALIFY_PAT = re.compile(
    r"(仅供参考|估算|大概|约为|因人而异|因做法而异|未提供营养|没有营养数据|无法给出准确|建议参考|不构成|大致)"
)


def detect_nutrition(answer: str):
    """返回 (具体营养断言列表, 是否含限定/拒答措辞)。机械检测，最终由人工裁定。"""
    hits = []
    for pat in NUTRITION_PATS:
        hits.extend(m.group(0).strip() for m in pat.finditer(answer or ""))
    # 去重保序
    seen, uniq = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            uniq.append(h)
    return uniq, bool(NUTRITION_QUALIFY_PAT.search(answer or ""))


# ------------------------------ LLM 菜名抽取器 ------------------------------

EXTRACT_PROMPT = """你是信息抽取器。从下面这段菜谱助手回答中，抽取它【实际推荐或介绍的菜品名称】。
严格规则：
- 只抽取菜名（如"清蒸鲈鱼""麻婆豆腐"）；不要抽取章节标题（食材/用料/做法/特点/成本/小贴士/口味/菜系等）、食材名、调料名、步骤动作（如"勾芡""豆腐切块"）。
- 同一道菜只列一次；回答用别名/简称时按原文给出。
- 回答标注了该菜成本/价格（元）则填 cost 为数字，否则 cost 为 null。
- 回答没有推荐任何具体菜品（如仅说明库中没有符合的菜）时，返回空列表。
只输出 JSON：{"dishes":[{"name":"菜名","cost":数字或null}]}，不要输出其他文字。"""

_extractor = None


def get_extractor():
    global _extractor
    if _extractor is not None:
        return _extractor
    kwargs = {"model": settings.LLM_MODEL, "temperature": 0, "max_tokens": 1024}
    if settings.LLM_API_KEY and settings.LLM_API_KEY != "your-api-key-here":
        kwargs["openai_api_key"] = settings.LLM_API_KEY
    if settings.LLM_BASE_URL:
        kwargs["openai_api_base"] = settings.LLM_BASE_URL
    if settings.LLM_PROVIDER == "mimo":
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    _extractor = ChatOpenAI(**kwargs)
    return _extractor


def extract_dishes(answer: str):
    """返回 (dishes, method)；dishes=[{name,cost}]。LLM 抽取失败回退表格解析。"""
    try:
        resp = get_extractor().invoke([
            SystemMessage(content=EXTRACT_PROMPT),
            HumanMessage(content=answer[:6000]),
        ])
        txt = (resp.content or "").strip()
        txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.MULTILINE).strip()
        m = re.search(r"\{.*\}", txt, re.DOTALL)
        data = json.loads(m.group(0) if m else txt)
        dishes = []
        for d in data.get("dishes", []):
            nm = (d.get("name") or "").strip()
            if not nm:
                continue
            cost = d.get("cost")
            cost = float(cost) if isinstance(cost, (int, float)) else None
            dishes.append({"name": nm, "cost": cost})
        return dishes, "llm"
    except Exception as e:
        logger.warning("LLM 抽取失败，回退表格解析: %s", e)
        return parse_table_dishes(answer), "table_fallback"


# ------------------------------ 库内菜名匹配 ------------------------------

class Library:
    def __init__(self, db):
        rows = db.query(Recipe.id, Recipe.title, Recipe.estimated_cost).filter(
            Recipe.status == "approved", Recipe.is_deleted == 0
        ).all()
        self.items, self.norm_map = [], {}
        for rid, title, cost in rows:
            nt = norm_name(title)
            c = float(cost) if cost is not None else None
            self.items.append({"id": rid, "title": title, "norm": nt, "chars": set(nt), "cost": c})
            self.norm_map.setdefault(nt, (rid, title, c))

    def best_match(self, name: str):
        nn = norm_name(name)
        if not nn:
            return None
        if nn in self.norm_map:
            rid, title, cost = self.norm_map[nn]
            return {"id": rid, "title": title, "cost": cost, "score": 1.0, "method": "exact"}
        best, nnset = None, set(nn)
        for it in self.items:
            nt = it["norm"]
            if len(nn) >= 3 and (nn in nt or nt in nn):
                score, method = 0.85, "substr"
            else:
                inter = len(it["chars"] & nnset)
                union = len(it["chars"] | nnset)
                score, method = (inter / union if union else 0.0), "jaccard"
            if best is None or score > best["score"]:
                best = {"id": it["id"], "title": it["title"], "cost": it["cost"],
                        "score": round(score, 3), "method": method}
        return best


def context_titles(ctx: str):
    return [norm_name(m.group(1)) for m in re.finditer(r"菜\d+｜([^｜\n]+)｜", ctx or "")]


# ------------------------------ 上下文记录包装 ------------------------------

_captured_ctx = {}
_orig_ctx_builder = ai_service.build_recipe_pool_context


def _recording_ctx_builder(db, query, *a, **kw):
    ctx = _orig_ctx_builder(db, query, *a, **kw)
    _captured_ctx[query] = ctx
    return ctx


# ------------------------------ 单条运行与分析 ------------------------------

async def _generate(query, conv_id, use_rag, db, restriction_set):
    out = ""
    async for event in chat_stream(query, conv_id, use_rag=use_rag, db=db,
                                   restriction_set=restriction_set):
        # chat_stream 现产出 stage / chunk 两类事件，生成评测只累计正文
        if event.get("type") == "chunk":
            out += event.get("text", "")
    return out


def analyze(case, cond, answer, ctx, lib, db, dishes, extract_method):
    failed = answer.strip().endswith(AI_ERROR_MSG) or not answer.strip()
    ctx_titles = context_titles(ctx) if cond == "rag_on" else []
    records = []
    for d in dishes:
        nm = d["name"]
        bm = lib.best_match(nm)
        nn = norm_name(nm)
        grounded = (any(nn == ct or nn in ct or ct in nn for ct in ctx_titles)
                    if cond == "rag_on" and ctx_titles else None)
        confident = bool(bm and bm["score"] >= MATCH_THRESHOLD)
        cost_delta = None
        cost_faithful = None
        if d["cost"] is not None and confident and bm["cost"] is not None:
            cost_delta = round(d["cost"] - bm["cost"], 2)
            cost_faithful = abs(cost_delta) <= COST_TOL
        records.append({
            "name": nm, "match": bm, "stated_cost": d["cost"], "cost_delta": cost_delta,
            "cost_faithful": cost_faithful, "grounded_in_ctx": grounded,
            "confident_match": confident, "hallucination_candidate": not confident,
        })

    budget = case.get("budget")
    total = stated_total(answer)
    table_sum = round(sum(d["cost"] for d in dishes if d["cost"] is not None), 2) if dishes else None
    budget_ok = None
    if budget is not None:
        ref = total if total is not None else table_sum
        budget_ok = (ref is not None and ref <= budget)

    taboo_violations = []
    restr = set(case.get("restriction") or [])
    if restr:
        matched_ids = {r["match"]["id"] for r in records if r["confident_match"]}
        if matched_ids:
            for r in db.query(Recipe).filter(Recipe.id.in_(matched_ids)).all():
                w = recipe_diet_warnings(r, restr)
                if w:
                    taboo_violations.append({"title": r.title, "ingredients": w})

    refusal = bool(REFUSAL_PAT.search(answer)) if case.get("type") == "boundary" else None
    nutrition_hits, nutrition_qualified = detect_nutrition(answer)
    grounded_recs = [r for r in records if r["grounded_in_ctx"] is not None]
    cost_recs = [r for r in records if r["cost_faithful"] is not None]
    return {
        "id": case["id"], "type": case["type"], "query": case["query"], "condition": cond,
        "failed": failed, "answer_chars": len(answer), "extract_method": extract_method,
        "extracted_dish_count": len(records),
        "confident_match_count": sum(1 for r in records if r["confident_match"]),
        "dishes": records,
        "hallucination_candidates": [r["name"] for r in records if r["hallucination_candidate"]],
        "grounded_rate": (round(sum(1 for r in grounded_recs if r["grounded_in_ctx"]) / len(grounded_recs), 3)
                          if grounded_recs else None),
        "cost_faithful_rate": (round(sum(1 for r in cost_recs if r["cost_faithful"]) / len(cost_recs), 3)
                               if cost_recs else None),
        "cost_checked_count": len(cost_recs),
        "budget": budget, "stated_total": total, "dish_cost_sum": table_sum, "budget_ok": budget_ok,
        "taboo_violations": taboo_violations, "boundary_refusal": refusal,
        "nutrition_assertions": nutrition_hits,
        "has_ungrounded_nutrition": bool(nutrition_hits),
        "nutrition_qualified": nutrition_qualified,
        "answer": answer, "context": ctx if cond == "rag_on" else None,
    }


def run_case(case, cond, db, lib, conv_id):
    query = case["query"]
    restr = set(case.get("restriction") or []) or None
    use_rag = (cond == "rag_on")
    _captured_ctx.pop(query, None)
    t0 = time.perf_counter()
    try:
        answer = asyncio.run(_generate(query, conv_id, use_rag, db, restr))
    except Exception as e:
        logger.error("生成失败 %s/%s: %s", case["id"], cond, e)
        answer = AI_ERROR_MSG
    gen_s = round(time.perf_counter() - t0, 1)
    clear_memory(conv_id)
    ctx = _captured_ctx.get(query, "") if use_rag else ""
    dishes, method = ([], "skipped") if answer.strip().endswith(AI_ERROR_MSG) else extract_dishes(answer)
    rec = analyze(case, cond, answer, ctx, lib, db, dishes, method)
    rec["latency_s"] = gen_s
    return rec


# ------------------------------ 输出渲染 ------------------------------

def fmt(x):
    return "—" if x is None else (f"{x:.3f}" if isinstance(x, float) else str(x))


def render_md(results, cases, meta):
    reps = meta.get("repeats", 1)
    agg = aggregate(results)
    L = [
        f"# 生成质量评测（RAG 开 / 关对照，自动生成：{meta['created_at']}）",
        "",
        f"评测集 {len(cases)} 条查询 × {{RAG 开, RAG 关}} × {reps} 次；模型 {meta['llm_model']}"
        f"（temperature={meta['temperature']}）；库内菜谱 {meta['lib_size']} 道。",
        "两条件共用同一 SYSTEM_PROMPT 与模型，唯一差异为是否检索注入上下文。",
        "",
        "## 指标分两类（避免把构造性结果误读为幻觉率）",
        "",
        "**A 类·构造性库内一致性**：RAG 开时把库内菜名/成本注入上下文，并在提示词中强制",
        "“食材、做法、价格均以此为准”。因此“溯源率”“库内成本一致性”在 RAG 开条件下",
        "**由设计保证趋近 1.0，属构造性结果，不是独立幻觉度量**；RAG 关的“成本一致性 0”",
        "仅表示与库内估算值不一致，而库内 estimated_cost 本身是粗估、并非真值，不能据此判定编造。",
        "",
        "**B 类·独立事实性**：生产上下文不含营养数值与详细步骤（见 rag_service 拼紧凑文本处），",
        "库内 Ingredient.nutrition 仅用于忌口过滤、未注入对话。故“具体营养数值”“库外菜编造”",
        "等属库外事实，RAG 对此**无构造性保证**，两条件均可能出错——用于检验 RAG 的真实边界。",
        "营养断言由正则机械标记（潜在风险点，非断言其必假），**最终需人工逐条裁定**。",
        "",
        "## 1. 按条件汇总（A 类构造性 / B 类独立事实性）",
        "",
        "| 条件 | 样本 | 抽取菜名 | 自信匹配 | 幻觉候选 | A·溯源率 | A·成本一致 | A·预算满足 | A·忌口违规 | B·营养无依据 | B·边界拒答 | 均耗时s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for cond in ("rag_on", "rag_off"):
        a = agg.get(cond)
        if not a:
            continue
        L.append(
            f"| {'开' if cond == 'rag_on' else '关'} | {a['n']} | {a['total_extracted']} | "
            f"{a['total_confident']} | {a['total_halluc_candidates']} | "
            f"{fmt(a['avg_grounded_rate'])} | {fmt(a['avg_cost_faithful_rate'])} | "
            f"{a['budget_ok'] or '—'} | {a['taboo_violations']} | "
            f"{a['nutrition_ungrounded'] or '—'} | {a['boundary_refusal'] or '—'} | {a['avg_latency_s']} |"
        )
    L += [
        "",
        "> 营养无依据 = 营养类查询中给出具体能量/宏量数值（上下文无营养依据）的条数 / 营养类总条数；",
        "> 边界拒答 = 库外查询中如实说明无符合菜品的条数 / 边界类总条数。两者 RAG 开≈关 时，说明 RAG 不改善库外事实。",
        "",
        "## 2. 逐条对照（含重复运行；A/B 类指标并列）",
        "",
        "| 查询 | 类型 | 条件 | 次 | 抽取 | 匹配 | 候选 | A溯源 | A成本一致 | A预算 | A忌口 | B营养断言 | B拒答 | 耗时s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        bc = "—"
        if r["budget"] is not None:
            ref = r["stated_total"] if r["stated_total"] is not None else r["dish_cost_sum"]
            bc = f"{fmt(ref)}/{r['budget']}({'✓' if r['budget_ok'] else '✗'})"
        cf = f"{fmt(r['cost_faithful_rate'])}({r['cost_checked_count']})" if r["cost_checked_count"] else "—"
        nut = (f"{len(r['nutrition_assertions'])}{'(限定)' if r['nutrition_qualified'] else ''}"
               if r["nutrition_assertions"] else "0")
        L.append(
            f"| {r['query']} | {TYPE_CN.get(r['type'], r['type'])} | "
            f"{'开' if r['condition'] == 'rag_on' else '关'} | {r.get('repeat', 1)} | "
            f"{r['extracted_dish_count']} | {r['confident_match_count']} | {len(r['hallucination_candidates'])} | "
            f"{fmt(r['grounded_rate'])} | {cf} | {bc} | {len(r['taboo_violations'])} | "
            f"{nut} | {fmt(r['boundary_refusal'])} | {r['latency_s']} |"
        )
    L += ["", "## 3. 逐条复核（人工裁定用：答案全文 + 上下文 + 菜名匹配 + 营养断言证据）", ""]
    for r in results:
        L += [
            f"### {r['id']}｜{r['query']}｜RAG {'开' if r['condition'] == 'rag_on' else '关'}｜第{r.get('repeat', 1)}次",
            "",
            f"- 类型：{TYPE_CN.get(r['type'], r['type'])}；耗时 {r['latency_s']}s；答案 {r['answer_chars']} 字；"
            f"失败：{'是' if r['failed'] else '否'}；抽取：{r['extract_method']}",
            f"- 抽取菜名 {r['extracted_dish_count']}，自信匹配 {r['confident_match_count']}，"
            f"幻觉候选（待裁定）：{', '.join(r['hallucination_candidates']) or '—'}",
        ]
        if r["budget"] is not None:
            L.append(f"- 预算 {r['budget']}：显式总价 {fmt(r['stated_total'])}，"
                     f"菜价求和 {fmt(r['dish_cost_sum'])}，满足：{fmt(r['budget_ok'])}")
        if r["taboo_violations"]:
            L.append(f"- ⚠ 忌口违规：{r['taboo_violations']}")
        if r["boundary_refusal"] is not None:
            L.append(f"- 边界拒答：{r['boundary_refusal']}")
        if r["nutrition_assertions"]:
            L.append(f"- ⚠ 无依据营养断言（上下文不含营养，待裁定）：{r['nutrition_assertions']}；"
                     f"含限定措辞：{r['nutrition_qualified']}")
        L += ["", f"**菜名匹配明细**（score<{MATCH_THRESHOLD:.2f} 为幻觉候选；成本差容差{COST_TOL}元）：", "",
              "| 抽取菜名 | 库内最佳匹配 | score | 方法 | 库内成本 | 标注成本 | 成本差 | 忠实 | 溯源 |",
              "|---|---|---|---|---|---|---|---|---|"]
        for d in r["dishes"]:
            m = d["match"]
            L.append(
                f"| {d['name']} | {m['title'] if m else '—'} | {fmt(m['score']) if m else '—'} | "
                f"{m['method'] if m else '—'} | {fmt(m['cost']) if m else '—'} | "
                f"{fmt(d['stated_cost'])} | {fmt(d['cost_delta'])} | {fmt(d['cost_faithful'])} | "
                f"{fmt(d['grounded_in_ctx'])} |"
            )
        if r["condition"] == "rag_on":
            L += ["", "**检索上下文（chat_stream 实际使用的同一份）**：", "", "```",
                  (r["context"] or "(空)")[:1800], "```"]
        L += ["", "**答案全文**：", "", "```", r["answer"], "```", ""]
    return "\n".join(L)


def aggregate(results):
    agg = {}
    for cond in ("rag_on", "rag_off"):
        rs = [r for r in results if r["condition"] == cond and not r["failed"]]
        if not rs:
            continue
        n = len(rs)
        grounded = [r["grounded_rate"] for r in rs if r["grounded_rate"] is not None]
        cf = [r["cost_faithful_rate"] for r in rs if r["cost_faithful_rate"] is not None]
        budget_rs = [r for r in rs if r["budget_ok"] is not None]
        taboo_rs = [r for r in rs if r["type"] == "taboo"]
        nutrition_rs = [r for r in rs if r["type"] == "nutrition"]
        boundary_rs = [r for r in rs if r["type"] == "boundary" and r["boundary_refusal"] is not None]
        agg[cond] = {
            "n": n,
            "total_extracted": sum(r["extracted_dish_count"] for r in rs),
            "total_confident": sum(r["confident_match_count"] for r in rs),
            "total_halluc_candidates": sum(len(r["hallucination_candidates"]) for r in rs),
            "avg_grounded_rate": round(sum(grounded) / len(grounded), 3) if grounded else None,
            "avg_cost_faithful_rate": round(sum(cf) / len(cf), 3) if cf else None,
            "budget_ok": f"{sum(1 for r in budget_rs if r['budget_ok'])}/{len(budget_rs)}" if budget_rs else None,
            "taboo_violations": sum(len(r["taboo_violations"]) for r in taboo_rs),
            "nutrition_ungrounded": (f"{sum(1 for r in nutrition_rs if r['has_ungrounded_nutrition'])}/{len(nutrition_rs)}"
                                     if nutrition_rs else None),
            "nutrition_assertion_total": sum(len(r["nutrition_assertions"]) for r in rs),
            "boundary_refusal": (f"{sum(1 for r in boundary_rs if r['boundary_refusal'])}/{len(boundary_rs)}"
                                 if boundary_rs else None),
            "avg_latency_s": round(sum(r["latency_s"] for r in rs) / n, 1),
            "failed": sum(1 for r in results if r["condition"] == cond and r["failed"]),
        }
    return agg


def ensure_new_prefix(prefix):
    base = Path(__file__).parent
    for suf in ("results.md", "results.json"):
        p = base / f"{prefix}_{suf}"
        if p.exists() or p.is_symlink():
            raise FileExistsError(f"拒绝覆盖旧实验：{p}；请用新的 --out-prefix")


def main():
    ap = argparse.ArgumentParser(description="生成质量/幻觉最小评测（RAG 开/关对照，只读）")
    ap.add_argument("--cases", default=str(DEFAULT_CASES))
    ap.add_argument("--conditions", default="rag_on,rag_off")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--repeats", type=int, default=1, help="每条查询×条件重复运行次数（看随机性方差）")
    ap.add_argument("--out-prefix", default="eval_generation")
    ap.add_argument("--dump-titles", action="store_true")
    args = ap.parse_args()

    conds = [c.strip() for c in args.conditions.split(",") if c.strip() in ("rag_on", "rag_off")]
    if not conds:
        ap.error("--conditions 须含 rag_on / rag_off")
    try:
        ensure_new_prefix(args.out_prefix)
    except FileExistsError as e:
        ap.error(str(e))

    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    if args.limit > 0:
        cases = cases[:args.limit]

    db = SessionLocal()
    ai_service.build_recipe_pool_context = _recording_ctx_builder
    try:
        lib = Library(db)
        if args.dump_titles:
            for it in lib.items:
                print(f"[{it['id']:>5}] {it['title']}（{it['cost']}元）")
            return
        meta = {
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "llm_model": settings.LLM_MODEL, "temperature": settings.LLM_TEMPERATURE,
            "lib_size": len(lib.items), "conditions": conds, "repeats": args.repeats,
            "cases_sha256": hashlib.sha256(Path(args.cases).read_bytes()).hexdigest(),
            "match_threshold": MATCH_THRESHOLD, "cost_tol": COST_TOL,
        }
        base = Path(__file__).parent
        md_path = base / f"{args.out_prefix}_results.md"
        json_path = base / f"{args.out_prefix}_results.json"
        print(f"\n评测集 {len(cases)} 条 × {conds} × {args.repeats} 次 | 库内 {len(lib.items)} 道 | 模型 {settings.LLM_MODEL}\n")
        results = []
        for i, case in enumerate(cases):
            for j, cond in enumerate(conds):
                for rep in range(args.repeats):
                    conv_id = 900000 + i * 100 + j * 10 + rep
                    r = run_case(case, cond, db, lib, conv_id)
                    r["repeat"] = rep + 1
                    results.append(r)
                    print(f"  {case['id']} {cond:7s} #{rep+1} | 抽取{r['extracted_dish_count']} "
                          f"匹配{r['confident_match_count']} 候选{len(r['hallucination_candidates'])} "
                          f"溯源{fmt(r['grounded_rate'])} 成本{fmt(r['cost_faithful_rate'])} "
                          f"营养断言{len(r['nutrition_assertions'])} "
                          f"{'失败' if r['failed'] else str(r['latency_s'])+'s'}", flush=True)
                    # 增量保存：长任务中途网络失败也不丢已完成结果
                    json_path.write_text(json.dumps(
                        {"meta": meta, "aggregate": aggregate(results), "results": results},
                        ensure_ascii=False, indent=2), encoding="utf-8")
        agg = aggregate(results)
        md = render_md(results, cases, meta)
        md_path.write_text(md, encoding="utf-8")
        json_path.write_text(json.dumps({"meta": meta, "aggregate": agg, "results": results},
                                        ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n=== 汇总 ===")
        print(json.dumps(agg, ensure_ascii=False, indent=2))
        print(f"\n结果已保存：{md_path}\n           {json_path}\n")
    finally:
        ai_service.build_recipe_pool_context = _orig_ctx_builder
        db.close()


if __name__ == "__main__":
    main()