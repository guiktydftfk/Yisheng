"""嵌入检索与 RRF 融合测试（不需要真的装模型）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from yisheng import config
from yisheng.db.connection import connect
from yisheng.db.migrate import init_db
from yisheng.services import embedding, experience_service, interpretation_service, read_service


def _row(conn, text):
    row = experience_service.record_experience(conn, content=text)
    quote = text[:8]
    payload = {
        "schema": "interp-1",
        "facts": [{"text": quote, "evidence": [{"start": 0, "end": len(quote), "quote": quote}]}],
        "unknowns": [], "time": {"raw": None},
    }
    interpretation_service.create_interpretation(
        conn, experience_id=row["id"], generator_kind="manual",
        content=json.dumps(payload, ensure_ascii=False),
    )
    return row["id"]


def test_rrf_fuse_prefers_agreement():
    lexical = [{"id": "a", "content": "a"}, {"id": "b", "content": "b"}, {"id": "c", "content": "c"}]
    merged = read_service._rrf_fuse(lexical, ["c", "a", "b"], k=1)
    ids = [row["id"] for row in merged]
    assert ids[0] in ("a", "c"), "两路都靠前的应排前面"
    assert set(ids) == {"a", "b", "c"}


def test_rrf_fuse_keeps_only_known_rows():
    lexical = [{"id": "a", "content": "a"}]
    merged = read_service._rrf_fuse(lexical, ["zzz"], k=1)
    assert [row["id"] for row in merged] == ["a"]


def test_embedding_unavailable_without_model():
    assert embedding.available("") is False
    assert embedding.available(str(Path("no-such-dir"))) is False
    assert embedding.similarities("q", ["a"], "") is None


def test_retrieve_unchanged_when_embedding_disabled(db_path, monkeypatch):
    init_db(db_path)
    conn = connect(db_path)
    try:
        _row(conn, "九块九买的小耳机，外包装挺小。")
        _row(conn, "一月份买了水月索尼XM5降噪豆。")
        monkeypatch.setattr(config, "EMBED_ENABLED", False)
        rows = read_service.retrieve(conn, "耳机", limit=5)
        assert rows
    finally:
        conn.close()


def test_retrieve_falls_back_when_model_missing(db_path, monkeypatch):
    """开了开关但没有模型 → 必须退回 BM25，不能报错。"""
    init_db(db_path)
    conn = connect(db_path)
    try:
        _row(conn, "九块九买的小耳机，外包装挺小。")
        monkeypatch.setattr(config, "EMBED_ENABLED", True)
        monkeypatch.setattr(config, "EMBED_MODEL_DIR", "")
        rows = read_service.retrieve(conn, "耳机", limit=5)
        assert rows
    finally:
        conn.close()


class _FakeMatrix:
    def __matmul__(self, vector):
        return [0.5, 0.5]


class _FakeEmbedder:
    def __init__(self):
        self.corpus_calls = 0
        self.query_calls = 0

    def encode(self, texts):
        if len(texts) == 1:
            self.query_calls += 1
            return [0.25]
        self.corpus_calls += 1
        return _FakeMatrix()


def test_similarities_caches_corpus_matrix(monkeypatch):
    """同一批文档重复查询只编码一次语料（否则混合检索每次 1 秒）。"""
    from yisheng.services import embedding as embedding_module

    fake = _FakeEmbedder()
    embedding_module.clear_cache()
    monkeypatch.setattr(embedding_module, "_load", lambda model_dir: fake)
    first = embedding_module.similarities("问题", ["文档一", "文档二"], "dir")
    second = embedding_module.similarities("问题二", ["文档一", "文档二"], "dir")
    assert fake.corpus_calls == 1, "语料矩阵应被缓存"
    assert len(first) == 2 and len(second) == 2
    embedding_module.clear_cache()
    embedding_module.similarities("问题", ["文档一", "文档二"], "dir")
    assert fake.corpus_calls == 2, "clear_cache 后应重新编码"

