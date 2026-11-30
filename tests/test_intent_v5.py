import json
import unittest
from pathlib import Path
from agentx_intent_judge.parse_reply import parse_reply_text
from agentx_intent_judge.extract import extract_file

NAMES = ("任务目标", "对象绑定", "约束理解", "澄清决策")
def reply(status="正确"):
    return {"schema_version": "5", "items": {n: {"checkpoints": [
        {"requirement": "用户要求", "basis": "用户原话", "status": status,
         "reason": "核对证据", "evidence": ["计划证据"]}]} for n in NAMES},
        "执行层问题": [{"code": "EXECUTION_NO_PROGRESS"}]}

class IntentV5Tests(unittest.TestCase):
    def parse(self, p):
        return parse_reply_text(json.dumps(p), cli_rubric="must_ask", require_schema=False)
    def test_execution_failure_does_not_reduce_intent(self):
        r = self.parse(reply())
        self.assertEqual(r["意图层总评"]["verdict"], "通过")
        self.assertEqual(r["items"]["约束理解"]["accuracy"], 100)
    def test_unknown_never_passes(self):
        self.assertEqual(self.parse(reply("证据不足"))["意图层总评"]["verdict"], "无法判定")
    def test_wrong_and_na(self):
        self.assertEqual(self.parse(reply("错误"))["意图层总评"]["verdict"], "不通过")
        self.assertEqual(self.parse(reply("不适用"))["意图层总评"]["verdict"], "不适用")
    def test_missing_dimension_rejected(self):
        p=reply(); del p["items"]["对象绑定"]
        with self.assertRaises(ValueError): self.parse(p)
    def test_missing_evidence_rejected(self):
        p=reply(); p["items"]["对象绑定"]["checkpoints"][0]["evidence"]=[]
        with self.assertRaises(ValueError): self.parse(p)
    def test_real_session_has_plan_evidence(self):
        p=extract_file(Path("fixtures/packets/default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json"))
        self.assertTrue(p["intent_evidence"])
        self.assertTrue(any("buffer-analysis" in e["text"] for e in p["intent_evidence"]))
        self.assertEqual(len(p["user_turns"]), 1)

class ReviewFeedbackTests(unittest.TestCase):
    def test_error_does_not_establish_final_outcome(self):
        from agentx_intent_judge.execution import observe_result, execution_summary
        p={}
        observe_result(p, '{"code":"SCRIPT_FAILED"}')
        s=execution_summary(p)
        self.assertTrue(s["failure_observed"])
        self.assertEqual(s["last_observed_state"], "unknown")
        self.assertEqual(s["final_outcome"], "unknown")

    def test_stop_then_resume_keeps_history_not_final_failure(self):
        from agentx_intent_judge.execution import observe_result, execution_summary
        p={}
        observe_result(p, '{"schedule":{"phase":"stopped"}}')
        observe_result(p, '{"context":{"phase":"executing"}}')
        s=execution_summary(p)
        self.assertEqual(s["last_observed_state"], "executing")
        self.assertTrue(s["stop_observed"])
        self.assertEqual(s["final_outcome"], "unknown")

    def test_coverage_does_not_claim_complete_session(self):
        r=parse_reply_text(json.dumps(reply()),cli_rubric="must_ask")
        self.assertIsNone(r["counts_as_complete_sample"])
        self.assertEqual(r["items"]["任务目标"]["coverage"]["scope"], "listed_checkpoints")
        from agentx_intent_judge.report import render_text
        self.assertIn("不代表需求覆盖率", render_text(r))

    def test_real_buffer_stop_is_observed(self):
        p=extract_file(Path("fixtures/packets/default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json"))
        self.assertEqual(p["execution_observation"]["last_observed_state"], "stopped")
        self.assertEqual(p["execution_observation"]["final_outcome"], "unknown")
