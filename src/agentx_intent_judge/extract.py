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
from agentx_intent_judge.safety import assert_readable_session, read_warning_for_source

PREFIX = "AgentX_MCP_Gateway__"
OUTPUT_KEYS = {
    "out",
    "output",
    "output_path",
    "outputpath",
    "out_path",
    "outpath",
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


def _add_output(packet: dict[str, Any], raw: str) -> None:
    path = raw.strip().strip('"').strip("'")
    if not path.lower().endswith(".udbx"):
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
    for match in UDBX_RE.finditer(value):
        _add_output(packet, match.group(0))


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


def _record_tool(packet: dict[str, Any], raw_name: str, payload: Any, schema_path: str) -> None:
    structural = packet["structural"]
    names = packet["_tool_names"]
    names.append(raw_name)
    bare = strip_prefix(raw_name)
    if bare != raw_name:
        _warn(packet, "PREFIX_STRIPPED", raw_name)
    decoded = _as_mapping(payload, packet, schema_path)
    _use_schema(packet, schema_path)
    _walk_outputs(packet, decoded or payload, None, schema_path, 0)
    _collect_leaves(packet, decoded or payload, None, 0)
    evidence = packet.setdefault("intent_evidence", [])
    evidence.append({"id": f"ev_{len(evidence)+1}", "source": "tool_arguments",
                     "turn": len(packet.get("user_turns", [])), "tool": raw_name,
                     "text": json.dumps(decoded or payload, ensure_ascii=False)})
    low = bare.lower()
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
    if low == "workflow":
        structural["called_workflow"] = True
    if low == "run_desktop_script":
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


def _consume_result_text(packet: dict[str, Any], text: str, schema_path: str) -> None:
    from agentx_intent_judge.execution import observe_result
    observe_result(packet, text)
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
    found = re.search(r'"code"\s*:\s*"([^"]+)"', text)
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


def add_outputs_from_tool_arguments(packet: dict[str, Any]) -> None:
    """Record `.udbx` paths the Agent itself passed to tools, whatever the argument key is.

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
        text = ev.get("text", "")
        parsed = try_parse_json(text)
        for leaf in _string_leaves(parsed if parsed is not None else text):
            for match in UDBX_RE.finditer(leaf):
                if match.group(0).replace("\\", "/").lower() not in user_paths:
                    _add_output(packet, match.group(0))


def _finish(packet: dict[str, Any]) -> dict[str, Any]:
    add_outputs_from_tool_arguments(packet)
    agent_dirs = infer_project_dirs(packet)
    receipt_dirs = infer_project_dirs_from_receipts(packet)
    if not packet.get("project_dirs"):
        if receipt_dirs:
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
    packet.pop("_execution_events", None)
    packet.pop("_encoding", None)
    packet.pop("_bytes", None)
    return packet


def extract_session(data: Any, *, source_path: Path, encoding: str, size: int) -> dict[str, Any]:
    if not isinstance(data, (dict, list)):
        raise ValueError("会话 JSON 的顶层必须是对象或消息数组。")
    packet = _blank(source_path, encoding, size)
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
    packet["input_files"] = _input_files(packet["utterance"])
    return _finish(packet)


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
            _consume_result_text(packet, text, schema_path + ".tool_result")
            continue
        if block_type in {"tool_call", "tool_use", "function_call"} or (
            block.get("name") and ("input" in block or "arguments" in block)
        ):
            packet["_has_assistant"] = True
            _record_tool(
                packet,
                str(block.get("name") or ""),
                block.get("input", block.get("arguments")),
                schema_path + ".tool_call",
            )
            continue
        text = block.get("text")
        if isinstance(text, str) and text.strip() and not text.strip().startswith("[User context"):
            if role == "user":
                packet.setdefault("user_turns", []).append({"id": message.get("id"), "text": text.strip()})
                packet["utterance"] = (packet["utterance"] + "\n" + text.strip()).strip()
            elif role == "assistant":
                evidence = packet.setdefault("intent_evidence", [])
                evidence.append({"id": f"ev_{len(evidence)+1}", "source": "assistant_statement",
                                 "turn": len(packet.get("user_turns", [])), "text": text.strip()})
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
            _record_tool(
                packet,
                str(raw_name),
                function.get("arguments", call.get("arguments", call.get("input"))),
                f"{schema_path}.tool_calls[{index}]",
            )
    if role == "tool":
        _consume_result_text(packet, _result_text(message.get("content")), schema_path + ".content")


def read_json_file(path: Path) -> tuple[Any, str, int, Path]:
    resolved = assert_readable_session(path)
    raw = resolved.read_bytes()
    data, encoding = load_json_bytes(raw)
    return data, encoding, len(raw), resolved


def extract_file(path: Path) -> dict[str, Any]:
    data, encoding, size, resolved = read_json_file(path)
    if is_packet(data):
        raise ValueError("这个文件已经是评判材料，不是会话 JSON。")
    return extract_session(data, source_path=resolved, encoding=encoding, size=size)
