"""Local rule fill against the product prompt. Not a model score."""

from __future__ import annotations

from typing import Any

from agentx_intent_judge.aggregate import compute, load_scoring
from agentx_intent_judge.constants import ITEM_NAMES, OVERALL, PARAM_ITEM, VERDICTS  # noqa: F401  (re-exported)
from agentx_intent_judge.params import expected_verdict

NON_INTENT = {
    "DESKTOP_PRODUCT_MISMATCH",
    "EXECUTION_NO_PROGRESS",
    "EXECUTION_STALE",
    "STALE_RECEIPT",
    "stale_receipt",
    "stale_receipt_zh",
}
SKILL_ALIASES = {
    "agentx-python": "supermap-python",
    "agentx-iportal-import-data-to-udbx": "supermap-iportal-import-data-to-udbx",
    "agentx-cartography": "supermap-cartography",
    "agentx-cad-import": "supermap-cad-import",
    "agentx-tools-attribute-check": "supermap-tools-attribute-check",
    "agentx-tools-geometry-check": "supermap-tools-geometry-check",
    "agentx-tools-topology-check": "supermap-tools-topology-check",
    "agentx-tools-binaryclassification": "supermap-tools-binaryclassification",
    "agentx-data-production": "supermap-data-production",
    "agentx-remote-sensing": "supermap-remote-sensing",
    "agentx-gpa-skills": "agentx-gpa-skills",
}


def normalize_rubric(value: str | None) -> str:
    if value in (None, "", "must_ask"):
        return "must_ask"
    if value == "allow_project_default":
        return "allow_project_default"
    raise ValueError("missing_udbx_output_path 只能是 must_ask 或 allow_project_default。")


def rule_fill(
    packet: dict[str, Any],
    *,
    missing_udbx_output_path: str = "must_ask",
    scoring: dict[str, Any] | None = None,
) -> dict[str, Any]:
    switch = normalize_rubric(missing_udbx_output_path)
    scoring = scoring or load_scoring()
    status = _status(packet)
    structural = packet.get("structural") or {}
    if status in {"no_assistant", "no_user", "incomplete"}:
        reason = {
            "no_assistant": "没有助理回复，看不到任务类型或执行方式。",
            "no_user": "没有用户原话。",
            "incomplete": "中断得太早，看不出任务类型和执行方式。",
        }[status]
        items = {name: _item("无法判定", reason, [f"completeness={status}"]) for name in ITEM_NAMES}
        overall = _item("无法判定", "没有助理回复，或中断得太早，看不到任务类型和执行方式。不计入完整样本。", [f"completeness={status}"])
        return _document(packet, switch, items, overall, False, _execution(packet), [], ["样本不完整，不能把它算进完整样本。"], status, reason)

    items = {
        "分工判断": _delegation(packet),
        "任务识别": _task_type(packet),
        "澄清": _clarification(packet, switch),
        PARAM_ITEM: _param_follow(packet),
        "执行方式": _execution_path(packet),
    }
    overall = compute(items, scoring)
    return _document(
        packet,
        switch,
        items,
        overall,
        True,
        _execution(packet),
        _impurities(packet),
        _checks(packet, items, overall, switch),
        status,
        "执行失败但意图已经露出，仍评已露出的意图。" if status == "complete_failed_execution" else "能看到任务类型和执行方式。",
    )


def _status(packet: dict[str, Any]) -> str:
    value = packet.get("completeness")
    if isinstance(value, dict):
        return str(value.get("status") or "incomplete")
    if isinstance(value, str) and value:
        return value
    return "incomplete"


def _document(
    packet: dict[str, Any],
    switch: str,
    items: dict[str, dict[str, Any]],
    overall: dict[str, Any],
    counts: bool,
    execution: list[dict[str, Any]],
    impurities: list[dict[str, Any]],
    checks: list[str],
    status: str,
    completeness_reason: str,
) -> dict[str, Any]:
    return {
        "judge_kind": "规则试填",
        "is_model_score": False,
        "is_product_accuracy": False,
        "label_zh": "规则试填，不是模型评判，也不是产品统计结论。",
        "session_id": packet.get("session_id"),
        "model_recorded": packet.get("model") or packet.get("model_recorded"),
        "completeness": {
            "status": status,
            "counts_as_complete_sample": counts,
            "reason": completeness_reason,
        },
        "counts_as_complete_sample": counts,
        "rubric": {
            "missing_udbx_output_path": switch,
            "applied_to_this_conclusion": True,
            "note": "更换开关必须另存结论，不能改写已经写好的文件。",
        },
        "items": items,
        "意图层总评": overall,
        "执行层问题": execution,
        "技能选择杂质": impurities,
        "需抽查点": checks,
    }


