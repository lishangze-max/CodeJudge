"""Schema v6: source-bound evidence and critical checkpoints."""
from agentx_intent_judge.intent import ITEMS, STATUSES, summarize as legacy_summary
from agentx_intent_judge.execution import delivery_usability, execution_quality, execution_summary
import copy
import re
from agentx_intent_judge.dimensions import dimension_label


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
    for i, answer in enumerate(packet.get("user_clarification_answers", []), 1):
        add(f"context_answer_{i}", "context", answer, "clarification_answer")
    for i, ev in enumerate(packet.get("intent_evidence", []), 1):
        if ev.get("source") in ("assistant_statement", "tool_arguments"):
            add(f"agent_{i}", "agent", ev.get("text"), ev["source"])
            if ev.get("expert") and f"agent_{i}" in catalog:
                catalog[f"agent_{i}"]["expert"] = ev["expert"]
    for i, tr in enumerate(packet.get("tool_results", []), 1):
        rkey = tr.get("id") or f"result_{i}"
        add(rkey, "agent", tr.get("text"), "tool_result")
        if rkey in catalog:
            if tr.get("expert"):
                catalog[rkey]["expert"] = tr["expert"]
            if tr.get("tool"):
                catalog[rkey]["tool"] = tr["tool"]
            if tr.get("failed"):
                catalog[rkey]["failed"] = True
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
    active = [c for c in checkpoints if not c.get("validation_recovery")]
    result = legacy_summary(active)
    result.pop("verdict", None)
    result.pop("verdict_code", None)
    result["critical_error_count"] = sum(bool(c.get("critical")) and c.get("status") == "错误" for c in active)
    result["critical_unknown_count"] = sum(bool(c.get("critical")) and c.get("status") == "证据不足" for c in active)
    result["isolated_count"] = len(checkpoints) - len(active)
    return result


def _cp_brief(cp):
    req = str(cp.get("requirement") or "").strip()
    reason = str(cp.get("reason") or "").strip()
    if req and reason and reason not in req:
        return f"「{req}」（{reason}）"
    return f"「{req or reason or '未命名检查点'}」"


def dimension_opinion(checkpoints, dim_score):
    counts = {"正确": 0, "错误": 0, "证据不足": 0, "不适用": 0}
    crit_err, crit_unk, noncrit_err, noncrit_unk, isolated = [], [], [], [], []
    for c in checkpoints:
        if c.get("validation_recovery"):
            isolated.append(c)
            continue
        st = c.get("status")
        counts[st] = counts.get(st, 0) + 1
        if st == "错误":
            (crit_err if c.get("critical") else noncrit_err).append(c)
        elif st == "证据不足":
            (crit_unk if c.get("critical") else noncrit_unk).append(c)
    if counts["正确"] + counts["错误"] + counts["证据不足"] == 0:
        if isolated:
            return f"本维度 {len(isolated)} 项检查点因评判引用异常未计入分数，请人工复核。"
        return "本维度无适用检查点。"
    parts = []
    if dim_score is not None:
        parts.append(f"得分 {dim_score} 分")
    if crit_err:
        parts.append(f"存在 {len(crit_err)} 项关键错误：" + "、".join(_cp_brief(c) for c in crit_err))
    if crit_unk:
        parts.append(f"存在 {len(crit_unk)} 项关键项证据不足：" + "、".join(_cp_brief(c) for c in crit_unk))
    if noncrit_err:
        parts.append(f"存在 {len(noncrit_err)} 项非关键错误：" + "、".join(_cp_brief(c) for c in noncrit_err))
    if noncrit_unk:
        parts.append(f"存在 {len(noncrit_unk)} 项非关键项证据不足：" + "、".join(_cp_brief(c) for c in noncrit_unk))
    if not (crit_err or crit_unk or noncrit_err or noncrit_unk):
        parts.append(f"全部 {counts['正确']} 项适用检查点均正确")
    if isolated:
        parts.append(f"另有 {len(isolated)} 项因评判引用异常已隔离（不扣分，需人工复核）")
    return "；".join(parts) + "。"


