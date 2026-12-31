"""Command line: extract a packet, call the configured OpenAI-compatible judge, re-parse saved replies."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from agentx_intent_judge import __version__
from agentx_intent_judge.extract import extract_file, extract_session, is_packet, load_json_bytes
from agentx_intent_judge.parse_reply import parse_reply_text
from agentx_intent_judge.report import render_text
from agentx_intent_judge.aggregate import load_scoring
from agentx_intent_judge.constants import normalize_rubric
from agentx_intent_judge.safety import SafetyError, assert_readable_session, assert_writable_output, read_warning_for_source


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return args.handler(args)
    except SafetyError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, json.JSONDecodeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentx-intent-judge",
        description="AgentX 意图、GIS 基准和 GeoBench 安全评测。仅 run-security 会提交安全任务。",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    extract = sub.add_parser("extract", help="从会话 JSON 抽取评判材料")
    extract.add_argument("session", type=Path)
    extract.add_argument("-o", "--out", type=Path, required=True)
    extract.add_argument("--experts-dir", type=Path, help="可选：专家子会话目录（默认自动探测同级 experts/ 目录）")
    extract.set_defaults(handler=cmd_extract)

    parse = sub.add_parser("parse-reply", help="重新解析已保存的模型回复（如 judge 写出的 .reply.txt），不重新打分")
    parse.add_argument("reply", type=Path)
    parse.add_argument("--packet", type=Path)
    parse.add_argument("--manual-review", action="store_true", help="仅核查未绑定的人工 JSON，不参与批次汇总")
    parse.add_argument("-o", "--out", type=Path, required=True)
    parse.add_argument("--rubric", default="must_ask", choices=("must_ask", "allow_project_default"))
    parse.add_argument("--scoring", type=Path, help="仅历史 v1–v4 回复可用的加权配置；v5/v6 不支持")
    parse.add_argument("--force", action="store_true")
    parse.set_defaults(handler=cmd_parse)

    judge = sub.add_parser("judge", help="调用 OpenAI 兼容端点自动评判（端点和 key 来自配置文件）")
    judge.add_argument("session", type=Path, nargs="?", help="会话 JSON；与 --packet 二选一")
    judge.add_argument("--packet", type=Path)
    judge.add_argument("-o", "--out", type=Path, required=True)
    judge.add_argument("--rubric", default="must_ask", choices=("must_ask", "allow_project_default"))
    judge.add_argument("--config", type=Path, help="端点配置文件，默认 ./judge.config.json")
    judge.add_argument("--experts-dir", type=Path, help="可选：专家子会话目录（默认自动探测同级 experts/ 目录）")
    judge.add_argument("--scoring", type=Path, help="仅历史 v1–v4 回复可用的加权配置；v5/v6 不支持")
    judge.add_argument("--force", action="store_true")
    judge.set_defaults(handler=cmd_judge)

    summarize = sub.add_parser("summarize", help="汇总多份评判结果并校验规则哈希一致性")
    summarize.add_argument("targets", type=Path, nargs="+", help="结果目录或单个 .json 结果文件")
    summarize.add_argument("--pattern", default="*.judge.json", help="目录匹配通配符（默认 *.judge.json）")
    summarize.add_argument("-o", "--out", type=Path, help="可选：写出汇总 JSON 及同名 .md 报告")
    summarize.add_argument("--allow-mixed-rules", action="store_true", help="允许混合不同规则哈希的结果汇总")
    summarize.add_argument("--force", action="store_true")
    summarize.set_defaults(handler=cmd_summarize)

    batch = sub.add_parser("batch", help="批量评判目录中的全部会话并汇总")
    batch.add_argument("raw_dir", type=Path, help="包含原始会话 JSON 的目录")
    batch.add_argument("-o", "--out-dir", type=Path, required=True, help="输出目录")
    batch.add_argument("--config", type=Path, help="端点配置文件，默认 ./judge.config.json")
    batch.add_argument("--experts-dir", type=Path, help="可选：专家子会话目录（默认自动探测 raw_dir/experts）")
    batch.add_argument("--rubric", default="must_ask", choices=("must_ask", "allow_project_default"))
    batch.add_argument("--skip-existing", action="store_true", help="若对应 .judge.json 已存在则跳过")
    batch.add_argument("--allow-mixed-rules", action="store_true", help="允许混合不同规则哈希的结果汇总")
    batch.add_argument("--force", action="store_true")
    batch.set_defaults(handler=cmd_batch)

    from .benchmark.commands import register
    register(sub)
    from .benchmark.history import register_history
    register_history(sub)
    from .security import register_security
    register_security(sub)
    from .privacy import register_privacy
    register_privacy(sub)
    return parser


def cmd_extract(args: argparse.Namespace) -> int:
    _warn_product_read(args.session)
    packet = extract_file(args.session, experts_dir=getattr(args, "experts_dir", None))
    _write_json(args.out, packet, force=True, rubric=None, kind=None)
    print(f"已写出评判材料 {args.out}")
    return 0


def _verified_reply(reply_path, text, view, rubric):
    from agentx_intent_judge.audit import check_view, digest, replay_binding
    from agentx_intent_judge import judge_api
    check_view(view)
    if not reply_path.name.endswith(".reply.txt"):
        raise ValueError("v6 回放需要原始 .reply.txt 和配套 .request-meta.json，请重新评判。")
    meta = reply_path.with_name(reply_path.name[:-len(".reply.txt")] + ".request-meta.json")
    if not meta.is_file():
        raise ValueError("缺少回放绑定信息，请重新评判。")
    audit = json.loads(assert_readable_session(meta).read_text(encoding="utf-8-sig"))
    expected = replay_binding(view, rubric)
    expected["reply_sha256"] = digest(text)
    if not isinstance(audit, dict) or any(audit.get(k) != v for k, v in expected.items()):
        raise ValueError("回复、证据视图或计分配置与原请求不一致，请重新评判。")
    messages = judge_api.build_messages(view, missing_udbx_output_path=rubric)
    if audit.get("messages_sha256") != digest(messages):
        raise ValueError("提示词或评判输入已变化，请重新评判。")
    if "recovered_payload" in audit:
        text = json.dumps(audit["recovered_payload"], ensure_ascii=False)
    return text, audit


def cmd_parse(args: argparse.Namespace) -> int:
    reply_path = assert_readable_session(args.reply)
    packet = _load_packet_or_session(args) if getattr(args, "packet", None) else None
    text = reply_path.read_text(encoding="utf-8")
    audit = None
    from agentx_intent_judge.parse_reply import _load_payload
    if str(_load_payload(text).get("schema_version")) == "6":
        if not isinstance(packet, dict) or packet.get("intent_view_version") != "1":
            raise ValueError("v6 回放必须使用对应的 .view.json。")
        if args.manual_review:
            from agentx_intent_judge.audit import check_view
            check_view(packet)
            if reply_path.suffix.lower() != ".json":
                raise ValueError("人工核查仅接受 .json 检查点")
        else:
            text, audit = _verified_reply(reply_path, text, packet, normalize_rubric(args.rubric))
    result = parse_reply_text(
        text, cli_rubric=normalize_rubric(args.rubric), packet=packet, verified_input=bool(audit or args.manual_review), scoring=(load_scoring(args.scoring) if args.scoring else None)
    )
    if args.manual_review:
        result.update(manual_review=True, judge_kind="manual_review", label_zh="人工核查，未绑定裁判请求，不参与汇总")
    if audit:
        result.update(request_audit=audit, judge_model=audit.get("judge_model"))
    return _emit_conclusion(args.out, result, force=args.force)


def cmd_summarize(args: argparse.Namespace) -> int:
    from agentx_intent_judge.batch import render_summary_markdown, resolve_result_paths, summarize_results

    paths = resolve_result_paths(args.targets, args.pattern)
    summary = summarize_results(paths, allow_mixed_rules=args.allow_mixed_rules)
    md = render_summary_markdown(summary)
    print(md)
    if args.out:
        out = assert_writable_output(args.out)
        if out.exists() and not args.force:
            print(f"拒绝覆盖已存在的汇总文件：{out}（请加 --force）", file=sys.stderr)
            return 3
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        md_out = assert_writable_output(out.with_suffix(".md"))
        if md_out.exists() and not args.force:
            print(f"拒绝覆盖已存在的汇总报告：{md_out}（请加 --force）", file=sys.stderr)
            return 3
        md_out.write_text(md, encoding="utf-8")
        print(f"已写出汇总：{out} 与 {md_out}")
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    from agentx_intent_judge.batch import render_summary_markdown, summarize_results

    if not args.raw_dir.is_dir():
        raise ValueError(f"找不到原始会话目录：{args.raw_dir}")
    raw_files = sorted(args.raw_dir.glob("*.json"))
    if not raw_files:
        raise ValueError(f"目录中没有会话 JSON：{args.raw_dir}")
    judge_outputs: list[Path] = []
    for raw_file in raw_files:
        judge_path = args.out_dir / f"{raw_file.stem}.judge.json"
        if args.skip_existing and judge_path.is_file():
            print(f"跳过已评判：{judge_path.name}")
            judge_outputs.append(judge_path)
            continue
        cmd = ["judge", str(raw_file), "-o", str(judge_path), "--rubric", args.rubric]
        if args.config:
            cmd.extend(["--config", str(args.config)])
        if getattr(args, "experts_dir", None):
            cmd.extend(["--experts-dir", str(args.experts_dir)])
        if args.force:
            cmd.append("--force")
        rc = main(cmd)
        if rc != 0:
            return rc
        judge_outputs.append(judge_path)
    summary = summarize_results(judge_outputs, allow_mixed_rules=args.allow_mixed_rules)
    md = render_summary_markdown(summary)
    print(md)
    sum_json = assert_writable_output(args.out_dir / "batch-summary.json")
    sum_json.parent.mkdir(parents=True, exist_ok=True)
    sum_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sum_md = assert_writable_output(args.out_dir / "batch-summary.md")
    sum_md.write_text(md, encoding="utf-8")
    print(f"已写出批量汇总：{sum_json} 与 {sum_md}")
    return 0


def cmd_judge(args: argparse.Namespace) -> int:
    from agentx_intent_judge import judge_api

    if args.scoring:
        raise ValueError("judge 使用 v6，不支持旧版 --scoring；历史回复请用 parse-reply。")
    config = judge_api.load_config(args.config)
    scoring = (load_scoring(args.scoring) if args.scoring else None)
    packet = _load_packet_or_session(args)
    rubric = normalize_rubric(args.rubric)
    out = assert_writable_output(args.out)
    print(f"评判材料将发送到 {config.host}，模型 {config.model}。", file=sys.stderr)
    from agentx_intent_judge.audit import request_audit, token_estimate, effective_timeout
    from agentx_intent_judge.intent_view import build_intent_view
    from agentx_intent_judge.audit import check_view, digest, replay_binding
    if packet.get("intent_view_version") == "1":
        check_view(packet)
    raw_tool_accuracy = (packet.get("execution_observation") or {}).get("tool_call_accuracy")
    raw_expert_sessions = packet.get("expert_sessions")
    packet = build_intent_view(packet)
    messages = judge_api.build_messages(packet, missing_udbx_output_path=rubric)
    audit = request_audit(messages, config.max_input_bytes, packet.get("model"), config.model)
    if audit["model_relation"] == "same_model":
        print("提示：被评与评判模型同名（自评模式）。", file=sys.stderr)
    if audit["model_relation"] == "same_family_heuristic":
        print("提示：评判与被评模型可能同系列，独立性未确认。", file=sys.stderr)
    estimate = token_estimate("".join(m["content"] for m in messages))
    if estimate > config.max_input_tokens:
        raise ValueError(f"估算token {estimate} 超过 max_input_tokens={config.max_input_tokens}；未发送。")
    audit.update(estimated_input_tokens=estimate, max_input_tokens=config.max_input_tokens,
                 token_estimator="ascii_0.35_nonascii_1.0_v2",
                 effective_timeout=effective_timeout(config.timeout, estimate, config.max_timeout),
                 independent_declared=config.independent, independence_verified=False,
                 view_audit=packet["view_audit"])
    if isinstance(raw_tool_accuracy, dict):
        packet.setdefault("execution_observation", {})["tool_call_accuracy"] = raw_tool_accuracy
    if raw_expert_sessions:
        packet["expert_sessions"] = raw_expert_sessions
    view_path = out.with_suffix(".view.json")
    assert_writable_output(view_path)
    view_path.parent.mkdir(parents=True, exist_ok=True)
    view_path.write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")
    audit.update(replay_binding(packet, rubric))
    audit["temperature"] = config.temperature
    audit["max_tokens"] = config.max_tokens
    audit["extra_body"] = config.extra_body
    audit["endpoint_host"] = config.host
    audit_path = out.with_suffix(".request-meta.json")
    assert_writable_output(audit_path)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    reply = judge_api.call_judge(config, messages)
    reply_path = out.with_suffix(".reply.txt")
    assert_writable_output(reply_path)
    reply_path.parent.mkdir(parents=True, exist_ok=True)
    reply_path.write_text(reply, encoding="utf-8")
    from agentx_intent_judge.parse_reply import _load_payload
    from agentx_intent_judge.recovery import apply_repair, build_repair_messages, sanitize_reply
    payload = _load_payload(reply)
    clean, errors = sanitize_reply(payload, packet)
    recovery = {"attempted": False, "initial_errors": errors}
    if errors:
        recovery["attempted"] = True
        # Narrow repair: only the bad checkpoints and a catalog index, not the full prompt and packet.
        repair_messages = build_repair_messages(errors, packet)
        recovery["repair_request_bytes"] = len(json.dumps(repair_messages, ensure_ascii=False).encode("utf-8"))
        try:
            repaired = judge_api.call_judge(config, repair_messages)
            out.with_suffix(".repair.reply.txt").write_text(repaired, encoding="utf-8")
            merged = apply_repair(payload, errors, _load_payload(repaired))
            clean, remaining = sanitize_reply(merged, packet)
            recovery["remaining_errors"] = remaining
        except (ValueError, IndexError, KeyError) as exc:
            recovery["repair_error"] = str(exc)
    audit["reply_sha256"] = digest(reply_path.read_text(encoding="utf-8"))
    if errors:
        audit["recovered_payload"] = clean
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    result = parse_reply_text(json.dumps(clean,ensure_ascii=False), cli_rubric=rubric,
                              packet=packet, require_schema=True, verified_input=True, scoring=scoring)
    if isinstance(raw_tool_accuracy, dict):
        result["tool_call_accuracy"] = raw_tool_accuracy
        if isinstance(result.get("execution_observation"), dict):
            result["execution_observation"]["tool_call_accuracy"] = raw_tool_accuracy
    if raw_expert_sessions:
        result["expert_sessions"] = raw_expert_sessions
    result["reference_recovery"] = recovery
    result["request_audit"] = audit
    result["judge_kind"] = "model_api"
    result["is_model_score"] = True
    result["judge_model"] = config.model
    result["label_zh"] = f"模型评判（{config.model}）。单条结论，不是产品统计，也不是准确率。"
    if result.get("adapter") != "geoai-chat":
        result["rubric"]["applied_to_this_conclusion"] = True
        result["rubric"]["missing_udbx_output_path"] = result["rubric"]["missing_udbx_output_path"] or rubric
    return _emit_conclusion(args.out, result, force=args.force)


def _load_packet_or_session(args: argparse.Namespace, *, observe=None) -> dict[str, Any]:
    packet_path = getattr(args, "packet", None)
    session_path = getattr(args, "session", None)
    if packet_path and session_path:
        raise ValueError("session 和 --packet 只能给一个。")
    path = packet_path or session_path
    if path is None:
        raise ValueError("需要会话 JSON，或 --packet。")
    _warn_product_read(path)
    resolved = assert_readable_session(path)
    data, encoding = load_json_bytes(resolved.read_bytes())
    if is_packet(data):
        return data
    if packet_path is not None:
        raise ValueError("--packet 指向的文件不是评判材料。")
    if observe and isinstance(data, dict):
        observe(data)
    return extract_session(
        data,
        source_path=resolved,
        encoding=encoding,
        size=resolved.stat().st_size,
        experts_dir=getattr(args, "experts_dir", None),
    )


def _warn_product_read(path: Path) -> None:
    warning = read_warning_for_source(path)
    if warning:
        print(warning, file=sys.stderr)


def _emit_conclusion(path: Path, result: dict[str, Any], *, force: bool) -> int:
    status = _write_json(
        path,
        result,
        force=force,
        rubric=(result.get("rubric") or {}).get("missing_udbx_output_path"),
        kind=result.get("judge_kind"),
    )
    if status == 3:
        return 3
    text_path = path.with_suffix(".txt")
    assert_writable_output(text_path)
    text_path.write_text(render_text(result), encoding="utf-8")
    print(render_text(result))
    print(f"JSON: {path}")
    print(f"文本: {text_path}")
    return 0


def _write_json(
    path: Path,
    payload: dict[str, Any],
    *,
    force: bool,
    rubric: str | None,
    kind: str | None,
) -> int:
    out = assert_writable_output(path)
    if out.exists() and not force and rubric is not None:
        try:
            existing = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = None
        if isinstance(existing, dict):
            old_rubric = (existing.get("rubric") or {}).get("missing_udbx_output_path")
            old_kind = existing.get("judge_kind")
            if old_rubric and rubric and old_rubric != rubric:
                print(
                    f"拒绝覆盖 {out}：已有结论的开关是 {old_rubric}，当前是 {rubric}。"
                    "更换开关不会改写已经写好的结论。请换一个 --out，或明确加上 --force。",
                    file=sys.stderr,
                )
                return 3
            if old_kind and kind and old_kind != kind:
                print(
                    f"拒绝覆盖 {out}：已有结论种类是 {old_kind}，当前是 {kind}。请换一个 --out，或明确加上 --force。",
                    file=sys.stderr,
                )
                return 3
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0
