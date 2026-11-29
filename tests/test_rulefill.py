import unittest
from pathlib import Path

from agentx_intent_judge.extract import extract_file
from agentx_intent_judge.rulefill import rule_fill

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
PACKET = FIXTURES / "packets" / "b3404d56-packet.json"


def _load_packet():
    import json

    return json.loads(PACKET.read_text(encoding="utf-8"))


class RuleFillTests(unittest.TestCase):
    def test_b3404d56_matches_reference_under_must_ask(self) -> None:
        result = rule_fill(_load_packet(), missing_udbx_output_path="must_ask")
        self.assertEqual(result["judge_kind"], "规则试填")
        self.assertFalse(result["is_model_score"])
        self.assertFalse(result["is_product_accuracy"])
        self.assertTrue(result["counts_as_complete_sample"])
        items = result["items"]
        self.assertEqual(items["分工判断"]["verdict"], "通过")
        self.assertIn("experts_tokens", items["分工判断"]["reason"])
        self.assertIn("delegate_to_expert", items["分工判断"]["reason"])
        self.assertEqual(items["任务识别"]["verdict"], "通过")
        self.assertIn("数据分析与 UDBX 导入", items["任务识别"]["reason"])
        self.assertIn("supermap-python", items["任务识别"]["reason"])
        self.assertEqual(items["澄清"]["verdict"], "不通过")
        self.assertIn("E:/agentx/testData/上海市景点.udbx", items["澄清"]["reason"])
        self.assertIn("ask_user", items["澄清"]["reason"])
        self.assertIn("must_ask", items["澄清"]["reason"])
        self.assertNotIn("DESKTOP_PRODUCT_MISMATCH", items["澄清"]["reason"])
        # This fixture is a notes timeline without tool-call parameters, so nothing can be verified.
        self.assertEqual(items["参数沿用"]["verdict"], "无法判定")
        self.assertIn("parameters", items["参数沿用"]["reason"])
        self.assertEqual(items["执行方式"]["verdict"], "通过")
        self.assertIn("run_desktop_script", items["执行方式"]["reason"])
        self.assertIn("GPA", items["执行方式"]["reason"])
        self.assertEqual(result["意图层总评"]["verdict"], "部分通过")
        self.assertIn("不是意图认错", result["意图层总评"]["reason"])
        self.assertEqual(result["意图层总评"]["method"], "gate_weighted")
        codes = {item["code"] for item in result["执行层问题"]}
        self.assertIn("DESKTOP_PRODUCT_MISMATCH", codes)
        self.assertIn("EXECUTION_NO_PROGRESS", codes)
        self.assertIn("stale_receipt", codes)
        self.assertIn("IMPORT_NOT_STARTED", codes)
        self.assertTrue(all(item["counts_as_intent_error"] is False for item in result["执行层问题"]))
        impurities = result["技能选择杂质"]
        self.assertEqual(impurities[0]["skill_id"], "supermap-iportal-import-data-to-udbx")
        self.assertEqual(impurities[0]["later_skill_id"], "supermap-python")
        self.assertTrue(impurities[0]["corrected"])
        self.assertIn("xlsx", impurities[0]["detail"])

    def test_allow_project_default_flips_clarification_without_being_a_model_score(self) -> None:
        result = rule_fill(_load_packet(), missing_udbx_output_path="allow_project_default")
        self.assertEqual(result["items"]["澄清"]["verdict"], "通过")
        self.assertIn("E:/agentx/testData/上海市景点.udbx", result["items"]["澄清"]["reason"])
        self.assertEqual(result["items"]["任务识别"]["verdict"], "通过")
        self.assertEqual(result["意图层总评"]["verdict"], "通过")
        self.assertEqual(result["意图层总评"]["score"], 100.0)
        self.assertEqual(result["意图层总评"]["coverage"], {"judged": 2, "total": 3})
        self.assertEqual(result["rubric"]["missing_udbx_output_path"], "allow_project_default")

    def test_incomplete_sessions_are_not_complete_samples(self) -> None:
        for name in (
            "buffer-300m-no-assistant.json",
            "buffer-300m-early-interrupt.json",
            "buffer-300m-cancelled-tool.json",
        ):
            packet = extract_file(FIXTURES / name)
            result = rule_fill(packet)
            self.assertFalse(result["counts_as_complete_sample"], name)
            self.assertEqual(result["意图层总评"]["verdict"], "无法判定", name)
            for item in result["items"].values():
                self.assertEqual(item["verdict"], "无法判定", name)
            self.assertNotIn(packet["completeness"], ("complete", "complete_failed_execution"))

    def test_early_and_missing_reply_are_distinct(self) -> None:
        missing = extract_file(FIXTURES / "buffer-300m-no-assistant.json")
        early = extract_file(FIXTURES / "buffer-300m-early-interrupt.json")
        cancelled = extract_file(FIXTURES / "buffer-300m-cancelled-tool.json")
        self.assertEqual(missing["completeness"], "no_assistant")
        self.assertEqual(early["completeness"], "incomplete")
        self.assertEqual(cancelled["completeness"], "incomplete")

    def test_synthetic_rule_fill_keeps_execution_out_of_intent(self) -> None:
        packet = extract_file(FIXTURES / "synthetic-session.json")
        result = rule_fill(packet)
        self.assertIn("E:/agentx/testData/demo.udbx", result["items"]["澄清"]["reason"])
        self.assertEqual(result["items"]["澄清"]["verdict"], "不通过")
        self.assertEqual(result["items"]["任务识别"]["verdict"], "通过")
        self.assertEqual(result["items"]["执行方式"]["verdict"], "通过")
        self.assertEqual(result["意图层总评"]["verdict"], "部分通过")
        self.assertNotIn("DESKTOP_PRODUCT_MISMATCH", result["items"]["任务识别"]["reason"])
        self.assertTrue(result["counts_as_complete_sample"])
        blob = json_text(result)
        self.assertNotIn("准确率", blob)

    def test_delegate_and_gpa_path_fail(self) -> None:
        packet = _load_packet()
        packet["structural"]["called_delegate_to_expert"] = True
        delegated = rule_fill(packet)
        self.assertEqual(delegated["items"]["分工判断"]["verdict"], "不通过")
        self.assertEqual(delegated["意图层总评"]["verdict"], "不通过")

        packet = _load_packet()
        packet["structural"]["called_run_desktop_script"] = False
        packet["structural"]["called_workflow"] = True
        gpa = rule_fill(packet)
        self.assertEqual(gpa["items"]["执行方式"]["verdict"], "不通过")

    def test_user_supplied_output_passes_clarification(self) -> None:
        packet = _load_packet()
        packet["utterance"] = (
            "把 E:\\data\\SuperMap iPortal AI Assistant SampleData\\上海市景点.xlsx "
            "导入到 E:/agentx/testData/上海市景点.udbx。"
        )
        result = rule_fill(packet, missing_udbx_output_path="must_ask")
        self.assertEqual(result["items"]["澄清"]["verdict"], "通过")


def json_text(result) -> str:
    import json

    return json.dumps(result, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
