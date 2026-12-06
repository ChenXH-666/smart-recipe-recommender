# -*- coding: utf-8 -*-
"""CAP-001-WEB 知识通道联网增强测试（W01~W13）。

隔离策略：requests.post / rag_service._rerank_texts / ai_service._get_llm 全部 mock，
零真实 Tavily / SiliconFlow / LLM 消耗。
"""
import asyncio
import re
from types import SimpleNamespace

import pytest

import app.services.ai_service as ai
import app.services.rag_service as rag
import app.services.web_search_service as ws

KNOWLEDGE_MSG = "淡奶油打发过头了，已经有点呈豆腐渣状，还能救回来吗？"


class _FakeResp:
    """模拟 requests.post 返回；status_code >= 400 时 raise_for_status 抛错。"""

    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _result(title, url, content, score=0.8):
    return {"title": title, "url": url, "content": content, "score": score}


def _payload(results):
    return {"results": results}


def _long_content(tail=""):
    """≥80 字、含参数与动作词的正文，保证通过内容长度过滤。"""
    return (
        "淡奶油打发过度后会出现油水分离，表面呈豆腐渣状，这是乳脂结构被破坏的表现。"
        "可尝试隔水加热至约30℃并低速重新搅拌，观察是否能恢复顺滑状态。"
        "若仍然无法恢复，可改作黄油或烘焙配料使用，不要直接倒掉。"
        "日常保存时建议冷藏密封，并在使用前回温到10℃左右再打发。"
        + tail
    )


def _fake_llm(captured, answer="答复"):
    async def fake_astream(messages):
        captured.extend(messages)
        yield SimpleNamespace(content=answer)
    return SimpleNamespace(astream=fake_astream)


def _run(message, db=None, conversation_id=1, use_rag=True):
    async def collect():
        return [event async for event in ai.chat_stream(
            message, conversation_id, use_rag=use_rag, db=db, restriction_set=set(),
        )]
    return asyncio.run(collect())


def _stages(events):
    return [e["stage"] for e in events if e["type"] == "stage"]


@pytest.fixture(autouse=True)
def _web_baseline(monkeypatch):
    """逐用例隔离：清记忆、恢复分流与联网默认配置、精排默认不可用（走 Tavily 原序）。"""
    ai._conversation_memories.clear()
    rag._kw_index = None
    monkeypatch.setattr(ai.settings, "AI_INTENT_ENABLED", True)
    monkeypatch.setattr(ai.settings, "AI_INTENT_LLM_ENABLED", False)
    monkeypatch.setattr(ai.settings, "AI_INTENT_ANCHOR_RECALL", False)
    monkeypatch.setattr(ws.settings, "AI_KNOWLEDGE_WEB_SEARCH_ENABLED", True)
    monkeypatch.setattr(ws.settings, "TAVILY_API_KEY", "test-tavily-key")
    monkeypatch.setattr(ws.settings, "TAVILY_API_URL", "https://api.tavily.com/search")
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_TIMEOUT", 10)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MAX_RESULTS", 10)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_KEEP_RESULTS", 5)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MIN_SCORE", 0.2)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MIN_CONTENT_CHARS", 80)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MIN_CONTENT_CHARS_HIGH_SCORE", 60)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_HIGH_SCORE_RELAX", 0.7)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MAX_PER_DOMAIN", 1)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_RERANK_ENABLED", True)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MAX_CHARS_PER_RESULT", 400)
    monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MAX_TOTAL_CHARS", 2500)
    monkeypatch.setattr(rag, "_rerank_texts", lambda query, documents: None)
    yield
    ai._conversation_memories.clear()
    rag._kw_index = None


# ------------------------------ W01~W08 链路接入与降级 ------------------------------

