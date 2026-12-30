"""P4-D：关联扩展读路径。"""

from __future__ import annotations

import json
from pathlib import Path

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import association_read, experience_service
from yisheng.system import associations, store

ILLUSTRATIVE = [
    ("一月买耳机花了不少钱。", "一月", "2026-01", [0, 2], "一月买耳机"),
    ("三月换了笔记本，折腾了很久。", "三月", "2026-03", [0, 2], "三月换了笔记本"),
]


def _sys(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def _seed(db_path):
    init_db(db_path)
    conn = connect(db_path)
    ids = []
    for content, raw, month, span, fact_text in ILLUSTRATIVE:
        row = experience_service.record_experience(conn, content=content)
        experience_id = row["id"]
        ids.append(experience_id)
        payload = {
            "schema": "interp-1",
            "facts": [
                {
                    "text": fact_text,
                    "evidence": [{"start": 0, "end": len(fact_text), "quote": fact_text}],
                }
            ],
            "time": {"raw": raw, "resolved": f"{month}-15", "precision": "month"},
            "inferences": [],
            "entities": [],
            "events": [],
            "unknowns": [],
        }
        conn.execute(
            "INSERT INTO interpretations (id, experience_id, experience_sha256, content, content_sha256,"
            " generator_kind, generator_version, generator_params, generator_meta, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                f"i-{experience_id}",
                experience_id,
                "sha",
                json.dumps(payload, ensure_ascii=False),
                "sha",
                "manual",
                "manual",
                "{}",
                "{}",
                "2026-01-01T00:00:00.000000+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO interpretation_heads (experience_id, interpretation_id, set_at) VALUES (?,?,?)",
            (experience_id, f"i-{experience_id}", "2026-01-01T00:00:00.000000+00:00"),
        )
    conn.commit()
    return conn, ids


def _add_edge(sysconn, a, b, relation="temporal_before", status="confirmed"):
    return associations.create(
        sysconn,
        src_kind="experience",
        src_id=a,
        dst_kind="experience",
        dst_id=b,
        relation=relation,
        evidence_refs=[{"experience_id": a, "span": [0, 2], "quote": "一月"}],
        generator_kind="rule",
        status=status,
        confirmed_by="rule:temporal-v1" if status == "confirmed" else None,
    )


def test_expand_respects_limits(db_path):
    conn, ids = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        for ident in ids:
            _add_edge(sysconn, ids[0], ident) if ident != ids[0] else None
        result = association_read.expand(conn, sysconn, "耳机", limit=1, max_expanded=1)
        assert result["seed_ids"]
        assert len(result["expanded_ids"]) <= 1
        assert len(result["edges"]) <= 4
    finally:
        sysconn.close()
        conn.close()


def test_expand_ignores_retired_edges(db_path):
    conn, ids = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        edge_id = _add_edge(sysconn, ids[0], ids[1])
        associations.retire(sysconn, edge_id, "证据不足")
        result = association_read.expand(conn, sysconn, "耳机", limit=1)
        assert result["edges"] == []
    finally:
        sysconn.close()
        conn.close()


def test_assess_relation_question_needs_multiple_experiences():
    citations = [
        {"experience_id": "a", "span": [0, 2], "quote": "一月", "statement": "一月", "recorded_at": "t"},
    ]
    judgement = association_read.assess("我买过哪几副耳机", citations, [])
    assert judgement["sufficient"] is False
    assert judgement["reason"] == "relation_question_single_experience"


def test_assess_multi_experience_with_edges_is_full():
    citations = [
        {"experience_id": "a", "span": [0, 2], "quote": "一月", "statement": "一月", "recorded_at": "t"},
        {"experience_id": "b", "span": [0, 2], "quote": "三月", "statement": "三月", "recorded_at": "t"},
    ]
    edges = [{"relation": "temporal_before", "src_id": "a", "dst_id": "b"}]
    judgement = association_read.assess("一月和三月哪个先", citations, edges)
    assert judgement["sufficient"] is True
    assert judgement["level"] == "full"


def test_assess_marks_uncertain_when_only_overlap():
    citations = [
        {"experience_id": "a", "span": [0, 2], "quote": "一月", "statement": "一月", "recorded_at": "t"},
        {"experience_id": "b", "span": [0, 2], "quote": "一月", "statement": "一月", "recorded_at": "t"},
    ]
    edges = [{"relation": "temporal_overlap", "src_id": "a", "dst_id": "b"}]
    judgement = association_read.assess("哪副耳机先买", citations, edges)
    assert judgement["uncertain"] is True
    assert judgement["sufficient"] is True


def test_ask_answers_with_association(db_path):
    conn, ids = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        _add_edge(sysconn, ids[0], ids[1])
        result = association_read.ask(conn, sysconn, "一月和三月哪个先")
        assert result["unanswerable"] is False
        assert result["edges"]
        assert {c["experience_id"] for c in result["citations"]} >= {ids[0], ids[1]}
    finally:
        sysconn.close()
        conn.close()


def test_ask_refuses_relation_question_without_edges(db_path):
    """没有关联证据、又只覆盖到一条经历时，关联问题必须拒答（不许硬答）。"""
    conn, ids = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "我一共买过哪几副耳机")
        assert result["unanswerable"] is True
        assert result["reason"] in ("relation_question_single_experience", "no_evidence")
    finally:
        sysconn.close()
        conn.close()


