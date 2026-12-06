# -*- coding: utf-8 -*-
"""CAP-001 意图分流测试 —— 规则分类 / 三通道 SSE / LLM 合并分类 / 锚点校验 / 开关回退。

隔离策略：
  - chat_stream 的 LLM 一律用假 astream 替换，候选池构建函数用记录型假函数；
  - 向量库用 SimpleNamespace 假对象（_collection.get 提供菜名词表），
    不触碰真实 Chroma / SiliconFlow / MySQL。
"""
import asyncio
from types import SimpleNamespace

import pytest

import app.services.ai_service as ai
import app.services.rag_service as rag
from app.services.intent_service import (
    INTENT_KNOWLEDGE,
    INTENT_OFFTOPIC,
    INTENT_RETRIEVAL,
    classify_intent_rule,
)


@pytest.fixture(autouse=True)
def _intent_baseline(monkeypatch):
    """逐用例隔离：清空对话记忆、清理 BM25 缓存、恢复默认分流配置。"""
    ai._conversation_memories.clear()
    rag._kw_index = None
    monkeypatch.setattr(ai.settings, "AI_INTENT_ENABLED", True)
    monkeypatch.setattr(ai.settings, "AI_INTENT_LLM_ENABLED", False)
    monkeypatch.setattr(ai.settings, "AI_INTENT_ANCHOR_RECALL", False)
    # 零网络隔离：即使本地 .env 开启了联网增强，本文件也不允许触发 Tavily
    monkeypatch.setattr(ai.settings, "AI_KNOWLEDGE_WEB_SEARCH_ENABLED", False)
    monkeypatch.setattr(ai.settings, "TAVILY_API_KEY", "")
    # 联网增强（CAP-001-WEB）隔离：.env 可能已开启联网并配置真实 Key，
    # 不重置会让本文件的"纯知识通道"用例真实调用 Tavily/rerank 消耗额度，
    # 且事件序列多出 web_search 阶段导致断言失败
    monkeypatch.setattr(ai.settings, "AI_KNOWLEDGE_WEB_SEARCH_ENABLED", False)
    monkeypatch.setattr(ai.settings, "TAVILY_API_KEY", "")
    yield
    ai._conversation_memories.clear()
    rag._kw_index = None


def _fake_llm(captured, answer="答复"):
    """假 LLM：记录收到的 messages，返回固定正文。"""
    async def fake_astream(messages):
        captured.extend(messages)
        yield SimpleNamespace(content=answer)
    return SimpleNamespace(astream=fake_astream)


def _run(message, db=None, conversation_id=1):
    async def collect():
        return [event async for event in ai.chat_stream(
            message, conversation_id, use_rag=True, db=db, restriction_set=set(),
        )]
    return asyncio.run(collect())


# ------------------------------ T01~T04 规则分类 ------------------------------

