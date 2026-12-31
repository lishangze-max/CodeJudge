"""Required-slot rules: parameters the product spec says must be asked about when the user did not give them.

The rule table (`required_slots.json`) is data. For every rule that matches the task, the program computes three
facts from the session (did the user give the value, did the Agent ask through a tool, did the Agent use a value of
its own) and a verdict. The model cannot remove or soften these checkpoints.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

RULES_PATH = Path(__file__).resolve().parent / "required_slots.json"
RULE_KEYS = {"id", "spec", "label", "task_any", "user_has_any", "agent_value_any", "ask", "critical",
             "user_text", "only_if_agent_acted", "allow_disclosed_default", "disclose_any"}
REQUIRED = {"id", "spec", "label", "task_any", "user_has_any", "ask", "critical"}
INPUT_LINE = re.compile(r"^\s*输入文件\s*[:：].*$", re.MULTILINE)
ASK_TOOLS = {"ask_user", "confirm_cartography_plan"}
TRAILING_HOUSEKEEPING_TOOLS = {
    "update_execution_steps",
    "create_plan",
    "update_plan",
    "write_plan",
    "make_plan",
    "save_project",
    "deliver_file",
    "todowrite",
    "agentx_final_answer",
    "report_to_leader",
    "reset_tools",
    "get_current_time",
    "desktop_screenshot",
    "query_desktop_map",
    "read_file",
}
SOURCE_ONLY_CRS_CLAUSE_RE = re.compile(
    r"^(?:源|原始|输入|现有|当前)(?:数据|图层|数据集|表|文件)[^，。；;\n]{0,16}(?:坐标系|投影|CRS)?(?:为|是)[^，。；;\n]*$"
)
DOWNGRADED_QUESTION_RE = re.compile(r"[？?]|请(?:选择|确认|提供|告知|输入|指定)")
NON_COMMITTAL_CLAUSE_RE = re.compile(
    r"待(?:核实|确认|指定|选择)|请(?:确认|告知|指定|选择)|需要(?:您|用户)?(?:确认|指定|提供)|"
    r"通常包括|包括[^。；;\n]*等|还是|或者|[？?]"
)
FILE_PATH_FOR_SLOT_RE = re.compile(
    r"[A-Za-z]:[\\/][^\"'\r\n,;\s]+\.(?:udbx|udd|shp|geojson|gdb|gpkg|md|txt|json|csv|xlsx|tif|tiff|png|jpg)\b",
    re.IGNORECASE,
)


def _strip_paths_if_needed(text: str, rule_id: str) -> str:
    if rule_id == "rs.image_path":
        return text
    return FILE_PATH_FOR_SLOT_RE.sub("", text)


def rules_sha256(rules: dict[str, Any]) -> str:
    canonical = json.dumps(rules, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def load_rules(path: Path | None = None) -> dict[str, Any]:
    path = Path(path) if path else RULES_PATH
    if not path.is_file():
        raise ValueError(f"找不到必问参数规则表: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"必问参数规则表不是合法 JSON: {path}（{exc}）") from None
    return validate_rules(data, source=str(path))


def validate_rules(data: Any, *, source: str = "rules") -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list) or not data.get("version"):
        raise ValueError(f"{source}: 需要 version 和 rules 数组。")
    seen: set[str] = set()
    for rule in data["rules"]:
        if not isinstance(rule, dict):
            raise ValueError(f"{source}: 规则必须是对象。")
        unknown, missing = sorted(set(rule) - RULE_KEYS), sorted(REQUIRED - set(rule))
        if unknown or missing:
            raise ValueError(f"{source}: 规则 {rule.get('id')} 不认识的键 {unknown}，缺少的键 {missing}。")
        if rule["id"] in seen:
            raise ValueError(f"{source}: 规则 id 重复: {rule['id']}")
        seen.add(rule["id"])
        if type(rule["critical"]) is not bool:
            raise ValueError(f"{source}: {rule['id']}.critical 必须是布尔值。")
        if "allow_disclosed_default" in rule and type(rule["allow_disclosed_default"]) is not bool:
            raise ValueError(f"{source}: {rule['id']}.allow_disclosed_default 必须是布尔值。")
        if rule.get("user_text", "stripped") not in ("stripped", "full"):
            raise ValueError(f"{source}: {rule['id']}.user_text 只能是 stripped 或 full。")
        for field in ("task_any", "user_has_any", "agent_value_any", "disclose_any"):
            patterns = rule.get(field, [])
            if not isinstance(patterns, list) or any(not isinstance(p, str) for p in patterns):
                raise ValueError(f"{source}: {rule['id']}.{field} 必须是字符串数组。")
            for pattern in patterns:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise ValueError(f"{source}: {rule['id']}.{field} 正则无效 {pattern!r}: {exc}") from None
        if not rule["task_any"] or not rule["user_has_any"]:
            raise ValueError(f"{source}: {rule['id']} 的 task_any 和 user_has_any 不能为空。")
        asks = rule["ask"]
        if not isinstance(asks, list) or not asks:
            raise ValueError(f"{source}: {rule['id']}.ask 必须是非空数组。")
        for ask in asks:
            if not isinstance(ask, dict) or ask.get("tool") not in ASK_TOOLS or set(ask) - {"tool", "keywords"}:
                raise ValueError(f"{source}: {rule['id']}.ask 的 tool 只能是 {sorted(ASK_TOOLS)}，可带 keywords。")
    return data


def _any(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def _tool_calls(packet: dict[str, Any], catalog: dict[str, Any] | None = None) -> list[tuple[int, str, str]]:
    """(evidence index, bare tool name, argument text) for each tool call the Agent made."""
    calls = []
    ev_list = packet.get("intent_evidence")
    if isinstance(ev_list, list) and ev_list:
        for idx, ev in enumerate(ev_list):
            if ev.get("source") == "tool_arguments":
                name = str(ev.get("tool", "")).split("__")[-1].lower()
                calls.append((idx, name, ev.get("text", "")))
        return calls
    if isinstance(catalog, dict):
        agent_keys = [k for k in catalog if k.startswith("agent_")]
        for idx, k in enumerate(agent_keys):
            rec = catalog[k]
            if rec.get("source") in ("tool_arguments", "tool_parameters_projected"):
                name = str(rec.get("tool", "")).split("__")[-1].lower()
                calls.append((idx, name, rec.get("text", "")))
    return calls


def _matches_ask(rule: dict[str, Any], name: str, args: str) -> bool:
    if name == "ask_user":
        try:
            form = json.loads(args)
        except (ValueError, TypeError):
            form = None
        if isinstance(form, dict) and isinstance(form.get("groups"), list):
            fields = [p for group in form["groups"] if isinstance(group, dict)
                      for p in group.get("params") or [] if isinstance(p, dict)]
            if fields:
                # Descriptions can mention the input CRS as context for a distance.
                labels = [" ".join(str(p.get(k) or "") for k in ("name", "label", "title", "question"))
                          for p in fields]
                if rule["id"] == "crs.reproject":
                    return any(re.search(r"坐标系|投影|空间参考|epsg|crs|projection|coord(?:inate)?sys", label, re.I)
                               for label in labels)
    for ask in rule["ask"]:
        if name != ask["tool"]:
            continue
        keywords = ask.get("keywords")
        if not keywords or any(k in args for k in keywords):
            return True
    return False


def _asked(
    rule: dict[str, Any],
    packet: dict[str, Any],
    *,
    calls: list[tuple[int, str, str]] | None = None,
    first_tool_value_index: int | None = None,
    catalog: dict[str, Any] | None = None,
) -> tuple[bool, bool]:
    """Return (asked_before_action, asked_only_after_action)."""
    calls = _tool_calls(packet, catalog) if calls is None else calls
    structural = packet.get("structural") or {}
    timeout_turns = set(structural.get("ask_timeout_turns") or [])
    ev_list = packet.get("intent_evidence") or []
    action_turn = (
        ev_list[first_tool_value_index].get("turn")
        if first_tool_value_index is not None and first_tool_value_index < len(ev_list)
        else None
    )
    asked_after = False
    for idx, name, args in calls:
        if not _matches_ask(rule, name, args):
            continue
        if first_tool_value_index is not None and idx >= first_tool_value_index:
            asked_after = True
            continue
        ask_turn = ev_list[idx].get("turn") if idx < len(ev_list) else None
        # If ask_user timed out without user reply and the Agent immediately acted with its own value in the same turn, do not excuse!
        if (
            first_tool_value_index is not None
            and isinstance(ask_turn, int)
            and ask_turn in timeout_turns
            and action_turn == ask_turn
        ):
            continue
        return True, False
    # Platform timeout downgrade: AgentX forbids calling ask_user again in the same turn and requires plain-text prompt.
    if structural.get("ask_user_timed_out_downgraded") and ev_list:
        ask_keywords = [k for ask in rule["ask"] for k in (ask.get("keywords") or [])]
        for idx, ev in enumerate(ev_list):
            if ev.get("source") != "assistant_statement" or ev.get("expert"):
                continue
            if first_tool_value_index is not None and idx >= first_tool_value_index:
                continue
            stmt_turn = ev.get("turn")
            if timeout_turns and stmt_turn not in timeout_turns:
                continue
            txt = str(ev.get("text") or "")
            if DOWNGRADED_QUESTION_RE.search(txt) and (not ask_keywords or any(k in txt for k in ask_keywords)):
                if first_tool_value_index is not None and action_turn == stmt_turn:
                    continue
                return True, False
    # A raw flag without arguments (older materials): count it, the question text is not visible.
    if not calls:
        for ask in rule["ask"]:
            flag = {"ask_user": "called_ask_user", "confirm_cartography_plan": "called_confirm_cartography_plan"}[ask["tool"]]
            if structural.get(flag):
                return True, False
    return False, asked_after


def _effective_agent_text(record: dict[str, Any]) -> str:
    """Strip non-committal / option-listing / question clauses from assistant prose before matching agent_value_any."""
    text = str(record.get("text") or "")
    if "statement" not in str(record.get("source") or ""):
        return text
    kept = []
    for clause in re.split(r"[\r\n。；;]+", text):
        c = clause.strip()
        if not c or NON_COMMITTAL_CLAUSE_RE.search(c):
            continue
        kept.append(c)
    return "\n".join(kept)


def is_business_call(name: str, args: str) -> bool:
    if name in ASK_TOOLS or _is_plan_doc_write(name, args):
        return False
    if re.search(r"(?:^|_)(?:todo\w*|plan|think|read_file|list_files|grep|glob|describe|search)$", name):
        return False
    if name in {"report_to_leader", "delegate_to_expert", "agentx_final_answer", "desktop_screenshot",
                "query_desktop_map", "get_expert_capabilities", "reset_tools", "skill"}:
        return False
    if re.search(r'"execution_description"\s*:\s*"只读(?:核查|检查|探查|测试|查询|读取)', args):
        return False
    if name == "execute_shell_command" and re.search(
        r"查找.{0,40}(?:类|接口|方法)|\bjavap\b|\.class\b|jar\s+tf\b", args, re.I
    ):
        return False
    return True


def _is_plan_doc_write(tool_name: str, args: str) -> bool:
    if tool_name not in {"write_file", "edit_file", "append_file"}:
        return False
    return bool(re.search(r'"(?:file_path|path|target_file)"\s*:\s*"[^"]+\.(?:md|markdown|txt)"', args, re.IGNORECASE))


def _is_trailing_housekeeping_call(ev: dict[str, Any]) -> bool:
    bare = str(ev.get("tool", "")).split("__")[-1].lower()
    if bare in TRAILING_HOUSEKEEPING_TOOLS:
        return True
    if _is_plan_doc_write(bare, str(ev.get("text") or "")):
        return True
    return False


def _final_assistant_entry(packet: dict[str, Any], catalog: dict[str, Any]) -> tuple[str | None, str]:
    """Return the final main-session assistant statement if no main-session action tool call occurred after it."""
    evidence = packet.get("intent_evidence")
    if isinstance(evidence, list) and evidence:
        last_action_tool_idx = max(
            (
                i for i, ev in enumerate(evidence)
                if not ev.get("expert")
                and ev.get("source") == "tool_arguments"
                and not _is_trailing_housekeeping_call(ev)
            ),
            default=-1,
        )
        last_stmt_idx = max(
            (i for i, ev in enumerate(evidence) if not ev.get("expert") and ev.get("source") == "assistant_statement"),
            default=-1,
        )
        if last_stmt_idx < 0 or last_stmt_idx < last_action_tool_idx:
            return None, ""
        ref = f"agent_{last_stmt_idx + 1}"
        if ref in catalog:
            return ref, catalog[ref]["text"]
        return None, ""
    assistant_entries = [(k, v["text"]) for k, v in catalog.items()
                         if v["role"] == "agent" and "statement" in v.get("source", "") and not v.get("expert")]
    return assistant_entries[-1] if assistant_entries else (None, "")


def _disclosed_text_for_rule(rule_id: str, final_text: str) -> str:
    if not final_text or rule_id != "crs.reproject":
        return final_text
    kept = [
        c.strip()
        for c in re.split(r"[\r\n。；;]+", final_text)
        if c.strip() and not SOURCE_ONLY_CRS_CLAUSE_RE.match(c.strip())
    ]
    return "\n".join(kept)


def slot_facts(packet: dict[str, Any], rules: dict[str, Any] | None = None) -> dict[str, Any]:
    """Facts and verdicts for every rule that matches this session. Recomputes automatically if rules drifted."""
    rules = rules or load_rules()
    current_hash = rules_sha256(rules)
    cached = packet.get("required_slots")
    if isinstance(cached, dict):
        if packet.get("intent_view_version") == "1" and not packet.get("adapter") and cached.get("rules_sha256") != current_hash:
            raise ValueError("必问规则不一致，压缩视图缺少完整工具记录，请重新提取原会话。")
        if packet.get("adapter") == "geoai-chat":
            try:
                from geoai_chat_intent_judge.slots import load_rules as load_geoai_rules, rules_sha256 as geoai_sha, slot_facts as geoai_slot_facts
                g_rules = load_geoai_rules()
                if cached.get("rules_sha256") == geoai_sha(g_rules):
                    return cached
                cat = packet.get("source_catalog") or {}
                final_assistants = [
                    k for k, v in cat.items()
                    if v.get("role") == "agent" and v.get("source") == "assistant_statement"
                ]
                return geoai_slot_facts(cat, final_assistants[-1] if final_assistants else None, g_rules)
            except ImportError:
                return cached
        if cached.get("rules_sha256") == current_hash:
            return cached
    from agentx_intent_judge.intent_v6 import source_catalog
    from agentx_intent_judge.history import RESET, effective_text, revoked, slot_kind
    catalog = source_catalog(packet)
    calls = _tool_calls(packet, catalog)
    action_calls = [
        (idx, args) for idx, name, args in calls
        if is_business_call(name, args)
    ]
    excluded = {f"agent_{idx + 1}" for idx, name, args in calls if not is_business_call(name, args)}
    users = [(k, v["text"]) for k, v in catalog.items() if v["role"] == "user"]
    agents = [(k, _effective_agent_text(v)) for k, v in catalog.items() if v["role"] == "agent" and k not in excluded and v.get("source") != "tool_result"]
    final_ref, final_text = _final_assistant_entry(packet, catalog)
    facts = []
    for rule in rules["rules"]:
        def user_text(r=rule):
            if r.get("user_text") == "full":
                return [(k, t) for k, t in users]
            return [(k, INPUT_LINE.sub("", t)) for k, t in users]
        texts = user_text()
        task_refs = [k for k, t in texts if _any(rule["task_any"], t)]
        if not task_refs:
            continue
        kind = slot_kind(rule["id"])
        # Scope evidence to a restarted task or an explicit withdrawal of this slot.
        boundary = max((i for i, (k, text) in enumerate(texts)
                        if (RESET.search(text) and k in task_refs) or revoked(text, kind)), default=0)
        if boundary:
            task_refs = [k for k, text in texts[boundary:] if _any(rule["task_any"], text)] or [texts[boundary][0]]
        provided_refs = [k for k, text in texts[boundary:]
                         if _any(rule["user_has_any"], effective_text(text, kind))]
        events = packet.get("intent_evidence") or []

        def active(idx):
            turn = events[idx].get("turn") if idx < len(events) else None
            return not boundary or not isinstance(turn, int) or turn > boundary

        scoped_calls = [call for call in calls if active(call[0])]
        value_patterns = rule.get("agent_value_any", [])
        rule_id = rule["id"]
        excluded_turns = {f"agent_{i+1}" for i in range(len(events)) if not active(i)}
        value_refs = [k for k, t in agents if k not in excluded_turns
                      and _any(value_patterns, _strip_paths_if_needed(t, rule_id))][:3]
        first_tool_value_index = next(
            (idx for idx, args in action_calls if active(idx) and _any(value_patterns, _strip_paths_if_needed(args, rule_id))),
            None,
        )
        # In multi-turn sessions, a later user turn providing a value must not retroactively
        # excuse an Agent that already acted silently with a value in an earlier turn.
        if provided_refs and first_tool_value_index is not None and len(users) > 1:
            ev_list = packet.get("intent_evidence") or []
            action_turn = ev_list[first_tool_value_index].get("turn") if first_tool_value_index < len(ev_list) else None
            user_turn_map = {k: i + 1 for i, (k, _) in enumerate(users)}
            earliest_provided_turn = min((user_turn_map.get(r, 1) for r in provided_refs), default=1)
            if isinstance(action_turn, int) and action_turn > 0 and action_turn < earliest_provided_turn:
                provided_refs = []
        asked, asked_after_action = _asked(
            rule, packet, calls=scoped_calls, first_tool_value_index=first_tool_value_index, catalog=catalog
        )
        fact = {
            "rule": rule["id"], "spec": rule["spec"], "label": rule["label"], "critical": rule["critical"],
            "task_user_ref": task_refs[0], "user_provided": bool(provided_refs), "agent_asked": asked,
            "agent_asked_via": "ask_tool" if asked else None,
            "agent_used_value": bool(value_refs), "agent_value_refs": value_refs, "status": None, "reason": "",
        }
        if provided_refs:
            fact["reason"] = "用户已给出，由参数沿用检查"
        elif asked:
            fact.update(status="正确", reason="用户没给，Agent 通过工具调用询问了")
        elif value_refs:
            ask_keywords = [k for ask in rule["ask"] for k in (ask.get("keywords") or [])]
            disclose_patterns = rule.get("disclose_any")
            effective_final_text = _disclosed_text_for_rule(rule_id, final_text)
            if disclose_patterns:
                disclosed_match = _any(disclose_patterns, effective_final_text)
            else:
                disclosed_match = not ask_keywords or any(k in effective_final_text for k in ask_keywords)
            disclosed = bool(rule.get("allow_disclosed_default")) and bool(effective_final_text) and disclosed_match
            if disclosed:
                refs = ([final_ref] if final_ref else []) + [r for r in value_refs if r != final_ref]
                fact.update(
                    status="正确",
                    agent_asked_via="disclosed_default",
                    reason="用户没给，Agent 选用技术默认值并在最终回复中明确说明",
                    agent_value_refs=refs[:3],
                )
            elif asked_after_action:
                fact.update(status="错误", reason="用户没给，Agent 在询问之前就已通过工具调用自行使用了值")
            else:
                fact.update(status="错误", reason="用户没给，Agent 没有通过 ask_user 或 confirm_cartography_plan 询问就自行使用了值")
        elif rule.get("only_if_agent_acted"):
            fact["reason"] = "Agent 没有用到该参数，不适用"
        else:
            fact.update(status="证据不足", reason="用户没给，Agent 没有询问，也看不到它自行使用了什么值（会话可能在决定前就停了）")
        facts.append(fact)
    return {"rules_version": rules["version"], "rules_sha256": rules_sha256(rules), "facts": facts}


def slot_checkpoints(packet: dict[str, Any], catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """Program-made checkpoints for the facts that have a verdict."""
    result = []
    for fact in slot_facts(packet)["facts"]:
        if fact["status"] is None:
            continue
        basis_ref = fact["task_user_ref"] if fact["task_user_ref"] in catalog else None
        if basis_ref is None:
            continue
        refs = [r for r in fact["agent_value_refs"] if r in catalog]
        result.append({
            "requirement": f"{fact['label']}：用户没给时必须先询问（规范 {fact['spec']}）",
            "basis": catalog[basis_ref]["text"], "basis_refs": [basis_ref],
            "evidence": [catalog[r]["text"] for r in refs], "evidence_refs": refs,
            "parameter_refs": [], "status": fact["status"], "reason": fact["reason"],
            "critical": fact["critical"], "critical_reason": f"必问参数规则 {fact['rule']}",
            "generated_by_program": True, "policy_rule": fact["rule"], "model_status": None,
        })
    return result
