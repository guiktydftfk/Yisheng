"""读路径确定性策略（契约 v1，2026-12-15）。

这里只做**确定性**的判定：给定问题分析（槽位/比较类型）、结构信号、以及（可选的）
语义判定，决定 answer / uncertain / refuse。模型不在这里决策；模型只提供结构化判定。

对应 `docs/读路径-语义契约-20261215.md` §四。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QuestionAnalysis:
    """问题要什么（规则 fallback 或模型分析器输出）。"""

    asks_relation: bool = False
    asks_order: bool = False
    asks_sameness: bool = False
    asks_conflict: bool = False
    causal: bool = False
    explicit_compare: bool = False
    source: str = "rule"


@dataclass(frozen=True)
class JudgeVerdict:
    """证据充分性判定（模型或规则）。只用于收紧，不写答案。"""

    verdict: str
    used: tuple[int, ...] = ()
    missing: tuple[str, ...] = ()
    reason: str = ""
    source: str = "model"
    prompt_version: str = ""
    model: str = ""


@dataclass(frozen=True)
class Decision:
    branch: str
    coverage: str
    unanswerable: bool
    uncertain: bool
    level: str
    api_reason: str | None = None


VERDICTS = ("sufficient", "insufficient", "uncertain")


def _accept_judge(analysis: QuestionAnalysis, judge: JudgeVerdict | None) -> JudgeVerdict | None:
    """护栏：比较题不采纳 insufficient；空 missing/used 不采纳。"""
    if judge is None or judge.verdict not in VERDICTS:
        return None
    if judge.verdict == "insufficient":
        comparison = analysis.asks_order or analysis.asks_sameness or analysis.explicit_compare
        if comparison or not judge.missing or not judge.used:
            return None
    return judge


def accept_judge(analysis: QuestionAnalysis, judge: JudgeVerdict | None) -> JudgeVerdict | None:
    """公开的护栏检查（供调用方记录/诊断用，不改变策略）。"""
    return _accept_judge(analysis, judge)


def decide(
    analysis: QuestionAnalysis,
    *,
    has_citations: bool,
    sufficient: bool,
    level: str,
    covered: int,
    structural_uncertain: bool,
    cannot_confirm: bool,
    hedged: bool,
    gaps: tuple[str, ...],
    judge: JudgeVerdict | None,
    structural_reason: str | None = None,
) -> Decision:
    """确定性判定。顺序：无证据 → 比较/同一性/冲突/推测 → 顺序不确定 → 属性缺口 → judge → 作答。"""
    if not has_citations or not sufficient:
        return Decision("not_sufficient", "missing", True, structural_uncertain, level, structural_reason)
    if analysis.asks_order and covered < 2:
        return Decision("cannot_compare", "partial", False, True, level, "cannot_compare")
    if cannot_confirm:
        return Decision("cannot_confirm", "partial", False, True, level, "cannot_confirm_same")
    if analysis.asks_conflict and covered >= 2:
        return Decision("conflict", "partial", False, True, "partial", "conflicting_records")
    if hedged:
        return Decision("hedged", "partial", False, True, "partial", "source_hedged")
    if structural_uncertain:
        return Decision("order_uncertain", "partial", False, True, level, None)
    if level == "partial" and analysis.asks_relation:
        return Decision("partial_relation", "partial", False, False, level, None)
    if gaps:
        return Decision("attribute_missing", "partial", False, False, "partial", None)
    accepted = _accept_judge(analysis, judge)
    if accepted is not None and accepted.verdict == "insufficient":
        return Decision("judge_insufficient", "partial", False, False, "partial", "judge_insufficient")
    if accepted is not None and accepted.verdict == "uncertain":
        return Decision("judge_uncertain", "partial", False, True, "partial", "judge_uncertain")
    return Decision("answer", "full", False, False, level, None)


__all__ = ["Decision", "JudgeVerdict", "QuestionAnalysis", "accept_judge", "decide"]