class TestRuleClassifier:
    @pytest.mark.parametrize(("message", "expected"), [
        # T01：补救类知识问题
        ("淡奶油打发过头了，已经有点呈豆腐渣状，还能救回来吗？", INTENT_KNOWLEDGE),
        # T02：预算推荐仍是检索型
        ("50 元两个人晚餐", INTENT_RETRIEVAL),
        # 没想好做什么菜（推荐诉求）不能被"怎么办"类通用信号误判为知识型
        ("今晚不知道做什么饭怎么办", INTENT_RETRIEVAL),
        # T03：混合意图被推荐诉求否决项拦回检索型
        ("推荐几道补救奶油打发的菜", INTENT_RETRIEVAL),
        # T04：无关问题
        ("今天天气怎么样", INTENT_OFFTOPIC),
        # 边界案例：库外推荐仍走检索通道（由检索链路如实拒答）
        ("推荐一道法式分子料理", INTENT_RETRIEVAL),
        # 边界案例：库内有正常做法 → 查做法属检索型
        ("淡奶油怎么打发", INTENT_RETRIEVAL),
        # 边界案例：问补救而非做法 → 知识型
        ("淡奶油打发过头怎么补救", INTENT_KNOWLEDGE),
        # 状态判断 / 原理 / 技巧 / 替代
        ("鸡蛋放冰箱一个月了还能吃吗", INTENT_KNOWLEDGE),
        ("肉为什么柴", INTENT_KNOWLEDGE),
        ("煎鱼不破皮有什么窍门", INTENT_KNOWLEDGE),
        ("做红烧肉没有料酒可以用什么代替", INTENT_KNOWLEDGE),
        ("炒菜没有蚝油用什么提鲜", INTENT_KNOWLEDGE),
        # 非烹饪语境的"为什么/怎么办"不得被知识信号误捕
        ("为什么天空是蓝色的", INTENT_RETRIEVAL),
        ("没有网络怎么办", INTENT_OFFTOPIC),
        ("创业失败怎么办", INTENT_OFFTOPIC),
        ("学英语有什么技巧", INTENT_OFFTOPIC),
        ("面试失败怎么办", INTENT_OFFTOPIC),
        ("如何判断一个人喜不喜欢你", INTENT_RETRIEVAL),
        # 天气 + 吃饭诉求：否决项优先，仍为检索推荐型
        ("今天天气有点热，适合吃什么", INTENT_RETRIEVAL),
        # "推荐"是通用词：非烹饪域的推荐走无关通道
        ("推荐一本好看的小说", INTENT_OFFTOPIC),
        ("推荐一部好看的电影", INTENT_OFFTOPIC),
        # "怎么做/如何做"同样需烹饪语境：建站属无关，红烧肉属检索
        ("怎么做一个自己的个人网站", INTENT_OFFTOPIC),
        ("如何做红烧肉", INTENT_RETRIEVAL),
        ("宝宝辅食怎么做", INTENT_RETRIEVAL),
        # 补救/状态/技巧/替代的口语化表达
        ("米饭煮太软黏成一团了，有办法挽回吗", INTENT_KNOWLEDGE),
        ("面包为什么要二次发酵", INTENT_KNOWLEDGE),
        ("怎么切洋葱才不流泪", INTENT_KNOWLEDGE),
        ("玉米淀粉可以用生粉替代吗", INTENT_KNOWLEDGE),
        ("没有淡奶油可以用牛奶加黄油顶上吗", INTENT_KNOWLEDGE),
        # 非烹饪域扩充：健康、宠物、历史、家电、运动、职场、娱乐
        ("感冒期间可以喝酒吗", INTENT_OFFTOPIC),
        ("小猫连续两天呕吐是怎么回事", INTENT_OFFTOPIC),
        ("明朝是怎么灭亡的", INTENT_OFFTOPIC),
        ("空调开了半小时还不制冷是什么原因", INTENT_OFFTOPIC),
        ("打篮球脚踝扭了应该怎么处理", INTENT_OFFTOPIC),
        ("领导当场点名让我说两句，怎么接比较得体", INTENT_OFFTOPIC),
        ("推荐几首适合跑步听的歌", INTENT_OFFTOPIC),
    ])
    def test_classify(self, message, expected):
        assert classify_intent_rule(message) == expected


# ------------------------------ T05~T08 三通道 SSE ------------------------------

