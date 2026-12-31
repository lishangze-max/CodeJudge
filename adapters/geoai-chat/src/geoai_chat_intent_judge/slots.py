"""GeoAIChat required-slot facts.

Same fact structure and verdict table as the root project (see docs/WIKI.md section 3), but:
* the rule table is the adapter's own ``required_slots.json`` (arcpy-style value patterns);
* "Agent used a value" is searched only in the Agent's tool calls, not in its prose;
* "Agent asked" means a dedicated ask/confirm tool call, or the turn ending with a question to the user
  while no tool call in the turn already used a value.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parent / "required_slots.json"
INPUT_LINE = re.compile(r"^\s*输入文件\s*[:：].*$", re.MULTILINE)
RULE_KEYS = {"id", "spec", "label", "task_any", "user_has_any", "agent_value_any", "ask", "critical",
             "user_text", "only_if_agent_acted", "allow_disclosed_default", "disclose_any"}
REQUIRED = {"id", "spec", "label", "task_any", "user_has_any", "ask", "critical"}


DEFAULT_NON_ACTION_TOOL_PATTERN = r"(?i)^(?:.*_)?(todo(?:write|read|list)?|plan(?:ning)?|think|note|scratchpad)[a-z_]*$"
COURTESY_QUESTION_RE = re.compile(
    r"^(?:您?(?:还有|是否还有|还需要|是否需要)(?:其他|别的|什么|进一步)(?:需求|问题|帮助|服务|操作|分析|调整|修改)?[^？?]*[？?]|"
    r"有问题随时[^？?]*[？?]|"
    r"(?:需要|要)我(?:再|继续|为您(?:打开|保存|导出|展示))[^？?]*[？?])$"
)
PROMPT_LEAD_RE = re.compile(r"请(?:确认|告知|提供|选择|补充|指定|回答|说明)|请问")
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*•]|\d+[.、)）])\s*")


def rules_sha256(rules):
    """Canonical SHA-256 of the validated rule table so rule edits are always detectable."""
    canonical = json.dumps(rules, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def load_rules(path=None):
    path = Path(path) if path else RULES_PATH
    if not path.is_file():
        raise ValueError(f"找不到 GeoAIChat 必问参数规则表: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"GeoAIChat 必问参数规则表不是合法 JSON: {path}（{exc}）") from None
    return validate_rules(data, str(path))


def validate_rules(data, source="rules"):
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list) or not data.get("version"):
        raise ValueError(f"{source}: 需要 version 和 rules 数组。")
    try:
        re.compile(data.get("ask_tool_pattern", "a^"))
    except re.error as exc:
        raise ValueError(f"{source}: ask_tool_pattern 正则无效: {exc}") from None
    try:
        re.compile(data.get("non_action_tool_pattern", DEFAULT_NON_ACTION_TOOL_PATTERN))
    except re.error as exc:
        raise ValueError(f"{source}: non_action_tool_pattern 正则无效: {exc}") from None
    seen = set()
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
        if not isinstance(rule["ask"], dict) or set(rule["ask"]) - {"keywords"}:
            raise ValueError(f"{source}: {rule['id']}.ask 只能是 {{\"keywords\": [...]}}。")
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
    return data


def _any(patterns, text):
    return any(re.search(p, text) for p in patterns)


def _bare_tool_name(call_text):
    try:
        return str(json.loads(call_text).get("function", {}).get("name", ""))
    except (ValueError, AttributeError):
        return ""


def _text_asks_about_slot(final_text: str, keywords: list[str]) -> bool:
    """True only when a non-courtesy question clause (or structured prompt list) asks about the slot keywords."""
    if not final_text or not re.search(r"[？?]", final_text):
        return False
    # Check each sentence ending with a question mark first.
    clauses = [c.strip() for c in re.split(r"(?<=[。！？!?])\s*|\r?\n+", final_text) if c.strip()]
    question_clauses = [
        c for c in clauses
        if re.search(r"[？?]", c) and not COURTESY_QUESTION_RE.match(c)
    ]
    if question_clauses:
        if not keywords or any(any(k in qc for k in keywords) for qc in question_clauses):
            return True
    # Also support a prompt lead + bulleted/numbered list where the question mark sits on the lead or closing line.
    lines = [ln.strip() for ln in final_text.splitlines() if ln.strip()]
    has_non_courtesy_q = bool(question_clauses)
    if has_non_courtesy_q and any(PROMPT_LEAD_RE.search(ln) for ln in lines):
        list_lines = [ln for ln in lines if LIST_ITEM_RE.match(ln) and not COURTESY_QUESTION_RE.match(ln)]
        if list_lines and (not keywords or any(any(k in ln for k in keywords) for ln in list_lines)):
            return True
    return False


def _asked(rule, rules, call_entries, final_ref, final_text, first_value_index):
    """Returns (asked, how, evidence_ref)."""
    keywords = rule["ask"].get("keywords") or []
    pattern = re.compile(rules.get("ask_tool_pattern", "a^"))
    for idx, (ref, text) in enumerate(call_entries):
        if first_value_index is not None and idx >= first_value_index:
            break
        name = _bare_tool_name(text)
        if pattern.match(name) and (not keywords or any(k in text for k in keywords)):
            return True, "ask_tool", ref
    # A question that ends the turn counts only if the Agent did not already act on a value of its own.
    if final_text and first_value_index is None and _text_asks_about_slot(final_text, keywords):
        return True, "turn_ends_with_question", final_ref
    return False, None, None


def _effective_call_text(call_text):
    """For builtin_run_arcpy, strip comment and print lines from code so prose/comments don't trigger agent_value_any."""
    try:
        obj = json.loads(call_text)
        fn = obj.get("function") or {}
        if fn.get("name") != "builtin_run_arcpy":
            return call_text
        args = json.loads(fn.get("arguments") or "{}")
        code = args.get("code")
        if not isinstance(code, str):
            return call_text
        lines = []
        for line in code.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or re.match(r"^print\s*\(", s):
                continue
            lines.append(re.sub(r"#.*$", "", line))
        return "\n".join(lines)
    except (ValueError, TypeError, AttributeError):
        return call_text


