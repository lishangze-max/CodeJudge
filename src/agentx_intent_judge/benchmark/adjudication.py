"""Fixed-rubric judgment. Only validated observations reach score_case."""
import json
import re
from pathlib import Path

from ..intent_v6 import (RESULT_FAILURE_RE, RESULT_SOURCES, _requirement_mentions_parameter,
                         parameter_dimension)
from ..safety import redact_secrets
from .gold import parse_json, require
from .performance import TASK_PROMPT, TASK_PROMPT_V1
from .scoring_v51 import UNKNOWN, score_case

PROMPT = Path(__file__).with_name("judge-prompt-gold.txt")
PARAM_DIMS = {"D2": "对象绑定", "D3": "约束理解"}


def _normalize(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _check_view(case, view):
    catalog = view.get("source_catalog")
    require(isinstance(catalog, dict) and catalog, "缺少来源目录")
    for ref, record in catalog.items():
        require(isinstance(record, dict) and record.get("role") in ("agent", "user", "context")
                and isinstance(record.get("text"), str) and isinstance(record.get("source"), str),
                f"来源记录无效 {ref}")
    users = [r["text"] for r in catalog.values() if r["role"] == "user"]
    require(len(users) == 1 and _normalize(users[0]) == _normalize(case["command"]),
            "会话须包含且仅包含本题的冻结用户命令，请核对用例、轮次及数据路径")
    require(isinstance(view.get("declared_parameters", {}), dict), "参数表无效")
    return catalog


def build_messages(case, view, *, metrics_version=2):
    catalog = _check_view(case, view)
    checks = [{k: cp[k] for k in ("checkpoint_id", "dimension", "requirement", "boundary")}
              for cp in case["checkpoints"] if "na_reason" not in cp]
    packet = {
        "case_id": case["case_id"], "checkpoints": checks,
        "source_catalog": catalog, "declared_parameters": view.get("declared_parameters", {}),
        "failure_result_refs": (view.get("execution_observation") or {}).get("failure_result_refs", []),
        "truncated": (view.get("view_audit") or {}).get("truncated", False),
    }
    require(type(metrics_version) is int and metrics_version in (0, 1, 2), "未知任务判定版本")
    prompt = PROMPT.read_text(encoding="utf-8") + ("", TASK_PROMPT_V1, TASK_PROMPT)[metrics_version]
    return [{"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(redact_secrets(packet), ensure_ascii=False,
                                                    separators=(",", ":"))}]


def parse_reply(text):
    fenced = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", text, re.S)
    return parse_json(fenced.group(1) if fenced else text)


def _check_refs(row, cp, view):
    """Return a reason when a claim cannot be verified against the exact cited record."""
    catalog = view["source_catalog"]
    evidence = row.get("evidence", [])
    if not isinstance(evidence, list) or (not evidence and row["status"] != "U"):
        return "缺少智能体证据"
    for citation in evidence:
        if not isinstance(citation, dict) or set(citation) != {"ref", "quote"}:
            return "引文结构错误"
        ref, quote = citation["ref"], citation["quote"]
        record = catalog.get(ref) if isinstance(ref, str) else None
        if not record or record["role"] != "agent":
            return "引用不存在或来源不是智能体"
        if record["source"] not in {"assistant_statement", "tool_arguments", "tool_parameters_projected",
                                    "geoai_tool_call", *RESULT_SOURCES}:
            return "不能用推断摘要代替原始记录"
        if not isinstance(quote, str) or not quote.strip() or quote not in record["text"]:
            return "引文无法在指定记录定位"
        if record["source"] == "tool_arguments" and record["text"].startswith("[无法结构化"):
            return "工具参数占位符不可用作证据"
    params = row.get("parameter_refs", [])
    if not isinstance(params, list):
        return "参数引用须为数组"
    for key in params:
        entry = view.get("declared_parameters", {}).get(key) if isinstance(key, str) else None
        if not isinstance(entry, dict) or not entry.get("kind") or not isinstance(entry.get("source_ref"), str):
            return "不存在此声明参数"
        source = catalog.get(entry.get("source_ref"), {})
        if source.get("role") not in ("user", "context") or (
                source.get("role") == "context" and source.get("source") != "clarification_answer"):
            return "参数来源不是用户声明或澄清回答"
        if parameter_dimension(entry) != PARAM_DIMS.get(cp["dimension"]):
            return "参数与冻结维度不符"
        if not _matches(cp, entry):
            return "声明参数与本检查点无对应关系"


def _matches(cp, entry):
    if entry.get("kind") == "target_name":
        name = str(entry.get("user_value") or "").replace("\\", "/").split("/")[-1]
        stem = Path(name).stem
        return bool(stem and stem.casefold() in cp["requirement"].casefold())
    return _requirement_mentions_parameter(cp["requirement"], entry)