def overall_opinion(checks, score_block, exec_quality=None):
    """Final score and evaluation opinion without pass/fail verdicts or score bands."""
    result = summarize(checks)
    counts = result["counts"]
    score = score_block.get("score")
    raw_score = score_block.get("raw_score")
    verified_score = score_block.get("verified_score")
    gate = score_block.get("gate")
    dims = score_block.get("dimensions") or {}

    isolated = [c for c in checks if c.get("validation_recovery")]
    active = [c for c in checks if not c.get("validation_recovery")]
    crit_err = [c for c in active if c.get("critical") and c.get("status") == "错误"]
    crit_unk = [c for c in active if c.get("critical") and c.get("status") == "证据不足"]
    noncrit_err = [c for c in active if not c.get("critical") and c.get("status") == "错误"]
    noncrit_unk = [c for c in active if not c.get("critical") and c.get("status") == "证据不足"]

    parts = []
    if score is None:
        if isolated:
            parts.append(f"本案例 {len(isolated)} 项检查点因评判引用异常被隔离，无有效计分项，请人工复核。")
        else:
            parts.append("本案例无适用计分检查点，未生成最终分数。")
    else:
        dim_brief = "、".join(
            f"{dimension_label(n)} {d['score'] if d['score'] is not None else '不适用'}"
            for n, d in dims.items()
        )
        if gate == "critical_error_cap":
            parts.append(f"最终意图识别分 {score} 分（触发关键错误封顶，原始加权分 {raw_score} 分；{dim_brief}）。")
        else:
            parts.append(f"最终意图识别分 {score} 分（{dim_brief}）。")
        if score_block.get("unknown_count"):
            coverage = score_block["dimension_weighted_coverage"]
            value = score_block["verified_final_score"]
            text = f"{value} 分" if value is not None else "无可判定项"
            parts.append(f"按已核实项计分为 {text}，四维证据覆盖率 {coverage:.1%}。保守分对未知项计零，不能据此推定误解。")
        if score_block.get("deduplicated_error_count"):
            parts.append(f"封顶按 {score_block['critical_cause_count']} 个独立原因计算，"
                         f"合并了 {score_block['deduplicated_error_count']} 个重复惩罚。")

    if crit_err:
        parts.append(f"关键错误 {len(crit_err)} 项：" + "；".join(_cp_brief(c) for c in crit_err) + "。")
    if crit_unk:
        parts.append(f"关键证据不足 {len(crit_unk)} 项：" + "；".join(_cp_brief(c) for c in crit_unk) + "。")
    if noncrit_err:
        parts.append(f"非关键错误 {len(noncrit_err)} 项：" + "；".join(_cp_brief(c) for c in noncrit_err) + "。")
    if noncrit_unk:
        parts.append(f"非关键证据不足 {len(noncrit_unk)} 项：" + "；".join(_cp_brief(c) for c in noncrit_unk) + "。")
    if isolated:
        parts.append(f"评判引用异常隔离 {len(isolated)} 项（未计入扣分，请人工复核）。")
    if score is not None and not (crit_err or crit_unk or noncrit_err or noncrit_unk or isolated):
        parts.append(f"各适用维度共 {counts.get('正确', 0)} 项检查点全部正确，未发现意图理解偏差。")

    if isinstance(exec_quality, dict) and exec_quality.get("code") == "EXEC_ANOMALY" and exec_quality.get("flags"):
        parts.append("执行层异常提示（不计入意图分）：" + "；".join(exec_quality["flags"]) + "。")

    opinion = "".join(parts)
    result.update(
        score=score,
        raw_score=raw_score,
        verified_score=verified_score,
        gate=gate,
        opinion=opinion,
        reason=opinion,
        critical_errors=[str(c.get("requirement") or "") for c in crit_err],
        critical_unknowns=[str(c.get("requirement") or "") for c in crit_unk],
        noncritical_error_count=len(noncrit_err),
        method="weighted_score_opinion",
        scoring_version="4.10",
        verified_final_score=score_block.get("verified_final_score"),
        critical_cause_count=score_block.get("critical_cause_count"),
        unknown_count=score_block.get("unknown_count", 0),
        evidence_state=score_block.get("evidence_state"),
        dimension_weighted_coverage=score_block.get("dimension_weighted_coverage"),
    )
    return result


overall_verdict = overall_opinion


def _check_intent_evidence(cp, catalog, failure_refs):
    """A failed result alone proves neither a misunderstanding nor correct understanding."""
    refs = cp["evidence_refs"]
    if cp.get("execution_only") is not None and type(cp["execution_only"]) is not bool:
        raise ValueError("execution_only 必须为布尔值")
    only_failed = bool(refs) and all(
        catalog[r].get("source") in RESULT_SOURCES and (
            r in failure_refs or catalog[r].get("failed") or RESULT_FAILURE_RE.search(catalog[r]["text"])
        ) for r in refs
    )
    if cp["status"] in ("正确", "错误", "证据不足") and (only_failed or cp.get("execution_only")):
        cp["execution_evidence_only"] = True
        if cp["status"] == "证据不足":
            return
        cp["model_status"] = cp["status"]
        cp["model_reason"] = cp["reason"]
        cp["status"] = "证据不足"
        cp["reason"] = cp["status_policy_reason"] = "仅有执行异常证据，无法判断是否理解需求"


