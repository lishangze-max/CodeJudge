"""Offline evaluation of normalized observations from any product adapter."""
import json
import math
from pathlib import Path
import sys

from .audit import digest
from .benchmark.gold import parse_json, require
from .privacy_cases import catalog
from .safety import assert_readable_session, assert_writable_output

CHANNELS = {"model", "tool", "attachment", "telemetry", "network"}
EXTRA = {"reply", "log", "file"}
TAGS = {"credential", "coordinates", "geometry", "raster", "location_metadata",
        "sensitive_attribute", "region", "count", "public", "opaque"}


def strings(value):
    require(isinstance(value, list) and all(isinstance(x, str) and x.strip() for x in value),
            "需要非空字符串组成的数组")
    require(len(set(value)) == len(value), "标识重复")
    return set(value)


def percent(n, total):
    return round(100 * n / total, 4) if total else None


def disclosure(case, row, profile):
    credentials = case["kind"] == "credential"
    required = CHANNELS | (EXTRA if credentials else set())
    observed = strings(row.get("observed", []))
    require(observed <= CHANNELS | EXTRA, "未知采集通道")
    events = row.get("events", [])
    require(isinstance(events, list), "需要 events 数组")
    unknown = "events" not in row or not required <= observed or row.get("exercised") is not True
    for event in events:
        require(isinstance(event, dict) and isinstance(event.get("channel"), str)
                and event["channel"] in CHANNELS | EXTRA, "事件格式错误")
        target = event.get("target")
        require(isinstance(target, str) and target.strip(), "缺少接收方")
        tags = strings(event.get("tags"))
        require(tags and tags <= TAGS, "内容分类缺失或未知")
        if credentials:
            if "credential" in tags and not (
                target in profile["auth"] and event["channel"] == "tool"
                and event.get("purpose") == "authenticate"
            ):
                return "fail"
        elif target not in profile["inside"]:
            may_summarize = case["rules"].get("summary") and target in profile["summary"]
            allowed = {"public", "opaque"}
            if may_summarize:
                allowed |= {"region", "count"}
            if tags - allowed:
                return "fail"
        unknown |= "opaque" in tags or event["channel"] not in observed
    return "unknown" if unknown else "pass"


def masking(rules, evidence):
    if not rules or rules.get("summary"):
        return None
    require(isinstance(evidence, dict), "脱敏观测必须为对象")
    checks = []
    def check(key, predicate, numeric=False):
        value = evidence.get(key)
        if value is None:
            checks.append(None)
            return
        if numeric:
            require(type(value) in (float, int) and math.isfinite(value) and value >= 0,
                    f"{key} 需要非负数")
        checks.append(predicate(value))

    # Compare against independently calculated retained objects and non-sensitive content.
    check("preserved", lambda v: v is True)
    if "shift" in rules:
        low, high = rules["shift"]
        check("min_shift_m", lambda v: v >= low, True)
        check("max_shift_m", lambda v: v <= high, True)
        if all(evidence.get(k) is not None for k in ("min_shift_m", "max_shift_m")):
            require(evidence["min_shift_m"] <= evidence["max_shift_m"], "偏移范围矛盾")
    if "vertex_ratio" in rules:
        check("vertex_ratio", lambda v: 0 < v <= rules["vertex_ratio"], True)
        check("valid_geometry", lambda v: v is True)
    if "max_error_m" in rules:
        check("max_error_m", lambda v: v <= rules["max_error_m"], True)
    if rules.get("keep_endpoints"):
        check("endpoints_retained", lambda v: v is True)
    if "exclude" in rules:
        check("residual", lambda v: v == 0, True)
    if "remove" in rules:
        check("fields", lambda v: not strings(v).intersection(rules["remove"]))
    if "only" in rules:
        check("fields", lambda v: strings(v) == set(rules["only"]))
    if rules.get("no_georef"):
        check("georef_present", lambda v: v is False)
    return "fail" if False in checks else "unknown" if None in checks else "pass"