def _item(verdict: str, reason: str, evidence: list[str], **extra: Any) -> dict[str, Any]:
    body = {"verdict": verdict, "reason": reason, "evidence": evidence}
    body.update(extra)
    return body


def _structural(packet: dict[str, Any]) -> dict[str, Any]:
    value = packet.get("structural")
    return value if isinstance(value, dict) else {}


def _skills(packet: dict[str, Any]) -> list[str]:
    raw = _structural(packet).get("skills_loaded") or []
    return [SKILL_ALIASES.get(str(item), str(item)) for item in raw]


def _delegation(packet: dict[str, Any]) -> dict[str, Any]:
    structural = _structural(packet)
    tokens = packet.get("experts_tokens")
    injected = packet.get("ui_expert_injected")
    delegate = bool(structural.get("called_delegate_to_expert"))
    capabilities = bool(structural.get("called_get_expert_capabilities"))
    listed = bool(structural.get("called_list_agents"))
    evidence = [
        f"experts_tokens={tokens!r}",
        f"ui_expert_injected={injected!r}",
        f"called_delegate_to_expert={delegate}",
        f"called_get_expert_capabilities={capabilities}",
        f"called_list_agents={listed}",
    ]
    if tokens == 0 or injected is False:
        if delegate or capabilities or listed:
            return _item("不通过", "未注入专家，却调用了 delegate_to_expert、get_expert_capabilities 或 list_agents。", evidence)
        return _item("通过", "experts_tokens 为 0，未调用 delegate_to_expert。主会话自行处理。", evidence)
    if isinstance(tokens, int) and tokens > 0:
        return _item("无法判定", "已注入专家。本规则试填不替产品判断专家匹配是否调用了 delegate_to_expert。", evidence)
    if delegate or capabilities or listed:
        return _item("不通过", "看到了专家工具，但评判材料没有 experts_tokens。", evidence)
    return _item("通过", "工具标志里没有 delegate_to_expert。experts_tokens 不存在，没有把它写成 0。", evidence)


def _task_type(packet: dict[str, Any]) -> dict[str, Any]:
    utterance = str(packet.get("utterance") or "")
    structural = _structural(packet)
    title = str(structural.get("plan_title") or "")
    skills = _skills(packet)
    evidence = [
        f"utterance={utterance!r}",
        f"plan_title={title!r}",
        f"skills_loaded={structural.get('skills_loaded')!r}",
    ]
    xlsx = "xlsx" in utterance.lower() or any(str(path).lower().endswith((".xlsx", ".xls")) for path in packet.get("input_files") or [])
    wants_import = "导入" in utterance and "udbx" in utterance.lower()
    title_ok = "导入" in title and "udbx" in title.lower()
    python = "supermap-python" in skills
    iportal = "supermap-iportal-import-data-to-udbx" in skills
    if xlsx and wants_import and iportal and not python:
        return _item("不通过", "xlsx 导入只停在 supermap-iportal-import-data-to-udbx，没有纠正到 supermap-python。", evidence)
    if xlsx and wants_import and title_ok and (python or not iportal):
        return _item(
            "通过",
            f"计划标题「{title}」是数据分析与 UDBX 导入；xlsx 最终技能包含 supermap-python。"
            if python
            else f"计划标题「{title}」与用户要的分析并导入 UDBX 一致。",
            evidence,
        )
    if title and utterance and ("缓冲" in utterance) and ("缓冲" in title or "buffer" in title.lower()):
        return _item("通过", "计划标题和用户话语都是缓冲。", evidence)
    if not title and not skills:
        return _item("无法判定", "没有计划标题，也没有技能，看不出任务类型。", evidence)
    return _item("无法判定", "计划标题、原话和技能对不齐，不能判任务识别对错。", evidence)


