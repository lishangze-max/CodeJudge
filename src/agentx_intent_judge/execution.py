"""Observed execution facts only; no inference of final task success from a partial log."""
import json
import re

SEVERE_ISSUE_CODE_RE = re.compile(
    r"(?i)workdir_violation|noop|redundant|degenerate|no_overlap|empty_result|flip|contradict|inconsist|side_effect|garbled|"
    r"not_observed|unexecuted|unfinished|incomplete_task|subtask_missing"
)
CRITICAL_DELIVERY_ISSUE_RE = re.compile(
    r"(?i)report_inconsist|contradict|flip|dangling_count_flip"
)
POSITIVE_VERIFY_CODE_RE = re.compile(r"(?i)(?:_verified|_checked)$")
NOOP_TOOL_RE = re.compile(r"(?i)^(?:.*_)?(?:noop|nothing|placeholder|ask_nothing)$")
NON_RECOVERY_TOOL_RE = re.compile(
    r"(?i)^(?:.*_)?(todo(?:write|read|list)?|plan(?:ning)?|think|note|scratchpad|"
    r"read_file|list_dir|list_directory|glob(?:_search)?|grep(?:_search)?|search_files|find_files|find_by_name|"
    r"get_current_time|update_execution_steps|create_plan|update_plan|write_plan|make_plan|"
    r"agentx_final_answer|report_to_leader|reset_tools|ask_user|confirm_cartography_plan|"
    r"skill|load_skill|use_skill|read_skill|activate_skill|memory_search|desktop_screenshot|"
    r"get_expert_capabilities|list_agents)$"
)
PLAIN_FAILURE_RE = re.compile(r"\[失败\]|Traceback \(most recent call last\)|ERROR\s*\d{3,}|执行失败")