class TestKnowledgeWebSearch:
    def test_w01_knowledge_uses_web_prompt_and_evidence(self, monkeypatch):
        """知识型 + 开关开 + 有结果：调搜索、切联网提示词、证据带编号与链接。"""
        results = [
            _result("淡奶油打发过度如何补救",
                    "https://www.xiachufang.com/recipe/1?utm_source=test",
                    _long_content(), 0.9),
            _result("奶油打发失败的原因",
                    "https://www.meishichina.com/recipe/2",
                    _long_content("还可以加入少量新奶油重新搅拌。"), 0.8),
            _result("烘焙奶油基础知识",
                    "https://www.douguo.com/recipe/3",
                    _long_content("注意不要过度打发。"), 0.7),
        ]
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
            return _FakeResp(_payload(results))

        monkeypatch.setattr(ws.requests, "post", fake_post)
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "可以先隔水加热。"))

        events = _run(KNOWLEDGE_MSG, db=object())

        assert len(calls) == 1
        assert calls[0]["json"]["query"] == KNOWLEDGE_MSG
        assert calls[0]["json"]["max_results"] == 10
        assert calls[0]["json"]["search_depth"] == "basic"
        assert calls[0]["timeout"] == 10

        assert captured[0].content == ai.KNOWLEDGE_WEB_PROMPT
        user_msg = captured[-1].content
        assert user_msg.startswith(KNOWLEDGE_MSG)
        assert "网络检索资料" in user_msg
        assert "[1]" in user_msg and "来源：" in user_msg
        assert "https://www.xiachufang.com/recipe/1?utm_source=test" in user_msg
        assert _stages(events) == ["web_search", "generate"]

    @pytest.mark.parametrize("mode", ["timeout", "http_error", "bad_json"])
    def test_w02_search_failure_falls_back(self, monkeypatch, mode):
        """搜索超时 / 非 200 / JSON 非法 → 纯知识通道，流式正常结束。"""
        def fake_post(*args, **kwargs):
            if mode == "timeout":
                raise TimeoutError("search timeout")
            if mode == "http_error":
                return _FakeResp({}, status_code=500)
            return _FakeResp("not-a-dict")

        monkeypatch.setattr(ws.requests, "post", fake_post)
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "答复"))

        events = _run(KNOWLEDGE_MSG, db=object())

        assert captured[0].content == ai.KNOWLEDGE_PROMPT
        assert captured[-1].content == KNOWLEDGE_MSG
        assert _stages(events) == ["web_search", "generate"]
        assert [e["text"] for e in events if e["type"] == "chunk"] == ["答复"]

    @pytest.mark.parametrize("results", [
        [],                                                        # 空 results
        [_result("太短的页面", "https://a.example.com/1", "很短", 0.9)],   # 过滤后为空
        [_result("低分页面", "https://b.example.com/2", _long_content(), 0.05)],
    ])
    def test_w03_empty_or_filtered_out_falls_back(self, monkeypatch, results):
        monkeypatch.setattr(ws.requests, "post",
                            lambda *a, **k: _FakeResp(_payload(results)))
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "答复"))

        events = _run(KNOWLEDGE_MSG, db=object())

        assert captured[0].content == ai.KNOWLEDGE_PROMPT
        assert captured[-1].content == KNOWLEDGE_MSG
        assert [e["text"] for e in events if e["type"] == "chunk"] == ["答复"]

    def test_w04_missing_key_skips_http(self, monkeypatch):
        """未配置 Key：不发 HTTP，直接纯知识通道。"""
        monkeypatch.setattr(ws.settings, "TAVILY_API_KEY", "")
        calls = []
        monkeypatch.setattr(ws.requests, "post",
                            lambda *a, **k: calls.append(1) or _FakeResp(_payload([])))
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "答复"))

        events = _run(KNOWLEDGE_MSG, db=object())

        assert calls == []
        assert captured[0].content == ai.KNOWLEDGE_PROMPT
        assert _stages(events) == ["generate"]

    def test_w05_master_switch_off_skips_search(self, monkeypatch):
        """总开关关闭：知识型也不调搜索。"""
        monkeypatch.setattr(ws.settings, "AI_KNOWLEDGE_WEB_SEARCH_ENABLED", False)
        calls = []
        monkeypatch.setattr(ws.requests, "post",
                            lambda *a, **k: calls.append(1) or _FakeResp(_payload([])))
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm([], "答复"))

        events = _run(KNOWLEDGE_MSG, db=object())

        assert calls == []
        assert _stages(events) == ["generate"]

    @pytest.mark.parametrize(("message", "use_rag"), [
        ("50元两个人的晚餐", True),        # 检索推荐型
        ("今天天气怎么样", True),          # 无关越界型
        (KNOWLEDGE_MSG, False),            # use_rag=False 基线
    ])
    def test_w06_channel_isolation(self, monkeypatch, message, use_rag):
        """非知识通道一律不触发联网检索。"""
        calls = []
        monkeypatch.setattr(ws.requests, "post",
                            lambda *a, **k: calls.append(1) or _FakeResp(_payload([])))
        monkeypatch.setattr(ai, "build_recipe_pool_context", lambda *a, **k: "菜1｜红烧肉")
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm([], "答复"))

        _run(message, db=object(), use_rag=use_rag)

        assert calls == []

    def test_w08_event_sequence(self, monkeypatch):
        """事件序列：联网检索 stage 在前，且不出现菜谱候选池 retrieve 阶段。"""
        monkeypatch.setattr(ai, "build_recipe_pool_context",
                            lambda *a, **k: (_ for _ in ()).throw(
                                AssertionError("知识型不应走候选池")))
        monkeypatch.setattr(ws.requests, "post", lambda *a, **k: _FakeResp(_payload([
            _result("补救方法", "https://www.xiachufang.com/a", _long_content(), 0.9),
        ])))
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "答复"))

        events = _run(KNOWLEDGE_MSG, db=object())

        stage_events = [e for e in events if e["type"] == "stage"]
        assert stage_events[0]["stage"] == "web_search"
        assert "网络资料" in stage_events[0]["text"]
        assert all(e["stage"] != "retrieve" for e in stage_events)


