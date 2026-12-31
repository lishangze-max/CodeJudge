"""Product measurements only. Never infer task completion from intent scores."""
import math
from collections import Counter
from datetime import datetime
from statistics import mean, median

from ..audit import digest
from ..safety import assert_readable_session
from .gold import parse_json, require

PLATFORMS = ("agentx", "geoai-chat")
OUTCOMES = ("success", "failed", "system_failure", "unknown")
TASK_PROMPT = """
在顶层另加 task_completed（JSON 布尔值）和 task_completed_reason（字符串）。二者与意图 ratings 独立。
依据用户原始命令、实际执行事件和最终回答判断用户明确要求的操作、约束和交付是否全部完成。不要用意图检查点、意图得分或预设工具路径推导任务成败。
可直接在回答中交付的结果可依据最终回答判断。需要实际操作时，计划、调用动作或空泛的完成声明不足以证明完成。
全部完成返回 true 且原因留空。必要要求未满足或会话不足以确认完成返回 false，并用一句话说明根因或缺少的依据。
中途失败后已恢复，或完成后无关的扩展操作失败，不影响成功。"""

# Preserve the original message bytes for archived request digests.
TASK_PROMPT_V1 = """
在顶层另加 task_outcome，与 ratings 独立，不得据此改写意图判定。
格式 {"status":"success|failed|unknown","reason":"具体交付证据或未完成原因","evidence":[{"ref":"记录ID","quote":"连续原文"}]}。
核对用户要求的实际操作、全部明确的产出和约束。仅当工具返回等可核验证据表明任务实际完成且全部要求满足，才判 success。计划、口头承诺、只说完成、仅调用工具均不能证明成功。
明确未完成或违反必要约束判 failed。中途失败后已恢复，或成功交付后的无关操作失败，不判任务失败。没有充分证据判 unknown。非 unknown 必须给出智能体证据，成功必须含实际工具返回。"""


def _seconds(start, end):
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        def parse(value):
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        seconds = (parse(end) - parse(start)).total_seconds()
        return seconds if seconds >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _tokens(usage):
    usage = usage if isinstance(usage, dict) else {}
    def count(*names):
        return next((usage[k] for k in names if type(usage.get(k)) is int and usage[k] >= 0), None)
    inputs = count("input_tokens", "prompt_tokens", "inputTokens", "promptTokens")
    outputs = count("output_tokens", "completion_tokens", "outputTokens", "completionTokens")
    total = count("total_tokens", "totalTokens")
    if total is None and inputs is not None and outputs is not None:
        total = inputs + outputs
    return dict(input_tokens=inputs, output_tokens=outputs, total_tokens=total)


def measure(session, adapter, *, start=None, end=None, single=True, grouped_task=False):
    """AgentX usage is the main session's reported value, not a sum of expert logs."""
    geo = adapter == "geoai-chat"
    agent = session.get("agent")
    state = session if geo else (agent.get("state") if isinstance(agent, dict) else {})
    if not isinstance(state, dict):
        return {}
    messages = state.get("messages" if geo else "context") or []
    if not isinstance(messages, list):
        return {}
    messages = [m for m in messages[start:end] if isinstance(m, dict)]
    users = [m for m in messages if m.get("role") == "user"]
    replies = [m for m in messages if m.get("role") == "assistant"]
    if not geo and not grouped_task:
        single = len(users) == 1
    tokens = _tokens(None)
    source = None
    if single:
        for key in ("usage", "stats"):
            values = _tokens(state.get(key))
            if values["total_tokens"] is not None:
                tokens, source = values, key
                break
    if not source and replies and (geo or single):
        # Do not combine partial usage with an explicit total or a cache counter.
        parts = [_tokens(m.get("usage")) for m in replies]
        if all(p["total_tokens"] is not None for p in parts):
            tokens = {k: sum(p[k] for p in parts) if all(p[k] is not None for p in parts) else None
                      for k in tokens}
            source = "assistant.usage"
    start_at = users[0] if users else {}
    terminal = replies[-1] if replies and messages[-1] is replies[-1] else {}
    duration = _seconds(start_at.get("created_at") or start_at.get("createdAt"),
                        terminal.get("finished_at") or terminal.get("finishedAt"))
    if not single and not geo:
        duration = None
    terminal_status = (state.get("failure_type") or state.get("status")) if single else None
    failure = terminal_status if terminal_status in (
        "agentx_run_failed", "agentx_run_cancelled", "agentx_execution_timeout",
        "agentx_waiting_input", "empty_terminal_events",
        "run_failed", "run_cancelled", "execution_timeout", "failed", "cancelled", "timeout"
    ) else None
    return dict(**tokens, token_source=source, task_total_time_seconds=duration, system_failure=failure,
                time_source="message" if duration is not None else None,
                session_seconds=_seconds(state.get("startedAt"), state.get("endedAt")) if geo and single else None)


