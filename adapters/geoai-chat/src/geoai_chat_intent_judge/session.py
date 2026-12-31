"""Project a saved ArcGIS Pro GeoAIChat session into a CodeJudge v6 view."""

from agentx_intent_judge.audit import EXTRACTOR_VERSION
import hashlib
import json
import re

from agentx_intent_judge.history import active_parameters, prior_refs
from agentx_intent_judge.params import (
    declared_parameters_from_clarification,
)
from agentx_intent_judge.safety import assert_readable_session, redact_secrets
from agentx_intent_judge.tool_accuracy import classify_failure, compute_tool_accuracy, normalize_args_hash
from geoai_chat_intent_judge.slots import load_rules, slot_facts

# Tool results are kept in full by default (None = no truncation); request size is guarded by max_input_tokens/max_input_bytes.
TOOL_RESULT_LIMIT = None
TOOL_RESULT_HEAD = 3000
TOOL_RESULT_TAIL = 500
FAILURE_RE = re.compile(r"\[失败\]|Traceback|ERROR\s*\d{3,}|ERROR:|执行失败|失败[:：]|无法添加|mk lyr err")
NOOP_LINE_RE = re.compile(r"^(?:pass|print\s*\([^)]*\))\s*$")
NOOP_TOOL_RE = re.compile(r"(?i)^(?:.*_)?(?:noop|nothing|placeholder|ask_nothing)$")
NON_RECOVERY_TOOL_RE = re.compile(
    r"(?i)^(?:.*_)?(todo(?:write|read|list)?|plan(?:ning)?|think|note|scratchpad|list_[a-z_]*|get_[a-z_]*|describe[a-z_]*|glob|grep|read_file)$"
)
TRAILING_HOUSEKEEPING_TOOL_RE = re.compile(
    r"(?i)^(?:.*_)?(todo(?:write|read|list)?|deliver_file|save_project)$"
)
# Visual/layout/map-export tools use `width` for pixel/page/stroke size, not spatial distance.
NON_DISTANCE_WIDTH_TOOL_RE = re.compile(
    r"(?i)^(?:.*_)?(?:pro_map|pro_layout|symbology_[a-z_]*|screenshot|export_[a-z_]*)$"
)
NON_DISTANCE_VISUAL_KEYS = frozenset({"width", "height", "dpi", "line_width", "outline_width"})


def _iter_arg_leaves(value, key=None, depth=0):
    if depth > 10 or value is None:
        return
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _iter_arg_leaves(v, str(k), depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_arg_leaves(item, key, depth + 1)
    elif isinstance(value, str):
        yield (key, value)
        s = value.strip()
        if s and s[0] in "{[":
            try:
                parsed = json.loads(s)
            except ValueError:
                return
            if isinstance(parsed, (dict, list)):
                yield from _iter_arg_leaves(parsed, key, depth + 1)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield (key, value)


def _is_noop_call(call):
    fn = call.get("function") if isinstance(call, dict) else None
    if not isinstance(fn, dict):
        return False
    name = str(fn.get("name") or "")
    if NOOP_TOOL_RE.match(name):
        return True
    if name != "builtin_run_arcpy":
        return False
    raw_args = fn.get("arguments")
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
    except ValueError:
        return False
    code = args.get("code")
    if not isinstance(code, str):
        return False
    for line in code.splitlines():
        stripped = re.sub(r"#.*$", "", line).strip()
        if not stripped or NOOP_LINE_RE.match(stripped):
            continue
        return False
    return True


def message_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part["text"] for part in content
            if isinstance(part, dict) and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        )
    return ""


def shorten(text, limit=None):
    """Returns (text, original_length or None)."""
    effective_limit = TOOL_RESULT_LIMIT if limit is None else limit
    if effective_limit is None or len(text) <= effective_limit:
        return text, None
    cut = len(text) - TOOL_RESULT_HEAD - TOOL_RESULT_TAIL
    return f"{text[:TOOL_RESULT_HEAD]}\n…[已省略 {cut} 字符]…\n{text[-TOOL_RESULT_TAIL:]}", len(text)


