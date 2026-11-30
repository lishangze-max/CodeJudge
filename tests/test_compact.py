import copy
import json
import unittest

from agentx_intent_judge.intent_v6 import ITEMS, expand_compact, parse_intent
from agentx_intent_judge.parse_reply import parse_reply_text
from agentx_intent_judge.recovery import apply_repair, build_repair_messages, sanitize_reply

PACKET = {"utterance": "缓冲300米", "intent_evidence": [{"source": "assistant_statement", "text": "按300米缓冲"}]}


def compact_cp(**over):
    cp = {"requirement": "缓冲300米", "critical": False, "critical_reason": "展示",
          "basis_refs": ["user_1"], "evidence_refs": ["agent_1"], "status": "正确", "reason": "明确"}
    cp.update(over)
    return cp


def payload(**over):
    return {"schema_version": "6", "items": {n: {"checkpoints": [compact_cp(**over)]} for n in ITEMS}}


class CompactTests(unittest.TestCase):
    def test_program_fills_text_from_refs(self):
        out = expand_compact(payload(), PACKET)
        cp = out["items"]["任务目标"]["checkpoints"][0]
        self.assertEqual(cp["basis"], "缓冲300米")
        self.assertEqual(cp["evidence"], ["按300米缓冲"])
        self.assertTrue(cp["text_filled_by_program"])

    def test_old_style_text_untouched(self):
        p = payload()
        for item in p["items"].values():
            item["checkpoints"][0].update(basis="缓冲300米", evidence=["按300米缓冲"])
        out = expand_compact(p, PACKET)
        self.assertNotIn("text_filled_by_program", out["items"]["任务目标"]["checkpoints"][0])
        self.assertEqual(expand_compact(out, PACKET), out)

    def test_compact_reply_parses_end_to_end(self):
        r = parse_reply_text(json.dumps(payload()), packet=PACKET, cli_rubric="must_ask", require_schema=True)
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_PASS")

    def test_wrong_role_refs_still_rejected(self):
        with self.assertRaisesRegex(ValueError, "来源角色"):
            parse_intent(payload(basis_refs=["agent_1"]), PACKET, "must_ask")
        with self.assertRaisesRegex(ValueError, "来源角色"):
            parse_intent(payload(evidence_refs=["user_1"]), PACKET, "must_ask")


class IsolationTests(unittest.TestCase):
    def bad(self, **over):
        p = payload()
        p["items"]["对象绑定"]["checkpoints"][0].update(over)
        return p

    def test_isolation_keeps_model_criticality(self):
        clean, errors = sanitize_reply(self.bad(evidence_refs=["nope"], critical=False), PACKET)
        cp = clean["items"]["对象绑定"]["checkpoints"][0]
        self.assertEqual(len(errors), 1)
        self.assertEqual(cp["status"], "证据不足")
        self.assertFalse(cp["critical"])
        self.assertTrue(cp["basis_is_placeholder"])
        self.assertEqual(cp["original_status"], "正确")

    def test_noncritical_isolation_does_not_make_overall_undetermined(self):
        # 任务目标 etc. stay 非关键 here; one isolated non-critical checkpoint must not sink the verdict.
        clean, _ = sanitize_reply(self.bad(evidence_refs=["nope"]), PACKET)
        r = parse_intent(clean, PACKET, "must_ask")
        # It is not 无法判定 (the isolated checkpoint is non-critical). Each dimension here has a single checkpoint,
        # so losing one costs that whole dimension (25 of 100 points): the band says 部分通过, not 通过.
        self.assertNotEqual(r["意图层总评"]["verdict_code"], "INTENT_UNDETERMINED")
        self.assertEqual(r["意图层总评"]["verdict_code"], "INTENT_PARTIAL_BAND")
        self.assertEqual(r["意图识别分"]["score"], 75.0)
        self.assertEqual(r["diagnostics"]["isolated_checkpoint_count"], 1)

    def test_isolated_original_error_is_surfaced(self):
        clean, _ = sanitize_reply(self.bad(status="错误", evidence_refs=["nope"]), PACKET)
        r = parse_intent(clean, PACKET, "must_ask")
        self.assertEqual(r["diagnostics"]["isolated_original_errors"], 1)
        self.assertTrue(any("已隔离" in x for x in r["需抽查点"]))

    def test_isolated_checkpoint_does_not_cover_declared_parameter(self):
        packet = dict(PACKET, declared_parameters={"p": {"kind": "distance", "source_ref": "user_1", "user_value": "300米"}})
        p = payload()
        p["items"]["约束理解"]["checkpoints"][0].update(evidence_refs=["nope"])
        clean, _ = sanitize_reply(p, packet)
        r = parse_intent(clean, packet, "must_ask")
        self.assertIn("p", r["diagnostics"]["unbound_declared_parameters"])

    def test_structural_errors_still_reject(self):
        p = payload()
        p["items"]["任务目标"]["checkpoints"][0]["status"] = "乱写"
        with self.assertRaises(ValueError):
            sanitize_reply(p, PACKET)

    def test_empty_evidence_for_correct_is_isolated_not_rejected(self):
        _, errors = sanitize_reply(self.bad(evidence_refs=[]), PACKET)
        self.assertEqual(len(errors), 1)


class RepairTests(unittest.TestCase):
    def test_repair_request_is_narrow_and_has_no_full_texts(self):
        packet = dict(PACKET, intent_evidence=[{"source": "assistant_statement", "text": "按300米缓冲" + "很长" * 500}])
        p = payload()
        p["items"]["对象绑定"]["checkpoints"][0]["evidence_refs"] = ["nope"]
        _, errors = sanitize_reply(p, packet)
        msgs = build_repair_messages(errors, packet)
        body = json.loads(msgs[1]["content"])
        self.assertEqual(len(body["errors"]), 1)
        self.assertTrue(all(len(r["preview"]) <= 100 for r in body["catalog_index"]))
        self.assertLess(len(msgs[1]["content"]), 2000)

    def test_repair_changes_only_refs(self):
        p = payload()
        p["items"]["对象绑定"]["checkpoints"][0].update(evidence_refs=["nope"], critical=True, status="错误")
        _, errors = sanitize_reply(p, PACKET)
        fixes = {"fixes": [{"dimension": "对象绑定", "index": 0, "evidence_refs": ["agent_1"],
                            "status": "正确", "critical": False}]}
        merged = apply_repair(p, errors, fixes)
        cp = merged["items"]["对象绑定"]["checkpoints"][0]
        self.assertEqual(cp["status"], "错误")
        self.assertTrue(cp["critical"])
        clean, remaining = sanitize_reply(merged, PACKET)
        self.assertEqual(remaining, [])
        self.assertEqual(clean["items"]["对象绑定"]["checkpoints"][0]["evidence"], ["按300米缓冲"])

    def test_repair_ignores_unrequested_checkpoints(self):
        p = payload()
        p["items"]["对象绑定"]["checkpoints"][0]["evidence_refs"] = ["nope"]
        _, errors = sanitize_reply(p, PACKET)
        merged = apply_repair(p, errors, {"fixes": [{"dimension": "任务目标", "index": 0, "evidence_refs": []}]})
        self.assertEqual(merged["items"]["任务目标"]["checkpoints"][0]["evidence_refs"], ["agent_1"])


if __name__ == "__main__":
    unittest.main()
