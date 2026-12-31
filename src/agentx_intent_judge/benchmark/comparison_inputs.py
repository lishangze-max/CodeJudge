"""Verify v5.1 adjudication artifacts before admitting them to a paired batch."""
from ..audit import digest, request_audit
from ..safety import assert_readable_session
from .adjudication import adjudicate, build_messages
from .comparison import compare_batch
from .gold import parse_json, require
from .performance import build_performance, measurements


def _verified(data, adapter, cases, header, config):
    require(isinstance(data, dict) and data.get("adapter") == adapter, f"需要 {adapter} 的 judge-v51 结果")
    cid = data.get("case_id")
    run = data.get("run_id", "1")
    require(isinstance(cid, str) and cid in cases and isinstance(run, str), "用例或轮次无效")
    case = cases[cid]
    audit = data.get("request_audit")
    require(isinstance(audit, dict) and audit.get("run_id", "1") == run, "缺少请求审计或轮次不符")
    binding = dict(header, case_id=cid, case_sha256=digest(case), schema_version="7",
                   score_sha256=digest(config))
    for field, expected in binding.items():
        require(data.get(field) == expected and audit.get(field) == expected, f"{cid} 绑定不符 {field}")
    reply = data.get("reply")
    require(isinstance(reply, str) and digest(reply) == audit.get("reply_sha256"), f"{cid} 回复摘要不符")
    origin = audit.get("origin")
    model = audit.get("judge_model")
    require(origin in ("manual_review", "model_api") and data.get("manual_review") is (origin == "manual_review")
            and data.get("judge_kind") in (origin, "replay") and data.get("judge_model") == model
            and ((origin == "manual_review" and model is None) or
                 (origin == "model_api" and isinstance(model, str) and model)), f"{cid} 裁判来源不符")
    fields = ["origin", "extractor_version", "prompt_sha256", "judge_model"]
    if origin == "model_api":
        fields.extend(["endpoint_host", "temperature", "max_tokens", "extra_body_sha256"])
    require(all(k in audit for k in fields) and audit.get("extractor_version")
            and audit.get("view_sha256"), f"{cid} 裁判配置不完整")
    # Recreate exactly the evidence presented to the judge. Never subtract saved single-side scores.
    modern = "metrics_version" in audit
    version = audit.get("metrics_version", 0)
    messages = build_messages(case, data, metrics_version=version)
    actual = request_audit(messages, audit.get("max_input_bytes"), audit.get("evaluated_model"), model)
    for key in ("messages_sha256", "prompt_sha256"):
        require(audit.get(key) == actual[key], f"{cid} 证据或提示词变更 {key}")
    scored = adjudicate(case, data, reply, config, metrics_version=version)
    if modern:
        metrics = data.get("product_metrics")
        require(version in (1, 2) and isinstance(metrics, dict)
                and digest(metrics) == audit.get("metrics_sha256")
                and scored["task_outcome"] == data.get("task_outcome"), f"{cid} 性能指标或任务判定复核失败")
        scored["product_metrics"] = metrics
    scored["session_id"] = data.get("session_id")
    for key in ("checkpoints", "weights", "core", "review_ids", "source_validation", "score", "interval",
                "coverage_pct", "scoring_version", "category", "dimensions"):
        require(key in data and digest(data[key]) == digest(scored[key]), f"{cid} 复算不符 {key}")
    return (cid, run), scored, {k: audit[k] for k in fields}


def compare_files(cases, header, config, agentx_paths, geoai_paths, runs, *, measurements_path=None):
    sides = {"agentx": {}, "geoai-chat": {}}
    sources = []
    profile = None
    for adapter, paths in zip(sides, (agentx_paths, geoai_paths)):
        for target in paths:
            for path in sorted(target.glob("*.json")) if target.is_dir() else [target]:
                try:
                    data = parse_json(assert_readable_session(path).read_text(encoding="utf-8-sig"))
                    key, scored, current = _verified(data, adapter, cases, header, config)
                    require(key not in sides[adapter], f"重复评判 {adapter} {key}")
                    require(key[1] in runs, f"未计划的轮次 {key[1]}")
                    require(profile is None or current == profile, "不能混用裁判配置、提示词版本或人工与自动结果")
                except ValueError as exc:
                    raise ValueError(f"{path} {exc}") from exc
                profile = current
                sides[adapter][key] = scored
                sources.append(dict(adapter=adapter, case_id=key[0], run_id=key[1],
                                    session_id=data.get("session_id"), file=path.name,
                                    view_sha256=data["request_audit"]["view_sha256"],
                                    reply_sha256=data["request_audit"]["reply_sha256"]))
    require(profile is not None, "未找到任何 judge-v51 结果")
    report = compare_batch(cases, config, sides["agentx"], sides["geoai-chat"], runs,
                           manual=profile["origin"] == "manual_review")
    report.update(header, scoring_version=config["version"], score_sha256=digest(config),
                  judge_profile=profile, sources=sources)
    report["performance"] = build_performance(report, sides, measurements(measurements_path, cases, runs))
    return report