def test_ask_rejects_empty_query(db_path):
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        try:
            association_read.ask(conn, sysconn, "   ")
        except ValueError:
            pass
        else:
            raise AssertionError("空查询应抛 ValueError")
    finally:
        sysconn.close()
        conn.close()


def test_p3_ask_unchanged(db_path):
    """P4 不能改坏 P3：ask() 仍然按原逻辑工作。"""
    from yisheng.services import read_service

    conn, _ = _seed(db_path)
    try:
        result = read_service.ask(conn, "耳机", mode="template")
        assert "unanswerable" in result
        assert result["mode"] == "template"
    finally:
        conn.close()


def test_world_knowledge_question_is_refused(db_path):
    """P4 读路径不得比 P3 宽松：与记忆无关的世界知识问题必须拒答。

    回归自 2026-12-13 的验证：RELATION_CUES 里的"都"会把"首都"误判成关系问题，
    从而跳过相关性门槛。见 docs/P4-全面验证-20261213.md §四。
    """
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "日本的首都是哪里")
        assert result["unanswerable"] is True
        assert result["reason"] in ("no_evidence", "none")
    finally:
        sysconn.close()
        conn.close()


def test_memory_question_still_answers_after_gate(db_path):
    """加了门槛后，真正的记忆问题仍要能答。"""
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "一月买耳机花了不少钱")
        assert result["unanswerable"] is False
        assert result["citations"]
    finally:
        sysconn.close()
        conn.close()


def test_order_question_with_unspecific_cue_is_uncertain(db_path):
    """「哪件事在前」也是问先后，没有时间证据时必须说不确定（回归自 b12）。"""
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "买耳机和换笔记本哪件事在前")
        assert result["unanswerable"] is False
        assert result["uncertain"] is True
        assert "无法排出先后" in result["answer"] or "无法比较" in result["answer"]
    finally:
        sysconn.close()
        conn.close()


def test_conflicting_question_says_contradiction(db_path):
    """前后不一的说法不能挑一边答，要明确说矛盾（回归自 b26）。"""
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(conn, sysconn, "一会儿说买耳机，一会儿说换笔记本，到底哪个")
        assert result["unanswerable"] is False
        assert result["uncertain"] is True
        assert "矛盾" in result["answer"]
    finally:
        sysconn.close()
        conn.close()


class _FakeJudge:
    """假 provider：只返回固定 JSON，不依赖真实模型。默认模拟已认证模型。"""

    def __init__(self, text: str, model: str = "DeepSeek-V4.1-Flash"):
        self.text = text
        self.model = model

    def generate(self, request):
        from types import SimpleNamespace

        return SimpleNamespace(text=self.text, model=self.model, provider="fake", latency_ms=0)


class _FailingJudge:
    """模拟超时/网络失败。"""

    model = "DeepSeek-V4.1-Flash"

    def generate(self, request):
        raise RuntimeError("timeout")


def test_evidence_judge_disabled_or_missing(db_path):
    from yisheng.services import evidence_judge

    assert evidence_judge.judge(None, query="q", citations=[{"quote": "x"}]) is None
    assert evidence_judge.judge(_FakeJudge("{}"), query="q", citations=[]) is None


def test_judge_insufficient_downgrades(db_path, monkeypatch):
    from yisheng import config

    monkeypatch.setattr(config, "LLM_JUDGE_ENABLED", True)
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        provider = _FakeJudge(
            '{"slots":[{"kind":"attribute","target":"耳机价格"}],"verdict":"insufficient",'
            '"used":[1],"missing":["价格"],"reason":"证据里没有价格"}'
        )
        result = association_read.ask(conn, sysconn, "一月买耳机花了不少钱", provider=provider)
        assert "记忆中没有记录到所问的" in result["answer"]
        assert result["memory_coverage"] == "partial"
        assert result["uncertain"] is False
        assert result["sufficiency"]["evidence_judge"]["verdict"] == "insufficient"
    finally:
        sysconn.close()
        conn.close()


