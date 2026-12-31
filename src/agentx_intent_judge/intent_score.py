"""Intent score: a weighted summary of the four dimensions with critical-error cap and decoupled unknowns/isolation.

Rules:
- Inside a dimension, a critical checkpoint counts `critical_multiplier` times (default 3), others 1.
- 正确 earns its weight; 错误 and 证据不足 earn 0 in the conservative primary score;
  不适用 and judge reference-isolated checkpoints (`validation_recovery=True`) are excluded from the Agent's denominator.
- `verified_score` scores only judged (正确/错误) checkpoints so missing logs / early stops are distinguishable from Agent errors.
- Cap both scores per independent critical cause, preserving raw scores for audit.
- Compare only sufficiently evidenced sessions without unresolved critical or isolated checkpoints.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentx_intent_judge.dimensions import DIMENSIONS

SCORE_PATH = Path(__file__).resolve().parent / "intent_score.json"

ALLOWED_KEYS = {
    "version",
    "weights",
    "critical_multiplier",
    "critical_error_cap",
    "additional_critical_penalty",
    "min_comparison_coverage",
    "note",
}


def load_score_config(path: Path | None = None) -> dict[str, Any]:
    path = Path(path) if path else SCORE_PATH
    if not path.is_file():
        raise ValueError(f"找不到意图识别分配置: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"意图识别分配置不是合法 JSON: {path}（{exc}）") from None
    return validate_score_config(data, source=str(path))


def validate_score_config(data: Any, *, source: str = "intent_score") -> dict[str, Any]:
    if not isinstance(data, dict) or not data.get("version"):
        raise ValueError(f"{source}: 需要 version。")
    unknown = sorted(set(data) - ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"{source}: 不认识的键 {unknown}。")
    weights = data.get("weights")
    if not isinstance(weights, dict) or set(weights) != set(DIMENSIONS):
        raise ValueError(f"{source}: weights 必须恰好包含 {list(DIMENSIONS)}。")
    if any(type(w) not in (int, float) or w <= 0 for w in weights.values()):
        raise ValueError(f"{source}: 权重必须是正数。")
    multiplier = data.get("critical_multiplier")
    if type(multiplier) not in (int, float) or multiplier < 1:
        raise ValueError(f"{source}: critical_multiplier 必须是不小于 1 的数。")
    cap = data.get("critical_error_cap")
    if cap is not None and (type(cap) not in (int, float) or cap < 0 or cap > 100):
        raise ValueError(f"{source}: critical_error_cap 必须是 0–100 之间的数或 null。")
    extra_pen = data.get("additional_critical_penalty")
    if "additional_critical_penalty" in data and (type(extra_pen) not in (int, float) or extra_pen < 0):
        raise ValueError(f"{source}: additional_critical_penalty 必须是非负数。")
    minimum = data.get("min_comparison_coverage", 0.8)
    if type(minimum) not in (int, float) or not 0 <= minimum <= 1:
        raise ValueError(f"{source}: min_comparison_coverage 必须在 0 和 1 之间。")
    return data


def _penalty_groups(items):
    """Only the additional cap penalty is per cause. Never infer cause from a shared turn alone."""
    groups = {}
    bindings = {}
    for dimension in DIMENSIONS:
        for index, cp in enumerate(items[dimension]["checkpoints"], 1):
            if cp.get("validation_recovery") or cp["status"] != "错误" or not cp.get("critical"):
                continue
            location = f"{dimension}#{index}"
            basis = tuple(sorted(set(cp.get("basis_refs") or [])))
            evidence = tuple(sorted(set(cp.get("evidence_refs") or [])))
            params = tuple(sorted(set(cp.get("parameter_refs") or [])))
            cause = cp.get("root_cause")
            cause = cause.strip() if isinstance(cause, str) else ""
            anchor = cp.get("cause_ref")
            requirement = str(cp.get("requirement") or "").strip()
            key = ("single", location)
            if not cp.get("generated_by_program") and basis and evidence and "invalid_cause_ref" not in cp:
                if cause and anchor in evidence:
                    key = ("cause", basis, cause, anchor)
                elif requirement and not cause:
                    key = ("exact", basis, evidence, params, requirement)
            # A single tool call can contain several independent wrong parameters.
            if key[0] == "cause" and params:
                bindings.setdefault(key, set()).add(params)
            group = groups.setdefault(key, {
                "cause": cause if key[0] == "cause" else requirement,
                "cause_ref": anchor if key[0] == "cause" else None,
                "method": key[0], "members": [],
            })
            group["members"].append({"checkpoint": location, "requirement": requirement,
                                     "basis_refs": list(basis), "evidence_refs": list(evidence),
                                     "parameter_refs": list(params)})
    result = []
    for key, group in groups.items():
        if len(bindings.get(key, ())) > 1:
            # Ambiguous attribution: do not merge unrelated parameter errors.
            result.extend(dict(group, method="conflicting_params", members=[m]) for m in group["members"])
        else:
            result.append(group)
    return result


def intent_score(items: dict[str, dict[str, Any]], config: dict[str, Any] | None = None) -> dict[str, Any]:
    config = config or load_score_config()
    weights, multiplier = config["weights"], config["critical_multiplier"]
    cap = config.get("critical_error_cap")
    extra_penalty = float(config.get("additional_critical_penalty", 10.0))
    # Pre-4.10 saved results may still carry program-generated directory checks.
    items = dict(items)
    items["澄清决策"] = {"checkpoints": [
        cp for cp in items["澄清决策"]["checkpoints"]
        if not cp.get("workdir_violation") and not (
            cp.get("generated_by_program") and cp.get("requirement") == "成果和中间产物应写在工作目录内")
    ]}
    groups = _penalty_groups(items)
    dimensions: dict[str, Any] = {}
    critical_error_count = 0
    critical_unknown_count = 0
    isolated_checkpoint_count = 0
    total_applicable_cp_weight = 0.0
    total_verified_cp_weight = 0.0

    for name in DIMENSIONS:
        earned = total = 0.0
        verified_earned = verified_total = 0.0
        dim_isolated = 0
        counts = {"正确": 0, "错误": 0, "证据不足": 0, "不适用": 0}
        for cp in items[name]["checkpoints"]:
            if cp.get("validation_recovery"):
                dim_isolated += 1
                isolated_checkpoint_count += 1
                continue
            status = cp["status"]
            counts[status] = counts.get(status, 0) + 1
            if status == "不适用":
                continue
            w = float(multiplier if cp.get("critical") else 1)
            total += w
            total_applicable_cp_weight += w
            if status in ("正确", "错误"):
                verified_total += w
                total_verified_cp_weight += w
            if status == "正确":
                earned += w
                verified_earned += w
            elif status == "错误" and cp.get("critical"):
                critical_error_count += 1
            elif status == "证据不足" and cp.get("critical"):
                critical_unknown_count += 1
        dimensions[name] = {
            "weight": weights[name],
            "counts": counts,
            "isolated_count": dim_isolated,
            "checkpoint_weight_earned": earned,
            "checkpoint_weight_total": total,
            "verified_weight_earned": verified_earned,
            "verified_weight_total": verified_total,
            "score": round(100 * earned / total, 1) if total else None,
            "verified_score": round(100 * verified_earned / verified_total, 1) if verified_total else None,
        }

    scored = {n: d for n, d in dimensions.items() if d["score"] is not None}
    used = sum(d["weight"] for d in scored.values())
    raw_score = round(sum(d["weight"] * d["score"] for d in scored.values()) / used, 1) if used else None

    v_scored = {n: d for n, d in dimensions.items() if d["verified_score"] is not None}
    v_used = sum(d["weight"] for d in v_scored.values())
    verified_score = round(sum(d["weight"] * d["verified_score"] for d in v_scored.values()) / v_used, 1) if v_used else None

    final_score = raw_score
    gate = None
    effective_cap = None
    if raw_score is not None and critical_error_count > 0 and cap is not None:
        effective_cap = round(max(0.0, float(cap) - (len(groups) - 1) * extra_penalty), 1)
        if raw_score > effective_cap:
            final_score = effective_cap
            gate = "critical_error_cap"

    ev_cov = round(total_verified_cp_weight / total_applicable_cp_weight, 3) if total_applicable_cp_weight else None
    verified_final = verified_score
    if verified_score is not None and effective_cap is not None:
        verified_final = min(verified_score, effective_cap)
    unknowns = sum(d["counts"]["证据不足"] for d in dimensions.values())
    # Align the evidence share with the four-dimensional weighting of the score.
    coverage = sum(d["weight"] * d["verified_weight_total"] / d["checkpoint_weight_total"]
                   for d in scored.values()) / used if used else None
    state = ("not_applicable" if not used else "no_evidence" if not v_used else
             "partial" if unknowns else "complete")
    minimum = config.get("min_comparison_coverage", 0.8)
    exclusions = []
    if verified_final is None:
        exclusions.append("无已核实项")
    if coverage is not None and coverage < minimum:
        exclusions.append("证据覆盖不足")
    if critical_unknown_count:
        exclusions.append("关键项未决")
    if isolated_checkpoint_count:
        exclusions.append("引用隔离")
    return {
        "score": final_score,
        "raw_score": raw_score,
        "verified_score": verified_score,
        "verified_final_score": verified_final,
        "evidence_state": state,
        "min_comparison_coverage": minimum,
        "comparison_exclusions": exclusions,
        "comparison_score": None if exclusions else verified_final,
        "unknown_count": unknowns,
        "dimension_weighted_coverage": round(coverage, 6) if coverage is not None else None,
        "critical_cause_count": len(groups),
        "critical_error_groups": groups,
        "deduplicated_error_count": critical_error_count - len(groups),
        "evidence_weight_coverage": ev_cov,
        "gate": gate,
        "effective_cap": effective_cap,
        "critical_error_count": critical_error_count,
        "critical_unknown_count": critical_unknown_count,
        "has_critical_unknown": critical_unknown_count > 0,
        "isolated_checkpoint_count": isolated_checkpoint_count,
        "dimensions": dimensions,
        "weights": dict(weights),
        "weight_coverage": round(used / sum(weights.values()), 3),
        "unscored_dimensions": [n for n in DIMENSIONS if n not in scored],
        "unknown_counts_as_zero": True,
        "critical_multiplier": multiplier,
        "critical_error_cap": cap,
        "score_config_version": config["version"],
        "label_zh": f"意图识别分（未校准）不是准确率。关键项按 {multiplier} 倍计权，追加封顶按独立原因计算。保守分对证据不足计零，核实分只统计已判定项。",
    }
