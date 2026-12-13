"""F18 实体消解测试。"""

from __future__ import annotations

import json
from pathlib import Path

from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import experience_service
from yisheng.system import entities, store


def _sys(db_path):
    return store.connect(Path(db_path).with_name("system.db"))


def _add(conn, text):
    return experience_service.record_experience(conn, content=text)["id"]


def _seed(db_path):
    init_db(db_path)
    conn = connect(db_path)
    sysconn = _sys(db_path)
    a = _add(conn, "九块九买的小耳机，外包装挺小。")
    b = _add(conn, "一月份买了水月雨星野2耳机，花了不少钱。")
    c = _add(conn, "后来又买了索尼XM5降噪豆耳机。")
    d = _add(conn, "一月份去保定参加培训，待了半个月。")
    return conn, sysconn, a, b, c, d


def test_build_creates_entities_with_evidence(db_path):
    conn, sysconn, a, b, c, d = _seed(db_path)
    try:
        result = entities.build(conn, sysconn)
        assert result["entities"] >= 1
        assert entities.counts(sysconn)["mentions"] >= 1
        mentions = entities.entities_of(sysconn, b)
        assert mentions
        row = mentions[0]
        content = conn.execute("SELECT content FROM experiences WHERE id=?", (b,)).fetchone()["content"]
        assert content[row["start"]:row["end"]] == row["name"], "提及必须有逐字证据"
    finally:
        sysconn.close()
        conn.close()


def test_shared_entity_is_same_object_candidate(db_path):
    conn, sysconn, a, b, c, d = _seed(db_path)
    try:
        entities.build(conn, sysconn)
        verdict = entities.verdict(conn, sysconn, b, b)
        assert verdict["relation"] == "same_object_candidate"
        assert verdict["confidence"] == "high"
    finally:
        sysconn.close()
        conn.close()


def test_different_models_same_type_is_different_object(db_path):
    conn, sysconn, a, b, c, d = _seed(db_path)
    try:
        entities.build(conn, sysconn)
        verdict = entities.verdict(conn, sysconn, b, c)
        assert verdict["relation"] in ("different_object", "unconfirmable")
        assert verdict["evidence"]
    finally:
        sysconn.close()
        conn.close()


def test_no_shared_signal_is_unknown_or_unconfirmable(db_path):
    conn, sysconn, a, b, c, d = _seed(db_path)
    try:
        entities.build(conn, sysconn)
        verdict = entities.verdict(conn, sysconn, a, d)
        assert verdict["relation"] in ("unconfirmable", "unknown", "same_event_candidate")
    finally:
        sysconn.close()
        conn.close()


def test_entities_not_in_main_db(db_path):
    init_db(db_path)
    conn = connect(db_path)
    try:
        names = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "entities" not in names
        assert len(names) == 4
    finally:
        conn.close()
    sysconn = _sys(db_path)
    try:
        names = {
            row[0] for row in sysconn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "entities" in names and "entity_mentions" in names
    finally:
        sysconn.close()


def test_verdict_never_confirms(db_path):
    conn, sysconn, a, b, c, d = _seed(db_path)
    try:
        entities.build(conn, sysconn)
        for left, right in ((a, b), (b, c), (a, d)):
            verdict = entities.verdict(conn, sysconn, left, right)
            assert verdict["relation"] != "same_object", "不得直接断言同一"
            assert verdict["confidence"] in ("high", "medium", "low")
    finally:
        sysconn.close()
        conn.close()
