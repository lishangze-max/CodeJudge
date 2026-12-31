import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from agentx_intent_judge.audit import digest
from agentx_intent_judge.benchmark.gold import DEFAULT_GOLD, load_gold
from agentx_intent_judge.benchmark.report import _interval
from agentx_intent_judge.cli import main
from agentx_intent_judge.judge_api import JudgeRequestError


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def simulated(client, messages):
    packet = json.loads(messages[1]["content"])
    ref, record = next((k, r) for k, r in packet["source_catalog"].items() if r["role"] == "agent")
    ratings = []
    for cp in packet["checkpoints"]:
        key = cp["checkpoint_id"]
        wrong = key == "GIS-029-V04" and ref == "agent_1"
        ratings.append(dict(checkpoint_id=key, status="E" if wrong else "C",
                            reason="模拟裁判", evidence=[dict(ref=ref, quote=record["text"])]))
    return json.dumps(dict(schema_version="7", case_id=packet["case_id"], ratings=ratings))


@unittest.skipUnless(find_spec("geoai_chat_intent_judge"), "GeoAIChat adapter not installed")
class BatchTests(unittest.TestCase):
    def test_tiny_nonzero_bound_preserves_lead_direction(self):
        interval = dict(full_delta_interval=[-0.14, 0], full_delta_interval_exact=["-7/50", "-1/400"])
        self.assertEqual(_interval(interval), "[-0.14, -0.0025]")

    @classmethod
    def setUpClass(cls):
        cls.cases = load_gold()[1]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.a, self.b, self.out = [self.root / k for k in ("a", "b", "out")]
        self.a.mkdir()
        self.b.mkdir()
        self.cfg, self.gold = self.root / "config.json", self.root / "gold.jsonl"
        write(self.cfg, dict(model="sim", base_url="https://example.invalid", api_key="dont-log", retries=1))
        self.subset("GIS-029")
        self.args = ["batch-v51", "--agentx", self.a, "--geoai-chat", self.b, "--config", self.cfg,
                     "--out-dir", self.out, "--retry-delay", "0", "--gold", self.gold]
        mock = patch("agentx_intent_judge.judge_api.call_judge", side_effect=simulated)
        self.call = mock.start()
        self.addCleanup(mock.stop)

    def subset(self, *ids):
        cases = {k: self.cases[k] for k in ids}
        header = dict(gold_version="test-subset", gold_sha256=digest(cases))
        self.gold.write_text("".join(json.dumps(r) + "\n" for r in [header, *cases.values()]), encoding="utf-8")

    def inputs(self, cid="GIS-029", run="", text="只读分析并保存为 terrain.png"):
        cmd = self.cases[cid]["command"]
        turns = [dict(role=r, content=[dict(type="text", text=t)]) for r, t in [("user", cmd), ("assistant", text)]]
        write(self.a/run/f"{cid}.json", dict(agent=dict(state=dict(session_id="sim-"+cid, context=turns))))
        write(self.b/run/f"{cid}.json", dict(messages=turns))

    def invoke(self, *extra, code=0):
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            actual = main(list(map(str, [*self.args, *extra])))
        self.assertEqual(actual, code, log.getvalue()[-600:])
        return log.getvalue()

    def report(self):
        return read(self.out / "comparison.json")

    def test_full_116(self):
        self.args = self.args[:-2]
        for cid in self.cases:
            self.inputs(cid)
        self.invoke()
        result = self.report()
        self.assertEqual(result["batch"]["counts"], {"completed": 232})
        self.assertEqual(result["summary"]["selected"], 116)
        self.assertEqual(result["gold_version"], "5.2-active")
        self.assertEqual(result["dimensions"]["D4"]["total_weight"], "86")
        self.assertEqual(result["summary"]["geoai_chat_mean"], 100)
        self.assertEqual(result["summary"]["paired_delta"], -0.05)
        self.assertEqual(result["diagnostics"]["core_states"]["agentx"], {"核心全对": 116})
        self.assertEqual(result["diagnostics"]["dimensions"]["D4"]["cases"], 38)
        self.assertEqual(len(result["categories"]), 4)
        self.assertEqual(self.call.call_count, 232)
        self.assertNotIn("dont-log", (self.out / "plan.json").read_text("utf-8"))
        self.assertIn("GeoAIChat 领先", (self.out / "comparison.md").read_text("utf-8"))
        self.invoke("--resume")
        self.assertEqual(self.call.call_count, 232)
        self.assertEqual(self.report()["batch"]["counts"], {"reused": 232})
        self.assertEqual(self.report()["summary"], result["summary"])

    def test_default_resume_rejects_v51_gold(self):
        self.args = self.args[:-2]
        self.inputs()
        self.invoke(code=1)  # The other 115 cases have no input.
        self.assertEqual(self.call.call_count, 2)
        log = self.invoke("--resume", "--gold", DEFAULT_GOLD.with_name("gis_v51.jsonl"), code=1)
        self.assertIn("续评计划不匹配", log)
        self.assertEqual(self.call.call_count, 2)

    def test_partial_and_fill_missing(self):
        self.subset("GIS-029", "GIS-010")
        self.inputs()
        self.invoke(code=1)
        r = self.report()
        self.assertEqual(r["summary"]["selected"], 1)
        self.assertEqual(r["batch"]["counts"]["missing"], 2)
        self.assertEqual(r["cases"][1]["full_delta_interval"], [-100, 100])
        self.assertEqual(read(self.out/"progress.json")["state"], "partial")
        self.inputs("GIS-010")
        self.invoke("--resume")
        self.assertEqual(self.call.call_count, 4)
        self.assertEqual(self.report()["summary"]["selected"], 2)

    def test_interrupt_and_resume(self):
        self.inputs()
        self.call.side_effect = lambda *args: simulated(*args) if self.call.call_count == 1 else self.interrupt()
        self.invoke(code=130)
        self.assertEqual(read(self.out/"progress.json")["state"], "interrupted")
        self.call.side_effect = simulated
        self.invoke("--resume")
        self.assertEqual(self.call.call_count, 3)
        self.assertEqual(self.report()["batch"]["counts"], dict(reused=1, completed=1))

    def interrupt(self):
        raise KeyboardInterrupt

    def test_retry_backoff_and_bad_reply(self):
        self.inputs()
        def flaky(client, messages):
            self.assertEqual(client.retries, 0)
            if self.call.call_count == 1:
                raise JudgeRequestError("limit", 429)
            if self.call.call_count == 2:
                return "bad reply"
            return simulated(client, messages)
        self.call.side_effect = flaky
        with patch("agentx_intent_judge.benchmark.batch.time.sleep") as sleep:
            self.invoke("--retries", "2", "--retry-delay", "0.25")
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.25, 0.5])
        self.assertEqual(self.report()["batch"]["retries"], 2)
        self.assertEqual(self.call.call_count, 4)

    def test_permanent_and_network_errors(self):
        self.inputs()
        self.call.side_effect = [JudgeRequestError("dont-log", 401), TimeoutError(), TimeoutError()]
        self.invoke(code=1)
        self.assertEqual(self.call.call_count, 3)
        self.assertEqual(self.report()["batch"]["counts"], {"failed": 2})
        self.assertEqual(self.report()["summary"]["full_delta_interval"], [-100, 100])
        self.assertNotIn("dont-log", (self.out/"progress.json").read_text("utf-8"))
        self.call.side_effect = simulated
        self.invoke("--resume")
        self.assertEqual(self.call.call_count, 5)

    def test_revalidate_cache(self):
        self.inputs()
        self.invoke()
        cached = self.out/"agentx"/"GIS-029.1.json"
        data = read(cached)
        data["score"] = 0
        write(cached, data)
        self.invoke("--resume")
        self.assertEqual(self.call.call_count, 3)
        self.assertEqual(read(cached)["score"], 93.75)
        self.inputs(text="另一份回答")
        self.invoke("--resume")
        self.assertEqual(self.call.call_count, 5)
        self.invoke(code=1)
        write(self.cfg, dict(read(self.cfg), model="other"))
        self.invoke("--resume", code=1)
        self.assertEqual(self.call.call_count, 5)

    def test_invalid_command_not_sent(self):
        self.inputs()
        write(self.b/"GIS-029.json", dict(messages=[dict(role="user",content="另一任务")]))
        self.invoke(code=1)
        self.assertEqual(self.call.call_count, 1)
        self.assertEqual(self.report()["batch"]["counts"], {"completed":1, "invalid":1})

    def test_planned_runs(self):
        for run in ("a", "b"):
            self.inputs(run=run)
        self.invoke("--runs", "a", "b")
        self.assertEqual(self.call.call_count, 4)
        self.assertEqual(self.report()["summary"]["selected"], 1)
        self.assertEqual(self.report()["run_ids"], ["a","b"])
        self.invoke("--runs", "a", "--resume", code=1)
        self.invoke("--runs", "../escape", code=1)
        self.assertEqual(self.call.call_count, 4)

    def test_invalidated_cache_never_reenters_comparison(self):
        self.inputs()
        self.invoke()
        path = self.out / "agentx" / "GIS-029.1.json"
        old = read(path)
        old["request_audit"]["temperature"] = 0.9
        write(path, old)
        self.call.side_effect = TimeoutError()
        self.invoke("--resume", "--retries", "0", code=1)
        self.assertFalse(path.exists())
        self.assertEqual(len(list(path.parent.glob("*.stale"))), 1)
        self.assertEqual(self.report()["summary"]["selected"], 0)
        self.assertEqual(self.report()["batch"]["counts"], {"failed": 1, "reused": 1})
        self.assertEqual(self.call.call_count, 3)

    def test_unresolved_unknown_is_not_a_transport_retry(self):
        self.inputs()
        def no_evidence(client, messages):
            payload = json.loads(simulated(client, messages))
            payload["ratings"][0].update(status="U", unknown_reason="U03", evidence=[])
            return json.dumps(payload)
        self.call.side_effect = no_evidence
        self.invoke()
        self.assertEqual(self.call.call_count, 2)
        report = self.report()
        self.assertEqual(report["summary"]["selected"], 0)
        self.assertEqual(report["diagnostics"]["unknown_reasons"]["agentx"], {"U03": 1})
        self.assertEqual(report["batch"]["retries"], 0)
        self.assertEqual(report["conclusion"], "仅描述性结果")

    def test_input_limit_no_requests(self):
        self.inputs()
        write(self.cfg, dict(read(self.cfg), max_input_bytes=4))
        self.invoke(code=1)
        self.call.assert_not_called()
        self.assertEqual(self.report()["batch"]["counts"], {"invalid": 2})

    def test_geobench_task_completion_survives_resume(self):
        self.inputs()
        decisions = iter([True, False])

        def judge(client, messages):
            self.assertIn("task_completed", messages[0]["content"])
            completed = next(decisions)
            return json.dumps(dict(json.loads(simulated(client, messages)), task_completed=completed,
                                   task_completed_reason="" if completed else "未导出"))

        self.call.side_effect = judge
        self.invoke()
        perf = self.report()["performance"]
        self.assertEqual(perf["paired"]["outcome_count"], 1)
        self.assertEqual(perf["paired"]["both_success"], 0)
        self.assertEqual(sorted(p["success_rate_pct"] for p in perf["platforms"].values()), [0, 100])
        self.invoke("--resume")
        self.assertEqual(self.call.call_count, 2)
        self.assertEqual(self.report()["performance"], perf)

    def test_product_metrics_and_reverified_execution(self):
        self.inputs()
        path = self.a / "GIS-029.json"
        session = read(path)
        user, answer = session["agent"]["state"]["context"]
        user["created_at"] = "2026-01-01T00:00:00"
        answer.update(finished_at="2026-01-01T00:00:08", usage=dict(input_tokens=11,output_tokens=9))
        write(path, session)
        self.invoke()
        first = self.report()
        a = first["performance"]["platforms"]["agentx"]
        self.assertEqual(a["total_tokens"]["total"], 20)
        self.assertEqual(a["task_total_time_seconds"]["mean"], 8)
        self.assertIsNone(a["success_rate_pct"])
        extra = self.root / "measured.jsonl"
        extra.write_text("\n".join(json.dumps(dict(adapter=k, case_id="GIS-029", source="review",
                             status="success", reason="verified", **fields)) for k, fields in
                             [("agentx", {}), ("geoai-chat", dict(total_tokens=77, task_total_time_seconds=5))]))
        self.invoke("--resume", "--measurements", extra)
        self.assertEqual(self.call.call_count, 2)
        report = self.report()
        self.assertEqual(report["summary"], first["summary"])
        self.assertEqual(report["performance"]["paired"]["both_success"], 1)
        self.assertEqual(report["performance"]["paired"]["total_tokens"]["geoai-chat"]["mean"], 77)
        self.assertIn("任务成功率与性能", (self.out/"comparison.md").read_text("utf-8"))
