"""Unit tests for unified tool-call accuracy (AgentX & GeoAIChat shared)."""
from pathlib import Path
import unittest

from agentx_intent_judge.extract import extract_session, read_json_file
from agentx_intent_judge.tool_accuracy import (
    aggregate_tool_accuracy,
    classify_failure,
    compute_tool_accuracy,
    normalize_args_hash,
)


class ToolAccuracyTests(unittest.TestCase):
    def test_empty_events(self):
        res = compute_tool_accuracy([])
        self.assertEqual(res["total_calls"], 0)
        self.assertEqual(res["accurate_calls"], 0)
        self.assertIsNone(res["accuracy"])
        self.assertIsNone(res["accuracy_pct"])

    def test_canonical_formula_with_noop_fail_and_duplicate(self):
        h1 = normalize_args_hash({"operation": "list"})
        h2 = normalize_args_hash({"code": "arcpy.analysis.Buffer(...)"})
        h_noop = normalize_args_hash({"code": "print('noop')"})
        events = [
            {"call_ref": "c1", "tool_name": "builtin_pro_layout", "args_hash": h1, "is_noop": False, "failed": False},
            # Consecutive identical args after success -> redundant_duplicate
            {"call_ref": "c2", "tool_name": "builtin_pro_layout", "args_hash": h1, "is_noop": False, "failed": False},
            # 3rd consecutive repeat -> still redundant_duplicate
            {"call_ref": "c3", "tool_name": "builtin_pro_layout", "args_hash": h1, "is_noop": False, "failed": False},
            # Failed call -> failed
            {"call_ref": "c4", "tool_name": "builtin_run_arcpy", "args_hash": h2, "is_noop": False, "failed": True, "failure_category": "agent_api_script_error"},
            # Retry of failed call with same args -> NOT duplicate, counts as accurate!
            {"call_ref": "c5", "tool_name": "builtin_run_arcpy", "args_hash": h2, "is_noop": False, "failed": False},
            # No-op placeholder -> noop_placeholder
            {"call_ref": "c6", "tool_name": "builtin_run_arcpy", "args_hash": h_noop, "is_noop": True, "failed": False},
        ]
        res = compute_tool_accuracy(events)
        self.assertEqual(res["total_calls"], 6)
        self.assertEqual(res["accurate_calls"], 2)
        self.assertEqual(res["failed_calls"], 1)
        self.assertEqual(res["noop_placeholder_calls"], 1)
        self.assertEqual(res["redundant_duplicate_calls"], 2)
        self.assertEqual(res["duplicate_call_refs"], ["c2", "c3"])
        self.assertAlmostEqual(res["accuracy"], round(2 / 6, 4))
        self.assertEqual(res["failure_breakdown"], {"agent_api_script_error": 1})
        self.assertEqual(res["by_tool"]["builtin_pro_layout"]["accurate"], 1)
        self.assertEqual(res["by_tool"]["builtin_pro_layout"]["redundant_duplicate"], 2)

    def test_classify_failure_categories(self):
        self.assertEqual(classify_failure("builtin_pro_project", "project.save 失败：主线程占用"), "env_host_error")
        self.assertEqual(classify_failure("builtin_list_dir", "目录不存在: attachments"), "exploratory_not_found")
        self.assertEqual(classify_failure("builtin_pro_map", "unknown operation: set_extent"), "agent_arg_schema_error")
        self.assertEqual(classify_failure("builtin_buffer", "图层不在当前活动地图中"), "agent_context_error")
        self.assertEqual(classify_failure("builtin_run_arcpy", "Traceback: AttributeError: no attribute listDatabases"), "agent_api_script_error")

    def test_aggregate_micro_and_macro(self):
        s1 = compute_tool_accuracy([
            {"tool_name": "t1", "args_hash": "a", "is_noop": False, "failed": False},
            {"tool_name": "t1", "args_hash": "b", "is_noop": False, "failed": False},
        ])  # 100% (2/2)
        s2 = compute_tool_accuracy([
            {"tool_name": "t1", "args_hash": "a", "is_noop": False, "failed": False},
            {"tool_name": "t2", "args_hash": "b", "is_noop": True, "failed": False},
            {"tool_name": "t2", "args_hash": "c", "is_noop": True, "failed": False},
            {"tool_name": "t2", "args_hash": "d", "is_noop": False, "failed": True, "failure_category": "other_failure"},
        ])  # 25% (1/4)
        agg = aggregate_tool_accuracy([s1, s2])
        self.assertEqual(agg["total_calls"], 6)
        self.assertEqual(agg["accurate_calls"], 3)
        self.assertAlmostEqual(agg["micro_accuracy"], 0.5)
        self.assertAlmostEqual(agg["macro_accuracy"], 0.625)
        self.assertEqual(agg["by_tool"]["t1"]["accuracy"], 1.0)
        self.assertEqual(agg["by_tool"]["t2"]["accuracy"], 0.0)

    def test_agentx_real_fixture_extracts_tool_accuracy(self):
        fixture = Path("fixtures/packets/default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json")
        if not fixture.is_file():
            self.skipTest("fixture not present")
        data, encoding, size, path = read_json_file(fixture)
        packet = extract_session(data, source_path=path, encoding=encoding, size=size)
        tca = (packet.get("execution_observation") or {}).get("tool_call_accuracy")
        self.assertIsInstance(tca, dict)
        self.assertGreater(tca["total_calls"], 0)
        self.assertEqual(tca["total_calls"], packet["execution_observation"]["total_tool_calls"])
        self.assertIsNotNone(tca["accuracy"])


if __name__ == "__main__":
    unittest.main()