class TestChatStreamChannels:
    def test_knowledge_channel_skips_retrieval_and_uses_knowledge_prompt(self, monkeypatch):
        """T05：知识型不构建候选池，使用独立提示词，不产生库内拒答。"""
        pool_calls = []

        def fake_pool(*args, **kwargs):
            pool_calls.append((args, kwargs))
            return "不应被使用的候选池"

        monkeypatch.setattr(ai, "build_recipe_pool_context", fake_pool)
        captured = []
        monkeypatch.setattr(ai, "_get_llm",
                            lambda: _fake_llm(captured, "可以先隔水加热并重新搅拌。"))
        message = "淡奶油打发过头了，还能救回来吗"

        events = _run(message, db=object())

        assert pool_calls == []
        assert [e["stage"] for e in events if e["type"] == "stage"] == ["generate"]
        assert [e["text"] for e in events if e["type"] == "chunk"] == [
            "可以先隔水加热并重新搅拌。"
        ]
        assert captured[0].content == ai.KNOWLEDGE_PROMPT
        # 知识型不附候选池上下文，原样发送用户问题
        assert captured[-1].content == message
        # 问答照常写入对话记忆
        memory = ai._get_or_create_memory(1)
        contents = [getattr(m, "content", "") for m in memory.chat_memory.messages]
        assert message in contents
        assert "可以先隔水加热并重新搅拌。" in contents

    def test_retrieval_channel_keeps_old_prompt_and_pool(self, monkeypatch):
        """T06：检索型行为零退化 —— 原 SYSTEM_PROMPT、候选池、阶段顺序不变。"""
        seen = {}

        def fake_pool(*args, **kwargs):
            seen["args"] = args
            seen["kwargs"] = kwargs
            return "菜1｜红烧肉｜成本：30元"

        monkeypatch.setattr(ai, "build_recipe_pool_context", fake_pool)
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "建议红烧肉。"))
        message = "50元两个人的晚餐"

        events = _run(message, db=object())

        assert seen["args"][1] == message
        # 规则分类路径不预计算改写，保持候选池内部原有改写流程
        assert seen["kwargs"]["rewrite_precomputed"] is False
        assert seen["kwargs"]["rewritten_query"] is None
        assert captured[0].content == ai.SYSTEM_PROMPT
        assert "参考资料" in captured[-1].content
        assert "红烧肉" in captured[-1].content
        assert [e["stage"] for e in events if e["type"] == "stage"] == [
            "retrieve", "generate",
        ]

    def test_classifier_exception_falls_back_to_retrieval(self, monkeypatch):
        """T07：分类器异常 → 保守回退检索型，流式正常结束。"""
        def boom(_message):
            raise RuntimeError("classifier down")

        monkeypatch.setattr(ai, "classify_intent_rule", boom)
        pool_calls = []
        monkeypatch.setattr(ai, "build_recipe_pool_context",
                            lambda *a, **k: pool_calls.append(1) or "菜1｜红烧肉")
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "答复"))

        events = _run("淡奶油打发过头了还能救吗", db=object())

        assert pool_calls
        assert captured[0].content == ai.SYSTEM_PROMPT
        assert [e["text"] for e in events if e["type"] == "chunk"] == ["答复"]

    def test_llm_classifier_exception_falls_back_to_retrieval(self, monkeypatch):
        """阶段 2 合并分类异常同样回退检索通道，不中断流式回答。"""
        monkeypatch.setattr(ai.settings, "AI_INTENT_LLM_ENABLED", True)

        def boom(_message):
            raise RuntimeError("analyze down")

        monkeypatch.setattr(ai, "analyze_query", boom)
        pool_calls = []
        monkeypatch.setattr(ai, "build_recipe_pool_context",
                            lambda *a, **k: pool_calls.append(1) or "菜1｜红烧肉")
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "答复"))

        events = _run("淡奶油打发过头了还能救吗", db=object())

        assert pool_calls
        assert captured[0].content == ai.SYSTEM_PROMPT
        assert [e["text"] for e in events if e["type"] == "chunk"] == ["答复"]

    def test_offtopic_channel_returns_fixed_reply_without_llm(self, monkeypatch):
        """无关型：固定文案直接返回，不检索、不调用 LLM。"""
        monkeypatch.setattr(ai, "build_recipe_pool_context",
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应检索")))
        monkeypatch.setattr(ai, "_get_llm",
                            lambda: (_ for _ in ()).throw(AssertionError("不应调用 LLM")))

        events = _run("今天天气怎么样", db=object())

        assert [e["text"] for e in events if e["type"] == "chunk"] == [ai.OFFTOPIC_REPLY]
        assert [e for e in events if e["type"] == "stage"] == []
        memory = ai._get_or_create_memory(1)
        contents = [getattr(m, "content", "") for m in memory.chat_memory.messages]
        assert "今天天气怎么样" in contents
        assert ai.OFFTOPIC_REPLY in contents

    def test_use_rag_false_keeps_pure_llm_baseline(self, monkeypatch):
        """use_rag=False（RAG 关评测基线）不做意图分流，沿用原 SYSTEM_PROMPT。"""
        monkeypatch.setattr(ai, "classify_intent_rule",
                            lambda m: (_ for _ in ()).throw(AssertionError("不应分类")))
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "答复"))

        async def collect():
            return [event async for event in ai.chat_stream(
                "淡奶油打发过头了还能救吗", 2, use_rag=False, db=None,
            )]

        events = asyncio.run(collect())
        assert captured[0].content == ai.SYSTEM_PROMPT
        assert [e["text"] for e in events if e["type"] == "chunk"] == ["答复"]

    @pytest.mark.parametrize("message", [
        "淡奶油打发过头了还能救吗",
        "今天天气怎么样",
    ])
    def test_master_switch_off_restores_old_behavior(self, monkeypatch, message):
        """T08：AI_INTENT_ENABLED=False → 所有问题都走旧检索链路。"""
        monkeypatch.setattr(ai.settings, "AI_INTENT_ENABLED", False)
        pool_calls = []
        monkeypatch.setattr(ai, "build_recipe_pool_context",
                            lambda *a, **k: pool_calls.append(1) or "菜1｜红烧肉")
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "答复"))

        events = _run(message, db=object())

        assert pool_calls
        assert captured[0].content == ai.SYSTEM_PROMPT
        assert [e["stage"] for e in events if e["type"] == "stage"] == [
            "retrieve", "generate",
        ]


# ------------------------------ T09 LLM 合并分类与改写 ------------------------------

