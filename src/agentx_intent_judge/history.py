"""Scope prior user facts to the task and the slot explicitly carried forward."""
import re

SLOTS = {
    "distance": r"距离|半径|缓冲宽度|\d+\s*(?:千米|公里|米|km|m\b)",
    "crs": r"坐标系|投影",
    "threshold": r"阈值",
    "path": r"路径|文件|图层|数据源|影像",
    "target_name": r"名称|表名",
    "field": r"字段",
    "type": r"类型|方式|方法",
    "scope": r"范围",
}
RULE_KINDS = {"crs.reproject": "crs", "rs.image_path": "path", "overlay.subtype": "type"}
RESET = re.compile(r"新任务|新的任务|换个任务|另一个任务|重新开始|从头开始|忽略(?:此前|之前|上文|前面)|取消(?:上次|之前|原来)的?任务")
REVOKE = re.compile(r"不再沿用|不沿用|不要再用|不继承|不再使用|不要使用|不再用|不要沿用|不用|不使用|不要用|撤销|取消|放弃|舍弃|清除|重置|作废|忽略")
CONTINUE = re.compile(r"继续|接着|沿用|同样|相同|照旧|不变|上次|上轮|刚才|之前的|改成|改为|更正|给它|对它|该图层|上述|前述|再用")
COPY = re.compile(r"沿用|同样|相同|照旧|保持|不变|跟上次一样|和上次一样")


def slot_kind(rule_id):
    return RULE_KINDS.get(rule_id, rule_id.split(".")[-1])


def revoked(text, kind):
    for part in re.split(r"[，,。；;\n]", text):
        if not REVOKE.search(part) or re.search(r"(?:不用|不要)(?:再)?(?:问|询问|确认|澄清)", part):
            continue
        named = {key for key, pattern in SLOTS.items() if re.search(pattern, part)}
        if kind in named or (not named and re.search(r"上次|上轮|之前|原来|参数|全部|所有", part)):
            return True
    return False


def allows_history(text, kind, pending=False):
    if revoked(text, kind):
        return False
    copied = [part for part in re.split(r"[，,。；;\n]", text)
              if COPY.search(part) and not REVOKE.search(part)]
    named = {key for key, pattern in SLOTS.items() if any(re.search(pattern, part) for part in copied)}
    if named and kind in named:
        return True
    if RESET.search(text):
        return False
    if named and not pending and not re.search(r"给它|对它|继续|该图层", text):
        return False
    if pending and not re.search(r"做缓冲|建立缓冲|生成缓冲|进行缓冲|制作专题图|做质检", text):
        return True
    return any(CONTINUE.search(part) and not REVOKE.search(part)
               for part in re.split(r"[，,。；;\n]", text))


def prior_refs(catalog, kind):
    """Newest first. A reset or revocation also blocks older turns from resurfacing."""
    current = "\n".join(v["text"] for v in catalog.values() if v["role"] == "user")
    previous = [(k, v) for k, v in catalog.items() if v.get("source") == "previous_user"]
    for ref, record in reversed(previous):
        if not allows_history(current, kind, record.get("pending_clarification", False)):
            break
        yield ref
        current = record["text"]


def effective_text(text, kind):
    """An old value mentioned only to withdraw it is not a new declaration."""
    parts = re.split(r"([，,。；;\n])", text)
    for i in range(0, len(parts), 2):
        if revoked(parts[i], kind):
            replacement = re.split(r"改为|改成|改用|换成|换为", parts[i])
            parts[i] = replacement[-1] if len(replacement) > 1 else ""
    return "".join(parts)


def active_parameters(text):
    from agentx_intent_judge.params import declared_parameters

    active = []
    filtered_keys = {}
    for param in declared_parameters(text):
        kind = param["kind"]
        if kind not in filtered_keys:
            filtered = effective_text(text, kind)
            filtered_keys[kind] = (None if filtered == text else
                                   {p["_key"] for p in declared_parameters(filtered)})
        if filtered_keys[kind] is None or param["_key"] in filtered_keys[kind]:
            active.append(param)
    return active
