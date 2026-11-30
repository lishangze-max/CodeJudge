"""Schema v6: source-bound evidence and critical checkpoints."""
from agentx_intent_judge.intent import ITEMS, STATUSES, summarize as legacy_summary
from agentx_intent_judge.execution import execution_summary
import copy
import re


class ReferenceProblem(ValueError):
    """Source-reference problem in one checkpoint. Only this kind may be isolated locally."""


def source_catalog(packet):
    if packet.get("intent_view_version") == "1":
        return copy.deepcopy(packet["source_catalog"])
    catalog = {}
    def add(key, role, text, source):
        if isinstance(text, str) and text:
            catalog[key] = {"role": role, "text": text, "source": source}
    turns = packet.get("user_turns") or [{"text": packet.get("utterance", "")}]
    for i, turn in enumerate(turns, 1):
        add(f"user_{i}", "user", turn.get("text"), "user_turn" if packet.get("user_turns") else "summary_user")
    # Only explicitly allowlisted context facts may define defaults.
    for i, directory in enumerate(packet.get("project_dirs", []), 1):
        add(f"context_{i}", "context", directory,
            "project_directory_inferred" if packet.get("project_dirs_source") else "project_directory")
    for i, ev in enumerate(packet.get("intent_evidence", []), 1):
        if ev.get("source") in ("assistant_statement", "tool_arguments"):
            add(f"agent_{i}", "agent", ev.get("text"), ev["source"])
    if not packet.get("intent_evidence"):
        st = packet.get("structural", {})
        add("summary_plan", "agent", st.get("plan_title"), "summary_plan")
        for field in ("assistant_type_statements", "last_assistant_texts", "paths_looking_like_udbx_output"):
            for i, text in enumerate(st.get(field, []), 1):
                add(f"summary_{field}_{i}", "agent", text, "summary_" + field)
    return catalog

def validate_checkpoint(cp, catalog):
    if not isinstance(cp, dict) or cp.get("status") not in STATUSES:
        raise ValueError("非法检查点状态")
    for field in ("requirement", "basis", "reason", "critical_reason"):
        if not isinstance(cp.get(field), str) or not cp[field].strip():
            raise ValueError(f"缺少检查点字段 {field}")
    if type(cp.get("critical")) is not bool:
        raise ValueError("critical 必须为布尔值")
    evidence = cp.get("evidence")
    if not isinstance(evidence, list) or any(not isinstance(x, str) or not x.strip() for x in evidence):
        raise ValueError("evidence 必须为原文数组")
    if cp["status"] in ("正确", "错误") and not evidence:
        raise ReferenceProblem("evidence_refs 正确/错误必须有 Agent 证据")
    for ref_field, quotes, roles in (("basis_refs", [cp["basis"]], {"user","context"}),
                                     ("evidence_refs", evidence, {"agent"})):
        refs = cp.get(ref_field)
        if not isinstance(refs, list) or any(not isinstance(x,str) for x in refs) or (quotes and not refs):
            raise ReferenceProblem(f"{ref_field} 必须引用来源记录")
        if any(ref not in catalog or catalog[ref]["role"] not in roles for ref in refs):
            raise ReferenceProblem(f"{ref_field} 引用不存在或来源角色不允许")
        if any(not any(quote in catalog[ref]["text"] for ref in refs) for quote in quotes):
            raise ReferenceProblem(f"{ref_field} 原文不在所引用来源内")

def _ref_text(ref, catalog, roles):
    record = catalog.get(ref) if isinstance(ref, str) else None
    if record is None or record["role"] not in roles:
        return f"[无效引用:{ref}]"
    return record["text"]


