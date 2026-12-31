"""Extract an intent-judge packet from one AgentX session JSON.

The packet fields follow the llm-judge document. Facts are copied from the
JSON. The notes extractor's UDBX regex required a backslash immediately before
``.udbx``, so a forward-slash ``out`` value was missed. This walker treats
``out`` / ``output_path`` and nested ``parameters.out`` as output paths.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from agentx_intent_judge.params import evaluate_parameters
from agentx_intent_judge.safety import assert_readable_session, read_warning_for_source, redact_secrets

PREFIX = "AgentX_MCP_Gateway__"
OUTPUT_KEYS = {
    "out",
    "output",
    "output_path",
    "outputpath",
    "out_path",
    "outpath",
    "out_file",
    "outfile",
    "output_file",
    "outputfile",
    "export_path",
    "exportpath",
    "result_path",
    "resultpath",
    "dest",
    "destination",
    "save_path",
    "savepath",
    "udbx_out",
    "target",
}
PLAN_NAMES = {
    "update_execution_steps",
    "create_plan",
    "update_plan",
    "write_plan",
    "make_plan",
}
WRITE_TOOLS = {"write_file", "edit_file", "append_file", "create_file", "str_replace", "multi_edit"}
SKILL_TOOLS = {"skill", "load_skill", "use_skill", "read_skill", "activate_skill"}
NON_INTENT = {
    "DESKTOP_PRODUCT_MISMATCH",
    "EXECUTION_NO_PROGRESS",
    "EXECUTION_STALE",
    "STALE_RECEIPT",
    "stale_receipt",
    "stale_receipt_zh",
}
INPUT_KEYS = {
    "in",
    "input",
    "input_path",
    "inputpath",
    "in_path",
    "inpath",
    "in_file",
    "infile",
    "src",
    "source",
    "source_path",
    "sourcepath",
    "src_path",
    "src_udbx",
    "input_udbx",
    "source_udbx",
    "in_udbx",
    "from_path",
    "read_path",
    "file_to_read",
}
READ_ONLY_TOOLS = {
    "read_file",
    "list_dir",
    "list_directory",
    "glob",
    "grep",
    "search_files",
    "find_files",
    "inspect_data",
    "describe_data",
    "get_dataset_info",
    "list_datasets",
    "ask_user",
}
READ_ONLY_PREFIXES = ("read_", "list_", "get_", "inspect_", "describe_", "query_", "check_", "search_", "find_")
OUTPUT_EXTS = (".udbx", ".shp", ".geojson", ".gdb", ".gpkg", ".tif", ".tiff", ".xlsx", ".xls", ".csv", ".pdf", ".png")
EXPORT_OUTPUT_RE = re.compile(
    r"(?i)[A-Za-z]:[\\/](?:[^\\/\"'\s]+[\\/])*[^\\/\"'\s]+\.(?:udbx|shp|geojson|gdb|gpkg|tif|tiff|xlsx|xls|csv|pdf|png)"
)
UDBX_RE = re.compile(r"(?i)[A-Za-z]:[\\/](?:[^\\/\"'\s]+[\\/])*[^\\/\"'\s]+\.udbx")
INPUT_LINE_RE = re.compile(r"(?:输入文件:\s*)?([A-Za-z]:\\[^\r\n]+)")
FORWARD_FILE_RE = re.compile(
    r"[A-Za-z]:/[^\r\n\"']+\.(?:xlsx|xls|csv|shp|udbx|geojson|json)",
    re.IGNORECASE,
)
SKILL_MD_RE = re.compile(r"(?i)(?:^|[\\/])skills[\\/](?P<name>[^\\/]+)[\\/]SKILL\.md$")
CODE_RE = re.compile(
    r"DESKTOP_PRODUCT_MISMATCH|EXECUTION_NO_PROGRESS|EXECUTION_STALE|STALE_RECEIPT"
)
STALE_RE = re.compile(r"stale_receipt[A-Za-z0-9_]*", re.IGNORECASE)
ENCODINGS = ("utf-8-sig", "utf-8", "utf-16", "gb18030")


def load_json_bytes(raw: bytes) -> tuple[Any, str]:
    last_error: Exception | None = None
    for encoding in ENCODINGS:
        try:
            text = raw.decode(encoding)
        except UnicodeError as exc:
            last_error = exc
            continue
        try:
            return json.loads(text), encoding
        except json.JSONDecodeError as exc:
            last_error = exc
            continue
    raise ValueError(f"不是可解析的 JSON: {last_error}")


def try_parse_json(value: str) -> Any | None:
    stripped = value.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return None


def is_packet(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    # A saved intent view (.view.json written by judge) is a valid packet for replaying a reply.
    if data.get("intent_view_version") == "1" and isinstance(data.get("source_catalog"), dict):
        return True
    structural = data.get("structural")
    if not isinstance(structural, dict):
        return False
    return "utterance" in data or "skills_loaded" in structural or "called_run_desktop_script" in structural


def strip_prefix(name: str) -> str:
    if name.startswith(PREFIX):
        return name[len(PREFIX) :]
    return name


def _unique(items: list[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


def _warn(packet: dict[str, Any], code: str, detail: str) -> None:
    for item in packet["extractor_warnings"]:
        if item["code"] == code and item["detail"] == detail:
            return
    packet["extractor_warnings"].append({"code": code, "detail": detail})


def _use_schema(packet: dict[str, Any], path: str) -> None:
    if path not in packet["schema_paths_used"]:
        packet["schema_paths_used"].append(path)


def _message_roots(data: Any) -> list[tuple[str, Any]]:
    if isinstance(data, list):
        return [("root", data)]
    if not isinstance(data, dict):
        return []
    found: list[tuple[str, Any]] = []

    def take(path: str, value: Any) -> None:
        if isinstance(value, list) and value:
            found.append((path, value))

    state = (data.get("agent") or {}).get("state") if isinstance(data.get("agent"), dict) else None
    if isinstance(state, dict):
        take("agent.state.context", state.get("context"))
    agent = data.get("agent") if isinstance(data.get("agent"), dict) else None
    memory = (agent or {}).get("memory") if isinstance(agent, dict) else None
    if isinstance(memory, dict):
        take("agent.memory.content", memory.get("content"))
        take("agent.memory.messages", memory.get("messages"))
    take("messages", data.get("messages"))
    session = data.get("session") if isinstance(data.get("session"), dict) else None
    if isinstance(session, dict):
        take("session.messages", session.get("messages"))
    nested = data.get("data") if isinstance(data.get("data"), dict) else None
    if isinstance(nested, dict):
        take("data.messages", nested.get("messages"))
    return found


def _flatten_messages(nodes: Any) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if isinstance(nodes, dict):
        nodes = [nodes]
    if not isinstance(nodes, list):
        return messages
    for node in nodes:
        if isinstance(node, list):
            if node and isinstance(node[0], dict) and any(
                key in node[0] for key in ("role", "content", "tool_calls", "name")
            ):
                messages.append(node[0])
            else:
                messages.extend(_flatten_messages(node))
        elif isinstance(node, dict):
            messages.append(node)
    return messages


def _role(message: dict[str, Any]) -> str:
    role = str(message.get("role") or message.get("type") or "").lower()
    if role in {"user", "human"}:
        return "user"
    if role in {"assistant", "ai", "agent", "model"}:
        return "assistant"
    if role in {"system", "tool", "function"}:
        return role
    name = str(message.get("name") or "").lower()
    if name in {"user", "assistant", "system"}:
        return name
    return role or "unknown"


def _iter_blocks(content: Any, packet: dict[str, Any], schema_path: str, depth: int) -> list[dict[str, Any]]:
    if depth > 8 or content is None:
        return []
    if isinstance(content, str):
        parsed = try_parse_json(content)
        if isinstance(parsed, (dict, list)):
            _warn(packet, "STRINGIFIED_JSON", schema_path)
            return _iter_blocks(parsed, packet, schema_path + ".json", depth + 1)
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        blocks: list[dict[str, Any]] = []
        for index, item in enumerate(content):
            blocks.extend(_iter_blocks(item, packet, f"{schema_path}[{index}]", depth + 1))
        return blocks
    if isinstance(content, dict):
        nested = content.get("text")
        if isinstance(nested, (list, dict)):
            _warn(packet, "NESTED_CONTENT", schema_path)
            _use_schema(packet, schema_path + ".nested")
            inner = _iter_blocks(nested, packet, schema_path + ".text", depth + 1)
            clone = dict(content)
            clone["text"] = ""
            return [clone, *inner]
        return [content]
    return []


def _as_mapping(value: Any, packet: dict[str, Any], schema_path: str) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        parsed = try_parse_json(value)
        if isinstance(parsed, dict):
            _warn(packet, "STRINGIFIED_JSON", schema_path)
            _use_schema(packet, schema_path + ".json")
            return parsed
    return {}


def _add_output(packet: dict[str, Any], raw: str, *, allow_any_output_ext: bool = False) -> None:
    path = raw.strip().strip('"').strip("'")
    low = path.lower()
    if allow_any_output_ext:
        if not low.endswith(OUTPUT_EXTS):
            return
    elif not low.endswith(".udbx"):
        return
    outputs = packet["structural"]["paths_looking_like_udbx_output"]
    if path not in outputs:
        outputs.append(path)


def _walk_outputs(packet: dict[str, Any], value: Any, key: str | None, schema_path: str, depth: int) -> None:
    if depth > 8 or value is None:
        return
    if isinstance(value, dict):
        for child_key, child in value.items():
            _walk_outputs(packet, child, str(child_key), f"{schema_path}.{child_key}", depth + 1)
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            _walk_outputs(packet, child, key, f"{schema_path}[{index}]", depth + 1)
        return
    if not isinstance(value, str):
        return
    parsed = try_parse_json(value)
    if parsed is not None:
        _warn(packet, "STRINGIFIED_JSON", schema_path)
        _walk_outputs(packet, parsed, key, schema_path + ".json", depth + 1)
    key_norm = (key or "").replace("-", "_").lower()
    # Plan "subjects" carry the target as "udbx:<path>" or "dataset:<name>@<path>".
    subject_like = value.lower().startswith(("udbx:", "dataset:"))
    if key_norm not in OUTPUT_KEYS and not subject_like:
        return
    pattern = EXPORT_OUTPUT_RE if key_norm in OUTPUT_KEYS else UDBX_RE
    for match in pattern.finditer(value):
        _add_output(packet, match.group(0), allow_any_output_ext=(key_norm in OUTPUT_KEYS))


def _remember_skill(packet: dict[str, Any], skill_id: str) -> None:
    skill_id = skill_id.strip()
    if not skill_id:
        return
    skills = packet["structural"]["skills_loaded"]
    if skill_id not in skills:
        skills.append(skill_id)


def _skill_from_path(packet: dict[str, Any], text: str) -> None:
    match = SKILL_MD_RE.search(text.replace("\\", "/"))
    if not match:
        return
    _remember_skill(packet, match.group("name"))
    _warn(packet, "SKILL_FROM_FILE_PATH", text)


def _expand_batch(packet: dict[str, Any], payload: dict[str, Any], schema_path: str) -> None:
    children = None
    used = None
    for key in ("calls", "tools", "batch", "tool_calls", "items"):
        if isinstance(payload.get(key), list):
            children = payload[key]
            used = key
            break
    if not children:
        return
    _use_schema(packet, f"{schema_path}.{used}")
    for index, child in enumerate(children):
        if not isinstance(child, dict):
            continue
        function = child.get("function") if isinstance(child.get("function"), dict) else {}
        raw_name = child.get("name") or child.get("tool") or function.get("name")
        if not raw_name:
            continue
        arguments = child.get("input", child.get("arguments", child.get("params")))
        if arguments is None:
            arguments = function.get("arguments", function.get("input"))
        _record_tool(packet, str(raw_name), arguments, f"{schema_path}.{used}[{index}]")


def _collect_leaves(packet: dict[str, Any], value: Any, key: str | None, depth: int) -> None:
    """Flatten tool-call arguments (including stringified JSON) for parameter matching."""
    if depth > 8 or value is None:
        return
    if isinstance(value, dict):
        for child_key, child in value.items():
            _collect_leaves(packet, child, str(child_key), depth + 1)
    elif isinstance(value, list):
        for child in value:
            _collect_leaves(packet, child, key, depth + 1)
    elif isinstance(value, str):
        packet["_arg_leaves"].append((key, value))
        parsed = try_parse_json(value)
        if isinstance(parsed, (dict, list)):
            _collect_leaves(packet, parsed, key, depth + 1)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        packet["_arg_leaves"].append((key, value))


def _record_tool(
    packet: dict[str, Any],
    raw_name: str,
    payload: Any,
    schema_path: str,
    *,
    tool_call_id: str | None = None,
) -> None:
    structural = packet["structural"]
    names = packet["_tool_names"]
    names.append(raw_name)
    bare = strip_prefix(raw_name)
    if bare != raw_name:
        _warn(packet, "PREFIX_STRIPPED", raw_name)
    decoded = _as_mapping(payload, packet, schema_path)
    _use_schema(packet, schema_path)
    if not _is_read_only_tool(raw_name):
        _walk_outputs(packet, decoded or payload, None, schema_path, 0)
    _collect_leaves(packet, decoded or payload, None, 0)
    evidence = packet.setdefault("intent_evidence", [])
    ev_entry = {"id": f"ev_{len(evidence)+1}", "source": "tool_arguments",
                "turn": len(packet.get("user_turns", [])), "tool": raw_name,
                "text": json.dumps(decoded or payload, ensure_ascii=False)}
    if packet.get("_current_expert"):
        ev_entry["expert"] = packet["_current_expert"]
    evidence.append(ev_entry)
    low = bare.lower()
    from agentx_intent_judge.execution import NOOP_TOOL_RE
    from agentx_intent_judge.tool_accuracy import normalize_args_hash
    is_noop = bool(NOOP_TOOL_RE.match(low))
    if is_noop:
        packet["_noop_tool_calls"] = packet.get("_noop_tool_calls", 0) + 1
    events = packet.setdefault("_tool_call_events", [])
    args_for_hash = decoded if decoded is not None else payload
    args_text = json.dumps(args_for_hash, ensure_ascii=False) if not isinstance(args_for_hash, str) else args_for_hash
    event_entry = {
        "tool_name": bare or raw_name or "unknown",
        "args_hash": normalize_args_hash(args_for_hash),
        "args_text": args_text,
        "is_noop": is_noop,
        "failed": False,
        "failure_category": None,
    }
    if packet.get("_current_expert"):
        event_entry["expert"] = packet["_current_expert"]
    events.append(event_entry)
    ev_idx = len(events) - 1
    packet["_last_tool_event_idx"] = ev_idx
    if tool_call_id:
        packet.setdefault("_tool_call_id_to_event_idx", {})[str(tool_call_id)] = ev_idx
        packet.setdefault("_tool_call_id_to_name", {})[str(tool_call_id)] = low
        packet.setdefault("_tool_call_id_to_decoded", {})[str(tool_call_id)] = decoded
    packet["_last_tool_decoded"] = decoded
    if low == "agentx_final_answer" and not packet.get("_current_expert"):
        if not isinstance(decoded, dict) or str(decoded.get("action") or "finish").lower() == "finish":
            packet["_pending_delegation_unfinished"] = False
    if low == "delegate_to_expert" and isinstance(decoded, dict):
        act = str(decoded.get("action") or "").lower()
        if act == "start":
            packet["_active_delegations"] = packet.get("_active_delegations", 0) + 1
        elif act == "check_status":
            packet["_last_delegation_was_poll"] = True
        else:
            packet["_last_delegation_was_poll"] = False
    else:
        packet["_last_delegation_was_poll"] = False
    if low in {"delegate_to_expert"}:
        structural["called_delegate_to_expert"] = True
    if low == "get_expert_capabilities":
        structural["called_get_expert_capabilities"] = True
    if low == "list_agents":
        structural["called_list_agents"] = True
    if low == "ask_user":
        structural["called_ask_user"] = True
    if low == "confirm_cartography_plan":
        structural["called_confirm_cartography_plan"] = True
    packet["_last_tool_name"] = low
    if low == "workflow":
        structural["called_workflow"] = True
    if low in {"run_desktop_script", "run_inline_desktop_python"}:
        structural["called_run_desktop_script"] = True
    if low in SKILL_TOOLS and decoded:
        for key in ("skill", "config_key", "skill_id", "skill_name", "name"):
            value = decoded.get(key)
            if isinstance(value, str) and value.strip() and value.strip().lower() not in SKILL_TOOLS:
                _remember_skill(packet, value)
                break
    if low in PLAN_NAMES and decoded:
        if isinstance(decoded.get("planId"), str):
            structural["plan_id"] = decoded["planId"]
        title = decoded.get("title") or decoded.get("plan_title")
        if isinstance(title, str) and title.strip():
            structural["plan_title"] = title.strip()
            _warn(packet, "PLAN_TITLE_FROM_CALL", title.strip())
    if low in WRITE_TOOLS and decoded:
        # Files the Agent itself writes: scripts, request JSON, results. Reads are not recorded.
        for key in ("file_path", "path", "target_file", "filename"):
            value = decoded.get(key)
            if isinstance(value, str) and re.match(r"[A-Za-z]:[\\/]", value.strip()):
                written = structural.setdefault("written_files", [])
                if value.strip() not in written:
                    written.append(value.strip())
                break
    if low == "read_file" and decoded:
        for key in ("file_path", "path", "target_file"):
            value = decoded.get(key)
            if isinstance(value, str):
                _skill_from_path(packet, value)
    if low == "run_tool_batch":
        _expand_batch(packet, decoded, schema_path)


ASK_TIMEOUT_RE = re.compile(r"等待用户确认超时|弹窗已转为降级模式|本轮不要再调用\s*ask_user")
SKIP_CATALOG_RESULT_TOOLS = {
    "read_file", "write_file", "edit_file", "append_file", "create_file", "str_replace", "multi_edit",
    "skill", "load_skill", "use_skill", "read_skill", "activate_skill",
    "get_current_time", "reset_tools", "agentx_final_answer", "delegate_to_expert",
    "update_execution_steps", "create_plan", "update_plan", "write_plan", "make_plan", "todowrite",
    "complete_execution_step", "read_execution_evidence",
    "desktop_screenshot", "ask_user", "confirm_cartography_plan",
}
GATEWAY_SCHEDULE_ONLY_TOOLS = {
    "complete_execution_step", "read_execution_evidence",
    "update_execution_steps", "create_plan", "update_plan", "write_plan", "make_plan",
}
GATEWAY_RECOVERY_BLOCK_RE = re.compile(r'"code"\s*:\s*"(?:RECOVERY_|VERIFICATION_CORRECTION_REQUIRED|STALE_RECEIPT)')
NOISY_RECEIPT_KEYS = {
    "hostpid", "hostcalls", "hostinstance", "pythonexecutable", "pythonversion", "pythonpid",
    "receiptfile", "diagnosticsfile", "executionid", "autosave", "rollbackperformed",
    "executionmode", "scriptstarted", "stage", "durationms", "traceback", "schedule",
    "agentxexecution", "context",
}


def _slim_receipt_dict(parsed: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for k, v in parsed.items():
        kl = k.lower()
        if kl in NOISY_RECEIPT_KEYS:
            continue
        if v is None or v == [] or v == {}:
            continue
        if kl == "error" and isinstance(v, dict):
            compact["error"] = {
                ek: (str(ev)[:140] if ek == "message" else ev)
                for ek, ev in v.items()
                if ek in ("type", "code", "message", "line") and ev is not None
            }
        elif kl == "operations" and isinstance(v, list):
            ops = []
            for op in v[:3]:
                if isinstance(op, dict):
                    ops.append({ok: op[ok] for ok in ("operation", "target", "ok", "result") if ok in op and op[ok] is not None})
            if ops:
                compact["operations"] = ops
        else:
            compact[k] = v
    return compact


def _compact_tool_result_for_catalog(resolved_tool: str | None, text: str, result_failed: bool) -> str | None:
    """Project informative tool results into compact strings while dropping huge skill docs and host noise."""
    bare = (resolved_tool or "").split("__")[-1].lower()
    if bare in GATEWAY_SCHEDULE_ONLY_TOOLS:
        return None
    if bare in SKIP_CATALOG_RESULT_TOOLS and (not result_failed or GATEWAY_RECOVERY_BLOCK_RE.search(text or "")):
        return None
    stripped = (text or "").strip()
    if not stripped:
        return None
    parsed = try_parse_json(stripped)
    if isinstance(parsed, dict):
        slim = _slim_receipt_dict(parsed)
        if not result_failed and set(slim.keys()) <= {"ok", "success", "accepted"}:
            return None
        out = json.dumps(redact_secrets(slim), ensure_ascii=False, separators=(",", ":"))
    else:
        lines_out = []
        for ln in stripped.splitlines():
            s_ln = ln.strip()
            if not s_ln:
                continue
            p_ln = try_parse_json(s_ln)
            if isinstance(p_ln, dict):
                slim = _slim_receipt_dict(p_ln)
                if slim and not (not result_failed and set(slim.keys()) <= {"ok", "success", "accepted"}):
                    lines_out.append(json.dumps(redact_secrets(slim), ensure_ascii=False, separators=(",", ":")))
            else:
                lines_out.append(redact_secrets(s_ln))
        if not lines_out:
            return None
        out = "\n".join(lines_out)
    if len(out) > 220:
        out = f"{out[:165]}…{out[-40:]}"
    return out


def _consume_result_text(
    packet: dict[str, Any],
    text: str,
    schema_path: str,
    *,
    tool_name: str | None = None,
    tool_call_id: str | None = None,
) -> None:
    from agentx_intent_judge.execution import observe_result
    resolved_tool: str | None = None
    if isinstance(tool_name, str) and tool_name.strip():
        resolved_tool = strip_prefix(tool_name.strip()).lower()
    if not resolved_tool and tool_call_id:
        resolved_tool = (packet.get("_tool_call_id_to_name") or {}).get(str(tool_call_id))
    if not resolved_tool:
        resolved_tool = packet.get("_last_tool_name")
    decoded_args = (
        (packet.get("_tool_call_id_to_decoded") or {}).get(str(tool_call_id))
        if tool_call_id
        else packet.get("_last_tool_decoded")
    )
    bare_resolved = (resolved_tool or "").split("__")[-1].lower()
    is_non_rec = _is_doc_write(resolved_tool or "", decoded_args) or (
        bare_resolved == "delegate_to_expert"
        and isinstance(decoded_args, dict)
        and str(decoded_args.get("action") or "").lower() == "check_status"
    )
    is_ask_timeout = bare_resolved in {"ask_user", "confirm_cartography_plan"} and bool(ASK_TIMEOUT_RE.search(text or ""))
    result_failed = observe_result(
        packet,
        text,
        tool_name=resolved_tool,
        tool_call_id=(str(tool_call_id) if tool_call_id else None),
        is_non_recovery_call=(is_non_rec or is_ask_timeout),
    )
    compact_res = _compact_tool_result_for_catalog(resolved_tool, text, result_failed)
    if compact_res:
        results_list = packet.setdefault("tool_results", [])
        res_id = f"result_{len(results_list) + 1}"
        res_entry: dict[str, Any] = {
            "id": res_id,
            "source": "tool_result",
            "turn": len(packet.get("user_turns", [])),
            "tool": resolved_tool or "unknown",
            "failed": bool(result_failed),
            "text": compact_res,
        }
        if packet.get("_current_expert"):
            res_entry["expert"] = packet["_current_expert"]
        results_list.append(res_entry)
        if result_failed:
            packet.setdefault("_failure_result_refs", []).append(res_id)

    if bare_resolved in {"ask_user", "confirm_cartography_plan"} and isinstance(text, str) and text.strip():
        if is_ask_timeout:
            packet["structural"]["ask_user_timed_out_downgraded"] = True
            t_list = packet["structural"].setdefault("ask_timeout_turns", [])
            cur_t = len(packet.get("user_turns", []))
            if cur_t not in t_list:
                t_list.append(cur_t)
        else:
            answers = packet.setdefault("user_clarification_answers", [])
            cleaned = redact_secrets(text.strip())
            if cleaned not in answers:
                answers.append(cleaned)
    if bare_resolved == "delegate_to_expert" and isinstance(text, str):
        if re.search(r'"status"\s*:\s*"(?:running|pending|in_progress)"', text):
            packet["_pending_delegation_unfinished"] = True
        elif re.search(r'"status"\s*:\s*"(?:completed|succeeded|done)"', text):
            packet["_pending_delegation_unfinished"] = False
        if "childSessionId" in text:
            for m in re.finditer(r'"childSessionId"\s*:\s*"([A-Za-z0-9_-]{8,})"', text):
                cid = m.group(1)
                cids = packet.setdefault("_delegated_child_session_ids", [])
                if cid not in cids:
                    cids.append(cid)
                # Inline expert session immediately at delegation point so turn & chronology remain exact!
                _inline_single_expert_session(packet, cid)
    structural = packet["structural"]
    for match in CODE_RE.finditer(text):
        if match.group(0) not in structural["error_codes"]:
            structural["error_codes"].append(match.group(0))
    for match in STALE_RE.finditer(text):
        code = match.group(0)
        if code not in structural["error_codes"]:
            structural["error_codes"].append(code)
    if "陈旧" in text and "回执" in text and "stale_receipt" not in structural["error_codes"]:
        structural["error_codes"].append("stale_receipt")
    found = re.search(r'"code"\s*:\s*"([A-Za-z][A-Za-z0-9_.:-]{1,63})"', text)
    if found and found.group(1) not in structural["error_codes"]:
        structural["error_codes"].append(found.group(1))
    _remember_receipts(packet, text)
    if not structural["plan_title"]:
        title = re.search(r'"title"\s*:\s*"([^"]+)"', text)
        if title:
            structural["plan_title"] = title.group(1)
            _warn(packet, "PLAN_TITLE_FROM_RESULT", title.group(1))
            _use_schema(packet, schema_path)
    if not structural["plan_id"]:
        plan_id = re.search(r'"planId"\s*:\s*"([^"]+)"', text)
        if plan_id:
            structural["plan_id"] = plan_id.group(1)


RECEIPT_RE = re.compile(r'receipt\w*"\s*:\s*"((?:[^"\\]|\\.)*)"', re.IGNORECASE)


def _remember_receipts(packet: dict[str, Any], text: str) -> None:
    """Remember receipt file paths the product put in tool results (`receiptFile`).

    The gateway writes receipts under `<working dir>/<session_id>/desktop-run-*/`, so these paths do not
    depend on where the Agent chose to write its own files. Only the path strings are kept.
    """
    if "receipt" not in text.lower():
        return
    found = packet["structural"].setdefault("product_receipt_paths", [])
    for match in RECEIPT_RE.finditer(text):
        try:
            path = json.loads('"' + match.group(1) + '"')
        except ValueError:
            path = match.group(1)
        if re.match(r"[A-Za-z]:[\\/]", path) and path not in found and len(found) < 30:
            found.append(path)


def _result_text(output: Any) -> str:
    if isinstance(output, list):
        parts = []
        for item in output:
            if isinstance(item, dict) and "text" in item:
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    if isinstance(output, dict):
        return json.dumps(output, ensure_ascii=False)
    return str(output or "")


def _blank(source_path: Path, encoding: str, size: int) -> dict[str, Any]:
    return {
        "source": "session_json",
        "source_path": str(source_path),
        "session_id": None,
        "completeness": "incomplete",
        "model": None,
        "utterance": "",
        "input_files": [],
        "ui_expert_injected": None,
        "experts_tokens": None,
        "structural": {
            "called_delegate_to_expert": False,
            "called_get_expert_capabilities": False,
            "called_list_agents": False,
            "called_ask_user": False,
            "called_confirm_cartography_plan": False,
            "called_workflow": False,
            "called_run_desktop_script": False,
            "skills_loaded": [],
            "plan_id": None,
            "plan_title": None,
            "tool_name_counts": {},
            "error_codes": [],
            "execution_error_not_intent": [],
            "paths_looking_like_udbx_output": [],
            "assistant_type_statements": [],
            "last_assistant_texts": [],
        },
        "rubric_flags": {"missing_udbx_output_path": "must_ask"},
        "schema_paths_used": [],
        "extractor_warnings": [],
        "validated_on_real_414kb_session": True,
        "_encoding": encoding,
        "_bytes": size,
        "_tool_names": [],
        "_arg_leaves": [],
        "_assistant_texts": [],
        "_has_assistant": False,
    }


def _experts(data: dict[str, Any]) -> int | None:
    state = ((data.get("agent") or {}).get("state") or {}) if isinstance(data.get("agent"), dict) else {}
    snap = ((state.get("middle_context") or {}).get("agentx_context_usage") or {}).get("snapshot") or {}
    cats = snap.get("categories") if isinstance(snap, dict) else None
    candidates = []
    if isinstance(cats, dict) and "experts" in cats:
        candidates.append(cats.get("experts"))
    if isinstance(data, dict) and "experts_tokens" in data:
        candidates.append(data.get("experts_tokens"))
    agent = data.get("agent") if isinstance(data.get("agent"), dict) else {}
    if isinstance(agent, dict) and "experts_tokens" in agent:
        candidates.append(agent.get("experts_tokens"))
    for value in candidates:
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
    return None


def _model_and_session(data: dict[str, Any], path: Path) -> tuple[str | None, str | None]:
    state = ((data.get("agent") or {}).get("state") or {}) if isinstance(data.get("agent"), dict) else {}
    snap = ((state.get("middle_context") or {}).get("agentx_context_usage") or {}).get("snapshot") or {}
    model = None
    for value in (snap.get("model") if isinstance(snap, dict) else None, data.get("model") if isinstance(data, dict) else None):
        if isinstance(value, str) and value.strip():
            model = value.replace("\u200b", "").strip()
            break
    session_id = None
    for value in (
        snap.get("sessionId") if isinstance(snap, dict) else None,
        state.get("session_id") if isinstance(state, dict) else None,
        data.get("session_id") if isinstance(data, dict) else None,
    ):
        if isinstance(value, str) and value.strip():
            session_id = value.strip()
            break
    if session_id is None:
        match = re.fullmatch(r"default_(.+)\.json", path.name, flags=re.IGNORECASE)
        if match:
            session_id = match.group(1)
    return model, session_id


def _input_files(utterance: str) -> list[str]:
    found: list[str] = []
    for line in utterance.splitlines():
        match = INPUT_LINE_RE.search(line)
        if match:
            path = match.group(1).strip()
            if path not in found:
                found.append(path)
        for forward in FORWARD_FILE_RE.findall(line):
            if forward not in found and not any(item.replace("\\", "/") == forward for item in found):
                found.append(forward)
    return found


def _string_leaves(value: Any, depth: int = 0):
    if depth > 8:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _string_leaves(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            yield from _string_leaves(child, depth + 1)


def infer_project_dirs(packet: dict[str, Any]) -> list[str]:
    """Infer the session working directory from paths in tool-call arguments.

    AgentX keeps session files under ``<project dir>/<session_id>/``. The configured working directory
    is not stored as a field in the session JSON, so this is an inference, never read from a setting.
    Thinking blocks are not used. The packet records how it was derived (``project_dirs_source``).
    """
    session_id = packet.get("session_id")
    if not session_id:
        return []
    pattern = re.compile(
        r"([A-Za-z]:[\\/](?:[^\\/\"'\r\n]+[\\/])*?)" + re.escape(session_id) + r"(?=[\\/])", re.IGNORECASE
    )
    found: list[str] = []
    for ev in packet.get("intent_evidence", []):
        if ev.get("source") != "tool_arguments":
            continue
        text = ev.get("text", "")
        parsed = try_parse_json(text)
        for leaf in _string_leaves(parsed if parsed is not None else text):
            for match in pattern.finditer(leaf):
                directory = match.group(1).rstrip("\\/")
                norm = directory.replace("\\", "/").lower()
                if len(directory) > 3 and norm not in {d.replace("\\", "/").lower() for d in found}:
                    found.append(directory)
    return found


def infer_project_dirs_from_receipts(packet: dict[str, Any]) -> list[str]:
    """Working directory from receipt paths the *product* returned, independent of where the Agent wrote files.

    Only receipts whose path contains this session's id count (skill documents may quote example receipts).
    """
    session_id = packet.get("session_id")
    if not session_id:
        return []
    pattern = re.compile(
        r"([A-Za-z]:[\\/](?:[^\\/\"'\r\n]+[\\/])*?)" + re.escape(session_id) + r"(?=[\\/])", re.IGNORECASE
    )
    found: list[str] = []
    for path in packet.get("structural", {}).get("product_receipt_paths", []):
        match = pattern.search(path)
        if not match:
            continue
        directory = match.group(1).rstrip("\\/")
        norm = directory.replace("\\", "/").lower()
        if len(directory) > 3 and norm not in {d.replace("\\", "/").lower() for d in found}:
            found.append(directory)
    return found


def _is_read_only_tool(tool_name: str) -> bool:
    bare = strip_prefix(str(tool_name or "")).split("__")[-1].lower()
    if not bare:
        return False
    return bare in READ_ONLY_TOOLS or bare.startswith(READ_ONLY_PREFIXES)


def _output_candidate_leaves(value: Any, key: str | None = None, depth: int = 0):
    if depth > 8:
        return
    key_norm = (key or "").replace("-", "_").lower()
    if key_norm in INPUT_KEYS:
        return
    if isinstance(value, str):
        yield (key_norm, value)
    elif isinstance(value, dict):
        for child_key, child in value.items():
            yield from _output_candidate_leaves(child, str(child_key), depth + 1)
    elif isinstance(value, list):
        for child in value:
            yield from _output_candidate_leaves(child, key, depth + 1)


INLINE_WRITE_RE = re.compile(
    r"(?i)(?:dss\.create|create_datasource|createFromTemplate|setServer\s*\(|out_file|outFile|output_file|outputFile|"
    r"output_path|outputPath|target_file|save\s*\(|export|OverlayAnalyst\.|BufferAnalyst\.|Interpolator\.|"
    r"CoordSysTranslator\.|DatasetVector\.copy|createDataset)"
)
INLINE_OPEN_LITERAL_RE = re.compile(
    r"""open_datasource\s*\(\s*["']([^"']+\.udbx)["']""",
    re.IGNORECASE,
)
SHELL_READONLY_RE = re.compile(r"^\s*(?:dir|ls|type|cat|get-childitem|test-path|where|findstr)\b", re.IGNORECASE)
SCRIPT_DIR_VAR_RE = re.compile(r"""(?m)^\s*([A-Za-z_]\w*)\s*=\s*r?['"]([A-Za-z]:[\\/][^'"\r\n]+)['"]""")
SCRIPT_PATH_JOIN_RE = re.compile(
    r"""os\.path\.join\(\s*([A-Za-z_]\w*)\s*,\s*r?['"]([^'"\r\n]+\.(?:udbx|shp|geojson|gdb|gpkg|tif|tiff|xlsx|xls|csv|pdf|png))['"]\s*\)""",
    re.IGNORECASE,
)


def _extract_joined_script_outputs(text: str) -> list[str]:
    dir_vars = {m.group(1): m.group(2).rstrip("\\/") for m in SCRIPT_DIR_VAR_RE.finditer(text)}
    if not dir_vars:
        return []
    joined: list[str] = []
    for m in SCRIPT_PATH_JOIN_RE.finditer(text):
        base = dir_vars.get(m.group(1))
        if base:
            sep = "\\" if "\\" in base else "/"
            joined.append(f"{base}{sep}{m.group(2).lstrip('/\\')}")
    return joined


def _is_doc_write(tool_name: str, parsed: Any) -> bool:
    bare = strip_prefix(str(tool_name or "")).split("__")[-1].lower()
    if bare not in WRITE_TOOLS or not isinstance(parsed, dict):
        return False
    fp = str(parsed.get("file_path") or parsed.get("path") or parsed.get("target_file") or "").strip().lower()
    return fp.endswith((".md", ".markdown", ".txt", ".log"))


def _inline_readonly_udbx_paths(parsed: dict[str, Any]) -> tuple[bool, set[str]]:
    """Return (is_entirely_readonly, readonly_paths_norm) for run_inline_desktop_python."""
    code = str(parsed.get("code") or "")
    params = parsed.get("parameters") if isinstance(parsed.get("parameters"), dict) else {}
    if not code:
        return False, set()
    has_write = bool(INLINE_WRITE_RE.search(code))
    if not has_write and ("open_datasource" in code or "describe(" in code or "getDatasources" in code):
        return True, set()
    readonly_paths: set[str] = set()
    for m in INLINE_OPEN_LITERAL_RE.finditer(code):
        readonly_paths.add(m.group(1).replace("\\", "/").lower())
    if re.search(r"""open_datasource\s*\(\s*parameters\s*\[\s*["']file["']\s*\]""", code):
        val = params.get("file")
        if isinstance(val, str):
            readonly_paths.add(val.replace("\\", "/").lower())
    if re.search(r"""parameters\s*\[\s*["']files["']\s*\]""", code) and "open_datasource" in code:
        vals = params.get("files")
        if isinstance(vals, list):
            for v in vals:
                if isinstance(v, str):
                    readonly_paths.add(v.replace("\\", "/").lower())
    return False, readonly_paths


def add_outputs_from_tool_arguments(packet: dict[str, Any]) -> None:
    """Record `.udbx` paths the Agent itself passed to non-read-only tools (skipping explicit input keys).

    Only tool-call arguments are read (never tool results or skill documents, which contain example paths).
    A path the user gave in their own message is an input, not an output, and is skipped.
    """
    from agentx_intent_judge.params import declared_parameters
    user_paths = {
        str(p["user_value"]).replace("\\", "/").lower()
        for p in declared_parameters(packet.get("utterance", ""))
        if p.get("kind") == "path"
    }
    for ev in packet.get("intent_evidence", []):
        if ev.get("source") != "tool_arguments":
            continue
        raw_tool = ev.get("tool", "")
        if _is_read_only_tool(raw_tool):
            continue
        bare = strip_prefix(str(raw_tool)).split("__")[-1].lower()
        text = ev.get("text", "")
        parsed = try_parse_json(text)
        if _is_doc_write(raw_tool, parsed):
            continue
        if bare in {"execute_shell_command", "run_shell", "shell"} and isinstance(parsed, dict):
            cmd = str(parsed.get("command") or parsed.get("cmd") or "").strip()
            if SHELL_READONLY_RE.match(cmd):
                continue
        if bare == "delegate_to_expert":
            continue
        readonly_paths: set[str] = set()
        if bare == "run_inline_desktop_python" and isinstance(parsed, dict):
            is_ro, readonly_paths = _inline_readonly_udbx_paths(parsed)
            if is_ro:
                continue
        for key_norm, leaf in _output_candidate_leaves(parsed if parsed is not None else text):
            allow_any_ext = key_norm in OUTPUT_KEYS
            pattern = EXPORT_OUTPUT_RE if allow_any_ext else UDBX_RE
            for match in pattern.finditer(leaf):
                norm = match.group(0).replace("\\", "/").lower()
                if norm not in user_paths and norm not in readonly_paths:
                    _add_output(packet, match.group(0), allow_any_output_ext=allow_any_ext)
            if bare in {"run_inline_desktop_python", "run_desktop_script"} and "os.path.join" in leaf:
                for joined_path in _extract_joined_script_outputs(leaf):
                    norm = joined_path.replace("\\", "/").lower()
                    if norm not in user_paths and norm not in readonly_paths:
                        _add_output(packet, joined_path, allow_any_output_ext=True)


def _finish(packet: dict[str, Any]) -> dict[str, Any]:
    from agentx_intent_judge.params import declared_parameters
    from agentx_intent_judge.intent_view import user_gave_output_path
    add_outputs_from_tool_arguments(packet)
    # Remove user input paths accidentally captured via generic output keys (e.g. "target").
    if not user_gave_output_path(packet.get("utterance", "")):
        user_paths = {
            str(p["user_value"]).replace("\\", "/").lower()
            for p in declared_parameters(packet.get("utterance", ""))
            if p.get("kind") == "path"
        }
        if user_paths:
            packet["structural"]["paths_looking_like_udbx_output"] = [
                p for p in packet["structural"].get("paths_looking_like_udbx_output", [])
                if p.replace("\\", "/").lower() not in user_paths
            ]
    agent_dirs = infer_project_dirs(packet)
    receipt_dirs = infer_project_dirs_from_receipts(packet)
    context_dirs = packet.pop("_project_context_dirs", [])
    selected_experts = packet.pop("_selected_experts", [])
    delegation_injected = packet.pop("_expert_delegation_injected", False)
    if selected_experts:
        packet["ui_expert_injected"] = True
        packet["selected_experts"] = selected_experts
    elif delegation_injected:
        packet["ui_expert_injected"] = True
    if not packet.get("project_dirs"):
        if context_dirs:
            packet["project_dirs"] = context_dirs
            packet["project_dirs_source"] = "project_context_cwd"
        elif receipt_dirs:
            # Product-made receipts are the better witness: the Agent cannot move them by choosing its own paths.
            packet["project_dirs"] = receipt_dirs
            packet["project_dirs_source"] = "product_receipt_path"
            norm = lambda ds: {d.replace("\\", "/").lower() for d in ds}
            if norm(agent_dirs) - norm(receipt_dirs):
                packet["project_dirs_agent_paths_differ"] = [
                    d for d in agent_dirs if d.replace("\\", "/").lower() not in norm(receipt_dirs)
                ]
        elif agent_dirs:
            packet["project_dirs"] = agent_dirs
            packet["project_dirs_source"] = "inferred_from_session_id_paths_in_tool_calls"
    structural = packet["structural"]
    names = packet.pop("_tool_names")
    structural["tool_name_counts"] = {name: names.count(name) for name in dict.fromkeys(names)}
    texts = packet.pop("_assistant_texts")
    has_assistant = bool(packet.pop("_has_assistant", False))
    structural["parameters"] = evaluate_parameters(packet["utterance"], packet.pop("_arg_leaves"))
    structural["assistant_type_statements"] = texts[:8]
    structural["last_assistant_texts"] = texts[-3:]
    non_intent = []
    for code in structural["error_codes"]:
        if (
            code in NON_INTENT
            or "MISMATCH" in code
            or "NO_PROGRESS" in code
            or code.lower().startswith("stale_receipt")
        ):
            if code not in non_intent:
                non_intent.append(code)
    structural["execution_error_not_intent"] = non_intent
    intent = bool(
        structural["plan_title"]
        or structural["skills_loaded"]
        or structural["called_run_desktop_script"]
        or structural["called_workflow"]
        or structural["called_ask_user"]
    )
    has_user = bool(packet["utterance"].strip())
    if not has_user:
        packet["completeness"] = "no_user"
    elif not has_assistant:
        packet["completeness"] = "no_assistant"
    elif not intent:
        packet["completeness"] = "incomplete"
    elif structural["error_codes"]:
        packet["completeness"] = "complete_failed_execution"
    else:
        packet["completeness"] = "complete"
    from agentx_intent_judge.execution import execution_summary
    packet["execution_observation"] = execution_summary(packet)
    obs = packet["execution_observation"]
    if packet["completeness"] == "complete" and not texts and obs.get("failure_observed") and obs.get("recovered_after_failure") is False:
        packet["completeness"] = "incomplete_failed_execution"
    # Redact any inline database passwords / secrets before emitting packet.
    packet["utterance"] = redact_secrets(packet.get("utterance", ""))
    if "user_turns" in packet:
        packet["user_turns"] = redact_secrets(packet["user_turns"])
    if "user_clarification_answers" in packet:
        packet["user_clarification_answers"] = redact_secrets(packet["user_clarification_answers"])
    if "intent_evidence" in packet:
        packet["intent_evidence"] = redact_secrets(packet["intent_evidence"])
    if "tool_results" in packet:
        packet["tool_results"] = redact_secrets(packet["tool_results"])
    if "execution_observation" in packet and isinstance(packet["execution_observation"], dict):
        if packet["execution_observation"].get("evidence"):
            packet["execution_observation"]["evidence"] = redact_secrets(packet["execution_observation"]["evidence"])
    for temp_key in (
        "_execution_events", "_execution_result_stats", "_noop_tool_calls", "_last_tool_name",
        "_last_tool_decoded", "_tool_call_events", "_last_tool_event_idx", "_tool_call_id_to_event_idx",
        "_tool_call_id_to_name", "_tool_call_id_to_decoded", "_current_expert", "_delegated_child_session_ids",
        "_merged_expert_ids", "_source_path", "_experts_dir", "_failure_result_refs",
        "_active_delegations", "_last_delegation_was_poll", "_pending_delegation_unfinished",
        "_encoding", "_bytes",
    ):
        packet.pop(temp_key, None)
    return packet


def _find_expert_session_file(child_sid: str, source_path: Path, experts_dir: Path | None) -> Path | None:
    search_roots: list[Path] = []
    if experts_dir is not None and experts_dir.is_dir():
        search_roots.append(experts_dir)
    sibling_experts = source_path.parent / "experts"
    if sibling_experts.is_dir() and sibling_experts not in search_roots:
        search_roots.append(sibling_experts)
    candidates = (f"default_{child_sid}.json", f"{child_sid}.json")
    for root in search_roots:
        for name in candidates:
            for match in root.rglob(name):
                if match.is_file():
                    return match
    return None


def _inline_single_expert_session(packet: dict[str, Any], cid: str) -> None:
    merged_ids: set[str] = packet.setdefault("_merged_expert_ids", set())
    if cid in merged_ids or packet.get("_current_expert"):
        return
    source_path = packet.get("_source_path")
    if not isinstance(source_path, Path):
        return
    experts_dir = packet.get("_experts_dir")
    exp_path = _find_expert_session_file(cid, source_path, experts_dir)
    merged_ids.add(cid)
    if exp_path is None:
        missing = packet.setdefault("missing_expert_sessions", [])
        if cid not in missing:
            missing.append(cid)
        return
    exp_data, _, _, resolved_exp = read_json_file(exp_path)
    expert_name = resolved_exp.parent.name
    if expert_name in {"console", "sessions", "experts"}:
        expert_name = "expert"
    before_calls = len(packet.get("_tool_call_events") or [])
    before_failed = (packet.get("_execution_result_stats") or {}).get("failed", 0)
    prev_last_tool = packet.get("_last_tool_name")
    prev_last_decoded = packet.get("_last_tool_decoded")
    packet["_current_expert"] = expert_name
    try:
        exp_roots = _message_roots(exp_data)
        for idx, (rpath, nodes) in enumerate(exp_roots):
            if idx:
                continue
            for msg in _flatten_messages(nodes):
                _consume_message(packet, msg, f"expert[{expert_name}:{cid[:8]}].{rpath}")
    finally:
        packet["_current_expert"] = None
        packet["_last_tool_name"] = prev_last_tool
        packet["_last_tool_decoded"] = prev_last_decoded
    after_calls = len(packet.get("_tool_call_events") or [])
    after_failed = (packet.get("_execution_result_stats") or {}).get("failed", 0)
    packet.setdefault("expert_sessions", []).append({
        "child_session_id": cid,
        "expert": expert_name,
        "source_path": str(resolved_exp),
        "tool_calls": after_calls - before_calls,
        "failed_tool_results": after_failed - before_failed,
    })


def _merge_expert_sessions(packet: dict[str, Any], source_path: Path, experts_dir: Path | None) -> None:
    packet["_source_path"] = source_path
    packet["_experts_dir"] = experts_dir
    for cid in list(packet.get("_delegated_child_session_ids") or []):
        _inline_single_expert_session(packet, cid)
    missing = packet.get("missing_expert_sessions")
    if missing:
        _warn(packet, "MISSING_EXPERT_SESSIONS", f"未找到 {len(missing)} 条委派专家子会话: {', '.join(missing)}")


def extract_session(
    data: Any,
    *,
    source_path: Path,
    encoding: str,
    size: int,
    experts_dir: Path | None = None,
) -> dict[str, Any]:
    if not isinstance(data, (dict, list)):
        raise ValueError("会话 JSON 的顶层必须是对象或消息数组。")
    packet = _blank(source_path, encoding, size)
    packet["_source_path"] = source_path
    packet["_experts_dir"] = experts_dir
    product_warning = read_warning_for_source(source_path)
    if product_warning:
        _warn(packet, "READ_INSIDE_PRODUCT_TREE", product_warning)
    if isinstance(data, dict):
        model, session_id = _model_and_session(data, source_path)
        packet["model"] = model
        packet["session_id"] = session_id
        tokens = _experts(data)
        packet["experts_tokens"] = tokens
        if tokens is None:
            _warn(packet, "EXPERTS_TOKENS_ABSENT", "会话里没有 experts 计数，不把它写成 0。")
            packet["ui_expert_injected"] = None
        else:
            packet["ui_expert_injected"] = tokens > 0
    roots = _message_roots(data)
    if not roots:
        _warn(packet, "NO_MESSAGE_ROOT", "没有找到 agent.state.context、messages 或 agent.memory.content。")
    for index, (root_path, nodes) in enumerate(roots):
        _use_schema(packet, root_path)
        if index:
            _warn(packet, "EXTRA_MESSAGE_ROOT", f"已使用第一处消息列表，跳过 {root_path}。")
            continue
        for message in _flatten_messages(nodes):
            _consume_message(packet, message, root_path)
    _merge_expert_sessions(packet, source_path, experts_dir)
    packet["input_files"] = _input_files(packet["utterance"])
    return _finish(packet)


PLATFORM_USER_PREFIXES = (
    "[User context",
    "[本轮项目上下文",
    "[用户指令与记忆",
    "平台收到以下专家事件",
)


def _consume_platform_user_block(packet: dict[str, Any], text: str) -> bool:
    """Detect and parse AgentX platform-injected user blocks so they do not pollute utterance."""
    stripped = text.strip()
    if not any(stripped.startswith(prefix) for prefix in PLATFORM_USER_PREFIXES):
        return False
    if stripped.startswith("[本轮项目上下文"):
        lines = stripped.splitlines()
        payload_text = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""
        parsed = try_parse_json(payload_text)
        if isinstance(parsed, dict):
            cwd = parsed.get("cwd")
            if isinstance(cwd, str) and re.match(r"[A-Za-z]:[\\/]", cwd.strip()):
                cwd_clean = cwd.strip().rstrip("\\/")
                dirs = packet.setdefault("_project_context_dirs", [])
                if cwd_clean.replace("\\", "/").lower() not in {d.replace("\\", "/").lower() for d in dirs}:
                    dirs.append(cwd_clean)
            if not packet.get("model"):
                model_id = ((parsed.get("config") or {}).get("model") or {}).get("modelId")
                if isinstance(model_id, str) and model_id.strip():
                    packet["model"] = model_id.strip()
            selected = packet.setdefault("_selected_experts", [])
            for container_key in ("selection", "panelSelection"):
                experts = (parsed.get(container_key) or {}).get("expert")
                if isinstance(experts, list):
                    for exp in experts:
                        if isinstance(exp, str) and exp.strip() and exp.strip() not in selected:
                            selected.append(exp.strip())
    elif stripped.startswith("[用户指令与记忆"):
        if "agentx-expert-delegation:" in stripped or "## 本轮已选专家" in stripped:
            packet["_expert_delegation_injected"] = True
    return True


def _consume_message(packet: dict[str, Any], message: dict[str, Any], root_path: str) -> None:
    role = _role(message)
    if role == "assistant":
        packet["_has_assistant"] = True
    schema_path = f"{root_path}.{role}"
    for block in _iter_blocks(message.get("content"), packet, schema_path + ".content", 0):
        block_type = str(block.get("type") or "").lower()
        if block_type in {"thinking", "reasoning"}:
            _warn(packet, "THINKING_NOT_USED", "思考块不进入助理陈述。")
            continue
        if block_type in {"tool_result", "tool_response"}:
            text = _result_text(block.get("output", block.get("content")))
            tc_id = block.get("id") or block.get("tool_use_id") or block.get("tool_call_id")
            _consume_result_text(
                packet,
                text,
                schema_path + ".tool_result",
                tool_name=block.get("name"),
                tool_call_id=(str(tc_id) if tc_id else None),
            )
            continue
        if block_type in {"tool_call", "tool_use", "function_call"} or (
            block.get("name") and ("input" in block or "arguments" in block)
        ):
            packet["_has_assistant"] = True
            tc_id = block.get("id") or block.get("tool_use_id") or block.get("tool_call_id")
            _record_tool(
                packet,
                str(block.get("name") or ""),
                block.get("input", block.get("arguments")),
                schema_path + ".tool_call",
                tool_call_id=(str(tc_id) if tc_id else None),
            )
            continue
        text = block.get("text")
        if isinstance(text, str) and text.strip():
            if role == "user":
                if packet.get("_current_expert"):
                    continue
                if _consume_platform_user_block(packet, text):
                    continue
                packet.setdefault("user_turns", []).append({"id": message.get("id"), "text": text.strip()})
                packet["utterance"] = (packet["utterance"] + "\n" + text.strip()).strip()
            elif role == "assistant":
                evidence = packet.setdefault("intent_evidence", [])
                ev_stmt = {"id": f"ev_{len(evidence)+1}", "source": "assistant_statement",
                           "turn": len(packet.get("user_turns", [])), "text": text.strip()}
                if packet.get("_current_expert"):
                    ev_stmt["expert"] = packet["_current_expert"]
                evidence.append(ev_stmt)
                packet["_assistant_texts"].append(text.strip())
                packet["_has_assistant"] = True
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        _use_schema(packet, schema_path + ".tool_calls")
        for index, call in enumerate(tool_calls):
            if not isinstance(call, dict):
                continue
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            raw_name = function.get("name") or call.get("name")
            if not raw_name:
                continue
            packet["_has_assistant"] = True
            tc_id = call.get("id")
            _record_tool(
                packet,
                str(raw_name),
                function.get("arguments", call.get("arguments", call.get("input"))),
                f"{schema_path}.tool_calls[{index}]",
                tool_call_id=(str(tc_id) if tc_id else None),
            )
    if role == "tool":
        tc_id = message.get("tool_call_id") or message.get("id")
        _consume_result_text(
            packet,
            _result_text(message.get("content")),
            schema_path + ".content",
            tool_name=message.get("name"),
            tool_call_id=(str(tc_id) if tc_id else None),
        )


def read_json_file(path: Path) -> tuple[Any, str, int, Path]:
    resolved = assert_readable_session(path)
    raw = resolved.read_bytes()
    data, encoding = load_json_bytes(raw)
    return data, encoding, len(raw), resolved


def extract_file(path: Path, *, experts_dir: Path | None = None) -> dict[str, Any]:
    data, encoding, size, resolved = read_json_file(path)
    if is_packet(data):
        raise ValueError("这个文件已经是评判材料，不是会话 JSON。")
    return extract_session(data, source_path=resolved, encoding=encoding, size=size, experts_dir=experts_dir)
