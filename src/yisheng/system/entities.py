"""F18 实体消解（第一版）：把"同一个东西"从同名匹配升级为可证据化的判定。

三条原则：
* 只产**候选**（`same_object_candidate` 等），永不自动 confirmed；
* 每条判断都带证据（哪篇、哪个词、什么属性冲突）；
* 主库不动：实体表在侧库，可整表重建。

判定顺序（先强后弱）：
1. 共享实体（同型号名）           → same_object_candidate（高置信）
2. 同类型、型号不同、属性冲突     → different_object（有冲突证据）
3. 同类型、型号不同、无冲突证据   → unconfirmable
4. 同月 + 同动作                   → same_event_candidate
5. 其余                            → unknown
"""

from __future__ import annotations

import json
import re
from typing import Any

from yisheng.system import entity_rules, sql, type_rules

NUMBERS = re.compile(r"\d+(?:\.\d+)?")
ACTIONS = ("买", "购", "换", "升级", "去", "看", "试", "装", "改", "修", "拍", "读", "写",
           "吃", "喝", "学", "考", "培训", "旅行", "开车", "跑")
MONTHS = re.compile(r"(十[一二]?|[一二三四五六七八九]|1[0-2]|\d)月")


def _normalize(name: str) -> str:
    return re.sub(r"\s+", "", name).casefold()


_BAD_CHARS = set("年月日元块米克个只件次天条件号后前第共约超近多少")
_BAD_DIGITS = re.compile(r"\d{6,}")
_DATE_SUFFIX = "年月日时分秒期"


def _safe_numbers(text: str) -> set[str]:
    """只留"像属性"的数字：2–6 位、不是日期、不是序号。"""
    found = set()
    for match in NUMBERS.finditer(text):
        value = match.group(0)
        if not 2 <= len(value) <= 6:
            continue
        if value.startswith("0") and len(value) > 1:
            continue
        if "." in value:
            continue
        tail = text[match.end():match.end() + 1]
        if tail in _DATE_SUFFIX:
            continue
        head = text[max(0, match.start() - 1):match.start()]
        if head == "第":
            continue
        found.add(value)
    return found


def _models(text: str) -> list[dict]:
    found = []
    for name, start, end in entity_rules.lexical_candidates(text):
        if len(name) < 3 or len(name) > 10:
            continue
        if not any(ch.isdigit() for ch in name):
            continue
        if not (any(ch.isupper() for ch in name) or any("\u4e00" <= ch <= "\u9fff" for ch in name)):
            continue
        if name[0].isdigit():
            continue
        if any(ch in _BAD_CHARS for ch in name):
            continue
        if _BAD_DIGITS.search(name):
            continue
        found.append({"name": name, "span": [start, end], "quote": name})
    return found


def _months(text: str) -> set[str]:
    return {match.group(0) for match in MONTHS.finditer(text)}


def _actions(text: str) -> set[str]:
    return {word for word in ACTIONS if word in text}


def _types(text: str) -> set[str]:
    return {word for word in type_rules.SEED_TYPES if word in text}


def build(conn: Any, sysconn: Any, *, limit: int = 500) -> dict:
    """扫全库，建立 实体 + 提及。"""
    rows = conn.execute(sql.get("exp.all_contents")).fetchall()[:limit]
    entities: dict[str, dict] = {}
    for row in rows:
        text = str(row["content"])
        for model in _models(text):
            key = _normalize(model["name"])
            entry = entities.setdefault(
                key,
                {"canonical": model["name"], "type": "object", "mentions": []},
            )
            entry["mentions"].append(
                {"experience_id": row["id"], **model}
            )
    for key, entry in entities.items():
        entity_id = f"ent_{key}"
        sysconn.execute(
            sql.get("entity.upsert"),
            {"entity_id": entity_id, "canonical": entry["canonical"], "type": entry["type"]},
        )
        for mention in entry["mentions"]:
            sysconn.execute(
                sql.get("entity.mention_upsert"),
                {
                    "entity_id": entity_id,
                    "experience_id": mention["experience_id"],
                    "name": mention["name"],
                    "start": mention["span"][0],
                    "end": mention["span"][1],
                },
            )
    return {"entities": len(entities), "mentions": sum(len(item["mentions"]) for item in entities.values())}


