"""P4-D：关联扩展读路径。

流程（在 P3 之上加一层，不改 P3）：

    问题 → P3 初始检索 → 取关联（1 跳，有上限）→ 校验状态与证据
         → 组证据包 → 充分性判定 → 答 / 降范围 / 拒答（可标"不确定"）

与 P3 的关键差别：**充分性判定不看"引文里命中几个检索词"**。
关联类问题（"哪几篇""同一件事""哪个先"）的词本来就很少出现在引文里，
用 P3 的门槛会把所有关联问题误杀（基线：78% 被拒答）。
"""

from __future__ import annotations

from typing import Any

from yisheng import config
from yisheng.services import evidence_judge, read_policy, read_service
from yisheng.system import associations, entity_rules, type_rules
from yisheng.system import sql as store_sql

# 这些词说明用户在问"关系"，而不是问"某条经历里写了什么"。
# 注意：不要放"都"——"都是五号餐吗""都买了些什么"只是普通副词，会被误判成关系问题
# （2026-12-14 独立盲测 b324 因此被拒）。
RELATION_CUES = (
    "同一", "一件", "哪几", "哪些", "哪个先", "先后", "之前", "之后",
    "关系", "有关", "分别", "还是", "是不是",
)
ORDER_CUES = ("哪个先", "先后", "之前", "之后", "更早", "更晚", "先买", "先到", "先换", "先看",
              "在前", "哪个前", "谁先", "先发生", "更靠前")
SAMENESS_CUES = (
    "同一", "同一个", "同一件", "同一台", "同一副", "同一份", "一样的",
    # 隐式所指："A，就是B吗"——不出现"同一/是不是"也要当成同一性判定
    "就是那", "就是这", "是那台", "是那个", "是那次", "是那件", "是那本", "是那条", "是那副", "是那部",
)
# 显式比较"两篇/两处"时才升级为"不能确认"——否则"是不是…"这类普通是非题会被误伤
COMPARE_CUES = (
    "两篇", "两处", "两条", "两段", "这两个", "两件", "两台", "两份", "这两", "一篇", "另一篇",
    "就是那", "就是这", "是那台", "是那个", "是那次", "是那件", "是那本", "是那条", "是那副", "是那部",
)
# 矛盾/前后不一：这类问题不该挑一边作答，而要明确说"互相矛盾、不能确定"
CONFLICT_CUES = ("一会儿", "矛盾", "自相矛盾", "前后不一", "说法不一", "到底", "究竟")
# 因果疑问：问"为什么/究竟因为什么"时，若记录本身是推测（或许/可能），答案也必须是不确定
CAUSAL_QUESTION_CUES = ("为什么", "为何", "原因是什么", "什么原因", "究竟", "怎么会")
HEDGE_WORDS = ("或许", "也许", "可能", "大概", "说不定", "不一定", "不确定", "不知道")


def expand(
    conn: Any,
    sysconn: Any,
    query: str,
    *,
    history: list[str] | None = None,
    limit: int = 5,
    seed_limit: int | None = None,
    max_hops: int = 1,
    max_expanded: int = 8,
    max_edges_per_node: int = 4,
) -> dict:
    """初始检索 + 有限关联扩展。只采信 candidate/confirmed。

    seed_limit 允许比最终答案条数更宽（与 P3 的 ask 一致：先宽召回再按证据过滤），
    否则关联扩展的入口太窄，扩展无从谈起。
    """
    context = [item for item in (history or []) if item][-3:]
    seed_query = " ".join(context + [query]) if context else query
    seeds = read_service.retrieve(conn, seed_query, limit=seed_limit or limit)

    # 类型扩展（F15）：问"耳机"时把"只写了型号"的篇也纳入种子
    type_words = type_rules.types_in_query(query) if config.TYPE_EXPANSION_ENABLED else []
    if type_words:
        seen = {row["id"] for row in seeds}
        for type_word in type_words:
            for experience_id in type_rules.experiences_for_type(sysconn, type_word):
                if experience_id in seen:
                    continue
                row = conn.execute(store_sql.get("assoc.experience_by_id"), {"id": experience_id}).fetchone()
                if row is not None:
                    seeds.append(dict(row))
                    seen.add(experience_id)
    seed_ids = [row["id"] for row in seeds]

    edges: list[dict] = []
    expanded: list[str] = []
    seen: set[str] = set(seed_ids)

    frontier = list(seed_ids)
    for _ in range(max(0, max_hops)):
        next_frontier: list[str] = []
        for node in frontier:
            live = associations.live(sysconn, "experience", node)[:max_edges_per_node]
            for row in live:
                src, dst = row["src_id"], row["dst_id"]
                other = dst if src == node else src
                edges.append(
                    {
                        "id": row["id"],
                        "src_id": src,
                        "dst_id": dst,
                        "relation": row["relation"],
                        "relation_detail": row["relation_detail"],
                        "status": row["status"],
                    }
                )
                if other in seen:
                    continue
                if len(expanded) >= max_expanded:
                    continue
                seen.add(other)
                expanded.append(other)
                next_frontier.append(other)
        frontier = next_frontier

    return {
        "seed_ids": seed_ids,
        "expanded_ids": expanded,
        "edges": edges,
        "limits": {
            "max_hops": max_hops,
            "max_expanded": max_expanded,
            "max_edges_per_node": max_edges_per_node,
        },
    }