def expand_compact(payload, packet):
    """Compact replies carry refs only; the program fills basis/evidence text from source_catalog.

    Idempotent: a checkpoint that already has basis/evidence text (old-style reply) is left alone.
    Invalid refs are filled with a visible placeholder so validation rejects them as reference problems.
    """
    out = copy.deepcopy(payload)
    items = out.get("items") if isinstance(out, dict) else None
    if not isinstance(items, dict):
        return out
    catalog = source_catalog(packet)
    for item in items.values():
        cps = item.get("checkpoints") if isinstance(item, dict) else None
        if not isinstance(cps, list):
            continue
        for cp in cps:
            if not isinstance(cp, dict):
                continue
            if "basis" not in cp:
                refs = cp.get("basis_refs")
                first = refs[0] if isinstance(refs, list) and refs else None
                cp["basis"] = _ref_text(first, catalog, {"user", "context"}) if first is not None else "[未提供引用]"
                cp["text_filled_by_program"] = True
            if "evidence" not in cp:
                refs = cp.get("evidence_refs")
                texts = []
                for ref in refs if isinstance(refs, list) else []:
                    text = _ref_text(ref, catalog, {"agent"})
                    if text not in texts:
                        texts.append(text)
                cp["evidence"] = texts
                cp["text_filled_by_program"] = True
    return out


def summarize(checkpoints):
    result = legacy_summary(checkpoints)
    critical_fail = any(c["critical"] and c["status"] == "错误" for c in checkpoints)
    critical_unknown = any(c["critical"] and c["status"] == "证据不足" for c in checkpoints)
    counts = result["counts"]
    if critical_fail:
        verdict = "不通过"
    elif critical_unknown:
        verdict = "无法判定"
    elif counts.get("错误"):
        verdict = "部分通过"
    elif counts.get("证据不足"):
        verdict = "通过（含未判定项）" if counts.get("正确") else "无法判定"
    else:
        verdict = "通过" if counts.get("正确") else "不适用"
    result["verdict_code"] = {"不通过":"INTENT_FAIL_CRITICAL", "无法判定":"INTENT_UNDETERMINED",
                              "部分通过":"INTENT_PARTIAL_NONCRITICAL", "通过（含未判定项）":"INTENT_PASS_WITH_UNKNOWN",
                              "通过":"INTENT_PASS", "不适用":"INTENT_NOT_APPLICABLE"}[verdict]
    result["verdict"] = verdict
    return result

def overall_verdict(checks, score_block):
    """Overall verdict: critical problems first, then the score bands (provisional, uncalibrated).

    critical 错误 -> 不通过; critical 证据不足 -> 无法判定; nothing judged -> 无法判定 / 不适用;
    otherwise the score decides: >= pass -> 通过, >= partial -> 部分通过, below -> 不通过.
    """
    result = summarize(checks)  # counts and the rule-based fields, kept for diagnostics
    counts = result["counts"]
    bands = score_block["bands"]
    critical_fail = any(c["critical"] and c["status"] == "错误" for c in checks)
    critical_unknown = any(c["critical"] and c["status"] == "证据不足" for c in checks)
    score = score_block["score"]
    if critical_fail:
        verdict, code, why = "不通过", "INTENT_FAIL_CRITICAL", "有关键检查点错误，不看分数。"
    elif critical_unknown:
        verdict, code, why = "无法判定", "INTENT_UNDETERMINED", "有关键检查点证据不足，不看分数。"
    elif not counts.get("正确") and not counts.get("错误"):
        if counts.get("证据不足"):
            verdict, code, why = "无法判定", "INTENT_UNDETERMINED", "没有任何可判定的检查点。"
        else:
            verdict, code, why = "不适用", "INTENT_NOT_APPLICABLE", "没有适用的检查点。"
    elif score >= bands["pass"]:
        if counts.get("证据不足"):
            verdict, code = "通过（含未判定项）", "INTENT_PASS_WITH_UNKNOWN"
        else:
            verdict, code = "通过", "INTENT_PASS"
        why = f"无关键问题，意图识别分 {score} ≥ {bands['pass']}。"
    elif score >= bands["partial"]:
        verdict, code = "部分通过", "INTENT_PARTIAL_BAND"
        why = f"无关键问题，意图识别分 {score} 在 {bands['partial']}–{bands['pass']} 之间。"
    else:
        verdict, code = "不通过", "INTENT_FAIL_BAND"
        why = f"无关键问题，但意图识别分 {score} < {bands['partial']}。"
    banded = code in ("INTENT_PASS", "INTENT_PASS_WITH_UNKNOWN", "INTENT_PARTIAL_BAND", "INTENT_FAIL_BAND")
    if banded and not bands["calibrated"]:
        why += "分档阈值未经人工标注校准。"
    result.update(verdict=verdict, verdict_code=code, reason=why)
    return result


