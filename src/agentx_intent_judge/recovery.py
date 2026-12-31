"""Isolate invalid checkpoint references without accepting their claims, and repair them narrowly."""
import copy
import json

from agentx_intent_judge.intent_v6 import (
    ITEMS, ReferenceProblem, expand_compact, source_catalog, validate_checkpoint, validate_parameter_refs,
)

PREVIEW_CHARS = 100

REPAIR_SYSTEM = (
    "你只修复检查点的来源引用，不改变任何判定、关键性或理由。"
    "只输出 JSON：{\"fixes\":[{\"dimension\":\"...\",\"index\":0,\"basis_refs\":[\"...\"],\"evidence_refs\":[\"...\"]}]}。"
    "basis_refs 只能选 role 为 user 或 context 的 ID；evidence_refs 只能选 role 为 agent 的 ID。"
    "不适用或证据不足的检查点 evidence_refs 可为空数组。不得编造 ID。"
)


def sanitize_reply(payload, packet):
    """Expand compact refs, then isolate checkpoints whose references are invalid.

    Isolated checkpoints keep the model's own `critical` flag; the claim they made is stored in
    `isolated_original` and the reason is surfaced, never silently dropped. Structural problems
    (wrong schema, missing dimension, non-reference errors) still reject the whole reply.
    """
    out = expand_compact(payload, packet)
    errors = []
    if str(out.get("schema_version")) != "6" or set(out.get("items", {})) != set(ITEMS):
        raise ValueError("结构错误不能局部恢复")
    catalog = source_catalog(packet)
    users = [k for k, v in catalog.items() if v["role"] == "user"]
    for name, item in out["items"].items():
        if not isinstance(item, dict) or not isinstance(item.get("checkpoints"), list) or not item["checkpoints"]:
            raise ValueError("缺失维度检查点，不能局部恢复")
        for i, cp in enumerate(item["checkpoints"]):
            if not isinstance(cp, dict):
                raise ValueError("检查点结构错误")
            try:
                validate_checkpoint(cp, catalog)
                validate_parameter_refs(name, cp, packet)
            except ReferenceProblem as exc:
                if not users:
                    raise ValueError("没有用户来源，不能恢复") from exc
                original = copy.deepcopy(cp)
                errors.append({"dimension": name, "index": i, "error": str(exc), "original": original})
                cp.update(
                    status="证据不足", basis=catalog[users[0]]["text"], basis_refs=[users[0]],
                    basis_is_placeholder=True, evidence=[], evidence_refs=[], parameter_refs=[],
                    original_status=original.get("status"), isolated_original=original,
                    reason="引用校验失败，原判被隔离：" + str(exc), validation_recovery=True,
                )
    for e in errors:
        out.setdefault("需抽查点", []).append(
            f"{e['dimension']}[{e['index']}] 引用无效，原判「{e['original'].get('status')}」已隔离为证据不足：{e['error']}"
        )
    return out, errors


def catalog_index(catalog):
    return [
        {"id": k, "role": v["role"], "source": v["source"], "preview": v["text"][:PREVIEW_CHARS]}
        for k, v in catalog.items()
    ]


def build_repair_messages(errors, packet):
    """A short, dedicated repair request: bad checkpoints plus a catalog index. No packet body, no full prompt."""
    bad = [
        {"dimension": e["dimension"], "index": e["index"], "requirement": e["original"].get("requirement"),
         "status": e["original"].get("status"), "error": e["error"],
         "basis_refs": e["original"].get("basis_refs"), "evidence_refs": e["original"].get("evidence_refs")}
        for e in errors
    ]
    body = {"errors": bad, "catalog_index": catalog_index(source_catalog(packet))}
    return [
        {"role": "system", "content": REPAIR_SYSTEM},
        {"role": "user", "content": json.dumps(body, ensure_ascii=False)},
    ]


def apply_repair(payload, errors, fixes_payload):
    """Merge only the reference fields of repaired checkpoints; everything else stays the model's original."""
    merged = copy.deepcopy(payload)
    wanted = {(e["dimension"], e["index"]) for e in errors}
    fixes = fixes_payload.get("fixes") if isinstance(fixes_payload, dict) else None
    for fix in fixes if isinstance(fixes, list) else []:
        key = (fix.get("dimension"), fix.get("index"))
        if key not in wanted:
            continue
        try:
            cp = merged["items"][key[0]]["checkpoints"][key[1]]
        except (KeyError, IndexError, TypeError):
            continue
        for field in ("basis_refs", "evidence_refs"):
            refs = fix.get(field)
            if isinstance(refs, list) and all(isinstance(r, str) for r in refs):
                cp[field] = refs
        # Drop the old text so the program refills it from the repaired refs.
        cp.pop("basis", None)
        cp.pop("evidence", None)
        cp["reference_repaired"] = True
    return merged
