"""忆生 (Living Memory) — 单一配置来源。

本文件是整个包里唯一允许出现「魔数」的地方：路径、上限、端口、版本都在这里，
其它模块一律 import，不得自行定义。
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

# --------------------------------------------------------------------------
# 项目定位
# --------------------------------------------------------------------------

PACKAGE_NAME = "yisheng"
APP_NAME = "忆生 (Living Memory) — Phase 2"
SCHEMA_VERSION = 3

# 项目根目录：本文件位于 <root>/src/yisheng/config.py
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

# --------------------------------------------------------------------------
# 路径
# --------------------------------------------------------------------------

DATA_DIR: Path = Path(os.environ.get("YISHENG_DATA_DIR", PROJECT_ROOT / "data"))
DB_FILENAME = "yisheng.db"
DB_PATH: Path = DATA_DIR / DB_FILENAME
SCHEMA_SQL_PATH: Path = Path(__file__).resolve().parent / "db" / "schema.sql"

# --------------------------------------------------------------------------
# 系统库（Walking Skeleton，D-011）
#
# 为什么是**独立文件**而不是加进 yisheng.db：
#   冻结测试 `test_group9_only_approved_tables` 断言主库恰好 4 张表，
#   且 `test_no_hidden_objects` 连视图都不许有。新增表/视图会直接破坏冻结契约，
#   而修改那份测试是禁止的。因此队列/事件/策略/快照放在独立 SQLite 文件里：
#   主库零改动，整目录删除即可回滚。
# --------------------------------------------------------------------------

SYSTEM_DB_FILENAME = "system.db"
SYSTEM_DB_PATH: Path = DATA_DIR / SYSTEM_DB_FILENAME

# 调度参数是**实验配置**（审查意见 6），可随环境变量调整
WORKER_LEASE_SECONDS: int = int(os.environ.get("YISHENG_WORKER_LEASE_SECONDS", "300"))
WORKER_MAX_ATTEMPTS: int = int(os.environ.get("YISHENG_WORKER_MAX_ATTEMPTS", "3"))
WORKER_GENERATOR_KIND: str = os.environ.get("YISHENG_WORKER_GENERATOR", "llm")

# 只有这些生成方式的解释才能作为证据被引用。
# rule 解释没有 facts、summary 又做过空白归一化，无法逐字定位——只能用于诊断（测试、离线检查），
# 不能进入读路径的证据包。要让「无模型也能答」成立，必须另修 rule 的引用方式（未做）。
CITABLE_GENERATOR_KINDS: tuple[str, ...] = ("manual", "llm")

# 实体提及的词法回退（从原文抓型号）。
# 默认关闭：实测在 27 篇语料上抽出 623 个"名字"，绝大多数是哈希/URL 片段，
# 会产生大量噪声候选。只有解释里带 entities（LLM/manual）时才建实体关联。
ENTITY_LEXICAL_FALLBACK: bool = os.environ.get("YISHENG_ENTITY_LEXICAL", "0") == "1"
WORKER_GENERATOR_PARAMS: str = os.environ.get("YISHENG_WORKER_GENERATOR_PARAMS", "{}")

# 读路径（B0-lite）
ASK_DEFAULT_LIMIT = 5
ASK_MAX_LIMIT = 20
ASK_MAX_QUERY_CHARS = 200
#: 一条经历最多跨多少个解释版本取事实（分段再提取会产生多个片段版本）
ASK_MAX_VERSIONS = 12

# BM25 参数（词频饱和 / 长度归一化）
BM25_K1: float = float(os.environ.get('YISHENG_BM25_K1', '1.5'))
BM25_B: float = float(os.environ.get('YISHENG_BM25_B', '0.75'))
# 读路径回答模式：'template'（默认，不调模型）| 'llm'（用证据包生成，逐句引用）
ASK_ANSWER_MODE: str = os.environ.get("YISHENG_ASK_MODE", "template")
ASK_MAX_CLAIMS: int = int(os.environ.get("YISHENG_ASK_MAX_CLAIMS", "6"))
ASK_MAX_CITATIONS_PER_DOC: int = int(os.environ.get("YISHENG_MAX_CITES_PER_DOC", "2"))

# 澄清反问：只在"明显无法确定指代"时触发（短查询 + 多条并列命中）
CLARIFY_MAX_QUERY_CHARS: int = int(os.environ.get("YISHENG_CLARIFY_MAX_CHARS", "4"))
CLARIFY_MAX_CANDIDATES: int = int(os.environ.get("YISHENG_CLARIFY_CANDIDATES", "3"))

# 类型/上位词扩展（F15）。默认**关闭**：
# 2026-12-13 实测，本语料里"耳机/笔记本/相机"这些泛称本来就在相关文档里出现，
# 基线召回 100%，扩展零增益；而学出来的"型号"有 818 条原始、过滤后仍 178 条噪声。
# 结论见 docs/F15-类型上位词-20261213.md。
TYPE_EXPANSION_ENABLED: bool = os.environ.get("YISHENG_TYPE_EXPANSION", "0") == "1"

# 嵌入检索（F17）。默认关闭：需要额外装 onnxruntime/numpy/tokenizers 并下载模型。
# 开启后用 RRF 把 BM25 与语义排序融合；不可用时自动退回 BM25。
EMBED_ENABLED: bool = os.environ.get("YISHENG_EMBED", "0") == "1"
EMBED_MODEL_DIR: str = os.environ.get("YISHENG_EMBED_DIR", "")
EMBED_RRF_K: int = int(os.environ.get("YISHENG_EMBED_RRF_K", "10"))
EMBED_MAX_CORPUS: int = int(os.environ.get("YISHENG_EMBED_MAX_CORPUS", "500"))

# 引文相关性门槛：0 = 按长度启发式（2 或 1）；1 = 一律只要求 1 个内容词
GATE_MIN_HITS: int = int(os.environ.get("YISHENG_GATE_MIN_HITS", "0"))
# IDF 加权门槛（推荐）：命中词 idf 之和 ≥ 阈值才保留引文。
# 阈值默认**随语料规模自适应**：ratio × 最大可能 idf（df=1 的词）。
# 这样小语料（新用户几条记忆）不会被误拒，大语料下保持"一个稀有词足够"的判别力。
# 设 GATE_IDF_THRESHOLD>0 可强制使用绝对值（评测复现用）。
GATE_IDF_RATIO: float = float(os.environ.get("YISHENG_GATE_IDF_RATIO", "0.95"))
GATE_IDF_THRESHOLD: float = float(os.environ.get("YISHENG_GATE_IDF", "0"))

# --------------------------------------------------------------------------
# 网络：默认只监听回环地址（总纲要求，不得暴露公网）
# --------------------------------------------------------------------------

HOST = "127.0.0.1"
PORT = int(os.environ.get("YISHENG_PORT", "8000"))

# --------------------------------------------------------------------------
# 契约常量
# --------------------------------------------------------------------------

# 契约 4：content 上限。按**字符数**（不是字节数）—— 第 86 轮明确决定。
MAX_CONTENT_CHARS = 100_000
MAX_SOURCE_CHARS = 200
MAX_CONTEXT_CHARS = 2_000
MAX_OUTCOME_CHARS = 2_000

# metadata 长度上限。契约：metadata 是**原始字符串**，服务端不解析、不校验结构，
# 但必须有一个长度上限 —— 否则 `metadata` 可以无限大，绕过 content 的上限约束，
# 成为一条把任意体积数据塞进数据库的后门。
# 数值取 10,000 字符：约为 content 上限的 1/10，足够容纳标签/结构化附注，
# 又不会让单行膨胀到影响 WAL 与分页。
MAX_METADATA_CHARS = 10_000

# 契约 3 / 分页
DEFAULT_PAGE_LIMIT = 20
MIN_PAGE_LIMIT = 1
MAX_PAGE_LIMIT = 100

# --------------------------------------------------------------------------
# Phase 2：解释（Experience Interpretation）
# --------------------------------------------------------------------------

# 解释正文上限。解释是衍生数据，允许比原始经历短，但必须有上限，
# 理由与 metadata 相同：无上限字段就是灌数据的后门。
MAX_INTERPRETATION_CHARS = 20_000

# 生成器版本号长度上限（如 "rule-1"、"manual"）。
MAX_GENERATOR_VERSION_CHARS = 100

# 生成器参数：原样字符串，不解析（与 metadata 同样的规矩）。
MAX_GENERATOR_PARAMS_CHARS = 10_000

# 允许的生成器种类。
# D1（2026-11-20）批准的是 rule + manual；2026-11-23 经 C1 变更申请扩展出 llm
# （本地模型，第一轮不接远程 API）。见 docs/Phase2B-契约变更申请-20261123.md。
GENERATOR_KINDS: tuple[str, ...] = ("rule", "manual", "llm")

# 服务端记录的生成器元信息（模型/采样/输入区间）上限。
# 与 generator_params 分开的原因：那个字段是**调用方**给的，这个是**服务端**写的。
MAX_GENERATOR_META_CHARS = 10_000

# 内置规则生成器的版本号。规则任何改动都必须改这个号，
# 这样"同一 generator_version + 同一输入 → 同一输出"才是可审计的承诺。
RULE_GENERATOR_VERSION = "rule-1"

# 规则生成器在 summary 里保留的字符数。
RULE_SUMMARY_CHARS = 120

# 解释列表返回的预览长度（与经历列表同一策略：列表不返回全文）。
INTERPRETATION_PREVIEW_CHARS = 200

# --------------------------------------------------------------------------
# Phase 2B：本地 LLM（模型到位前的准备）
#
# 全部默认关闭：没有配置时，请求 kind=llm 会明确返回 503，而不是静默降级。
# 只允许**回环地址**——这是"经历不出本机"这条承诺的技术落点（见 llm/local_http.py）。
# --------------------------------------------------------------------------

# 总开关：默认关。打开还需要提供模型名。
LLM_ENABLED: bool = os.environ.get("YISHENG_LLM_ENABLED", "0") == "1"

# 用哪个 Provider（内置 local-http；第三方可通过 entry point `yisheng.llm_providers` 注册）。
LLM_PROVIDER: str = os.environ.get("YISHENG_LLM_PROVIDER", "local-http")

# 是否允许"数据离开本机"的 Provider。
# 默认 0：任何声明 is_local=False 的 Provider 都会被拒绝——"经历不出本机"不能靠自觉。
LLM_ALLOW_REMOTE: bool = os.environ.get("YISHENG_LLM_ALLOW_REMOTE", "0") == "1"

# 本地推理服务的地址（OpenAI 兼容的 /v1/chat/completions，llama.cpp / ollama 都支持）。
# 只接受回环地址；非回环会在构造 Provider 时直接拒绝。
LLM_BASE_URL: str = os.environ.get("YISHENG_LLM_BASE_URL", "http://127.0.0.1:8080")

# 模型标识（写进 generator_version / generator_meta）。
LLM_MODEL_NAME: str = os.environ.get("YISHENG_LLM_MODEL", "")

# GGUF 文件路径（可选）。用于计算**模型指纹**写进 generator_meta：
# 同一个模型名可能对应不同的量化文件，没有指纹就无法证明"这条解释出自哪份权重"。
# 不设也能跑：只是 generator_meta 里的 model_digest 会是 null（不伪称有）。
LLM_MODEL_PATH: str = os.environ.get("YISHENG_LLM_MODEL_PATH", "")

# 单次生成的超时（秒）。超时 → 504，且不写入任何数据。
LLM_TIMEOUT_SECONDS: float = float(os.environ.get("YISHENG_LLM_TIMEOUT", "60"))

# 采样参数：temperature=0 是为了"尽量可复现"，但**不承诺**字节级可复现（C5：llm 只承诺可追溯）。
LLM_TEMPERATURE: float = 0.0
# 输出上限。2026-11-23 首次接真实模型时发现 1024 不够（长文本被截断成非法 JSON），
# 2026-11-26 真实语料又发现 1536 仍不够（长文抽出十几条事实，输出断在字符串中间），
# 上调到 2048。
LLM_MAX_TOKENS: int = int(os.environ.get("YISHENG_LLM_MAX_TOKENS", "2048"))

# facts 的软上限与下限：只让模型挑最重要的会"记得太少"（2026-11-26 穷举标注实测召回仅 13.6%），
# 因此给一个下限：要求覆盖不同事件，而不是只写一句概括。
#
# 2026-11-26 A/B 定案（D-007）：8–12 → 12–16。
#   留出集：精确率 90.0% → 92.6%，召回 26.9% → 37.3%，耗时 13.3s → 19.6s。
LLM_MAX_FACTS: int = int(os.environ.get("YISHENG_LLM_MAX_FACTS", "16"))
LLM_MAX_FACTS_MIN: int = int(os.environ.get("YISHENG_LLM_MIN_FACTS", "12"))

# 喂给模型的原文上限（字符/码点）。
# 超出则只喂前 N 个字符，并在 generator_meta 里记录 input_mode='slice' 与 input_range，
# 这样"模型看的是哪一段"永远可查 —— 这是可追溯性的核心（Phase2B 计划评审 §四.缺口3）。
LLM_INPUT_CHAR_LIMIT: int = int(os.environ.get("YISHENG_LLM_INPUT_LIMIT", "2000"))

# 结构化解释的 schema 标识与 prompt 版本（都写进产物，便于将来重放与对比）。
INTERPRETATION_SCHEMA_ID = "interp-1"
# **每次改 prompt 都必须改这个版本号。**
# 2026-11-23 的教训：首次接入时连改了三轮 prompt（抗注入、标点、拆事实），
# 但版本号一直停在 p1，导致 v1–v4 的解释在库里无法区分是哪版提示词产出的。
# p2：拆分示例 + 标点逐字；p3：引文更短；p4：覆盖优先；p5：容量 12–16（D-007）；p6：unknown 原因码 + 结构块与 schema 同源（D-009/D-010）。
LLM_PROMPT_VERSION = "interp-1/p7"

# 允许出现在解释里的置信度档位（Schema v1）。
LLM_CONFIDENCE_LEVELS: tuple[str, ...] = ("low", "medium", "high")

# D-006 分级保真：某条内容的引文无法核验时，丢弃那一条、保留其余；
# 丢弃比例超过这个阈值才整条拒绝。理由：人脑记不住原话也会记住大意，
# 但"整篇作废"会让系统在真实语料上拒绝 59% 的解释（2026-11-26 实测）。
INTERPRETATION_MAX_DROP_RATIO: float = float(
    os.environ.get("YISHENG_LLM_MAX_DROP_RATIO", "0.3")
)

# D-008（2026-11-26，借自论文建议 2）：引文必须在原文窗口内**唯一**出现。
# 同一片段出现多次时，位置对得上但"指哪一处"是猜的——这是"位置对了却指错人"的最隐蔽错误。
# 不唯一 → 该条被丢弃（计入 dropped_items），而不是随便取第一处。
LLM_REQUIRE_UNIQUE_SPAN: bool = os.environ.get("YISHENG_LLM_UNIQUE_SPAN", "1") == "1"

# 证据充分性判定（B 方案，2026-12-14）：让模型只做「问题→属性槽位 + 证据是否足够」，
# 不写答案。默认关闭；打开后只在规则本来会作答时做"收紧"（insufficient/uncertain），
# 不会把规则的拒答/不确定放宽。模型或 JSON 解析失败 → 回退原逻辑。
LLM_JUDGE_ENABLED: bool = os.environ.get("YISHENG_LLM_JUDGE", "0") == "1"
LLM_JUDGE_MAX_EVIDENCE: int = int(os.environ.get("YISHENG_LLM_JUDGE_EVIDENCE", "16"))
LLM_JUDGE_PROMPT_VERSION = "judge-1/v2"

# 能力认证（2026-12-30）：只有通过 judge 能力集的模型才允许启用 judge。
# 逗号分隔的模型名（与 provider 返回的 model 字段一致）；空 = 全部拒绝；
# "*" = 开发时绕过认证（不推荐）。当前认证结果为 DeepSeek-V4.1-Flash（见 eval/judge_model_certification_v1.json）。
LLM_JUDGE_CERTIFIED: tuple[str, ...] = tuple(
    item.strip()
    for item in os.environ.get("YISHENG_LLM_JUDGE_CERTIFIED", "DeepSeek-V4.1-Flash").split(",")
    if item.strip()
)

# 列表返回轻量字段（不返回 content 全文）：
# 完整 content 只能通过 GET /experiences/{id} 获取。
# 为什么：最坏情况下单页 limit=100 × 100,000 字符 = 1,000 万字符（UTF-8 可达 ~40MB）。
CONTENT_PREVIEW_CHARS = 200

# 游标编码前缀。客户端视为不透明字符串，不得解析。
# 注意：Base64 只用于隐藏内部格式，**不是加密**，也不是安全凭证。
CURSOR_PREFIX = "s:"

# SQLite INTEGER 上限。游标序号超过它会造成 Python int → SQLite INTEGER 溢出，
# 必须在解码阶段就拦截成 400，而不是让它冒泡成 500。
SQLITE_MAX_INT = 2**63 - 1

# SQLite
SQLITE_BUSY_TIMEOUT_MS = 5_000

# 持久性策略（D1 决策：可靠性优先）。
#   NORMAL：应用崩溃安全；OS 崩溃/断电可能丢失最近已提交事务（库不损坏）。
#   FULL  ：每次提交 fsync WAL，已提交即落盘。
# 实测代价（WAL，每条一个事务）：NORMAL ~22,198 条/秒，FULL ~298 条/秒（约 +3.4ms/条）。
# synchronous 只影响写操作，因此读连接设 FULL 无额外成本 —— 全局 FULL 即可。
SYNCHRONOUS_MODE = "FULL"

# 唯一被允许存在的「应用自定义表」。契约测试用它断言「新增表即契约变更」。
# 注意：物理库里还会存在 SQLite 内部表 sqlite_sequence（AUTOINCREMENT 自动创建），
# 它不属于应用表集合，断言时必须排除 sqlite_% 前缀。
#
# Phase 2 新增两张表（一次显式批准的契约变更，见 docs/Phase2-契约提案-v1-待批准.md）：
#   interpretations      —— 每一次解释的历史（append-only，写入即定稿）
#   interpretation_heads —— 「当前解释」指针的**历史**（也是 append-only）
# 没有任何一张表可以被 UPDATE：当前解释 = 最新一条 head 记录，"superseded" 是推导出来的。
ALLOWED_TABLES: frozenset[str] = frozenset(
    {"experiences", "schema_version", "interpretations", "interpretation_heads"}
)

# AUTOINCREMENT 的真实保证（勿夸大）：
#   ✅ 已提交记录用过的序号，后续提交不会重新使用
#   ✅ 允许出现序号空洞
#   ❌ 回滚事务占用的序号可能被复用（sqlite_sequence 随回滚恢复）
#   ❌ 不保证序号连续
# sequence 只承担内部排序与分页职责；永久身份由 id(UUID v4) 承担。
SEQUENCE_GUARANTEE_NOTE = "committed-not-reused; gaps-allowed; rollback-may-reuse"


# 强制 UTC 输出格式（契约 4）
#
# 注意：不要用 strftime(UTC_FORMAT) 生成对外时间串 —— glibc 的 %Y 对 1000 年以前
# 的年份不补零（公元 1 年输出 "1-01-01"，Windows 则输出 "0001-01-01"），
# 同一份数据在不同平台会长得不一样。对外一律用 format_utc()。
UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"


def format_utc(value: datetime) -> str:
    """把带时区的 datetime 格式化成契约要求的 UTC 串（年份恒定 4 位）。"""
    return (
        f"{value.year:04d}-{value.month:02d}-{value.day:02d}T"
        f"{value.hour:02d}:{value.minute:02d}:{value.second:02d}"
        f".{value.microsecond:06d}+00:00"
    )
