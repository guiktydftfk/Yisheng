"""证据充分性判定（B 方案，2026-12-14）。

模型只做两件事，**不写答案**：
1. 把问题拆成它真正要求的属性/关系槽位（slots）；
2. 判断给定证据是否足以回答（sufficient / insufficient / uncertain）。

硬约束（靠代码兜底，不靠提示词）：
- 模型只看到证据包里的**引文**（编号 + 引文），看不到原文全文；
- 输出必须是 JSON，schema 不合规 / 解析失败 → 返回 None，调用方回退原逻辑；
- 回答文本仍由模板 + 逐字引文生成，模型不产出答案；
- 判定只用于**收紧**：规则本来会作答时，模型说 insufficient/uncertain 才降级；
  规则已经拒答/不确定时，不因模型说 sufficient 而放宽。

与 `answer_service.py` 的关系：那个是第③段"组织语言"；这里是判定"够不够答"，
两者都遵循"模型不能越过证据"的原则。
"""

from __future__ import annotations

import json
from typing import Any

from .. import config
from ..llm.provider import LLMRequest

SYSTEM = (
    "你是记忆系统的证据判定器。你只做三件事："
    "1) 把问题拆成它真正要求的属性/关系槽位；"
    "2) 判断给定证据是否足以回答；"
    "3) 指出缺什么。"
    "你不写答案，不使用证据之外的知识。只输出 JSON。"
)

TEMPLATE = """问题：{query}

证据（编号 : 原文引文）：
{evidence}

要求：
1. 只依据上面的证据，不要使用你自己的知识；
2. slots：把问题真正在问的东西拆出来（一个或几个），kind 只能取
   name/date/count/duration/outcome/location/identity/attribute/other，target 用中文写；
3. verdict 只能取：
   - sufficient：证据能直接回答问题（即使不如问题问得那么细，足以作答就算 sufficient）；
   - insufficient：证据里完全没有回答问题所需的信息；
   - uncertain：证据互相矛盾、本身是猜测、或需要比较的两边缺了一边；
4. used：支撑判断的证据编号（数组）；只要用到证据就填上；
5. missing：insufficient 时用中文写缺什么；
6. reason：一句中文具体理由，不要照抄本示例；
7. 只输出 JSON，不要解释：
{{"slots":[{{"kind":"name","target":"具体问的属性"}}],"verdict":"sufficient","used":[1],"missing":[],"reason":"具体理由"}}
"""

VERDICT = ("sufficient", "insufficient", "uncertain")
SLOT_KINDS = ("name", "date", "count", "duration", "outcome", "location", "identity", "attribute", "other")
# 用户可见的中文标签（模型有时把 kind 当 missing 返回）
KIND_LABELS = {
    "name": "名称", "date": "日期", "count": "数量", "duration": "时长",
    "outcome": "结果", "location": "地点", "identity": "同一性",
    "attribute": "属性", "other": "信息",
}


def _parse(raw: str) -> dict[str, Any] | None:
    """从模型输出里取 JSON；任何不合规都返回 None（调用方回退）。"""
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(raw[start : end + 1])
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    verdict = payload.get("verdict")
    if verdict not in VERDICT:
        return None
    slots = payload.get("slots")
    if not isinstance(slots, list):
        return None
    clean_slots: list[dict[str, str]] = []
    for slot in slots:
        if not isinstance(slot, dict):
            return None
        kind = slot.get("kind")
        if kind not in SLOT_KINDS:
            kind = "other"
        clean_slots.append({"kind": kind, "target": str(slot.get("target") or "")[:60]})
    used_raw = payload.get("used")
    used = (
        [int(value) for value in used_raw]
        if isinstance(used_raw, list) and all(isinstance(value, int) for value in used_raw)
        else []
    )
    missing_raw = payload.get("missing")
    missing = (
        [KIND_LABELS.get(str(value)[:40], str(value)[:40]) for value in missing_raw]
        if isinstance(missing_raw, list)
        else []
    )
    reason = str(payload.get("reason") or "")[:120]
    # 拒收照抄示例/空泛占位（v1 prompt 实测出现过 "一句话"）
    placeholders = {"一句话", "具体理由", "...", "具体问的属性"}
    if not reason.strip() or reason.strip() in placeholders:
        return None
    if any(slot["target"].strip() in placeholders for slot in clean_slots):
        return None
    if any(item.strip() in placeholders for item in missing):
        return None
    return {
        "slots": clean_slots,
        "verdict": verdict,
        "used": used,
        "missing": missing,
        "reason": reason,
    }


def build_prompt(query: str, citations: list[dict[str, Any]]) -> str:
    """构造 judge 的 user prompt（问题 + 引文窗口）。"""
    lines = []
    for index, citation in enumerate(citations[: config.LLM_JUDGE_MAX_EVIDENCE], 1):
        quote = str(citation.get("quote") or "").replace("\n", " ")[:200]
        lines.append(f"{index} : {quote}")
    return TEMPLATE.format(query=query, evidence="\n".join(lines))


def _is_certified(model: str) -> bool:
    """未通过能力认证的模型不得到 judge 角色（2026-12-30）。

    ``*`` 仅用于开发绕过；空名单 = 全部拒绝。
    """
    certified = config.LLM_JUDGE_CERTIFIED
    if "*" in certified:
        return True
    return bool(model) and model in certified


def judge(provider: Any, *, query: str, citations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """调用模型判定证据是否充分。失败/不可用/解析不合法/未认证 → None。"""
    if provider is None or not citations:
        return None
    # 尽量在调用前用 provider/配置的模型名挡掉未认证模型；调用后再按 result.model 复核。
    hint = str(getattr(provider, "model", "") or config.LLM_MODEL_NAME or "")
    if hint and not _is_certified(hint):
        return None
    prompt = build_prompt(query, citations)
    try:
        result = provider.generate(
            LLMRequest(system=SYSTEM, user=prompt, max_tokens=300, temperature=0.0)
        )
    except Exception:  # noqa: BLE001 - 判定失败就走原逻辑
        return None
    parsed = _parse(getattr(result, "text", ""))
    if parsed is None:
        return None
    model = str(getattr(result, "model", ""))
    if not _is_certified(model):
        return None
    limit = min(len(citations), config.LLM_JUDGE_MAX_EVIDENCE)
    parsed["used"] = [number for number in parsed["used"] if 1 <= number <= limit]
    # 说 sufficient 却没给任何合法证据编号 → 不可信，按 insufficient 处理
    if parsed["verdict"] == "sufficient" and not parsed["used"]:
        parsed["verdict"] = "insufficient"
        parsed["reason"] = parsed["reason"] or "sufficient_without_evidence"
    parsed["model"] = model
    parsed["prompt_version"] = config.LLM_JUDGE_PROMPT_VERSION
    return parsed


__all__ = ["build_prompt", "judge"]