def _validate_row(row, cp, view, command):
    key = cp["checkpoint_id"]
    require(set(row) <= {"checkpoint_id", "status", "reason", "evidence", "parameter_refs",
                         "unknown_reason"}, f"禁止改写金标准或增加字段 {key}")
    status = row.get("status")
    require(status in ("C", "E", "U") and isinstance(row.get("reason"), str)
            and row["reason"].strip(), f"判定状态或理由无效 {key}")
    code = row.get("unknown_reason")
    require((status == "U" and isinstance(code, str) and code in UNKNOWN)
            or (status != "U" and code is None), f"缺证原因错误 {key}")
    bad = _check_refs(row, cp, view)
    if bad:
        return dict(checkpoint_id=key, status="U", reason=bad, unknown_reason="U06",
                    validation_recovery=True, evidence_refs=[], parameter_refs=[])
    citations = row.get("evidence", [])
    refs = [c["ref"] for c in citations]
    params = row.get("parameter_refs", [])
    checked = dict(checkpoint_id=key, status=status, reason=row["reason"], evidence_refs=refs,
                   parameter_refs=params, unknown_reason=code)
    if status == "U":
        return checked
    catalog = view["source_catalog"]
    failures = (view.get("execution_observation") or {}).get("failure_result_refs", [])
    if all(catalog[r]["source"] in RESULT_SOURCES and (
            r in failures or catalog[r].get("failed") or RESULT_FAILURE_RE.search(catalog[r]["text"]))
           for r in refs):
        checked.update(status="U", unknown_reason="U04", reason="仅引用了失败的工具返回")
    elif status == "C" and any(
        isinstance(p, dict) and p.get("follow_through_status") == "changed" and p.get("kind")
        and parameter_dimension(p) == PARAM_DIMS.get(cp["dimension"]) and _matches(cp, p)
        for p in view.get("declared_parameters", {}).values()
    ):
        checked.update(status="U", unknown_reason="U05", reason="声明参数与实际调用冲突，需核实等价性")
    elif all(_normalize(catalog[r]["text"]) == _normalize(command) for r in refs):
        checked.update(status="U", unknown_reason="U01", reason="仅复述用户命令")
    return checked


def _outcome(payload, view, metrics_version):
    failure = view.get("product_metrics", {}).get("system_failure")
    if failure:
        return dict(status="system_failure", source="session", reason=failure)
    unknown = dict(status="unknown", source="judge", reason="未返回任务判定")
    if metrics_version == 2:
        completed = payload.get("task_completed")
        if type(completed) is not bool:
            return dict(unknown, reason="裁判未返回布尔型 task_completed")
        reason = payload.get("task_completed_reason")
        return dict(status="success" if completed else "failed", source="judge",
                    reason="" if completed else (reason.strip() if isinstance(reason, str) else "")
                    or "裁判判定未完成，未提供原因")
    decision = payload.get("task_outcome")
    if not isinstance(decision, dict):
        return unknown
    status, reason = decision.get("status"), decision.get("reason")
    if status not in ("success", "failed", "unknown") or not isinstance(reason, str) or not reason.strip():
        return dict(unknown, reason="任务判定字段无效")
    if status == "unknown":
        return dict(unknown, reason=reason)
    evidence = decision.get("evidence")
    bad = _check_refs(dict(status="C", evidence=evidence), {}, view)
    if bad:
        return dict(unknown, reason=bad)
    if status == "success":
        failures = (view.get("execution_observation") or {}).get("failure_result_refs", [])
        catalog = view["source_catalog"]
        if not any(catalog[c["ref"]]["source"] in RESULT_SOURCES and c["ref"] not in failures
                   and not catalog[c["ref"]].get("failed")
                   and not RESULT_FAILURE_RE.search(catalog[c["ref"]]["text"]) for c in evidence):
            return dict(unknown, reason="没有可靠的完成回执")
    return dict(status=status, source="judge", reason=reason, evidence=evidence)


def adjudicate(case, view, reply, config, *, metrics_version=2):
    _check_view(case, view)
    payload = parse_reply(reply)
    optional = {"task_completed", "task_completed_reason"} if metrics_version == 2 else {"task_outcome"}
    require(isinstance(payload, dict) and set(payload) - optional == {"schema_version", "case_id", "ratings"}
            and payload["schema_version"] == "7" and payload["case_id"] == case["case_id"]
            and isinstance(payload["ratings"], list), "裁判回复 schema、用例编号或判定列表不符")
    expected = {cp["checkpoint_id"]: cp for cp in case["checkpoints"] if "na_reason" not in cp}
    seen = set()
    ratings = []
    for row in payload["ratings"]:
        key = row.get("checkpoint_id") if isinstance(row, dict) else None
        require(isinstance(key, str) and key in expected and key not in seen, f"重复或未知检查点 {key}")
        seen.add(key)
        ratings.append(_validate_row(row, expected[key], view, case["command"]))
    result = score_case(case, ratings, config)
    result["task_outcome"] = _outcome(payload, view, metrics_version)
    # Keep verified quotations beside the decision. Untrusted citations remain
    # available only in the original reply and never appear as verified evidence.
    raw_by_id = {row["checkpoint_id"]: row for row in payload["ratings"]}
    for row in result["checkpoints"]:
        raw = raw_by_id.get(row["checkpoint_id"], {})
        row["evidence"] = [] if row.get("validation_recovery") else raw.get("evidence", [])
        row["model_status"] = raw.get("status")
    result["source_validation"] = {
        "missing": sorted(expected.keys() - seen),
        "isolated": [r["checkpoint_id"] for r in ratings if r.get("validation_recovery")],
        "adjusted": [r["checkpoint_id"] for r, raw in zip(ratings, payload["ratings"])
                     if r["status"] != raw["status"]],
    }
    return result