def _citations_for(
    conn: Any,
    experience_ids: list[str],
    tokens: list[str],
    *,
    allow_summary_fallback: bool = False,
) -> list[dict]:
    """按给定经历取引文（跨版本取事实，与 P3 同一套自检）。"""
    out: list[dict] = []
    for experience_id in experience_ids:
        experience = conn.execute(
            store_sql.get("assoc.experience_by_id"), {"id": experience_id}
        ).fetchone()
        if experience is None:
            continue
        experience = dict(experience)
        versions = conn.execute(
            store_sql.get("read.interpretations"),
            {"experience_id": experience_id, "limit": config.ASK_MAX_VERSIONS},
        ).fetchall()
        if not versions:
            continue
        citable = [
            row for row in versions if row["generator_kind"] in config.CITABLE_GENERATOR_KINDS
        ]
        if not citable:
            continue
        found: list[dict] = []
        for row in citable:
            found.extend(read_service._fact_citations(experience, dict(row), tokens))
        if not found and allow_summary_fallback:
            found = read_service._summary_citation(experience, dict(citable[-1]))
        out.extend(found)
    return out


def assess(query: str, citations: list[dict], edges: list[dict]) -> dict:
    """关系充分性：证据覆盖了几条经历？它们之间有没有证据支持的关系？"""
    covered = {item["experience_id"] for item in citations}
    asks_relation = any(cue in query for cue in RELATION_CUES)
    asks_order = any(cue in query for cue in ORDER_CUES)
    asks_conflict = any(cue in query for cue in CONFLICT_CUES)

    if not covered:
        return {"level": "none", "sufficient": False, "asks_relation": asks_relation, "asks_order": asks_order,
                "asks_conflict": asks_conflict, "covered": 0, "edges": len(edges), "reason": "no_evidence"}

    if len(covered) >= 2 and edges:
        level, sufficient, reason = "full", True, "multi_experience_with_edges"
    elif len(covered) >= 2 and not asks_relation:
        level, sufficient, reason = "full", True, "multi_experience"
    elif len(covered) >= 2:
        level, sufficient, reason = "partial", True, "multi_experience_without_edges"
    elif asks_relation:
        level, sufficient, reason = "insufficient", False, "relation_question_single_experience"
    else:
        level, sufficient, reason = "full", True, "single_experience"

    inner = [
        edge for edge in edges
        if edge["src_id"] in covered and edge["dst_id"] in covered
    ]
    time_edges = [edge for edge in inner if edge["relation"].startswith("temporal_")]
    # 两种"不确定"：①有时间边但都是重叠；②问先后却没有任何时间证据
    uncertain = bool(
        asks_order
        and (
            (time_edges and all(edge["relation"] == "temporal_overlap" for edge in time_edges))
            or (not time_edges and len(covered) >= 2)
        )
    )
    return {
        "level": level,
        "sufficient": sufficient,
        "asks_relation": asks_relation,
        "asks_order": asks_order,
        "asks_conflict": asks_conflict,
        "covered": len(covered),
        "edges": len(edges),
        "uncertain": uncertain,
        "reason": reason,
    }


