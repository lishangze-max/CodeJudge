"""Chinese text report. Score files do not contain an accuracy figure."""

from __future__ import annotations

from typing import Any




def _short(text: Any, limit: int = 120) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def render_text(result: dict[str, Any]) -> str:
    lines = [
        "AgentX 意图层评判",
        f"评判种类: {result.get('judge_kind')}",
        f"说明: {result.get('label_zh') or result.get('judge_kind')}",
        f"会话: {result.get('session_id')}",
        f"记录模型: {result.get('model_recorded')}",
    ]
    completeness = result.get("completeness") or {}
    if result.get("schema_version") in ("5", "6"):
        lines.append("记录完整性：未独立确认；旧 completeness 标签仅作来源元数据。")
        lines.append("统计范围：已列检查点，不代表需求覆盖率；100% 不证明检查点无遗漏。")
        obs = result.get("execution_observation") or {}
        lines.append(f"执行观察：出现失败={obs.get('failure_observed')}；曾停止={obs.get('stop_observed')}；最后状态={obs.get('last_observed_state')}；最终结果={obs.get('final_outcome')}")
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
    lines.append(f"开关 missing_udbx_output_path: {rubric.get('missing_udbx_output_path')}")
    if rubric.get("note"):
        lines.append(f"开关说明: {rubric['note']}")
    lines.append("")
    items = result.get("items") or {}
    for name in items:
        item = items.get(name) or {}
        lines.append(f"{name}: {item.get('verdict')}")
        lines.append(f"理由: {item.get('reason')}")
        if "accuracy" in item and item["accuracy"] is None:
            lines.append(f"已判定检查点正确率: 不适用或证据不足（无分母）；已列检查点证据覆盖度: {item['coverage']}")
        elif "accuracy" in item:
            lines.append(f"已判定检查点正确率: {item['accuracy']}%；已列检查点证据覆盖度: {item['coverage']}")
        for cp in item.get("checkpoints", []):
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
    lines.append(f"意图层总评: {overall.get('verdict')}")
    if overall.get("verdict_code"):
        lines.append(f"结论代码: {overall['verdict_code']}；评分版本: {overall['scoring_version']}")
        lines.append(f"诊断统计: {result.get('diagnostics')}")
    if overall.get("score") is not None:
        coverage = overall.get("coverage") or {}
        lines.append(
            f"加权得分: {overall['score']}（可判定 {coverage.get('judged')}/{coverage.get('total')} 个计分项，"
            f"评分版本 {overall.get('scoring_version')}）"
        )
    score = result.get("意图识别分")
    if score:
        dims = "；".join(
            f"{n} {d['score'] if d['score'] is not None else '不适用'}（权重 {d['weight']}）"
            for n, d in score["dimensions"].items()
        )
        gate = "；被关键错误否决，原始分 " + str(score["raw_score"]) if score.get("gate") else ""
        lines.append(f"意图识别分: {score['score']}{gate}（权重覆盖 {score['weight_coverage']}）")
        lines.append(f"  各维度: {dims}")
        lines.append(f"  {score['label_zh']}")
    if result.get("schema_version") == "6":
        lines.append(f"来源校验: {(result.get('source_validation') or {}).get('status')}；仅验证来源和原文，不证明语义充分。")
    lines.append(f"理由: {overall.get('reason')}")
    model_overall = result.get("model_overall")
    if model_overall:
        lines.append(f"模型自己给的总评（仅作对照）: {model_overall.get('verdict')}")
    for evidence in overall.get("evidence") or []:
        lines.append(f"证据: {evidence}")
    lines.append("")
    if result.get("request_audit"):
        lines.append(f"发送记录（不计分）: {result['request_audit']}")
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