def parse_intent(payload, packet, rubric):
    if not packet:
        raise ValueError("v6 必须提供 --packet，以便按来源校验证据")
    payload = expand_compact(payload, packet)
    raw = payload.get("items")
    if not isinstance(raw, dict) or set(raw) != set(ITEMS):
        raise ValueError("v6 必须包含四项意图维度")
    catalog = source_catalog(packet)
    items, checks = {}, []
    output_rule_seen = False
    for name in ITEMS:
        cps = raw[name].get("checkpoints") if isinstance(raw[name], dict) else None
        if not isinstance(cps, list) or not cps:
            raise ValueError("每项必须有检查点")
        effective = []
        for cp in cps:
            validate_checkpoint(cp, catalog)
            checked = apply_policy(name, cp, packet)
            if name == "澄清决策" and apply_output_location_policy(checked, packet):
                output_rule_seen = True
            checked["quote_quality"] = quote_quality(cp, catalog)
            effective.append(checked)
        if name == "澄清决策" and not output_rule_seen:
            # The model listed no output-path checkpoint: apply the standard anyway, from facts only.
            generated = output_rule_checkpoint(packet, catalog)
            if generated is not None:
                generated = apply_policy(name, generated, packet)
                generated["quote_quality"] = quote_quality(generated, catalog)
                effective.append(generated)
        if name == "澄清决策":
            # Parameters the spec says must be asked about: program-made, the model cannot remove them.
            from agentx_intent_judge.required_slots import slot_checkpoints
            for generated in slot_checkpoints(packet, catalog):
                generated = apply_policy(name, generated, packet)
                generated["quote_quality"] = quote_quality(generated, catalog)
                effective.append(generated)
        cps = effective
        items[name] = {**summarize(cps), "checkpoints": cps, "reason": "按关键性和检查点判定"}
        checks.extend(cps)
    bound_before = {ref for c in checks for ref in c.get("parameter_refs", [])}
    missing = sorted(set(packet.get("declared_parameters", {})) - bound_before)
    for ref in missing:
        parameter = packet["declared_parameters"][ref]
        dimension = "对象绑定" if parameter["kind"] == "path" else "约束理解"
        cp = {"requirement":"未覆盖用户参数："+str(parameter["user_value"]),
              "basis":catalog[parameter["source_ref"]]["text"],"basis_refs":[parameter["source_ref"]],
              "parameter_refs":[ref],"evidence":[],"evidence_refs":[],
              "critical":parameter["kind"] in ("path","distance"),"critical_reason":"程序参数覆盖兜底",
              "status":"证据不足","reason":"模型未提供绑定检查点，不能推断已理解","generated_by_program":True}
        cp=apply_policy(dimension,cp,packet)
        cp["quote_quality"]=quote_quality(cp,catalog)
        items[dimension]["checkpoints"].append(cp)
        checks.append(cp)
    for item in items.values():
        item.update(summarize(item["checkpoints"]))
    from agentx_intent_judge.intent_score import intent_score
    score_block = intent_score(items)
    overall = overall_verdict(checks, score_block)
    overall.update(score=score_block["score"], method="critical_gate_score_bands", scoring_version="4.6")
    diagnostics = {
        "noncritical_error_count": sum(not c["critical"] and c["status"] == "错误" for c in checks),
        "critical_promoted_count": sum(c["critical"] and not c["model_critical"] for c in checks),
        "task_downgrade_attempt_count": sum(not c["model_critical"] for c in items["任务目标"]["checkpoints"]),
        "task_error_downgrade_attempt_count": sum(not c["model_critical"] and c["status"] == "错误" for c in items["任务目标"]["checkpoints"]),
        "weak_quote_count": sum(len(c["quote_quality"]["weak_quotes"]) for c in checks),
        "status_overridden_by_policy": sum(bool(c.get("status_policy_reason")) for c in checks),
        "isolated_checkpoint_count": sum(bool(c.get("validation_recovery")) for c in checks),
        "isolated_original_errors": sum(c.get("original_status") == "错误" for c in checks),
    }
    bound = {ref for c in checks for ref in c.get("parameter_refs", [])}
    diagnostics["unbound_declared_parameters"] = missing
    from agentx_intent_judge.required_slots import slot_facts
    slots = slot_facts(packet)
    diagnostics["required_slot_errors"] = sum(f["status"] == "错误" for f in slots["facts"])
    diagnostics["required_slot_unknown"] = sum(f["status"] == "证据不足" for f in slots["facts"])
    notes = [f"必问参数 {f['rule']}（规范 {f['spec']}）：{f['reason']}" for f in slots["facts"]
             if f["status"] in ("错误", "证据不足")]
    return {"diagnostics": diagnostics, "view_audit": packet.get("view_audit"), "required_slots": slots,
            "意图识别分": score_block,
            "schema_version":"6","judge_kind":"saved_reply","is_model_score":False,
            "is_product_accuracy":False,"label_zh":"按来源验证的意图评判；检查点由模型生成，仍需抽查遗漏与关键性。",
            "session_id":packet.get("session_id"),"model_recorded":packet.get("model"),
            "items":items,"意图层总评":overall,"counts_as_complete_sample":None,
            "completeness":{"status":packet.get("completeness","unknown")},
            "execution_observation":execution_summary(packet),
            "rubric":{"missing_udbx_output_path":rubric},
            "source_validation":{"status":"validated","catalog":catalog},
            "执行层问题":payload.get("执行层问题",[]),"技能选择杂质":payload.get("技能选择杂质",[]),
            "需抽查点":payload.get("需抽查点",[])+["用户声明参数未覆盖，已补证据不足："+ref for ref in missing]+notes}