def ask(
    conn: Any,
    sysconn: Any,
    query: str,
    *,
    limit: int | None = None,
    max_hops: int = 1,
    history: list[str] | None = None,
    provider: Any = None,
) -> dict:
    """带关联扩展的读路径（模板回答；不新增端点，供 /ask 内部复用）。"""
    q = (query or "").strip()
    if not q:
        raise ValueError("查询不能为空")
    if len(q) > config.ASK_MAX_QUERY_CHARS:
        raise ValueError(f"查询过长（>{config.ASK_MAX_QUERY_CHARS} 字符）")

    take = limit if limit is not None else config.ASK_DEFAULT_LIMIT
    take = max(1, min(take, config.ASK_MAX_LIMIT))

    tokens = read_service._tokens(q)
    expanded = expand(
        conn, sysconn, q, history=history, limit=take,
        seed_limit=max(take * 4, 10), max_hops=max_hops,
    )
    ids = expanded["seed_ids"] + expanded["expanded_ids"]
    # 关联类问题问的是"它们之间什么关系"，不要求引文里出现问题词；
    # 否则会出现"检索到了但对不上词 → 全被过滤 → 拒答"（基线里 78% 的拒答就是这么来的）。
    asks_relation = any(cue in q for cue in RELATION_CUES)
    citations = _citations_for(conn, ids, tokens)
    # 关联问题：先按词取（保精度）；若覆盖不到两条经历，再放宽为"该经历的全部事实"
    if asks_relation and len({item["experience_id"] for item in citations}) < 2:
        wider = _citations_for(conn, ids, [], allow_summary_fallback=True)
        if len({item["experience_id"] for item in wider}) > len({item["experience_id"] for item in citations}):
            citations = wider

    # 非关系问题：套用 P3 的内容词门槛。关系问题问的是"它们之间什么关系"，
    # 问题词本来就很少出现在引文里，套门槛会误杀，所以只对非关系问题生效。
    #
    # 但 RELATION_CUES 里的弱线索（"都""哪几"）会把普通问题误判成关系问题
    # （"首都""哪几个奖项"），从而跳过门槛。所以只有**强关系线索**才保留
    # 原行为（不做门槛）；弱线索/无线索一律按 P3 门槛走。
    STRONG_RELATION_CUES = ("同一", "一件", "哪个先", "先后", "关系", "有关", "是不是", "还是", "分别")
    if not (asks_relation and any(cue in q for cue in STRONG_RELATION_CUES)):
        citations = read_service.relevance_gate(citations, q, history=history, conn=conn)

    unique: dict[str, dict] = {}
    for item in citations:
        start, end = item["span"]
        unique.setdefault(f"{item['experience_id']}:{start}:{end}:{item['quote']}", item)
    ordered = sorted(unique.values(), key=lambda item: str(item["recorded_at"]), reverse=True)[: max(take * 4, 12)]

    judgement = assess(q, ordered, expanded["edges"])

    # 问题比较的是哪两个对象？（实体对齐；确定性）
    objects = entity_rules.objects_in_query(conn, q, sysconn)
    focus_ids: set[str] = set()
    for obj in objects:
        focus_ids.update(obj["experiences"])
    asks_sameness = any(cue in q for cue in SAMENESS_CUES)
    focus_edges = [
        edge for edge in expanded["edges"]
        if edge["src_id"] in focus_ids and edge["dst_id"] in focus_ids
    ]
    if len(objects) >= 2:
        if judgement["asks_order"] and not any(
            edge["relation"].startswith("temporal_") for edge in focus_edges
        ):
            judgement = {**judgement, "uncertain": True, "level": "partial",
                         "reason": "no_time_evidence_between_objects",
                         "focus_objects": [obj["name"] for obj in objects]}
        if asks_sameness and not any(
            edge["relation"].startswith("same_") for edge in focus_edges
        ):
            judgement = {**judgement, "cannot_confirm": True, "level": "partial",
                         "focus_objects": [obj["name"] for obj in objects]}

    # 同一性（非作者）问题：覆盖了两条以上记录、但没有任何 same_* 证据 → 不能确认。
    # 之前只有"识别出两个对象"才走这个分支，于是只要两篇之间有一条时间边，
    # "是同一台机器吗"就会被当成 full 直接作答（2026-12-14 发现）。
    covered_ids = {item["experience_id"] for item in ordered}
    same_evidence = [
        edge for edge in expanded["edges"]
        if edge["src_id"] in covered_ids and edge["dst_id"] in covered_ids
        and edge["relation"].startswith("same_")
    ]
    is_author_question = any(word in q for word in ("作者", "谁写的", "是谁写", "写的"))
    explicit_compare = any(cue in q for cue in COMPARE_CUES)
    if (
        asks_sameness
        and not is_author_question
        and explicit_compare
        and len(covered_ids) >= 2
        and not same_evidence
    ):
        judgement = {**judgement, "cannot_confirm": True, "level": "partial",
                     "focus_objects": [obj["name"] for obj in objects] or ["相关记录"]}

    # 契约 v1：问题分析（规则 fallback；模型分析器尚未实现）
    analysis = read_policy.QuestionAnalysis(
        asks_relation=asks_relation,
        asks_order=bool(judgement.get("asks_order")),
        asks_sameness=asks_sameness,
        asks_conflict=bool(judgement.get("asks_conflict")),
        causal=any(cue in q for cue in CAUSAL_QUESTION_CUES),
        explicit_compare=explicit_compare,
        source="rule",
    )
    hedges = [
        word
        for word in HEDGE_WORDS
        if any(
            word in (item.get("quote") or "") or word in (item.get("statement") or "")
            for item in ordered
        )
    ]
    gaps = tuple(read_service.attribute_gaps(q, ordered))
    signals = dict(
        has_citations=bool(ordered),
        sufficient=bool(judgement["sufficient"]),
        level=str(judgement["level"]),
        covered=int(judgement["covered"]),
        structural_uncertain=bool(judgement.get("uncertain")),
        cannot_confirm=bool(judgement.get("cannot_confirm")),
        hedged=bool(analysis.causal and hedges),
        gaps=gaps,
        structural_reason=judgement.get("reason"),
    )
    decision = read_policy.decide(analysis, judge=None, **signals)

    judge_raw = None
    if decision.branch == "answer" and config.LLM_JUDGE_ENABLED:
        try:
            from ..llm.provider import build_default_provider

            judge_provider = provider if provider is not None else build_default_provider()
        except Exception:  # noqa: BLE001 - 模型不可用不影响读路径
            judge_provider = None
        judge_raw = evidence_judge.judge(judge_provider, query=q, citations=ordered)
        if judge_raw is not None:
            verdict = read_policy.JudgeVerdict(
                verdict=str(judge_raw.get("verdict") or ""),
                used=tuple(int(n) for n in judge_raw.get("used") or []),
                missing=tuple(str(s) for s in judge_raw.get("missing") or []),
                reason=str(judge_raw.get("reason") or ""),
                source="model",
                prompt_version=str(judge_raw.get("prompt_version") or ""),
                model=str(judge_raw.get("model") or ""),
            )
            if read_policy.accept_judge(analysis, verdict) is not None:
                judgement = {**judgement, "evidence_judge": judge_raw}
            decision = read_policy.decide(analysis, judge=verdict, **signals)

    # 由确定性策略决定分支；文本只从固定模板 + 逐字引文组装
    if decision.branch == "not_sufficient":
        answer = (
            "没有找到与这个问题相关的记录。"
            if decision.level == "none"
            else "记忆中没有找到足够的关联证据，无法回答这个问题。"
        )
    elif decision.branch == "cannot_compare":
        answer = "现有记录不足，无法比较先后。" + read_service._render(ordered)
    elif decision.branch == "cannot_confirm":
        answer = (
            "现有证据不能确认它们是不是同一个（"
            + "、".join(judgement.get("focus_objects") or [])
            + "）。"
        )
        answer += read_service._render(ordered)
    elif decision.branch == "conflict":
        answer = "这几条记录在这一点上互相矛盾，不能确定。" + read_service._render(ordered)
    elif decision.branch == "hedged":
        answer = (
            "记录里这一步本身是推测或不确定的（出现「" + "、".join(hedges) + "」），不能确定。"
        ) + read_service._render(ordered)
    elif decision.branch == "order_uncertain":
        if judgement["edges"] and all(
            edge["relation"] == "temporal_overlap" for edge in expanded["edges"]
        ):
            answer = "现有记录只能确定这几件事在时间上有重叠，无法排出先后。"
        else:
            answer = "现有记录没有足够的时间证据，无法排出先后。"
        answer += read_service._render(ordered)
    elif decision.branch == "partial_relation":
        answer = "这些记录彼此相关，但现有证据不能确认它们是同一件事或同一个对象。"
        answer += read_service._render(ordered)
    elif decision.branch == "attribute_missing":
        answer = f"记忆中没有记录到所问的「{'、'.join(gaps)}」。" + read_service._render(ordered)
    elif decision.branch == "judge_insufficient":
        missing = "、".join(judge_raw.get("missing") or []) if judge_raw else ""
        answer = f"记忆中没有记录到所问的「{missing or '所问信息'}」。" + read_service._render(ordered)
    elif decision.branch == "judge_uncertain":
        answer = "现有证据不足以确定答案。" + read_service._render(ordered)
    else:
        answer = read_service._render(ordered)

    # 与历史行为保持一致的 sufficiency 更新
    if decision.branch in ("conflict", "hedged"):
        judgement = {**judgement, "level": "partial"}
    elif decision.branch == "attribute_missing":
        judgement = {**judgement, "attribute_gaps": list(gaps), "level": "partial"}
    elif decision.branch == "judge_insufficient":
        judgement = {**judgement, "level": "partial", "reason": "judge_insufficient"}
    elif decision.branch == "judge_uncertain":
        judgement = {**judgement, "level": "partial", "uncertain": True, "reason": "judge_uncertain"}

    return {
        "mode": "template",
        "answer": answer,
        "citations": ordered,
        "edges": expanded["edges"],
        "sufficiency": judgement,
        "unanswerable": decision.unanswerable,
        "uncertain": decision.uncertain,
        "reason": decision.api_reason,
        "memory_coverage": decision.coverage,
        "answer_source": "none" if decision.branch == "not_sufficient" else "memory",
        "tokens": tokens,
        "scanned": len(ids),
    }


__all__ = ["ask", "assess", "expand"]
