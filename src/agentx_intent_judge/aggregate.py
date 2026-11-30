# Legacy v1-v4 aggregation only. Current v5 uses intent.py.
"""Overall verdict: hard gate + weighted score. Computed by the program, never by the model.

1. A gate item (default: 任务识别) that fails means the intent was wrong: 不通过, whatever else passed.
2. A gate item that cannot be judged (and none failed): 无法判定.
3. Otherwise the weighted items (default: 澄清, 参数沿用, 结果达成) give a 0-100 score. 通过 scores 1,
   不通过 scores 0, 无法判定 is left out of the denominator. The score maps to a label by two thresholds.

Weights and thresholds live in scoring.json (packaged default) or a file passed with --scoring, and
are copied into every conclusion so a result always says which scoring produced it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentx_intent_judge.constants import ITEM_NAMES

DEFAULT_SCORING_PATH = Path(__file__).resolve().parent / "scoring.json"
SCORING_KEYS = {"version", "gate_items", "weights", "pass_threshold", "partial_threshold"}
METHOD = "gate_weighted"


def load_scoring(path: Path | None = None) -> dict[str, Any]:
    path = Path(path) if path else DEFAULT_SCORING_PATH
    if not path.is_file():
        raise ValueError(f"找不到评分配置文件: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"评分配置不是合法 JSON: {path}（{exc}）") from None
    return validate_scoring(data, source=str(path))


def validate_scoring(data: Any, *, source: str = "scoring") -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError(f"{source}: 顶层必须是 JSON 对象。")
    unknown = sorted(set(data) - SCORING_KEYS)
    missing = sorted(SCORING_KEYS - set(data))
    if unknown or missing:
        raise ValueError(f"{source}: 不认识的键 {unknown}，缺少的键 {missing}。")
    gates, weights = data["gate_items"], data["weights"]
    if not isinstance(gates, list) or not isinstance(weights, dict) or not weights:
        raise ValueError(f"{source}: gate_items 必须是数组，weights 必须是非空对象。")
    bad = [n for n in [*gates, *weights] if n not in ITEM_NAMES]
    if bad:
        raise ValueError(f"{source}: 不是评判项: {bad}。可用: {list(ITEM_NAMES)}")
    if set(gates) & set(weights):
        raise ValueError(f"{source}: 同一项不能既是必过项又是计分项。")
    if any(not isinstance(w, (int, float)) or isinstance(w, bool) or w <= 0 for w in weights.values()):
        raise ValueError(f"{source}: 权重必须是正数。")
    low, high = data["partial_threshold"], data["pass_threshold"]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (low, high)) or not 0 <= low <= high <= 100:
        raise ValueError(f"{source}: 需要 0 <= partial_threshold <= pass_threshold <= 100。")
    return data


def compute(items: dict[str, dict[str, Any]], scoring: dict[str, Any]) -> dict[str, Any]:
    gates: list[str] = scoring["gate_items"]
    weights: dict[str, float] = scoring["weights"]
    verdicts = {name: items[name]["verdict"] for name in ITEM_NAMES}

    judged = {n: w for n, w in weights.items() if verdicts[n] in ("通过", "不通过")}
    earned = sum(w for n, w in judged.items() if verdicts[n] == "通过")
    score = round(100 * earned / sum(judged.values()), 1) if judged else None
    coverage = {"judged": len(judged), "total": len(weights)}
    breakdown = [
        {"item": n, "role": "gate", "verdict": verdicts[n]} for n in gates
    ] + [
        {"item": n, "role": "weighted", "weight": w, "verdict": verdicts[n]} for n, w in weights.items()
    ]
    evidence = [f"{n}={verdicts[n]}（必过项）" for n in gates] + [f"{n}={verdicts[n]}（权重 {w}）" for n, w in weights.items()]

    failed = [g for g in gates if verdicts[g] == "不通过"]
    unknown = [g for g in gates if verdicts[g] == "无法判定"]
    weak = [n for n in weights if verdicts[n] == "不通过"]
    if failed:
        verdict, score = "不通过", 0.0  # intent was wrong: the weighted items cannot make up for it
        reason = f"必过项不通过：{'、'.join(failed)}。这是意图认错，不看其他项。"
    elif unknown:
        verdict, score = "无法判定", None  # a score from the remaining items alone would mislead
        reason = f"必过项无法判定：{'、'.join(unknown)}。总评不能当成完整结论，不给得分。"
    elif score is None:
        verdict = "通过"
        reason = "必过项通过；计分项都无法判定，没有得分。"
    else:
        if score >= scoring["pass_threshold"]:
            verdict = "通过"
        elif score >= scoring["partial_threshold"]:
            verdict = "部分通过"
        else:
            verdict = "不通过"
        reason = f"必过项通过；加权得分 {score}（可判定 {coverage['judged']}/{coverage['total']} 项）。"
        if weak:
            reason += f" 不通过的计分项：{'、'.join(weak)}。"
        if verdict == "部分通过":
            reason += " 意图类型是对的，不是意图认错。"
    return {
        "verdict": verdict,
        "reason": reason,
        "evidence": evidence,
        "score": score,
        "coverage": coverage,
        "method": METHOD,
        "scoring_version": scoring["version"],
        "gate_items": list(gates),
        "weights": dict(weights),
        "thresholds": {"pass": scoring["pass_threshold"], "partial": scoring["partial_threshold"]},
        "breakdown": breakdown,
    }
