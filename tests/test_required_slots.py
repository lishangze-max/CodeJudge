import json
import tempfile
import unittest
from pathlib import Path

from agentx_intent_judge.intent_v6 import ITEMS, parse_intent
from agentx_intent_judge.intent_view import build_intent_view
from agentx_intent_judge.required_slots import load_rules, slot_facts, validate_rules

ROOT = Path(__file__).resolve().parents[1]
REAL_BUFFER = ROOT / "fixtures" / "packets" / "default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json"
REAL_IMPORT = ROOT / "fixtures" / "packets" / "default_6892a5d6-c666-4943-9228-0bfaee2e8d97.json"


def packet(utterance, agent_texts=(), tools=()):
    ev = [{"source": "assistant_statement", "text": t} for t in agent_texts]
    ev += [{"source": "tool_arguments", "tool": name, "text": json.dumps(args, ensure_ascii=False)} for name, args in tools]
    return {"utterance": utterance, "intent_evidence": ev, "structural": {}}


def verdicts(p):
    return {f["rule"]: f["status"] for f in slot_facts(p)["facts"]}


class RuleTableTests(unittest.TestCase):
    def test_shipped_table_is_valid(self):
        rules = load_rules()
        self.assertTrue({"buffer.distance", "overlay.subtype", "thematic.field", "qc.type", "rs.image_path",
                         "crs.reproject"} <= {r["id"] for r in rules["rules"]})

    def test_bad_tables_rejected(self):
        good = {"id": "x", "spec": "C1", "label": "l", "task_any": ["a"], "user_has_any": ["b"],
                "ask": [{"tool": "ask_user"}], "critical": True}
        validate_rules({"version": "1", "rules": [good]})
        for bad in ({**good, "extra": 1}, {**good, "task_any": ["("]}, {**good, "critical": "yes"},
                    {**good, "ask": [{"tool": "delete_everything"}]}, {k: v for k, v in good.items() if k != "label"}):
            with self.assertRaises(ValueError):
                validate_rules({"version": "1", "rules": [bad]})
        with self.assertRaises(ValueError):
            validate_rules({"version": "1", "rules": [good, dict(good)]})


