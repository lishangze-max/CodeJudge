"""Batch aggregation and rules-consistency audit for AgentX evaluations."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any

from agentx_intent_judge.required_slots import load_rules, rules_sha256
from agentx_intent_judge.tool_accuracy import aggregate_tool_accuracy, render_tool_accuracy_sections


def resolve_result_paths(targets: list[Path], pattern: str = "*.judge.json") -> list[Path]:
    paths: list[Path] = []
    for target in targets:
        if target.is_dir():
            paths.extend(sorted(target.glob(pattern)))
        elif target.is_file():
            paths.append(target)
        else:
            raise ValueError(f"找不到路径：{target}")
    deduped = list(dict.fromkeys(p.resolve() for p in paths))
    if not deduped:
        raise ValueError(f"未找到匹配的评判结果文件（pattern={pattern!r}）。")
    return deduped


def summarize_results_with_sig(
    result_paths: list[Path],
    *,
    current_sig: str,
    allow_mixed_rules: bool = False,
    rejudge_hint: str = "重新评判",
) -> dict[str, Any]:
    if not result_paths:
        raise ValueError("没有可汇总的评判结果文件。")

    rows: list[dict[str, Any]] = []
    sigs: set[str] = set()
    exec_counts: Counter[str] = Counter()
    delivery_counts: Counter[str] = Counter()
    scores: list[float] = []
    resolved_scores: list[float] = []
    raw_scores: list[float] = []
    verified_scores: list[float] = []
    verified_finals: list[float] = []
    comparison_scores: list[float] = []
    coverage_values: list[float] = []
    exclusion_counts = Counter()
    tca_blocks: list[dict[str, Any] | None] = []
    unscored_count = 0
    critical_error_sessions = 0
    critical_unknown_sessions = 0

    sessions = {}
    profiles = set()
    for path in sorted(result_paths):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or ("意图层总评" not in data and "最终分数" not in data):
            raise ValueError(f"不是有效的 v6 评判结果 JSON：{path}")
        overall = data.get("意图层总评") or {}
        score_block = data.get("意图识别分") or {}
        obs = data.get("execution_observation") or {}
        eq = data.get("execution_quality") or {}
        rslots = data.get("required_slots") or {}

        if data.get("manual_review"):
            raise ValueError("人工检查点未绑定裁判请求，不能纳入自动评判汇总")
        source = data.get("source")
        source = source if isinstance(source, dict) else {}
        sid = data.get("session_id") or source.get("name") or path.stem
        key = (data.get("adapter") or "agentx", sid, int(source.get("turn") or 1))
        if key in sessions:
            raise ValueError(f"汇总拒绝：重复会话 {key}，请按批次分别汇总：{sessions[key]} 与 {path}")
        sessions[key] = path
        audit = data.get("request_audit") or {}
        profiles.add((key[0], score_block.get("score_config_version"), score_block.get("min_comparison_coverage"), audit.get("score_sha256"),
                      audit.get("extractor_version"), audit.get("prompt_sha256"),
                      data.get("judge_model") or audit.get("judge_model"), audit.get("rubric")))
        rver = rslots.get("rules_version") or "unknown"
        rhash = rslots.get("rules_sha256")
        sig = f"{rver}:{rhash[:12]}" if rhash else f"{rver}:no_hash"
        sigs.add(sig)

        score = data.get("最终分数") if "最终分数" in data else overall.get("score")
        raw_score = score_block.get("raw_score") if score_block.get("raw_score") is not None else score
        verified_score = score_block.get("verified_score")
        verified_final = score_block.get("verified_final_score")
        coverage = score_block.get("dimension_weighted_coverage")
        comparison = score_block.get("comparison_score")
        exclusions = list(score_block.get("comparison_exclusions", []))
        if "comparison_score" not in score_block:
            exclusions.append("旧结果无对比口径")
        opinion = str(data.get("评判意见") or overall.get("opinion") or overall.get("reason") or "")
        verdict_code = overall.get("verdict_code")
        verdict = overall.get("verdict")

        crit_err_cnt = score_block.get("critical_error_count")
        if crit_err_cnt is None:
            crit_err_cnt = len(overall.get("critical_errors") or [])
            if not crit_err_cnt and verdict_code == "INTENT_FAIL_CRITICAL":
                crit_err_cnt = 1
        crit_unk_cnt = score_block.get("critical_unknown_count")
        if crit_unk_cnt is None:
            crit_unk_cnt = len(overall.get("critical_unknowns") or [])
            if not crit_unk_cnt and verdict_code == "INTENT_UNDETERMINED":
                crit_unk_cnt = 1

        if crit_err_cnt > 0:
            critical_error_sessions += 1
        if crit_unk_cnt > 0:
            critical_unknown_sessions += 1

        legacy_undetermined = verdict_code in ("INTENT_UNDETERMINED", "INTENT_NOT_APPLICABLE") or verdict in ("无法判定", "不适用")
        if data.get("review_pending") or legacy_undetermined or not isinstance(score, (int, float)):
            unscored_count += 1
            exclusions.append("待补判" if data.get("review_pending") else "未计分")
        else:
            f_score = float(score)
            scores.append(f_score)
            if crit_unk_cnt == 0:
                resolved_scores.append(f_score)
            if isinstance(raw_score, (int, float)):
                raw_scores.append(float(raw_score))
            if isinstance(verified_score, (int, float)):
                verified_scores.append(float(verified_score))
            if isinstance(verified_final, (int, float)):
                verified_finals.append(verified_final)
            if isinstance(coverage, (int, float)):
                coverage_values.append(coverage)
        if exclusions or not isinstance(comparison, (int, float)):
            comparison = None
            if not exclusions:
                exclusions.append("无可比分数")
            exclusion_counts.update(set(exclusions))
        else:
            comparison_scores.append(comparison)

        eq_level = str(eq.get("level") or "未计算")
        exec_counts[eq_level] += 1
        du = data.get("delivery_usability") or {}
        du_level = str(du.get("level") or "未计算")
        delivery_counts[du_level] += 1
        tca = data.get("tool_call_accuracy") or obs.get("tool_call_accuracy")
        tca_blocks.append(tca if isinstance(tca, dict) else None)

        rows.append({
            "session_id": sid, "adapter": key[0], "turn": key[2],
            "file": path.name,
            "score": None if data.get("review_pending") else score,
            "review_pending": bool(data.get("review_pending")),
            "raw_score": raw_score,
            "verified_score": verified_score,
            "verified_final_score": verified_final,
            "dimension_weighted_coverage": coverage,
            "comparison_score": comparison,
            "comparison_exclusions": list(dict.fromkeys(exclusions)),
            "critical_cause_count": score_block.get("critical_cause_count"),
            "critical_error_count": int(crit_err_cnt),
            "critical_unknown_count": int(crit_unk_cnt),
            "opinion": opinion,
            "execution_quality_level": eq_level,
            "execution_quality_code": eq.get("code"),
            "delivery_usability_level": du_level,
            "delivery_usability_code": du.get("code"),
            "total_tool_calls": obs.get("total_tool_calls"),
            "failed_tool_results": obs.get("failed_tool_results"),
            "tool_failure_rate": obs.get("tool_failure_rate"),
            "noop_or_placeholder_calls": obs.get("noop_or_placeholder_calls"),
            "tool_call_accuracy": tca.get("accuracy") if isinstance(tca, dict) else None,
            "tool_call_accuracy_pct": tca.get("accuracy_pct") if isinstance(tca, dict) else None,
            "accurate_tool_calls": tca.get("accurate_calls") if isinstance(tca, dict) else None,
            "redundant_duplicate_calls": tca.get("redundant_duplicate_calls") if isinstance(tca, dict) else None,
            "execution_issue_count": len(data.get("执行层问题") or []),
            "skill_impurity_count": len(data.get("技能选择杂质") or []),
            "flags": eq.get("flags") or [],
            "rules_signature": sig,
        })

    if len(profiles) > 1:
        raise ValueError("汇总拒绝：产品、计分配置、提取版本、提示词、裁判模型或评判口径不一致，请分批汇总")
    sorted_sigs = sorted(sigs)
    rules_consistent = len(sorted_sigs) == 1
    if not rules_consistent and not allow_mixed_rules:
        raise ValueError(
            f"汇总拒绝：样本使用了不一致的必问参数规则版本/哈希（{', '.join(sorted_sigs)}）。"
            f"请先统一{rejudge_hint}后再汇总，或显式传入 --allow-mixed-rules。"
        )

    total_n = len(rows)
    return {
        "total_sessions": total_n,
        "scored_sessions": len(scores),
        "resolved_sessions": len(resolved_scores),
        "unscored_count": unscored_count,
        "pending_review_count": sum(r["review_pending"] for r in rows),
        "critical_error_sessions": critical_error_sessions,
        "critical_error_rate": round(critical_error_sessions / total_n, 4) if total_n else 0.0,
        "critical_unknown_sessions": critical_unknown_sessions,
        "critical_unknown_rate": round(critical_unknown_sessions / total_n, 4) if total_n else 0.0,
        "rules_consistent": rules_consistent,
        "rules_signatures": sorted_sigs,
        "current_rules_signature": current_sig,
        "mean_intent_score": round(sum(scores) / len(scores), 2) if scores else None,
        "mean_resolved_intent_score": round(sum(resolved_scores) / len(resolved_scores), 2) if resolved_scores else None,
        "mean_verified_score": round(sum(verified_scores) / len(verified_scores), 2) if verified_scores else None,
        "verified_final_sessions": len(verified_finals),
        "mean_verified_final_score": round(sum(verified_finals) / len(verified_finals), 2) if verified_finals else None,
        "coverage_sessions": len(coverage_values),
        "mean_dimension_weighted_coverage": round(sum(coverage_values) / len(coverage_values), 4) if coverage_values else None,
        "comparison_sessions": len(comparison_scores),
        "mean_comparison_score": round(sum(comparison_scores) / len(comparison_scores), 2) if comparison_scores else None,
        "comparison_exclusion_counts": dict(sorted(exclusion_counts.items())),
        "min_intent_score": min(scores) if scores else None,
        "max_intent_score": max(scores) if scores else None,
        "mean_raw_score": round(sum(raw_scores) / len(raw_scores), 2) if raw_scores else None,
        "execution_quality_counts": dict(exec_counts),
        "delivery_usability_counts": dict(delivery_counts),
        "tool_call_accuracy": aggregate_tool_accuracy(tca_blocks),
        "sessions": rows,
    }


def summarize_results(result_paths: list[Path], *, allow_mixed_rules: bool = False) -> dict[str, Any]:
    current_rules = load_rules()
    current_sig = f"{current_rules['version']}:{rules_sha256(current_rules)[:12]}"
    return summarize_results_with_sig(
        result_paths, current_sig=current_sig, allow_mixed_rules=allow_mixed_rules, rejudge_hint="重新评判"
    )


def render_summary_markdown(summary: dict[str, Any], *, product_title: str = "AgentX") -> str:
    sigs = ", ".join(summary.get("rules_signatures") or [])
    exec_dist = " / ".join(f"{k}: {v}" for k, v in (summary.get("execution_quality_counts") or {}).items())
    du_dist = " / ".join(f"{k}: {v}" for k, v in (summary.get("delivery_usability_counts") or {}).items())
    tca_agg = summary.get("tool_call_accuracy") or {}
    if tca_agg.get("total_calls"):
        tca_line = (
            f"总体 `{tca_agg['micro_accuracy_pct']}%`（准确 {tca_agg['accurate_calls']} / 总 {tca_agg['total_calls']}；"
            f"失败 {tca_agg['failed_calls']}、占位空转 {tca_agg['noop_placeholder_calls']}、"
            f"同参重复 {tca_agg['redundant_duplicate_calls']}）｜"
            f"会话均权 `{tca_agg['macro_accuracy_pct']}%`"
        )
    else:
        tca_line = "未计算（旧结果缺少工具调用事件）"
    total_n = summary["total_sessions"]
    coverage_mean = summary.get("mean_dimension_weighted_coverage")
    coverage_text = f"{coverage_mean:.1%}" if coverage_mean is not None else "—"
    def display(value):
        return "—" if value is None else str(value)
    ce_cnt = summary.get("critical_error_sessions", 0)
    ce_pct = round((summary.get("critical_error_rate") or 0.0) * 100, 1)
    cu_cnt = summary.get("critical_unknown_sessions", 0)
    cu_pct = round((summary.get("critical_unknown_rate") or 0.0) * 100, 1)
    lines = [
        f"# {product_title} 批量评判汇总报告",
        "",
        f"- **样本数**：{total_n}（已计分：{summary.get('scored_sessions', total_n)}；已决样本：{summary.get('resolved_sessions', 0)}；未计分：{summary.get('unscored_count', 0)}）",
        f"- 待补判 {summary.get('pending_review_count', 0)} 条，均分已排除这些样本。",
        f"- **规则一致性**：{'一致' if summary['rules_consistent'] else '混合（已放行）'}（`{sigs}`；当前规则 `{summary['current_rules_signature']}`）",
        f"- **平均最终分数（保守）**：`{summary['mean_intent_score']}`（最低 `{summary.get('min_intent_score')}` / 最高 `{summary.get('max_intent_score')}`）｜**已决样本均分**：`{summary.get('mean_resolved_intent_score')}`",
        f"- **核实后封顶均分** {display(summary.get('mean_verified_final_score'))}（{summary.get('verified_final_sessions', 0)} 条），四维证据覆盖率均值 {coverage_text}（{summary.get('coverage_sessions', 0)} 条）。",
        f"- **对比均分** {display(summary.get('mean_comparison_score'))}（纳入 {summary.get('comparison_sessions', 0)}/{total_n}）。排除原因可重叠，"
        + ("、".join(f"{k} {v} 条" for k, v in summary.get('comparison_exclusion_counts', {}).items()) or "无排除项"),
        f"- **关键意图风险分布**：关键错误会话 `{ce_cnt}/{total_n}`（`{ce_pct}%`）｜关键证据不足（未决）会话 `{cu_cnt}/{total_n}`（`{cu_pct}%`）",
        f"- **工具调用准确率（独立）**：{tca_line}",
        f"- **执行质量分布（独立）**：{exec_dist}",
        f"- **交付可用性分布（综合）**：{du_dist}",
        "",
        "| 会话 | 最终分数 | 核实后封顶 | 证据覆盖 | 对比得分或排除原因 | 关键错/未知 | 独立原因数 | 工具调用准确率（准确/总） | 评判意见 | 执行质量 | 交付可用性 | 失败 / 占位 / 重复 | 风险标记 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in summary.get("sessions") or []:
        calls = r["total_tool_calls"]
        fails = r["failed_tool_results"]
        noops = r["noop_or_placeholder_calls"] if r["noop_or_placeholder_calls"] is not None else "-"
        dups = r.get("redundant_duplicate_calls") if r.get("redundant_duplicate_calls") is not None else "-"
        if r.get("tool_call_accuracy_pct") is not None:
            acc_cell = f"{r['tool_call_accuracy_pct']}% ({r.get('accurate_tool_calls')}/{calls})"
        else:
            acc_cell = "-"
        err_cell = f"{fails} / {noops} / {dups}" if calls is not None else "-"
        crit_cell = f"{r.get('critical_error_count', 0)} / {r.get('critical_unknown_count', 0)}"
        flags = "；".join(r["flags"]) if r["flags"] else "—"
        op = str(r.get("opinion") or "—").replace("|", "｜").replace("\n", " ")
        cov = r.get("dimension_weighted_coverage")
        cov_cell = f"{cov:.1%}" if cov is not None else "—"
        comparison = "、".join(r.get("comparison_exclusions", [])) or r.get("comparison_score")
        lines.append(
            f"| `{r['session_id']}` | {display(r['score'])} | {display(r.get('verified_final_score'))} | {cov_cell} | {display(comparison)} | "
            f"{crit_cell} | {display(r.get('critical_cause_count'))} | {acc_cell} | {op} | "
            f"{r['execution_quality_level']} | {r.get('delivery_usability_level', '未计算')} | {err_cell} | {flags} |"
        )
    lines.append("")
    lines.extend(render_tool_accuracy_sections(tca_agg))
    return "\n".join(lines)
