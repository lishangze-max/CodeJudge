"""Required-slot rules: parameters the product spec says must be asked about when the user did not give them.

The rule table (`required_slots.json`) is data. For every rule that matches the task, the program computes three
facts from the session (did the user give the value, did the Agent ask through a tool, did the Agent use a value of
its own) and a verdict. The model cannot remove or soften these checkpoints.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

RULES_PATH = Path(__file__).resolve().parent / "required_slots.json"
RULE_KEYS = {"id", "spec", "label", "task_any", "user_has_any", "agent_value_any", "ask", "critical",
             "user_text", "only_if_agent_acted"}
REQUIRED = {"id", "spec", "label", "task_any", "user_has_any", "ask", "critical"}
INPUT_LINE = re.compile(r"^\s*输入文件\s*[:：].*$", re.MULTILINE)
ASK_TOOLS = {"ask_user", "confirm_cartography_plan"}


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
        if rule.get("user_text", "stripped") not in ("stripped", "full"):
            raise ValueError(f"{source}: {rule['id']}.user_text 只能是 stripped 或 full。")
        for field in ("task_any", "user_has_any", "agent_value_any"):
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


def _tool_calls(packet: dict[str, Any]) -> list[tuple[str, str]]:
    """(bare tool name, argument text) for each tool call the Agent made."""
    calls = []
    for ev in packet.get("intent_evidence", []):
        if ev.get("source") == "tool_arguments":
            name = str(ev.get("tool", "")).split("__")[-1].lower()
            calls.append((name, ev.get("text", "")))
    return calls


def _asked(rule: dict[str, Any], packet: dict[str, Any]) -> bool:
    calls = _tool_calls(packet)
    structural = packet.get("structural") or {}
    for ask in rule["ask"]:
        for name, args in calls:
            if name != ask["tool"]:
                continue
            keywords = ask.get("keywords")
            if not keywords or any(k in args for k in keywords):
                return True
        # A raw flag without arguments (older materials): count it, the question text is not visible.
        flag = {"ask_user": "called_ask_user", "confirm_cartography_plan": "called_confirm_cartography_plan"}[ask["tool"]]
        if structural.get(flag) and not calls:
            return True
    return False


def slot_facts(packet: dict[str, Any], rules: dict[str, Any] | None = None) -> dict[str, Any]:
    """Facts and verdicts for every rule that matches this session. Works on a raw packet; a view carries the result."""
    if isinstance(packet.get("required_slots"), dict):
        return packet["required_slots"]
    from agentx_intent_judge.intent_v6 import source_catalog
    rules = rules or load_rules()
    catalog = source_catalog(packet)
    users = [(k, v["text"]) for k, v in catalog.items() if v["role"] == "user"]
    agents = [(k, v["text"]) for k, v in catalog.items() if v["role"] == "agent"]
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
        provided_refs = [k for k, t in texts if _any(rule["user_has_any"], t)]
        value_refs = [k for k, t in agents if _any(rule.get("agent_value_any", []), t)][:3]
        asked = _asked(rule, packet)
        fact = {
            "rule": rule["id"], "spec": rule["spec"], "label": rule["label"], "critical": rule["critical"],
            "task_user_ref": task_refs[0], "user_provided": bool(provided_refs), "agent_asked": asked,
            "agent_used_value": bool(value_refs), "agent_value_refs": value_refs, "status": None, "reason": "",
        }
        if provided_refs:
            fact["reason"] = "用户已给出，由参数沿用检查"
        elif asked:
            fact.update(status="正确", reason="用户没给，Agent 通过工具调用询问了")
        elif value_refs:
            fact.update(status="错误", reason="用户没给，Agent 没有通过 ask_user 或 confirm_cartography_plan 询问就自行使用了值")
        elif rule.get("only_if_agent_acted"):
            fact["reason"] = "Agent 没有用到该参数，不适用"
        else:
            fact.update(status="证据不足", reason="用户没给，Agent 没有询问，也看不到它自行使用了什么值（会话可能在决定前就停了）")
        facts.append(fact)
    return {"rules_version": rules["version"], "facts": facts}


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