def observe_result(
    packet,
    text,
    *,
    tool_name=None,
    tool_call_id=None,
    is_non_recovery_call: bool = False,
) -> bool:
    events = packet.setdefault("_execution_events", [])
    stats = packet.setdefault(
        "_execution_result_stats",
        {"total": 0, "failed": 0, "last_failure_idx": None, "last_success_idx": None},
    )
    idx = stats["total"]
    stats["total"] += 1
    result_failed = False
    objs = []
    stripped = text.strip() if isinstance(text, str) else ""
    if stripped.startswith("{"):
        try:
            whole = json.loads(stripped)
            if isinstance(whole, dict):
                objs.append((whole, stripped))
        except ValueError:
            pass
    if not objs and isinstance(text, str):
        # Tool text can contain a JSON receipt after a human-readable first line.
        decoder = json.JSONDecoder()
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj, _ = decoder.raw_decode(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                objs.append((obj, line))
    for obj, raw_line in objs:
        context = obj.get("context")
        schedule = obj.get("schedule")
        wrapped = obj.get("agentxExecution")
        if isinstance(wrapped, dict):
            context = wrapped.get("context")
        phase = next((v.get("phase") for v in (context, schedule)
                      if isinstance(v, dict) and isinstance(v.get("phase"), str)), None)
        code = obj.get("code")
        err_obj = obj.get("error")
        if not code and isinstance(err_obj, dict) and isinstance(err_obj.get("type"), str):
            code = err_obj.get("type")
        status_val = str(obj.get("status") or "").lower()
        has_error_field = (
            isinstance(err_obj, dict) and bool(err_obj)
            or (isinstance(err_obj, str) and bool(err_obj.strip()))
        )
        has_failed_op = obj.get("failedOperation") is not None
        failure = (
            obj.get("ok") is False
            or obj.get("success") is False
            or obj.get("accepted") is False
            or has_error_field
            or has_failed_op
            or status_val in ("failed", "error")
            or (isinstance(code, str) and any(t in code.upper() for t in ("FAIL", "ERROR", "NO_PROGRESS", "MISMATCH")))
        )
        if failure:
            result_failed = True
        if phase or failure:
            events.append({"phase": phase, "failure": failure, "code": code, "evidence": raw_line})
    if not result_failed and not objs and PLAIN_FAILURE_RE.search(stripped):
        result_failed = True
        events.append({"phase": None, "failure": True, "code": "PLAIN_TEXT_FAILURE", "evidence": stripped[:200]})
    if result_failed:
        stats["failed"] += 1
        stats["last_failure_idx"] = idx
        tool_events = packet.get("_tool_call_events")
        id_map = packet.get("_tool_call_id_to_event_idx") or {}
        ev_idx = id_map.get(tool_call_id) if tool_call_id else None
        if ev_idx is None:
            ev_idx = packet.get("_last_tool_event_idx")
        if isinstance(tool_events, list) and isinstance(ev_idx, int) and 0 <= ev_idx < len(tool_events):
            from agentx_intent_judge.tool_accuracy import classify_failure
            ev = tool_events[ev_idx]
            ev["failed"] = True
            ev["failure_category"] = classify_failure(ev["tool_name"], stripped, ev.get("args_text", ""))
    else:
        bare = str(tool_name or "").split("__")[-1].lower()
        if (
            not is_non_recovery_call
            and (not bare or (not NOOP_TOOL_RE.match(bare) and not NON_RECOVERY_TOOL_RE.match(bare)))
        ):
            stats["last_success_idx"] = idx
    return result_failed

def execution_summary(packet):
    if isinstance(packet.get("execution_observation"), dict):
        return packet["execution_observation"]
    events = packet.get("_execution_events", [])
    phases = [e["phase"] for e in events if e["phase"]]
    stats = packet.get("_execution_result_stats")
    counts = (packet.get("structural") or {}).get("tool_name_counts")
    out = {
        "failure_observed": any(e["failure"] for e in events),
        "stop_observed": "stopped" in phases,
        "last_observed_state": phases[-1] if phases else "unknown",
        "final_outcome": "unknown",
        "record_truncated": None,
        "evidence": events[-1]["evidence"] if events else None,
        "note": "仅记录日志中的状态；出现失败或停止不证明任务最终失败，日志是否截断未知。",
    }
    if isinstance(counts, dict) or isinstance(stats, dict):
        total_calls = sum(counts.values()) if isinstance(counts, dict) else 0
        total_results = stats["total"] if isinstance(stats, dict) else 0
        failed_results = stats["failed"] if isinstance(stats, dict) else 0
        failure_rate = round(failed_results / total_results, 4) if total_results else 0.0
        if failed_results == 0:
            recovered = None
        elif out["last_observed_state"] == "stopped":
            recovered = False
        else:
            last_fail = stats.get("last_failure_idx") if isinstance(stats, dict) else None
            last_ok = stats.get("last_success_idx") if isinstance(stats, dict) else None
            recovered = bool(last_ok is not None and last_fail is not None and last_ok > last_fail)
        out.update({
            "total_tool_calls": total_calls,
            "total_tool_results": total_results,
            "failed_tool_results": failed_results,
            "tool_failure_rate": failure_rate,
            "noop_or_placeholder_calls": packet.get("_noop_tool_calls", 0),
            "recovered_after_failure": recovered,
        })
    failure_refs = packet.get("_failure_result_refs")
    if isinstance(failure_refs, list):
        out["failure_result_refs"] = list(failure_refs)
    if packet.get("_pending_delegation_unfinished"):
        out["pending_delegation_unfinished"] = True
    tool_events = packet.get("_tool_call_events")
    if isinstance(tool_events, list):
        from agentx_intent_judge.tool_accuracy import compute_tool_accuracy
        out["tool_call_accuracy"] = compute_tool_accuracy(tool_events)
    return out


def execution_quality(obs, execution_issues=None, skill_impurities=None):
    """Independent execution-quality summary so intent pass cannot mask severe execution anomalies."""
    obs = obs if isinstance(obs, dict) else {}
    issues = [x for x in (execution_issues or []) if isinstance(x, dict)]
    impurities = [x for x in (skill_impurities or []) if isinstance(x, dict)]
    total_calls = obs.get("total_tool_calls")
    failed_results = obs.get("failed_tool_results")
    if failed_results is None:
        failed_results = len(obs.get("failure_result_refs") or [])
    failure_rate = obs.get("tool_failure_rate")
    noop_calls = obs.get("noop_or_placeholder_calls") or 0
    recovered = obs.get("recovered_after_failure")

    severe_codes = [
        str(x.get("code")) for x in issues
        if x.get("code")
        and SEVERE_ISSUE_CODE_RE.search(str(x.get("code")))
        and not POSITIVE_VERIFY_CODE_RE.search(str(x.get("code")))
    ]

    flags = []
    anomaly = False
    warn = False

    if noop_calls >= 5:
        anomaly = True
        flags.append(f"存在大量占位/空转调用（{noop_calls} 次）")
    elif noop_calls >= 1:
        warn = True
        flags.append(f"存在占位/无效工具调用（{noop_calls} 次）")

    if isinstance(total_calls, int) and total_calls >= 150:
        anomaly = True
        flags.append(f"工具调用总数偏高（{total_calls} 次）")

    if failed_results > 0 and recovered is False:
        anomaly = True
        flags.append("存在未恢复的末尾工具失败")

    if obs.get("pending_delegation_unfinished"):
        anomaly = True
        flags.append("存在未完成或停在状态轮询的委派子任务")

    if severe_codes:
        anomaly = True
        flags.append(f"存在结果退化/副作用/口径异常（{', '.join(dict.fromkeys(severe_codes))}）")

    if len(issues) >= 10:
        anomaly = True
        flags.append(f"执行层问题较多（{len(issues)} 处）")
    elif len(issues) >= 3:
        warn = True
        flags.append(f"存在多处执行层报错（{len(issues)} 处）")

    if failed_results >= 3 and not anomaly:
        warn = True

    if impurities:
        warn = True
        flags.append(f"存在技能选择杂质/过度交付（{len(impurities)} 处）")

    if anomaly:
        level, code = "异常", "EXEC_ANOMALY"
    elif warn:
        level, code = "需关注", "EXEC_WARN"
    else:
        level, code = "良好", "EXEC_OK"

    return {
        "level": level,
        "code": code,
        "flags": flags,
        "metrics": {
            "total_tool_calls": total_calls,
            "failed_tool_results": failed_results,
            "tool_failure_rate": failure_rate,
            "noop_or_placeholder_calls": noop_calls,
            "recovered_after_failure": recovered,
            "execution_issue_count": len(issues),
            "skill_impurity_count": len(impurities),
        },
        "note": "独立于意图识别分，仅反映工具执行效率、报错恢复、结果退化与额外副作用；不改变意图层总评。",
    }


def delivery_usability(overall, exec_quality, obs=None, execution_issues=None):
    """Combined delivery-usability verdict alongside intent verdict and execution quality.

    Prevents sessions with severe report contradictions, runaway noop loops, or unrecovered stops
    from looking fully usable solely because the intent layer passed.
    """
    overall = overall if isinstance(overall, dict) else {}
    eq = exec_quality if isinstance(exec_quality, dict) else {}
    obs = obs if isinstance(obs, dict) else {}
    issues = [x for x in (execution_issues or []) if isinstance(x, dict)]
    verdict_code = overall.get("verdict_code")
    score = overall.get("verified_final_score", overall.get("score"))
    noncrit_errors = overall.get("noncritical_error_count") or 0
    isolated_count = overall.get("isolated_count") or 0
    noop_calls = obs.get("noop_or_placeholder_calls") or 0
    failed_results = obs.get("failed_tool_results") or 0
    recovered = obs.get("recovered_after_failure")
    last_state = obs.get("last_observed_state")
    obs_pattern = obs.get("observed_execution_pattern")

    critical_delivery_codes = [
        str(x.get("code")) for x in issues
        if x.get("code")
        and CRITICAL_DELIVERY_ISSUE_RE.search(str(x.get("code")))
        and not POSITIVE_VERIFY_CODE_RE.search(str(x.get("code")))
    ]

    reasons = []
    crit_errors = overall.get("critical_errors") or []
    if crit_errors:
        reasons.append(f"存在关键意图错误（{len(crit_errors)} 项）")
    elif verdict_code in ("INTENT_FAIL_CRITICAL", "INTENT_FAIL_BAND"):
        reasons.append(f"存在关键意图错误（{overall.get('verdict')}）")
    elif isinstance(score, (int, float)) and score < 60.0 and not (overall.get("critical_unknowns") or []):
        reasons.append(f"意图识别分过低（{score} 分 < 60）")
    if critical_delivery_codes:
        reasons.append(f"存在汇报矛盾或口径翻转（{', '.join(dict.fromkeys(critical_delivery_codes))}）")
    if noop_calls >= 50:
        reasons.append(f"存在失控级空转/占位调用（{noop_calls} 次）")
    if failed_results > 0 and recovered is False and (last_state == "stopped" or obs_pattern == "unrecovered_failure"):
        reasons.append("任务存在未恢复的工具失败")

    if reasons:
        return {
            "level": "不可用",
            "code": "DELIVERY_UNUSABLE",
            "reasons": reasons,
            "note": "综合意图关键问题、汇报忠实度与执行异常；独立于意图分数，用于防止高意图分掩盖不可用交付。",
        }

    review_reasons = []
    crit_unknowns = overall.get("critical_unknowns") or []
    if crit_unknowns:
        review_reasons.append(f"存在关键意图项证据不足（{len(crit_unknowns)} 项）")
    elif overall.get("unknown_count") or overall.get("evidence_state") == "not_applicable":
        review_reasons.append("缺少完整的意图判定证据")
    elif verdict_code in ("INTENT_UNDETERMINED", "INTENT_PARTIAL_BAND", "INTENT_PARTIAL_NONCRITICAL"):
        review_reasons.append(f"意图层存在待复核项（{overall.get('verdict')}）")
    if noncrit_errors > 0:
        review_reasons.append(f"存在非关键意图错误（{noncrit_errors} 项）")
    elif isinstance(score, (int, float)) and score < 80.0 and not crit_unknowns:
        review_reasons.append(f"意图识别分偏低（{score} 分 < 80）")
    if isolated_count > 0:
        review_reasons.append(f"存在评判引用异常隔离项（{isolated_count} 项）")
    if eq.get("code") == "EXEC_ANOMALY":
        review_reasons.append("执行质量异常（" + "；".join(eq.get("flags") or ["EXEC_ANOMALY"]) + "）")

    if review_reasons:
        return {
            "level": "需人工复核",
            "code": "DELIVERY_NEEDS_REVIEW",
            "reasons": review_reasons,
            "note": "综合意图关键问题、汇报忠实度与执行异常；独立于意图分数，用于防止高意图分掩盖不可用交付。",
        }

    return {
        "level": "可用",
        "code": "DELIVERY_USABLE",
        "reasons": [],
        "note": "综合意图关键问题、汇报忠实度与执行异常；独立于意图分数，用于防止高意图分掩盖不可用交付。",
    }