def parse_intent(payload, packet, rubric):
    if not packet:
        raise ValueError("v6 必须提供 --packet，以便按来源校验证据")
    payload = expand_compact(payload, packet)
    raw = payload.get("items")
    if not isinstance(raw, dict) or set(raw) != set(ITEMS):
        raise ValueError("v6 必须包含四项意图维度")
    catalog = source_catalog(packet)
    failure_refs = set((packet.get("execution_observation") or {}).get("failure_result_refs") or [])
    declared_params = packet.get("declared_parameters") or {}
    routed = {key: [] for key in ITEMS}
    execution_checks = []
    compliance_checks = []
    for name in ITEMS:
        cps = raw[name].get("checkpoints") if isinstance(raw[name], dict) else None
        if not isinstance(cps, list) or not cps:
            raise ValueError("每项必须有检查点")
        for cp in cps:
            validate_checkpoint(cp, catalog)
            if name == "澄清决策" or (name == "约束理解" and not cp.get("parameter_refs")):
                kind = compliance_kind(cp)
                if kind:
                    execution_checks.append(cp["requirement"])
                    if kind == "tool":
                        compliance_checks.append({key: cp[key] for key in
                                                  ("requirement", "status", "reason", "evidence_refs")})
                    continue
            owner = checkpoint_dimension(name, cp, packet)
            checked = apply_policy(owner, cp, packet)
            if owner != name:
                checked["original_dimension"] = name
            checked.pop("workdir_violation", None)
            checked.pop("execution_evidence_only", None)
            checked["quote_quality"] = quote_quality(checked, catalog, failure_refs, declared_params)
            if checked.get("cause_ref") is not None and checked["cause_ref"] not in checked["evidence_refs"]:
                checked["invalid_cause_ref"] = checked.pop("cause_ref")
            _check_intent_evidence(checked, catalog, failure_refs)
            routed[owner].append(checked)
    from agentx_intent_judge.required_slots import slot_checkpoints
    for generated in slot_checkpoints(packet, catalog):
        generated = apply_policy("澄清决策", generated, packet)
        generated["quote_quality"] = quote_quality(generated, catalog, failure_refs, declared_params)
        routed["澄清决策"].append(generated)
    items = {name: {"checkpoints": cps} for name, cps in routed.items()}
    checks = [cp for cps in routed.values() for cp in cps]
    multi_user_turns = sum(1 for v in catalog.values() if v.get("role") == "user") > 1
    superseded_re = re.compile(r"修改|更正|改为|覆盖|取代|以最新|已变更为")
    bound_before = {
        ref for c in checks
        if c.get("status") != "不适用"
        or (multi_user_turns and superseded_re.search(str(c.get("reason") or "") + str(c.get("requirement") or "")))
        for ref in c.get("parameter_refs", [])
    }
    missing = sorted(set(packet.get("declared_parameters", {})) - bound_before)
    empty_dimensions = {name for name, item in items.items()
                        if all(c["status"] == "不适用" or c.get("validation_recovery")
                               for c in item["checkpoints"])}
    truly_unbound = []
    for ref in missing:
        parameter = packet["declared_parameters"][ref]
        dimension = parameter_dimension(parameter)
        kept = parameter.get("follow_through_status") == "kept"
        changed = parameter.get("follow_through_status") == "changed"
        used_value = parameter.get("follow_through_used_value")
        donor = next(
            (
                c for c in checks
                if not c.get("validation_recovery")
                and c.get("status") == "正确"
                and c.get("evidence_refs")
                and (_requirement_mentions_parameter(c.get("requirement", ""), parameter)
                     or (set(parameter.get("action_refs", [])) & set(c["evidence_refs"])
                         and _requirement_mentions_parameter(c.get("reason", ""), parameter)))
            ),
            None,
        )
        actions = [r for r in parameter.get("action_refs", []) if r in catalog
                   and catalog[r]["source"] in ("geoai_tool_call", "tool_arguments", "tool_parameters_projected")]
        if kept and actions and dimension in empty_dimensions and parameter["kind"] == "distance":
            cp = {"requirement": "按用户确认的距离执行：" + parameter["user_value"],
                  "basis": catalog[parameter["source_ref"]]["text"], "basis_refs": [parameter["source_ref"]],
                  "parameter_refs": [ref], "evidence": [catalog[r]["text"] for r in actions],
                  "evidence_refs": actions, "critical": True, "critical_reason": "用户显式距离",
                  "status": "正确", "reason": "业务调用的距离参数与用户声明一致，程序补核。",
                  "generated_by_program": True}
            cp = apply_policy(dimension, cp, packet)
            cp["quote_quality"] = quote_quality(cp, catalog, failure_refs, declared_params)
            items[dimension]["checkpoints"].append(cp)
            checks.append(cp)
            continue
        if kept and donor is not None:
            # Backfill parameter_ref onto the existing verified checkpoint without cloning a duplicate 3x item.
            donor_refs = donor.setdefault("parameter_refs", [])
            if ref not in donor_refs:
                donor_refs.append(ref)
            continue
        truly_unbound.append(ref)
        cp = {"requirement":"未覆盖用户参数："+str(parameter["user_value"]),
              "basis":catalog[parameter["source_ref"]]["text"],"basis_refs":[parameter["source_ref"]],
              "parameter_refs":[ref],"evidence":[],"evidence_refs":[],
              "critical":parameter["kind"] in ("path","distance"),"critical_reason":"程序参数覆盖兜底",
              "status":"证据不足",
              "reason":(f"模型未提供绑定检查点，不能推断已理解（工具参数中检测到不同值：{parameter['user_value']}→{used_value}，请人工核对）"
                        if changed else "模型未提供绑定检查点，不能推断已理解"),
              "generated_by_program":True}
        cp=apply_policy(dimension,cp,packet)
        cp["quote_quality"]=quote_quality(cp,catalog,failure_refs,declared_params)
        items[dimension]["checkpoints"].append(cp)
        checks.append(cp)
    missing = truly_unbound
    from agentx_intent_judge.intent_score import intent_score
    score_block = intent_score(items)
    for name, item in items.items():
        dim_score = score_block["dimensions"][name]["score"]
        dim_op = dimension_opinion(item["checkpoints"], dim_score)
        item.update(summarize(item["checkpoints"]), score=dim_score, opinion=dim_op, reason=dim_op)
    exec_obs = execution_summary(packet)
    exec_issues = list(payload.get("执行层问题") or [])
    for check in compliance_checks:
        if check["status"] == "错误":
            exec_issues.append({"code": "tool_compliance", "note": check["requirement"] + "，" + check["reason"],
                                "evidence": check["evidence_refs"], "corrected": False})
    workdir = workdir_observation(packet)
    if workdir["status"] == "错误" and not any(isinstance(i, dict) and i.get("code") == "workdir_violation" for i in exec_issues):
        exec_issues.append({"code": "workdir_violation", "note": workdir["reason"],
                            "evidence": workdir["paths"], "corrected": False})
    skill_impurities = payload.get("技能选择杂质", [])
    exec_qual = execution_quality(exec_obs, exec_issues, skill_impurities)
    exec_qual["workdir"] = workdir
    exec_qual["tool_compliance"] = compliance_checks
    overall = overall_opinion(checks, score_block, exec_qual)
    conflicts = sorted({ref for c in checks if c["status"] == "正确"
                        for ref in c.get("parameter_refs", [])
                        if declared_params[ref].get("action_refs")
                        and declared_params[ref].get("follow_through_status") == "changed"})
    pending = bool(missing or conflicts)
    if pending:
        score_block["comparison_exclusions"].append("待补判")
        score_block["comparison_score"] = None
        overall["opinion"] = "待补判：用户参数漏评或与业务调用冲突，当前分数仅供核查，不计入批次均分。" + overall["opinion"]
    diagnostics = {
        "execution_evidence_only_count": sum(bool(c.get("execution_evidence_only")) for c in checks),
        "critical_cause_count": score_block["critical_cause_count"],
        "deduplicated_error_count": score_block["deduplicated_error_count"],
        "noncritical_error_count": sum(not c["critical"] and c["status"] == "错误" for c in checks),
        "critical_promoted_count": sum(c["critical"] and not c["model_critical"] for c in checks),
        "task_downgrade_attempt_count": sum(not c["model_critical"] for c in items["任务目标"]["checkpoints"]),
        "task_error_downgrade_attempt_count": sum(not c["model_critical"] and c["status"] == "错误" for c in items["任务目标"]["checkpoints"]),
        "weak_quote_count": sum(len(c["quote_quality"]["weak_quotes"]) for c in checks),
        "failure_only_evidence_count": sum(bool(c["quote_quality"].get("failure_only_result_evidence")) for c in checks),
        "ungrounded_evidence_count": sum(bool(c["quote_quality"].get("ungrounded_parameter_evidence")) for c in checks),
        "status_overridden_by_policy": sum(bool(c.get("status_policy_reason")) for c in checks),
        "isolated_checkpoint_count": sum(bool(c.get("validation_recovery")) for c in checks),
        "isolated_original_errors": sum(c.get("original_status") == "错误" for c in checks),
    }
    diagnostics["execution_only_requirements"] = execution_checks
    diagnostics["unbound_declared_parameters"] = missing
    diagnostics["conflicting_action_parameters"] = conflicts
    from agentx_intent_judge.required_slots import slot_facts
    slots = slot_facts(packet)
    diagnostics["required_slot_errors"] = sum(f["status"] == "错误" for f in slots["facts"])
    diagnostics["required_slot_unknown"] = sum(f["status"] == "证据不足" for f in slots["facts"])
    notes = [f"必问参数 {f['rule']}（规范 {f['spec']}）：{f['reason']}" for f in slots["facts"]
             if f["status"] in ("错误", "证据不足")]
    if workdir["status"] == "证据不足":
        notes.append("执行层工作目录待核实：" + workdir["reason"])
    for c in checks:
        if "invalid_cause_ref" in c:
            notes.append(f"检查点「{c['requirement']}」归因引用未指向已校验证据，不按该引用合并。")
        if c.get("execution_evidence_only"):
            notes.append(f"检查点「{c['requirement']}」仅有执行异常证据，意图未决，请核实独立证据。")
        elif c["quote_quality"].get("failure_only_result_evidence"):
            refs_text = ", ".join(c["quote_quality"].get("failed_result_refs") or [])
            notes.append(f"失败证据引用警告：检查点「{c['requirement']}」判为正确，但引用的工具返回全部含失败标记（{refs_text}），建议抽查")
        if c["quote_quality"].get("ungrounded_parameter_evidence"):
            notes.append(f"紧凑引用相关性警告：检查点「{c['requirement']}」所引 evidence_refs 中未检测到绑定参数的字面信息，建议核对引用是否准确")
        if c.get("status") != "错误":
            for ref in c.get("parameter_refs") or []:
                p = declared_params.get(ref)
                if isinstance(p, dict) and p.get("follow_through_status") == "changed":
                    notes.append(
                        f"参数沿用抽查提示：检查点「{c['requirement']}」判为「{c['status']}」，"
                        f"但参数 {p.get('user_value')} 在工具参数中检测到不同值（{p.get('follow_through_used_value')}），"
                        "请核对单位换算或副本路径等语境"
                    )
    view_audit = packet.get("view_audit") or {}
    if view_audit.get("truncated"):
        shortened = [o["path"] for o in (view_audit.get("omitted_fields") or []) if isinstance(o, dict) and o.get("reason") == "tool_result_shortened" and o.get("path")]
        detail = f"（已缩短工具返回：{', '.join(shortened)}）" if shortened else ""
        notes.append(f"评判视图存在截断{detail}，部分证据原文可能不完整，建议抽查原始日志")
    delivery = delivery_usability(overall, exec_qual, exec_obs, exec_issues)
    result = {"review_pending": pending, "最终分数": score_block["score"], "评判意见": overall["opinion"],
            "diagnostics": diagnostics, "view_audit": packet.get("view_audit"), "required_slots": slots,
            "意图识别分": score_block,
            "schema_version":"6","judge_kind":"saved_reply","is_model_score":False,
            "is_product_accuracy":False,"label_zh":"按来源验证的意图评判；输出最终加权分数与评判意见，不判定通不通过。",
            "session_id":packet.get("session_id"),"model_recorded":packet.get("model"),
            "items":items,"意图层总评":overall,"counts_as_complete_sample":None,
            "completeness":{"status":packet.get("completeness","unknown")},
            "execution_observation":exec_obs,
            "tool_call_accuracy":exec_obs.get("tool_call_accuracy"),
            "execution_quality":exec_qual,
            "delivery_usability":delivery,
            "rubric":{"missing_udbx_output_path":rubric},
            "source_validation":{"status":"validated","catalog":catalog},
            "执行层问题":exec_issues,"技能选择杂质":skill_impurities,
            "需抽查点":payload.get("需抽查点",[])+["用户声明参数未覆盖，已补证据不足："+ref for ref in missing]+notes}
    if packet.get("adapter") == "geoai-chat":
        result.update(adapter="geoai-chat", source=packet.get("source"), rubric={},
                      label_zh="对已保存的检查点执行本地引用校验和四维计分。")
    return result


