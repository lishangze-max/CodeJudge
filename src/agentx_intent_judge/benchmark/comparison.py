"""Paired v5.1 statistics. All internal scores are exact ratios, A minus B."""
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from statistics import mean

from ..audit import digest
from .gold import DIMENSIONS, require, validate_config
from .scoring_v51 import _percent, check_batch_thresholds, coverage_policy, score_case


def _pct(value):
    if value is None:
        return None
    rounded = _percent(abs(value))
    return -rounded if value < 0 and rounded else rounded


def _bounds(interval):
    return [_pct(x) for x in interval]


def _average(values):
    values = list(values)
    return mean(values) if values else None


def _interval(pairs):
    return tuple(mean(p.interval[i] for p in pairs) for i in (0, 1))


@dataclass
class Pair:
    case_id: str
    category: str
    run_id: str
    a: Fraction | None
    b: Fraction | None
    common: Fraction
    coverage_a: Fraction
    coverage_b: Fraction
    interval: tuple
    exclusions: list
    details: dict

    def report(self):
        return dict(run_id=self.run_id, **self.details, exclusions=self.exclusions,
                    common_coverage_pct=_pct(self.common), agentx_score=_pct(self.a),
                    geoai_chat_score=_pct(self.b), delta=_pct(self.a - self.b) if self.a is not None else None,
                    full_delta_interval=_bounds(self.interval))


def _side(result):
    weights = result["weights"]
    c, v, t = (Fraction(weights[k]) for k in "CVT")
    return v / t, c / t, (c + t - v) / t


def _pair(case, config, run_id, a, b):
    # The caller provides freshly scored rows from the same frozen case.
    missing = [name for name, result in (("AgentX", a), ("GeoAIChat", b)) if result is None]
    if missing:
        empty = score_case(case, [], config)
        a = empty if a is None else a
        b = empty if b is None else b
    for side in (a, b):
        require(side.get("case_id") == case["case_id"] and side.get("case_sha256") == digest(case)
                and side.get("score_sha256") == digest(config), "配对用例或配置不一致")
    total = Fraction(a["weights"]["T"])
    require(total > 0 and total == Fraction(b["weights"]["T"]), "配对分母不一致或为空")
    left = {r["checkpoint_id"]: r for r in a["checkpoints"]}
    right = {r["checkpoint_id"]: r for r in b["checkpoints"]}
    require(left.keys() == right.keys() == {cp["checkpoint_id"] for cp in case["checkpoints"]}
            and len(left) == len(a["checkpoints"]) == len(b["checkpoints"]), "双方检查点集合不一致")
    common_ids, omitted, differences = [], [], []
    dimensions = {d: [Fraction(), Fraction()] for d in DIMENSIONS}
    correct = {d: [Fraction(), Fraction()] for d in DIMENSIONS}
    w = ca = cb = Fraction()
    for key, x in left.items():
        y = right[key]
        require(x["weight"] == y["weight"], f"原有效权重不一致 {key}")
        weight = Fraction(x["weight"])
        if not weight:
            continue
        dim = dimensions[x["dimension"]]
        dim[1] += weight
        if x["status"] in ("C", "E") and y["status"] in ("C", "E"):
            common_ids.append(key)
            w += weight
            dim[0] += weight
            if x["status"] == "C":
                ca += weight
                correct[x["dimension"]][0] += weight
            if y["status"] == "C":
                cb += weight
                correct[x["dimension"]][1] += weight
            if x["status"] != y["status"]:
                differences.append(dict(checkpoint_id=key, dimension=x["dimension"], level=x["level"],
                                        weight=str(weight), agentx=x["status"], geoai_chat=y["status"]))
        else:
            omitted.append(dict(checkpoint_id=key, weight=str(weight), level=x["level"],
                                agentx=x.get("unknown_reason") or x["status"],
                                geoai_chat=y.get("unknown_reason") or y["status"]))
    exclusions = []
    if not w:
        exclusions.append("无共同可判项")
    if w / total < Fraction(str(config["coverage"]["pair"])):
        exclusions.append("共同覆盖不足")
    for name, side in (("AgentX", a), ("GeoAIChat", b)):
        if side["core"]["unknowns"]:
            exclusions.append(name + "核心缺证")
        if side["review_ids"]:
            exclusions.append(name + "待复核")
    ra, la, ha = _side(a)
    rb, lb, hb = _side(b)
    require(0 <= w / total <= min(ra, rb) <= 1, "共同权重超过可判范围")
    details = {
        "missing_platforms": missing, "common_ids": common_ids, "differences": differences,
        "omitted": sorted(omitted, key=lambda r: -Fraction(r["weight"])),
        "weights": dict(T=str(total), W=str(w), agentx_correct=str(ca), geoai_chat_correct=str(cb)),
        "dimension_weights": {k: dict(common=str(v), total=str(t)) for k, (v, t) in dimensions.items() if t},
        "dimension_correct": {k: [str(a), str(b)] for k, (a, b) in correct.items() if dimensions[k][0]},
    }
    for name, side in (("agentx", a), ("geoai_chat", b)):
        details[name] = {k: side[k] for k in ("core", "coverage_pct", "interval", "review_ids")}
    return Pair(case["case_id"], case["category"], run_id, ca / w if w else None, cb / w if w else None,
                w / total, ra, rb, (la - hb, ha - lb), exclusions, details)


