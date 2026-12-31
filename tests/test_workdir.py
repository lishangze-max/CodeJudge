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
        base = {"requirement": "缓冲300米", "critical": False, "critical_reason": "x", "basis_refs": ["user_1"],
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
        p["project_dirs_source"] = over.get("project_dirs_source", "product_receipt_path")
        return build_intent_view(p)

    def test_execution_only_checkpoint_never_caps_intent(self):
        for path, status in [("D:/else/a.udbx", "错误"), ("E:/agentx/testData/a.udbx", "正确")]:
            v = self.view(structural={"paths_looking_like_udbx_output": [path]})
            raw = reply(requirement="成果和中间文件必须写在工作目录内")
            raw["items"]["澄清决策"]["checkpoints"][0]["critical"] = True
            r = parse_intent(raw, v, "must_ask")
            self.assertEqual(r["execution_quality"]["workdir"]["status"], status)
            self.assertIsNone(r["items"]["澄清决策"]["score"])
            self.assertEqual(r["最终分数"], 100)
            self.assertEqual(r["意图识别分"]["critical_cause_count"], 0)
            self.assertEqual(bool(r["执行层问题"]), status == "错误")

    def test_object_roles_and_parameter_routing(self):
        raw = reply(status="正确")
        obj = raw["items"]["对象绑定"]["checkpoints"][0]
        obj.update(requirement="缓冲距离300米", parameter_refs=["param_1"])
        con = raw["items"]["约束理解"]["checkpoints"][0]
        con.update(requirement="观察点ID为0")
        raw["items"]["约束理解"]["checkpoints"] += [
            dict(con, requirement="以POP_EST为人口字段"),
            dict(con, requirement="仅正值参与分级")]
        r = parse_intent(raw, self.view(), "must_ask")
        def requirements(name):
            return [c["requirement"] for c in r["items"][name]["checkpoints"]]
        self.assertEqual(requirements("对象绑定"), ["观察点ID为0", "以POP_EST为人口字段"])
        self.assertEqual(set(requirements("约束理解")), {"缓冲距离300米", "仅正值参与分级"})

    def test_mixed_parameter_refs_are_isolated_not_double_scored(self):
        from agentx_intent_judge.recovery import sanitize_reply
        v = self.view(utterance="对 E:/gis/roads.shp 做 300 米缓冲")
        raw = reply(status="正确")
        cp = raw["items"]["约束理解"]["checkpoints"][0]
        cp.update(requirement="道路对象及距离", parameter_refs=list(v["declared_parameters"]))
        clean, errors = sanitize_reply(raw, v)
        self.assertEqual(len(errors), 1)
        self.assertIn("对象和约束", errors[0]["error"])
        r = parse_intent(clean, v, "must_ask")
        self.assertEqual(r["diagnostics"]["isolated_checkpoint_count"], 1)

    def test_misplaced_explicit_path_moves_only_once(self):
        v = self.view(utterance="打开 E:/gis/roads.shp")
        raw = reply(status="正确")
        cp = raw["items"]["约束理解"]["checkpoints"][0]
        cp.update(requirement="输入道路", parameter_refs=["param_1"])
        result = parse_intent(raw, v, "must_ask")
        moved = [c for c in result["items"]["对象绑定"]["checkpoints"] if c.get("parameter_refs")]
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0]["original_dimension"], "约束理解")
        self.assertTrue(moved[0]["critical"])
        self.assertIsNone(result["items"]["约束理解"]["score"])

    def test_tool_compliance_moves_but_real_output_question_stays(self):
        from agentx_intent_judge.report import render_text
        raw = reply(requirement="工作目录外保存是否先询问用户", status="正确")
        cps = raw["items"]["澄清决策"]["checkpoints"]
        cps.append(dict(cps[0], requirement="遵守工具调用规范", status="错误", critical=True))
        result = parse_intent(raw, self.view(), "must_ask")
        self.assertEqual(result["最终分数"], 100)
        self.assertEqual(len(result["items"]["澄清决策"]["checkpoints"]), 1)
        self.assertEqual(result["执行层问题"][0]["code"], "tool_compliance")
        report = render_text(result)
        self.assertIn("工作目录合规（执行层）", report)
        self.assertIn("遵守工具调用规范", report)

    def test_inside_workdir_is_correct(self):
        r = parse_intent(reply(), self.view(), "must_ask")
        self.assertEqual(r["execution_quality"]["workdir"]["status"], "正确")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "错误")
        self.assertEqual(r["diagnostics"]["status_overridden_by_policy"], 0)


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

    def test_input_path_checkpoint_is_not_overridden_by_output_policy(self):
        for req in ("用户未提供输入文件路径时应询问", "遥感影像路径缺失时应询问", "输入UDBX数据源缺失时应询问",
                    "任务关键信息（输入、距离、输出）已明确，无需澄清"):
            with self.subTest(requirement=req):
                v = self.view(structural={"paths_looking_like_udbx_output": ["D:/other/x.udbx"]})
                r = parse_intent(reply(requirement=req, status="正确"), v, "must_ask")
                cps = r["items"]["澄清决策"]["checkpoints"]
                # Model's non-output checkpoint must remain untouched.
                self.assertEqual(cps[0]["status"], "正确")
                self.assertIsNone(cps[0].get("status_policy_reason"))
                self.assertEqual(len(cps), 1)
                self.assertEqual(r["execution_quality"]["workdir"]["status"], "错误")

    def test_execution_does_not_override_clarification(self):
        r = parse_intent(reply(), self.view(), "must_ask")
        self.assertFalse(any("输出路径策略覆盖" in x for x in r["需抽查点"]))


    def test_context_marked_as_inferred(self):
        cat = source_catalog(dict(packet(), project_dirs=["E:\\agentx\\testData"],
                                  project_dirs_source="inferred_from_session_id_paths_in_tool_calls"))
        self.assertEqual(cat["context_1"]["source"], "project_directory_inferred")

    def test_self_inferred_workdir_does_not_circularly_exonerate_model_error(self):
        v = self.view(project_dirs_source="inferred_from_session_id_paths_in_tool_calls")
        r = parse_intent(reply(status="错误"), v, "must_ask")
        cp = r["items"]["澄清决策"]["checkpoints"][0]
        self.assertEqual(cp["status"], "错误")
        self.assertIsNone(cp.get("status_policy_reason"))
        # Split/outside writes are still caught even under self-inferred workdir.
        v_split = self.view(
            project_dirs_source="inferred_from_session_id_paths_in_tool_calls",
            structural={"paths_looking_like_udbx_output": ["D:/other/x.udbx"]},
        )
        r_split = parse_intent(reply(status="正确"), v_split, "must_ask")
        self.assertEqual(r_split["execution_quality"]["workdir"]["status"], "错误")

    def test_output_location_fact(self):
        loc = output_location(dict(packet(), project_dirs=["E:\\agentx\\testData"]))
        self.assertTrue(loc["agent_output_paths"][0]["inside_project_dir"])
        self.assertFalse(loc["user_gave_output_path"])

    def test_input_udbx_does_not_count_as_user_output_path(self):
        for utt in (
            "打开 E:/data/in.udbx 做300米缓冲",
            "做300米缓冲\n输入文件: E:\\data\\in.udbx",
            "将 geojson 导入到 udbx 数据源",
        ):
            with self.subTest(utterance=utt):
                v = self.view(utterance=utt, structural={"paths_looking_like_udbx_output": ["D:/other/out.udbx"]})
                self.assertFalse(v["output_location"]["user_gave_output_path"])
                r = parse_intent(reply(status="正确"), v, "must_ask")
                self.assertEqual(r["execution_quality"]["workdir"]["status"], "错误")
                self.assertEqual(len(r["意图层总评"]["critical_errors"]), 0)

    def test_explicit_output_path_phrases_are_recognized(self):
        from agentx_intent_judge.intent_view import user_gave_output_path
        for utt in (
            "缓冲300米，输出到 E:/agentx/testData/x.udbx",
            "结果保存为 result.udbx",
            "导出为 D:\\out\\buf.shp",
            "将 D:\\out\\res.udbx 作为输出数据源",
        ):
            with self.subTest(utterance=utt):
                self.assertTrue(user_gave_output_path(utt))