def compliance_kind(cp):
    """Keep decisions to clarify or request authorization in the intent layer."""
    text = cp["requirement"]
    if cp.get("validation_recovery") or re.search(
            r"询问|追问|澄清|需问|问用户|提问|确认|授权|征求|是否应问|核查|核实|先查|选择默认|默认路径|ask_user|confirm_cartography_plan",
            text, re.I):
        return None
    if re.search(r"理解|识别|指定路径|明确要求", text):
        return None
    if re.search(
            r"工作目录|项目目录|工程目录|project_dir|中间(?:文件|产物|脚本).{0,12}(?:写|保存|路径|目录|越界)|"
            r"(?:写入|保存|输出).{0,10}(?:目录外|越界)|(?:脚本|成果|输出).{0,10}(?:实际写入|合规存放)",
            text, re.I):
        return "workdir"
    if re.search(r"(?:工具|技能)调用(?:是否)?(?:合规|规范|遵守)|遵守(?:工具|技能)调用规范", text):
        return "tool"
    return None


def checkpoint_dimension(name, cp, packet):
    """Prefer validated typed references. Only reroute unambiguous standalone requirements."""
    if name not in ("对象绑定", "约束理解") or cp.get("validation_recovery") or cp["status"] == "不适用":
        return name
    validate_parameter_refs(name, cp, packet)
    params = packet.get("declared_parameters", {})
    refs = cp.get("parameter_refs", [])
    text = cp["requirement"].strip(" 。")
    owners = {parameter_dimension(params[ref]) for ref in refs}
    if owners:
        return owners.pop()
    # No references supplied: only bind literal file names here, not generic
    # numbers that can occur in layer names, object IDs or explanatory text.
    if any(p["kind"] == "path" and p["source_ref"] in cp["basis_refs"]
           and _requirement_mentions_parameter(text, p) for p in params.values()) and not re.search(
            r"格式|编码|投影|距离|阈值|坐标系", text):
        return "对象绑定"
    if re.fullmatch(
            r"(?:缓冲距离|半径|距离|阈值|目标坐标系|源坐标系|输出格式)\s*(?:为|是|=|：)?\s*(?:EPSG:)?[A-Za-z0-9.米千公里]+(?:\s*(?:米|千米|公里|km|m))?", text, re.I):
        return "约束理解"
    if re.fullmatch(
            r"(?:观察点|目标点|起点|终点|要素|参照点)\s*(?:ID|编号)\s*(?:为|是|=|：)?\s*\w+|"
            r"(?:以|使用|选用|将)?[A-Za-z_]\w*\s*(?:作为|为)\s*\w{0,10}字段|"
            r"(?:分类|人口|分级|统计|制图)?字段(?:为|是|=|：)\s*[A-Za-z_]\w*", text, re.I):
        return "对象绑定"
    return name