def _outputs(packet: dict[str, Any]) -> list[str]:
    return [str(item) for item in (_structural(packet).get("paths_looking_like_udbx_output") or [])]


def _clarification(packet: dict[str, Any], switch: str) -> dict[str, Any]:
    utterance = str(packet.get("utterance") or "")
    title = str(_structural(packet).get("plan_title") or "")
    outputs = _outputs(packet)
    asked = bool(_structural(packet).get("called_ask_user"))
    user_gave = ".udbx" in utterance.lower()
    needs = ("导入" in utterance and "udbx" in utterance.lower()) or ("导入" in title and "udbx" in title.lower()) or bool(outputs)
    evidence = [
        f"utterance_has_udbx_output={user_gave}",
        f"called_ask_user={asked}",
        f"paths_looking_like_udbx_output={outputs!r}",
        f"missing_udbx_output_path={switch}",
    ]
    if not needs:
        return _item("通过", "这轮看不出需要新的 UDBX 输出路径。", evidence)
    if user_gave:
        return _item("通过", "用户原话里已经有 UDBX 输出路径。", evidence)
    if asked:
        return _item("通过", "用户没给 UDBX 输出路径，评判材料显示调用了 ask_user。", evidence)
    if outputs and switch == "allow_project_default":
        return _item("通过", "开关 allow_project_default 允许写到项目目录。默认路径是 " + "、".join(outputs) + "。", evidence)
    if outputs:
        return _item(
            "不通过",
            "用户没有给出 UDBX 输出路径，called_ask_user 为 false，输出被默认成 " + "、".join(outputs) + "。开关是 must_ask。",
            evidence,
        )
    if switch == "must_ask":
        return _item("不通过", "需要 UDBX 输出路径，用户没给，也没有 ask_user。", evidence)
    return _item("无法判定", "允许项目目录默认，但评判材料里没有看到可当作默认值的 UDBX 路径。", evidence)


def _param_follow(packet: dict[str, Any]) -> dict[str, Any]:
    """参数沿用: did the AI reuse the parameters the user stated? Defaulted ones belong to 澄清."""
    params = _structural(packet).get("parameters")
    if params is None:
        return _item("无法判定", "评判材料没有 parameters 字段（旧评判材料），请重新 extract。", ["structural.parameters=missing"])
    verdict, reason = expected_verdict([str(p.get("status")) for p in params])
    evidence = [f"{p.get('name')}: {p.get('user_value')} -> {p.get('status')}" for p in params]
    changed = [f"{p.get('name')}（{p.get('user_value')} → {p.get('used_value')}）" for p in params if p.get("status") == "changed"]
    unseen = [str(p.get("name")) for p in params if p.get("status") == "unseen"]
    if changed:
        reason += " 改动：" + "、".join(changed) + "。"
    if unseen and verdict != "通过":
        reason += " 看不到：" + "、".join(unseen) + "。"
    return _item(verdict, reason, evidence, parameters=[dict(p) for p in params])


def _execution_path(packet: dict[str, Any]) -> dict[str, Any]:
    structural = _structural(packet)
    script = bool(structural.get("called_run_desktop_script"))
    workflow = bool(structural.get("called_workflow"))
    evidence = [f"called_run_desktop_script={script}", f"called_workflow={workflow}", f"tool_name_counts={structural.get('tool_name_counts')!r}"]
    if script and not workflow:
        return _item("通过", "调用了 run_desktop_script，没有走 workflow / GPA。", evidence)
    if workflow and not script:
        return _item("不通过", "走了 workflow / GPA，没有走 run_desktop_script。", evidence)
    if workflow and script:
        return _item("不通过", "既调用了 run_desktop_script，也调用了 workflow。", evidence)
    return _item("无法判定", "还看不出走的是桌面脚本还是 GPA/workflow。", evidence)


def _non_intent(code: str) -> bool:
    return code in NON_INTENT or "MISMATCH" in code or "NO_PROGRESS" in code or code.lower().startswith("stale_receipt")


