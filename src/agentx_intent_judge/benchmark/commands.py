"""Local benchmark commands, kept separate from automatic session judging."""
import json
from pathlib import Path

from ..safety import assert_readable_session, assert_writable_output
from .gold import DEFAULT_CONFIG, DEFAULT_GOLD, load_config, load_gold, parse_json, require, summarize
from .scoring_v51 import coverage_policy, score_case


def register(sub):
    batch = sub.add_parser("batch-v51", help="按冻结用例批量裁判双平台会话并生成对比报告")
    batch.add_argument("--agentx", type=Path, required=True)
    batch.add_argument("--geoai-chat", type=Path, required=True)
    batch.add_argument("--config", type=Path, required=True)
    batch.add_argument("--out-dir", type=Path, required=True)
    batch.add_argument("--runs", nargs="+", default=["1"])
    batch.add_argument("--turn", type=int, default=1, help="GeoAIChat 用户轮次")
    batch.add_argument("--resume", action="store_true", help="校验并复用本批次已完成的单题结果")
    batch.add_argument("--retries", type=int, help="额外重试次数，默认使用端点配置")
    batch.add_argument("--retry-delay", type=float, default=1.0, help="指数退避初始秒数")
    compare = sub.add_parser("compare-v51", help="比较 AgentX 与 GeoAIChat 的固定金标准评判结果")
    compare.add_argument("--agentx", type=Path, nargs="+", required=True, help="AgentX 结果文件或专用目录")
    compare.add_argument("--geoai-chat", type=Path, nargs="+", required=True, help="GeoAIChat 结果文件或专用目录")
    compare.add_argument("--runs", nargs="+", default=["1"], help="计划运行的轮次编号，默认 1")
    compare.add_argument("-o", "--out", type=Path)
    for command in (batch, compare):
        command.add_argument("--measurements", type=Path, help="可选的产品实测及独立验收记录 JSONL")
    judge = sub.add_parser("judge-v51", help="按固定金标准逐项裁判并校验来源")
    source = judge.add_mutually_exclusive_group(required=True)
    source.add_argument("session", type=Path, nargs="?")
    source.add_argument("--packet", type=Path)
    judge.add_argument("--case-id", required=True)
    judge.add_argument("--run-id", help="评测重复轮次，默认 1，区别于会话中的 --turn")
    judge.add_argument("--adapter", choices=["agentx", "geoai-chat"])
    judge.add_argument("--turn", type=int)
    judge.add_argument("--experts-dir", type=Path)
    mode = judge.add_mutually_exclusive_group(required=True)
    mode.add_argument("--config", type=Path, help="调用裁判端点")
    mode.add_argument("--reply", type=Path, help="离线校验未绑定的人工或模拟回复")
    mode.add_argument("--replay", type=Path, help="以原输入复核已保存的裁判记录")
    judge.add_argument("-o", "--out", type=Path, required=True)
    imp = sub.add_parser("gold-import", help="从审核后的 Excel 冻结金标准")
    imp.add_argument("workbook", type=Path)
    imp.add_argument("--gold-version", required=True)
    imp.add_argument("-o", "--out", type=Path, required=True)
    imp.set_defaults(handler=import_gold)
    check = sub.add_parser("gold-check", help="校验金标准并显示权重及门槛")
    score = sub.add_parser("score-v51", help="按冻结金标准计算已判定的单题 JSON")
    score.add_argument("ratings", type=Path)
    score.add_argument("-o", "--out", type=Path)
    for command in (check, score, judge, compare, batch):
        command.add_argument("--gold", type=Path, default=DEFAULT_GOLD)
        command.add_argument("--scoring", type=Path, default=DEFAULT_CONFIG)
        command.set_defaults(handler=run)


def _write(path, text):
    if path is None:
        print(text)
        return
    out = assert_writable_output(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


def import_gold(args):
    from .workbook import freeze
    _write(args.out, freeze(assert_readable_session(args.workbook), args.gold_version))
    return 0


def run(args):
    header, cases = load_gold(assert_readable_session(args.gold))
    config = load_config(assert_readable_session(args.scoring))
    if args.command == "batch-v51":
        from .batch import run_batch
        return run_batch(args, cases, header, config)
    if args.command == "gold-check":
        result = summarize(cases, config)
    elif args.command == "compare-v51":
        from .comparison_inputs import compare_files
        result = compare_files(cases, header, config, args.agentx, args.geoai_chat, args.runs,
                               measurements_path=args.measurements)
    elif args.command == "judge-v51":
        from .runner import judge_fixed
        require(args.case_id in cases, f"未知用例 {args.case_id}")
        out = assert_writable_output(args.out)
        require(not out.exists(), f"输出已存在 {out}")
        result = judge_fixed(args, cases[args.case_id], header, config)
    else:
        data = parse_json(assert_readable_session(args.ratings).read_text(encoding="utf-8-sig"))
        require(isinstance(data, dict) and isinstance(data.get("case_id"), str)
                and data["case_id"] in cases, "缺少或未知用例编号")
        for field in ("gold_version", "gold_sha256"):
            require(data.get(field, header[field]) == header[field], f"金标准不匹配 {field}")
        result = score_case(cases[data["case_id"]], data.get("ratings"), config)
    result.update(header)
    if "coverage_policy" not in result:
        result["coverage_policy"] = coverage_policy(cases, config)
    _write(getattr(args, "out", None), json.dumps(result, ensure_ascii=False, indent=2))
    return 0
