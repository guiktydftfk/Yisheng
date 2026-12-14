"""契约 v1：读路径确定性策略（read_policy.decide）的单元测试。"""

from __future__ import annotations

from yisheng.services import read_policy


def _decide(**overrides):
    args = dict(
        has_citations=True,
        sufficient=True,
        level="full",
        covered=2,
        structural_uncertain=False,
        cannot_confirm=False,
        hedged=False,
        gaps=(),
        judge=None,
        structural_reason=None,
    )
    args.update(overrides)
    analysis = args.pop("analysis", read_policy.QuestionAnalysis())
    return read_policy.decide(analysis, **args)


def test_no_citations_refuses_with_missing():
    out = _decide(has_citations=False)
    assert out.branch == "not_sufficient"
    assert out.unanswerable is True
    assert out.coverage == "missing"


def test_order_requires_two_coverages():
    analysis = read_policy.QuestionAnalysis(asks_order=True)
    out = _decide(analysis=analysis, covered=1)
    assert out.branch == "cannot_compare"
    assert out.uncertain is True


def test_cannot_confirm_same_branch():
    analysis = read_policy.QuestionAnalysis(asks_sameness=True)
    out = _decide(analysis=analysis, cannot_confirm=True)
    assert out.branch == "cannot_confirm"
    assert out.uncertain is True


def test_conflict_branch():
    analysis = read_policy.QuestionAnalysis(asks_conflict=True)
    out = _decide(analysis=analysis, covered=2)
    assert out.branch == "conflict"
    assert out.uncertain is True


def test_hedged_branch():
    out = _decide(hedged=True)
    assert out.branch == "hedged"
    assert out.uncertain is True


def test_order_uncertain_branch():
    out = _decide(structural_uncertain=True)
    assert out.branch == "order_uncertain"
    assert out.uncertain is True


def test_partial_relation_branch():
    analysis = read_policy.QuestionAnalysis(asks_relation=True)
    out = _decide(analysis=analysis, level="partial")
    assert out.branch == "partial_relation"
    assert out.uncertain is False


def test_gaps_before_judge():
    out = _decide(gaps=("歌名",))
    assert out.branch == "attribute_missing"


def test_judge_insufficient_accepted():
    judge = read_policy.JudgeVerdict(verdict="insufficient", used=(1,), missing=("歌名",))
    out = _decide(judge=judge)
    assert out.branch == "judge_insufficient"
    assert out.uncertain is False


def test_judge_insufficient_ignored_for_comparison():
    analysis = read_policy.QuestionAnalysis(asks_order=True)
    judge = read_policy.JudgeVerdict(verdict="insufficient", used=(1,), missing=("日期",))
    out = _decide(analysis=analysis, judge=judge)
    assert out.branch == "answer"


def test_judge_insufficient_requires_missing_and_used():
    judge = read_policy.JudgeVerdict(verdict="insufficient", used=(), missing=("歌名",))
    assert _decide(judge=judge).branch == "answer"
    judge2 = read_policy.JudgeVerdict(verdict="insufficient", used=(1,), missing=())
    assert _decide(judge=judge2).branch == "answer"


def test_judge_uncertain_branch():
    judge = read_policy.JudgeVerdict(verdict="uncertain", used=(1,))
    out = _decide(judge=judge)
    assert out.branch == "judge_uncertain"
    assert out.uncertain is True


def test_judge_sufficient_answers():
    judge = read_policy.JudgeVerdict(verdict="sufficient", used=(1,))
    out = _decide(judge=judge)
    assert out.branch == "answer"
    assert out.coverage == "full"
