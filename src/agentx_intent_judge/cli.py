"""Command line. Primary path calls the configured OpenAI-compatible endpoint. Rule fill is explicitly named."""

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
from agentx_intent_judge.rulefill import normalize_rubric, rule_fill
from agentx_intent_judge.safety import SafetyError, assert_readable_session, assert_writable_output, read_warning_for_source

BANNER = "规则试填，不是模型评判，也不是产品统计结论。"


def main(argv: Sequence[str] | None = None) -> int:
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
        description="只在意图层评判 SuperMap AgentX（iDesktopX 12.1.1.0-125）会话。不修改 AgentX，不调用模型 API。",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    extract = sub.add_parser("extract", help="从会话 JSON 抽取评判材料")
    extract.add_argument("session", type=Path)
    extract.add_argument("-o", "--out", type=Path, required=True)
    extract.set_defaults(handler=cmd_extract)

    parse = sub.add_parser("parse-reply", help="重新解析已保存的模型回复（如 judge 写出的 .reply.txt），不重新打分")
    parse.add_argument("reply", type=Path)
    parse.add_argument("--packet", type=Path)
    parse.add_argument("-o", "--out", type=Path, required=True)
    parse.add_argument("--rubric", default="must_ask", choices=("must_ask", "allow_project_default"))
    parse.add_argument("--scoring", type=Path, help="总评评分配置，默认用包内 scoring.json")
    parse.add_argument("--force", action="store_true")
    parse.set_defaults(handler=cmd_parse)

    judge = sub.add_parser("judge", help="调用 OpenAI 兼容端点自动评判（端点和 key 来自配置文件）")
    judge.add_argument("session", type=Path, nargs="?", help="会话 JSON；与 --packet 二选一")
    judge.add_argument("--packet", type=Path)
    judge.add_argument("-o", "--out", type=Path, required=True)
    judge.add_argument("--rubric", default="must_ask", choices=("must_ask", "allow_project_default"))
    judge.add_argument("--config", type=Path, help="端点配置文件，默认 ./judge.config.json")
    judge.add_argument("--scoring", type=Path, help="总评评分配置，默认用包内 scoring.json")
    judge.add_argument("--force", action="store_true")
    judge.set_defaults(handler=cmd_judge)

    fill = sub.add_parser("rule-fill", help="规则试填。不是模型分数，也不是产品准确率")
    fill.add_argument("session", type=Path, nargs="?", help="会话 JSON；与 --packet 二选一")
    fill.add_argument("--packet", type=Path)
    fill.add_argument("-o", "--out", type=Path, required=True)
    fill.add_argument("--rubric", default="must_ask", choices=("must_ask", "allow_project_default"))
    fill.add_argument("--scoring", type=Path, help="总评评分配置，默认用包内 scoring.json")
    fill.add_argument("--force", action="store_true")
    fill.set_defaults(handler=cmd_rule_fill)
    return parser


def cmd_extract(args: argparse.Namespace) -> int:
    _warn_product_read(args.session)
    packet = extract_file(args.session)
    _write_json(args.out, packet, force=True, rubric=None, kind=None)
    print(f"已写出评判材料 {args.out}")
    return 0


def cmd_parse(args: argparse.Namespace) -> int:
    reply_path = assert_readable_session(args.reply)
    packet = _load_packet_or_session(args) if getattr(args, "packet", None) else None
    text = reply_path.read_text(encoding="utf-8")
    result = parse_reply_text(
        text, cli_rubric=normalize_rubric(args.rubric), packet=packet, scoring=load_scoring(args.scoring)
    )
    return _emit_conclusion(args.out, result, force=args.force)


def cmd_judge(args: argparse.Namespace) -> int:
    from agentx_intent_judge import judge_api

    config = judge_api.load_config(args.config)
    scoring = load_scoring(args.scoring)
    packet = _load_packet_or_session(args)
    rubric = normalize_rubric(args.rubric)
    out = assert_writable_output(args.out)
    print(f"评判材料将发送到 {config.host}，模型 {config.model}。", file=sys.stderr)
    reply = judge_api.call_judge(config, judge_api.build_messages(packet, missing_udbx_output_path=rubric))
    reply_path = out.with_suffix(".reply.txt")
    assert_writable_output(reply_path)
    reply_path.parent.mkdir(parents=True, exist_ok=True)
    reply_path.write_text(reply, encoding="utf-8")
    result = parse_reply_text(
        reply, cli_rubric=rubric, packet=packet, require_schema=True, scoring=scoring
    )
    result["judge_kind"] = "model_api"
    result["is_model_score"] = True
    result["judge_model"] = config.model
    result["label_zh"] = f"模型评判（{config.model}）。单条结论，不是产品统计，也不是准确率。"
    result["rubric"]["applied_to_this_conclusion"] = True
    result["rubric"]["missing_udbx_output_path"] = result["rubric"]["missing_udbx_output_path"] or rubric
    return _emit_conclusion(args.out, result, force=args.force)


def cmd_rule_fill(args: argparse.Namespace) -> int:
    print(BANNER, file=sys.stderr)
    packet = _load_packet_or_session(args)
    result = rule_fill(packet, missing_udbx_output_path=args.rubric, scoring=load_scoring(args.scoring))
    print(BANNER)
    return _emit_conclusion(args.out, result, force=args.force)


def _load_packet_or_session(args: argparse.Namespace) -> dict[str, Any]:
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
    return extract_session(data, source_path=resolved, encoding=encoding, size=resolved.stat().st_size)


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
