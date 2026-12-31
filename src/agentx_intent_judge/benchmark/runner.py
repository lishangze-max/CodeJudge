"""Adapter-neutral fixed rubric invocation and input-bound replay."""
import sys

from .. import judge_api
from ..audit import check_view, digest, effective_timeout, request_audit, token_estimate
from ..intent_view import build_intent_view
from ..safety import assert_readable_session, redact_secrets
from .adjudication import adjudicate, build_messages
from .gold import parse_json, require
from .performance import measure


def _view(args):
    if args.session and args.adapter == "geoai-chat":
        require(not args.experts_dir, "--experts-dir 仅用于 AgentX 会话")
        try:
            from geoai_chat_intent_judge.session import read_view
        except ImportError as exc:
            raise ValueError("请安装 adapters/geoai-chat 或将其 src 加入 PYTHONPATH") from exc
        return read_view(args.session, 1 if args.turn is None else args.turn, include_metrics=True)
    require(args.turn is None, "--turn 仅用于 GeoAIChat 原始会话")
    from ..cli import _load_packet_or_session
    metrics = {}
    packet = _load_packet_or_session(args, observe=lambda data: metrics.update(measure(data, "agentx")))
    if packet.get("intent_view_version") == "1":
        try:
            check_view(packet)
        except ImportError as exc:
            raise ValueError("请安装对应的平台适配器以校验视图") from exc
        view = redact_secrets(packet)
    else:
        view = build_intent_view(packet)
        if metrics:
            view["product_metrics"] = metrics
    require(not args.adapter or args.adapter == view.get("adapter", "agentx"), "适配器与视图不一致")
    return view


def _read(path):
    return assert_readable_session(path).read_text(encoding="utf-8-sig")


def judge_fixed(args, case, header, config, *, view=None, client=None):
    if view is None:
        view = _view(args)
    if client is None and args.config:
        client = judge_api.load_config(args.config)
    saved = None
    if args.replay:
        saved = parse_json(_read(args.replay))
        require(isinstance(saved, dict) and isinstance(saved.get("request_audit"), dict)
                and isinstance(saved.get("reply"), str), "缺少原始回复或请求审计")
    prior = saved["request_audit"] if saved else {}
    legacy = saved is not None and "metrics_version" not in prior
    if legacy:
        view = {k: v for k, v in view.items() if k != "product_metrics"}
    version = prior.get("metrics_version", 0) if saved else 2
    messages = build_messages(case, view, metrics_version=version)
    run_id = args.run_id if args.run_id is not None else prior.get("run_id", "1")
    require(isinstance(run_id, str) and run_id.strip() == run_id and run_id, "运行轮次编号无效")
    model = client.model if client else prior.get("judge_model")
    limit = client.max_input_bytes if client else prior.get("max_input_bytes", sys.maxsize)
    origin = "model_api" if model else "manual_review"
    audit = request_audit(messages, limit, view.get("model"), model)
    if not legacy:
        audit.update(metrics_version=version, metrics_sha256=digest(view.get("product_metrics", {})))
    audit.update(header, case_id=case["case_id"], case_sha256=digest(case),
                 score_sha256=digest(config), view_sha256=digest(view),
                 extractor_version=view.get("extractor_version"), schema_version="7", origin=origin)
    if not saved or "run_id" in prior or run_id != "1":
        audit["run_id"] = run_id
    if client:
        estimate = token_estimate("".join(m["content"] for m in messages))
        require(estimate <= client.max_input_tokens, "超出 max_input_tokens，未发送")
        audit.update(endpoint_host=client.host, temperature=client.temperature, max_tokens=client.max_tokens,
                     estimated_input_tokens=estimate, max_input_tokens=client.max_input_tokens,
                     effective_timeout=effective_timeout(client.timeout, estimate, client.max_timeout),
                     independent_declared=client.independent, extra_body_sha256=digest(client.extra_body))
        print(f"发送 {args.case_id} 的固定检查点及脱敏证据至 {client.host}，模型 {model}", file=sys.stderr)
        reply = judge_api.call_judge(client, messages)
        kind = "model_api"
    elif saved:
        reply = saved["reply"]
        kind = "replay"
    else:
        reply = _read(args.reply)
        kind = "manual_review"
    audit["reply_sha256"] = digest(reply)
    if saved:
        for key, value in audit.items():
            require(key in prior and prior[key] == value, f"回放校验不符 {key}")
        audit = prior
    result = adjudicate(case, view, reply, config, metrics_version=version)
    result["product_metrics"] = view.get("product_metrics", {})
    result.update(schema_version="7", run_id=run_id, judge_kind=kind, judge_model=model,
                  manual_review=origin == "manual_review",
                  adapter=view.get("adapter", "agentx"), session_id=view.get("session_id"),
                  source=view.get("source"), request_audit=audit, reply=reply,
                  source_catalog=view["source_catalog"], view_audit=view.get("view_audit"),
                  declared_parameters=view.get("declared_parameters", {}),
                  execution_observation=view.get("execution_observation", {}))
    return result
