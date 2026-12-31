"""Deterministic intent projection. Original packets remain unchanged."""
import copy
from agentx_intent_judge.audit import EXTRACTOR_VERSION
import hashlib
import json
import re
from agentx_intent_judge.params import (
    declared_parameters,
    declared_parameters_from_clarification,
)
from agentx_intent_judge.required_slots import slot_facts
from agentx_intent_judge.safety import redact_secrets

OMIT = {"content", "old_text", "new_text", "script", "scriptcontent", "code",
        "repairplan", "execution_recovery", "recoveryresolution", "evidences",
        "evidencetooluseids", "followingactions"}
EXCERPT_FIELDS = {"content", "script", "scriptcontent", "code", "new_text"}
MAX_JSON_EXCERPT_CHARS = 2000
MAX_SCRIPT_EXCERPT_LINES = 8
MAX_SCRIPT_LINE_CHARS = 120
SCRIPT_PARAM_RE = re.compile(
    r"(?:dist\w*|radius\w*|setLeftDistance|setRightDistance|setEndType|BufferAnalyst|BufferRadiusUnit|createBuffer|isUnion)|"
    r"\d+(?:\.\d+)?\s*(?:米|千米|公里|km|m(?![a-zA-Z]))|"
    r"(?:EPSG|PrjCoordSys|CoordSysTrans|CoordSysTranslator|SpatialReference|CGCS2000|WGS\s*84|reproject|\.convert\s*\()|"
    r"(?:parameters\[|ThemeUnique|ThemeRange|unique.?field|class.?field|OverlayAnalyst|\.(?:erase|clip|intersect|union|identity)\s*\(|"
    r"Interpolator|IDW|target_name|out_file|out_alias|open_datasource|create_datasource|dss\.create|createDataset|"
    r"getDatasets\(\)\.get\(|setAttributeFilter|AttributeFilter|to_csv|where|sql|filter|dissolve)",
    re.IGNORECASE,
)
SCRIPT_PATH_RE = re.compile(
    r"(?<![A-Za-z])[A-Za-z]:[\\/]|"
    r"\.(?:udbx|shp|geojson|gdb|gpkg|tif|tiff|xlsx|csv)\b",
    re.IGNORECASE,
)


def _extract_script_excerpt(text: str, prune_fn, path: str):
    """Return a compact structured dict (for small JSON payloads) or key code lines, or None."""
    stripped = text.strip()
    if not stripped:
        return None
    if len(stripped) <= MAX_JSON_EXCERPT_CHARS and stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            trimmed = {
                k: v for k, v in parsed.items()
                if k.lower() not in {"productroot", "evidencedirectory", "resultfile", "workingdirectory"}
            }
            return prune_fn(trimmed, path + "_json") or None
    param_lines, path_lines, seen = [], [], set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "import ", "from ", '"""', "'''")):
            continue
        short = line[:MAX_SCRIPT_LINE_CHARS]
        if short in seen:
            continue
        if SCRIPT_PARAM_RE.search(line):
            seen.add(short)
            param_lines.append(short)
        elif SCRIPT_PATH_RE.search(line):
            seen.add(short)
            path_lines.append(short)
    lines = (param_lines + path_lines)[:MAX_SCRIPT_EXCERPT_LINES]
    return lines or None

INPUT_LINE_RE = re.compile(r"^\s*输入文件\s*[:：].*$", re.MULTILINE)
OUTPUT_PATH_PATTERNS = (
    re.compile(
        r"(?:输出|保存|存入|存到|写入|导出|另存|存放|生成|落盘|成果|结果)"
        r"(?:路径|位置|文件|数据源|到|至|为|在|于|[:：\s]){0,8}"
        r"(?:[A-Za-z]:[\\/][^\s，。,；;\"'<>|*?]+|[^\s，。,；;\"'<>|*?]+\.(?:udbx|shp|geojson|gdb|gpkg|tif|tiff|xlsx|csv)|[\"'“‘`]?[A-Za-z_]\w*\.[A-Za-z0-9_\u4e00-\u9fff]+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:[A-Za-z]:[\\/][^\s，。,；;\"'<>|*?]+|[^\s，。,；;\"'<>|*?]+\.(?:udbx|shp|geojson|gdb|gpkg|tif|tiff|xlsx|csv))"
        r".{0,8}(?:作为|设为|当作|用作)(?:输出|成果|结果|目标)",
        re.IGNORECASE,
    ),
)