OUTPUT_WORDS = ("输出", "路径", "udbx", "UDBX", "保存", "成果", "数据源", "产物", "工作目录", "脚本")


def output_rule_verdict(packet):
    """The output-path standard, computed from facts only.

    Applies when the user gave no output path, the working directory is known and the Agent produced outputs:
    all outputs inside the working directory -> 正确; any outside -> 错误. Returns (status, reason) or None.
    If the Agent asked the user, the path may have come from the answer, so the 错误 direction is not applied.
    """
    from agentx_intent_judge.intent_view import output_location
    loc = output_location(packet)
    results = loc.get("agent_output_paths") or []
    written = loc.get("agent_written_files") or []
    if not loc.get("project_dirs") or not (results or written):
        return None
    source = f"（工作目录来源：{loc['project_dirs_source']}）" if loc.get("project_dirs_source") else ""
    dirs = "；".join(loc["project_dirs"])
    # Intermediate files must be in the working directory whatever the user said or was asked.
    outside_files = [o["path"] for o in written if not o["inside_project_dir"]]
    # Results: only when the user gave no path (otherwise parameter reuse decides), and not if the user was asked.
    result_rule_applies = not loc.get("user_gave_output_path")
    outside_results = [o["path"] for o in results if not o["inside_project_dir"]] if result_rule_applies else []
    if outside_results and loc.get("agent_asked_user"):
        outside_results = []
    if outside_results or outside_files:
        parts = []
        if outside_results:
            parts.append("成果不在工作目录内：" + "；".join(outside_results))
        if outside_files:
            parts.append("中间产物不在工作目录内：" + "；".join(outside_files))
        return "错误", "；".join(parts) + " ⊄ " + dirs + source
    if not result_rule_applies and not written:
        return None
    inside = [o["path"] for o in [*results, *written]]
    return "正确", "成果和中间产物都在工作目录内（" + str(len(inside)) + " 个路径）⊂ " + dirs + source