def test_judge_uncertain_marks_uncertain(db_path, monkeypatch):
    from yisheng import config

    monkeypatch.setattr(config, "LLM_JUDGE_ENABLED", True)
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        provider = _FakeJudge(
            '{"slots":[{"kind":"identity","target":"耳机"}],"verdict":"uncertain",'
            '"used":[1],"missing":[],"reason":"两条记录指代不同"}'
        )
        result = association_read.ask(conn, sysconn, "一月买耳机花了不少钱", provider=provider)
        assert result["uncertain"] is True
        assert "不足以确定" in result["answer"]
        assert result["memory_coverage"] == "partial"
    finally:
        sysconn.close()
        conn.close()


def test_judge_sufficient_keeps_answer(db_path, monkeypatch):
    from yisheng import config

    monkeypatch.setattr(config, "LLM_JUDGE_ENABLED", True)
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        provider = _FakeJudge(
            '{"slots":[{"kind":"date","target":"购买时间"}],"verdict":"sufficient",'
            '"used":[1],"missing":[],"reason":"证据明确"}'
        )
        result = association_read.ask(conn, sysconn, "一月买耳机花了不少钱", provider=provider)
        assert result["citations"]
        assert result["memory_coverage"] == "full"
        assert result["reason"] is None
        assert result["sufficiency"]["evidence_judge"]["verdict"] == "sufficient"
    finally:
        sysconn.close()
        conn.close()


def test_judge_invalid_json_falls_back(db_path, monkeypatch):
    from yisheng import config

    monkeypatch.setattr(config, "LLM_JUDGE_ENABLED", True)
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(
            conn, sysconn, "一月买耳机花了不少钱", provider=_FakeJudge("这不是 JSON")
        )
        assert result["citations"]
        assert result["memory_coverage"] == "full"
        assert "evidence_judge" not in result["sufficiency"]
    finally:
        sysconn.close()
        conn.close()


def test_judge_insufficient_empty_missing_falls_back(db_path, monkeypatch):
    """insufficient 却没说缺什么（自相矛盾/占位）→ 不可信，回退原逻辑。"""
    from yisheng import config

    monkeypatch.setattr(config, "LLM_JUDGE_ENABLED", True)
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        provider = _FakeJudge(
            '{"slots":[{"kind":"attribute","target":"颜色"}],"verdict":"insufficient",'
            '"used":[],"missing":[],"reason":"证据没有颜色"}'
        )
        result = association_read.ask(conn, sysconn, "一月买耳机花了不少钱", provider=provider)
        assert "记忆中没有记录到所问的" not in result["answer"]
        assert result["memory_coverage"] == "full"
    finally:
        sysconn.close()
        conn.close()


def test_judge_insufficient_ignored_for_order_question(db_path, monkeypatch):
    """比较/先后题不采纳 judge 的 insufficient（交回规则判断）。"""
    from yisheng import config

    monkeypatch.setattr(config, "LLM_JUDGE_ENABLED", True)
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        provider = _FakeJudge(
            '{"slots":[{"kind":"date","target":"先后"}],"verdict":"insufficient",'
            '"used":[],"missing":["时间"],"reason":"缺时间"}'
        )
        result = association_read.ask(conn, sysconn, "买耳机和换笔记本哪个先", provider=provider)
        assert "记忆中没有记录到所问的" not in result["answer"]
    finally:
        sysconn.close()
        conn.close()


def test_judge_skips_uncertified_model(db_path, monkeypatch):
    """未通过能力认证的模型不得作为 judge（2026-12-30 契约）。"""
    from yisheng import config

    monkeypatch.setattr(config, "LLM_JUDGE_ENABLED", True)
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        provider = _FakeJudge(
            '{"slots":[{"kind":"identity","target":"耳机"}],"verdict":"uncertain",'
            '"used":[1],"missing":[],"reason":"两条记录指代不同"}',
            model="qwen2.5-7b-instruct-q4_k_m",
        )
        result = association_read.ask(conn, sysconn, "一月买耳机花了不少钱", provider=provider)
        assert "evidence_judge" not in result["sufficiency"]
        assert result["uncertain"] is False
        assert result["memory_coverage"] == "full"
    finally:
        sysconn.close()
        conn.close()


def test_judge_provider_failure_falls_back(db_path, monkeypatch):
    """超时/异常不得拖垮读路径。"""
    from yisheng import config

    monkeypatch.setattr(config, "LLM_JUDGE_ENABLED", True)
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(
            conn, sysconn, "一月买耳机花了不少钱", provider=_FailingJudge()
        )
        assert "evidence_judge" not in result["sufficiency"]
        assert result["memory_coverage"] == "full"
        assert result["citations"]
    finally:
        sysconn.close()
        conn.close()


def test_judge_disabled_never_records_sufficiency(db_path):
    conn, _ = _seed(db_path)
    sysconn = _sys(db_path)
    try:
        result = association_read.ask(
            conn, sysconn, "一月买耳机花了不少钱", provider=_FakeJudge("{}")
        )
        assert "evidence_judge" not in result["sufficiency"]
    finally:
        sysconn.close()
        conn.close()