def measurements(path, cases, runs):
    """Optional monitored execution or independently checked deliverables, keyed per attempt."""
    records = {}
    if not path:
        return records
    for line in assert_readable_session(path).read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        row = parse_json(line)
        require(isinstance(row, dict) and set(row) <= {
            "case_id", "adapter", "run_id", "session_id", "total_tokens", "input_tokens", "output_tokens",
            "task_total_time_seconds", "status", "source", "reason"}, "实测记录字段错误")
        key = (row.get("adapter"), row.get("case_id"), row.get("run_id", "1"))
        require(all(isinstance(x, str) for x in key) and key[0] in PLATFORMS and key[1] in cases
                and key[2] in runs and key not in records, "实测记录重复或不属于本批次")
        require(isinstance(row.get("source"), str) and row["source"].strip(), "实测记录须注明来源")
        if "status" in row:
            require(row["status"] in OUTCOMES and isinstance(row.get("reason"), str) and row["reason"].strip(),
                    "任务状态或依据无效")
        for k in ("total_tokens", "input_tokens", "output_tokens"):
            if k in row:
                require(type(row[k]) is int and row[k] >= 0, f"{k} 须为非负整数")
        if "input_tokens" in row or "output_tokens" in row:
            require("input_tokens" in row and "output_tokens" in row and
                    row.get("total_tokens", row["input_tokens"] + row["output_tokens"]) ==
                    row["input_tokens"] + row["output_tokens"], "输入和输出 token 必须齐全且与总量一致")
        if "task_total_time_seconds" in row:
            seconds = row["task_total_time_seconds"]
            require(type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0, "实测时间无效")
        records[key] = row
    return records


def _stats(values):
    values = sorted(v for v in values if v is not None)
    return dict(n=len(values), total=round(sum(values), 6) if values else None,
                mean=round(mean(values), 3) if values else None,
                median=round(median(values), 3) if values else None,
                p95=round(values[math.ceil(.95 * len(values)) - 1], 3) if values else None)


def _summary(rows):
    counts = Counter(r["status"] for r in rows)
    n = len(rows) - counts["unknown"]
    return dict(planned=len(rows), counts={k: counts[k] for k in OUTCOMES}, denominator=n,
                judged_count=counts["success"] + counts["failed"],
                evaluation_failure_count=sum(r["status"] == "unknown" and
                                             r["evaluation_state"] in ("failed", "judged") for r in rows),
                collection_counts=dict(Counter(r["evaluation_state"] for r in rows)),
                success_rate_pct=round(100 * counts["success"] / n, 2) if n else None,
                coverage_pct=round(100 * n / len(rows), 2) if rows else None,
                **{k: _stats(r.get(k) for r in rows) for k in
                   ("input_tokens", "output_tokens", "total_tokens", "task_total_time_seconds", "session_seconds")},
                successful_time_seconds=_stats(r.get("task_total_time_seconds") for r in rows if r["status"] == "success"))


def build_performance(report, sides, observed=None, unjudged=None):
    observed, unjudged = observed or {}, unjudged or {}
    pairs = []
    for case in report["cases"]:
        cid = case["case_id"]
        for run in report["run_ids"]:
            pair = {}
            for adapter in PLATFORMS:
                key = adapter, cid, run
                judged = (cid, run) in sides[adapter]
                score = sides[adapter].get((cid, run), unjudged.get(key, {}))
                override = observed.get(key, {})
                if override.get("session_id") is not None:
                    require(override["session_id"] == score.get("session_id"), f"实测会话不匹配 {key}")
                row = dict(score.get("product_metrics", {}))
                outcome = score.get("task_outcome", {})
                row.update(case_id=cid, run_id=run, category=case["category"],
                           evaluation_state="judged" if judged else score.get("status", "missing"),
                           status=outcome.get("status", "unknown"), outcome_source=outcome.get("source"),
                           reason=outcome.get("reason", "无任务判定"))
                if row.get("system_failure"):
                    row.update(status="system_failure", reason=row["system_failure"], outcome_source="session")
                if override:
                    row["measurement_source"] = override["source"]
                    if "status" in override and row["status"] == "unknown":
                        row.update(status=override["status"], reason=override["reason"], outcome_source="verified")
                    if "task_total_time_seconds" in override:
                        row.update(task_total_time_seconds=override["task_total_time_seconds"], time_source="measured")
                    if "total_tokens" in override or "input_tokens" in override:
                        row.update(_tokens(override), token_source="measured")
                pair[adapter] = row
            pairs.append(pair)
    joint = [p for p in pairs if all(r["status"] != "unknown" for r in p.values())]
    both = [p for p in joint if all(r["status"] == "success" for r in p.values())]
    paired = {"outcome_count": len(joint), "both_success": len(both)}
    for key in ("total_tokens", "task_total_time_seconds"):
        complete = [p for p in both if all(r.get(key) is not None for r in p.values())]
        paired[key] = {side: _stats(p[side][key] for p in complete) for side in PLATFORMS}
    for side in PLATFORMS:
        paired[side] = _summary([p[side] for p in joint])
    return dict(platforms={s: _summary([p[s] for p in pairs]) for s in PLATFORMS},
                categories={cat: {s: _summary([p[s] for p in pairs if p[s]["category"] == cat])
                                  for s in PLATFORMS} for cat in report["categories"]},
                paired=paired, measurements_sha256=digest(list(observed.values())), runs=pairs)
