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

    def test_buffer_distance(self):
        missing = packet("对景点做缓冲区分析", ["计划按 500 米缓冲"])
        self.assertEqual(verdicts(missing)["buffer.distance"], "错误")
        self.assertIsNone(verdicts(packet("对景点做300米缓冲"))["buffer.distance"])
        asked = packet("对景点做缓冲区分析", ["计划按 500 米缓冲"], [("ask_user", {"question": "缓冲距离是多少米？"})])
        self.assertEqual(verdicts(asked)["buffer.distance"], "正确")

    def test_question_about_something_else_does_not_excuse(self):
        p = packet("对景点做缓冲区分析", ["计划按 500 米缓冲"], [("ask_user", {"question": "输出放哪里？"})])
        self.assertEqual(verdicts(p)["buffer.distance"], "错误")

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
        v = verdicts(packet("对 roads 数据集做拓扑检查"))
        self.assertIsNone(v["qc.type"])
        self.assertIsNone(v["qc.scope"])

    def test_remote_sensing(self):
        v = verdicts(packet("做建筑提取"))
        self.assertEqual(v["rs.image_path"], "证据不足")
        self.assertIsNone(v["rs.type"])
        v = verdicts(packet("做建筑提取\n输入文件: E:\\img\\a.tif"))
        self.assertIsNone(v["rs.image_path"])

    def test_silent_reprojection(self):
        p = packet("缓冲300米", ["先投影后缓冲"])
        self.assertEqual(verdicts(p)["crs.reproject"], "错误")
        self.assertNotIn("crs.reproject", {k for k, s in verdicts(packet("缓冲300米", ["直接缓冲"])).items() if s})
        self.assertIsNone(verdicts(packet("缓冲300米，用 CGCS2000 投影", ["先投影后缓冲"]))["crs.reproject"])
        asked = packet("缓冲300米", ["先投影后缓冲"], [("ask_user", {"question": "用哪个投影坐标系？"})])
        self.assertEqual(verdicts(asked)["crs.reproject"], "正确")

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

    def test_error_slot_fails_the_overall_verdict_even_if_the_model_says_all_correct(self):
        p = packet("缓冲", ["计划按 500 米缓冲"])
        r = parse_intent(self.reply(), build_intent_view(p), "must_ask")
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_FAIL_CRITICAL")
        gen = [c for c in r["items"]["澄清决策"]["checkpoints"] if c.get("policy_rule") == "buffer.distance"]
        self.assertEqual(len(gen), 1)
        self.assertEqual(r["diagnostics"]["required_slot_errors"], 1)
        self.assertTrue(any("buffer.distance" in x for x in r["需抽查点"]))

    def test_unknown_slot_makes_the_verdict_undetermined(self):
        r = parse_intent(self.reply(), build_intent_view(packet("制作单值专题图", ["计划制作单值专题图"])), "must_ask")
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_UNDETERMINED")

    def test_real_buffer_session_silent_reprojection_is_a_critical_error(self):
        from agentx_intent_judge.extract import extract_file
        v = verdicts(extract_file(REAL_BUFFER))
        self.assertEqual(v["crs.reproject"], "错误")
        self.assertIsNone(v["buffer.distance"])  # the user gave 300 米

    def test_real_import_session_field_is_not_chosen_nor_asked(self):
        from agentx_intent_judge.extract import extract_file
        v = verdicts(extract_file(REAL_IMPORT))
        self.assertIsNone(v["thematic.type"])  # the user said 单值
        self.assertEqual(v["thematic.field"], "证据不足")
        self.assertNotIn("crs.reproject", {k for k, s in v.items() if s})


if __name__ == "__main__":
    unittest.main()
