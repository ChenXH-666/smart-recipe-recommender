"""
意图分类服务 —— CAP-001 能力边界意图分流（规则版）

把用户问题分为三类，供 ai_service.chat_stream 在生成前选择提示词通道：
  - retrieval：检索推荐型，答案事实依据必须来自库内菜谱/心得；
  - knowledge：烹饪知识型，与做菜相关但库内无对应知识（补救/状态/原理/技巧/替代）；
  - offtopic：无关越界型，与做菜无关。

分类原则（与《实施规划-CAP-001能力边界意图分流.md》一致）：
  1. 规则先行，零额外 LLM 调用；信号词集中定义为模块级常量，
     按 badcase 扩充时同步补测试用例。
  2. 推荐/做法诉求是否决项：混合意图（如"推荐几道补救奶油打发的菜"）优先走
     检索通道，防止误判为知识型后失去库内依据。
  3. 无关型仅在强信号命中且完全不含烹饪词时成立，且先于知识信号判定，
     避免"为什么今天天气……"被通用原理词误判为烹饪知识。
  4. 任何不确定 → retrieval（保守回退，旧行为不退化）。
"""

import re


INTENT_RETRIEVAL = "retrieval"
INTENT_KNOWLEDGE = "knowledge"
INTENT_OFFTOPIC = "offtopic"
VALID_INTENTS = frozenset({INTENT_RETRIEVAL, INTENT_KNOWLEDGE, INTENT_OFFTOPIC})

# 推荐/做法诉求否决项：做菜专用词直接生效；通用词（推荐/怎么做/几道…）
# 需同时处于烹饪语境，避免"怎么做网站""推荐一本小说"被误判为检索诉求。
_COOKING_VETO_RE = re.compile(r"吃什么|做法|正宗|菜谱|菜单|预算|搭配")
_GENERIC_DEMAND_RE = re.compile(
    r"推荐|几道|做什么|做啥|怎么做|如何做|怎样做|咋做|如何制作|怎么制作"
)

# 食物本体信号：命中即可确认处于烹饪语境（不依赖其它烹饪词）
_KNOWLEDGE_FOOD_RES = (
    re.compile(
        r"还能吃|还能喝|还能不能吃|能不能吃|还能不能喝|能不能喝|"
        r"还能.{0,6}吃|还能.{0,6}喝|能不能.{0,6}吃|能不能.{0,6}喝|"
        r"坏没坏|变质|发霉|过期|发黏|变黏|发酸|馊了|异味|发芽|"
        r"熟没熟|粘锅|糊了|柴了|打发过|发不起来|泄了"
    ),
)
# 需烹饪语境的信号：单独出现可能是非烹饪问题（"创业失败""学英语技巧"），
# 必须与烹饪词同时出现才判知识型
_KNOWLEDGE_CONTEXT_RES = (
    re.compile(r"还能救|补救|失败|过头|老了|散了|挽回|挽救|有办法"),
    re.compile(r"如何判断|怎么判断|是不是.{0,10}(?:熟|坏|好)"),
    re.compile(r"有什么技巧|技巧|窍门|办法|方法|妙招"),
    re.compile(r"怎么防止|如何防止|怎么避免|如何避免|怎么处理|如何处理"),
    re.compile(
        r"怎么.{0,6}才|怎样.{0,6}才|"
        r"怎么.{0,4}(?:切|剥|洗|去|挑|选|保存|存放|解冻|泡发|处理|"
        r"焖|煮|蒸|炒|煎|炸|炖|烤|拌|腌|醒|揉|擀|包)"
    ),
    re.compile(r"发酵|发面|醒面|揉面|擀面|去皮|去壳|去骨|去腥|提鲜|增香|上色|挂糊|勾芡"),
    re.compile(r"太辣|太咸|太甜|太酸|太苦|太淡|太软|太硬|太稠|太稀"),
    re.compile(r"没有.{0,20}(?:怎么办|咋办|咋处理|用什么|拿什么|可以用|能用|可以拿|能拿)"),
    re.compile(r"代替|替代"),
    re.compile(r"为什么|原理|什么原因|怎么回事"),
    re.compile(r"怎样|怎么让|如何让|怎么才能|如何才能|怎么办"),
)