def user_gave_output_path(utterance: str) -> bool:
    """True when the user explicitly specified an output path/file, not merely an input .udbx file."""
    if not isinstance(utterance, str) or not utterance.strip():
        return False
    cleaned = INPUT_LINE_RE.sub("", utterance)
    return any(p.search(cleaned) for p in OUTPUT_PATH_PATTERNS)


def _iter_json_leaves(value, key=None, depth=0):
    if depth > 12:
        return
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _iter_json_leaves(v, k, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_json_leaves(item, key, depth + 1)
    elif value is not None:
        yield (key, value)


def _evaluate_param_list(param_items: list[dict], packet) -> dict[tuple[str, str], dict]:
    from agentx_intent_judge.required_slots import is_business_call
    leaves = []
    has_calls = False
    distance_args = {}
    for idx, ev in enumerate(packet.get("intent_evidence", []), 1):
        if ev.get("source") != "tool_arguments":
            continue
        has_calls = True
        text = ev.get("text", "")
        if not is_business_call(str(ev.get("tool") or "").split("__")[-1].lower(), text):
            continue
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            leaves.append((None, text))
        else:
            args = list(_iter_json_leaves(parsed))
            leaves.extend(args)
            distance_args[f"agent_{idx}"] = args
    if not leaves and not has_calls:
        structural_params = (packet.get("structural") or {}).get("parameters") or []
        return {
            (it["kind"], it["user_value"]): it
            for it in structural_params
            if isinstance(it, dict) and it.get("kind") and it.get("user_value") is not None
        }
    synth_lines = [p["user_value"] if p["kind"] != "target_name" else f"命名为 {p['user_value']}" for p in param_items]
    synth_lines = [
        (f"大于 {p['user_value']}" if p["kind"] == "threshold" else ln)
        for p, ln in zip(param_items, synth_lines)
    ]
    from agentx_intent_judge.params import evaluate_business_parameters
    entries = evaluate_business_parameters("\n".join(synth_lines), leaves, distance_args)
    return {
        (it["kind"], it["user_value"]): it
        for it in entries
        if isinstance(it, dict) and it.get("kind") and it.get("user_value") is not None
    }

def _norm(path):
    return str(path).replace("\\", "/").rstrip("/").lower()


OUTPUT_ASK_RE = re.compile(
    r"(?:输出|保存|存放|存储|导出|另存|成果|结果|写入|落盘).{0,12}(?:路径|位置|目录|哪里|何处|方式|文件|数据源|udbx)|"
    r"(?:输出|保存|导出|成果).{0,8}(?:放|到|在)(?:哪|何处)|"
    r"output_?(?:path|dir|mode|file|sde|location|ds|datasource)|save_?(?:path|dir|mode|to)",
    re.IGNORECASE,
)


def _asked_output_location(packet) -> bool:
    """True only when ask_user actually asked about output/save location (not merely input datasource)."""
    structural = packet.get("structural") or {}
    ask_texts = []
    for ev in packet.get("intent_evidence", []):
        if ev.get("source") != "tool_arguments":
            continue
        bare = str(ev.get("tool", "")).split("__")[-1].lower()
        if bare == "ask_user":
            ask_texts.append(str(ev.get("text", "")))
    if ask_texts:
        return any(bool(OUTPUT_ASK_RE.search(t)) for t in ask_texts)
    return bool(structural.get("called_ask_user"))


def confirmed_output_paths(packet):
    """Only explicit UDBX destinations in user answers can justify external results."""
    if packet.get("intent_view_version") == "1":
        answers = [r["text"] for r in packet["source_catalog"].values()
                   if r.get("source") == "clarification_answer"]
    else:
        answers = packet.get("user_clarification_answers", [])
    for answer in reversed(answers):
        if not isinstance(answer, str):
            continue
        try:
            form = json.loads(answer)
        except ValueError:
            form = answer
        if isinstance(form, dict):
            fields = form.get("answers", form)
            if not isinstance(fields, dict):
                continue
            values = [v for k, v in fields.items() if OUTPUT_ASK_RE.fullmatch(k)]
            if not values:
                continue
        elif isinstance(form, str):
            values = [re.sub(r"^(?:输出|保存|导出)(?:路径|位置)?(?:到|至|为|[:：])?\s*", "", form.strip())]
        else:
            continue
        paths = {_norm(v.strip()) for v in values if isinstance(v, str)
                 and re.fullmatch(r'[A-Za-z]:[\\/][^:*?"<>|\r\n]+\.udbx', v.strip(), re.I)}
        if paths or isinstance(form, dict):
            return paths
    return set()


def output_location(packet):
    """Deterministic fact: did the user give an output path, and do the Agent's outputs sit in the working directory?"""
    if isinstance(packet.get("output_location"), dict):
        cached = packet["output_location"]
        if packet.get("adapter") == "geoai-chat" or not cached:
            return cached
        if "project_dirs_authoritative" not in cached:
            cached = dict(cached)
            cached["project_dirs_authoritative"] = (
                bool(cached.get("project_dirs"))
                and cached.get("project_dirs_source") != "inferred_from_session_id_paths_in_tool_calls"
            )
        return cached
    dirs = [d for d in packet.get("project_dirs", []) if isinstance(d, str) and d.strip()]
    structural = packet.get("structural") or {}

    user_paths = {
        _norm(p["user_value"])
        for p in declared_parameters(packet.get("utterance", ""))
        if p.get("kind") == "path"
    }

    def entries_for(paths, *, mark_user_specified: bool = False):
        out, seen = [], set()
        for path in paths:
            if _norm(path) in seen:
                continue
            seen.add(_norm(path))
            inside = any(_norm(path) == _norm(d) or _norm(path).startswith(_norm(d) + "/") for d in dirs)
            item = {"path": path, "inside_project_dir": inside}
            if mark_user_specified:
                item["user_specified"] = _norm(path) in user_paths
            out.append(item)
        return out

    asked_output = _asked_output_location(packet)
    src = packet.get("project_dirs_source") if dirs else None
    authoritative = bool(dirs) and src != "inferred_from_session_id_paths_in_tool_calls"
    return {
        "user_gave_output_path": user_gave_output_path(packet.get("utterance", "")),
        "agent_asked_user": asked_output,
        "agent_asked_output_location": asked_output,
        "project_dirs": dirs,
        "project_dirs_source": src,
        "project_dirs_authoritative": authoritative,
        "agent_output_paths": entries_for(structural.get("paths_looking_like_udbx_output", [])),
        "agent_written_files": entries_for(structural.get("written_files", []), mark_user_specified=True),
        "rule": "工作目录已知时：成果和中间产物（Agent 写入的文件）都应在 project_dirs 内；任何一个不在其中即错误。",
    }


def build_intent_view(packet):
    if packet.get("intent_view_version") == "1":
        out_copy = redact_secrets(copy.deepcopy(packet))
        out_copy["required_slots"] = slot_facts(out_copy)
        out_copy["output_location"] = output_location(out_copy)
        return out_copy
    from agentx_intent_judge.intent_v6 import source_catalog
    catalog = source_catalog(packet)
    omitted = []
    seen_excerpts = set()
    def prune(value, path):
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if keep(k, v, path):
                    out[k] = prune(v, path + "." + k)
                elif k.lower() in EXCERPT_FIELDS and isinstance(v, str):
                    excerpt = _extract_script_excerpt(v, prune, path + "." + k)
                    if excerpt is not None:
                        sig = json.dumps(excerpt, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                        if sig not in seen_excerpts:
                            seen_excerpts.add(sig)
                            out[k + "_excerpt"] = excerpt
            return out
        if isinstance(value, list):
            return [prune(v, path + f"[{i}]") for i,v in enumerate(value)]
        return value
    def keep(k, v, path):
        if k.lower() in OMIT:
            omitted.append({"path":path+"."+k,"bytes":len(json.dumps(v,ensure_ascii=False).encode("utf-8"))})
            return False
        return True
    user_texts = [r["text"] for r in catalog.values() if r["role"] == "user"]
    for key, record in catalog.items():
        if record["source"] == "tool_arguments":
            try:
                args=json.loads(record["text"])
                record["text"]=json.dumps(prune(args,key),ensure_ascii=False,separators=(",",":"))
                record["source"]="tool_parameters_projected"
            except (ValueError,TypeError):
                omitted.append({"path":key,"reason":"unstructured_tool_arguments"})
                record["text"]="[无法结构化的工具参数未纳入意图视图]"
        if record["role"] == "agent":
            record["evidence_kind"]=("statement_of_understanding" if "statement" in record["source"]
                                     else "plan_or_parameters")
            record["contains_user_restatement"]=any(t.strip() and t.strip() in record["text"] for t in user_texts)
    collected_params: list[tuple[str, dict]] = []
    seen_param_keys: set[str] = set()
    from agentx_intent_judge.history import active_parameters, revoked
    turns = [(k, v["text"]) for k, v in catalog.items() if v["role"] == "user"]
    for i, (ref, text) in enumerate(turns):
        for p in active_parameters(text):
            if any(revoked(later, p["kind"]) for _, later in turns[i+1:]):
                continue
            if p["_key"] not in seen_param_keys:
                seen_param_keys.add(p["_key"])
                collected_params.append((ref, p))
    for ref, record in catalog.items():
        if record.get("source") == "clarification_answer":
            for p in declared_parameters_from_clarification(record["text"]):
                if p["_key"] not in seen_param_keys:
                    seen_param_keys.add(p["_key"])
                    collected_params.append((ref, p))
    follow_through = _evaluate_param_list([p for _, p in collected_params], packet) if collected_params else {}
    parameters = {}
    for ref, p in collected_params:
        key = f"param_{len(parameters)+1}"
        entry = {"kind": p["kind"], "user_value": p["user_value"], "source_ref": ref}
        ft = follow_through.get((p["kind"], p["user_value"]))
        if ft is not None:
            if ft.get("action_refs"):
                entry["action_refs"] = ft["action_refs"]
            entry["follow_through_status"] = ft.get("status")
            entry["follow_through_used_value"] = ft.get("used_value")
        parameters[key] = entry
    obs = copy.deepcopy(packet.get("execution_observation", {}))
    obs.pop("evidence", None)
    obs.pop("tool_call_accuracy", None)
    raw = json.dumps(packet, ensure_ascii=False, sort_keys=True).encode("utf-8")
    view_dict = {
        "intent_view_version": "1",
        "extractor_version": EXTRACTOR_VERSION,
        "source": packet.get("source"),
        "session_id": packet.get("session_id"),
        "model": packet.get("model"),
        "utterance": packet.get("utterance", ""),
        "completeness": packet.get("completeness"),
        "rubric_flags": packet.get("rubric_flags", {}),
        "project_dirs": packet.get("project_dirs", []),
        "output_location": output_location(packet),
        "required_slots": slot_facts(packet),
        "source_catalog": catalog,
        "declared_parameters": parameters,
        "execution_observation": obs,
        "view_audit": {
            "source_packet_sha256": hashlib.sha256(raw).hexdigest(),
            "source_packet_bytes": len(raw),
            "projection_applied": True,
            "truncated": False,
            "omitted_fields": omitted,
            "note": "正文仅保留一次；删除脚本/恢复动作正文，保留关键业务行与工具返回摘要，不按字符截断。",
        },
    }
    return redact_secrets(view_dict)
