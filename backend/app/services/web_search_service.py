# -*- coding: utf-8 -*-
"""知识通道联网增强（CAP-001-WEB）—— Tavily 检索、筛选精排与句子级压缩。

职责边界：
  - 只服务于"烹饪知识型"问题（由 ai_service 的意图分流决定），检索推荐型 /
    无关越界型 / use_rag=False 基线不会进入本模块；
  - 一次 Tavily /search 调用召回多条网页结果（只扣 1 次额度），再经
    "规则过滤 → URL 归一化去重 + 同域限流 → bge 交叉编码精排 → 精选 K 条 →
    句子级压缩" 得到可直接注入提示词的证据文本；
  - 任何环节失败（无 Key / 超时 / 非 200 / JSON 非法 / 空结果 / 精排异常）
    都返回 None，由调用方降级为纯知识通道，回答不中断。

设计说明见《实施规划-CAP-001知识通道联网增强Tavily.md》。
"""

import logging
import math
import re
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from app.config import get_settings
from app.services import rag_service

logger = logging.getLogger(__name__)
settings = get_settings()

# 结果级广告/导流特征：命中即整条丢弃（比句子级规则更严格，避免污染证据）
_AD_RESULT_RE = re.compile(
    r"领取优惠券|点击购买|立即购买|直播带货|APP\s*下载|下载\s*APP|"
    r"关注公众号|扫码关注|加微信|限时优惠|免费领取"
)

# URL 归一化：去追踪参数（utm_* / spm / from 等）与末尾锚点，统一小写 host
_TRACKING_PARAMS = frozenset({
    "spm", "from", "source", "share", "share_source", "fbclid", "gclid", "yclid",
})
# 两级公共后缀（用于识别同一"注册域名"，如 xiachufang.com / 某个 com.cn 站）
_SECOND_LEVEL_SUFFIXES = frozenset({
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "com.hk", "com.tw",
    "co.uk", "co.jp",
})

# 切句：保留原句末标点，供拼接时原样使用（避免统一补 "。" 产生 "，。"）
_SENTENCE_RE = re.compile(r"[^。！？；!?;\n]+[。！？；!?;]*")
_SENTENCE_END_CHARS = "。！？；!?;"
# 句末已有标点（可带收尾引号/括号）时不再补 "。"
_END_PUNCT_RE = re.compile(r"[。！？；：，、,.!?;:][”’\"'）)\]】]*$")
# 源文本偶有 "温度过高，。"：切句时收束终止符前的逗号/冒号等
_SOURCE_PUNCT_FIX_RE = re.compile(r"[，、：,;:]+([。！？；!?;])")

# 站点噪声行：图片/媒体占位、社交元数据键值行、平台引导语。
# 命中即整句丢弃、不参与打分选句；广告导流词负分规则（_AD_SENTENCE_RE）仍独立保留。
_STANDALONE_BRACKET_RE = re.compile(r"^\s*\[[^\]]*\]\s*[。！？；!?;]*\s*$")
_MEDIA_PLACEHOLDER_RE = re.compile(
    r"\[(?:image|img|photo|picture|图片|图)[^\]]*\]", re.I
)
_META_LINE_RE = re.compile(
    r"^\s*[-*•·]?\s*(?:posted|likes?|comments?|slides?|views?|shares?|followers?)"
    r"\s*[:：]",
    re.I,
)
_PLATFORM_CUE_RE = re.compile(r"展开全文|点击阅读原文|阅读原文|查看全文")

_NUMBER_UNIT_RE = re.compile(
    r"\d|℃|°C|分钟|小时|秒钟|克|千克|毫升|升|勺|汤匙|茶匙|杯|碗|比例|份|度"
)
_ACTION_WORD_RE = re.compile(
    r"步骤|先|再|然后|接着|最后|因为|所以|隔水|加热|冷藏|冷冻|替代|代替|比例|"
    r"搅拌|打发|腌制|焯水|翻炒|焖|炖|烤|蒸|煮|炸|煎|切|放|加|倒|调"
)
# 句子级广告/导流词：打分时 −1.0 压底，选句阶段负分句直接不入选
_AD_SENTENCE_RE = re.compile(
    r"关注我|关注公众号|扫码|加微信|私信|点赞|转发|优惠|下载|"
    r"链接在评论区|公众号|领取"
)
_PUNCT_RE = re.compile(r"[\s，。、；：,.!?！？;:()（）\[\]【】\"'“”‘’《》]+")


def _normalize_url(url: str) -> str:
    """URL 归一化：小写 host、去追踪参数与锚点、去末尾斜杠。"""
    raw = (url or "").strip()
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw.lower()
    if not parts.netloc:
        return raw.lower()
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((
        parts.scheme.lower() or "https",
        parts.netloc.lower(),
        path,
        urlencode(query, doseq=True),
        "",
    ))


def _registered_domain(url: str) -> str:
    """取注册域名（近似）：www.xiachufang.com → xiachufang.com。"""
    try:
        host = urlsplit(url).netloc.lower()
    except ValueError:
        return ""
    host = host.split("@")[-1].split(":")[0]
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return host
    suffix2 = ".".join(parts[-2:])
    if suffix2 in _SECOND_LEVEL_SUFFIXES:
        return ".".join(parts[-3:])
    return suffix2


