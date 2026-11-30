"""Intent score: a weighted summary of the four dimensions. It supplements the verdict and never replaces it.

Rules (chosen by the project owner):
- Inside a dimension, a critical checkpoint counts `critical_multiplier` times (default 3), others 1.
- 正确 earns its weight; 错误 and 证据不足 earn 0 (unknown counts against, so the score is the conservative low value);
  不适用 is left out. A dimension with nothing but 不适用 is not scored and its weight is shared by the others.
- Any critical 错误 gates the score to 0. The ungated figure stays visible as `raw_score`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCORE_PATH = Path(__file__).resolve().parent / "intent_score.json"
DIMENSIONS = ("任务目标", "对象绑定", "约束理解", "澄清决策")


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
    unknown = sorted(set(data) - {"version", "weights", "critical_multiplier", "bands", "note"})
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
    bands = data.get("bands")
    if not isinstance(bands, dict) or set(bands) != {"pass", "partial", "calibrated"}:
        raise ValueError(f"{source}: bands 必须恰好包含 pass、partial、calibrated。")
    if type(bands["calibrated"]) is not bool:
        raise ValueError(f"{source}: bands.calibrated 必须是布尔值。")
    low, high = bands["partial"], bands["pass"]
    if not all(type(v) in (int, float) for v in (low, high)) or not 0 <= low <= high <= 100:
        raise ValueError(f"{source}: 需要 0 <= bands.partial <= bands.pass <= 100。")
    return data


def intent_score(items: dict[str, dict[str, Any]], config: dict[str, Any] | None = None) -> dict[str, Any]:
    config = config or load_score_config()
    weights, multiplier = config["weights"], config["critical_multiplier"]
    dimensions: dict[str, Any] = {}
    critical_error = False
    for name in DIMENSIONS:
        earned = total = 0.0
        counts = {"正确": 0, "错误": 0, "证据不足": 0, "不适用": 0}
        for cp in items[name]["checkpoints"]:
            status = cp["status"]
            counts[status] = counts.get(status, 0) + 1
            if status == "不适用":
                continue
            w = multiplier if cp.get("critical") else 1
            total += w
            if status == "正确":
                earned += w
            if status == "错误" and cp.get("critical"):
                critical_error = True
        dimensions[name] = {
            "weight": weights[name], "counts": counts, "checkpoint_weight_earned": earned,
            "checkpoint_weight_total": total, "score": round(100 * earned / total, 1) if total else None,
        }
    scored = {n: d for n, d in dimensions.items() if d["score"] is not None}
    used = sum(d["weight"] for d in scored.values())
    raw = round(sum(d["weight"] * d["score"] for d in scored.values()) / used, 1) if used else None
    return {
        "score": 0.0 if (critical_error and raw is not None) else raw,
        "raw_score": raw,
        "gate": "critical_error" if critical_error else None,
        "dimensions": dimensions,
        "weights": dict(weights),
        "weight_coverage": round(used / sum(weights.values()), 3),
        "unscored_dimensions": [n for n in DIMENSIONS if n not in scored],
        "unknown_counts_as_zero": True,
        "bands": dict(config["bands"]),
        "critical_multiplier": multiplier,
        "score_config_version": config["version"],
        "label_zh": "意图识别分（未校准）：不是准确率；有关键错误记 0 分，证据不足按错处理。分档阈值也未校准。必须与总评一起看。",
    }
