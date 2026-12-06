"""
应用配置 —— 所有环境变量从 .env 文件读取，通过 Pydantic Settings 管理

【安全建议】生产环境的 API Key 与 JWT Secret 必须通过环境变量传入；
  当前值为开发阶段占位值，上线前请替换为强随机字符串。

【参数说明的写法】每个配置项的取值含义与设计动机都写在字段旁的内联注释里，
本文件不再重复罗列（历史版本顶部有一份逐项说明，与内联注释重复，已删除）。
按组划分如下，可直接跳到对应位置阅读：
  - 数据库 / JWT：连接串拼接、token 有效期
  - RAG 基础：分块大小与重叠、检索条数、批编码、重建断点文件
  - 混合检索：向量 + BM25 双路召回与 RRF 融合、约束类查询跳过关键词通道
  - Rerank 精排：两阶段检索第二级、分数融合权重 α
  - 查询改写：无实体词查询的 LLM 改写、校验与超时回退
  - 意图分流：检索推荐 / 烹饪知识 / 无关越界三通道与锚点校验
  - 知识通道联网增强：Tavily 检索开关、额度口径与证据筛选/压缩预算
各默认值为本项目推荐配置，其评测依据见 PRD.md（检索质量与性能）。
"""

import os

from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    # 应用
    APP_NAME: str = "智能菜谱推荐系统"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = True

    # SQL 日志开关 —— 与 DEBUG 解耦，默认关闭。
    # echo 会把每条 SQL 打印到控制台，演示/压测时明显拖慢且日志爆炸；
    # 需要排查 SQL 时在 .env 设 SQL_ECHO=true 临时开启
    SQL_ECHO: bool = False

    # 数据库 - MySQL
    DB_HOST: str = "localhost"
    DB_PORT: int = 3308
    DB_USER: str = "root"
    DB_PASSWORD: str = "123456"
    DB_NAME: str = "recipe_system"
    DB_CHARSET: str = "utf8mb4"

    @property
    def DATABASE_URL(self) -> str:
        """动态拼接数据库连接 URL"""
        return (
            f"mysql+pymysql://{self.DB_USER}:{self.DB_PASSWORD}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
            f"?charset={self.DB_CHARSET}"
        )

    # JWT —— 密钥必须通过 .env 注入，禁止硬编码
    JWT_SECRET_KEY: str = "CHANGE-ME-IN-PRODUCTION-USE-STRONG-RANDOM-SECRET"  # 仅开发占位，生产环境必须替换
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24小时

    # 已知弱密钥黑名单 —— 启动时校验，防止误用占位值上线
    _WEAK_JWT_SECRETS = frozenset({
        "CHANGE-ME-IN-PRODUCTION-USE-STRONG-RANDOM-SECRET",
        "recipe-system-jwt-secret-key-change-in-production",
        "secret",
        "changeme",
        "",
    })

    @property
    def is_jwt_secret_weak(self) -> bool:
        """JWT 密钥强度自检：黑名单值或长度 < 32 字符视为弱密钥"""
        secret = self.JWT_SECRET_KEY
        return secret in self._WEAK_JWT_SECRETS or len(secret) < 32

    # CORS 白名单 —— 生产环境通过 .env 配置具体域名，逗号分隔
    CORS_ALLOW_ORIGINS: str = "*"  # 开发期允许所有来源；生产环境应配置如 "https://example.com,https://www.example.com"

    # Chroma 向量数据库（本地持久化）
    # ⚠ 注意：ChromaDB 1.5.9 的 Rust 绑定在 Windows 上
    #   不支持含中文字符的持久化路径（会导致 HNSW 索引 data_level0.bin
    #   读取失败，抛出 "Error loading hnsw index"）。
    #   因此此路径必须是不含中文的绝对路径，推荐使用 F:/chroma_db 等纯 ASCII 路径。
    #   如需在其他机器部署，请修改此路径或通过 .env 注入。
    CHROMA_PERSIST_DIR: str = "F:/chroma_db"

    # Embedding（SiliconFlow BGE-M3 模型，1024维，多语言支持）
    EMBEDDING_MODEL: str = "BAAI/bge-m3"
    EMBEDDING_API_KEY: str = ""  # 必须通过 .env 注入，禁止硬编码
    EMBEDDING_API_URL: str = "https://api.siliconflow.cn/v1/embeddings"

    # LLM（默认小米 Mimo mimo-v2.6-flash，走 OpenAI 兼容接口）
    #   - LLM_PROVIDER=mimo 时自动关闭其默认开启的深度思考（thinking.type=disabled）
    #   - Embedding / Rerank 恒用 SiliconFlow（EMBEDDING_API_KEY），与 LLM 相互独立
    LLM_PROVIDER: str = "mimo"
    LLM_MODEL: str = "mimo-v2.6-flash"
    LLM_API_KEY: str = ""  # 必须通过 .env 注入，禁止硬编码
    LLM_BASE_URL: str = "https://api.xiaomimimo.com/v1"
    LLM_TEMPERATURE: float = 0.7  # 0.7 平衡创造性与稳定性
    LLM_MAX_TOKENS: int = 4096  # 至少 4096，避免完整菜单/做法输出被截断
    # 说明：思考模式不提供开关，由 provider 在客户端侧锁定关闭（LLM_PROVIDER=mimo 时
    # 请求体恒传 thinking.type=disabled，见 ai_service._get_llm 与 rag_service 改写调用），
    # 本项目所有 LLM 场景（对话、查询改写）都只需要直接给答案，无深度思考需求

    # 菜谱封面图白名单域名（仅允许专业美食网站，符合项目硬约束）
    RECIPE_COVER_WHITELIST: str = "meishichina.com,xiachufang.com,douguo.com,xiangha.com"

    @property
    def cors_allow_origins_list(self) -> list[str]:
        """解析 CORS 允许的来源列表"""
        if not self.CORS_ALLOW_ORIGINS or self.CORS_ALLOW_ORIGINS == "*":
            return ["*"]
        return [s.strip() for s in self.CORS_ALLOW_ORIGINS.split(",") if s.strip()]

    @property
    def recipe_cover_whitelist_list(self) -> list[str]:
        """解析菜谱封面图白名单域名列表"""
        return [s.strip() for s in self.RECIPE_COVER_WHITELIST.split(",") if s.strip()]

    # RAG 参数
    RAG_TOP_K: int = 5                       # 检索返回的文档块数量
    RAG_CHUNK_SIZE: int = 500                # 文档分块大小（字符数）
    RAG_CHUNK_OVERLAP: int = 50              # 相邻块重叠字符数
    # 对话 RAG：先召回较多候选分块，按菜谱(source_id)去重，再取前 N 道。
    # 提高单轮信息密度（同等 token 塞进更多不重复的真实菜谱），避免模型编造。
    RAG_CHAT_RECALL_K: int = 40              # 向量召回候选分块数（召回率优先）
    RAG_CHAT_MAX_DISHES: int = 12            # 最终喂给模型的去重菜谱上限
    RAG_EMBEDDING_BATCH_SIZE: int = 64       # Embedding API 单次请求最大文本数
    RAG_CHECKPOINT_FILE: str = "./chroma_db/rebuild_checkpoint.json"  # 重建断点文件路径

    # 混合检索（Hybrid Search）：向量召回 + BM25 关键词召回双路并行，RRF 排名融合
    # 只替换 rag_search 的召回段（粗排），后续去重/精排/忌口/预算链路不变。
    # 关键词通道基于 Chroma 全量分块的内存 BM25 索引（标题×3、标签×2 字段加权），
    # 向量同步/删除/重建时自动失效重建；任一通道失败退化为单通道，主链路不受影响。
    RAG_HYBRID_SEARCH: bool = True
    # RRF 平滑常数 k：score(d) = Σ 1/(k + rank_i(d))，业界标准取 60，
    # 控制名次衰减速度（k 越大名次差异越平缓）
    RAG_HYBRID_RRF_K: int = 60
    # 约束类查询（含预算金额/用餐人数）跳过 BM25 关键词通道、退化为纯向量召回：
    # 约束词与泛类别词（"东北""家常"）的字面命中会把同类无关菜推入前排、经 RRF
    # 融合后挤掉语义命中的确切菜谱（回退幅度与修复效果见 PRD.md 5.4 节评测）。
    # 触发判定见 rag_service.query_has_explicit_constraint（预算复用严格正则，
    # "5块排骨"等量词不误判、"30分钟"等时长不触发）；判定基于查询文本，
    # 改写查询需其文本仍含约束才一并跳过（预算硬校验下必然保留，人数取决于
    # 提示词保留）；关闭则维持双通道融合原行为
    RAG_HYBRID_CONSTRAINT_SKIP_KEYWORD: bool = True

    # Rerank 精排（两阶段检索第二级：embedding 粗排召回 → cross-encoder 精排重排序）
    # 仅作用于对话候选池（build_recipe_pool_context），失败/超时自动降级为召回排序
    RERANK_ENABLED: bool = True
    RERANK_MODEL: str = "BAAI/bge-reranker-v2-m3"
    RERANK_API_URL: str = "https://api.siliconflow.cn/v1/rerank"
    RERANK_API_KEY: str = ""                 # 留空时复用 EMBEDDING_API_KEY（同为 SiliconFlow）
    RERANK_TIMEOUT: int = 10                 # 精排请求超时（秒），超时降级不阻塞对话
    RERANK_MAX_CANDIDATES: int = 32          # 送入精排的最大候选菜谱数
    # 分数融合权重：最终排序分 = α×精排相关分 + (1-α)×embedding 召回位置分。
    # 0=纯召回序（关闭精排影响），1=纯精排序；默认 0.5 让精排微调而非推翻粗排好序
    RERANK_ALPHA: float = 0.5

    # 查询改写（Query Rewriting）：仅对"无实体词"的口语化查询触发一次 LLM 改写，
    # 改写结果与原查询双路召回、RRF 融合（原查询召回能力始终保留）。
    # 触发判定：查询与全库菜名无 ≥3 字连续片段命中（如"快手家常菜""减脂晚餐"）；
    # 已含实体词（"清蒸鲈鱼的做法"）直接跳过，不产生 LLM 调用开销。
    # 改写结果须含库内真实菜名、保留预算金额（硬校验仅覆盖预算），否则静默回退原查询。
    RAG_QUERY_REWRITE: bool = True
    RAG_QUERY_REWRITE_TIMEOUT: int = 10      # 改写 LLM 调用超时（秒），超时回退原查询
    # 精排打分查询：改写生效时用「原查询＋改写文本」拼接打分（未触发/回退仍用原查询）。
    # 口语化原查询会让交叉编码对相关菜给低分、压出前 K（阶段诊断：相关菜 西红柿炒鸡蛋
    # 精排分 0.57→0.97、终序 19→3）；只用改写文本则精排被聚焦的菜名主导、类别覆盖受损
    # （单变量对照中类别组 MRR 0.583→0.500）；关闭则维持旧行为
    RAG_RERANK_QUERY_REWRITE: bool = True

    # 意图分流（CAP-001）：生成前把用户问题分为检索推荐型 / 烹饪知识型 / 无关越界型，
    # 各走独立系统提示词通道。背景见问题报告（做菜问题能力边界）：
    # 失败补救、状态判断、原理、技巧、食材替代类问题与做菜高度相关，但菜谱库只有
    # 正常做法，走检索通道会被"只能按资料回答"的硬约束逼成拒答或硬答。
    # 关闭 AI_INTENT_ENABLED 即完全恢复旧行为（单一 SYSTEM_PROMPT + 全量检索）。
    AI_INTENT_ENABLED: bool = True
    # 阶段 2：用一次 LLM 调用合并"意图分类 + 查询改写"（默认关闭，仅用规则分类）。
    # 开启后检索型问题的改写由同一次调用产出，不额外增加 LLM 调用次数；
    # 关闭则规则分类零额外开销，检索链路与旧版完全一致。
    AI_INTENT_LLM_ENABLED: bool = False
    AI_INTENT_LLM_TIMEOUT: int = 10          # 合并分类调用超时（秒），与改写超时同量级
    # 阶段 3（可选）：知识型分类后做一次锚点检索，若库内心得高分覆盖问题则
    # 升级回检索通道；锚点结果不注入上下文，避免主题锚点被误当事实依据。
    AI_INTENT_ANCHOR_RECALL: bool = False
    AI_INTENT_ANCHOR_THRESHOLD: float = 0.75  # 心得锚点升级阈值（rerank 分，待评测标定）

    # 知识通道联网增强（CAP-001-WEB）：仅烹饪知识型问题触发 Tavily 检索，为通用知识
    # 答案补充带来源编号的网络证据；检索推荐型 / 无关越界型 / use_rag=False 基线
    # 一律不触发。任何环节失败（无 Key / 超时 / 空结果 / 精排异常）自动降级为
    # 纯知识通道，回答不中断。方案见《实施规划-CAP-001知识通道联网增强Tavily.md》。
    # 额度口径：Tavily 一次 /search 调用返回多条网页结果、只扣 1 次额度
    # （与按"关键词×插件次数"计费的内置联网不同），1000 次/月 ≈ 1000 次知识型问答。
    AI_KNOWLEDGE_WEB_SEARCH_ENABLED: bool = False   # 总开关，关闭即纯知识通道
    TAVILY_API_KEY: str = ""                        # 必须通过 .env 注入，禁止硬编码
    TAVILY_API_URL: str = "https://api.tavily.com/search"
    AI_WEB_SEARCH_TIMEOUT: int = 10                 # 搜索请求超时（秒）
    AI_WEB_SEARCH_MAX_RESULTS: int = 10             # 一次调用召回条数（仍只扣 1 次额度）
    AI_WEB_SEARCH_KEEP_RESULTS: int = 5             # 过滤/精排后注入条数上限
    AI_WEB_SEARCH_MIN_SCORE: float = 0.2            # Tavily 相关性分过滤阈值（冒烟标定）
    # 短内容过滤：正文低于绝对下限直接剔除；介于放宽门槛与标准门槛之间时，
    # 仅保留 Tavily score >= AI_WEB_SEARCH_HIGH_SCORE_RELAX 的高分短答案
    # （冒烟中 77 字 score=0.733 的百度健康答案曾被 80 字硬编码门槛误杀）
    AI_WEB_SEARCH_MIN_CONTENT_CHARS: int = 80       # 标准短内容长度门槛（字符）
    AI_WEB_SEARCH_MIN_CONTENT_CHARS_HIGH_SCORE: int = 60  # 高分短答案的放宽门槛
    AI_WEB_SEARCH_HIGH_SCORE_RELAX: float = 0.7     # 触发短内容放宽的相关性分阈值
    AI_WEB_SEARCH_MAX_PER_DOMAIN: int = 1           # 同一注册域名最多保留条数（来源多样性）
    AI_WEB_SEARCH_RERANK_ENABLED: bool = True       # 网络证据精排；失败回退 Tavily 原序
    AI_WEB_SEARCH_MAX_CHARS_PER_RESULT: int = 400   # 单条证据压缩预算（字符）
    AI_WEB_SEARCH_MAX_TOTAL_CHARS: int = 2500       # 全部证据注入总量预算（字符）

    @property
    def rerank_api_key(self) -> str:
        """精排 API Key：未单独配置时复用 Embedding Key（同一 SiliconFlow 账号）"""
        return self.RERANK_API_KEY or self.EMBEDDING_API_KEY

    class Config:
        # 通过环境变量 ENV_FILE 切换配置文件（如 set ENV_FILE=.env-mimo）
        # 未设置时默认使用 .env（SiliconFlow）
        env_file = os.getenv("ENV_FILE", ".env")
        env_file_encoding = "utf-8"


# 单例缓存 —— 使用 lru_cache 避免每次重复读取 .env 文件
@lru_cache()
def get_settings() -> Settings:
    return Settings()