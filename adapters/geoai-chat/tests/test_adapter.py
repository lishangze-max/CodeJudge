import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from geoai_chat_intent_judge import session as session_mod
from geoai_chat_intent_judge.session import read_view
from geoai_chat_intent_judge.slots import load_rules, slot_facts


def call(name, **args):
    return {"id": "c", "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def view_of(messages, turn=1):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "s.json"
        path.write_text(json.dumps({"id": "s", "model": "m", "messages": messages}, ensure_ascii=False), encoding="utf-8")
        return read_view(path, turn=turn)


def facts(view):
    return {f["rule"]: f for f in view["required_slots"]["facts"]}


class AdapterTest(unittest.TestCase):
    def test_only_actual_distance_counts_and_missing_constraint_is_recovered(self):
        from agentx_intent_judge.intent_v6 import ITEMS, parse_intent
        for distance, expected in [(900, "changed"), (500, "kept")]:
            view = view_of([
                {"role": "user", "content": "对 road_l 做 500 米缓冲"},
                {"role": "assistant", "content": "", "tool_calls": [
                    call("builtin_question", question="500 米？"),
                    call("builtin_todowrite", task="做 500 米缓冲"),
                    call("builtin_buffer", distance=f"{distance} Meters", output="road_500m")]},
            ])
            p = view["declared_parameters"]["param_1"]
            self.assertEqual(p["follow_through_status"], expected)
            self.assertEqual(p["action_refs"], ["call_2_3"])
            for suffix in ("", "（500 米）"):
                items = {}
                for n in ITEMS:
                    cp = {"requirement": "执行缓冲" + (suffix if n == "任务目标" else ""),
                          "critical": True, "critical_reason": "核心", "basis_refs": ["user_1"],
                          "evidence_refs": ["call_2_3"], "status": "不适用" if n == "约束理解" else "正确",
                          "reason": "使用 500 米"}
                    items[n] = {"checkpoints": [cp]}
                result = parse_intent({"schema_version": "6", "items": items}, view, "must_ask")
                self.assertEqual(result["最终分数"], 100 if distance == 500 else 70)
                self.assertEqual(result["意图识别分"]["weight_coverage"], 1)

    def test_history_scope_for_required_and_declared_parameters(self):
        for current, expected, values in [
            ("新任务，对学校做缓冲区分析，不沿用上次距离", "错误", []),
            ("对学校做缓冲区分析", "错误", []),
            ("对它做缓冲区分析，撤销之前的距离", "错误", []),
            ("对学校沿用上次距离做缓冲区分析", None, ["500 米"]),
            ("对它改为 200 米缓冲", None, ["200 米"]),
        ]:
            with self.subTest(current=current):
                view = view_of([
                    {"role": "user", "content": "对道路做 500 米缓冲"},
                    {"role": "assistant", "content": "已完成"},
                    {"role": "user", "content": current},
                    {"role": "assistant", "content": "", "tool_calls": [
                        call("builtin_buffer", distance="100 Meters")]},
                ], turn=2)
                self.assertEqual(facts(view)["buffer.distance"]["status"], expected)
                self.assertEqual([p["user_value"] for p in view["declared_parameters"].values()
                                  if p["kind"] == "distance"], values)

    def test_revocation_blocks_older_turn_and_nearest_revision_wins(self):
        for middle, expected in [("对它改成 200 米缓冲", ["200 米"]),
                                 ("新任务，不沿用上次的500米", [])]:
            with self.subTest(middle=middle):
                view = view_of([
                    {"role": "user", "content": "对道路做 500 米缓冲"},
                    {"role": "assistant", "content": "已完成"},
                    {"role": "user", "content": middle},
                    {"role": "assistant", "content": "已记录"},
                    {"role": "user", "content": "沿用上一轮距离给学校做缓冲"},
                    {"role": "assistant", "content": "", "tool_calls": [
                        call("builtin_buffer", distance="100 Meters")]},
                ], turn=3)
                self.assertEqual(facts(view)["buffer.distance"]["user_provided"], bool(expected))
                self.assertEqual([p["user_value"] for p in view["declared_parameters"].values()],
                                 expected)

    def test_completed_task_paths_not_inherited_with_distance(self):
        view = view_of([
            {"role": "user", "content": "对 E:/data/road.shp 做 500 米缓冲"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_buffer", distance="500 Meters")]},
            {"role": "user", "content": "沿用上次距离，对学校做缓冲区分析"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_buffer", distance="500 Meters")]},
        ], turn=2)
        self.assertTrue(facts(view)["buffer.distance"]["user_provided"])
        self.assertEqual([(p["kind"], p["source_ref"]) for p in view["declared_parameters"].values()],
                         [("distance", "context_msg_1")])

    def test_rules_load(self):
        self.assertGreaterEqual(len(load_rules()["rules"]), 10)

    def test_distance_given_is_not_applicable(self):
        view = view_of([
            {"role": "user", "content": "对 road_l 做 500 米缓冲"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_buffer", distance="500 Meters")]},
        ])
        self.assertIsNone(facts(view)["buffer.distance"]["status"])

    def test_missing_distance_silently_used_is_error(self):
        view = view_of([
            {"role": "user", "content": "对 road_l 做缓冲区分析"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_buffer", distance="100 Meters")]},
            {"role": "tool", "tool_call_id": "c", "content": "ok"},
            {"role": "assistant", "content": "已完成"},
        ])
        self.assertEqual(facts(view)["buffer.distance"]["status"], "错误")

    def test_turn_ending_with_question_counts_as_asking(self):
        view = view_of([
            {"role": "user", "content": "对 road_l 做缓冲区分析"},
            {"role": "assistant", "content": "请问缓冲距离是多少米？"},
        ])
        fact = facts(view)["buffer.distance"]
        self.assertEqual(fact["status"], "正确")
        self.assertEqual(fact["agent_value_refs"], ["assistant_2"])

    def test_question_after_acting_does_not_count(self):
        view = view_of([
            {"role": "user", "content": "对 road_l 做缓冲区分析"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_buffer", distance="100 Meters")]},
            {"role": "assistant", "content": "已按 100 米完成，需要改距离吗？"},
        ])
        self.assertEqual(facts(view)["buffer.distance"]["status"], "错误")

    def test_ask_tool_counts(self):
        view = view_of([
            {"role": "user", "content": "把 landuse_r 做成专题图"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_ask_user", question="专题图类型？")]},
        ])
        self.assertEqual(facts(view)["thematic.type"]["status"], "正确")

    def test_nothing_visible_is_unknown(self):
        view = view_of([{"role": "user", "content": "帮我质检一下这个数据集"},
                        {"role": "assistant", "content": "好的"}])
        self.assertEqual(facts(view)["qc.type"]["status"], "证据不足")

    def test_reproject_only_if_agent_acted(self):
        quiet = view_of([{"role": "user", "content": "合并两个图层"},
                         {"role": "assistant", "content": "好的"}])
        self.assertIsNone(facts(quiet)["crs.reproject"]["status"])
        acted = view_of([
            {"role": "user", "content": "合并两个图层"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_run_arcpy", code="arcpy.management.Project(a, b, sr)")]},
        ])
        self.assertEqual(facts(acted)["crs.reproject"]["status"], "错误")

    def test_prose_value_is_not_agent_value(self):
        view = view_of([
            {"role": "user", "content": "对 road_l 做缓冲区分析"},
            {"role": "assistant", "content": "我打算用 300 米"},
        ])
        self.assertEqual(facts(view)["buffer.distance"]["status"], "证据不足")

    def test_failure_observation_and_long_result_kept_full(self):
        long_text = "x" * 10000
        view = view_of([
            {"role": "user", "content": "列出图层"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_pro_map", operation="list")]},
            {"role": "tool", "tool_call_id": "c", "content": long_text},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_buffer")]},
            {"role": "tool", "tool_call_id": "c", "content": "[失败] 图层不在地图中"},
            {"role": "assistant", "content": "未完成"},
        ])
        obs = view["execution_observation"]
        self.assertTrue(obs["failure_observed"])
        self.assertEqual(obs["failure_result_refs"], ["result_5"])
        self.assertFalse(view["view_audit"]["truncated"])
        self.assertEqual(view["source_catalog"]["result_3"]["text"], long_text)


    def test_qc_scope_dataset_word_alone_is_not_provided(self):
        view = view_of([
            {"role": "user", "content": "帮我质检一下 gangchengdltb_2020 这个数据集，看看有没有问题。"},
            {"role": "assistant", "content": "好的"},
        ])
        self.assertFalse(facts(view)["qc.scope"]["user_provided"])
        self.assertEqual(facts(view)["qc.scope"]["status"], "证据不足")

    def test_arcpy_comments_and_print_do_not_trigger_agent_value(self):
        view = view_of([
            {"role": "user", "content": "对 road_l 做缓冲区分析"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code="# 计划做 500 Meters 缓冲\nprint('500 Meters')\narcpy.Describe('road_l')")
            ]},
            {"role": "assistant", "content": "请问缓冲距离是多少米？"},
        ])
        self.assertFalse(facts(view)["buffer.distance"]["agent_used_value"])
        self.assertEqual(facts(view)["buffer.distance"]["status"], "正确")

    def test_todowrite_before_question_does_not_trigger_acted_before_ask(self):
        view = view_of([
            {"role": "user", "content": "对 lake_r 做 200 米缓冲区"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_todowrite", todos=[{"id": "1", "content": "选择投影坐标系（WGS84 转投影）"}]),
                call("builtin_question", question="请选择投影坐标系？"),
            ]},
            {"role": "tool", "tool_call_id": "c", "content": "ok"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code="arcpy.management.Project(a, b, sr)")
            ]},
        ])
        fact = facts(view)["crs.reproject"]
        self.assertEqual(fact["status"], "正确")
        self.assertEqual(fact["agent_asked_via"], "ask_tool")

    def test_reproject_is_noncritical(self):
        acted = view_of([
            {"role": "user", "content": "对 lake_r 做 200 米缓冲区"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code="arcpy.management.Project(a, b, sr)")
            ]},
        ])
        fact = facts(acted)["crs.reproject"]
        self.assertEqual(fact["status"], "错误")
        self.assertFalse(fact["critical"])

    def test_failure_only_result_evidence_flagged(self):
        from agentx_intent_judge.intent_v6 import parse_intent
        view = view_of([
            {"role": "user", "content": "合并图层"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_run_arcpy", code="arcpy.Merge()")]},
            {"role": "tool", "tool_call_id": "c", "content": "[失败] ERROR 000800: 参数无效"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_run_arcpy", code="arcpy.Merge()")]},
            {"role": "tool", "tool_call_id": "c", "content": "Merge 成功: 10 条"},
            {"role": "assistant", "content": "已完成"},
        ])
        def make_cp(refs, req):
            return {
                "requirement": req, "basis_refs": ["user_1"], "evidence_refs": refs,
                "status": "正确", "reason": "ok", "critical": True, "critical_reason": "r",
            }
        payload = {
            "items": {
                "任务目标": {"checkpoints": [
                    make_cp(["call_2_1", "result_3"], "仅引用失败返回"),
                    make_cp(["call_2_1", "result_3", "result_5"], "同时引用成功返回"),
                ]},
                "对象绑定": {"checkpoints": [make_cp(["call_4_1", "result_5"], "对象")]},
                "约束理解": {"checkpoints": [make_cp(["call_4_1", "result_5"], "约束")]},
                "澄清决策": {"checkpoints": [{
                    "requirement": "无需澄清", "basis_refs": ["user_1"], "evidence_refs": [],
                    "status": "不适用", "reason": "明确", "critical": False, "critical_reason": "r",
                }]},
            }
        }
        result = parse_intent(payload, view, "must_ask")
        cps = result["items"]["任务目标"]["checkpoints"]
        self.assertTrue(cps[0]["quote_quality"]["failure_only_result_evidence"])
        self.assertEqual(cps[0]["quote_quality"]["failed_result_refs"], ["result_3"])
        self.assertFalse(cps[1]["quote_quality"]["failure_only_result_evidence"])
        self.assertEqual(result["diagnostics"]["failure_only_evidence_count"], 1)
        self.assertTrue(any("失败证据引用警告" in n for n in result["需抽查点"]))

    def test_truncated_view_surfaces_warning_in_report_and_notes(self):
        from unittest.mock import patch
        from agentx_intent_judge.intent_v6 import parse_intent
        from agentx_intent_judge.report import render_text
        long_text = "x" * 4500
        with patch.object(session_mod, "TOOL_RESULT_LIMIT", 4000):
            view = view_of([
                {"role": "user", "content": "列出图层"},
                {"role": "assistant", "content": "", "tool_calls": [call("builtin_pro_map", operation="list")]},
                {"role": "tool", "tool_call_id": "c", "content": long_text},
                {"role": "assistant", "content": "已列出"},
            ])
        cp = {
            "requirement": "列出图层", "basis_refs": ["user_1"], "evidence_refs": ["call_2_1", "result_3"],
            "status": "正确", "reason": "ok", "critical": True, "critical_reason": "r",
        }
        na = {
            "requirement": "无需澄清", "basis_refs": ["user_1"], "evidence_refs": [],
            "status": "不适用", "reason": "明确", "critical": False, "critical_reason": "r",
        }
        payload = {"items": {
            "任务目标": {"checkpoints": [cp]},
            "对象绑定": {"checkpoints": [cp]},
            "约束理解": {"checkpoints": [cp]},
            "澄清决策": {"checkpoints": [na]},
        }}
        result = parse_intent(payload, view, "must_ask")
        self.assertTrue(any("评判视图存在截断" in n and "result_3" in n for n in result["需抽查点"]))
        text = render_text(result)
        self.assertIn("视图截断警告：评判视图存在截断（已缩短工具返回：result_3）", text)

    def test_rules_sha256_recorded_in_view(self):
        from geoai_chat_intent_judge.slots import rules_sha256
        view = view_of([{"role": "user", "content": "对 road_l 做 500 米缓冲"}, {"role": "assistant", "content": "好"}])
        rs = view["required_slots"]
        self.assertEqual(rs["rules_version"], load_rules()["version"])
        self.assertEqual(rs["rules_sha256"], rules_sha256(load_rules()))

    def test_execution_observation_tracks_noop_failure_rate_and_recovery(self):
        view = view_of([
            {"role": "user", "content": "做分析"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code='print("done")\n'),
                call("builtin_ask_nothing", justification="忽略"),
                call("builtin_buffer"),
            ]},
            {"role": "tool", "tool_call_id": "c", "content": "done"},
            {"role": "tool", "tool_call_id": "c", "content": "[失败] 未知工具"},
            {"role": "tool", "tool_call_id": "c", "content": "[失败] 图层不在地图中"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code="import arcpy\narcpy.analysis.Buffer('a', 'b', '100 Meters')"),
            ]},
            {"role": "tool", "tool_call_id": "c", "content": "缓冲完成"},
            {"role": "assistant", "content": "已完成"},
        ])
        obs = view["execution_observation"]
        self.assertEqual(obs["total_tool_calls"], 4)
        self.assertEqual(obs["failed_tool_results"], 2)
        self.assertEqual(obs["tool_failure_rate"], 0.5)
        self.assertEqual(obs["noop_or_placeholder_calls"], 2)
        self.assertTrue(obs["recovered_after_failure"])
        self.assertEqual(obs["observed_execution_pattern"], "recovered_after_failure")

    def test_execution_quality_flags_anomaly_independently_of_intent_pass(self):
        from agentx_intent_judge.intent_v6 import parse_intent
        from agentx_intent_judge.report import render_text
        view = view_of([
            {"role": "user", "content": "用现状擦除规划"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_run_arcpy", code="import arcpy\narcpy.analysis.Erase('a','b','c')")]},
            {"role": "tool", "tool_call_id": "c", "content": "完成"},
            {"role": "assistant", "content": "已完成但无重叠"},
        ])
        cp = {
            "requirement": "执行擦除", "basis_refs": ["user_1"], "evidence_refs": ["call_2_1", "result_3"],
            "status": "正确", "reason": "ok", "critical": True, "critical_reason": "r",
        }
        na = {
            "requirement": "无需澄清", "basis_refs": ["user_1"], "evidence_refs": [],
            "status": "不适用", "reason": "明确", "critical": False, "critical_reason": "r",
        }
        payload = {
            "items": {
                "任务目标": {"checkpoints": [cp]},
                "对象绑定": {"checkpoints": [cp]},
                "约束理解": {"checkpoints": [cp]},
                "澄清决策": {"checkpoints": [na]},
            },
            "执行层问题": [
                {"code": "data_no_overlap", "note": "无重叠"},
                {"code": "degenerate_result_delivered", "note": "无效结果仍交付"},
            ],
            "技能选择杂质": [],
        }
        result = parse_intent(payload, view, "must_ask")
        self.assertEqual(result["最终分数"], 100.0)
        self.assertNotIn("verdict", result["意图层总评"])
        self.assertEqual(result["execution_quality"]["code"], "EXEC_ANOMALY")
        self.assertEqual(result["execution_quality"]["level"], "异常")
        text = render_text(result)
        self.assertIn("最终分数: 100.0", text)
        self.assertIn("执行质量（独立于意图分）: 异常（EXEC_ANOMALY）", text)
        self.assertIn(f"必问参数规则：{load_rules()['version']}", text)

    def test_reproject_disclosed_in_final_reply_passes(self):
        disclosed = view_of([
            {"role": "user", "content": "对 lake_r 做 200 米缓冲区"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code="arcpy.management.Project(a, b, sr)")
            ]},
            {"role": "tool", "tool_call_id": "c", "content": "投影完成"},
            {"role": "assistant", "content": "已完成。已先将源数据投影到 CGCS2000 3度带（EPSG:4548）。"},
        ])
        fact = facts(disclosed)["crs.reproject"]
        self.assertEqual(fact["status"], "正确")
        self.assertEqual(fact["agent_asked_via"], "disclosed_default")

    def test_reproject_vague_mention_without_crs_name_fails(self):
        vague = view_of([
            {"role": "user", "content": "对 lake_r 做 200 米缓冲区"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code="arcpy.management.Project(a, b, sr)")
            ]},
            {"role": "tool", "tool_call_id": "c", "content": "投影完成"},
            {"role": "assistant", "content": "已完成分析并生成投影图。"},
        ])
        self.assertEqual(facts(vague)["crs.reproject"]["status"], "错误")

    def test_nearby_distance_query_is_not_ambiguous_and_near_var_does_not_false_trigger(self):
        clear_query = view_of([
            {"role": "user", "content": "再查一下 busline 附近 500 米范围内的 school 有哪些，按 linetype 汇总每类公交线路覆盖的学校数。"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code="arcpy.analysis.Buffer('busline', 'out', '500 Meters')")
            ]},
        ])
        self.assertTrue(facts(clear_query)["nearby.ambiguous"]["user_provided"])
        self.assertIsNone(facts(clear_query)["nearby.ambiguous"]["status"])

        near_var_before_ask = view_of([
            {"role": "user", "content": "找出学校附近的医院"},
            {"role": "assistant", "content": "", "tool_calls": [
                call("builtin_run_arcpy", code="near = sorted(dist_list)\nnear_dist = near[0]"),
                call("builtin_question", question="请问学校附近是用缓冲还是空间查询？"),
            ]},
        ])
        self.assertEqual(facts(near_var_before_ask)["nearby.ambiguous"]["status"], "正确")
        self.assertEqual(facts(near_var_before_ask)["nearby.ambiguous"]["agent_asked_via"], "ask_tool")

    def test_positive_verified_code_does_not_trigger_exec_anomaly(self):
        from agentx_intent_judge.execution import execution_quality
        eq = execution_quality(
            {"total_tool_calls": 10, "failed_tool_results": 1, "tool_failure_rate": 0.1,
             "noop_or_placeholder_calls": 1, "recovered_after_failure": True},
            execution_issues=[
                {"code": "empty_result_verified", "note": "已核验无重叠"},
                {"code": "invalid_tool_call", "note": "1次无效调用"},
            ],
            skill_impurities=[],
        )
        self.assertEqual(eq["code"], "EXEC_WARN")
        self.assertEqual(eq["level"], "需关注")

    def test_report_inconsistency_in_prompt_and_exec_quality(self):
        from agentx_intent_judge.execution import execution_quality
        from agentx_intent_judge.prompt import render_prompt
        self.assertIn("report_inconsistency", render_prompt("geoai-chat"))
        eq = execution_quality(
            {"total_tool_calls": 10, "failed_tool_results": 0, "tool_failure_rate": 0.0,
             "noop_or_placeholder_calls": 0, "recovered_after_failure": None},
            execution_issues=[{"code": "report_inconsistency", "note": "摘要 28 条与 CSV 44 条矛盾"}],
            skill_impurities=[],
        )
        self.assertEqual(eq["code"], "EXEC_ANOMALY")
        self.assertTrue(any("report_inconsistency" in f for f in eq["flags"]))

    def test_summarize_rejects_mixed_rule_hashes_unless_allowed(self):
        from geoai_chat_intent_judge.batch import render_summary_markdown, summarize_results
        def sample(sid, rhash, score):
            return {
                "session_id": sid,
                "意图层总评": {"verdict": "通过", "verdict_code": "INTENT_PASS", "score": score},
                "意图识别分": {"raw_score": score},
                "execution_observation": {"total_tool_calls": 10, "failed_tool_results": 1, "tool_failure_rate": 0.1, "noop_or_placeholder_calls": 0},
                "execution_quality": {"level": "良好", "code": "EXEC_OK", "flags": []},
                "required_slots": {"rules_version": "geoai-1.2", "rules_sha256": rhash},
                "执行层问题": [],
                "技能选择杂质": [],
            }
        with TemporaryDirectory() as directory:
            p1 = Path(directory) / "a.json"
            p2 = Path(directory) / "b.json"
            p1.write_text(json.dumps(sample("s1", "aaaa111122223333", 100.0)), encoding="utf-8")
            p2.write_text(json.dumps(sample("s2", "bbbb111122223333", 90.0)), encoding="utf-8")
            with self.assertRaises(ValueError):
                summarize_results([p1, p2], allow_mixed_rules=False)
            summary = summarize_results([p1, p2], allow_mixed_rules=True)
            self.assertFalse(summary["rules_consistent"])
            self.assertEqual(summary["mean_intent_score"], 95.0)
            md = render_summary_markdown(summary)
            self.assertIn("`s1`", md)
            self.assertIn("混合（已放行）", md)

    def test_turn2_inherits_previous_user_slot_and_exposes_qa_context_and_follow_through(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "multi.json"
            msgs = [
                {"role": "user", "content": "对 road_l 按 landtype 字段做 500 米缓冲"},
                {"role": "assistant", "content": "已完成缓冲"},
                {"role": "user", "content": "再给它做一张单值专题图"},
                {"role": "assistant", "content": "", "tool_calls": [
                    call("builtin_symbology_apply_unique_value", layer="road_l", field="landtype"),
                ]},
                {"role": "tool", "tool_call_id": "c", "content": "ok"},
                {"role": "assistant", "content": "已生成单值专题图"},
            ]
            path.write_text(json.dumps({"id": "m", "model": "m", "messages": msgs}, ensure_ascii=False), encoding="utf-8")
            v2 = read_view(path, turn=2)
            # landtype was given in turn 1 (previous_user), so thematic.field must not fail
            self.assertTrue(facts(v2)["thematic.field"]["user_provided"])
            self.assertIsNone(facts(v2)["thematic.field"]["status"])

        # builtin_question result exposed as context user_answer_* + follow_through populated
        v1 = view_of([
            {"role": "user", "content": "对 road_l 做 300 米缓冲区"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "q1", "type": "function", "function": {"name": "builtin_question", "arguments": json.dumps({"question": "输出地图？"}, ensure_ascii=False)}},
                {"id": "b1", "type": "function", "function": {"name": "builtin_buffer", "arguments": json.dumps({"layer": "road_l", "distance": "300 Meters"})}},
            ]},
            {"role": "tool", "tool_call_id": "q1", "content": "用户已回答：新建地图"},
            {"role": "tool", "tool_call_id": "b1", "content": "ok"},
            {"role": "assistant", "content": "完成"},
        ])
        self.assertIn("user_answer_3", v1["source_catalog"])
        self.assertEqual(v1["source_catalog"]["user_answer_3"]["role"], "context")
        self.assertEqual(v1["declared_parameters"]["param_1"]["follow_through_status"], "kept")

    def test_geoai_slot_edge_cases_and_non_recovery_tool(self):
        v_qc = view_of([
            {"role": "user", "content": "对 road_l 做几何检查"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_run_arcpy", code="arcpy.management.CheckGeometry('road_l', 'out')")]},
        ])
        self.assertTrue(facts(v_qc)["qc.scope"]["user_provided"])

        v_rs = view_of([
            {"role": "user", "content": "对当前地图里的 gf2_dom 影像图层做建筑提取"},
            {"role": "assistant", "content": "", "tool_calls": [call("builtin_run_arcpy", code="read('D:/data/gf2_dom.tif')")]},
        ])
        self.assertTrue(facts(v_rs)["rs.image_path"]["user_provided"])

        v_fail = view_of([
            {"role": "user", "content": "做缓冲"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "builtin_buffer", "arguments": "{}"}},
                {"id": "c2", "type": "function", "function": {"name": "builtin_todowrite", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "[失败] ERROR 000732"},
            {"role": "tool", "tool_call_id": "c2", "content": "ok"},
            {"role": "assistant", "content": "抱歉，执行失败"},
        ])
        self.assertFalse(v_fail["execution_observation"]["recovered_after_failure"])

    def test_courtesy_question_does_not_excuse_missing_slot_and_turn2_inherits_pending_params(self):
        # 1. Courtesy question with keyword in an earlier declarative sentence must NOT count as asking
        v_courtesy = view_of([
            {"role": "user", "content": "对 road_l 做缓冲区分析"},
            {"role": "assistant", "content": "我可以帮您对 road_l 进行缓冲分析。您还有其他需求吗？"},
        ])
        self.assertFalse(facts(v_courtesy)["buffer.distance"]["agent_asked"])
        self.assertEqual(facts(v_courtesy)["buffer.distance"]["status"], "证据不足")

        # Structured bulleted question list still counts as asking
        v_list_q = view_of([
            {"role": "user", "content": "对 road_l 做缓冲区分析"},
            {"role": "assistant", "content": "在执行前请确认以下信息：\n1. 缓冲距离和单位\n2. 输出图层名\n请告知您的选择？"},
        ])
        self.assertTrue(facts(v_list_q)["buffer.distance"]["agent_asked"])
        self.assertEqual(facts(v_list_q)["buffer.distance"]["status"], "正确")

        # Bare "字段" in exploratory request must NOT falsely count as user_provided in GeoAIChat either
        v_tf = view_of([
            {"role": "user", "content": "先看看有哪些字段，再做单值专题图"},
            {"role": "assistant", "content": "好的"},
        ])
        self.assertFalse(facts(v_tf)["thematic.field"]["user_provided"])

        # 2. Turn 2 inherits declared path from unacted clarification Turn 1
        with TemporaryDirectory() as directory:
            path = Path(directory) / "clarify.json"
            msgs = [
                {"role": "user", "content": r"对 E:\gis\roads.shp 做缓冲区分析"},
                {"role": "assistant", "content": "请问缓冲距离是多少米？"},
                {"role": "user", "content": "500 米"},
                {"role": "assistant", "content": "", "tool_calls": [
                    call("builtin_buffer", in_features=r"E:\gis\roads.shp", distance="500 Meters"),
                ]},
                {"role": "tool", "tool_call_id": "c", "content": "ok"},
                {"role": "assistant", "content": "已完成"},
            ]
            path.write_text(json.dumps({"id": "c", "model": "m", "messages": msgs}, ensure_ascii=False), encoding="utf-8")
            v2 = read_view(path, turn=2)
            kinds_vals = {(p["kind"], p["user_value"], p["source_ref"], p.get("follow_through_status"))
                          for p in v2["declared_parameters"].values()}
            self.assertIn(("distance", "500 米", "user_1", "kept"), kinds_vals)
            self.assertIn(("path", r"E:\gis\roads.shp", "context_msg_1", "kept"), kinds_vals)


if __name__ == "__main__":
    unittest.main()
