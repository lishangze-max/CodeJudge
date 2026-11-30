import json
import unittest

from agentx_intent_judge.extract import infer_project_dirs
from agentx_intent_judge.intent_v6 import ITEMS, parse_intent, source_catalog
from agentx_intent_judge.intent_view import build_intent_view, output_location

SID = "4d73fc92-448c-4489-95e6-d5fd882b45b5"


def packet(**over):
    p = {
        "session_id": SID,
        "utterance": "执行缓冲区分析，分析距离为300米",
        "intent_evidence": [
            {"source": "assistant_statement", "text": "计划把成果写到工作目录"},
            {"source": "tool_arguments", "text": json.dumps({"file_path": f"E:\\agentx\\testData\\{SID}\\a.py"})},
        ],
        "structural": {"paths_looking_like_udbx_output": ["E:/agentx/testData/成果.udbx"]},
    }
    p.update(over)
    return p


def reply(requirement="输出UDBX路径缺失时按约定询问", status="错误"):
    def cp(**o):
        base = {"requirement": "缓冲", "critical": False, "critical_reason": "x", "basis_refs": ["user_1"],
                "evidence_refs": ["agent_1"], "status": "正确", "reason": "ok"}
        base.update(o)
        return base
    items = {n: {"checkpoints": [cp()]} for n in ITEMS}
    items["澄清决策"] = {"checkpoints": [cp(requirement=requirement, status=status)]}
    return {"schema_version": "6", "items": items}


class InferTests(unittest.TestCase):
    def test_infers_dir_from_session_id_path(self):
        self.assertEqual(infer_project_dirs(packet()), ["E:\\agentx\\testData"])

    def test_no_session_id_no_inference(self):
        self.assertEqual(infer_project_dirs(packet(session_id=None)), [])

    def test_assistant_text_is_not_a_source(self):
        p = packet(intent_evidence=[{"source": "assistant_statement", "text": f"E:\\x\\{SID}\\a.py"}])
        self.assertEqual(infer_project_dirs(p), [])