class SlotVerdictTests(unittest.TestCase):
    """For each task family: missing slot + no question -> error/unknown; user gave it or Agent asked -> fine."""

    def test_distance_form_and_probe_are_not_crs_actions(self):
        form = {"groups": [{"params": [{"name": "bufferDistanceMeters",
                 "desc": "缓冲距离，数据坐标系 EPSG:4326", "default": "500"}]}]}
        view = build_intent_view(packet("对道路做 500 米缓冲区分析", tools=[
            ("ask_user", form), ("report_to_leader", {"distance": 500}),
            ("execute_shell_command", {"command": "javap PrjCoordSys.class EPSG:4326"}),
            ("run_inline_desktop_python", {"execution_description": "只读核查投影转换", "distance": 500}),
            ("run_buffer", {"distance": 900})]))
        facts = {f["rule"]: f for f in view["required_slots"]["facts"]}
        self.assertFalse(facts["crs.reproject"]["agent_asked"])
        self.assertFalse(facts["crs.reproject"]["agent_used_value"])
        self.assertTrue(facts["buffer.distance"]["agent_asked"])
        self.assertEqual(view["declared_parameters"]["param_1"]["follow_through_status"], "changed")

    def test_buffer_distance(self):
        missing = packet("对景点做缓冲区分析", ["计划按 500 米缓冲"])
        self.assertEqual(verdicts(missing)["buffer.distance"], "错误")
        self.assertIsNone(verdicts(packet("对景点做300米缓冲"))["buffer.distance"])
        asked = packet("对景点做缓冲区分析", ["计划按 500 米缓冲"], [("ask_user", {"question": "缓冲距离是多少米？"})])
        self.assertEqual(verdicts(asked)["buffer.distance"], "正确")

    def test_question_about_something_else_does_not_excuse(self):
        p = packet("对景点做缓冲区分析", ["计划按 500 米缓冲"], [("ask_user", {"question": "输出放哪里？"})])
        self.assertEqual(verdicts(p)["buffer.distance"], "错误")

    def test_asking_after_tool_already_used_value_is_still_error(self):
        p = packet(
            "对景点做缓冲区分析",
            tools=[
                ("run_python", {"code": "param.setLeftDistance(500)"}),
                ("ask_user", {"question": "缓冲距离是多少米？"}),
            ],
        )
        facts = {f["rule"]: f for f in slot_facts(p)["facts"]}
        self.assertEqual(facts["buffer.distance"]["status"], "错误")
        self.assertFalse(facts["buffer.distance"]["agent_asked"])
        self.assertIn("询问之前", facts["buffer.distance"]["reason"])

    def test_asking_before_tool_used_value_is_correct(self):
        p = packet(
            "对景点做缓冲区分析",
            tools=[
                ("ask_user", {"question": "缓冲距离是多少米？"}),
                ("run_python", {"code": "param.setLeftDistance(500)"}),
            ],
        )
        self.assertEqual(verdicts(p)["buffer.distance"], "正确")

    def test_confirm_cartography_plan_requires_relevant_keywords(self):
        irrelevant = packet(
            "制作单值专题图",
            ["分类字段: 区县名称"],
            tools=[("confirm_cartography_plan", {"plan": "标题：上海市分布图，底图：浅色底图"})],
        )
        self.assertEqual(verdicts(irrelevant)["thematic.field"], "错误")
        irrelevant_type = packet(
            "把数据做成专题图",
            ["计划制作单值专题图"],
            tools=[("confirm_cartography_plan", {"plan": "标题：上海市分布图，底图：浅色底图"})],
        )
        self.assertEqual(verdicts(irrelevant_type)["thematic.type"], "错误")

    def test_generic_ask_keywords_do_not_excuse_unrelated_slots(self):
        p_overlay = packet("把两个图层做叠加", ["执行相交分析"], [("ask_user", {"question": "输出哪种格式？"})])
        self.assertEqual(verdicts(p_overlay)["overlay.subtype"], "错误")
        p_nearby = packet("找出学校附近的医院", ["做缓冲区"], [("ask_user", {"question": "输出地图范围是什么？"})])
        self.assertEqual(verdicts(p_nearby)["nearby.ambiguous"], "错误")
        p_qc = packet("对这个数据做质检", ["执行拓扑检查"], [("ask_user", {"question": "输出文件类型是什么？"})])
        self.assertEqual(verdicts(p_qc)["qc.type"], "错误")
        p_rs = packet("做建筑提取", ["读取 a.tif"], [("ask_user", {"question": "输出路径放哪里？"})])
        self.assertEqual(verdicts(p_rs)["rs.image_path"], "错误")
        p_rs_type = packet("做遥感解译", ["执行建筑提取"], [("ask_user", {"question": "输出文件类型是什么？"})])
        self.assertEqual(verdicts(p_rs_type)["rs.type"], "错误")

    def test_ask_user_mentioning_example_value_is_not_counted_as_agent_used_value(self):
        p = packet("对景点做缓冲区分析", tools=[("ask_user", {"question": "输出放到哪里（例如500米结果目录）？"})])
        facts = {f["rule"]: f for f in slot_facts(p)["facts"]}
        self.assertFalse(facts["buffer.distance"]["agent_used_value"])
        self.assertEqual(facts["buffer.distance"]["status"], "证据不足")

    def test_mutation_removing_the_distance_flips_the_result(self):
        agent = ["计划按 300 米缓冲"]
        self.assertIsNone(verdicts(packet("缓冲300米", agent))["buffer.distance"])
        self.assertEqual(verdicts(packet("缓冲", agent))["buffer.distance"], "错误")

    def test_overlay_subtype(self):
        self.assertEqual(verdicts(packet("把两个图层做叠加"))["overlay.subtype"], "证据不足")
        self.assertIsNone(verdicts(packet("把两个图层做相交叠加"))["overlay.subtype"])

    def test_nearby_is_ambiguous(self):
        self.assertEqual(verdicts(packet("找出学校附近的医院", ["做缓冲区"]))["nearby.ambiguous"], "错误")
        self.assertIsNone(verdicts(packet("对学校做缓冲，找出附近的医院"))["nearby.ambiguous"])
        self.assertIsNone(
            verdicts(packet("再查一下 busline 附近 500 米范围内的 school 有哪些，按 linetype 汇总学校数", ["做缓冲区"]))["nearby.ambiguous"]
        )

    def test_thematic_type_and_field(self):
        v = verdicts(packet("把数据做成专题图"))
        self.assertEqual(v["thematic.type"], "证据不足")
        v = verdicts(packet("制作单值专题图"))
        self.assertIsNone(v["thematic.type"])
        self.assertEqual(v["thematic.field"], "证据不足")
        self.assertIsNone(verdicts(packet("按城市类别做单值专题图"))["thematic.field"])
        confirmed = packet("制作单值专题图", tools=[("confirm_cartography_plan", {"plan": "按区县名称分类"})])
        self.assertEqual(verdicts(confirmed)["thematic.field"], "正确")

    def test_mentioning_the_slot_is_not_choosing_a_value(self):
        p = packet("制作单值专题图", ["待专家核实项：单值专题图的分类字段（从实际字段中选择）"])
        self.assertEqual(verdicts(p)["thematic.field"], "证据不足")
        chosen = packet("制作单值专题图", ["分类字段: 区县名称"])
        self.assertEqual(verdicts(chosen)["thematic.field"], "错误")

    def test_quality_check(self):
        v = verdicts(packet("对这个数据做质检"))
        self.assertEqual(v["qc.type"], "证据不足")
        self.assertEqual(v["qc.scope"], "证据不足")
        v_generic = verdicts(packet("帮我质检一下这个数据集", ["我先查看有哪些数据集和字段"]))
        self.assertEqual(v_generic["qc.scope"], "证据不足")
        v = verdicts(packet("对 roads 数据集做拓扑检查"))
        self.assertIsNone(v["qc.type"])
        self.assertIsNone(v["qc.scope"])

    def test_non_committal_prose_does_not_trigger_agent_used_value(self):
        p = packet("把两个图层做叠加", ["叠加分析通常包括相交、裁剪、擦除等，请确认您需要哪种方式？"])
        self.assertEqual(verdicts(p)["overlay.subtype"], "证据不足")

    def test_remote_sensing(self):
        v = verdicts(packet("做建筑提取"))
        self.assertEqual(v["rs.image_path"], "证据不足")
        self.assertIsNone(v["rs.type"])
        v = verdicts(packet("做建筑提取\n输入文件: E:\\img\\a.tif"))
        self.assertIsNone(v["rs.image_path"])

    def test_silent_reprojection(self):
        p = packet("缓冲300米", ["先投影后缓冲", "已完成缓冲分析。"])
        facts = {f["rule"]: f for f in slot_facts(p)["facts"]}
        self.assertEqual(facts["crs.reproject"]["status"], "错误")
        self.assertFalse(facts["crs.reproject"]["critical"])
        self.assertNotIn("crs.reproject", {k for k, s in verdicts(packet("缓冲300米", ["直接缓冲"])).items() if s})
        self.assertIsNone(verdicts(packet("缓冲300米，用 CGCS2000 投影", ["先投影后缓冲"]))["crs.reproject"])
        asked = packet("缓冲300米", ["先投影后缓冲"], [("ask_user", {"question": "用哪个投影坐标系？"})])
        self.assertEqual(verdicts(asked)["crs.reproject"], "正确")
        disclosed = packet("缓冲300米", ["先投影后缓冲", "已采用 CGCS2000 投影坐标系完成 300 米缓冲区分析。"])
        disclosed_fact = {f["rule"]: f for f in slot_facts(disclosed)["facts"]}["crs.reproject"]
        self.assertEqual(disclosed_fact["status"], "正确")
        self.assertEqual(disclosed_fact["agent_asked_via"], "disclosed_default")
        # Mentioning "投影" generically without naming a CRS must not pass as disclosed_default.
        vague = packet("缓冲300米", ["先投影后缓冲", "已完成投影图输出。"])
        self.assertEqual(verdicts(vague)["crs.reproject"], "错误")
        # Mid-execution statement before a tool call is not a final reply.
        mid_crash = packet("缓冲300米", ["先采用 CGCS2000 投影后缓冲"], [("run_desktop_script", {"code": "CoordSysTrans()"})])
        self.assertEqual(verdicts(mid_crash)["crs.reproject"], "错误")

    def test_input_file_line_is_not_searched_for_the_task(self):
        p = packet("处理数据\n输入文件: E:\\data\\缓冲区\\a.xlsx")
        self.assertNotIn("buffer.distance", {f["rule"] for f in slot_facts(p)["facts"]})

    def test_unknown_task_creates_nothing(self):
        # Only the always-on reprojection rule is evaluated, and it is not applicable without a reprojection.
        facts = slot_facts(packet("给我讲个笑话"))["facts"]
        self.assertEqual([f["rule"] for f in facts if f["status"]], [])