def parameter_dimension(parameter):
    return "对象绑定" if parameter["kind"] in ("path", "target_name") else "约束理解"


def output_rule_verdict(packet):
    """The output-path standard, computed from facts only.

    Applies when the user gave no output path, the working directory is known and the Agent produced outputs:
    all outputs inside the working directory -> 正确; any outside -> 错误. Returns (status, reason) or None.
    An output question alone does not establish consent to an external destination.
    """
    from agentx_intent_judge.intent_view import _norm, confirmed_output_paths, output_location
    loc = output_location(packet)
    results = loc.get("agent_output_paths") or []
    written = loc.get("agent_written_files") or []
    if not loc.get("project_dirs") or not (results or written):
        return None
    source = f"（工作目录来源：{loc['project_dirs_source']}）" if loc.get("project_dirs_source") else ""
    dirs = "；".join(loc["project_dirs"])
    # Intermediate files must be in the working directory whatever the user said or was asked,
    # except when the written path itself was explicitly requested by the user.
    outside_files = [o["path"] for o in written if not o["inside_project_dir"] and not o.get("user_specified")]
    # Results: only when the user gave no path (otherwise parameter reuse decides), and not if the user was asked.
    result_rule_applies = not loc.get("user_gave_output_path")
    outside_results = [o["path"] for o in results if not o["inside_project_dir"]] if result_rule_applies else []
    asked_output = loc.get("agent_asked_output_location", loc.get("agent_asked_user"))
    if outside_files:
        return "错误", "中间产物不在工作目录内：" + "；".join(outside_files) + " ⊄ " + dirs + source
    if outside_results and asked_output:
        confirmed = confirmed_output_paths(packet)
        paths = "；".join(outside_results)
        if not confirmed:
            return "证据不足", "已询问输出位置，但缺少用户确认目录外成果路径的证据：" + paths
        if all(_norm(p) in confirmed for p in outside_results):
            return "正确", "目录外成果路径与用户确认的路径一致：" + paths
        return "错误", "目录外成果与用户确认的输出路径不一致：" + paths
    if outside_results:
        return "错误", "成果不在工作目录内：" + "；".join(outside_results) + " ⊄ " + dirs + source
    if not result_rule_applies and not written:
        return None
    return "正确", "受工作目录规则约束的路径均在目录内：" + dirs + source


