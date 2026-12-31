"""Read GeoAIChat sessions and run the shared four-dimension evaluator."""

import argparse
import json
from pathlib import Path
import sys

from agentx_intent_judge import cli
from agentx_intent_judge.extract import read_json_file
from agentx_intent_judge.safety import SafetyError, assert_writable_output
from geoai_chat_intent_judge.batch import render_summary_markdown, resolve_result_paths, summarize_results
from geoai_chat_intent_judge.session import read_view
from geoai_chat_intent_judge.slots import load_rules, rules_sha256


def main(argv=None):
    parser = argparse.ArgumentParser(description="ArcGIS Pro GeoAIChat 意图评判")
    commands = parser.add_subparsers(dest="command", required=True)
    extract = commands.add_parser("extract", help="提取一轮对话的评判材料")
    extract.add_argument("session", type=Path)
    extract.add_argument("--turn", type=int, default=1)
    extract.add_argument("-o", "--out", type=Path, required=True)
    extract.add_argument("--force", action="store_true", help="覆盖已有的同名评判材料")
    judge = commands.add_parser("judge", help="使用配置的模型评分")
    judge.add_argument("--packet", type=Path, required=True)
    judge.add_argument("--config", type=Path, required=True)
    judge.add_argument("-o", "--out", type=Path, required=True)
    judge.add_argument("--force", action="store_true", help="覆盖已有的同名评判结果")
    replay = commands.add_parser("parse-reply", help="本地校验检查点并计算四维分数")
    replay.add_argument("reply", type=Path)
    replay.add_argument("--manual-review", action="store_true", help="核查人工 JSON，不参与汇总")
    replay.add_argument("--packet", type=Path, required=True)
    replay.add_argument("-o", "--out", type=Path, required=True)
    replay.add_argument("--force", action="store_true", help="覆盖已有的同名评判结果")
    summarize = commands.add_parser("summarize", help="汇总多份评判结果并校验规则哈希一致性")
    summarize.add_argument("targets", type=Path, nargs="+", help="结果目录或单个 .json 结果文件")
    summarize.add_argument("--pattern", default="*-turn-1.judge.json", help="目录匹配通配符（默认 *-turn-1.judge.json）")
    summarize.add_argument("-o", "--out", type=Path, help="可选：写出汇总 JSON 及同名 .md 报告")
    summarize.add_argument("--allow-mixed-rules", action="store_true", help="允许混合不同规则哈希的结果汇总")
    summarize.add_argument("--force", action="store_true", help="覆盖已有的同名汇总文件")
    batch = commands.add_parser("batch", help="批量提取、评判并汇总目录中的全部会话")
    batch.add_argument("raw_dir", type=Path, help="包含原始会话 JSON 的目录")
    batch.add_argument("-o", "--out-dir", type=Path, required=True, help="输出目录")
    batch.add_argument("--config", type=Path, required=True, help="judge.config.json 路径")
    batch.add_argument("--turn", type=int, default=1, help="评判轮次（默认 1）")
    batch.add_argument("--skip-existing", action="store_true", help="若对应 .judge.json 已存在则跳过")
    batch.add_argument("--allow-mixed-rules", action="store_true", help="允许混合不同规则哈希的结果汇总")
    batch.add_argument("--force", action="store_true", help="覆盖已有视图与评判结果")
    args = parser.parse_args(argv)

    try:
        if args.command == "extract":
            view = read_view(args.session, args.turn)
            out = assert_writable_output(args.out)
            with _open_new(out, args.force) as file:
                json.dump(view, file, ensure_ascii=False, indent=2)
            print(f"已写出评判材料 {out}")
            return 0

        if args.command == "summarize":
            paths = resolve_result_paths(args.targets, args.pattern)
            summary = summarize_results(paths, allow_mixed_rules=args.allow_mixed_rules)
            md = render_summary_markdown(summary)
            print(md)
            if args.out:
                out = assert_writable_output(args.out)
                with _open_new(out, args.force) as file:
                    json.dump(summary, file, ensure_ascii=False, indent=2)
                md_out = assert_writable_output(out.with_suffix(".md"))
                with _open_new(md_out, args.force) as file:
                    file.write(md)
                print(f"已写出汇总：{out} 与 {md_out}")
            return 0

        if args.command == "batch":
            if not args.raw_dir.is_dir():
                raise ValueError(f"找不到原始会话目录：{args.raw_dir}")
            raw_files = sorted(args.raw_dir.glob("*.json"))
            if not raw_files:
                raise ValueError(f"目录中没有会话 JSON：{args.raw_dir}")
            judge_outputs = []
            for raw_file in raw_files:
                sid = raw_file.stem
                view_path = args.out_dir / f"{sid}-turn-{args.turn}.view.json"
                judge_path = args.out_dir / f"{sid}-turn-{args.turn}.judge.json"
                if args.skip_existing and judge_path.is_file():
                    print(f"跳过已评判：{judge_path.name}")
                    judge_outputs.append(judge_path)
                    continue
                view = read_view(raw_file, args.turn)
                out_view = assert_writable_output(view_path)
                with _open_new(out_view, args.force or True) as file:
                    json.dump(view, file, ensure_ascii=False, indent=2)
                cmd = ["judge", "--packet", str(out_view), "--config", str(args.config), "-o", str(judge_path)]
                if args.force:
                    cmd.append("--force")
                rc = cli.main(cmd)
                if rc != 0:
                    return rc
                judge_outputs.append(judge_path)
            summary = summarize_results(judge_outputs, allow_mixed_rules=args.allow_mixed_rules)
            md = render_summary_markdown(summary)
            print(md)
            sum_json = assert_writable_output(args.out_dir / "batch-summary.json")
            with _open_new(sum_json, True) as file:
                json.dump(summary, file, ensure_ascii=False, indent=2)
            sum_md = assert_writable_output(args.out_dir / "batch-summary.md")
            with _open_new(sum_md, True) as file:
                file.write(md)
            print(f"已写出批量汇总：{sum_json} 与 {sum_md}")
            return 0

        view, _, _, _ = read_json_file(args.packet)
        if not isinstance(view, dict) or view.get("adapter") != "geoai-chat" or view.get("intent_view_version") != "1":
            raise ValueError("请提供由 GeoAIChat extract 生成的评判材料。")
        _warn_if_rules_drifted(view)
        common = ["--packet", str(args.packet), "-o", str(args.out)]
        if getattr(args, "force", False):
            common.append("--force")
        if args.command == "judge":
            return cli.main(["judge", *common, "--config", str(args.config)])
        if args.manual_review:
            common.append("--manual-review")
        return cli.main(["parse-reply", str(args.reply), *common])
    except (ValueError, OSError, SafetyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _warn_if_rules_drifted(view):
    slots = view.get("required_slots") or {}
    current = load_rules()
    current_hash = rules_sha256(current)
    view_hash = slots.get("rules_sha256")
    view_ver = slots.get("rules_version")
    if not view_hash:
        print(
            f"警告：评判视图缺少必问参数规则哈希（版本 {view_ver}），当前规则为 {current['version']}（{current_hash[:12]}）；"
            "若用于横向对比或汇总，建议重新 extract。",
            file=sys.stderr,
        )
    elif view_hash != current_hash:
        print(
            f"警告：评判视图的必问参数规则（{view_ver}, {view_hash[:12]}）与当前规则表（{current['version']}, {current_hash[:12]}）不一致，"
            "建议重新 extract 以保证口径统一。",
            file=sys.stderr,
        )


def _open_new(out, force=False):
    out.parent.mkdir(parents=True, exist_ok=True)
    return out.open("w" if force else "x", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