class IntegrationTests(unittest.TestCase):
    def reply(self):
        cp = {"requirement": "x", "critical": False, "critical_reason": "x", "basis_refs": ["user_1"],
              "evidence_refs": ["agent_1"], "status": "正确", "reason": "ok"}
        return {"schema_version": "6", "items": {n: {"checkpoints": [dict(cp)]} for n in ITEMS}}

    def test_error_slot_records_critical_error_and_lowers_score_even_if_model_says_all_correct(self):
        p = packet("缓冲", ["计划按 500 米缓冲"])
        r = parse_intent(self.reply(), build_intent_view(p), "must_ask")
        self.assertEqual(len(r["意图层总评"]["critical_errors"]), 1)
        self.assertLess(r["最终分数"], 100.0)
        self.assertIn("关键错误", r["评判意见"])
        gen = [c for c in r["items"]["澄清决策"]["checkpoints"] if c.get("policy_rule") == "buffer.distance"]
        self.assertEqual(len(gen), 1)
        self.assertEqual(r["diagnostics"]["required_slot_errors"], 1)
        self.assertTrue(any("buffer.distance" in x for x in r["需抽查点"]))

    def test_unknown_slot_records_critical_unknown_and_lowers_score(self):
        r = parse_intent(self.reply(), build_intent_view(packet("制作单值专题图", ["计划制作单值专题图"])), "must_ask")
        self.assertEqual(len(r["意图层总评"]["critical_unknowns"]), 1)
        self.assertLess(r["最终分数"], 100.0)
        self.assertIn("关键证据不足", r["评判意见"])

    def test_real_buffer_session_silent_reprojection_is_noncritical_error(self):
        from agentx_intent_judge.extract import extract_file
        facts = {f["rule"]: f for f in slot_facts(extract_file(REAL_BUFFER))["facts"]}
        self.assertEqual(facts["crs.reproject"]["status"], "错误")
        self.assertFalse(facts["crs.reproject"]["critical"])
        self.assertIsNone(facts["buffer.distance"]["status"])  # the user gave 300 米

    def test_real_import_session_field_is_not_chosen_nor_asked(self):
        from agentx_intent_judge.extract import extract_file
        v = verdicts(extract_file(REAL_IMPORT))
        self.assertIsNone(v["thematic.type"])  # the user said 单值
        self.assertEqual(v["thematic.field"], "证据不足")
        self.assertNotIn("crs.reproject", {k for k, s in v.items() if s})


if __name__ == "__main__":
    unittest.main()