def _tavily_search(query: str) -> List[Dict]:
    """调用 Tavily /search，返回清洗后的结果列表；网络/协议异常向上抛出。"""
    resp = requests.post(
        settings.TAVILY_API_URL,
        headers={
            "Authorization": f"Bearer {settings.TAVILY_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "query": query,
            "search_depth": "basic",
            "max_results": settings.AI_WEB_SEARCH_MAX_RESULTS,
            "include_answer": False,
            "include_raw_content": False,
        },
        timeout=settings.AI_WEB_SEARCH_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return []

    cleaned: List[Dict] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        title = item.get("title")
        content = item.get("content")
        score = item.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)) \
                or not math.isfinite(score):
            score = 0.0
        cleaned.append({
            "title": title.strip() if isinstance(title, str) else "",
            "url": url.strip(),
            "content": content.strip() if isinstance(content, str) else "",
            "score": float(score),
        })
    return cleaned


def _filter_results(results: List[Dict]) -> List[Dict]:
    """规则过滤：低分 / 短内容 / 广告导流页。

    短内容分两档：低于放宽门槛直接剔除；介于放宽门槛与标准门槛之间时，
    仅保留高分结果，避免误杀高相关短答案、又不放进上下文不足的低质片段。
    """
    min_chars = settings.AI_WEB_SEARCH_MIN_CONTENT_CHARS
    relaxed_chars = settings.AI_WEB_SEARCH_MIN_CONTENT_CHARS_HIGH_SCORE
    high_score = settings.AI_WEB_SEARCH_HIGH_SCORE_RELAX
    kept = []
    for r in results:
        length = len(r["content"])
        if length < relaxed_chars:
            continue
        if length < min_chars and r["score"] < high_score:
            continue
        if r["score"] < settings.AI_WEB_SEARCH_MIN_SCORE:
            continue
        if _AD_RESULT_RE.search(r["title"]) or _AD_RESULT_RE.search(r["content"]):
            continue
        kept.append(r)
    return kept


def _dedupe_and_limit(results: List[Dict]) -> List[Dict]:
    """URL 归一化去重（保留高分）+ 同域限流（每域只留高分条目）。"""
    best_by_url: Dict[str, Dict] = {}
    for r in results:
        key = _normalize_url(r["url"])
        r["normalized_url"] = key
        existing = best_by_url.get(key)
        if existing is None or r["score"] > existing["score"]:
            best_by_url[key] = r

    ordered = sorted(best_by_url.values(), key=lambda x: x["score"], reverse=True)
    limit = max(1, settings.AI_WEB_SEARCH_MAX_PER_DOMAIN)
    per_domain: Dict[str, int] = {}
    kept = []
    for r in ordered:
        domain = _registered_domain(r["url"])
        if per_domain.get(domain, 0) >= limit:
            logger.debug(f"网络证据同域限流丢弃：{r['url']}")
            continue
        per_domain[domain] = per_domain.get(domain, 0) + 1
        kept.append(r)
    return kept


def _rerank_results(query: str, results: List[Dict]) -> List[Dict]:
    """bge 交叉编码精排；失败/未配置回退 Tavily score 原序（不阻断）。"""
    if not settings.AI_WEB_SEARCH_RERANK_ENABLED or len(results) < 2:
        return results
    documents = [f"{r['title']}。{r['content']}" for r in results]
    try:
        scores = rag_service._rerank_texts(query, documents)
    except Exception as e:
        logger.warning(f"网络证据精排异常，回退 Tavily score 原序: {e}")
        return results
    if not scores or len(scores) != len(results):
        return results
    for r, score in zip(results, scores):
        r["rerank_score"] = score
    return [
        r for _, r in sorted(
            zip(scores, results), key=lambda pair: pair[0], reverse=True
        )
    ]


def _char_bigrams(text: str) -> set:
    """字符级 bigram 集合（去标点空白），用于句子与问题的重合度打分。"""
    chars = _PUNCT_RE.sub("", text or "")
    return {chars[i:i + 2] for i in range(len(chars) - 1)}


def _sentence_score(sentence: str, query_bigrams: set, index: int) -> float:
    """单句信息密度打分：与问题重合 + 参数 + 动作 + 首句 − 广告导流。"""
    score = 0.0
    if query_bigrams:
        score += len(query_bigrams & _char_bigrams(sentence)) / len(query_bigrams)
    if _NUMBER_UNIT_RE.search(sentence):
        score += 0.6
    if _ACTION_WORD_RE.search(sentence):
        score += 0.5
    if index == 0:
        score += 0.2
    if _AD_SENTENCE_RE.search(sentence):
        score -= 1.0
    return score


def _is_noise_sentence(sentence: str) -> bool:
    """站点噪声行：图片/媒体占位、社交元数据键值行、平台引导语。"""
    return bool(
        _STANDALONE_BRACKET_RE.search(sentence)
        or _MEDIA_PLACEHOLDER_RE.search(sentence)
        or _META_LINE_RE.search(sentence)
        or _PLATFORM_CUE_RE.search(sentence)
    )


