"""B0-lite 读路径：确定性检索 → 证据组织 → 模板回答 → 来源自检。

骨架阶段**不接 LLM**：回答用模板拼接，每一句都来自原文引文。
目的不是"说得像人"，而是先证明**每个字都有出处**（架构审查意见 1 的四段里，只做①、②、④，
第③段"LLM 生成"留到完整读路径）。

任何引文在返回前都会**重新校验** ``content[start:end] == quote``；校验不过的直接丢弃。
一条都组织不出来 → 返回 ``unanswerable``，绝不输出无出处的句子。
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from typing import Any

from .. import config
from ..system import doc_meta, type_rules
from ..system import sql as store_sql
from . import answer_service, interpretation_service

_CJK = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[A-Za-z0-9]{2,}")


# 这些二元组几乎是纯语法成分，不能用来证明"引文与问题相关"
STOP_BIGRAMS = {
    "中的", "一个", "什么", "怎么", "是不", "不是", "可以", "这个", "那个",
    "我们", "他们", "自己", "因为", "所以", "但是", "然后", "如果", "就是",
    "没有", "已经", "时候", "现在", "一下", "一直", "还是", "或者", "以及",
}


def _content_tokens(tokens: list[str]) -> list[str]:
    """去掉虚词；如果一个都不剩，退回原列表（避免全被挡掉）。

    2026-12-13 试过再过滤"跨词碎片"（机的/中的），实测把追问命中从 61.5% 拉到 46.2%，
    净负收益，已回退。见 docs/会话层实现-20261213.md §八。
    """
    kept = [token for token in tokens if token not in STOP_BIGRAMS]
    return kept or tokens


def _tokens(query: str) -> list[str]:
    """把问题切成检索词：英文/数字词 + 中文二字组 + 整段中文。"""
    words = set(_WORD.findall(query))
    for run in _CJK.findall(query):
        if len(run) <= 4:
            words.add(run)
        for i in range(len(run) - 1):
            words.add(run[i : i + 2])
    return sorted(words)


def _search(conn: sqlite3.Connection, tokens: list[str], *, scan_limit: int = 200) -> list[dict[str, Any]]:
    """粗检索：任意词命中即召回，再按 BM25 排序。

    SQL 固定 6 个槽位（不在 Python 里拼语句）。词多于 6 个时按 6 词窗口
    **分多次查询再合并**——否则第二个分句的词永远不参与召回
    （"一会儿说 A，一会儿说 B" 只能找到 A，b12/b26 就是这么失败的）。
    """
    if not tokens:
        return []
    windows = [tokens[index:index + 6] for index in range(0, len(tokens), 6)]
    rows_by_id: dict[str, Any] = {}
    for window in windows:
        params = {f"t{index}": f"%{token}%" for index, token in enumerate(window)}
        for index in range(len(window), 6):
            params[f"t{index}"] = "\u0000"
        params["limit"] = scan_limit
        for row in conn.execute(store_sql.get("read.search"), params).fetchall():
            rows_by_id.setdefault(row["id"], row)
    rows = list(rows_by_id.values())
    if not rows:
        return []

    # 真 BM25：全局 IDF + 词频饱和(k1) + 长度归一化(b)，不建索引、不引依赖
    stats = conn.execute(store_sql.get("bm25.corpus")).fetchone()
    total_docs = max(1, int(stats["n"] or 1))
    avgdl = float(stats["avgdl"] or 1.0)

    df: dict[str, int] = {}
    for token in tokens:
        row = conn.execute(store_sql.get("bm25.df"), {"like": f"%{token}%"}).fetchone()
        df[token] = int(row["n"] or 0)

    k1, b = config.BM25_K1, config.BM25_B
    scored = []
    for row in rows:
        dl = len(row["content"]) or 1
        score = 0.0
        for token in tokens:
            tf = row["content"].count(token)
            if not tf:
                continue
            n = df[token]
            idf = math.log(1 + (total_docs - n + 0.5) / (n + 0.5))
            score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * dl / avgdl))
        scored.append((score, row["sequence"], row))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [dict(row) for _, _, row in scored]


def _fact_citations(
    experience: dict[str, Any],
    interpretation: dict[str, Any],
    tokens: list[str],
) -> list[dict[str, Any]]:
    """从当前解释里取事实，逐条校验引文，产出 citation。"""
    try:
        payload = json.loads(interpretation["content"])
    except (TypeError, json.JSONDecodeError):
        return []
    facts = payload.get("facts") if isinstance(payload, dict) else None
    if not isinstance(facts, list):
        return []

    content = experience["content"]
    citations: list[dict[str, Any]] = []
    for index, fact in enumerate(facts):
        if not isinstance(fact, dict):
            continue
        text = str(fact.get("text") or "")
        for evidence in fact.get("evidence") or []:
            if not isinstance(evidence, dict):
                continue
            start, end = evidence.get("start"), evidence.get("end")
            quote = evidence.get("quote")
            if not isinstance(start, int) or not isinstance(end, int) or not isinstance(quote, str):
                continue
            # 自检：区间必须真的指向这段引文
            if content[start:end] != quote:
                continue
            if tokens and not any(token in quote or token in text for token in tokens):
                continue
            citations.append(
                {
                    "experience_id": experience["id"],
                    "interpretation_id": interpretation["id"],
                    "item_path": f"facts[{index}]",
                    "span": [start, end],
                    "quote": quote,
                    "statement": text,
                    "recorded_at": experience["recorded_at"],
                }
            )
            break
    return citations


def _summary_citation(experience: dict[str, Any], interpretation: dict[str, Any]) -> list[dict[str, Any]]:
    """``rule`` 生成器的兜底：它没有 facts，但有逐字 summary。

    只有 ``payload`` 里**完全不存在** facts 字段时才用（避免 facts 不相关时误引摘要）。
    summary 必须在原文里逐字找到，否则放弃。
    """
    try:
        payload = json.loads(interpretation["content"])
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(payload, dict) or "facts" in payload:
        return []

    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return []
    content = experience["content"]
    pos = content.find(summary)
    if pos < 0:
        return []
    return [
        {
            "experience_id": experience["id"],
            "interpretation_id": interpretation["id"],
            "item_path": "summary",
            "span": [pos, pos + len(summary)],
            "quote": summary,
            "statement": summary,
            "recorded_at": experience["recorded_at"],
        }
    ]


def _render(citations: list[dict[str, Any]]) -> str:
    seen: set[str] = set()
    pieces: list[str] = []
    for item in citations:
        if item["quote"] in seen:
            continue
        seen.add(item["quote"])
        date = str(item["recorded_at"])[:10]
        pieces.append(f"{date}：「{item['quote']}」")
    return "；".join(pieces)


EXPAND_PROMPT = (
    "从下面的问题里提取 3–6 个用于检索的关键词。"
    "允许同义改写、上位词、以及问题指向的常见事物名称。"
    "只输出 JSON：{{\"keywords\": [\"...\", \"...\"]}}。\n\n问题：{query}"
)


def expand_query(provider: Any, query: str) -> list[str]:
    """用本地模型把问题扩成关键词（P3 的第③段之前的轻量意图解析）。

    失败就返回空列表——扩展是增强，不是必需。
    """
    import json as _json

    if provider is None:
        return []
    from ..llm.provider import LLMRequest

    try:
        result = provider.generate(
            LLMRequest(
                system="你是检索助手。只输出 JSON，不要解释。",
                user=EXPAND_PROMPT.format(query=query),
                max_tokens=200,
                temperature=0.0,
            )
        )
        payload = _json.loads(result.text[result.text.find("{") : result.text.rfind("}") + 1])
        words = payload.get("keywords") or []
        return [str(w).strip() for w in words if str(w).strip()][:8]
    except Exception:  # noqa: BLE001 - 扩展失败不影响主流程
        return []


# 属性缺失判定分两类：
# ① 疑问词（哪年/多久/叫什么…）——检查"答案值是否存在"（日期/时长/数量/名称模式）。
#    不能检查疑问词本身是否出现在语料里：那永远不成立 → 系统性误报
#    （"哪年" 永远不会出现在任何引文里，但引文里明明有 1918年4月）。
# ② 具体属性名词（型号/价格/ISBN…）——检查它是否出现在证据里。
DATE_PATTERN = re.compile(
    r"(\d{1,4}\s*年|\d{1,2}\s*月|\d{1,2}\s*[日号]"
    r"|[一二三四五六七八九十]{1,3}\s*年|[一二三四五六七八九十]{1,3}\s*月"
    r"|[一二三四五六七八九十]{1,3}\s*[日号]"
    r"|今天|昨天|前天|上周|上个月|去年|今年)"
)
DURATION_PATTERN = re.compile(
    r"([一二三四五六七八九十百千万两\d]+\s*(年|个月|月|天|日|周|星期|小时|分钟|秒|载))|很久|多年"
)
COUNT_PATTERN = re.compile(
    r"[一二三四五六七八九十百千万两\d]+\s*(个|首|家|位|次|遍|颗|台|份|期|件|款|条|本|张|支|副|把|套|块|元)"
)
NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9._+-]{1,}|《[^》]{1,20}》|「[^」]{1,12}」|“[^”]{1,12}”")
# 问到的"具体编号/型号"：三号餐、XPS13Pro、EM6l……证据里没有 → 不能假装在回答它
SPECIFIC_ITEM_PATTERN = re.compile(r"([一二三四五六七八九十\d]+号)|([A-Za-z][A-Za-z0-9._-]{2,})")
# 结果类问法："最后考过了吗/通过了吗"——证据里没有结果，就不能拿过程来回答
OUTCOME_PATTERN = re.compile(
    r"(通过|考过|考上|录取|成功|上岸|及格|毕业)(?:了|与否|没|没有)?(?=吗|没有|与否|？|\?|$)"
)
# "X名是什么/叫什么"（歌名/书名/篇名…）——不枚举具体名词，按句式识别
NAME_QUESTION_PATTERN = re.compile(r"[\u4e00-\u9fa5]{1,3}名(?:是什么|叫什么|是啥|叫啥|呢|？|\?)")

ATTRIBUTE_KINDS = (
    ("date", ("哪年", "哪一年", "什么时候", "何时", "日期", "哪天", "哪个月", "几月", "几号", "星期几", "几点", "生日")),
    ("duration", ("多久", "多长时间")),
    ("count", ("多少", "几首", "几个", "几家", "几位", "几次", "几期", "几部", "几台", "几副")),
    ("name", ("名字", "叫什么", "哪家", "哪位", "发表在", "发表于", "刊登", "出版", "出版社", "刊物", "地址")),
)
ATTRIBUTE_TERMS = (
    "出生", "籍贯", "年龄", "身高", "体重", "电话", "邮箱",
    "价格", "多少钱", "型号", "品牌", "产地", "成分", "保质期", "ISBN",
)


def attribute_gaps(query: str, citations: list[dict[str, Any]]) -> list[str]:
    """返回"问题问了、但证据里没有"的属性项。

    疑问词按**答案值模式**判断（日期/时长/数量/名称）；具体属性名词按字面出现判断。
    """
    corpus = " ".join(
        f"{item.get('quote') or ''} {item.get('statement') or ''}" for item in citations
    )
    gaps: list[str] = []
    for kind, terms in ATTRIBUTE_KINDS:
        matched = [term for term in terms if term in query]
        if not matched:
            continue
        if kind == "date":
            present = bool(DATE_PATTERN.search(corpus))
        elif kind == "duration":
            present = bool(DURATION_PATTERN.search(corpus))
        elif kind == "count":
            unit = re.search(r"(?:多少|几)([个首居家位次遍颗台份期件款条本张支副把套])", query)
            if unit:
                present = bool(
                    re.search(r"[0-9一二三四五六七八九十百千万两]+\s*" + re.escape(unit.group(1)), corpus)
                )
            else:
                present = bool(COUNT_PATTERN.search(corpus))
        else:
            present = bool(NAME_PATTERN.search(corpus))
        if not present:
            gaps.append(matched[0])
    for term in ATTRIBUTE_TERMS:
        if term in query and term not in corpus:
            gaps.append(term)
    for match in SPECIFIC_ITEM_PATTERN.finditer(query):
        term = match.group(0)
        if term and term not in corpus:
            gaps.append(term)
    for match in OUTCOME_PATTERN.finditer(query):
        term = match.group(1)
        if term and term not in corpus:
            gaps.append(term)
    name_question = NAME_QUESTION_PATTERN.search(query)
    if name_question and not NAME_PATTERN.search(corpus):
        gaps.append(name_question.group(0).rstrip("是什么叫啥呢？?"))
    # 去重并保持顺序
    seen: set[str] = set()
    return [gap for gap in gaps if not (gap in seen or seen.add(gap))]


def _rrf_fuse(
    lexical: list[dict[str, Any]],
    semantic: list[dict[str, Any]] | list[str],
    *,
    k: int = 10,
) -> list[dict[str, Any]]:
    """倒数排名融合：两路各给名次，按 1/(k+rank) 相加。"""
    by_id = {row["id"]: row for row in lexical}
    for row in semantic:
        if isinstance(row, dict):
            by_id.setdefault(row["id"], row)
    scores: dict[str, float] = {}
    for position, row in enumerate(lexical, 1):
        scores[row["id"]] = scores.get(row["id"], 0.0) + 1.0 / (k + position)
    for position, item in enumerate(semantic, 1):
        experience_id = item["id"] if isinstance(item, dict) else item
        scores[experience_id] = scores.get(experience_id, 0.0) + 1.0 / (k + position)
    ordered = sorted(scores, key=lambda key: scores[key], reverse=True)
    return [by_id[key] for key in ordered if key in by_id]


def retrieve(conn: sqlite3.Connection, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """检索候选经历（B0 第①段），供评估与 /ask 复用。

    返回按命中词数排序的经历行（含 id/content/recorded_at/sequence）。
    """
    tokens = _tokens(query)
    lexical = _search(conn, tokens)[: max(limit * 4, 20)]
    rows = lexical[:limit]

    # 嵌入检索（F17）：BM25 + 语义 RRF 融合；不可用时保持 BM25
    if config.EMBED_ENABLED:
        from . import embedding

        # 语义排序要在**全库**上做：只在 BM25 命中的子集里排序，
        # 会让 BM25 漏掉的文档永远进不来（2026-12-13 实测发现）。
        pool = conn.execute(store_sql.get("exp.all_contents")).fetchall()
        pool = [dict(row) for row in pool[: config.EMBED_MAX_CORPUS]]
        scores = embedding.similarities(
            query,
            [" ".join(str(row["content"]).split())[:600] for row in pool],
            config.EMBED_MODEL_DIR or None,
        )
        if scores:
            order = sorted(range(len(pool)), key=lambda index: scores[index], reverse=True)
            semantic_rows = [pool[index] for index in order]
            rows = _rrf_fuse(lexical, semantic_rows, k=config.EMBED_RRF_K)[:limit]
    return rows


def retrieve_with_expansion(
    conn: sqlite3.Connection, query: str, *, provider: Any = None, limit: int = 5
) -> tuple[list[dict[str, Any]], list[str]]:
    """先扩词再检索；返回 (结果, 扩展词)。扩展失败时等价于普通检索。"""
    extra = expand_query(provider, query)
    tokens = _tokens(query) + [w for w in extra if w not in query]
    return _search(conn, tokens)[:limit], extra


_PRONOUN_CUES = ("那副", "那台", "那个", "那件", "那次", "它", "他们", "她们")
_QUESTION_WORDS = ("怎么", "如何", "为什么", "什么", "哪", "多少", "多久", "多远",
                   "多大", "是否", "吗", "几号", "几点")


def _clarify(conn: Any, query: str, experiences: list[dict], tokens: list[str]) -> dict | None:
    """返回澄清响应；不需要澄清时返回 None。

    只在两种情况下反问：
    ① 有代词但没有任何上文（"那副呢"）；
    ② 极短查询（≤6 字）且有多条经历并列命中同样多的词（"耳机"）。
    """
    if any(cue in query for cue in _PRONOUN_CUES) and len(query) <= 12:
        return {
            "mode": "clarify",
            "answer": "你指的是哪一件事？可以再补充一点线索（时间、地点、提到过的东西）。",
            "citations": [],
            "clarify": True,
            "candidates": [],
            "unanswerable": False,
            "reason": "ambiguous_reference",
            "memory_coverage": "partial",
            "answer_source": "none",
            "tokens": tokens,
            "scanned": 0,
        }

    # 含疑问词的问题是在"提问"，不是在"指代"，不要反问打断它
    if any(word in query for word in _QUESTION_WORDS):
        return None
    if len(query) > config.CLARIFY_MAX_QUERY_CHARS or not experiences:
        return None

    scores = [
        (sum(1 for token in tokens if token in row["content"]), row)
        for row in experiences
    ]
    best = max((score for score, _ in scores), default=0)
    if best == 0:
        return None
    tied = [row for score, row in scores if score == best]
    if len(tied) < 2:
        return None

    candidates = [
        {
            "experience_id": row["id"],
            "title": doc_meta.title_of(row["id"]),
            "snippet": " ".join(str(row["content"]).split())[:24],
            "recorded_at": row["recorded_at"],
        }
        for row in tied[: config.CLARIFY_MAX_CANDIDATES]
    ]
    # 有标题就显示标题（"背影"比正文前 24 字好认得多）
    lines = "；".join(
        f"{index}) {item['title'] or item['snippet']}（{str(item['recorded_at'])[:10]}）"
        for index, item in enumerate(candidates, 1)
    )
    return {
        "mode": "clarify",
        "answer": f"你是指哪一条？{lines}",
        "citations": [],
        "clarify": True,
        "candidates": candidates,
        "unanswerable": False,
        "reason": "multiple_candidates",
        "memory_coverage": "partial",
        "answer_source": "none",
        "tokens": tokens,
        "scanned": len(experiences),
    }



def relevance_gate(
    citations: list[dict[str, Any]],
    query: str,
    *,
    history: list[str] | None = None,
    conn: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    """按"相关性"过滤引文：IDF 加权的命中分（默认），或旧的命中数门槛。

    为什么用 IDF：一个稀有词（型号名）比两个常用词（什么/时间）更能证明相关。
    实测（docs/P4-全面验证-20261213.md §十五）：IDF 阈值 3.5 在"夹具事实"与
    "全文事实"两种形态下都优于"命中 2 个词"的硬门槛——拒答更高、答案更全。

    兼容：传 `conn=None` 或设 `GATE_MIN_HITS` 时退回旧的命中数逻辑。
    """
    tokens = _tokens(query)
    context = [item for item in (history or []) if item][-3:]
    context_tokens = _tokens(" ".join(context)) if context else []
    cue_hit = any(cue in query for cue in ("那", "它", "后来", "这个", "那个", "呢", "还", "再"))
    overlaps_history = bool(set(tokens) & set(context_tokens))
    context_only = bool(context) and not cue_hit and not overlaps_history
    use_context = bool(context) and (cue_hit or context_only)

    filter_tokens = tokens
    if use_context and cue_hit:
        filter_tokens = tokens + [word for word in context_tokens if word not in tokens]

    if conn is not None and not config.GATE_MIN_HITS:
        return _idf_gate(citations, _content_tokens(filter_tokens), conn)

    gate_tokens = _content_tokens(filter_tokens) if use_context else filter_tokens
    if config.GATE_MIN_HITS:
        min_hits = config.GATE_MIN_HITS
    else:
        min_hits = 1 if use_context else (2 if len(filter_tokens) >= 6 else 1)
    return [
        item
        for item in citations
        if sum(1 for token in gate_tokens if token in item["quote"] or token in item["statement"]) >= min_hits
    ]


def _idf_gate(
    citations: list[dict[str, Any]],
    gate_tokens: list[str],
    conn: sqlite3.Connection,
) -> list[dict[str, Any]]:
    """保留"命中词 IDF 之和 ≥ 阈值"的引文。df 每次查询内缓存。"""
    if not gate_tokens or not citations:
        return []
    total = conn.execute(store_sql.get("bm25.corpus")).fetchone()["n"] or 1
    if config.GATE_IDF_THRESHOLD > 0:
        threshold = config.GATE_IDF_THRESHOLD
    else:
        # 自适应：df=1 的词的 idf 是上限，取它的固定比例作阈值。
        max_idf = math.log((total + 1) / 2) + 1.0
        threshold = config.GATE_IDF_RATIO * max_idf
    cache: dict[str, float] = {}

    def idf(token: str) -> float:
        value = cache.get(token)
        if value is None:
            df = conn.execute(store_sql.get("bm25.df"), {"like": f"%{token}%"}).fetchone()["n"] or 0
            value = math.log((total + 1) / (df + 1)) + 1.0
            cache[token] = value
        return value

    kept = []
    for item in citations:
        matched = [token for token in gate_tokens if token in item["quote"] or token in item["statement"]]
        if sum(idf(token) for token in matched) >= threshold:
            kept.append(item)
    return kept



def ask(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int | None = None,
    provider: Any = None,
    mode: str | None = None,
    history: list[str] | None = None,
    sysconn: Any = None,
) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        raise ValueError("查询不能为空")
    if len(q) > config.ASK_MAX_QUERY_CHARS:
        raise ValueError(f"查询过长（>{config.ASK_MAX_QUERY_CHARS} 字符）")

    take = limit if limit is not None else config.ASK_DEFAULT_LIMIT
    take = max(1, min(take, config.ASK_MAX_LIMIT))

    tokens = _tokens(q)
    # 会话上下文：把最近几轮拼进**检索**输入（见 docs/对话回忆实验-20261212.md）
    context = [item for item in (history or []) if item][-3:]
    context_tokens = _tokens(" ".join(context)) if context else []
    # 追问判定（两条规则的或）：
    # ① 命中指代/接续词（那/它/后来/呢…）→ 相关性由上文建立，门槛可降到 1；
    # ② 问题与上文**没有任何共同内容词** → 它只能靠上文（"第一台机身是什么"），
    #    但仍用原问题的词做证据门槛，避免无关问题借上下文混进来。
    cue_hit = any(cue in q for cue in ("那", "它", "后来", "这个", "那个", "呢", "还", "再"))
    overlaps_history = bool(set(tokens) & set(context_tokens))
    context_only = bool(context) and not cue_hit and not overlaps_history
    use_context = bool(context) and (cue_hit or context_only)

    if use_context:
        # 分别检索再合并：_search 只用前 6 个词，拼在一起的字符串会把上文词挤掉
        merged: dict[str, dict[str, Any]] = {}
        for row in _search(conn, tokens) + _search(conn, context_tokens):
            merged.setdefault(row["id"], row)
        experiences = list(merged.values())[: max(take * 4, 10)]
        filter_tokens = (
            tokens + [word for word in context_tokens if word not in tokens] if cue_hit else tokens
        )
    else:
        experiences = _search(conn, tokens)[: max(take * 4, 10)]
        filter_tokens = tokens

    # 类型扩展（F15）：问"耳机"时，把学过"星野2 是耳机"的那些篇也召回
    type_words = type_rules.types_in_query(q) if config.TYPE_EXPANSION_ENABLED else []
    if type_words:
        opened = None
        if sysconn is None:
            try:
                from ..system import store as system_store

                opened = system_store.connect()
                sysconn = opened
            except Exception:  # noqa: BLE001
                sysconn = None
        if sysconn is not None:
            seen = {row["id"] for row in experiences}
            for type_word in type_words:
                filter_tokens = filter_tokens + [
                    name for name in type_rules.model_names(sysconn, type_word)
                    if name not in filter_tokens and name not in q
                ]
                for experience_id in type_rules.experiences_for_type(sysconn, type_word):
                    if experience_id in seen:
                        continue
                    row = conn.execute(
                        store_sql.get("assoc.experience_by_id"), {"id": experience_id}
                    ).fetchone()
                    if row is not None:
                        experiences.append(dict(row))
                        seen.add(experience_id)
        if opened is not None:
            opened.close()

    # 澄清优先：歧义时列候选，不硬答也不直接拒答（仅在没有可用上下文时）
    if not use_context:
        clarification = _clarify(conn, q, experiences, tokens)
        if clarification is not None and (
            clarification["reason"] == "ambiguous_reference"
            or (clarification["candidates"] and len(clarification["candidates"]) >= 2)
        ):
            return clarification

    citations: list[dict[str, Any]] = []
    saw_interpretation = False
    saw_citable = False
    for experience in experiences:
        # "Head 不是唯一事实来源"（审查意见 10）：跨版本取事实，
        # 这样分段再提取出来的片段解释也能被引用。
        versions = conn.execute(
            store_sql.get("read.interpretations"),
            {"experience_id": experience["id"], "limit": config.ASK_MAX_VERSIONS},
        ).fetchall()
        if not versions:
            continue
        saw_interpretation = True
        citable_versions = [
            row for row in versions if row["generator_kind"] in config.CITABLE_GENERATOR_KINDS
        ]
        if citable_versions:
            saw_citable = True
        else:
            # 规则解释只用于诊断：不进证据包（否则会给人"有证据"的错觉）
            continue
        found: list[dict[str, Any]] = []
        for row in citable_versions:
            found.extend(_fact_citations(experience, dict(row), filter_tokens))
        if not found:
            found = _summary_citation(experience, dict(citable_versions[-1]))
        citations.extend(found)

    # 相关性门槛：只命中一个检索词的引文，多半是"答非所问"（例如问光速却引用"月光"）。
    # 词少时（≤3 个）放宽到 1，避免短查询全被拒。
    # 相关性门槛（按单条引文）：只命中一个词往往是"答非所问"（问光速却引用"月光"）。
    # 短查询（≤5 个词）放宽到 1，避免"荷塘月色 荷花"这类多概念短查询被误杀。
    # 有会话上下文时门槛降到 1：追问本身词少，相关性已由上文检索建立
    # 用了上下文就放宽到 1：相关性已由上文的召回建立，但仍要求命中问题自身的词
    # 用了上下文就放宽到 1，但只统计"内容词"——"中的/一个"不能当相关证据
    gate_tokens = _content_tokens(filter_tokens) if use_context else filter_tokens
    if config.GATE_MIN_HITS:
        min_hits = config.GATE_MIN_HITS
    else:
        min_hits = 1 if use_context else (2 if len(filter_tokens) >= 6 else 1)
    # 总是过滤：min_hits=1 时也要"至少有 1 个内容词命中"，否则虚词会把无关引文放进来
    citations = [
        item
        for item in citations
        if sum(1 for token in gate_tokens if token in item["quote"] or token in item["statement"]) >= min_hits
    ]

    # 去重（同区间同引文只出现一次），并按时间倒序
    unique: dict[str, dict[str, Any]] = {}
    for item in citations:
        start, end = item["span"]
        unique.setdefault(f"{start}:{end}:{item['quote']}", item)
    # 先按时间倒序（组内偏好新的），再做**稳定排序**按检索排名——
    # 引文名额有限，必须优先给检索排名靠前的文档（2026-12-13 实测：按时间排会把相关文档挤掉）。
    by_time = sorted(unique.values(), key=lambda item: str(item["recorded_at"]), reverse=True)
    rank_of = {row["id"]: index for index, row in enumerate(experiences)}
    ranked = sorted(by_time, key=lambda item: rank_of.get(item["experience_id"], 10 ** 6))

    # 每篇最多 N 条（在相关性过滤之后做）：让多篇文档都能进证据包，
    # 又不让事实特别多的文档占满名额。
    per_doc: dict[str, int] = {}
    capped: list[dict[str, Any]] = []
    for item in ranked:
        used = per_doc.get(item["experience_id"], 0)
        if used >= config.ASK_MAX_CITATIONS_PER_DOC:
            continue
        per_doc[item["experience_id"]] = used + 1
        capped.append(item)
    ordered = capped[:take]

    if not ordered:
        return {
            "mode": "template",
            "answer": "没有找到与这个问题相关的记录。",
            "citations": [],
            "unanswerable": True,
            "reason": "no_evidence" if (not saw_interpretation or saw_citable) else "not_citable",
        "memory_coverage": "missing",
        "answer_source": "none",
        "used_context": len(context),
            "tokens": tokens,
            "scanned": len(experiences),
        }

    # ③ 生成：默认模板；配置或调用方要求时才用模型，且只能用证据包
    answer_mode = (mode or config.ASK_ANSWER_MODE or "template").lower()
    if answer_mode == "llm":
        claims = answer_service.generate_claims(provider, query=q, citations=ordered)
        # 主张级支撑：引文必须真的支撑这句话（防"归因盲区"）
        claims, dropped_claims = answer_service.verify_support(claims, ordered)
        if claims:
            return {
                "mode": "llm",
                "answer": answer_service.render_claims(claims, ordered),
                "claims": claims,
                "citations": ordered,
                "unanswerable": False,
                "reason": None,
                "memory_coverage": "full",
                "answer_source": "memory",
                "used_context": len(context),
                "dropped_claims": dropped_claims,
                "tokens": tokens,
                "scanned": len(experiences),
            }

    gaps = attribute_gaps(q, ordered)
    if gaps:
        note = f"记忆中没有记录到所问的「{'、'.join(gaps)}」。"
        return {
            "mode": "template",
            "answer": note + _render(ordered),
            "citations": ordered,
            "unanswerable": False,
            "reason": "attribute_missing",
            "memory_coverage": "partial",
            "answer_source": "memory",
            "attribute_gaps": gaps,
            "tokens": tokens,
            "scanned": len(experiences),
        }

    return {
        "mode": "template",
        "answer": _render(ordered),
        "citations": ordered,
        "unanswerable": False,
        "reason": None,
        "memory_coverage": "full",
        "answer_source": "memory",
        "used_context": len(context),
        "tokens": tokens,
        "scanned": len(experiences),
    }


__all__ = ["ask", "expand_query", "retrieve", "retrieve_with_expansion"]
