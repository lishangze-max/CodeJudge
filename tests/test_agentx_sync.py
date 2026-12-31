import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from agentx_intent_judge.batch import render_summary_markdown, summarize_results
from agentx_intent_judge.cli import main
from agentx_intent_judge.execution import execution_quality
from agentx_intent_judge.extract import extract_file
from agentx_intent_judge.intent_v6 import ITEMS, parse_intent
from agentx_intent_judge.intent_view import build_intent_view
from agentx_intent_judge.required_slots import load_rules, rules_sha256

ROOT = Path(__file__).resolve().parents[1]
REAL_BUFFER = ROOT / "fixtures" / "packets" / "default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json"


class AgentXExecutionMetricsTests(unittest.TestCase):
    def test_real_buffer_populates_execution_metrics_and_quality(self):
        packet = extract_file(REAL_BUFFER)
        obs = packet["execution_observation"]
        self.assertIsInstance(obs.get("total_tool_calls"), int)
        self.assertGreater(obs["total_tool_calls"], 0)
        self.assertIsInstance(obs.get("total_tool_results"), int)
        self.assertGreater(obs["total_tool_results"], 0)
        self.assertGreater(obs["failed_tool_results"], 0)
        self.assertGreater(obs["tool_failure_rate"], 0.0)
        self.assertEqual(obs["noop_or_placeholder_calls"], 0)
        self.assertIsInstance(obs["recovered_after_failure"], bool)

        eq = execution_quality(obs)
        self.assertIn(eq["code"], ("EXEC_OK", "EXEC_WARN", "EXEC_ANOMALY"))
        self.assertEqual(eq["metrics"]["total_tool_calls"], obs["total_tool_calls"])
        self.assertEqual(eq["metrics"]["failed_tool_results"], obs["failed_tool_results"])


class AgentXBatchAndDriftTests(unittest.TestCase):
    def _sample_result(self, sid: str, verdict: str, score: float, raw: float, rules_hash: str) -> dict:
        return {
            "session_id": sid,
            "意图层总评": {"verdict": verdict, "verdict_code": "INTENT_PASS", "score": score},
            "意图识别分": {"score": score, "raw_score": raw},
            "execution_observation": {
                "total_tool_calls": 10,
                "failed_tool_results": 1,
                "tool_failure_rate": 0.1,
                "noop_or_placeholder_calls": 0,
                "recovered_after_failure": True,
            },
            "execution_quality": {"level": "良好", "code": "EXEC_OK", "flags": []},
            "执行层问题": [],
            "技能选择杂质": [],
            "required_slots": {"rules_version": "1.2", "rules_sha256": rules_hash},
        }

    def test_batch_session_identity_and_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / name for name in ("a.json", "b.json")]
            row = self._sample_result("s", "通过", 100, 100, "a" * 64)
            for path in paths:
                path.write_text(json.dumps(row), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "重复会话"):
                summarize_results(paths, allow_mixed_rules=True)
            row["source"] = {"turn": 2}
            paths[1].write_text(json.dumps(row), encoding="utf-8")
            self.assertEqual(summarize_results(paths)["total_sessions"], 2)
            row.update(review_pending=True, 最终分数=0)
            paths[1].write_text(json.dumps(row), encoding="utf-8")
            summary = summarize_results(paths)
            self.assertEqual(summary["pending_review_count"], 1)
            self.assertEqual(summary["mean_intent_score"], 100)
            row["意图识别分"]["score_config_version"] = "other"
            paths[1].write_text(json.dumps(row), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "计分配置"):
                summarize_results(paths)

    def test_summarize_enforces_rules_hash_consistency(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            h1 = rules_sha256(load_rules())
            p1 = d / "a.judge.json"
            p2 = d / "b.judge.json"
            p1.write_text(json.dumps(self._sample_result("s1", "通过", 95.0, 95.0, h1), ensure_ascii=False), encoding="utf-8")
            p2.write_text(json.dumps(self._sample_result("s2", "通过", 90.0, 90.0, h1), ensure_ascii=False), encoding="utf-8")
            summary = summarize_results([p1, p2])
            self.assertTrue(summary["rules_consistent"])
            self.assertEqual(summary["total_sessions"], 2)
            self.assertEqual(summary["mean_intent_score"], 92.5)
            md = render_summary_markdown(summary)
            self.assertIn("AgentX 批量评判汇总报告", md)

            # Different rules hash must fail unless allow_mixed_rules=True
            p2.write_text(json.dumps(self._sample_result("s2", "通过", 90.0, 90.0, "deadbeef" * 8), ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                summarize_results([p1, p2])
            mixed = summarize_results([p1, p2], allow_mixed_rules=True)
            self.assertFalse(mixed["rules_consistent"])

    def test_cli_summarize_and_rules_drift_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            h1 = rules_sha256(load_rules())
            (d / "s1.judge.json").write_text(
                json.dumps(self._sample_result("s1", "通过", 95.0, 95.0, h1), ensure_ascii=False), encoding="utf-8"
            )
            out_sum = d / "summary.json"
            buf_out = io.StringIO()
            with redirect_stdout(buf_out):
                rc = main(["summarize", str(d), "-o", str(out_sum)])
            self.assertEqual(rc, 0)
            self.assertTrue(out_sum.is_file())
            self.assertTrue(out_sum.with_suffix(".md").is_file())

            # A stale projection cannot safely recover which tools asked the user.
            view = build_intent_view({
                "utterance": "缓冲300米",
                "intent_evidence": [{"source": "assistant_statement", "text": "直接缓冲 300 米"}],
                "structural": {},
            })
            view["required_slots"]["rules_sha256"] = "0" * 64
            view_path = d / "stale.view.json"
            view_path.write_text(json.dumps(view, ensure_ascii=False), encoding="utf-8")
            cp = {"requirement": "x", "critical": False, "critical_reason": "x", "basis_refs": ["user_1"],
                  "evidence_refs": ["agent_1"], "status": "正确", "reason": "ok"}
            reply_path = d / "reply.json"
            reply_path.write_text(
                json.dumps({"schema_version": "6", "items": {n: {"checkpoints": [dict(cp)]} for n in ITEMS}}, ensure_ascii=False),
                encoding="utf-8",
            )
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                rc = main(["parse-reply", str(reply_path), "--packet", str(view_path), "-o", str(d / "out.json")])
            self.assertEqual(rc, 1)
            self.assertIn("不一致", err.getvalue())