def _split_sentences(content: str) -> List[str]:
    """按句末标点/换行切句，保留原句末标点并收束源文本的连续标点瑕疵。"""
    fragments = []
    for raw in _SENTENCE_RE.findall(content or ""):
        sentence = raw.strip()
        if not sentence:
            continue
        sentence = _SOURCE_PUNCT_FIX_RE.sub(r"\1", sentence)
        fragments.append(sentence)
    return fragments


def _join_sentences(sentences: List[str]) -> str:
    """按原顺序拼接；前句已有句末标点时不重复补 "。"，避免连续标点。"""
    parts: List[str] = []
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        if parts and not _END_PUNCT_RE.search(parts[-1]):
            parts[-1] += "。"
        parts.append(sentence)
    if parts and not _END_PUNCT_RE.search(parts[-1]):
        parts[-1] += "。"
    return "".join(parts)


def _compress_content(content: str, query: str, max_chars: int) -> str:
    """句子级抽取压缩：先剔噪声行，再按信息密度贪心选句、按原文顺序拼接。"""
    if max_chars <= 0:
        return ""
    fragments = _split_sentences(content)
    sentences = [
        (i, s)
        for i, s in enumerate(fragments)
        if not _is_noise_sentence(s)
        and len(s.rstrip(_SENTENCE_END_CHARS)) >= 6
    ]
    if not sentences:
        return ""

    query_bigrams = _char_bigrams(query)
    scored = sorted(
        (
            (_sentence_score(s, query_bigrams, i), i, s)
            for i, s in sentences
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    # 负分句（广告导流/完全无关）不参与选句；全部负分则该条无可用证据
    candidates = [item for item in scored if item[0] >= 0]
    if not candidates:
        return ""

    selected = []
    used = 0
    for _score, i, s in candidates:
        remaining = max_chars - used
        if remaining <= 0:
            break
        if len(s) > remaining:
            # 单句即超预算：仅首句按预算截断，其余整句跳过，不留半句
            if not selected:
                selected.append((i, s[:remaining]))
                used = max_chars
            continue
        selected.append((i, s))
        used += len(s)

    selected.sort(key=lambda item: item[0])
    return _join_sentences([s for _, s in selected])


def _format_evidence(results: List[Dict]) -> str:
    """格式化"编号 + 标题 + 压缩正文 + 来源链接"；总量超预算从后往前减条数。"""
    blocks: List[str] = []
    total = 0
    for i, r in enumerate(results, 1):
        block = f"[{i}] {r['title']}\n{r['compressed']}\n来源：{r['url']}"
        if blocks and total + len(block) > settings.AI_WEB_SEARCH_MAX_TOTAL_CHARS:
            break
        blocks.append(block)
        total += len(block)
    return "\n\n".join(blocks)


def search_cooking_knowledge(query: str) -> Optional[str]:
    """联网检索烹饪知识证据。

    返回可直接拼到用户消息尾部的证据文本；无 Key / 开关关闭 / 无可用结果 /
    任何异常均返回 None，调用方据此降级纯知识通道。
    """
    if not settings.AI_KNOWLEDGE_WEB_SEARCH_ENABLED:
        return None
    if not settings.TAVILY_API_KEY:
        logger.info("未配置 TAVILY_API_KEY，跳过联网检索（纯知识通道）")
        return None

    try:
        raw = _tavily_search(query)
        filtered = _filter_results(raw)
        deduped = _dedupe_and_limit(filtered)
        if not deduped:
            logger.info(
                f"联网检索无可用结果（原始 {len(raw)} 条），降级纯知识通道：{query}"
            )
            return None

        reranked = _rerank_results(query, deduped)
        selected = reranked[:max(0, settings.AI_WEB_SEARCH_KEEP_RESULTS)]
        if not selected:
            return None

        max_chars = settings.AI_WEB_SEARCH_MAX_CHARS_PER_RESULT
        compressed_results = []
        for r in selected:
            compressed = _compress_content(r["content"], query, max_chars)
            if not compressed:
                continue
            r["compressed"] = compressed
            compressed_results.append(r)
        if not compressed_results:
            logger.info(f"联网结果压缩后为空，降级纯知识通道：{query}")
            return None

        evidence = _format_evidence(compressed_results)
        if not evidence:
            return None

        # 日志存证：原始/过滤/精选条数与每条 title/url/score/精排分，供评审核查
        for rank, r in enumerate(compressed_results, 1):
            logger.info(
                "网络证据[%d] score=%.3f rerank=%s title=%s url=%s",
                rank, r["score"], r.get("rerank_score"), r["title"], r["url"],
            )
        logger.info(
            "联网检索完成：原始 %d 条 → 过滤去重 %d 条 → 精选注入 %d 条（query=%s）",
            len(raw), len(deduped), len(compressed_results), query,
        )
        return evidence
    except Exception as e:
        logger.warning(f"联网检索失败，降级纯知识通道: {e}")
        return None
