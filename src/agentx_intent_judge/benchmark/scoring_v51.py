"""Score already adjudicated checkpoints. No model calls, inference or legacy caps."""
from collections import Counter
from fractions import Fraction
from math import ceil

from ..audit import digest
from .gold import DIMENSIONS, effective_weights, load_config, require, validate_config

STATUS = {"正确": "C", "错误": "E", "证据不足": "U", "不适用": "N/A"}
UNKNOWN = {
    "U01": "未表达", "U02": "未记录", "U03": "截断", "U04": "工具失败",
    "U05": "冲突", "U06": "引用无效", "U07": "平台日志差异", "U08": "标准歧义",
}


def _percent(value):
    # Round nonnegative ratios half up only at the presentation boundary.
    return int(value * 10000 + Fraction(1, 2)) / 100


def _metrics(rows):
    amounts = Counter()
    counts = Counter()
    for row in rows:
        status = row["status"]
        counts[status] += 1
        amounts[status] += Fraction(row["weight"])
    c, e, u = (Fraction(amounts[k]) for k in "CEU")
    v, t = c + e, c + e + u
    return {
        "weights": dict(zip("CEUVT", map(str, (c, e, u, v, t)))),
        "counts": dict(counts),
        "score": _percent(c / v) if v else None,
        "coverage_pct": _percent(v / t) if t else None,
        "interval": [_percent(c / t), _percent((c + u) / t)] if t else None,
    }


def _align(case, ratings, weights):
    require(isinstance(ratings, list), "ratings 必须为检查点数组")
    by_id = {}
    for rating in ratings:
        require(isinstance(rating, dict) and set(rating) <= {
            "checkpoint_id", "status", "reason", "unknown_reason", "evidence_refs",
            "parameter_refs", "validation_recovery", "review_pending"
        }, "判定字段无效，禁止覆盖金标准")
        key = rating.get("checkpoint_id")
        require(isinstance(key, str) and key in weights and key not in by_id, f"未知或重复检查点 {key}")
        by_id[key] = rating

    rows = []
    for cp in case["checkpoints"]:
        key = cp["checkpoint_id"]
        weight = weights[key]
        rating = by_id.get(key)
        if rating is None:
            rating = (dict(status="U", unknown_reason="U02", reason="未返回判定")
                      if weight else dict(status="N/A"))
        status = rating.get("status")
        require(isinstance(status, str), f"缺少状态 {key}")
        status = STATUS.get(status, status)
        require(status in STATUS.values() and (status == "N/A") == (not weight),
                f"状态无效或与冻结适用性不符 {key}")
        code = rating.get("unknown_reason")
        if weight and rating.get("validation_recovery"):
            status, code = "U", "U06"
        if status == "U":
            code = "U02" if code is None else code
            require(isinstance(code, str) and code in UNKNOWN, f"未知缺证原因 {key}")
        else:
            require(code is None, f"非缺证项不能指定缺证原因 {key}")
        rows.append({
            **rating, "checkpoint_id": key, "status": status, "unknown_reason": code,
            "dimension": cp["dimension"], "level": cp["level"], "group_id": cp["group_id"],
            "weight": str(weight), "na_reason": cp.get("na_reason"),
        })
    return rows


def score_case(case, ratings, config=None):
    """Return exact fraction strings for sums and rounded percentages for display."""
    config = load_config() if config is None else config
    weights = effective_weights(case, config)
    rows = _align(case, ratings, weights)
    metrics = _metrics(rows)
    core = [r for r in rows if r["level"] == "L1" and r["status"] != "N/A"]
    errors = [r["checkpoint_id"] for r in core if r["status"] == "E"]
    unknowns = [r["checkpoint_id"] for r in core if r["status"] == "U"]
    state = ("存在核心误解" if errors else "核心待定" if unknowns else
             "核心全对" if core else "不适用")
    pending = [r["checkpoint_id"] for r in rows if r.get("review_pending")
               or r["unknown_reason"] in ("U05", "U06", "U08")]
    # Single-side coverage is only an upper bound on future common coverage.
    v, t = (Fraction(metrics["weights"][k]) for k in "VT")
    blockers = []
    if not v:
        blockers.append("无可判项" if t else "不适用")
    if t and v < t * Fraction(str(config["coverage"]["pair"])):
        blockers.append("单侧覆盖不足")
    if unknowns:
        blockers.append("核心缺证")
    if pending:
        blockers.append("待复核")
    return {
        "case_id": case["case_id"], "category": case["category"],
        "scoring_version": config["version"], "score_sha256": digest(config),
        "case_sha256": digest(case), **metrics,
        "dimensions": {d: _metrics(r for r in rows if r["dimension"] == d) for d in DIMENSIONS},
        "core": {**_metrics(core), "state": state, "errors": errors, "unknowns": unknowns},
        "review_ids": pending, "pair_blockers": blockers, "checkpoints": rows,
    }


def coverage_policy(cases, config):
    """Resolve minimum counts from the frozen population, never from returned ratings."""
    validate_config(config)
    limits = config["coverage"]
    counts = Counter(c["category"] for c in cases.values())
    return {
        **limits,
        "min_cases": ceil(len(cases) * Fraction(str(limits["batch"]))),
        "min_by_category": {k: ceil(n * Fraction(str(limits["category"]))) for k, n in counts.items()},
    }


def check_batch_thresholds(cases, config, selected, dimension_coverage, coverage_gap):
    """Apply policy to supplied aggregates. Ratios are unrounded, in [0, 1]."""
    limits = coverage_policy(cases, config)
    ids = set(selected)
    require(ids <= cases.keys() and len(ids) == len(selected), "入选用例重复或未知")
    applicable = {cp["dimension"] for case in cases.values()
                  for cp in case["checkpoints"] if "na_reason" not in cp}
    require(applicable == dimension_coverage.keys(), "须提供全部适用维度的共同覆盖率")
    ratios = {key: Fraction(str(value)) for key, value in dimension_coverage.items()}
    gap = Fraction(str(coverage_gap))
    require(all(0 <= v <= 1 for v in [gap, *ratios.values()]), "覆盖率或绝对差值超出范围")
    counts = Counter(cases[key]["category"] for key in ids)
    failures = []
    if len(ids) < limits["min_cases"]:
        failures.append("batch")
    failures.extend(k for k, n in limits["min_by_category"].items() if counts[k] < n)
    failures.extend(k for k, v in ratios.items() if v < Fraction(str(limits["dimension"])))
    return {"failures": failures, "review_gap": gap > Fraction(str(limits["review_gap"]))}
