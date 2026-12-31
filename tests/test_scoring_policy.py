import json
from pathlib import Path

import pytest

from agentx_intent_judge.batch import render_summary_markdown, summarize_results
from agentx_intent_judge.intent_score import DIMENSIONS, intent_score, load_score_config, validate_score_config
from agentx_intent_judge.intent_v6 import parse_intent
from agentx_intent_judge.prompt import render_prompt
from agentx_intent_judge.report import render_text
from agentx_intent_judge.required_slots import rules_sha256, load_rules


def check(status="正确", critical=True, **extra):
    return dict({"requirement": "缓冲300米", "status": status, "critical": critical,
                 "reason": "核对半径", "critical_reason": "指定距离",
                 "basis_refs": ["user_1"], "evidence_refs": ["agent_1"]}, **extra)


def dimensions(**changes):
    return {name: {"checkpoints": changes.get(name, [check()])} for name in DIMENSIONS}


def judge(items, **packet):
    data = {"utterance": "缓冲300米",
            "intent_evidence": [{"source": "assistant_statement", "text": "对事故点缓冲300米"}],
            "tool_results": [{"id": "result_1", "text": "连接失败", "failed": True}]}
    return parse_intent({"schema_version": "6", "items": items}, dict(data, **packet), "must_ask")


def test_cross_dimension_cause_affects_extra_cap_only():
    bad = check("错误", root_cause="半径300米被理解为300公里", cause_ref="agent_1")
    items = dimensions(任务目标=[check(), bad], 约束理解=[check(), dict(bad, requirement="距离单位米",
                                                         parameter_refs=["p1"])])
    result = judge(items, declared_parameters={"p1": {"kind": "distance", "user_value": "300米",
                                                        "source_ref": "user_1"}})
    s = result["意图识别分"]
    assert (s["critical_error_count"], s["critical_cause_count"]) == (2, 1)
    assert (s["raw_score"], s["score"], s["verified_final_score"]) == (70, 59, 59)
    assert len(s["critical_error_groups"][0]["members"]) == 2
    assert "合并了 1 个" in result["评判意见"]
    assert "同源合并" in render_text(result)


def test_legacy_duplicates_and_distinct_errors():
    bad = check("错误")
    pair = [check(), bad, dict(bad)]
    assert intent_score(dimensions(约束理解=pair))["score"] == 59
    pair[-1]["requirement"] = "使用事故点图层"
    assert intent_score(dimensions(约束理解=pair))["score"] == 49
    for i, cp in enumerate(pair[1:]):
        cp.update(cause_ref="agent_1", root_cause="模型混淆两个参数", parameter_refs=[str(i)])
    assert intent_score(dimensions(约束理解=pair))["critical_cause_count"] == 2


def test_untrusted_attribution_and_workdir_rules():
    bad = check("错误", root_cause="误读", cause_ref="missing", workdir_violation=True)
    result = judge(dimensions(澄清决策=[bad, dict(bad, requirement="另一项")]))
    assert result["意图识别分"]["critical_cause_count"] == 2
    assert any("归因引用" in line for line in result["需抽查点"])
    cp = check("错误", workdir_violation=True)
    assert intent_score(dimensions(澄清决策=[cp, dict(cp, requirement="中间产物")]))["critical_cause_count"] == 0


@pytest.mark.parametrize("status", ["正确", "错误"])
def test_failed_receipt_alone_cannot_establish_intent(status):
    result = judge(dimensions(约束理解=[check(status, evidence_refs=["result_1"])]))
    cp = result["items"]["约束理解"]["checkpoints"][0]
    assert cp["status"] == "证据不足" and cp["model_status"] == status
    assert result["意图识别分"]["gate"] is None
    assert result["意图识别分"]["comparison_score"] is None
    assert result["意图识别分"]["verified_final_score"] == 100
    assert result["delivery_usability"]["code"] != "DELIVERY_USABLE"