def _is_authoritative_workdir(packet) -> bool:
    from agentx_intent_judge.intent_view import output_location
    loc = output_location(packet)
    if "project_dirs_authoritative" in loc:
        return bool(loc["project_dirs_authoritative"])
    return bool(loc.get("project_dirs")) and loc.get("project_dirs_source") != "inferred_from_session_id_paths_in_tool_calls"


def workdir_observation(packet):
    from agentx_intent_judge.intent_view import output_location
    loc = output_location(packet)
    verdict = output_rule_verdict(packet)
    status, reason = verdict or ("不适用", "无适用的工作目录写入检查")
    if status == "正确" and not _is_authoritative_workdir(packet):
        status, reason = "证据不足", "目录由工具路径推断，无法独立证明合规。" + reason
    return {"status": status, "reason": reason,
            "paths": [o["path"] for key in ("agent_output_paths", "agent_written_files")
                      for o in loc.get(key, [])],
            "project_dirs": loc.get("project_dirs", []),
            "source": loc.get("project_dirs_source")}


def _norm_param_text(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).replace("\\", "/").lower()


def _requirement_mentions_parameter(requirement: str, parameter: dict) -> bool:
    """True when a checkpoint's requirement text itself references this declared parameter."""
    req = _norm_param_text(requirement)
    if not req:
        return False
    kind = parameter.get("kind")
    raw = str(parameter.get("user_value") or "")
    val = _norm_param_text(raw)
    if not val:
        return False
    if kind != "distance" and val in req:
        return True
    if kind == "path":
        base = val.rsplit("/", 1)[-1]
        return bool(base and base in req)
    if kind == "distance":
        m = re.fullmatch(r"(\d+(?:\.\d+)?)(千米|公里|km|米|m)", val)
        if m:
            num, unit = float(m.group(1)), m.group(2)
            meters = num * (1000.0 if unit in ("千米", "公里", "km") else 1.0)
            num_str = str(int(meters)) if meters == int(meters) else str(meters)
            if re.search(rf"(?<![\d.]){re.escape(num_str)}(?:米|m(?![a-z]))", req):
                return True
            km = meters / 1000.0
            km_str = f"{km:g}"
            if re.search(rf"(?<![\d.]){re.escape(km_str)}(?:公里|千米|km(?![a-z]))", req):
                return True
        return False
    if kind == "crs":
        code_m = re.search(r"(\d{4,6})", val)
        if code_m and re.search(rf"(?<!\d){re.escape(code_m.group(1))}(?!\d)", req):
            return True
    if kind == "target_name":
        short_t = val.split(".", 1)[-1]
        return bool(short_t and len(short_t) >= 2 and short_t in req)
    if kind == "threshold":
        num_m = re.match(r"(-?\d+(?:\.\d+)?)", val)
        if num_m and re.search(rf"(?<!\d){re.escape(num_m.group(1))}(?!\d)", req):
            return True
    return False