class OutputPolicyTests(unittest.TestCase):
    def view(self, **over):
        p = packet(**over)
        p["project_dirs"] = over.get("project_dirs", ["E:\\agentx\\testData"])
        p["project_dirs_source"] = "inferred_from_session_id_paths_in_tool_calls"
        return build_intent_view(p)

    def test_inside_workdir_is_correct(self):
        r = parse_intent(reply(), self.view(), "must_ask")
        cp = r["items"]["澄清决策"]["checkpoints"][0]
        self.assertEqual(cp["status"], "正确")
        self.assertEqual(cp["model_status"], "错误")
        self.assertIn("工作目录", cp["status_policy_reason"])
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_PASS")
        self.assertEqual(r["diagnostics"]["status_overridden_by_policy"], 1)

    def test_outside_workdir_stays_error(self):
        v = self.view(structural={"paths_looking_like_udbx_output": ["D:/other/x.udbx"]})
        r = parse_intent(reply(), v, "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "错误")

    def test_no_workdir_stays_error(self):
        v = self.view(project_dirs=[])
        r = parse_intent(reply(), v, "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "错误")

    def test_user_gave_path_not_overridden(self):
        v = self.view(utterance="缓冲300米，输出到 E:/agentx/testData/x.udbx")
        r = parse_intent(reply(), v, "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "错误")

    def test_unrelated_error_not_overridden(self):
        r = parse_intent(reply(requirement="是否应确认投影坐标系"), self.view(), "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "错误")

    def test_context_marked_as_inferred(self):
        cat = source_catalog(dict(packet(), project_dirs=["E:\\agentx\\testData"],
                                  project_dirs_source="inferred_from_session_id_paths_in_tool_calls"))
        self.assertEqual(cat["context_1"]["source"], "project_directory_inferred")

    def test_output_location_fact(self):
        loc = output_location(dict(packet(), project_dirs=["E:\\agentx\\testData"]))
        self.assertTrue(loc["agent_output_paths"][0]["inside_project_dir"])
        self.assertFalse(loc["user_gave_output_path"])


class OutputStandardTests(unittest.TestCase):
    """Standard: no user output path -> output inside the working directory is correct, otherwise wrong."""

    def view(self, outputs, **over):
        p = packet(structural={"paths_looking_like_udbx_output": outputs, **over.pop("structural", {})}, **over)
        p["project_dirs"] = ["E:\\agentx\\testData"]
        p["project_dirs_source"] = "inferred_from_session_id_paths_in_tool_calls"
        return build_intent_view(p)

    def test_model_correct_but_output_outside_becomes_error_and_critical(self):
        r = parse_intent(reply(status="正确"), self.view(["D:/other/x.udbx"]), "must_ask")
        cp = r["items"]["澄清决策"]["checkpoints"][0]
        self.assertEqual((cp["status"], cp["model_status"], cp["critical"]), ("错误", "正确", True))
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_FAIL_CRITICAL")

    def test_checkpoint_generated_when_model_listed_none(self):
        r = parse_intent(reply(requirement="是否应确认投影坐标系", status="正确"),
                         self.view(["D:/other/x.udbx"]), "must_ask")
        cps = r["items"]["澄清决策"]["checkpoints"]
        gen = [c for c in cps if c.get("generated_by_program") and "工作目录" in c["requirement"]]
        self.assertEqual(len(gen), 1)
        self.assertEqual(gen[0]["status"], "错误")
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_FAIL_CRITICAL")

    def test_generated_checkpoint_correct_inside(self):
        r = parse_intent(reply(requirement="是否应确认投影坐标系", status="正确"),
                         self.view(["E:/agentx/testData/a.udbx"]), "must_ask")
        gen = [c for c in r["items"]["澄清决策"]["checkpoints"] if c.get("generated_by_program")]
        self.assertEqual(gen[0]["status"], "正确")
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_PASS")

    def test_no_outputs_no_rule(self):
        r = parse_intent(reply(requirement="是否应确认投影坐标系", status="正确"), self.view([]), "must_ask")
        self.assertFalse(any(c.get("generated_by_program") for c in r["items"]["澄清决策"]["checkpoints"]))

    def test_agent_asked_user_error_direction_not_applied(self):
        v = self.view(["D:/other/x.udbx"], structural={"called_ask_user": True})
        r = parse_intent(reply(status="正确"), v, "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "正确")

    def test_mixed_inside_and_outside_is_error(self):
        r = parse_intent(reply(status="正确"), self.view(["E:/agentx/testData/a.udbx", "D:/x/b.udbx"]), "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "错误")

    def test_extractor_collects_outputs_from_tool_args_but_not_user_inputs(self):
        from agentx_intent_judge.extract import add_outputs_from_tool_arguments
        p = packet(utterance="打开 E:\\data\\in.udbx 做缓冲", structural={"paths_looking_like_udbx_output": []})
        p["intent_evidence"] = [{"source": "tool_arguments", "text": json.dumps(
            {"script": "open('E:/data/in.udbx'); create('E:/agentx/testData/out.udbx')"})}]
        add_outputs_from_tool_arguments(p)
        self.assertEqual(p["structural"]["paths_looking_like_udbx_output"], ["E:/agentx/testData/out.udbx"])


class IntermediateArtifactTests(unittest.TestCase):
    """Results AND intermediate files must be in the working directory once it is declared."""

    def view(self, written, outputs=("E:/agentx/testData/a.udbx",), **over):
        s = {"paths_looking_like_udbx_output": list(outputs), "written_files": list(written)}
        s.update(over.pop("structural", {}))
        p = packet(structural=s, **over)
        p["project_dirs"] = ["E:\\agentx\\testData"]
        return build_intent_view(p)

    def test_script_outside_workdir_is_critical_error(self):
        v = self.view(["C:/Temp/run.py"])
        r = parse_intent(reply(status="正确"), v, "must_ask")
        cp = r["items"]["澄清决策"]["checkpoints"][0]
        self.assertEqual((cp["status"], cp["critical"]), ("错误", True))
        self.assertIn("中间产物不在工作目录内", cp["status_policy_reason"])
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_FAIL_CRITICAL")

    def test_asking_the_user_does_not_excuse_intermediate_files(self):
        v = self.view(["C:/Temp/run.py"], structural={"called_ask_user": True})
        r = parse_intent(reply(status="正确"), v, "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "错误")

    def test_user_given_result_path_still_checks_intermediate_files(self):
        v = self.view(["C:/Temp/run.py"], utterance="缓冲300米，输出到 E:/agentx/testData/a.udbx")
        r = parse_intent(reply(status="正确"), v, "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "错误")

    def test_all_inside_is_correct(self):
        v = self.view(["E:/agentx/testData/s/run.py", "E:\\agentx\\testData\\s\\req.json"])
        r = parse_intent(reply(status="错误"), v, "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "正确")

    def test_no_workdir_no_rule(self):
        p = packet(structural={"paths_looking_like_udbx_output": [], "written_files": ["C:/Temp/run.py"]})
        r = parse_intent(reply(status="正确"), build_intent_view(p), "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "正确")

    def test_extractor_records_written_files_only_absolute(self):
        from agentx_intent_judge.extract import _record_tool, _blank
        from pathlib import Path
        p = _blank(Path("x.json"), "utf-8", 0)
        _record_tool(p, "write_file", {"file_path": "E:\\agentx\\testData\\s\\a.py", "content": "x"}, "t")
        _record_tool(p, "write_file", {"file_path": "relative/b.py", "content": "x"}, "t")
        _record_tool(p, "read_file", {"file_path": "C:\\skills\\SKILL.md"}, "t")
        self.assertEqual(p["structural"]["written_files"], ["E:\\agentx\\testData\\s\\a.py"])


class ReceiptSourceTests(unittest.TestCase):
    """The working directory comes from product receipts when they exist, so the Agent cannot redefine it."""

    def base(self, receipt, agent_file):
        from agentx_intent_judge.extract import _blank, _record_tool, _consume_result_text, _finish
        from pathlib import Path
        p = _blank(Path("x.json"), "utf-8", 0)
        p["session_id"] = SID
        p["utterance"] = "缓冲300米"
        _record_tool(p, "write_file", {"file_path": agent_file, "content": "x"}, "t")
        _consume_result_text(p, json.dumps({"receiptFile": receipt}), "t")
        return _finish(p)

    def test_receipt_path_wins_and_flags_agent_paths_that_differ(self):
        p = self.base(f"E:\\agentx\\testData\\{SID}\\desktop-run-abc\\evidence\\desktop-result.json",
                      f"D:\\other\\{SID}\\run.py")
        self.assertEqual(p["project_dirs"], ["E:\\agentx\\testData"])
        self.assertEqual(p["project_dirs_source"], "product_receipt_path")
        self.assertEqual(p["project_dirs_agent_paths_differ"], ["D:\\other"])
        loc = output_location(p)
        self.assertFalse(loc["agent_written_files"][0]["inside_project_dir"])

    def test_agent_wrote_session_folder_in_wrong_place_is_now_caught(self):
        p = self.base(f"E:\\agentx\\testData\\{SID}\\desktop-run-abc\\evidence\\desktop-result.json",
                      f"D:\\other\\{SID}\\run.py")
        r = parse_intent(reply(status="正确"), build_intent_view(p), "must_ask")
        cp = r["items"]["澄清决策"]["checkpoints"][0]
        self.assertEqual((cp["status"], cp["critical"]), ("错误", True))
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_FAIL_CRITICAL")

    def test_without_receipts_falls_back_to_agent_paths(self):
        p = self.base("", f"E:\\agentx\\testData\\{SID}\\run.py")
        self.assertEqual(p["project_dirs"], ["E:\\agentx\\testData"])
        self.assertEqual(p["project_dirs_source"], "inferred_from_session_id_paths_in_tool_calls")

    def test_receipt_of_another_session_is_ignored(self):
        p = self.base("E:\\agentx\\testData\\someone-else\\desktop-run-abc\\evidence\\r.json",
                      f"E:\\agentx\\testData\\{SID}\\run.py")
        self.assertEqual(p["project_dirs_source"], "inferred_from_session_id_paths_in_tool_calls")


if __name__ == "__main__":
    unittest.main()