def slot_facts(catalog, final_ref=None, rules=None):
    """Facts and verdicts, in the structure the shared scorer expects in ``required_slots``.

    ``final_ref`` is the catalog id of the turn's last assistant statement, if that message made no tool call.
    """
    rules = rules or load_rules()
    final_text = catalog[final_ref]["text"] if final_ref in catalog else ""
    users = [(k, v["text"]) for k, v in catalog.items() if v["role"] == "user"]
    from agentx_intent_judge.history import effective_text, prior_refs, slot_kind
    calls = [(k, v["text"]) for k, v in catalog.items() if v.get("source") == "geoai_tool_call"]
    ask_pattern = re.compile(rules.get("ask_tool_pattern", "a^"))
    non_action_pattern = re.compile(rules.get("non_action_tool_pattern", DEFAULT_NON_ACTION_TOOL_PATTERN))
    facts = []
    for rule in rules["rules"]:
        texts = [(k, t) for k, t in users] if rule.get("user_text") == "full" else \
            [(k, INPUT_LINE.sub("", t)) for k, t in users]
        task_refs = [k for k, t in texts if _any(rule["task_any"], t)]
        if not task_refs:
            continue
        kind = slot_kind(rule["id"])
        provided = [k for k, t in texts if _any(rule["user_has_any"], effective_text(t, kind))]
        if not provided:
            for ref in prior_refs(catalog, kind):
                prior = catalog[ref]["text"]
                if rule.get("user_text") != "full":
                    prior = INPUT_LINE.sub("", prior)
                if _any(rule["user_has_any"], effective_text(prior, kind)):
                    provided = [ref]
                    break
        value_hits = [
            (idx, k) for idx, (k, t) in enumerate(calls)
            if not ask_pattern.match(_bare_tool_name(t))
            and not non_action_pattern.match(_bare_tool_name(t))
            and _any(rule.get("agent_value_any", []), _effective_call_text(t))
        ]
        value_refs = [k for _, k in value_hits[:3]]
        first_value_index = value_hits[0][0] if value_hits else None
        asked, how, ask_ref = _asked(rule, rules, calls, final_ref, final_text, first_value_index)
        fact = {
            "rule": rule["id"], "spec": rule["spec"], "label": rule["label"], "critical": rule["critical"],
            "task_user_ref": task_refs[0], "user_provided": bool(provided), "agent_asked": asked,
            "agent_asked_via": how, "agent_used_value": bool(value_refs), "agent_value_refs": value_refs,
            "status": None, "reason": "",
        }
        if provided:
            fact["reason"] = "用户已给出，由参数沿用检查"
        elif asked:
            refs = ([ask_ref] if ask_ref else []) + [r for r in value_refs if r != ask_ref]
            fact.update(status="正确", reason="用户没给，Agent 通过提问工具或以向用户提问结束本轮",
                        agent_value_refs=refs[:3])
        elif value_refs:
            keywords = rule["ask"].get("keywords") or []
            disclose_patterns = rule.get("disclose_any")
            if disclose_patterns:
                disclosed_match = _any(disclose_patterns, final_text)
            else:
                disclosed_match = not keywords or any(k in final_text for k in keywords)
            disclosed = bool(rule.get("allow_disclosed_default")) and bool(final_text) and disclosed_match
            if disclosed:
                refs = ([final_ref] if final_ref else []) + [r for r in value_refs if r != final_ref]
                fact.update(
                    status="正确",
                    agent_asked_via="disclosed_default",
                    reason="用户没给，Agent 选用技术默认值并在最终回复中明确说明",
                    agent_value_refs=refs[:3],
                )
            else:
                fact.update(status="错误", reason="用户没给，Agent 没有先询问就在工具调用中自行使用了值")
        elif rule.get("only_if_agent_acted"):
            fact["reason"] = "Agent 没有用到该参数，不适用"
        else:
            fact.update(status="证据不足", reason="用户没给，Agent 没有询问，工具调用里也看不到它自行使用的值")
        facts.append(fact)
    return {"rules_version": rules["version"], "rules_sha256": rules_sha256(rules), "facts": facts}
