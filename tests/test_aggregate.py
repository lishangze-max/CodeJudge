import json
import tempfile
import unittest
from pathlib import Path

from agentx_intent_judge.aggregate import compute, load_scoring, validate_scoring
from agentx_intent_judge.constants import ITEM_NAMES
from agentx_intent_judge.parse_reply import parse_reply_text

P, F, U = "通过", "不通过", "无法判定"


def items(**verdicts):
    base = {"分工判断": P, "任务识别": P, "澄清": P, "参数沿用": P, "执行方式": P}
    base.update(verdicts)
    return {name: {"verdict": base[name]} for name in ITEM_NAMES}


def overall(scoring=None, **verdicts):
    return compute(items(**verdicts), scoring or load_scoring())


class GateTests(unittest.TestCase):
    def test_gate_failure_wins_over_everything_else(self):
        result = overall(任务识别=F)
        self.assertEqual((result["verdict"], result["score"]), (F, 0.0))
        self.assertIn("任务识别", result["reason"])
        self.assertEqual(overall(分工判断=F)["verdict"], F)

    def test_gate_failure_beats_gate_unknown(self):
        self.assertEqual(overall(任务识别=F, 分工判断=U)["verdict"], F)

    def test_gate_unknown_means_unknown(self):
        result = overall(任务识别=U)
        self.assertEqual(result["verdict"], U)
        self.assertIsNone(result["score"])  # no misleading score from the remaining items


class WeightedTests(unittest.TestCase):
    def test_all_pass(self):
        result = overall()
        self.assertEqual((result["verdict"], result["score"]), (P, 100.0))
        self.assertEqual(result["coverage"], {"judged": 3, "total": 3})

    def test_each_single_failure_is_partial(self):
        for item, score in (("澄清", 50.0), ("参数沿用", 70.0), ("执行方式", 80.0)):
            result = overall(**{item: F})
            self.assertEqual((result["verdict"], result["score"]), ("部分通过", score), item)

    def test_clarify_and_params_both_failing_is_fail(self):
        result = overall(澄清=F, 参数沿用=F)
        self.assertEqual((result["verdict"], result["score"]), (F, 20.0))

    def test_unknown_items_leave_the_denominator(self):
        result = overall(参数沿用=U, 执行方式=U)
        self.assertEqual((result["verdict"], result["score"]), (P, 100.0))
        self.assertEqual(result["coverage"], {"judged": 1, "total": 3})
        partial = overall(澄清=F, 参数沿用=U)
        self.assertEqual(partial["score"], 28.6)
        self.assertEqual(partial["verdict"], "部分通过")

    def test_no_weighted_item_judged(self):
        result = overall(澄清=U, 参数沿用=U, 执行方式=U)
        self.assertEqual(result["verdict"], P)
        self.assertIsNone(result["score"])

    def test_result_records_which_scoring_made_it(self):
        result = overall()
        self.assertEqual(result["weights"], {"澄清": 0.5, "参数沿用": 0.3, "执行方式": 0.2})
        self.assertEqual(result["gate_items"], ["分工判断", "任务识别"])
        self.assertEqual(result["thresholds"], {"pass": 90, "partial": 25})
        self.assertEqual(result["scoring_version"], "1")

    def test_custom_weights_change_the_outcome_without_rerunning_anything(self):
        custom = validate_scoring(
            {
                "version": "x",
                "gate_items": ["任务识别"],
                "weights": {"澄清": 1, "参数沿用": 1, "执行方式": 1, "分工判断": 1},
                "pass_threshold": 100,
                "partial_threshold": 50,
            }
        )
        self.assertEqual(overall(custom, 分工判断=F)["verdict"], "部分通过")


class ScoringConfigTests(unittest.TestCase):
    def test_default_file_is_valid(self):
        self.assertEqual(load_scoring()["version"], "1")

    def test_bad_configs_are_rejected(self):
        good = json.loads(json.dumps(load_scoring()))
        for mutate in (
            lambda d: d.update(extra=1),
            lambda d: d["weights"].update({"不存在": 1}),
            lambda d: d["weights"].update({"任务识别": 1}),
            lambda d: d["weights"].update({"澄清": 0}),
            lambda d: d.update(partial_threshold=95),
            lambda d: d.pop("version"),
        ):
            bad = json.loads(json.dumps(good))
            mutate(bad)
            with self.assertRaises(ValueError):
                validate_scoring(bad)

    def test_missing_or_broken_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                load_scoring(Path(tmp) / "nope.json")
            broken = Path(tmp) / "b.json"
            broken.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_scoring(broken)


class ReplyAggregationTests(unittest.TestCase):
    def reply(self, model_overall, **verdicts):
        body = {name: {**item, "reason": "r", "evidence": []} for name, item in items(**verdicts).items()}
        return json.dumps({"schema_version": "3", "items": body, "意图层总评": {"verdict": model_overall}})

    def test_program_overall_replaces_model_overall(self):
        result = parse_reply_text(self.reply("通过", 澄清=F), cli_rubric="must_ask", require_schema=True)
        self.assertEqual(result["意图层总评"]["verdict"], "部分通过")
        self.assertEqual(result["model_overall"]["verdict"], "通过")
        self.assertTrue(any("不一致" in note and "最终以程序计算为准" in note for note in result["需抽查点"]))

    def test_agreement_adds_no_note(self):
        result = parse_reply_text(self.reply("部分通过", 澄清=F), cli_rubric="must_ask", require_schema=True)
        self.assertEqual(result["需抽查点"], [])


if __name__ == "__main__":
    unittest.main()