# ------------------------------ W09~W13 筛选、精排与压缩 ------------------------------

class TestEvidenceSelection:
    def test_w07_single_and_total_budget(self, monkeypatch):
        """单条预算与总量预算双截断：超预算时从后往前减少注入条数。"""
        monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MAX_CHARS_PER_RESULT", 50)
        monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MAX_TOTAL_CHARS", 150)
        long_body = "淡奶油打发过度会出现油水分离，这是乳脂结构被破坏的表现。" * 6
        results = [
            _result(f"证据{i}", f"https://www.site{i}.com/a", long_body, 0.9 - i * 0.01)
            for i in range(5)
        ]
        monkeypatch.setattr(ws.requests, "post",
                            lambda *a, **k: _FakeResp(_payload(results)))

        evidence = ws.search_cooking_knowledge(KNOWLEDGE_MSG)

        assert evidence
        blocks = evidence.split("\n\n")
        assert 1 <= len(blocks) < 5
        for block in blocks:
            body = block.split("\n")[1]
            assert len(body) <= 50

    def test_w07_compress_keeps_sentence_boundary(self):
        content = "第一句包含具体参数，温度约30℃，需要隔水加热并搅拌。" * 10
        out = ws._compress_content(content, KNOWLEDGE_MSG, 60)
        assert 0 < len(out) <= 60
        for unit in out.split("。"):
            assert unit in content

    def test_w09_rule_filter(self):
        """低 score、短内容、广告导流页被剔除。"""
        results = [
            _result("正常证据", "https://www.xiachufang.com/a", _long_content(), 0.9),
            _result("低分证据", "https://www.meishichina.com/b", _long_content(), 0.1),
            _result("短内容", "https://www.douguo.com/c", "很短", 0.9),
            _result("领取优惠券", "https://ad.example.com/d", _long_content(), 0.8),
        ]
        kept = ws._filter_results(results)
        assert [r["title"] for r in kept] == ["正常证据"]

    def test_w10_url_dedupe_and_domain_limit(self):
        """归一化 URL 去重保留高分；同一注册域名仅保留最高分者。"""
        results = [
            _result("A 追踪参数版",
                    "https://www.example.com/a?utm_source=x&spm=y#top",
                    _long_content(), 0.5),
            _result("B 归一化高分版", "https://www.example.com/a", _long_content(), 0.9),
            _result("C 同域条", "https://m.example.com/b", _long_content(), 0.8),
            _result("D 异域条", "https://other.cn/c", _long_content(), 0.7),
        ]
        kept = ws._dedupe_and_limit(results)
        assert [r["title"] for r in kept] == ["B 归一化高分版", "D 异域条"]

    def test_w11_rerank_changes_order_and_falls_back(self, monkeypatch):
        """精排分改变排序；精排异常回退 Tavily score 原序。"""
        results = [
            _result("Tavily 高分", "https://www.xiachufang.com/a", _long_content(), 0.9),
            _result("精排高分", "https://www.meishichina.com/b", _long_content(), 0.3),
        ]
        monkeypatch.setattr(ws.requests, "post",
                            lambda *a, **k: _FakeResp(_payload(results)))
        monkeypatch.setattr(rag, "_rerank_texts", lambda query, docs: [0.1, 0.95])

        evidence = ws.search_cooking_knowledge(KNOWLEDGE_MSG)
        assert evidence.startswith("[1] 精排高分")

        def boom(query, docs):
            raise RuntimeError("rerank down")

        monkeypatch.setattr(rag, "_rerank_texts", boom)
        evidence = ws.search_cooking_knowledge(KNOWLEDGE_MSG)
        assert evidence.startswith("[1] Tavily 高分")

    def test_w12_sentence_compression(self):
        """参数/动作句保留、广告句剔除、选句按原文顺序拼接。"""
        content = (
            "淡奶油打发过度后会出现油水分离，表面呈豆腐渣状。"
            "可尝试隔水加热至约30℃并低速重新搅拌5分钟。"
            "若仍无法恢复，可改作黄油使用。"
            "想要更多烘焙技巧请关注我并点赞转发。"
        )
        out = ws._compress_content(content, "淡奶油打发过头怎么补救", 400)
        assert "30℃" in out and "隔水加热" in out
        assert "关注我" not in out
        assert out.index("油水分离") < out.index("隔水加热") < out.index("改作黄油")

    def test_w13_fewer_than_keep_injects_actual_count(self, monkeypatch):
        """精选不足 5 条时按实际数量注入，不凑数。"""
        results = [
            _result("证据一", "https://www.xiachufang.com/a", _long_content(), 0.9),
            _result("证据二", "https://www.meishichina.com/b", _long_content(), 0.8),
        ]
        monkeypatch.setattr(ws.requests, "post",
                            lambda *a, **k: _FakeResp(_payload(results)))

        evidence = ws.search_cooking_knowledge(KNOWLEDGE_MSG)

        assert evidence.count("来源：") == 2
        assert "[1]" in evidence and "[2]" in evidence and "[3]" not in evidence

    def test_w14_noise_sentences_removed(self):
        """图片占位、社交元数据、平台引导语整句剔除，正文不受影响。"""
        content = (
            "淡奶油打发过度后会出现油水分离，表面呈豆腐渣状。"
            "[Image: Photo by @t_sweet_lab on April 22, 2026.]。"
            "- Posted: 2026-04-22T10:00:12+00:00。"
            "- Likes: 10。- Comments: 0。- Slides: 3。"
            "展开全文。"
            "记住：打发过头不等于完全报废。"
            "点击阅读原文。"
            "[...]。"
        )
        out = ws._compress_content(content, "淡奶油打发过头怎么补救", 400)
        assert "豆腐渣" in out and "完全报废" in out
        for noise in ("Image", "Posted", "Likes", "Comments", "Slides",
                      "展开全文", "点击阅读原文", "[...]"):
            assert noise not in out

    def test_w15_no_consecutive_punctuation_and_order(self):
        """切句保留原句末标点，拼接不重复补句号，且句序不变。"""
        content = (
            "打发过程中温度过高，\n"
            "才是导致油水分离的最大原因。\n"
            "常用的打发程度有3种：\n"
            "第一种打到六分发就要停止；"
            "第二种打到八分发就要停止；"
            "第三种打到九分发就要停止。"
        )
        out = ws._compress_content(content, "淡奶油打发过头怎么补救", 400)
        assert not re.search(r"[，。、；：！？]{2,}", out)
        assert "，。" not in out
        assert out.index("温度过高") < out.index("最大原因")
        assert out.index("最大原因") < out.index("3种") < out.index("九分发")

    def test_w16_short_content_thresholds(self):
        """<60 剔除；60~80 低分剔除；60~80 高分保留；≥80 正常按 min_score。"""
        results = [
            _result("低于放宽门槛", "https://a.example.com/1", "短" * 59, 0.9),
            _result("低分短内容", "https://b.example.com/2", "短" * 65, 0.5),
            _result("高分短答案", "https://c.example.com/3", "短" * 65, 0.9),
            _result("标准长度低分", "https://d.example.com/4", "短" * 85, 0.25),
        ]
        kept = ws._filter_results(results)
        assert [r["title"] for r in kept] == ["高分短答案", "标准长度低分"]

    def test_w16_thresholds_are_config_driven(self, monkeypatch):
        """短内容门槛读配置而非硬编码。"""
        monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MIN_CONTENT_CHARS", 100)
        monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_MIN_CONTENT_CHARS_HIGH_SCORE", 70)
        monkeypatch.setattr(ws.settings, "AI_WEB_SEARCH_HIGH_SCORE_RELAX", 0.99)
        results = [_result("85字0.9分", "https://a.example.com/1", "短" * 85, 0.9)]
        assert ws._filter_results(results) == []