def test_execution_issue_cannot_erase_independent_intent_evidence():
    for status in ("正确", "错误"):
        bad = check(status, evidence_refs=["result_1", "agent_1"])
        result = judge(dimensions(约束理解=[bad]))
        assert result["items"]["约束理解"]["checkpoints"][0]["status"] == status
    result = judge(dimensions(约束理解=[check("错误", execution_only=True)]))
    assert result["意图识别分"]["critical_unknown_count"] == 1
    for adapter in ("supermap", "geoai-chat"):
        assert "执行异常证据" in render_prompt(adapter)
        assert "不得推诿为执行层问题" not in render_prompt(adapter)


def test_coverage_uses_dimension_weights_and_all_unknown_is_not_verified_zero():
    partial = intent_score(dimensions(约束理解=[check("证据不足", False)]))
    assert partial["dimension_weighted_coverage"] == .70
    assert partial["evidence_weight_coverage"] != .70
    assert partial["comparison_score"] is None
    assert partial["verified_final_score"] == 100 and partial["score"] == 70
    missing = intent_score({d: {"checkpoints": [check("证据不足")]} for d in DIMENSIONS})
    assert missing["evidence_state"] == "no_evidence"
    assert missing["score"] == 0 and missing["verified_final_score"] is None
    assert missing["dimension_weighted_coverage"] == 0
    isolated = intent_score(dimensions(对象绑定=[check("错误", validation_recovery=True)]))
    assert isolated["comparison_exclusions"] == ["引用隔离"]
    assert isolated["critical_cause_count"] == 0


def test_boundary_with_correct_plan_and_separate_execution_issue():
    packet = {"utterance": "地面缓冲300米", "intent_evidence": [
        {"source": "assistant_statement", "text": "需要真实地面距离300米"}]}
    issue = {"code": "projection_distortion", "note": "实际采用平面缓冲", "evidence": "EPSG:3857"}
    result = parse_intent({"items": dimensions(), "执行层问题": [issue]}, packet, "must_ask")
    assert result["最终分数"] == 100
    assert result["执行层问题"] == [issue]
    assert result["execution_quality"]["metrics"]["execution_issue_count"] == 1


def test_exact_threshold_and_missing_coverage():
    data = dimensions(澄清决策=[check("证据不足", False)])
    assert intent_score(data, dict(load_score_config(), min_comparison_coverage=.85))["comparison_score"] == 100
    assert intent_score(data, dict(load_score_config(), min_comparison_coverage=.86))["comparison_score"] is None
    na = intent_score({d: {"checkpoints": [check("不适用")]} for d in DIMENSIONS})
    assert na["dimension_weighted_coverage"] is None and na["comparison_score"] is None
    assert na["evidence_state"] == "not_applicable"


def test_coverage_threshold_and_batch_denominators(tmp_path: Path):
    cfg = load_score_config()
    with pytest.raises(ValueError):
        validate_score_config(dict(cfg, min_comparison_coverage=1.1))
    samples = [
        dimensions(澄清决策=[check("证据不足", False)]),
        dimensions(澄清决策=[check("证据不足")]),
        dimensions(对象绑定=[check("证据不足", False)]),
        dimensions(约束理解=[check("错误")]),
        dimensions(),
    ]
    for i, item in enumerate(samples):
        block = intent_score(item, cfg)
        row = {"session_id": str(i), "review_pending": i == 4, "意图识别分": block,
               "最终分数": block["score"], "required_slots": {"rules_sha256": rules_sha256(load_rules())}}
        (tmp_path / f"{i}.json").write_text(json.dumps(row), encoding="utf8")
    summary = summarize_results(sorted(tmp_path.glob("*.json")))
    assert summary["scored_sessions"] == summary["verified_final_sessions"] == 4
    assert summary["comparison_sessions"] == 2
    assert summary["mean_comparison_score"] == 79.5
    assert summary["mean_verified_final_score"] == 89.75
    assert summary["comparison_exclusion_counts"] == {"证据覆盖不足": 1, "关键项未决": 1, "待补判": 1}
    assert "纳入 2/5" in render_summary_markdown(summary)
