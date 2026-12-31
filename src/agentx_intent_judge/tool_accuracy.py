"""Unified tool-call accuracy metrics shared by AgentX and GeoAIChat adapters.

Single canonical formula (independent of intent score):
    accuracy = accurate_calls / total_calls

Every tool call is classified into one of four mutually exclusive buckets:
- accurate: non-noop, non-redundant-duplicate, and not failed
- noop_placeholder: placeholder / no-op call (e.g. print('noop'), ask_nothing)
- failed: execution failed (tool error receipt, traceback, ERROR code, malformed call)
- redundant_duplicate: consecutive (gap <= 1) identical tool + normalized arguments
  after a previous accurate call of the same signature
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
from typing import Any

ENV_HOST_ERROR_RE = re.compile(
    r"(?i)(线程|thread|lock|busy|occupied|正在使用|占用|凭据|credential|timeout|timed out|connection refused|connection reset|network|EXPERT_CALL_FAILED)"
)
EXPLORATORY_TOOLS = frozenset({
    "list_dir", "list_directory", "glob", "glob_search", "read_file", "find_by_name", "find_files",
})
EXPLORATORY_NOT_FOUND_RE = re.compile(
    r"(?i)(not found|no such file|does not exist|不存在|找不到目录|找不到文件|目录不存在|文件不存在|cannot find the path)"
)
ARG_SCHEMA_ERROR_RE = re.compile(
    r"(?i)(missing required|缺少.*参数|参数.*缺失|invalid.*argument|invalid.*param|unknown operation|未知.*operation|"
    r"不存在的工具|unknown tool|tool.*not found|json.*decode|parse.*error|xml|type error.*argument|unrecognized)"
)
CONTEXT_ERROR_RE = re.compile(
    r"(?i)(不在.*地图|not in.*map|layer.*not found|图层.*不存在|找不到图层|字段.*不存在|field.*not found|"
    r"workspace|000732|000800|活动地图|active map|no selected|未选中)"
)
API_SCRIPT_ERROR_RE = re.compile(
    r"(?i)(Traceback|AttributeError|TypeError|KeyError|ValueError|SyntaxError|ImportError|NameError|IndexError|"
    r"RuntimeError|Py4JError|Py4JException|ClassNotFoundException|JavaException|"
    r"ERROR\s*\d{3,}|ExecuteError|arcpy|openpyxl)"
)


def normalize_args_hash(arguments: Any) -> str:
    """Return a stable short SHA-256 hex digest of normalized tool arguments."""
    obj = arguments
    if isinstance(arguments, str):
        stripped = arguments.strip()
        if stripped and stripped[0] in "{[":
            try:
                obj = json.loads(stripped)
            except ValueError:
                obj = stripped
        else:
            obj = stripped
    try:
        canonical = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except TypeError:
        canonical = str(obj)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _bare_tool_name(tool_name: str) -> str:
    name = str(tool_name or "").strip()
    if "__" in name:
        name = name.split("__")[-1]
    if name.startswith("builtin_"):
        name = name[len("builtin_"):]
    return name.lower()


def classify_failure(tool_name: str, result_text: str = "", args_text: str = "") -> str:
    """Categorize a failed tool call for diagnostics (does not alter the canonical accuracy formula)."""
    text = str(result_text or "")
    bare = _bare_tool_name(tool_name)
    if ENV_HOST_ERROR_RE.search(text):
        return "env_host_error"
    if bare in EXPLORATORY_TOOLS and EXPLORATORY_NOT_FOUND_RE.search(text):
        return "exploratory_not_found"
    if ARG_SCHEMA_ERROR_RE.search(text) or ("<" in str(args_text or "") and ">" in str(args_text or "") and "operation" in str(args_text or "")):
        return "agent_arg_schema_error"
    if CONTEXT_ERROR_RE.search(text):
        return "agent_context_error"
    if API_SCRIPT_ERROR_RE.search(text):
        return "agent_api_script_error"
    return "other_failure"


def compute_tool_accuracy(events: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Compute unified tool-call accuracy from normalized per-call event dicts.

    Each event dict supports:
      - tool_name: str
      - args_hash: str (optional; empty string if unavailable)
      - is_noop: bool
      - failed: bool
      - failure_category: str | None (optional; auto-filled as 'other_failure' when failed=True)
      - call_ref: str (optional)
    """
    items = [e for e in (events or []) if isinstance(e, dict)]
    total = len(items)
    accurate = 0
    failed = 0
    noop = 0
    duplicate = 0
    failure_breakdown: Counter[str] = Counter()
    duplicate_refs: list[str] = []
    by_tool: dict[str, dict[str, Any]] = {}

    # Track the most recent accurate index per (tool_name, args_hash) for gap <= 1 duplicate detection.
    last_accurate_idx: dict[tuple[str, str], int] = {}

    for idx, ev in enumerate(items):
        tool_name = str(ev.get("tool_name") or "unknown")
        args_hash = str(ev.get("args_hash") or "")
        is_noop = bool(ev.get("is_noop"))
        is_failed = bool(ev.get("failed"))
        call_ref = ev.get("call_ref")

        tstat = by_tool.setdefault(tool_name, {
            "total": 0,
            "accurate": 0,
            "failed": 0,
            "noop_placeholder": 0,
            "redundant_duplicate": 0,
            "accuracy": None,
        })
        tstat["total"] += 1

        if is_noop:
            noop += 1
            tstat["noop_placeholder"] += 1
            continue

        if is_failed:
            failed += 1
            tstat["failed"] += 1
            cat = str(ev.get("failure_category") or "other_failure")
            failure_breakdown[cat] += 1
            continue

        sig = (tool_name, args_hash)
        prev_ok = last_accurate_idx.get(sig)
        if args_hash and prev_ok is not None and (idx - prev_ok) <= 2:
            duplicate += 1
            tstat["redundant_duplicate"] += 1
            if call_ref and len(duplicate_refs) < 10:
                duplicate_refs.append(str(call_ref))
            # Refresh last_accurate_idx so a 3rd/4th consecutive repeat is also caught.
            last_accurate_idx[sig] = idx
            continue

        accurate += 1
        tstat["accurate"] += 1
        if args_hash:
            last_accurate_idx[sig] = idx

    for tstat in by_tool.values():
        tstat["accuracy"] = round(tstat["accurate"] / tstat["total"], 4) if tstat["total"] else None

    sorted_by_tool = dict(
        sorted(by_tool.items(), key=lambda kv: (-kv[1]["total"], kv[0]))
    )
    accuracy = round(accurate / total, 4) if total else None

    return {
        "formula": "accurate_calls / total_calls",
        "total_calls": total,
        "accurate_calls": accurate,
        "inaccurate_calls": total - accurate,
        "failed_calls": failed,
        "noop_placeholder_calls": noop,
        "redundant_duplicate_calls": duplicate,
        "duplicate_call_refs": duplicate_refs,
        "accuracy": accuracy,
        "accuracy_pct": round(accuracy * 100, 2) if accuracy is not None else None,
        "failure_breakdown": dict(sorted(failure_breakdown.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_tool": sorted_by_tool,
        "note": "统一口径：准确工具数 / 总工具数（执行失败、占位空转、连续同参重复调用均计为不准确）；独立于意图识别分。",
    }


def aggregate_tool_accuracy(per_session: list[dict[str, Any] | None]) -> dict[str, Any]:
    """Aggregate per-session tool_call_accuracy blocks across a batch (AgentX & GeoAIChat shared)."""
    total_calls = 0
    accurate_calls = 0
    failed_calls = 0
    noop_calls = 0
    duplicate_calls = 0
    session_accuracies: list[float] = []
    failure_breakdown: Counter[str] = Counter()
    by_tool: dict[str, dict[str, Any]] = {}

    for block in per_session:
        if not isinstance(block, dict):
            continue
        tc = int(block.get("total_calls") or 0)
        ac = int(block.get("accurate_calls") or 0)
        fc = int(block.get("failed_calls") or 0)
        nc = int(block.get("noop_placeholder_calls") or 0)
        dc = int(block.get("redundant_duplicate_calls") or 0)
        total_calls += tc
        accurate_calls += ac
        failed_calls += fc
        noop_calls += nc
        duplicate_calls += dc
        if tc > 0 and isinstance(block.get("accuracy"), (int, float)):
            session_accuracies.append(float(block["accuracy"]))
        for k, v in (block.get("failure_breakdown") or {}).items():
            failure_breakdown[k] += int(v or 0)
        for tname, tstat in (block.get("by_tool") or {}).items():
            if not isinstance(tstat, dict):
                continue
            agg = by_tool.setdefault(tname, {
                "total": 0,
                "accurate": 0,
                "failed": 0,
                "noop_placeholder": 0,
                "redundant_duplicate": 0,
                "accuracy": None,
            })
            agg["total"] += int(tstat.get("total") or 0)
            agg["accurate"] += int(tstat.get("accurate") or 0)
            agg["failed"] += int(tstat.get("failed") or 0)
            agg["noop_placeholder"] += int(tstat.get("noop_placeholder") or 0)
            agg["redundant_duplicate"] += int(tstat.get("redundant_duplicate") or 0)

    for agg in by_tool.values():
        agg["accuracy"] = round(agg["accurate"] / agg["total"], 4) if agg["total"] else None

    sorted_by_tool = dict(sorted(by_tool.items(), key=lambda kv: (-kv[1]["total"], kv[0])))
    micro = round(accurate_calls / total_calls, 4) if total_calls else None
    macro = round(sum(session_accuracies) / len(session_accuracies), 4) if session_accuracies else None

    return {
        "formula": "accurate_calls / total_calls",
        "sessions_with_tools": len(session_accuracies),
        "total_calls": total_calls,
        "accurate_calls": accurate_calls,
        "inaccurate_calls": total_calls - accurate_calls,
        "failed_calls": failed_calls,
        "noop_placeholder_calls": noop_calls,
        "redundant_duplicate_calls": duplicate_calls,
        "micro_accuracy": micro,
        "micro_accuracy_pct": round(micro * 100, 2) if micro is not None else None,
        "macro_accuracy": macro,
        "macro_accuracy_pct": round(macro * 100, 2) if macro is not None else None,
        "failure_breakdown": dict(sorted(failure_breakdown.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_tool": sorted_by_tool,
    }


def render_tool_accuracy_sections(agg: dict[str, Any] | None, *, top_tools: int = 15) -> list[str]:
    """Render shared markdown breakdown tables for batch reports (AgentX & GeoAIChat)."""
    if not isinstance(agg, dict) or not agg.get("total_calls"):
        return []
    lines: list[str] = []
    by_tool = agg.get("by_tool") or {}
    if by_tool:
        lines.extend([
            "## 工具调用准确率明细（按工具名，Top 15）",
            "",
            "| 工具名 | 总调用 | 准确 | 失败 | 占位空转 | 同参重复 | 准确率 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for tname, stat in list(by_tool.items())[:top_tools]:
            acc = f"{round(stat['accuracy'] * 100, 1)}%" if stat.get("accuracy") is not None else "-"
            lines.append(
                f"| `{tname}` | {stat['total']} | {stat['accurate']} | {stat['failed']} | "
                f"{stat['noop_placeholder']} | {stat['redundant_duplicate']} | {acc} |"
            )
        lines.append("")
    fb = agg.get("failure_breakdown") or {}
    if fb:
        labels = {
            "agent_api_script_error": "API / 脚本语法与参数错",
            "agent_arg_schema_error": "工具参数格式 / 缺参 / 未知工具",
            "agent_context_error": "地图 / 字段 / 工作空间上下文错",
            "env_host_error": "宿主环境 / 线程占用 / 连接异常",
            "exploratory_not_found": "只读探测路径不存在",
            "other_failure": "其他执行失败",
        }
        lines.extend([
            "## 失败调用归因分布（诊断参考）",
            "",
            "| 归因类别 | 失败次数 | 占比 |",
            "| --- | ---: | ---: |",
        ])
        total_f = sum(fb.values()) or 1
        for code, cnt in fb.items():
            pct = f"{round(cnt / total_f * 100, 1)}%"
            lines.append(f"| `{code}`（{labels.get(code, code)}） | {cnt} | {pct} |")
        lines.append("")
    return lines