def _summary(groups):
    """Each group contains all scheduled runs of a single applicable case."""
    selected = [g for g in groups if all(not p.exclusions for p in g)]
    a = _average(mean(p.a for p in g) for g in selected)
    b = _average(mean(p.b for p in g) for g in selected)
    interval = _interval([p for g in groups for p in g])
    return {
        "applicable": len(groups), "selected": len(selected),
        "selection_pct": _pct(Fraction(len(selected), len(groups))),
        "agentx_mean": _pct(a), "geoai_chat_mean": _pct(b),
        "paired_delta": _pct(a - b) if selected else None,
        "common_coverage_pct": _pct(mean(mean(p.common for p in g) for g in groups)),
        "full_delta_interval": _bounds(interval),
        "full_delta_interval_exact": [str(x * 100) for x in interval],
    }


def _direction(bounds):
    low, high = bounds
    if low > 0:
        return "AgentX 领先"
    if high < 0:
        return "GeoAIChat 领先"
    return "本批同分" if low == high == 0 else "无法确定领先方"


def compare_batch(cases, config, agentx, geoai_chat, runs=("1",), *, manual=False):
    """Inputs are mappings (case_id, run_id) -> validated score_case results."""
    validate_config(config)
    require(isinstance(runs, (list, tuple)) and runs and all(isinstance(r, str) and r.strip() == r and r for r in runs)
            and len(set(runs)) == len(runs), "运行轮次为空或重复")
    expected = {(cid, run) for cid in cases for run in runs}
    require(agentx.keys() <= expected and geoai_chat.keys() <= expected, "包含未知用例或未计划轮次")
    applicable = {k: c for k, c in cases.items() if any("na_reason" not in cp for cp in c["checkpoints"])}
    require(applicable, "没有适用的评测题")
    groups = []
    included, excluded, disputes = [], [], []
    numerators, denominators = Counter(), Counter()
    rows = []
    for cid, case in applicable.items():
        group = [_pair(case, config, run, agentx.get((cid, run)), geoai_chat.get((cid, run))) for run in runs]
        groups.append(group)
        accepted = all(not p.exclusions for p in group)
        (included if accepted else excluded).append(cid)
        bounds = _interval(group)
        rows.append(dict(case_id=cid, category=case["category"], selected=accepted,
                         agentx_score=_pct(mean(p.a for p in group)) if accepted else None,
                         geoai_chat_score=_pct(mean(p.b for p in group)) if accepted else None,
                         common_coverage_pct=_pct(mean(p.common for p in group)),
                         paired_delta=_pct(mean(p.a - p.b for p in group)) if accepted else None,
                         full_delta_interval=_bounds(bounds), runs=[p.report() for p in group]))
        for pair in group:
            for dim, weights in pair.details["dimension_weights"].items():
                numerators[dim] += Fraction(weights["common"])
                denominators[dim] += Fraction(weights["total"])
            if any("U08" in (r["agentx"], r["geoai_chat"]) for r in pair.details["omitted"]):
                disputes.append(cid)
    pairs = [p for g in groups for p in g]
    ratios = {d: numerators[d] / denominators[d] for d in denominators}
    ra, rb = mean(p.coverage_a for p in pairs), mean(p.coverage_b for p in pairs)
    thresholds = check_batch_thresholds(applicable, config, included, ratios, abs(ra - rb))
    blockers = list(thresholds["failures"])
    if thresholds["review_gap"]:
        blockers.append("覆盖率差异待复核")
    if disputes:
        blockers.append("金标准争议")
    if manual:
        blockers.append("人工或模拟输入")
    if not included:
        blockers.append("无入选题")
    categories = sorted({g[0].category for g in groups})
    priority = sorted(((p.interval[1] - p.interval[0], p.case_id, p.run_id) for p in pairs
                       if p.interval[1] > p.interval[0]), reverse=True)
    return {
        "direction": "AgentX - GeoAIChat", "run_ids": list(runs), "selection_rule": "all_runs",
        "summary": _summary(groups),
        "categories": {cat: _summary([g for g in groups if g[0].category == cat]) for cat in categories},
        "dimensions": {d: dict(common_weight=str(numerators[d]), total_weight=str(denominators[d]),
                               common_coverage_pct=_pct(ratios[d])) for d in ratios},
        "coverage": dict(agentx_pct=_pct(ra), geoai_chat_pct=_pct(rb), gap_pp=_pct(abs(ra - rb))),
        "thresholds": thresholds, "coverage_policy": coverage_policy(applicable, config),
        "selected_ids": included, "excluded_ids": excluded,
        "evidence_priority": [dict(case_id=cid, run_id=run, interval_width=_pct(width))
                              for width, cid, run in priority],
        "not_applicable_ids": sorted(cases.keys() - applicable.keys()),
        "gold_disputes": sorted(set(disputes)), "publication_blockers": blockers,
        "conclusion": "仅描述性结果" if blockers else _direction(_interval(pairs)),
        "cases": rows,
    }