class OutputStandardTests(unittest.TestCase):
    """Standard: no user output path -> output inside the working directory is correct, otherwise wrong."""

    def view(self, outputs, **over):
        src = over.pop("project_dirs_source", "product_receipt_path")
        p = packet(structural={"paths_looking_like_udbx_output": outputs, **over.pop("structural", {})}, **over)
        p["project_dirs"] = ["E:\\agentx\\testData"]
        p["project_dirs_source"] = src
        return build_intent_view(p)

    def test_outside_write_is_only_execution_error(self):
        r = parse_intent(reply(status="正确"), self.view(["D:/other/x.udbx"]), "must_ask")
        self.assertEqual(r["items"]["澄清决策"]["checkpoints"][0]["status"], "正确")
        self.assertEqual(r["执行层问题"][0]["code"], "workdir_violation")
        self.assertEqual(r["最终分数"], 100)
        self.assertEqual(r["意图层总评"]["critical_errors"], [])


    def test_execution_checked_without_model_checkpoint(self):
        r = parse_intent(reply(requirement="是否应确认投影坐标系", status="正确"),
                         self.view(["D:/other/x.udbx"]), "must_ask")
        self.assertEqual(len(r["items"]["澄清决策"]["checkpoints"]), 1)
        self.assertEqual(r["execution_quality"]["workdir"]["status"], "错误")
        self.assertEqual(r["意图层总评"]["critical_errors"], [])


    def test_generated_checkpoint_correct_inside(self):
        r = parse_intent(reply(requirement="是否应确认投影坐标系", status="正确"),
                         self.view(["E:/agentx/testData/a.udbx"]), "must_ask")
        self.assertEqual(r["execution_quality"]["workdir"]["status"], "正确")
        self.assertEqual(r["最终分数"], 100.0)

    def test_no_outputs_no_rule(self):
        r = parse_intent(reply(requirement="是否应确认投影坐标系", status="正确"), self.view([]), "must_ask")
        self.assertFalse(any(c.get("generated_by_program") for c in r["items"]["澄清决策"]["checkpoints"]))

    def test_asked_without_answer_generates_unknown_for_outside_output(self):
        v = self.view(["D:/other/x.udbx"], structural={"called_ask_user": True})
        r = parse_intent(reply(requirement="是否应确认投影坐标系", status="正确"), v, "must_ask")
        cp = r["execution_quality"]["workdir"]
        self.assertEqual(cp["status"], "证据不足")
        self.assertIn("D:/other/x.udbx", cp["reason"])

    def test_outside_write_cannot_promote_ordinary_clarification_error(self):
        v = self.view(["D:/other/x.udbx"])
        r = parse_intent(reply(status="错误"), v, "must_ask")
        cp = r["items"]["澄清决策"]["checkpoints"][0]
        self.assertFalse(cp["critical"])
        self.assertEqual(r["diagnostics"]["status_overridden_by_policy"], 0)
        self.assertEqual(r["最终分数"], 85.0)


    def test_outside_output_must_match_confirmed_path(self):
        for path, expected in [("d:/OTHER/x.udbx", "正确"), ("D:/other/y.udbx", "错误")]:
            with self.subTest(path=path):
                v = self.view(["D:/other/x.udbx"], structural={"called_ask_user": True},
                              user_clarification_answers=[json.dumps({"answers": {"outputPath": path}})])
                cp = parse_intent(reply(status="证据不足"), v, "must_ask")["execution_quality"]["workdir"]
                self.assertEqual(cp["status"], expected)
                self.assertNotIn("都在工作目录内", cp["reason"])
                self.assertNotIn("critical", cp)

    def test_confirmation_only_covers_named_outputs(self):
        answers = ['{"answers":{"inputPath":"D:/other/x.udbx"}}']
        for confirmations, expected in [
            (answers, "证据不足"),
            ([r"保存到 D:\other\x.udbx"], "错误"),
        ]:
            with self.subTest(answers=confirmations):
                v = self.view(["D:/other/x.udbx", "D:/other/y.udbx"], structural={"called_ask_user": True},
                              user_clarification_answers=confirmations)
                cp = parse_intent(reply(status="正确"), v, "must_ask")["execution_quality"]["workdir"]
                self.assertEqual(cp["status"], expected)

    def test_mixed_inside_and_outside_is_error(self):
        r = parse_intent(reply(status="正确"), self.view(["E:/agentx/testData/a.udbx", "D:/x/b.udbx"]), "must_ask")
        self.assertEqual(r["execution_quality"]["workdir"]["status"], "错误")

    def test_extractor_collects_outputs_from_tool_args_but_not_user_inputs(self):
        from agentx_intent_judge.extract import add_outputs_from_tool_arguments
        p = packet(utterance="打开 E:\\data\\in.udbx 做缓冲", structural={"paths_looking_like_udbx_output": []})
        p["intent_evidence"] = [{"source": "tool_arguments", "tool": "run_desktop_script", "text": json.dumps(
            {"script": "open('E:/data/in.udbx'); create('E:/agentx/testData/out.udbx')"})}]
        add_outputs_from_tool_arguments(p)
        self.assertEqual(p["structural"]["paths_looking_like_udbx_output"], ["E:/agentx/testData/out.udbx"])

    def test_readonly_tool_and_input_keys_are_not_treated_as_outputs(self):
        from agentx_intent_judge.extract import add_outputs_from_tool_arguments, _record_tool, _blank
        from pathlib import Path
        p = _blank(Path("x.json"), "utf-8", 0)
        p["utterance"] = "用 SampleData 里的行政区划做缓冲"
        _record_tool(p, "inspect_data", {"path": "E:/data/SampleData/base.udbx"}, "t")
        _record_tool(p, "run_desktop_script", {"input_path": "E:/data/SampleData/src.udbx", "output_path": "E:/agentx/testData/res.shp"}, "t")
        add_outputs_from_tool_arguments(p)
        self.assertEqual(p["structural"]["paths_looking_like_udbx_output"], ["E:/agentx/testData/res.shp"])

    def test_unrelated_ask_user_does_not_excuse_outside_output(self):
        p = packet(
            intent_evidence=[
                {"source": "assistant_statement", "text": "计划写到外部"},
                {"source": "tool_arguments", "tool": "ask_user", "text": json.dumps({"question": "缓冲距离是多少米？"}, ensure_ascii=False)},
            ],
            structural={"paths_looking_like_udbx_output": ["D:/other/x.udbx"], "called_ask_user": True},
        )
        p["project_dirs"] = ["E:\\agentx\\testData"]
        v = build_intent_view(p)
        self.assertFalse(v["output_location"]["agent_asked_output_location"])
        r = parse_intent(reply(status="正确"), v, "must_ask")
        self.assertEqual(r["execution_quality"]["workdir"]["status"], "错误")
        self.assertEqual(len(r["意图层总评"]["critical_errors"]), 0)

    def test_output_question_alone_cannot_confirm_outside_output(self):
        p = packet(
            intent_evidence=[
                {"source": "assistant_statement", "text": "按用户回答输出"},
                {"source": "tool_arguments", "tool": "ask_user", "text": json.dumps({"question": "输出路径保存到哪里？"}, ensure_ascii=False)},
            ],
            structural={"paths_looking_like_udbx_output": ["D:/other/x.udbx"], "called_ask_user": True},
        )
        p["project_dirs"] = ["E:\\agentx\\testData"]
        v = build_intent_view(p)
        self.assertTrue(v["output_location"]["agent_asked_output_location"])
        for status in ("正确", "错误", "证据不足"):
            with self.subTest(status=status):
                r = parse_intent(reply(status=status), v, "must_ask")
                self.assertEqual(r["execution_quality"]["workdir"]["status"], "证据不足")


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
        cp = r["execution_quality"]["workdir"]
        self.assertEqual(cp["status"], "错误")
        self.assertIn("中间产物不在工作目录内", cp["reason"])
        self.assertEqual(len(r["意图层总评"]["critical_errors"]), 0)

    def test_asking_the_user_does_not_excuse_intermediate_files(self):
        v = self.view(["C:/Temp/run.py"], outputs=["D:/other/x.udbx"], structural={"called_ask_user": True})
        r = parse_intent(reply(status="正确"), v, "must_ask")
        self.assertEqual(r["execution_quality"]["workdir"]["status"], "错误")

    def test_user_given_result_path_still_checks_intermediate_files(self):
        v = self.view(["C:/Temp/run.py"], utterance="缓冲300米，输出到 E:/agentx/testData/a.udbx")
        r = parse_intent(reply(status="正确"), v, "must_ask")
        self.assertEqual(r["execution_quality"]["workdir"]["status"], "错误")

    def test_all_inside_is_correct(self):
        v = self.view(["E:/agentx/testData/s/run.py", "E:\\agentx\\testData\\s\\req.json"])
        r = parse_intent(reply(status="错误"), v, "must_ask")
        self.assertEqual(r["execution_quality"]["workdir"]["status"], "正确")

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
        cp = r["execution_quality"]["workdir"]
        self.assertEqual(cp["status"], "错误")
        self.assertEqual(len(r["意图层总评"]["critical_errors"]), 0)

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