DOCS = [
    ("菜谱：清蒸鲈鱼", {"source_type": "recipe", "source_id": 1,
                   "title": "清蒸鲈鱼", "tags": "清淡"}),
    ("菜谱：西红柿炒鸡蛋", {"source_type": "recipe", "source_id": 2,
                    "title": "西红柿炒鸡蛋", "tags": "家常菜"}),
    ("菜谱：家常红烧肉", {"source_type": "recipe", "source_id": 3,
                   "title": "家常红烧肉", "tags": "硬菜"}),
]


@pytest.fixture()
def fake_vs(monkeypatch):
    """假向量库：提供菜名词表与向量通道返回，不触碰真实 Chroma。"""
    monkeypatch.setattr(rag, "get_vectorstore", lambda: SimpleNamespace(
        _collection=SimpleNamespace(
            get=lambda include=None, **kwargs: {
                "documents": [c for c, _ in DOCS],
                "metadatas": [m for _, m in DOCS],
            }
        ),
        similarity_search=lambda q, k=None, filter=None: [
            SimpleNamespace(page_content=c, metadata=m) for c, m in DOCS
        ][:k],
    ))


class TestMergedAnalyzeQuery:
    def test_merge_returns_validated_rewrite(self, fake_vs, monkeypatch):
        monkeypatch.setattr(rag.settings, "LLM_API_KEY", "test-key")
        monkeypatch.setattr(rag, "_call_analyze_llm", lambda q: (
            '{"intent": "retrieval", "rewrite": "西红柿炒鸡蛋 家常红烧肉"}'
        ))
        assert rag.analyze_query("下班做什么菜") == (
            INTENT_RETRIEVAL, "西红柿炒鸡蛋 家常红烧肉"
        )

    def test_merge_knowledge_ignores_rewrite(self, fake_vs, monkeypatch):
        monkeypatch.setattr(rag.settings, "LLM_API_KEY", "test-key")
        monkeypatch.setattr(rag, "_call_analyze_llm", lambda q: (
            '{"intent": "knowledge", "rewrite": "红烧肉"}'
        ))
        assert rag.analyze_query("肉为什么柴") == (INTENT_KNOWLEDGE, None)

    def test_merge_mixed_intent_protected_by_rule(self, fake_vs, monkeypatch):
        monkeypatch.setattr(rag.settings, "LLM_API_KEY", "test-key")
        monkeypatch.setattr(rag, "_call_analyze_llm", lambda q: (
            '{"intent": "knowledge", "rewrite": null}'
        ))
        called = []
        monkeypatch.setattr(rag, "plan_query_rewrite",
                            lambda q: called.append(q) or None)
        assert rag.analyze_query("推荐几道补救奶油打发的菜") == (
            INTENT_RETRIEVAL, None
        )
        assert called == ["推荐几道补救奶油打发的菜"]

    @pytest.mark.parametrize("output", [
        "not json",
        '{"intent": "unknown", "rewrite": null}',
        '{"intent": ["retrieval"], "rewrite": null}',
        '{"intent": "retrieval"',
        "",
    ])
    def test_merge_bad_output_falls_back(self, fake_vs, monkeypatch, output):
        monkeypatch.setattr(rag.settings, "LLM_API_KEY", "test-key")
        monkeypatch.setattr(rag, "_call_analyze_llm", lambda q: output)
        assert rag.analyze_query("下班做什么菜") == (INTENT_RETRIEVAL, None)

    def test_merge_timeout_falls_back(self, fake_vs, monkeypatch):
        monkeypatch.setattr(rag.settings, "LLM_API_KEY", "test-key")

        def boom(_query):
            raise TimeoutError("llm timeout")

        monkeypatch.setattr(rag, "_call_analyze_llm", boom)
        assert rag.analyze_query("下班做什么菜") == (INTENT_RETRIEVAL, None)

    def test_merge_entity_query_keeps_no_rewrite(self, fake_vs, monkeypatch):
        monkeypatch.setattr(rag.settings, "LLM_API_KEY", "test-key")
        monkeypatch.setattr(rag, "_call_analyze_llm", lambda q: (
            '{"intent": "retrieval", "rewrite": "清蒸鲈鱼"}'
        ))
        assert rag.analyze_query("清蒸鲈鱼的做法") == (INTENT_RETRIEVAL, None)

    @pytest.mark.parametrize("query,rewrite", [
        ("下班做什么菜", "米其林三星佛跳墙"),                 # 幻觉菜名
        ("预算100元的家常菜", "西红柿炒鸡蛋 家常红烧肉"),      # 丢失预算约束
    ])
    def test_merge_invalid_rewrite_discarded(self, fake_vs, monkeypatch, query, rewrite):
        monkeypatch.setattr(rag.settings, "LLM_API_KEY", "test-key")
        monkeypatch.setattr(rag, "_call_analyze_llm", lambda q: (
            '{"intent": "retrieval", "rewrite": "%s"}' % rewrite
        ))
        assert rag.analyze_query(query) == (INTENT_RETRIEVAL, None)

    def test_missing_api_key_keeps_rule_signal(self, fake_vs, monkeypatch):
        monkeypatch.setattr(rag.settings, "LLM_API_KEY", "")
        monkeypatch.setattr(rag, "_call_analyze_llm",
                            lambda q: (_ for _ in ()).throw(AssertionError("不应调用 LLM")))
        assert rag.analyze_query("肉为什么柴") == (INTENT_KNOWLEDGE, None)

    def test_precomputed_rewrite_skips_inner_llm(self, monkeypatch):
        """构建候选池时传入已算好的改写 → 不再触发 plan_query_rewrite。"""
        monkeypatch.setattr(rag, "plan_query_rewrite",
                            lambda q: (_ for _ in ()).throw(AssertionError("不应触发")))
        captured = {}

        def fake_search(query, **kwargs):
            captured.update(query=query, **kwargs)
            return []

        monkeypatch.setattr(rag, "rag_search", fake_search)
        monkeypatch.setattr(rag, "_get_popular_recipe_ids", lambda *a, **k: [])
        assert rag.build_recipe_pool_context(
            object(), "原查询", rewritten_query="已算好的改写",
            rewrite_precomputed=True,
        ) == ""
        assert captured["query"] == "原查询"
        assert captured["rewritten_query"] == "已算好的改写"