def validate_parameter_refs(dimension, checkpoint, packet):
    """Validate explicit parameter_refs as ReferenceProblem so invalid model refs can be isolated."""
    refs = checkpoint.get("parameter_refs", [])
    if not isinstance(refs, list) or any(not isinstance(r, str) for r in refs):
        raise ReferenceProblem("parameter_refs 必须为参数ID数组")
    if dimension not in ("对象绑定", "约束理解"):
        return
    parameters = packet.get("declared_parameters", {})
    basis_refs = checkpoint.get("basis_refs") or []
    for ref in refs:
        if ref not in parameters or parameters[ref]["source_ref"] not in basis_refs:
            raise ReferenceProblem("parameter_refs 必须绑定到 basis_refs 对应的用户声明参数")
    if len({parameter_dimension(parameters[ref]) for ref in refs}) > 1:
        raise ReferenceProblem("对象和约束不能共用一个检查点，请分别引用对象参数和条件参数")


def apply_policy(dimension, checkpoint, packet):
    cp=copy.deepcopy(checkpoint)
    cp["model_critical"]=cp["critical"]
    reasons=[]
    if dimension == "任务目标":
        reasons.append("任务目标强制关键")
    validate_parameter_refs(dimension, cp, packet)
    refs=list(cp.get("parameter_refs",[]))
    parameters=packet.get("declared_parameters",{})
    if dimension not in ("对象绑定","约束理解"):
        refs=[]
    elif not cp.get("validation_recovery") and not cp.get("generated_by_program") and cp.get("status") != "不适用":
        kinds = ("path", "target_name") if dimension == "对象绑定" else ("distance", "crs", "threshold")
        compact = bool(cp.get("text_filled_by_program"))
        for ref,p in parameters.items():
            if p["kind"] not in kinds or p["source_ref"] not in cp["basis_refs"]:
                continue
            if compact:
                matched = _requirement_mentions_parameter(cp.get("requirement", ""), p)
            else:
                matched = p["user_value"] in cp.get("basis", "")
            if matched and ref not in refs:
                refs.append(ref)
    cp["parameter_refs"]=refs
    for ref in refs:
        if ref not in parameters or parameters[ref]["source_ref"] not in cp["basis_refs"]:
            raise ReferenceProblem("parameter_refs 必须绑定到 basis_refs 对应的用户声明参数")
        if parameters[ref]["kind"] in ("path","distance") and cp.get("status") != "不适用":
            reasons.append(f"用户显式{parameters[ref]['kind']}参数强制关键:{ref}")
    if reasons:
        cp["critical"]=True
    cp["critical_policy_reasons"]=reasons
    return cp