def apply_output_location_policy(cp, packet):
    """Override an output-path clarification checkpoint with the working-directory standard.

    Keeps the model's own verdict (`model_status`) and the reason. An override to 错误 is critical.
    Returns True when the checkpoint is an output-path checkpoint the rule applies to.
    """
    verdict = output_rule_verdict(packet)
    if verdict is None or not any(w in cp.get("requirement", "") for w in OUTPUT_WORDS):
        return False
    status, reason = verdict
    if cp.get("status") == "不适用":
        return False
    if cp.get("status") != status:
        cp["model_status"] = cp["status"]
        cp["status"] = status
        cp["status_policy_reason"] = reason
        if status == "错误":
            cp["critical"] = True
    return True


def output_rule_checkpoint(packet, catalog):
    """A program-made checkpoint, used when the model listed no output-path checkpoint at all."""
    verdict = output_rule_verdict(packet)
    if verdict is None:
        return None
    from agentx_intent_judge.intent_view import output_location, _norm
    status, reason = verdict
    loc = output_location(packet)
    paths = [o["path"] for o in [*loc["agent_output_paths"], *loc["agent_written_files"]]]
    users = [k for k, v in catalog.items() if v["role"] == "user"]
    if not users:
        return None
    evidence_refs = [k for k, v in catalog.items()
                     if v["role"] == "agent" and any(_norm(p) in _norm(v["text"]) for p in paths)][:3]
    return {
        "requirement": "成果和中间产物应写在工作目录内",
        "basis": catalog[users[0]]["text"], "basis_refs": users[:1],
        "evidence": [catalog[k]["text"] for k in evidence_refs], "evidence_refs": evidence_refs,
        "parameter_refs": [], "status": status, "reason": reason,
        "critical": status == "错误", "critical_reason": "输出路径标准（程序规则）",
        "generated_by_program": True, "status_policy_reason": reason, "model_status": None,
    }


def apply_policy(dimension, checkpoint, packet):
    cp=copy.deepcopy(checkpoint)
    cp["model_critical"]=cp["critical"]
    reasons=[]
    if dimension == "任务目标":
        reasons.append("任务目标强制关键")
    refs=cp.get("parameter_refs",[])
    if not isinstance(refs,list) or any(not isinstance(r,str) for r in refs):
        raise ValueError("parameter_refs 必须为参数ID数组")
    parameters=packet.get("declared_parameters",{})
    refs=list(refs)
    if dimension in ("对象绑定","约束理解") and not cp.get("validation_recovery"):
        for ref,p in parameters.items():
            kinds = ("path",) if dimension == "对象绑定" else ("distance",)
            if p["kind"] in kinds and p["source_ref"] in cp["basis_refs"] and p["user_value"] in cp.get("basis",""):
                if ref not in refs: refs.append(ref)
    cp["parameter_refs"]=refs
    for ref in refs:
        if ref not in parameters or parameters[ref]["source_ref"] not in cp["basis_refs"]:
            raise ValueError("parameter_refs 必须绑定到 basis_refs 对应的用户声明参数")
        if dimension not in ("对象绑定","约束理解"):
            raise ValueError("parameter_refs 只能用于对象绑定或约束理解")
        if parameters[ref]["kind"] in ("path","distance"):
            reasons.append(f"用户显式{parameters[ref]['kind']}参数强制关键:{ref}")
    if reasons:
        cp["critical"]=True
    cp["critical_policy_reasons"]=reasons
    return cp

def quote_quality(cp, catalog):
    weak=[]
    for field,refs in (("basis",cp["basis_refs"]),("evidence",cp["evidence_refs"])):
        quotes=[cp[field]] if field=="basis" else cp[field]
        for q in quotes:
            # Short complete records remain legitimate. Length alone cannot prove meaning.
            full=any(q.strip()==catalog[r]["text"].strip() for r in refs)
            if not full and (len(q.strip())<6 or re.fullmatch(r"[\d\s.,]+",q)):
                weak.append({"field":field,"quote":q,"reason":"过短或仅数值，需核对角色与语义"})
    kinds=[catalog[r].get("evidence_kind",catalog[r]["source"]) for r in cp["evidence_refs"]]
    return {"weak_quotes":weak,"evidence_kinds":kinds,
            "contains_restatement":any(catalog[r].get("contains_user_restatement",False) for r in cp["evidence_refs"])}