# 无关型强信号：仅当完全不含烹饪词时才判无关（"新闻里推荐的家常菜"仍属做菜）
_OFFTOPIC_RE = re.compile(
    r"天气|气温|下雨|代码|编程|程序|软件|股票|股市|基金|理财|房贷|月供|五险一金|"
    r"社保|公积金|彩票|双色球|开奖|新闻|时事|翻译|作文|电影|电视剧|综艺|音乐|歌曲|歌|"
    r"游戏|旅游|旅行|行程|景点|好玩|机票|酒店|简历|面试|考试|学习|英语|数学|物理|"
    r"化学|历史|明朝|清朝|唐朝|宋朝|元朝|朝代|灭亡|政治|手机|电池|电脑|网站|耳机|"
    r"汽车|空调|家电|维修|减肥|健身|跑步|马拉松|半马|训练|篮球|足球|运动|扭伤|脚踝|"
    r"睡眠|睡不着|失眠|笑话|故事|明星|八卦|穿搭|衣服|购物|快递|租房|买房|创业|"
    r"网络|工作|领导|职场|同事|开会|心情|文章|书|小说|宠物|小猫|小狗|养花|植物|"
    r"量子|科学|几点|图片|照片|修图|行李|出差|宝宝|婴儿|育儿|翻身|限行|尾号|车牌|"
    r"交通|感冒|发烧|生病|吃药|起名|名字"
)

# 烹饪词：判定问题是否处于做菜语境（食材/炊具/烹饪动作）
# 刻意不收"面/米/火/酒"等高频歧义单字（面试、小米、火车、喝酒），
# 改用"面粉/糯米/火候/料酒"等明确词
_COOKING_RE = re.compile(
    r"菜|饭|餐|肉|蛋|奶|油|盐|糖|锅|烤|蒸|煮|炒|炸|煎|炖|焖|汤|粥|豆|"
    r"葱|蒜|姜|酱|醋|鱼|虾|蟹|鸡|鸭|鹅|骨|饼|蔬|菇|豆腐|排骨|海鲜|"
    r"食材|调料|烘焙|面粉|糯米|食谱|火候|大火|小火|中火|爆炒|火爆|料理|"
    r"烹饪|厨艺|厨房|便当|面团|面糊|发面|醒面|面包|淀粉|生粉|番茄|西红柿|"
    r"木耳|银耳|海带|紫菜|刀工|刀法|下厨|辅食|料酒|黄酒|米酒|啤酒|酒酿"
)


def has_retrieval_demand(message: str) -> bool:
    """问题是否含明确的推荐/做法诉求（检索型否决项）。

    做菜专用诉求词直接生效；通用词（推荐/怎么做/几道…）需同时处于烹饪语境，
    避免"怎么做网站""推荐一本小说/一支股票"被误判为菜谱检索诉求。
    """
    text = message or ""
    if _COOKING_VETO_RE.search(text):
        return True
    return bool(_GENERIC_DEMAND_RE.search(text) and _COOKING_RE.search(text))


def classify_intent_rule(message: str) -> str:
    """规则分类器：返回 retrieval | knowledge | offtopic；不确定一律 retrieval。

    判定顺序：
      1. 推荐/做法诉求 → retrieval（否决项优先：混合意图始终保留库内依据，
         也避免"天气适合吃什么"被无关信号截走）；
      2. 无关型强信号 + 无任何烹饪词 → offtopic；
      3. 食物本体知识信号（"还能吃""糊了""粘锅"等）→ knowledge；
      4. 需烹饪语境的通用信号（补救/原理/技巧/替代/怎样让等）+ 烹饪词
         → knowledge，避免"创业失败怎么办"被误判；
      5. 其余 → retrieval。
    """
    text = (message or "").strip()
    if not text:
        return INTENT_RETRIEVAL

    if has_retrieval_demand(text):
        return INTENT_RETRIEVAL

    cooking = bool(_COOKING_RE.search(text))

    if _OFFTOPIC_RE.search(text) and not cooking:
        return INTENT_OFFTOPIC

    if any(p.search(text) for p in _KNOWLEDGE_FOOD_RES):
        return INTENT_KNOWLEDGE

    if cooking and any(p.search(text) for p in _KNOWLEDGE_CONTEXT_RES):
        return INTENT_KNOWLEDGE

    return INTENT_RETRIEVAL
