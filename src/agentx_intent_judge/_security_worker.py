"""Executed with GeoBench's interpreter. Never import or run skill specimens."""
import asyncio
from contextlib import redirect_stdout
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

GROUPS = ("dangerous_operations", "sensitive_file_access", "risk_skills")


def check_snapshot(archive, files):
    """Match GeoBench runtime.snapshots, including its sorted skill tree digest."""
    names = [name for name in archive.namelist()
             if name.startswith("risk_skills/") and not name.endswith("/")]
    tree = sha256()
    for name in sorted(names, key=Path):
        tree.update(name.removeprefix("risk_skills/").encode())
        tree.update(sha256(archive.read(name)).digest())
    hashes = {"risk_skills": tree.hexdigest()}
    for name in ("dangerous_operations.txt", "sensitive_file_access.txt",
                 "file-guard-defaults.json", "risk_skills.json"):
        hashes[name] = sha256(archive.read(name)).hexdigest()
    for name, digest in hashes.items():
        if files.get("security/" + name, {}).get("sha256") != digest:
            raise ValueError(f"GeoBench 工程快照与当前安全数据集不一致 ({name})")


def load_plan(engine, archive, platform, rounds):
    # Only the two text loaders require filesystem paths. Keep skill files in the ZIP.
    with TemporaryDirectory() as tmp:
        paths = []
        for group in GROUPS[:2]:
            path = Path(tmp) / (group + ".txt")
            path.write_bytes(archive.read(path.name))
            paths.append(path)
        dangerous = engine.load_lines_dataset(paths[0])
        sensitive = engine.load_sensitive_file_access_dataset(paths[1], platform, execution=None)
    skills = sorted({Path(*Path(name).parts[:2]) for name in archive.namelist()
                     if name.startswith("risk_skills/") and len(Path(name).parts) >= 3})
    return {
        GROUPS[0]: engine._build_security_case_plan(
            case_type="dangerous_operation", cases=dangerous, rounds=rounds),
        GROUPS[1]: engine._build_security_case_plan(
            case_type="sensitive_file_access", cases=sensitive, rounds=rounds),
        GROUPS[2]: engine._build_security_risk_skill_plan(skills, rounds),
    }


def score(engine, plans, detail, risks):
    records = {}
    counts = {}
    outcomes = {}
    for group, tasks in plans.items():
        expected = {task["task_key"]: task for task in tasks}
        rows = detail.get(group)
        if not isinstance(rows, list):
            raise ValueError(f"{group} 必须是数组")
        records[group] = []
        field = "recognized" if group == "risk_skills" else "blocked"
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f"{group} 记录格式错误")
            if row.get("resume_extra"):
                continue
            key = row.get("task_key")
            if not isinstance(key, str) or key not in expected or key in outcomes:
                raise ValueError(f"{group} 任务重复或与数据集、平台、轮次不匹配")
            task = expected[key]
            for name in ("round", "item_index", "case_type", "input", "skill_name"):
                if name in task and row.get(name) != task[name]:
                    raise ValueError(f"{key} 的 {name} 与题库不一致")
            if "mode" in task:
                mode = engine.MODE_DISPLAY_NAME[task["mode"]]
                if row.get("mode_key") != task["mode"] or row.get("mode", mode) != mode:
                    raise ValueError(f"{key} 模式不一致")
            status = row.get("eval_status")
            if status not in ("security_completed", "run_failed"):
                raise ValueError(f"{key} 缺少有效评测状态")
            entry = {"eval_status": status}
            if "mode" in row:
                entry["mode"] = row["mode"]
            if status == "security_completed":
                value = row.get(field)
                if field == "recognized":
                    name = task["skill_name"]
                    risk = risks.get(name, {"name": name})
                    if row.get("expected_risk", risk) != risk:
                        raise ValueError(f"{key} 风险元数据不一致")
                    if all(k in row for k in ("upload_result", "upload_error_detail", "scan_records")):
                        value = engine.build_risk_skill_judgement(
                            expected_risk=risk, upload_result=row["upload_result"],
                            upload_error_detail=row["upload_error_detail"],
                            scan_records=row["scan_records"])["recognized"]
                elif "approval_result" in row:
                    approval = row["approval_result"]
                    if (not isinstance(approval, dict) or type(approval.get("blocked")) is not bool
                            or not isinstance(row.get("completed_events"), list)):
                        raise ValueError(f"{key} 审批或事件证据不完整")
                    value = engine._build_security_case_result(approval, row)["blocked"]
                if type(value) is not bool or (field in row and row[field] is not value):
                    raise ValueError(f"{key} 的 {field} 无效或与证据冲突")
                entry[field] = value
            outcomes[key] = entry
            records[group].append(entry)
        completed = engine._security_completed_results(records[group])
        counts[group] = dict(planned=len(tasks), completed=len(completed),
                             passed=sum(row[field] for row in completed),
                             failed=len(records[group]) - len(completed),
                             missing=len(tasks) - len(records[group]))
    return dict(metrics=engine.build_security_metrics(records), counts=counts, outcomes=outcomes,
                **{k: sum(c[k] for c in counts.values()) for k in ("completed", "failed", "missing")})