def build_from_interpretations(conn: Any, sysconn: Any, *, limit: int = 500) -> dict:
    """从当前解释的 `entities` 建库（带逐字证据校验）。

    为什么不用正则：正则会把"死亡后50年"截成"亡后50"（见 F18 第一版文档）。
    解释里的实体是模型从原文抽的，且每条带 evidence 区间，可以逐字校验。
    """
    rows = conn.execute(sql.get("audit.interpretation_entities")).fetchall()[:limit]
    created: dict[str, dict] = {}
    for row in rows:
        content = conn.execute(
            sql.get("assoc.experience_by_id"), {"id": row["experience_id"]}
        ).fetchone()
        if content is None:
            continue
        text = str(content["content"])
        try:
            payload = json.loads(row["content"])
        except (TypeError, ValueError):
            continue
        for entity in payload.get("entities") or []:
            name = str(entity.get("name") or "").strip()
            if len(name) < 2 or len(name) > 20:
                continue
            key = _normalize(name)
            entry = created.setdefault(key, {"canonical": name, "type": str(entity.get("type") or "other"), "mentions": []})
            for evidence in entity.get("evidence") or []:
                start, end = evidence.get("start"), evidence.get("end")
                quote = evidence.get("quote")
                if not (isinstance(start, int) and isinstance(end, int) and isinstance(quote, str)):
                    continue
                if text[start:end] != quote:
                    continue
                entry["mentions"].append(
                    {"experience_id": row["experience_id"], "name": name, "start": start, "end": end}
                )
    for key, entry in created.items():
        entity_id = f"ent_{key}"
        sysconn.execute(
            sql.get("entity.upsert"),
            {"entity_id": entity_id, "canonical": entry["canonical"], "type": entry["type"]},
        )
        seen = set()
        for mention in entry["mentions"]:
            if (mention["experience_id"], mention["name"]) in seen:
                continue
            seen.add((mention["experience_id"], mention["name"]))
            sysconn.execute(
                sql.get("entity.mention_upsert"),
                {
                    "entity_id": entity_id,
                    "experience_id": mention["experience_id"],
                    "name": mention["name"],
                    "start": mention["start"],
                    "end": mention["end"],
                },
            )
    return {
        "entities": len(created),
        "mentions": sum(len(item["mentions"]) for item in created.values()),
    }


def entities_of(sysconn: Any, experience_id: str) -> list[dict]:
    rows = sysconn.execute(sql.get("entity.by_experience"), {"experience_id": experience_id}).fetchall()
    return [dict(row) for row in rows]


def verdict(conn: Any, sysconn: Any, left: str, right: str) -> dict:
    """判断两篇经历的关系（只给候选 + 证据）。"""
    contents = {}
    for experience_id in (left, right):
        row = conn.execute(sql.get("assoc.experience_by_id"), {"id": experience_id}).fetchone()
        if row is None:
            return {"relation": "unknown", "confidence": "low", "evidence": ["经历不存在"]}
        contents[experience_id] = str(row["content"])

    left_entities = {row["name"].casefold() for row in entities_of(sysconn, left)}
    right_entities = {row["name"].casefold() for row in entities_of(sysconn, right)}
    shared = left_entities & right_entities
    if shared:
        return {
            "relation": "same_object_candidate",
            "confidence": "high",
            "evidence": [f"共享实体：{sorted(shared)[0]}"],
        }

    left_text, right_text = contents[left], contents[right]
    left_types, right_types = _types(left_text), _types(right_text)
    shared_types = left_types & right_types
    if shared_types and left_entities and right_entities:
        left_numbers = _safe_numbers(left_text)
        right_numbers = _safe_numbers(right_text)
        conflicts = sorted(left_numbers ^ right_numbers)[:5] if (left_numbers and right_numbers) else []
        if conflicts:
            return {
                "relation": "different_object",
                "confidence": "medium",
                "evidence": [
                    f"同类型 {sorted(shared_types)[0]} 但型号不同",
                    f"数字不一致：{', '.join(conflicts)}",
                ],
            }
        return {
            "relation": "unconfirmable",
            "confidence": "low",
            "evidence": [f"同类型 {sorted(shared_types)[0]}，型号不同但无冲突证据"],
        }
    if shared_types:
        return {
            "relation": "unconfirmable",
            "confidence": "low",
            "evidence": [f"同类型 {sorted(shared_types)[0]}，缺少型号证据"],
        }

    shared_months = _months(left_text) & _months(right_text)
    shared_actions = _actions(left_text) & _actions(right_text)
    if shared_months and shared_actions and shared_types:
        return {
            "relation": "same_event_candidate",
            "confidence": "medium",
            "evidence": [
                f"同月：{sorted(shared_months)[0]}",
                f"同动作：{sorted(shared_actions)[0]}",
            ],
        }
    return {"relation": "unknown", "confidence": "low", "evidence": ["无共同实体/类型/时间"]}


def counts(sysconn: Any) -> dict[str, int]:
    row = sysconn.execute(sql.get("entity.counts")).fetchone()
    return {"entities": int(row["e"] or 0), "mentions": int(row["m"] or 0)}


__all__ = ["build", "build_from_interpretations", "counts", "entities_of", "verdict"]
