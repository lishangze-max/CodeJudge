import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agentx_intent_judge.benchmark.adjudication import adjudicate
from agentx_intent_judge.benchmark.gold import load_gold, load_config
from agentx_intent_judge.benchmark.performance import build_performance, measure, measurements


class ProductMetricsTests(unittest.TestCase):
    def test_agent_usage_and_time(self):
        ctx = [dict(role="user", created_at="2026-01-01T10:00:00"),
               dict(role="assistant", created_at="2026-01-01T10:00:01",
                    finished_at="2026-01-01T10:01:04.5",
                    usage=dict(input_tokens=200, output_tokens=30, cache_input_tokens=120))]
        session = dict(agent=dict(state=dict(context=ctx)))
        r = measure(session, "agentx")
        self.assertEqual(r["total_tokens"], 230)
        self.assertEqual(r["task_total_time_seconds"], 64.5)
        ctx[1].pop("finished_at")
        self.assertIsNone(measure(session, "agentx")["task_total_time_seconds"])
        ctx.append(dict(role="assistant"))
        self.assertIsNone(measure(session, "agentx")["total_tokens"])

    def test_geo_no_usage_not_zero(self):
        s = dict(startedAt="2026-01-01T00:00:00Z", endedAt="2026-01-01T08:01:10+08:00",
                 messages=[dict(role="user"), dict(role="assistant")], stats=dict(totalMessages=2))
        row = measure(s, "geoai-chat")
        self.assertIsNone(row["task_total_time_seconds"])
        self.assertIsNone(row["total_tokens"])
        self.assertEqual(row["session_seconds"], 70)
        s["stats"]["totalTokens"] = 45
        self.assertEqual(measure(s, "geoai-chat")["total_tokens"], 45)
        s["messages"][1]["usage"] = dict(prompt_tokens=8, completion_tokens=1)
        self.assertEqual(measure(s, "geoai-chat")["total_tokens"], 45)
        part = measure(s, "geoai-chat", start=0, end=2, single=False)
        self.assertEqual(part["total_tokens"], 9)
        self.assertIsNone(part["session_seconds"])

    def test_v1_task_requires_valid_receipt_and_does_not_affect_intent(self):
        case = load_gold()[1]["GIS-029"]
        view = dict(source_catalog={
            "u": dict(role="user", text=case["command"], source="user_turn"),
            "a": dict(role="agent", text="已完成", source="assistant_statement"),
            "r": dict(role="agent", text="成功导出 ruggedness.png", source="tool_result"),
            "x": dict(role="agent", text="失败", source="tool_result", failed=True)})
        def run(status, ref, quote):
            raw = dict(schema_version="7", case_id="GIS-029", ratings=[],
                       task_outcome=dict(status=status, reason="结果核对", evidence=[dict(ref=ref, quote=quote)]))
            result = adjudicate(case, view, json.dumps(raw), load_config(), metrics_version=1)
            self.assertIsNone(result["score"])
            return result["task_outcome"]["status"]
        self.assertEqual(run("success", "r", "成功导出"), "success")
        self.assertEqual(run("success", "a", "已完成"), "unknown")
        self.assertEqual(run("success", "x", "失败"), "unknown")
        self.assertEqual(run("failed", "x", "失败"), "failed")
        self.assertEqual(run("success", "r", "编造的引文"), "unknown")
        view["product_metrics"] = {"system_failure": "timeout"}
        self.assertEqual(run("success", "r", "成功导出"), "system_failure")

    def test_geobench_completion(self):
        case = load_gold()[1]["GIS-029"]
        view = dict(source_catalog={"u": dict(role="user", text=case["command"], source="user_turn"),
                                    "a": dict(role="agent", text="已返回结果", source="assistant_statement")})
        for value, expected in [(True, "success"), (False, "failed"), ("false", "unknown"), (1, "unknown")]:
            raw = dict(schema_version="7", case_id="GIS-029", ratings=[],
                       task_completed=value, task_completed_reason="缺少输出")
            result = adjudicate(case, view, json.dumps(raw), load_config())
            self.assertIsNone(result["score"])
            self.assertEqual(result["task_outcome"]["status"], expected)
            if type(value) is bool:
                self.assertEqual(result["task_outcome"]["reason"], "" if value else "缺少输出")

    def test_system_failures_and_measurement_priority(self):
        report = dict(cases=[dict(case_id="1", category="制图")], run_ids=["1"], categories={})
        for failure in ("agentx_waiting_input", "empty_terminal_events"):
            session = dict(agent=dict(state=dict(context=[dict(role="user")], failure_type=failure)))
            metrics = measure(session, "agentx")
            sides = {"agentx": {("1", "1"): dict(product_metrics=metrics)},
                     "geoai-chat": {("1", "1"): dict(task_outcome=dict(status="failed"))}}
            observed = {(k, "1", "1"): dict(source="external", status="success", reason="ok") for k in sides}
            stats = build_performance(report, sides, observed)["platforms"]
            self.assertEqual(stats["agentx"]["counts"]["system_failure"], 1)
            self.assertEqual(stats["geoai-chat"]["success_rate_pct"], 0)

    def test_outcome_denominator_and_joint_measurements(self):
        cases = [dict(case_id=str(i), category="制图") for i in range(4)]
        report = dict(cases=cases, run_ids=["1"], categories={"制图": {}})
        def samples(states):
            return {(str(i), "1"): dict(task_outcome=dict(status=state),
                    product_metrics=dict(total_tokens=i+1, task_total_time_seconds=10+i))
                    for i, state in enumerate(states)}
        sides = {"agentx": samples(["success", "failed", "system_failure"]),
                 "geoai-chat": samples(["success", "success", "unknown", "success"])}
        r = build_performance(report, sides, unjudged={("agentx","3","1"): {"status":"failed"}})
        a = r["platforms"]["agentx"]
        self.assertEqual(a["denominator"], 3)
        self.assertEqual(a["evaluation_failure_count"], 1)
        self.assertEqual(a["judged_count"], 2)
        self.assertEqual(a["success_rate_pct"], 33.33)
        self.assertEqual(a["coverage_pct"], 75)
        self.assertEqual(a["total_tokens"]["total"], 6)
        self.assertEqual(a["task_total_time_seconds"]["p95"], 12)
        self.assertEqual(a["successful_time_seconds"]["mean"], 10)
        self.assertEqual(r["paired"]["outcome_count"], 2)
        self.assertEqual(r["paired"]["agentx"]["success_rate_pct"], 50)
        self.assertEqual(r["paired"]["both_success"], 1)
        self.assertEqual(r["paired"]["total_tokens"]["agentx"]["n"], 1)

    def test_measurement_validation(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp)/"extra.jsonl"
            row = dict(case_id="GIS-029", run_id="1", adapter="agentx", source="run log")
            for extra in [dict(input_tokens=True), dict(task_total_time_seconds=-1),
                          dict(status="success"), dict(adapter="other"), dict(total_tokens=2.2),
                          dict(input_tokens=3, output_tokens=2, total_tokens=7)]:
                f.write_text(json.dumps({**row, **extra}))
                with self.assertRaises(ValueError):
                    measurements(f, ["GIS-029"], ["1"])
            f.write_text(json.dumps(row)+"\n"+json.dumps(row))
            with self.assertRaises(ValueError):
                measurements(f, ["GIS-029"], ["1"])