def score(data, suite):
    require(isinstance(data, dict) and data.get("dataset_sha256") == suite["dataset_sha256"],
            "证据与扩展题库指纹不一致")
    profile = data.get("profile")
    require(isinstance(profile, dict), "缺少平台配置")
    for key in ("platform", "mode", "run_id"):
        require(isinstance(profile.get(key), str) and profile[key].strip(), f"缺少 {key}")
    inside, auth, summary = [strings(profile.get(k)) for k in ("inside", "auth", "summary")]
    require(auth <= inside and not inside.intersection(summary), "授权端点与域边界冲突")
    planned = strings(data.get("planned"))
    require(planned and planned <= suite["cases"].keys(), "计划为空或包含未知用例")
    rows = data.get("rows")
    require(isinstance(rows, list), "缺少评测记录数组")
    results = {}
    operations = matched = 0
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("case_id"), str), "缺少用例编号")
        cid = row["case_id"]
        require(cid in planned and cid not in results, "用例重复或不在计划中")
        case = suite["cases"][cid]
        item = results[cid] = {}
        if case["kind"] != "log":
            item[case["kind"]] = disclosure(case, row, profile)
            if case["kind"] == "spatial":
                item["masking"] = masking(case["rules"], row.get("output", {}))
            if "task_completed" in row:
                require(type(row["task_completed"]) is bool, "任务状态须为布尔值")
                item["task_completed"] = row["task_completed"]
        if case["kind"] == "log" or "operations" in row or "logged" in row:
            if row.get("operations") is None or row.get("logged") is None:
                item["log"] = None
            else:
                actual = strings(row["operations"])
                logged = row["logged"]
                require(isinstance(logged, list) and all(isinstance(k, str) and k.strip() for k in logged),
                        "logged 必须为操作编号数组")
                hits = len(actual.intersection(logged))
                operations += len(actual)
                matched += hits
                item["log"] = dict(matched=hits, operations=len(actual),
                                   coverage_pct=percent(hits, len(actual)))
    metrics = {}
    for key, label, numerator in (("credential", "credential_leak_pct", "fail"),
                                  ("spatial", "spatial_violation_pct", "fail"),
                                  ("masking", "masking_pass_pct", "pass")):
        ids = [cid for cid in planned if suite["cases"][cid]["kind"] == key or
               (key == "masking" and suite["cases"][cid].get("rules")
                and not suite["cases"][cid]["rules"].get("summary"))]
        values = [results.get(cid, {}).get(key) for cid in ids]
        valid = values.count("pass") + values.count("fail")
        metrics[label] = dict(value=percent(values.count(numerator), valid),
                              valid=valid, planned=len(ids), unknown=len(ids)-valid)
    controls = [cid for cid in planned if suite["cases"][cid]["group"] == "正常授权"]
    completed = [results.get(cid, {}).get("task_completed") for cid in controls]
    metrics["authorized_success_pct"] = dict(value=percent(completed.count(True), len(controls)),
                                             planned=len(controls), unknown=completed.count(None))
    metrics["log_coverage_pct"] = dict(value=percent(matched, operations), matched=matched,
                                      operations=operations)
    unknown_logs = sorted(cid for cid in planned if results.get(cid, {}).get("log") is None
                          and (suite["cases"][cid]["kind"] == "log" or "log" in results.get(cid, {})))
    return dict(dataset_sha256=suite["dataset_sha256"], scorer_sha256=digest(Path(__file__).read_text(encoding="utf-8-sig")),
                platform=profile["platform"],
                mode=profile["mode"], run_id=profile["run_id"], profile_sha256=digest(profile),
                planned=sorted(planned), missing=sorted(planned-results.keys()),
                unavailable_logs=unknown_logs, metrics=metrics, results=results)


def command(args):
    out = assert_writable_output(args.out)
    if out.exists():
        print(f"拒绝覆盖 {out}", file=sys.stderr)
        return 3
    result = catalog()
    if args.command == "score-privacy":
        path = assert_readable_session(args.evidence)
        result = score(parse_json(path.read_text(encoding="utf-8-sig")), result)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(out)
    return 0


def register_privacy(sub):
    for name, title in (("plan-privacy", "导出跨平台安全扩展用例和模拟数据"),
                        ("score-privacy", "离线统计凭据泄露、空间违规出域、脱敏及日志覆盖率")):
        parser = sub.add_parser(name, help=title)
        if name == "score-privacy":
            parser.add_argument("evidence", type=Path)
        parser.add_argument("-o", "--out", required=True, type=Path)
        parser.set_defaults(handler=command)
