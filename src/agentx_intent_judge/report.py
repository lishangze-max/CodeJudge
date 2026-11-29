"""Chinese text report. Score files do not contain an accuracy figure."""

from __future__ import annotations

from typing import Any

from agentx_intent_judge.constants import ITEM_NAMES


def render_text(result: dict[str, Any]) -> str:
    lines = [
        "AgentX 意图层评判",
        f"评判种类: {result.get('judge_kind')}",
        f"说明: {result.get('label_zh') or result.get('judge_kind')}",
        f"会话: {result.get('session_id')}",
        f"记录模型: {result.get('model_recorded')}",
    ]
    completeness = result.get("completeness") or {}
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
    for name in ITEM_NAMES:
        item = items.get(name) or {}
        lines.append(f"{name}: {item.get('verdict')}")
        lines.append(f"理由: {item.get('reason')}")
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
    if overall.get("score") is not None:
        coverage = overall.get("coverage") or {}
        lines.append(
            f"加权得分: {overall['score']}（可判定 {coverage.get('judged')}/{coverage.get('total')} 个计分项，"
            f"评分版本 {overall.get('scoring_version')}）"
        )
    lines.append(f"理由: {overall.get('reason')}")
    model_overall = result.get("model_overall")
    if model_overall:
        lines.append(f"模型自己给的总评（仅作对照）: {model_overall.get('verdict')}")
    for evidence in overall.get("evidence") or []:
        lines.append(f"证据: {evidence}")
    lines.append("")
    lines.append("执行层问题:")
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