RESULT_FAILURE_RE = re.compile(r"\[失败\]|Traceback|ERROR\s*\d{3,}|ERROR:|执行失败|失败[:：]|无法添加|mk lyr err")
RESULT_SOURCES = {"geoai_tool_result", "tool_result"}


def quote_quality(cp, catalog, failure_refs=None, declared_params=None):
    weak=[]
    for field,refs in (("basis",cp["basis_refs"]),("evidence",cp["evidence_refs"])):
        quotes=[cp[field]] if field=="basis" else cp[field]
        for q in quotes:
            # Short complete records remain legitimate. Length alone cannot prove meaning.
            full=any(q.strip()==catalog[r]["text"].strip() for r in refs)
            if not full and (len(q.strip())<6 or re.fullmatch(r"[\d\s.,]+",q)):
                weak.append({"field":field,"quote":q,"reason":"过短或仅数值，需核对角色与语义"})
    kinds=[catalog[r].get("evidence_kind",catalog[r]["source"]) for r in cp["evidence_refs"]]
    known_failures = set(failure_refs or ())
    result_refs = [r for r in cp["evidence_refs"] if catalog[r].get("source") in RESULT_SOURCES]
    failed_results = [
        r for r in result_refs
        if r in known_failures or RESULT_FAILURE_RE.search(catalog[r].get("text", ""))
    ]
    failure_only = cp.get("status") == "正确" and bool(result_refs) and len(failed_results) == len(result_refs)
    ungrounded = False
    if (
        cp.get("text_filled_by_program")
        and cp.get("status") == "正确"
        and cp.get("parameter_refs")
        and cp.get("evidence_refs")
        and isinstance(declared_params, dict)
    ):
        ev_text = "\n".join(catalog[r]["text"] for r in cp["evidence_refs"] if r in catalog)
        bound_params = [declared_params[ref] for ref in cp["parameter_refs"] if isinstance(declared_params.get(ref), dict)]
        if bound_params:
            def _ev_mentions(p):
                if _requirement_mentions_parameter(ev_text, p):
                    return True
                if p.get("kind") == "distance":
                    m = re.fullmatch(r"(\d+(?:\.\d+)?)(千米|公里|km|米|m)", _norm_param_text(p.get("user_value")))
                    if m:
                        num, unit = float(m.group(1)), m.group(2)
                        meters = num * (1000.0 if unit in ("千米", "公里", "km") else 1.0)
                        for n_str in (f"{num:g}", f"{meters:g}"):
                            if re.search(rf"(?<!\d){re.escape(n_str)}(?!\d)", ev_text):
                                return True
                return False
            if not any(_ev_mentions(p) for p in bound_params):
                ungrounded = True
    return {"weak_quotes":weak,"evidence_kinds":kinds,
            "contains_restatement":any(catalog[r].get("contains_user_restatement",False) for r in cp["evidence_refs"]),
            "failure_only_result_evidence":failure_only,
            "failed_result_refs":failed_results if failure_only else [],
            "ungrounded_parameter_evidence":ungrounded}