# ------------------------------ T10 锚点检索校验 ------------------------------

class TestKnowledgeAnchor:
    def test_high_score_upgrades(self, monkeypatch):
        monkeypatch.setattr(rag.settings, "AI_INTENT_ANCHOR_THRESHOLD", 0.75)
        seen = {}

        def fake_search(query, **kwargs):
            seen.update(query=query, **kwargs)
            return [{"content": "打发过头的奶油可以隔水加热后重新打发"}]

        monkeypatch.setattr(rag, "rag_search", fake_search)
        monkeypatch.setattr(rag, "_rerank_texts", lambda q, docs: [0.9])

        assert rag.knowledge_anchor_hit("淡奶油打发过头怎么补救") is True
        assert seen["filter_source_type"] == "cooking_note"
        assert seen["rewrite"] is False

    @pytest.mark.parametrize("scores", [[0.5], None, []])
    def test_low_score_or_no_scores_keeps_knowledge(self, monkeypatch, scores):
        monkeypatch.setattr(rag.settings, "AI_INTENT_ANCHOR_THRESHOLD", 0.75)
        monkeypatch.setattr(rag, "rag_search",
                            lambda *a, **k: [{"content": "心得"}])
        monkeypatch.setattr(rag, "_rerank_texts", lambda q, docs: scores)
        assert rag.knowledge_anchor_hit("肉为什么柴") is False

    def test_empty_recall_keeps_knowledge(self, monkeypatch):
        monkeypatch.setattr(rag, "rag_search", lambda *a, **k: [])
        monkeypatch.setattr(rag, "_rerank_texts",
                            lambda q, docs: (_ for _ in ()).throw(AssertionError("不应精排")))
        assert rag.knowledge_anchor_hit("肉为什么柴") is False

    def test_anchor_exception_keeps_knowledge(self, monkeypatch):
        monkeypatch.setattr(rag, "rag_search",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("chroma down")))
        assert rag.knowledge_anchor_hit("肉为什么柴") is False

    def test_anchor_upgrade_switches_chat_stream_to_retrieval(self, monkeypatch):
        """锚点命中后回到检索通道：调用候选池、使用原 SYSTEM_PROMPT。"""
        monkeypatch.setattr(ai.settings, "AI_INTENT_ANCHOR_RECALL", True)
        monkeypatch.setattr(ai, "knowledge_anchor_hit", lambda q: True)
        pool_calls = []
        monkeypatch.setattr(ai, "build_recipe_pool_context",
                            lambda *a, **k: pool_calls.append(1) or "菜1｜红烧肉")
        captured = []
        monkeypatch.setattr(ai, "_get_llm", lambda: _fake_llm(captured, "库内确有相关心得"))

        events = _run("肉为什么柴", db=object())

        assert pool_calls
        assert captured[0].content == ai.SYSTEM_PROMPT
        assert [e["stage"] for e in events if e["type"] == "stage"] == [
            "retrieve", "generate",
        ]
