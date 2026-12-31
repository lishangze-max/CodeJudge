"""Regression tests for evaluation-accuracy fixes (params, workdir, scoring, multi-turn, delivery)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agentx_intent_judge.batch import summarize_results
from agentx_intent_judge.execution import delivery_usability, execution_quality, observe_result, execution_summary
from agentx_intent_judge.extract import extract_session
from agentx_intent_judge.intent_score import DIMENSIONS, intent_score
from agentx_intent_judge.intent_v6 import (
    ITEMS,
    _requirement_mentions_parameter,
    output_rule_verdict,
    parse_intent,
)
from agentx_intent_judge.intent_view import build_intent_view
from agentx_intent_judge.params import declared_parameters
from agentx_intent_judge.required_slots import load_rules, rules_sha256, slot_facts


def _compact_cp(**over):
    cp = {
        "requirement": "ok",
        "critical": False,
        "critical_reason": "r",
        "basis_refs": ["user_1"],
        "evidence_refs": ["agent_1"],
        "parameter_refs": [],
        "status": "正确",
        "reason": "ok",
    }
    cp.update(over)
    return cp


def _reply(**per_dim):
    items = {n: {"checkpoints": [_compact_cp()]} for n in ITEMS}
    for k, v in per_dim.items():
        items[k] = {"checkpoints": v}
    return {"schema_version": "6", "items": items}


class ParamsAndBindingAccuracyTests(unittest.TestCase):
    def test_area_volume_rate_units_not_extracted_as_distance(self):
        for text in (
            "筛选面积大于 300m² 的地块",
            "筛选面积大于 300m2 的地块",
            "筛选面积大于 300米² 的地块",
            "筛选面积大于 500km2 的流域",
            "风速大于 15m/s 的区域",
        ):
            with self.subTest(text=text):
                self.assertEqual([p for p in declared_parameters(text) if p["kind"] == "distance"], [])

    def test_folder_path_does_not_swallow_sentence_and_gdb_fc_preserved(self):
        text = r"把 E:\data\input 目录下的图层做 500 米缓冲存入 E:\out\result.udbx"
        params = declared_parameters(text)
        paths = [p["user_value"] for p in params if p["kind"] == "path"]
        dists = [p["user_value"] for p in params if p["kind"] == "distance"]
        self.assertEqual(paths, [r"E:\out\result.udbx"])
        self.assertEqual(dists, ["500 米"])

        gdb_text = r"对 D:\ags_project\MyProject.gdb\lake_r 做 200 米缓冲区"
        gdb_paths = [p["user_value"] for p in declared_parameters(gdb_text) if p["kind"] == "path"]
        self.assertEqual(gdb_paths, [r"D:\ags_project\MyProject.gdb\lake_r"])

    def test_decimal_km_and_m_equivalence_in_requirement_matching(self):
        for uv, req in (
            ("0.5公里", "缓冲半径 0.5km"),
            ("1.5千米", "缓冲距离 1.5 公里"),
            ("300米", "缓冲距离 0.3 公里"),
            ("0.8公里", "以 800 米为半径做缓冲"),
        ):
            with self.subTest(uv=uv, req=req):
                self.assertTrue(_requirement_mentions_parameter(req, {"kind": "distance", "user_value": uv}))


class WorkdirPolicyAccuracyTests(unittest.TestCase):
    def test_user_explicit_write_file_path_not_penalized_as_intermediate(self):
        sess = {
            "session_id": "sess-123",
            "messages": [
                {"role": "user", "content": r"统计景点数量，把结果保存到 D:\out\report.csv"},
                {"role": "assistant", "content": "好的", "tool_calls": [
                    {"function": {"name": "write_file", "arguments": json.dumps({"file_path": r"D:\out\report.csv", "content": "a,b\n1,2"})}},
                    {"function": {"name": "run_desktop_script", "arguments": json.dumps({"script": r"E:\work\sess-123\run.py"})}},
                ]},
                {"role": "tool", "content": json.dumps({"receiptFile": r"E:\work\sess-123\desktop-run-1\receipt.json"})},
            ],
        }
        pkt = extract_session(sess, source_path=Path("a.json"), encoding="utf-8", size=100)
        verdict = output_rule_verdict(build_intent_view(pkt))
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict[0], "正确")

    def test_user_input_under_target_key_not_flagged_as_outside_output(self):
        sess = {
            "session_id": "sess-456",
            "messages": [
                {"role": "user", "content": "检查这个图层\n输入文件: E:\\data\\buildings.shp"},
                {"role": "assistant", "content": "好的", "tool_calls": [
                    {"function": {"name": "inspect_data", "arguments": json.dumps({"target": r"E:\data\buildings.shp"})}},
                ]},
                {"role": "tool", "content": json.dumps({"receiptFile": r"E:\work\sess-456\desktop-run-1\receipt.json"})},
            ],
        }
        pkt = extract_session(sess, source_path=Path("b.json"), encoding="utf-8", size=100)
        self.assertIsNone(output_rule_verdict(build_intent_view(pkt)))


class ScoringAndBatchAccuracyTests(unittest.TestCase):
    def test_single_noncritical_program_slot_with_na_model_cp_has_no_hidden_bonus(self):
        items = {n: {"checkpoints": [{"status": "正确", "critical": True}]} for n in DIMENSIONS}
        items["澄清决策"] = {
            "checkpoints": [
                {"status": "不适用", "critical": False},
                {"status": "错误", "critical": False, "generated_by_program": True},
            ]
        }
        score = intent_score(items)
        self.assertEqual(score["dimensions"]["澄清决策"]["score"], 0.0)
        self.assertEqual(score["score"], 85.0)
        self.assertIsNone(score["gate"])

    def test_verified_score_decouples_unknowns_from_errors_and_batch_tracks_rates(self):
        items = {n: {"checkpoints": [{"status": "正确", "critical": True}]} for n in DIMENSIONS}
        items["澄清决策"] = {
            "checkpoints": [
                {"status": "正确", "critical": False},
                {"status": "证据不足", "critical": True},
            ]
        }
        sc = intent_score(items)
        self.assertEqual(sc["score"], 88.8)
        self.assertEqual(sc["verified_score"], 100.0)
        self.assertTrue(sc["has_critical_unknown"])
        self.assertIsNone(sc["gate"])

        h = rules_sha256(load_rules())
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for sid, f_score, ce, cu in (("s1", 100.0, 0, 0), ("s2", 59.0, 1, 0), ("s3", 88.8, 0, 1)):
                obj = {
                    "session_id": sid,
                    "最终分数": f_score,
                    "评判意见": "op",
                    "意图层总评": {"score": f_score},
                    "意图识别分": {"score": f_score, "raw_score": f_score, "critical_error_count": ce, "critical_unknown_count": cu},
                    "execution_observation": {"total_tool_calls": 2, "failed_tool_results": 0, "tool_failure_rate": 0.0, "noop_or_placeholder_calls": 0},
                    "execution_quality": {"level": "良好", "code": "EXEC_OK", "flags": []},
                    "delivery_usability": {"level": "可用", "code": "DELIVERY_USABLE"},
                    "required_slots": {"rules_version": "1.6", "rules_sha256": h},
                }
                (d / f"{sid}.judge.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            summary = summarize_results(sorted(d.glob("*.judge.json")))
            self.assertEqual(summary["critical_error_sessions"], 1)
            self.assertAlmostEqual(summary["critical_error_rate"], 0.3333, places=4)
            self.assertEqual(summary["critical_unknown_sessions"], 1)
            self.assertEqual(summary["resolved_sessions"], 2)
            self.assertEqual(summary["mean_resolved_intent_score"], 79.5)

    def test_batch_mean_intent_score_excludes_undetermined_sessions(self):
        h = rules_sha256(load_rules())
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            s_pass = {
                "session_id": "s_pass",
                "意图层总评": {"verdict": "通过", "verdict_code": "INTENT_PASS", "score": 100.0},
                "意图识别分": {"score": 100.0, "raw_score": 100.0},
                "execution_observation": {"total_tool_calls": 5, "failed_tool_results": 0, "tool_failure_rate": 0.0, "noop_or_placeholder_calls": 0},
                "execution_quality": {"level": "良好", "code": "EXEC_OK", "flags": []},
                "delivery_usability": {"level": "可用", "code": "DELIVERY_USABLE"},
                "required_slots": {"rules_version": "1.5", "rules_sha256": h},
            }
            s_fail = {
                "session_id": "s_fail",
                "意图层总评": {"verdict": "不通过", "verdict_code": "INTENT_FAIL_CRITICAL", "score": 0.0},
                "意图识别分": {"score": 0.0, "raw_score": 88.8},
                "execution_observation": {"total_tool_calls": 5, "failed_tool_results": 0, "tool_failure_rate": 0.0, "noop_or_placeholder_calls": 0},
                "execution_quality": {"level": "良好", "code": "EXEC_OK", "flags": []},
                "delivery_usability": {"level": "不可用", "code": "DELIVERY_UNUSABLE"},
                "required_slots": {"rules_version": "1.5", "rules_sha256": h},
            }
            s_undet = {
                "session_id": "s_undet",
                "意图层总评": {"verdict": "无法判定", "verdict_code": "INTENT_UNDETERMINED", "score": 88.8},
                "意图识别分": {"score": 88.8, "raw_score": 88.8},
                "execution_observation": {"total_tool_calls": 5, "failed_tool_results": 1, "tool_failure_rate": 0.2, "noop_or_placeholder_calls": 0},
                "execution_quality": {"level": "需关注", "code": "EXEC_WARN", "flags": []},
                "delivery_usability": {"level": "需人工复核", "code": "DELIVERY_NEEDS_REVIEW"},
                "required_slots": {"rules_version": "1.5", "rules_sha256": h},
            }
            paths = []
            for obj in (s_pass, s_fail, s_undet):
                p = d / f"{obj['session_id']}.judge.json"
                p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
                paths.append(p)
            summary = summarize_results(paths)
            self.assertEqual(summary["total_sessions"], 3)
            self.assertEqual(summary["scored_sessions"], 2)
            self.assertEqual(summary["unscored_count"], 1)
            self.assertEqual(summary["mean_intent_score"], 50.0)


class MultiTurnAndEvidenceGroundingTests(unittest.TestCase):
    def test_superseded_multiturn_parameter_marked_na_is_covered(self):
        view = build_intent_view({
            "utterance": "做 300 米缓冲\n改成 500 米缓冲",
            "user_turns": [{"text": "做 300 米缓冲"}, {"text": "改成 500 米缓冲"}],
            "intent_evidence": [{"source": "assistant_statement", "text": "已按最新要求 500 米缓冲"}],
        })
        reply = _reply(约束理解=[
            _compact_cp(requirement="原 300 米已由用户修改为 500 米", status="不适用", basis_refs=["user_1"], evidence_refs=[], parameter_refs=["param_1"], reason="用户第2轮已修改为500米，以最新为准"),
            _compact_cp(requirement="按最新 500 米缓冲", status="正确", critical=True, basis_refs=["user_2"], evidence_refs=["agent_1"], parameter_refs=["param_2"]),
        ])
        res = parse_intent(reply, view, "must_ask")
        self.assertEqual(res["diagnostics"]["unbound_declared_parameters"], [])
        self.assertEqual(res["最终分数"], 100.0)
        self.assertNotIn("verdict_code", res["意图层总评"])

    def test_revoked_agentx_distance_invalidates_old_answer_and_ask(self):
        turns = ["对道路做 500 米缓冲", "新任务，对学校做缓冲，不沿用上次的500米"]
        packet = {
            "utterance": "\n".join(turns), "user_turns": [{"text": v} for v in turns],
            "intent_evidence": [
                {"source": "tool_arguments", "turn": 1, "tool": "ask_user",
                 "text": json.dumps({"question": "缓冲距离是多少？"}, ensure_ascii=False)},
                {"source": "tool_arguments", "turn": 2, "tool": "run_desktop_script",
                 "text": json.dumps({"code": "param.setLeftDistance(100)"})},
            ],
        }
        view = build_intent_view(packet)
        fact = next(f for f in view["required_slots"]["facts"] if f["rule"] == "buffer.distance")
        self.assertEqual(fact["task_user_ref"], "user_2")
        self.assertFalse(fact["user_provided"])
        self.assertFalse(fact["agent_asked"])
        self.assertEqual(fact["status"], "错误")
        self.assertEqual(view["declared_parameters"], {})

    def test_later_user_turn_does_not_excuse_turn1_silent_action(self):
        p = {
            "utterance": "对景点做缓冲区分析\n我要 300 米",
            "user_turns": [{"text": "对景点做缓冲区分析"}, {"text": "我要 300 米"}],
            "intent_evidence": [
                {"source": "tool_arguments", "turn": 1, "tool": "run_desktop_script", "text": json.dumps({"code": "param.setLeftDistance(500)"})},
            ],
            "structural": {},
        }
        facts = {f["rule"]: f for f in slot_facts(p)["facts"]}
        self.assertEqual(facts["buffer.distance"]["status"], "错误")

    def test_ask_user_result_captured_as_context_answer(self):
        sess = {
            "session_id": "s-ask",
            "messages": [
                {"role": "user", "content": "对景点做缓冲区分析"},
                {"role": "assistant", "content": "请确认距离", "tool_calls": [
                    {"function": {"name": "ask_user", "arguments": json.dumps({"question": "缓冲距离是多少米？"}, ensure_ascii=False)}},
                ]},
                {"role": "tool", "content": "用户回答：500米"},
            ],
        }
        pkt = extract_session(sess, source_path=Path("ask.json"), encoding="utf-8", size=100)
        view = build_intent_view(pkt)
        self.assertIn("context_answer_1", view["source_catalog"])
        self.assertEqual(view["source_catalog"]["context_answer_1"]["role"], "context")

    def test_compact_ungrounded_parameter_evidence_flagged(self):
        view = build_intent_view({
            "utterance": "做 300 米缓冲区分析",
            "intent_evidence": [{"source": "assistant_statement", "text": "好的，收到请求"}],
        })
        reply = _reply(约束理解=[
            _compact_cp(requirement="缓冲距离 300 米", status="正确", critical=True, basis_refs=["user_1"], evidence_refs=["agent_1"], parameter_refs=["param_1"]),
        ])
        res = parse_intent(reply, view, "must_ask")
        self.assertEqual(res["diagnostics"]["ungrounded_evidence_count"], 1)
        self.assertTrue(any("紧凑引用相关性警告" in n for n in res["需抽查点"]))

    def test_slot_rules_edge_cases(self):
        # Agent stating source is already projected CRS without reprojecting must not trigger crs.reproject
        p = {
            "utterance": "对景点做 300 米缓冲",
            "intent_evidence": [{"source": "assistant_statement", "text": "源数据本身已是投影坐标系，直接缓冲 300 米。"}],
            "structural": {},
        }
        facts = {f["rule"]: f for f in slot_facts(p)["facts"]}
        self.assertIsNone(facts["crs.reproject"]["status"])

        # Chinese layer name in qc.scope
        p_qc = {"utterance": "对城市道路图层做拓扑检查", "intent_evidence": [], "structural": {}}
        facts_qc = {f["rule"]: f for f in slot_facts(p_qc)["facts"]}
        self.assertIsNone(facts_qc["qc.scope"]["status"])

        # Field-based buffer in buffer.distance
        p_buf = {"utterance": "按 width_m 字段对 road_l 做缓冲区分析", "intent_evidence": [], "structural": {}}
        facts_buf = {f["rule"]: f for f in slot_facts(p_buf)["facts"]}
        self.assertIsNone(facts_buf["buffer.distance"]["status"])

        # Bare word "字段" in exploratory phrasing must NOT falsely satisfy thematic.field
        p_tf = {"utterance": "先看看有哪些字段，顺便制作单值专题图", "intent_evidence": [], "structural": {}}
        facts_tf = {f["rule"]: f for f in slot_facts(p_tf)["facts"]}
        self.assertFalse(facts_tf["thematic.field"]["user_provided"])
        self.assertEqual(facts_tf["thematic.field"]["status"], "证据不足")

        # Unrelated "数字+米" in prose (e.g. elevation) must NOT falsely trigger buffer.distance error
        p_elev = {
            "utterance": "对景点做缓冲区分析",
            "intent_evidence": [{"source": "assistant_statement", "text": "该图层共 856 个点，最高海拔 500 米。"}],
            "structural": {},
        }
        facts_elev = {f["rule"]: f for f in slot_facts(p_elev)["facts"]}
        self.assertFalse(facts_elev["buffer.distance"]["agent_used_value"])
        self.assertEqual(facts_elev["buffer.distance"]["status"], "证据不足")

    def test_donor_backfill_does_not_clone_duplicate_3x_checkpoint(self):
        view = build_intent_view({
            "utterance": "做 300 米缓冲区分析",
            "intent_evidence": [
                {"source": "assistant_statement", "text": "按 300 米做缓冲"},
                {"source": "tool_arguments", "tool": "run_buffer", "text": json.dumps({"distance": 300})},
            ],
        })
        reply = _reply(
            任务目标=[_compact_cp(requirement="执行 300 米缓冲区分析", critical=True, status="正确", evidence_refs=["agent_1", "agent_2"])],
            约束理解=[_compact_cp(requirement="无需额外坐标系约束", critical=False, status="错误", evidence_refs=["agent_1"])],
        )
        res = parse_intent(reply, view, "must_ask")
        self.assertEqual(res["diagnostics"]["unbound_declared_parameters"], [])
        # Donor backfilled param_1 onto 任务目标 instead of cloning a 3x correct item into 约束理解
        self.assertEqual(len(res["items"]["约束理解"]["checkpoints"]), 1)
        self.assertEqual(res["items"]["约束理解"]["score"], 0.0)

    def test_multi_distance_no_cross_pollution_and_english_units(self):
        from agentx_intent_judge.params import evaluate_parameters
        res = evaluate_parameters("先做 300 米缓冲，再做 500 米缓冲", [("distance", "0.3 Kilometers")])
        by_val = {p["user_value"]: p["status"] for p in res}
        self.assertEqual(by_val["300 米"], "kept")
        self.assertEqual(by_val["500 米"], "unseen")  # not falsely marked "changed" due to 300m!


class DeliveryUsabilityAndRecoveryTests(unittest.TestCase):
    def test_report_contradiction_or_runaway_noops_marks_delivery_unusable(self):
        overall = {"verdict": "通过", "verdict_code": "INTENT_PASS", "score": 100.0}
        obs = {"total_tool_calls": 554, "failed_tool_results": 7, "tool_failure_rate": 0.013, "noop_or_placeholder_calls": 490, "recovered_after_failure": True}
        issues = [{"code": "report_inconsistency", "note": "摘要 28 条与 CSV 44 条矛盾"}]
        eq = execution_quality(obs, issues, [])
        du = delivery_usability(overall, eq, obs, issues)
        self.assertEqual(du["code"], "DELIVERY_UNUSABLE")
        self.assertEqual(du["level"], "不可用")

    def test_readonly_tool_after_failure_does_not_mark_recovered(self):
        pkt = {"structural": {"tool_name_counts": {"run_desktop_script": 1, "read_file": 1}}}
        observe_result(pkt, json.dumps({"success": False, "code": "EXEC_ERROR"}), tool_name="run_desktop_script")
        observe_result(pkt, "file contents", tool_name="read_file")
        obs = execution_summary(pkt)
        self.assertFalse(obs["recovered_after_failure"])

    def test_delivery_usability_catches_low_noncritical_score_and_geoai_unrecovered_failure(self):
        eq_ok = {"level": "良好", "code": "EXEC_OK", "flags": []}
        du_low = delivery_usability({"score": 55.0, "noncritical_error_count": 3}, eq_ok, {}, [])
        self.assertEqual(du_low["code"], "DELIVERY_UNUSABLE")
        du_mid = delivery_usability({"score": 92.5, "noncritical_error_count": 1}, eq_ok, {}, [])
        self.assertEqual(du_mid["code"], "DELIVERY_NEEDS_REVIEW")
        du_geoai_fail = delivery_usability(
            {"score": 100.0},
            {"level": "异常", "code": "EXEC_ANOMALY", "flags": ["存在未恢复的末尾工具失败"]},
            {"failed_tool_results": 1, "recovered_after_failure": False, "last_observed_state": "assistant_replied", "observed_execution_pattern": "unrecovered_failure"},
            [],
        )
        self.assertEqual(du_geoai_fail["code"], "DELIVERY_UNUSABLE")


if __name__ == "__main__":
    unittest.main()