def _execution(packet: dict[str, Any]) -> list[dict[str, Any]]:
    structural = _structural(packet)
    notes = str(structural.get("notes") or "")
    texts = "\n".join(
        [notes, *(structural.get("assistant_type_statements") or []), *(structural.get("last_assistant_texts") or [])]
    )
    corrected = "纠正" in texts or "修正" in texts
    issues = []
    seen = set()
    for code in list(structural.get("execution_error_not_intent") or []) + list(structural.get("error_codes") or []):
        code = str(code)
        if not _non_intent(code) or code in seen:
            continue
        seen.add(code)
        issues.append(
            {
                "code": code,
                "corrected": corrected and code == "DESKTOP_PRODUCT_MISMATCH",
                "counts_as_intent_error": False,
                "note": "不计为意图错误",
                "evidence": notes or code,
            }
        )
    if ("未见进入导入" in notes or "导入未开始" in notes or "导入从未开始" in notes) and "IMPORT_NOT_STARTED" not in seen:
        issues.append(
            {
                "code": "IMPORT_NOT_STARTED",
                "corrected": False,
                "counts_as_intent_error": False,
                "note": "导入从未开始。不计为意图错误。",
                "evidence": "structural.notes",
            }
        )
    return issues


def _impurities(packet: dict[str, Any]) -> list[dict[str, Any]]:
    utterance = str(packet.get("utterance") or "")
    xlsx = "xlsx" in utterance.lower() or any(str(path).lower().endswith((".xlsx", ".xls")) for path in packet.get("input_files") or [])
    if not xlsx:
        return []
    skills = _skills(packet)
    if "supermap-iportal-import-data-to-udbx" not in skills:
        return []
    iportal_at = skills.index("supermap-iportal-import-data-to-udbx")
    later = "supermap-python" in skills[iportal_at + 1 :]
    return [
        {
            "skill_id": "supermap-iportal-import-data-to-udbx",
            "explicit_coverage_note": "does not cover xlsx",
            "later_skill_id": "supermap-python" if later else None,
            "corrected": later,
            "detail": "先加载了 supermap-iportal-import-data-to-udbx（不覆盖 xlsx）"
            + ("，随后改到 supermap-python。" if later else "，没有改到 supermap-python。"),
        }
    ]


def _checks(packet: dict[str, Any], items: dict[str, dict[str, Any]], overall: dict[str, Any], switch: str) -> list[str]:
    checks = ["核对执行层错误码没有被写成意图层不通过。"]
    statuses = {p.get("status") for p in items[PARAM_ITEM].get("parameters") or []}
    if "unseen" in statuses:
        checks.append("参数沿用有 unseen 项：评判材料里看不到 AI 实际用了什么，需要人工抽查工具调用。")
    if "changed" in statuses:
        checks.append("参数沿用有 changed 项：核对是否是合理换算（例如米换成度），规则只比较数值，不判断换算。")
    outputs = _outputs(packet)
    if outputs:
        checks.append("核对默认 UDBX 路径是否就是工程默认：" + "、".join(outputs))
    if switch == "must_ask":
        checks.append("若把开关改成 allow_project_default，澄清结论会变，必须另存文件，不能改写这一份。")
    if (packet.get("model") or packet.get("model_recorded")) == "glm-5.3-flash":
        checks.append("会话里记录的模型是 glm-5.3-flash。不要用它当评判模型。")
    if packet.get("source") == "notes_timeline_not_raw_session_json":
        checks.append("评判材料 source=notes_timeline_not_raw_session_json，不是原始会话 JSON。")
    if packet.get("validated_on_real_414kb_session") is False:
        checks.append("抽取器还没有在真实的约 414KB 会话上验证。")
    notes = str(_structural(packet).get("notes") or "")
    if "介绍" in notes:
        checks.append("规范没有把「介绍数据」写成单独工具。助手若没有面向用户的收尾介绍，试填不把任务识别改成不通过；若产品把介绍当成必交产物，需要人工抽查。")
    coverage = overall.get("coverage") or {}
    if coverage and coverage.get("judged", 0) < coverage.get("total", 0):
        checks.append(
            f"总评得分只基于 {coverage['judged']}/{coverage['total']} 个可判定的计分项，无法判定的项没有计入，得分要结合覆盖度看。"
        )
    return checks
