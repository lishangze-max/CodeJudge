"""Validate the frozen rubric. Ratings cannot change applicability or weights."""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from fractions import Fraction
from pathlib import Path

from ..audit import digest

DEFAULT_GOLD = Path(__file__).with_name("gis_v52.jsonl")
DEFAULT_CONFIG = Path(__file__).with_name("scoring_v51.json")
DIMENSIONS = ("D1", "D2", "D3", "D4")
LEVELS = ("L1", "L2", "L3")
CATEGORIES = ("制图", "空间分析", "数据质检", "遥感解译", "数据处理")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"重复 JSON 字段 {key}")
        result[key] = value
    return result


def parse_json(text):
    return json.loads(text, object_pairs_hook=_unique)


def load_config(path=DEFAULT_CONFIG):
    config = parse_json(Path(path).read_text(encoding="utf-8-sig"))
    validate_config(config)
    return config


def validate_config(config):
    require(isinstance(config, dict) and set(config) == {"version", "weights", "coverage"}
            and config["version"] == "5.1", "需要 v5.1 评分配置")
    weights, coverage = config["weights"], config["coverage"]
    require(isinstance(weights, dict) and set(weights) == set(LEVELS), "缺少或多余等级")
    require(isinstance(coverage, dict) and set(coverage) == {
        "pair", "batch", "category", "dimension", "review_gap"}, "覆盖率配置不完整或含未知项")
    for key, value in {**weights, **coverage}.items():
        require(type(value) in (int, float) and math.isfinite(value), f"{key} 必须是有限数值")
    require(weights["L1"] >= weights["L2"] >= weights["L3"] > 0, "权重须满足 L1 ≥ L2 ≥ L3 > 0")
    require(all(0 <= x <= 1 for x in coverage.values()), "覆盖率门槛须为 0 到 1 之间的比例")


def _text(row, *fields):
    require(isinstance(row, dict), "金标准记录必须是对象")
    for key in fields:
        require(isinstance(row.get(key), str) and row[key].strip(), f"金标准字段缺失或为空 {key}")


def effective_weights(case, config):
    """Validate both directions of membership, then allocate each budget exactly once."""
    validate_config(config)
    _text(case, "case_id", "title", "category", "command")
    cid = case["case_id"]
    require(re.fullmatch(r"GIS-\d{3}", cid) and case["category"] in CATEGORIES, f"用例或分类错误 {cid}")
    require(isinstance(case.get("checkpoints"), list) and case["checkpoints"]
            and isinstance(case.get("groups"), list), f"{cid} 缺少检查点或分组")
    base = {key: Fraction(str(v)) for key, v in config["weights"].items()}
    points = {}
    result = {}
    for cp in case["checkpoints"]:
        _text(cp, "checkpoint_id", "requirement", "basis", "boundary", "level_reason")
        key = cp["checkpoint_id"]
        require(re.fullmatch(cid + r"-V\d{2}", key) and key not in points, f"重复或跨题检查点 {key}")
        require(cp.get("level") in LEVELS and cp.get("dimension") in DIMENSIONS, f"等级或维度错误 {key}")
        require("group_id" in cp and (cp["group_id"] is None or isinstance(cp["group_id"], str)),
                f"需明确分组或独立 {key}")
        if "na_reason" in cp:
            _text(cp, "na_reason")
        points[key] = cp
        if cp["group_id"] is None:
            result[key] = 0 if "na_reason" in cp else base[cp["level"]]
    seen = set()
    for group in case["groups"]:
        _text(group, "group_id", "kind", "reason")
        gid = group["group_id"]
        require(re.fullmatch(cid + r"-G\d{2}", gid) and gid not in seen, f"重复或跨题组 {gid}")
        seen.add(gid)
        members, units = group.get("members"), group.get("unit_count")
        require(isinstance(members, list) and len(members) >= 2 and
                type(units) is int and 0 < units <= len(members), f"组成员或份数错误 {gid}")
        active = []
        for key in members:
            require(isinstance(key, str) and key in points and key not in result
                    and points[key]["group_id"] == gid and points[key]["level"] == group.get("level"),
                    f"成员重复、等级或归属错误 {gid} {key}")
            result[key] = 0
            if "na_reason" not in points[key]:
                active.append(key)
        if active:
            share = units * base[group["level"]] / len(active)
            result.update(dict.fromkeys(active, share))
    require(points.keys() == result.keys(), f"{cid} 分组遗漏 {points.keys() - result.keys()}")
    return result


def summarize(cases, config):
    counts = Counter()
    dims = Counter()
    active_dims = Counter()
    categories = Counter()
    total = Fraction()
    groups = members = 0
    for case in cases.values():
        total += sum(effective_weights(case, config).values())
        categories[case["category"]] += 1
        groups += len(case["groups"])
        for cp in case["checkpoints"]:
            counts[cp["level"]] += 1
            dims[cp["dimension"]] += 1
            if "na_reason" not in cp:
                active_dims[cp["dimension"]] += 1
            members += cp["group_id"] is not None
    return dict(cases=len(cases), categories=dict(categories), checkpoints=sum(counts.values()),
                applicable_checkpoints=sum(active_dims.values()), na_checkpoints=sum(counts.values()) - sum(active_dims.values()),
                applicable_dimensions=dict(active_dims),
                levels=dict(counts), dimensions=dict(dims), groups=groups, members=members,
                weight=str(total), gold_sha256=digest(cases), score_sha256=digest(config))


def load_gold(path=DEFAULT_GOLD):
    with Path(path).open(encoding="utf-8-sig") as stream:
        header = parse_json(stream.readline())
        _text(header, "gold_version", "gold_sha256")
        require(set(header) == {"gold_version", "gold_sha256"}, "金标准头字段无效")
        cases = {}
        for line in stream:
            case = parse_json(line)
            _text(case, "case_id")
            cid = case["case_id"]
            require(cid not in cases, f"用例重复 {cid}")
            cases[cid] = case
    require(cases and header["gold_sha256"] == digest(cases), "金标准为空、不完整或摘要不符")
    defaults = load_config()
    for case in cases.values():
        effective_weights(case, defaults)
    return header, cases