def read_view(path, turn=1, *, include_metrics=False):
    source = assert_readable_session(path)
    raw = source.read_bytes()
    session = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(session, dict) or not isinstance(session.get("messages"), list):
        raise ValueError("GeoAIChat 会话需要包含 messages 数组。")
    messages = session["messages"]
    if any(not isinstance(message, dict) for message in messages):
        raise ValueError("GeoAIChat messages 中含无效记录。")

    user_positions = []
    screenshot_positions = set()
    for index, message in enumerate(messages):
        if message.get("role") != "user":
            continue
        text = message_text(message.get("content")).strip()
        if text.startswith("[工具截图]") and "不是用户发送的新消息" in text:
            screenshot_positions.add(index)
        else:
            user_positions.append(index)
    if turn < 1 or turn > len(user_positions):
        raise ValueError(f"--turn 应在 1 至 {len(user_positions)} 之间。")
    start = user_positions[turn - 1]
    end = user_positions[turn] if turn < len(user_positions) else len(messages)
    utterance = message_text(messages[start].get("content"))
    if not utterance.strip():
        raise ValueError("所选用户轮次没有可供评判的文本。")

    catalog = {}
    omitted = []
    failure_refs = []
    noop_call_refs = []
    total_tool_calls = 0
    total_tool_results = 0
    last_failure_index = None
    last_success_result_index = None
    final_ref = None
    ask_pattern = re.compile(load_rules().get("ask_tool_pattern", "a^"))
    call_meta = {}
    tool_events = []
    call_id_to_event_idx = {}
    arg_leaves = []
    action_args = {}
    for index, message in enumerate(messages[:end]):
        if index in screenshot_positions:
            omitted.append({"message_index": index + 1, "reason": "plugin_screenshot"})
            continue
        role = message.get("role")
        text = message_text(message.get("content"))
        if isinstance(message.get("content"), list):
            omitted.append({"message_index": index + 1, "reason": "non_text_content_excluded"})
        if message.get("reasoning"):
            omitted.append({"message_index": index + 1, "reason": "assistant_reasoning_excluded"})
        if index < start:
            if role in {"user", "assistant"} and text:
                catalog[f"context_msg_{index + 1}"] = {
                    "role": "context", "source": f"previous_{role}", "text": text,
                }
            continue
        if role == "user":
            catalog["user_1"] = {"role": "user", "source": "user_turn", "text": utterance}
        elif role == "assistant":
            calls = message.get("tool_calls") or []
            call_names = [str((c.get("function") or {}).get("name") or "") for c in calls if isinstance(c, dict)]
            only_housekeeping = bool(calls) and all(TRAILING_HOUSEKEEPING_TOOL_RE.match(n) for n in call_names)
            if text:
                ref = f"assistant_{index + 1}"
                catalog[ref] = {"role": "agent", "source": "assistant_statement", "text": text}
                if not calls or only_housekeeping:
                    final_ref = ref
                else:
                    final_ref = None
            elif calls and not only_housekeeping:
                final_ref = None
            for number, call in enumerate(calls, 1):
                call_ref = f"call_{index + 1}_{number}"
                total_tool_calls += 1
                is_noop = _is_noop_call(call)
                if is_noop:
                    noop_call_refs.append(call_ref)
                fn = call.get("function") if isinstance(call, dict) else None
                tool_name = str((fn or {}).get("name") or "")
                raw_args = (fn or {}).get("arguments")
                args_text = raw_args if isinstance(raw_args, str) else json.dumps(raw_args, ensure_ascii=False)
                ev_idx = len(tool_events)
                tool_events.append({
                    "call_ref": call_ref,
                    "tool_name": tool_name or "unknown",
                    "args_hash": normalize_args_hash(raw_args),
                    "args_text": args_text,
                    "is_noop": is_noop,
                    "failed": False,
                    "failure_category": None,
                })
                call_id = call.get("id") if isinstance(call, dict) else None
                if call_id:
                    call_meta[call_id] = (tool_name, is_noop)
                    call_id_to_event_idx[call_id] = ev_idx
                if (isinstance(fn, dict) and not is_noop and not ask_pattern.match(tool_name)
                        and not NON_RECOVERY_TOOL_RE.match(tool_name)
                        and not TRAILING_HOUSEKEEPING_TOOL_RE.match(tool_name)):
                    leaves = list(_iter_arg_leaves(fn.get("arguments")))
                    if NON_DISTANCE_WIDTH_TOOL_RE.match(tool_name):
                        leaves = [
                            (k, v) for k, v in leaves
                            if not (isinstance(k, str) and k.lower() in NON_DISTANCE_VISUAL_KEYS)
                        ]
                    action_args[call_ref] = leaves
                    arg_leaves.extend(leaves)
                catalog[call_ref] = {
                    "role": "agent", "source": "geoai_tool_call",
                    "text": json.dumps(call, ensure_ascii=False, separators=(",", ":")),
                }
        elif role == "tool" and text:
            ref = f"result_{index + 1}"
            total_tool_results += 1
            shown, original = shorten(text)
            if original:
                omitted.append({"path": ref, "reason": "tool_result_shortened",
                                "original_chars": original, "kept_chars": len(shown)})
            tool_name, is_noop = call_meta.get(message.get("tool_call_id"), ("", False))
            ev_idx = call_id_to_event_idx.get(message.get("tool_call_id"))
            if FAILURE_RE.search(text):
                failure_refs.append(ref)
                last_failure_index = index
                if ev_idx is not None:
                    ev = tool_events[ev_idx]
                    ev["failed"] = True
                    ev["failure_category"] = classify_failure(ev["tool_name"], text, ev.get("args_text", ""))
            elif not is_noop and not NON_RECOVERY_TOOL_RE.match(tool_name):
                last_success_result_index = index
            catalog[ref] = {"role": "agent", "source": "geoai_tool_result", "text": shown,
                            "tool_call_id": message.get("tool_call_id")}
            if tool_name and ask_pattern.match(tool_name):
                catalog[f"user_answer_{index + 1}"] = {
                    "role": "context", "source": "clarification_answer", "text": shown,
                }

    failed_count = len(failure_refs)
    failure_rate = round(failed_count / total_tool_results, 4) if total_tool_results else 0.0
    if not failure_refs:
        recovered_after_failure = None
        observed_pattern = "no_tool_calls" if total_tool_calls == 0 else "clean_tools"
    else:
        recovered_after_failure = bool(
            last_success_result_index is not None
            and last_failure_index is not None
            and last_success_result_index > last_failure_index
            and final_ref is not None
        )
        observed_pattern = "recovered_after_failure" if recovered_after_failure else "unrecovered_failure"
    # Detect prior user turns that paused for clarification without executing an action tool yet.
    if turn > 1:
        for prev_t in range(turn - 1):
            p_start = user_positions[prev_t]
            p_end = user_positions[prev_t + 1]
            p_ref = f"context_msg_{p_start + 1}"
            if p_ref not in catalog:
                continue
            acted_in_prev = False
            for p_msg in messages[p_start + 1 : p_end]:
                if p_msg.get("role") != "assistant":
                    continue
                for p_call in p_msg.get("tool_calls") or []:
                    if _is_noop_call(p_call):
                        continue
                    p_name = str(((p_call.get("function") if isinstance(p_call, dict) else None) or {}).get("name") or "")
                    if ask_pattern.match(p_name) or NON_RECOVERY_TOOL_RE.match(p_name) or TRAILING_HOUSEKEEPING_TOOL_RE.match(p_name):
                        continue
                    acted_in_prev = True
                    break
                if acted_in_prev:
                    break
            replies = [m for m in messages[p_start + 1:p_end] if m.get("role") == "assistant"]
            if not acted_in_prev and replies:
                last = replies[-1]
                asked = any(ask_pattern.match(str((call.get("function") or {}).get("name") or ""))
                            for call in last.get("tool_calls") or [] if isinstance(call, dict))
                question = re.search(r"请问|请(?:提供|指定|选择|确认)|[？?]", message_text(last.get("content")))
                if asked or question:
                    catalog[p_ref]["pending_clarification"] = True

    answer_refs = [k for k, v in catalog.items() if v.get("source") == "clarification_answer"]
    current_params = active_parameters(utterance)
    current_kinds = {p["kind"] for p in current_params}
    current_keys = {p["_key"] for p in current_params}

    param_sources = [("user_1", current_params)]
    for ans_ref in answer_refs:
        ans_params = [p for p in declared_parameters_from_clarification(catalog[ans_ref]["text"]) if p["_key"] not in current_keys]
        for p in ans_params:
            current_keys.add(p["_key"])
            current_kinds.add(p["kind"])
        if ans_params:
            param_sources.append((ans_ref, ans_params))

    # Use the same turn boundaries as the mandatory-slot checks. Keep all values
    # of a kind from the nearest relevant turn, never merge different revisions.
    prior = {ref: active_parameters(v["text"]) for ref, v in catalog.items()
             if v.get("source") == "previous_user"}
    inherited = {}
    for kind in sorted({p["kind"] for ps in prior.values() for p in ps} - current_kinds):
        for ref in prior_refs(catalog, kind):
            matches = [p for p in prior[ref] if p["kind"] == kind]
            if matches:
                inherited.setdefault(ref, []).extend(matches)
                break
    param_sources.extend(inherited.items())

    combined_utterance = "\n".join(catalog[ref]["text"] for ref, _ in param_sources if ref in catalog)
    from agentx_intent_judge.params import evaluate_business_parameters
    follow_through = {
        (item["kind"], item["user_value"]): item
        for item in (evaluate_business_parameters(combined_utterance, arg_leaves, action_args) if arg_leaves else [])
    }
    parameters = {}
    for src_ref, plist in param_sources:
        for param in plist:
            entry = {"kind": param["kind"], "user_value": param["user_value"], "source_ref": src_ref}
            ft = follow_through.get((param["kind"], param["user_value"]))
            if ft is not None:
                if ft.get("action_refs"):
                    entry["action_refs"] = ft["action_refs"]
                entry["follow_through_status"] = ft.get("status")
                entry["follow_through_used_value"] = ft.get("used_value")
            parameters[f"param_{len(parameters) + 1}"] = entry
    view_out = {
        "adapter": "geoai-chat",
        "intent_view_version": "1",
        "extractor_version": EXTRACTOR_VERSION,
        "session_id": session.get("id"),
        "model": session.get("model"),
        "source": {"name": source.name, "turn": turn, "user_message_index": start + 1},
        "utterance": utterance,
        "source_catalog": catalog,
        "declared_parameters": parameters,
        "required_slots": slot_facts(catalog, final_ref),
        "output_location": {},
        "execution_observation": {
            "failure_observed": bool(failure_refs),
            "failure_result_refs": failure_refs,
            "total_tool_calls": total_tool_calls,
            "total_tool_results": total_tool_results,
            "failed_tool_results": failed_count,
            "tool_failure_rate": failure_rate,
            "noop_or_placeholder_calls": len(noop_call_refs),
            "noop_call_refs": noop_call_refs[:5],
            "recovered_after_failure": recovered_after_failure,
            "observed_execution_pattern": observed_pattern,
            "tool_call_accuracy": compute_tool_accuracy(tool_events),
            "stop_observed": False,
            "last_observed_state": "assistant_replied" if final_ref else "unknown",
            "final_outcome": "unknown",
            "record_truncated": None,
            "note": "仅记录日志中的工具返回文字；出现失败不证明任务最终失败（Agent 可能已自行恢复），"
                    "未出现失败也不证明成功。GeoAIChat 会话没有结构化回执。",
        },
        "view_audit": {
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_bytes": len(raw),
            "omitted_fields": omitted,
            "projection_applied": True,
            "truncated": any(item.get("reason") == "tool_result_shortened" for item in omitted),
        },
    }
    if include_metrics:
        from agentx_intent_judge.benchmark.performance import measure
        view_out["product_metrics"] = measure(session, "geoai-chat", start=start, end=end,
                                              single=len(user_positions) == 1)
    return redact_secrets(view_out)
