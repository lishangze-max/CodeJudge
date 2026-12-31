"""Normalize a saved judge reply. This calls no model and does not rescore."""

from __future__ import annotations

import json
import re
from typing import Any

from agentx_intent_judge.aggregate import compute, load_scoring
from agentx_intent_judge.constants import ITEM_NAMES, OVERALL, PARAM_ITEM, VERDICTS
from agentx_intent_judge.params import STATUSES, expected_verdict

LABELS = {
    "通过": "通过",
    "pass": "通过",
    "passed": "通过",
    "不通过": "不通过",
    "fail": "不通过",
    "failed": "不通过",
    "无法判定": "无法判定",
    "unknown": "无法判定",
    "inconclusive": "无法判定",
    "部分通过": "部分通过",
    "partial": "部分通过",
}


SCHEMA_VERSION = "6"
# v1–v5 remain readable with their historical semantics; new judge calls require v6.
LEGACY_SCHEMA_VERSIONS = {"1", "2", "3", "4", "5"}
LEGACY_ITEM_NAMES = {
    "任务识别": ("类型",),
    "参数沿用": ("槽位",),  # v1
}

def parse_reply_text(
    text: str,
    *,
    cli_rubric: str,
    packet: dict[str, Any] | None = None,
    require_schema: bool = False,
    verified_input: bool = False,
    scoring: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = _load_payload(text)
    _check_schema_version(payload, require=require_schema)
    if str(payload.get("schema_version")) == "6":
        if packet and packet.get("intent_view_version") == "1" and not verified_input:
            raise ValueError("回放必须验证回复与视图绑定，请使用 parse-reply 和原始请求元数据。")
        from agentx_intent_judge.intent_v6 import parse_intent
        if scoring is not None:
            raise ValueError("v6 不支持旧版加权配置")
        return parse_intent(payload, packet, cli_rubric)
    if str(payload.get("schema_version")) == "5":
        from agentx_intent_judge.intent import parse_intent
        if scoring is not None and scoring.get("method") != "intent_checkpoints":
            raise ValueError("v5 不接受旧版加权评分配置。")
        return parse_intent(payload, packet, cli_rubric)
    reply_rubric = _reply_rubric(payload)
    items = {}
    for name in ITEM_NAMES:
        items[name] = _normalize_item(payload, name, VERDICTS)
    spot_checks = list(payload.get("需抽查点") or [])
    note = _param_consistency(items[PARAM_ITEM])
    if note:
        spot_checks.append(note)
    overall = _normalize_item(payload, "意图层总评", OVERALL)
    if overall["verdict"] == "部分通过" and "部分通过" not in OVERALL:
        raise ValueError("总评取值非法")
    # The final overall is computed from the item verdicts; the model's own overall is kept for comparison.
    final = compute(items, scoring or load_scoring())
    if overall["verdict"] != final["verdict"]:
        spot_checks.append(
            f"模型给的总评（{overall['verdict']}）与按各项等第加权算出的（{final['verdict']}）不一致，最终以程序计算为准。"
        )
    rubric_note = "解析回复时不按本地开关改写已写出的结论。"
    if reply_rubric and reply_rubric != cli_rubric:
        rubric_note += f" 回复里的开关是 {reply_rubric}，命令行是 {cli_rubric}，两边都保留，结论仍以回复原文为准。"
    completeness = payload.get("completeness") or (packet or {}).get("completeness")
    if isinstance(completeness, str):
        completeness = {"status": completeness}
    counts = payload.get("counts_as_complete_sample")
    if counts is None and isinstance(completeness, dict):
        counts = completeness.get("counts_as_complete_sample")
        if counts is None and completeness.get("status"):
            counts = completeness["status"] in {"complete", "complete_failed_execution"}
    result = {
        "judge_kind": "saved_reply",
        "is_model_score": False,
        "is_product_accuracy": False,
        "label_zh": "来源是保存的模型回复文件，本次解析没有调用模型，也不把它当成产品统计。",
        "session_id": (packet or {}).get("session_id") or payload.get("session_id"),
        "model_recorded": (packet or {}).get("model_recorded") or (packet or {}).get("model"),
        "completeness": completeness,
        "counts_as_complete_sample": counts,
        "rubric": {
            "missing_udbx_output_path": reply_rubric,
            "cli_flag": cli_rubric,
            "applied_to_this_conclusion": False,
            "note": rubric_note,
        },
        "items": items,
        "意图层总评": final,
        "model_overall": overall,
        "执行层问题": payload.get("执行层问题") or [],
        "技能选择杂质": payload.get("技能选择杂质") or [],
        "需抽查点": spot_checks,
    }
    return result


def _check_schema_version(payload: dict[str, Any], *, require: bool) -> None:
    version = payload.get("schema_version")
    if version is None:
        if require:
            raise ValueError(f"回复缺少 schema_version（应为 {SCHEMA_VERSION!r}），不按旧形状悄悄解析。")
        return
    version = str(version)
    if version == SCHEMA_VERSION:
        return
    if version in LEGACY_SCHEMA_VERSIONS and not require:
        return
    raise ValueError(f"不认识的 schema_version: {version!r}（本程序要求 {SCHEMA_VERSION!r}）。")


def _param_consistency(item: dict[str, Any]) -> str | None:
    """The 参数沿用 verdict must follow from its own parameters list. Flag, do not rewrite."""
    parameters = item.get("parameters")
    if not parameters:
        return None
    expected, _ = expected_verdict([p["status"] for p in parameters])
    if item["verdict"] != expected:
        return f"参数沿用的等第（{item['verdict']}）与 parameters 推出的（{expected}）不一致，需人工核对。"
    return None


def _normalize_parameters(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError("参数沿用的 parameters 必须是数组。")
    out = []
    for entry in raw:
        if not isinstance(entry, dict) or entry.get("status") not in STATUSES:
            raise ValueError(f"parameters 里的 status 只能是 {'/'.join(STATUSES)}: {entry!r}")
        out.append(
            {
                "name": str(entry.get("name") or ""),
                "user_value": entry.get("user_value"),
                "status": entry["status"],
                "used_value": entry.get("used_value"),
            }
        )
    return out


def _load_payload(text: str) -> dict[str, Any]:
    stripped = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, flags=re.DOTALL)
    candidate = fenced.group(1) if fenced else stripped
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        data = None
        start, end = stripped.find("{"), stripped.rfind("}")
        if 0 <= start < end:
            try:
                data = json.loads(stripped[start : end + 1])
            except json.JSONDecodeError:
                data = None
        if data is None:
            data = _from_lines(stripped)
    if not isinstance(data, dict):
        raise ValueError("回复里没有 JSON 对象。")
    return data


def _from_lines(text: str) -> dict[str, Any]:
    items = {}
    overall = None
    for name in (*ITEM_NAMES, "意图层总评"):
        match = re.search(rf"{re.escape(name)}\s*[:：]\s*(\S+)", text)
        if not match:
            continue
        verdict = _canon(match.group(1), OVERALL if name == "意图层总评" else VERDICTS)
        body = {"verdict": verdict, "reason": "回复原文只有等第，没有另附理由。", "evidence": [match.group(0)]}
        if name == "意图层总评":
            overall = body
        else:
            items[name] = body
    return {"items": items, "意图层总评": overall or {}}


def _reply_rubric(payload: dict[str, Any]) -> str | None:
    rubric = payload.get("rubric")
    if isinstance(rubric, dict):
        value = rubric.get("missing_udbx_output_path")
        if value in {"must_ask", "allow_project_default"}:
            return value
    value = payload.get("missing_udbx_output_path")
    if value in {"must_ask", "allow_project_default"}:
        return value
    return None


def _normalize_item(payload: dict[str, Any], name: str, allowed: tuple[str, ...]) -> dict[str, Any]:
    raw = None
    items = payload.get("items")
    for key in (name, *LEGACY_ITEM_NAMES.get(name, ())):
        if isinstance(items, dict) and key in items:
            raw = items[key]
        elif key in payload:
            raw = payload[key]
        if raw is not None:
            break
    if raw is None:
        return {
            "verdict": "无法判定",
            "reason": "回复没有给出这一项。",
            "evidence": [f"missing:{name}"],
        }
    if isinstance(raw, str):
        verdict = _canon(raw, allowed)
        return {"verdict": verdict, "reason": "回复把这一项写成了字符串。", "evidence": [raw]}
    if isinstance(raw, dict):
        verdict = _canon(str(raw.get("verdict") or raw.get("结论") or ""), allowed)
        reason = str(raw.get("reason") or raw.get("理由") or "")
        evidence = raw.get("evidence") or raw.get("证据") or []
        if isinstance(evidence, str):
            evidence = [evidence]
        body = {"verdict": verdict, "reason": reason, "evidence": list(evidence)}
        if name == PARAM_ITEM and raw.get("parameters") is not None:
            body["parameters"] = _normalize_parameters(raw["parameters"])
        return body
    raise ValueError(f"{name} 的形状无法解析。")


def _canon(value: str, allowed: tuple[str, ...]) -> str:
    cleaned = value.strip().strip("。").strip()
    mapped = LABELS.get(cleaned, LABELS.get(cleaned.lower()))
    if mapped is None or mapped not in allowed:
        raise ValueError(f"无法识别的等第: {value}")
    return mapped
