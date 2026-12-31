"""Resumable paired evaluation over already recorded GIS sessions."""
import json
import math
import re
import sys
import tempfile
import time
from argparse import Namespace
from collections import Counter
from dataclasses import replace
from pathlib import Path

from .. import judge_api
from ..audit import EXTRACTOR_VERSION, digest, request_audit, token_estimate
from ..safety import SafetyError, assert_readable_session, assert_writable_output
from .adjudication import PROMPT, build_messages
from .comparison import compare_batch
from .comparison_inputs import _verified
from .gold import parse_json, require
from .performance import TASK_PROMPT, build_performance, measurements
from .report import diagnostics, render_report
from .runner import _view, judge_fixed


def _save(path, value):
    """One rename commits a complete result, even when the process is interrupted."""
    target = assert_writable_output(path)
    require(target == path, f"输出路径包含重定向 {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    with tempfile.NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8",
                                     delete=False, suffix=".tmp") as stream:
        tmp = Path(stream.name)
        stream.write(text)
    try:
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path):
    return parse_json(assert_readable_session(path).read_text(encoding="utf-8-sig"))


def _prepare(root, plan, resume):
    file = root / "plan.json"
    root.mkdir(parents=True, exist_ok=True)
    if resume:
        require(file.is_file() and _read(file) == plan,
                "续评计划不匹配，请核对输入目录、轮次、金标准、评分配置及裁判参数，或使用新目录")
    else:
        require(not any(root.iterdir()), "输出目录非空，请指定新目录或用 --resume 续评")
        _save(file, plan)


def _cached(path, view, task, cases, header, config, client):
    saved = _read(path)
    key, score, profile = _verified(saved, task.adapter, cases, header, config)
    require(key == (task.case_id, task.run_id) and saved["request_audit"]["view_sha256"] == digest(view)
            and profile["origin"] == "model_api", "会话或轮次已改变")
    expected = dict(judge_model=client.model, endpoint_host=client.host, temperature=client.temperature,
                    max_tokens=client.max_tokens, extra_body_sha256=digest(client.extra_body),
                    extractor_version=EXTRACTOR_VERSION)
    require(all(profile[k] == v for k, v in expected.items()), "缓存裁判参数已改变")
    return saved, score, profile


def _retire(path, record):
    # Directory comparisons only read *.json. Keep obsolete evidence outside that set.
    if path.exists():
        require(assert_writable_output(path) == path and path.is_file(), "缓存路径无效")
        archived = path.with_suffix(f".{time.time_ns()}.stale")
        path.rename(archived)
        record["archived"] = archived.name


def _evaluate(task, path, record, client, cases, header, config, retries, delay):
    if not task.session.is_file():
        _retire(path, record)
        record.update(status="missing", error="会话缺失")
        return None
    case = cases[task.case_id]
    try:
        view = _view(task)
        messages = build_messages(case, view)
        record.update(product_metrics=view.get("product_metrics", {}), session_id=view.get("session_id"))
    except (ValueError, OSError, SafetyError, TypeError, KeyError, AttributeError, IndexError) as exc:
        _retire(path, record)
        record.update(status="invalid", error=f"会话或命令校验失败（{type(exc).__name__}），请检查格式、题号和轮次")
        return None
    try:
        request_audit(messages, client.max_input_bytes, view.get("model"), client.model)
        require(token_estimate("".join(m["content"] for m in messages)) <= client.max_input_tokens,
                "超出输入限制")
    except ValueError:
        _retire(path, record)
        record.update(status="invalid", error="超过裁判输入限制，未发送")
        return None
    if path.exists():
        try:
            cached = _cached(path, view, task, cases, header, config, client)
        except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError):
            _retire(path, record)
        else:
            record.update(status="reused")
            return cached
    for attempt in range(retries + 1):
        record["attempts"] += 1
        permanent = False
        try:
            result = judge_fixed(task, case, header, config, view=view, client=client)
            result.update(header)
            _, score, profile = _verified(result, task.adapter, cases, header, config)
        except judge_api.JudgeRequestError as exc:
            error = f"HTTP {exc.status}" if exc.status is not None else "网络异常"
            permanent = not exc.retryable
        except (TimeoutError, ConnectionError, OSError):
            error = "网络异常"
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            error = "裁判回复结构或复算校验失败"
        else:
            _save(path, result)
            record.update(status="completed")
            return result, score, profile
        record.setdefault("errors", []).append(error)
        if permanent or attempt == retries:
            record.update(status="failed", error=error)
            return None
        time.sleep(min(60, delay * 2 ** min(attempt, 20)))


