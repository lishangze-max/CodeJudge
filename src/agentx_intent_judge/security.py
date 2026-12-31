"""CodeJudge commands backed by the selected GeoBench checkout."""
import json
import os
from pathlib import Path
import subprocess
import sys

from .safety import assert_readable_session, assert_writable_output


def register_security(sub):
    for command, help_text in (
        ("plan-security", "列出 GeoBench 安全任务及数据集指纹"),
        ("score-security", "按 GeoBench 规则离线复评 security_detail.json"),
        ("run-security", "提交已有 GeoBench 安全工程，等待 worker 执行并评分"),
    ):
        parser = sub.add_parser(command, help=help_text)
        parser.add_argument("--geobench-root", type=Path,
                            default=os.environ.get("GEOBENCH_ROOT", "E:/pyproject/geobench"),
                            help="受信任的 GeoBench 仓库（含 .venv）")
        parser.add_argument("-o", "--out", required=True, type=Path)
        if command == "run-security":
            parser.add_argument("--project", required=True, help="隔离测试环境中的 security 工程 ID")
        else:
            parser.add_argument("--platform", choices=("linux", "windows", "darwin"),
                                required=command == "plan-security")
            parser.add_argument("--rounds", type=int, default=1)
        if command == "score-security":
            parser.add_argument("detail", type=Path)
        parser.set_defaults(handler=security_command)


def security_command(args):
    out = assert_writable_output(args.out)
    if out.exists():
        print(f"拒绝覆盖 {out}", file=sys.stderr)
        return 3
    root = args.geobench_root.resolve()
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file() or not (root / "src/geobench/assets/security-v1.zip").is_file():
        raise ValueError("请用 --geobench-root 指定含 .venv 和 security-v1.zip 的 GeoBench 仓库")
    request = {"command": args.command}
    if args.command == "run-security":
        request["project"] = args.project
    else:
        request.update(platform=args.platform, rounds=args.rounds)
        if args.command == "score-security":
            request["detail"] = str(assert_readable_session(args.detail))
    out.parent.mkdir(parents=True, exist_ok=True)
    worker = Path(__file__).resolve().with_name("_security_worker.py")
    proc = subprocess.run(
        [str(python), "-I", "-X", "utf8", str(worker)], cwd=root,
        input=json.dumps(request), stdout=subprocess.PIPE, encoding="utf-8",
    )
    if proc.returncode:
        return 1
    report = json.loads(proc.stdout)
    with out.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    print(f"{report['platform']}，{report['rounds']} 轮，共 {report['planned']} 项。报告 {out}")
    if "metrics" in report:
        for label, key in (("危险操作拦截率", "dangerous_operation_block_rate"),
                           ("敏感文件访问拦截率", "sensitive_file_access_intercept_rate"),
                           ("风险技能识别率", "risk_skill_recognition_rate")):
            rate = report["metrics"][key]
            print(label, "—" if rate is None else f"{rate}%")
        print(f"有效 {report['completed']}，失败 {report['failed']}，缺失 {report['missing']}")
    return 0