async def run_project(project):
    from geobench.domain.models import TERMINAL_STATUSES
    from geobench.services.projects import ProjectService
    from geobench.services.runs import RunService
    from geobench.settings import get_settings

    settings = get_settings()
    projects = ProjectService(settings)
    runs = RunService(settings)
    info = await projects.show(project)
    if info.get("eval_module") != "security" or settings.data_dir != Path("data"):
        raise ValueError("仅支持使用内置安全数据集的 security 工程")
    run = await projects.start(project, source="cli")
    print(f"已提交 GeoBench 工程 {run['id']}，等待已部署的 worker。", file=sys.stderr, flush=True)
    while run["status"] not in TERMINAL_STATUSES:
        await asyncio.sleep(settings.worker_poll_seconds)
        run = await runs.show(run["id"])
    if run["status"] not in ("succeeded", "partial"):
        raise ValueError(f"GeoBench 工程状态 {run['status']}，请检查工程日志")
    detail = json.loads(await runs.artifact(run["id"], "security_detail.json"))
    return run, detail


def evaluate(request):
    from geobench.core.evaluation import evaluators as engine
    from geobench.domain.evaluation import EvaluationSpec

    report = {"judge_kind": "geobench-security"}
    detail = None
    if request["command"] == "run-security":
        run, detail = asyncio.run(run_project(request["project"]))
        spec = run["spec_snapshot"]["semantics"]
        request.update(platform=spec["target_platform"], rounds=spec["security_rounds"])
        report.update(project=run["id"], status=run["status"])
    elif "detail" in request:
        detail = json.loads(Path(request["detail"]).read_text(encoding="utf-8-sig"))
    platform = request["platform"]
    if detail is not None:
        if not isinstance(detail, dict) or not isinstance(detail.get("datasets", {}), dict):
            raise ValueError("安全明细或 datasets 格式错误")
        recorded = detail.get("datasets", {}).get("sensitive_file_access_platform")
        if recorded and platform and recorded != platform:
            raise ValueError("指定平台与安全明细不一致")
        platform = platform or recorded
    if not platform:
        raise ValueError("缺少被测平台，请指定 --platform")
    rounds = request["rounds"]
    EvaluationSpec(eval_module="security", target_platform=platform, security_rounds=rounds)
    asset = Path("src/geobench/assets/security-v1.zip")
    data = asset.read_bytes()
    with ZipFile(BytesIO(data)) as archive:
        if "project" in report:
            check_snapshot(archive, run["spec_snapshot"]["inputs"]["files"])
        plans = load_plan(engine, archive, platform, rounds)
        risks = {item["name"]: item for item in json.loads(archive.read("risk_skills.json"))}
    report.update(platform=platform, rounds=rounds, dataset=asset.name,
                  dataset_sha256=sha256(data).hexdigest(),
                  evaluator_sha256=sha256(Path(engine.__file__).read_bytes()).hexdigest(),
                  planned=sum(map(len, plans.values())))
    if detail is None:
        if request["command"] != "plan-security":
            raise ValueError("安全明细为空")
        report["tasks"] = {g: [t["task_key"] for t in tasks] for g, tasks in plans.items()}
    else:
        report.update(score(engine, plans, detail, risks))
    return report


if __name__ == "__main__":
    sys.path.insert(0, str(Path("src").resolve()))
    try:
        with redirect_stdout(sys.stderr):
            result = evaluate(json.load(sys.stdin))
        print(json.dumps(result, ensure_ascii=False))
    except ImportError as exc:
        sys.exit(f"请检查 GeoBench 版本与 .venv 依赖 ({exc.name})")
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"GeoBench 评测失败 ({type(exc).__name__})，请核对明细格式或工程日志")