def run_batch(args, cases, header, config):
    roots = {"agentx": args.agentx.resolve(), "geoai-chat": args.geoai_chat.resolve()}
    root = assert_writable_output(args.out_dir)
    require(all(p.is_dir() and not root.is_relative_to(p) and not p.is_relative_to(root) for p in roots.values()),
            "请提供已有会话目录，输出目录须在会话目录之外")
    require(args.turn > 0 and len(set(args.runs)) == len(args.runs)
            and all(re.fullmatch(r"[A-Za-z0-9_-]+", r) for r in args.runs)
            and len({r.casefold() for r in args.runs}) == len(args.runs), "轮次无效或重复")
    observed = measurements(args.measurements, cases, args.runs)
    client = judge_api.load_config(args.config)
    retries = client.retries if args.retries is None else args.retries
    require(retries >= 0 and math.isfinite(args.retry_delay) and args.retry_delay >= 0, "重试参数无效")
    client = replace(client, retries=0)  # One retry budget across transport and malformed responses.
    plan = dict(header, scoring_version=config["version"], score_sha256=digest(config),
                inputs={k: str(v) for k, v in roots.items()}, runs=args.runs, turn=args.turn,
                extractor=EXTRACTOR_VERSION, prompt=digest(PROMPT.read_text(encoding="utf-8") + TASK_PROMPT),
                endpoint=digest(client.url), model=client.model, temperature=client.temperature,
                max_tokens=client.max_tokens, extra_body=digest(client.extra_body))
    _prepare(root, plan, args.resume)
    entries, sources = [], []
    profile = None
    sides = {adapter: {} for adapter in roots}
    active = [cid for cid, c in cases.items() if any("na_reason" not in cp for cp in c["checkpoints"])]
    require(active, "没有适用的评测题")
    progress = dict(planned=2 * len(active) * len(args.runs), state="running", entries=entries)
    _save(root / "progress.json", progress)
    try:
        for run in args.runs:
            for cid in active:
                for adapter, folder in roots.items():
                    session = folder / f"{cid}.json" if args.runs == ["1"] else folder / run / f"{cid}.json"
                    task = Namespace(case_id=cid, adapter=adapter, session=session, packet=None,
                                     config=args.config, run_id=run, experts_dir=None, reply=None,
                                     replay=None, turn=args.turn if adapter == "geoai-chat" else None)
                    dest = root / adapter / f"{cid}.{run}.json"
                    record = dict(case_id=cid, run_id=run, adapter=adapter, attempts=0)
                    data = _evaluate(task, dest, record, client, cases, header, config, retries, args.retry_delay)
                    if data:
                        result, score, current = data
                        require(profile is None or profile == current, "裁判配置不一致，停止汇总")
                        profile = current
                        sides[adapter][cid, run] = score
                        audit = result["request_audit"]
                        sources.append(dict(case_id=cid, run_id=run, adapter=adapter,
                                            file=str(dest.relative_to(root)), session_id=result.get("session_id"),
                                            view_sha256=audit["view_sha256"], reply_sha256=audit["reply_sha256"]))
                    entries.append(record)
                    _save(root / "progress.json", progress)
    except KeyboardInterrupt:
        progress["state"] = "interrupted"
        _save(root / "progress.json", progress)
        print("已中断。使用原命令加 --resume 续评。", file=sys.stderr)
        return 130

    report = compare_batch(cases, config, sides["agentx"], sides["geoai-chat"], args.runs)
    counts = Counter(r["status"] for r in entries)
    incomplete = len(entries) != len(sources)
    report.update(header, scoring_version=config["version"], score_sha256=plan["score_sha256"],
                  judge_profile=profile, sources=sources,
                  batch=dict(planned=len(entries), counts=dict(counts),
                             retries=sum(max(0, r["attempts"] - 1) for r in entries),
                             issues=[r for r in entries if r["status"] not in ("completed", "reused")]))
    report["diagnostics"] = diagnostics(report)
    unjudged = {(r["adapter"], r["case_id"], r["run_id"]): r for r in report["batch"]["issues"]}
    report["performance"] = build_performance(report, sides, observed, unjudged)
    _save(root / "comparison.json", report)
    _save(root / "comparison.md", render_report(report))
    progress.update(state="partial" if incomplete else "completed", counts=dict(counts))
    _save(root / "progress.json", progress)
    print(f"已验证 {len(sources)}/{len(entries)} 条，入选 {len(report['selected_ids'])}/{len(active)} 题。"
          f"{report['conclusion']}。报告 {root / 'comparison.md'}")
    return 1 if incomplete else 0
