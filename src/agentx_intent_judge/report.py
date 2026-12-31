"""Chinese text report. Score files do not contain an accuracy figure."""

from __future__ import annotations

from typing import Any

from agentx_intent_judge.dimensions import dimension_label


def _short(text: Any, limit: int = 120) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def render_text(result: dict[str, Any]) -> str:
    geoai = result.get("adapter") == "geoai-chat"
    lines = [
        "GeoAIChat 意图层评判" if geoai else "AgentX 意图层评判",
        f"评判种类: {result.get('judge_kind')}",
        f"说明: {result.get('label_zh') or result.get('judge_kind')}",
        f"会话: {result.get('session_id')}",
        f"记录模型: {result.get('model_recorded')}",
    ]
    if result.get("schema_version") == "6":
        overall_top = result.get("意图层总评") or {}
        final_score = result.get("最终分数") if "最终分数" in result else overall_top.get("score")
        final_opinion = result.get("评判意见") or overall_top.get("opinion") or overall_top.get("reason")
        lines.append(f"最终分数: {final_score if final_score is not None else '无适用计分项'}")
        if final_opinion:
            lines.append(f"评判意见: {final_opinion}")
    completeness = result.get("completeness") or {}
    if result.get("schema_version") in ("5", "6"):
        lines.append("记录完整性：未独立确认；旧 completeness 标签仅作来源元数据。")
        view_audit = result.get("view_audit") or {}
        if view_audit.get("truncated"):
            shortened = [
                o["path"] for o in (view_audit.get("omitted_fields") or [])
                if isinstance(o, dict) and o.get("reason") == "tool_result_shortened" and o.get("path")
            ]
            detail = f"（已缩短工具返回：{', '.join(shortened)}）" if shortened else ""
            lines.append(f"视图截断警告：评判视图存在截断{detail}，部分证据原文可能不完整，请结合原始日志核查。")
        lines.append("统计范围：已列检查点，不代表需求覆盖率；100% 不证明检查点无遗漏。")
        rslots = result.get("required_slots") or {}
        if rslots.get("rules_version"):
            rhash = rslots.get("rules_sha256")
            hash_part = f"（sha256:{rhash[:12]}）" if rhash else "（无哈希，旧视图）"
            lines.append(f"必问参数规则：{rslots['rules_version']}{hash_part}")
        obs = result.get("execution_observation") or {}
        obs_parts = [
            f"出现失败={obs.get('failure_observed')}",
            f"曾停止={obs.get('stop_observed')}",
            f"最后状态={obs.get('last_observed_state')}",
            f"最终结果={obs.get('final_outcome')}",
        ]
        if obs.get("total_tool_calls") is not None:
            rate_pct = f"{round((obs.get('tool_failure_rate') or 0.0) * 100, 1)}%"
            obs_parts.extend([
                f"工具调用={obs.get('total_tool_calls')}",
                f"工具报错={obs.get('failed_tool_results')}({rate_pct})",
                f"占位调用={obs.get('noop_or_placeholder_calls', 0)}",
                f"失败后有恢复={obs.get('recovered_after_failure')}",
            ])
        lines.append("执行观察：" + "；".join(obs_parts))
        lines.append(obs.get("note", ""))
    else:
        lines.append(
        "完整性: {status}（计入完整样本: {flag}）".format(
            status=completeness.get("status"),
            flag="是" if result.get("counts_as_complete_sample") else "否",
        )
    )
    if completeness.get("reason"):
        lines.append(f"完整性说明: {completeness['reason']}")
    rubric = result.get("rubric") or {}
    if not geoai:
        lines.append(f"开关 missing_udbx_output_path: {rubric.get('missing_udbx_output_path')}")
    if rubric.get("note"):
        lines.append(f"开关说明: {rubric['note']}")
    lines.append("")
    items = result.get("items") or {}
    for name in items:
        item = items.get(name) or {}
        if item.get("verdict") is not None:
            lines.append(f"{dimension_label(name)}: {item.get('verdict')}")
            lines.append(f"理由: {item.get('reason')}")
        else:
            dim_score = item.get("score")
            lines.append(f"{dimension_label(name)}: {f'{dim_score} 分' if dim_score is not None else '不适用'}")
            lines.append(f"评判意见: {item.get('opinion') or item.get('reason')}")
        if "accuracy" in item and item["accuracy"] is None:
            lines.append(f"已判定检查点正确率: 不适用或证据不足（无分母）；已列检查点证据覆盖度: {item['coverage']}")
        elif "accuracy" in item:
            lines.append(f"已判定检查点正确率: {item['accuracy']}%；已列检查点证据覆盖度: {item['coverage']}")
        for cp in item.get("checkpoints", []):
            if cp.get("original_dimension"):
                lines.append(f"检查点归属调整：{dimension_label(cp['original_dimension'])} → {dimension_label(name)}")
            if "critical" in cp:
                if "model_critical" in cp:
                    lines.append(f"模型关键性: {cp['model_critical']}；程序规则: {cp['critical_policy_reasons']}；引文质量: {cp['quote_quality']}")
                lines.append(f"关键性: {cp['critical']}；理由: {cp['critical_reason']}")
            if cp.get("status_policy_reason"):
                lines.append(f"【规则改判】模型原判: {cp.get('model_status')} → {cp['status']}；{cp['status_policy_reason']}")
            if cp.get("validation_recovery"):
                lines.append(
                    f"【引用无效，已隔离】原判: {cp.get('original_status')}；以下依据仅为占位，不是该检查点的真实依据；"
                    f"原始检查点: {cp.get('isolated_original')}"
                )
            if cp.get("text_filled_by_program"):
                # Full source text lives once in the JSON (source_validation.catalog); the report shows refs + preview.
                lines.append(f"检查点: {cp['requirement']} → {cp['status']}；理由: {cp['reason']}")
                lines.append(f"依据: {cp.get('basis_refs')} {_short(cp['basis'])}")
                lines.append(f"证据: {cp.get('evidence_refs')} " + " | ".join(_short(e) for e in cp["evidence"]))
            else:
                lines.append(f"检查点: {cp['requirement']} → {cp['status']}；依据: {cp['basis']}；理由: {cp['reason']}")
                lines.append(f"检查点证据: {cp['evidence']}")
        for param in item.get("parameters") or []:
            used = param.get("used_value")
            lines.append(
                f"参数: {param.get('name')} 用户={param.get('user_value')} -> {param.get('status')}"
                + (f"（实际用 {used}）" if used not in (None, "") else "")
            )
        for evidence in item.get("evidence") or []:
            lines.append(f"证据: {evidence}")
        lines.append("")
    overall = result.get("意图层总评") or {}
    if overall.get("verdict") is not None:
        lines.append(f"意图层总评: {overall.get('verdict')}")
        if overall.get("verdict_code"):
            lines.append(f"结论代码: {overall['verdict_code']}；评分版本: {overall['scoring_version']}")
            lines.append(f"诊断统计: {result.get('diagnostics')}")
        if overall.get("score") is not None:
            coverage = overall.get("coverage") or {}
            lines.append(
                f"加权得分: {overall['score']}（可判定 {coverage.get('judged')}/{coverage.get('total', coverage.get('applicable'))} 个计分项，"
                f"评分版本 {overall.get('scoring_version')}）"
            )
    else:
        final_score = result.get("最终分数") if "最终分数" in result else overall.get("score")
        lines.append(f"最终分数: {final_score if final_score is not None else '无适用计分项'}（评分版本: {overall.get('scoring_version')}）")
        lines.append(f"评判意见: {overall.get('opinion') or overall.get('reason')}")
        if result.get("diagnostics") is not None:
            lines.append(f"诊断统计: {result.get('diagnostics')}")
    score = result.get("意图识别分")
    if score:
        dims = "；".join(
            f"{dimension_label(n)} {d['score'] if d['score'] is not None else '不适用'}（权重 {d['weight']}）"
            for n, d in score["dimensions"].items()
        )
        if score.get("gate") == "critical_error_cap":
            gate = f"；触发关键错误封顶（上限 {score.get('effective_cap')}），原始分 {score['raw_score']}"
        elif score.get("gate"):
            gate = "；被关键错误否决，原始分 " + str(score["raw_score"])
        else:
            gate = ""
        v_part = f"；已核实分（封顶前） {score['verified_score']}" if score.get("verified_score") is not None else ""
        lines.append(f"意图识别分: {score['score']}{gate}{v_part}（权重覆盖 {score['weight_coverage']}）")
        if "verified_final_score" in score:
            cov = score["dimension_weighted_coverage"]
            shown = f"{cov:.1%}" if cov is not None else "不适用"
            lines.append(f"  保守分 {score['score']}，核实后封顶分 {score['verified_final_score'] if score['verified_final_score'] is not None else '无'}，四维证据覆盖率 {shown}")
            lines.append(f"  关键错误 {score['critical_error_count']} 项，独立原因 {score['critical_cause_count']} 个")
            if score["comparison_exclusions"]:
                lines.append("  不纳入对比均分，原因包括" + "、".join(score["comparison_exclusions"]))
            for group in score["critical_error_groups"]:
                if len(group["members"]) > 1:
                    lines.append("  同源合并 " + "、".join(m["checkpoint"] for m in group["members"]) + "，" + group["cause"])
        lines.append(f"  各维度: {dims}")
        lines.append(f"  {score['label_zh']}")
    if result.get("schema_version") == "6":
        lines.append(f"来源校验: {(result.get('source_validation') or {}).get('status')}；仅验证来源和原文，不证明语义充分。")
    if overall.get("verdict") is not None:
        lines.append(f"理由: {overall.get('reason')}")
    eq = result.get("execution_quality")
    if isinstance(eq, dict):
        m = eq.get("metrics") or {}
        lines.append(f"执行质量（独立于意图分）: {eq.get('level')}（{eq.get('code')}）")
        lines.append(
            f"  指标: 工具调用={m.get('total_tool_calls')}；工具报错={m.get('failed_tool_results')}；"
            f"占位调用={m.get('noop_or_placeholder_calls')}；执行层问题={m.get('execution_issue_count')}；"
            f"技能杂质={m.get('skill_impurity_count')}"
        )
        if eq.get("flags"):
            lines.append("  风险标记: " + "；".join(eq["flags"]))
        if eq.get("note"):
            lines.append(f"  {eq['note']}")
    tca = result.get("tool_call_accuracy") or (result.get("execution_observation") or {}).get("tool_call_accuracy")
    if isinstance(tca, dict):
        pct = f"{tca['accuracy_pct']}%" if tca.get("accuracy_pct") is not None else "不适用（无工具调用）"
        lines.append(
            f"工具调用准确率（独立于意图分）: {pct}"
            f"（准确 {tca.get('accurate_calls', 0)} / 总 {tca.get('total_calls', 0)}；"
            f"失败 {tca.get('failed_calls', 0)}、占位空转 {tca.get('noop_placeholder_calls', 0)}、"
            f"同参重复 {tca.get('redundant_duplicate_calls', 0)}）"
        )
        fb = tca.get("failure_breakdown") or {}
        if fb:
            lines.append("  失败归因: " + "；".join(f"{k}={v}" for k, v in fb.items()))
    du = result.get("delivery_usability")
    if isinstance(du, dict):
        lines.append(f"交付可用性（综合）: {du.get('level')}（{du.get('code')}）")
        if du.get("reasons"):
            lines.append("  判定依据: " + "；".join(du["reasons"]))
        if du.get("note"):
            lines.append(f"  {du['note']}")
    model_overall = result.get("model_overall")
    if model_overall:
        lines.append(f"模型自己给的总评（仅作对照）: {model_overall.get('verdict')}")
    for evidence in overall.get("evidence") or []:
        lines.append(f"证据: {evidence}")
    lines.append("")
    if result.get("request_audit"):
        lines.append(f"发送记录（不计分）: {result['request_audit']}")
    workdir = (result.get("execution_quality") or {}).get("workdir")
    if workdir:
        lines.append(f"工作目录合规（执行层）: {workdir['status']}，{workdir['reason']}")
    lines.append("执行层问题（不参与意图总评）:")
    issues = result.get("执行层问题") or []
    if not issues:
        lines.append("- （无）")
    for issue in issues:
        corrected = "，随后已纠正" if issue.get("corrected") else ""
        lines.append(
            f"- {issue.get('code')}{corrected}: {issue.get('note')}"
            + (f" 证据: {issue['evidence']}" if issue.get("evidence") else "")
        )
    lines.append("")
    lines.append("技能选择杂质:")
    impurities = result.get("技能选择杂质") or []
    if not impurities:
        lines.append("- 未发现。")
    for item in impurities:
        lines.append(f"- {item.get('detail')}")
    lines.append("")
    lines.append("需抽查点:")
    for point in result.get("需抽查点") or []:
        lines.append(f"- {point}")
    lines.append("")
    return "\n".join(lines)
