import unittest

from agentx_intent_judge.intent_score import DIMENSIONS, intent_score, load_score_config, validate_score_config
from agentx_intent_judge.intent_v6 import overall_verdict


def cp(status, critical=False):
    return {"status": status, "critical": critical}


def run(**per_dim):
    items = {n: {"checkpoints": [cp("正确")]} for n in DIMENSIONS}
    for name, cps in per_dim.items():
        items[name] = {"checkpoints": cps}
    checks = [c for n in DIMENSIONS for c in items[n]["checkpoints"]]
    score = intent_score(items)
    return overall_verdict(checks, score), score


class BandTests(unittest.TestCase):
    def test_shipped_bands_are_90_and_60_and_marked_uncalibrated(self):
        bands = load_score_config()["bands"]
        self.assertEqual((bands["pass"], bands["partial"], bands["calibrated"]), (90, 60, False))

    def test_bad_bands_rejected(self):
        good = load_score_config()
        for bad in ({**good, "bands": {"pass": 50, "partial": 60, "calibrated": False}},
                    {**good, "bands": {"pass": 90, "partial": 60}},
                    {**good, "bands": {"pass": 90, "partial": 60, "calibrated": "no"}},
                    {**good, "bands": {"pass": 101, "partial": 60, "calibrated": False}}):
            with self.assertRaises(ValueError):
                validate_score_config(bad)

    def test_all_correct_passes(self):
        v, s = run()
        self.assertEqual((v["verdict_code"], s["score"]), ("INTENT_PASS", 100.0))

    def test_score_at_or_above_90_passes_even_with_a_noncritical_error(self):
        v, s = run(澄清决策=[cp("正确"), cp("错误")])  # 30+25+30+7.5 = 92.5
        self.assertEqual(s["score"], 92.5)
        self.assertEqual(v["verdict_code"], "INTENT_PASS")

    def test_score_between_60_and_90_is_partial(self):
        v, s = run(约束理解=[cp("错误")])  # 30+25+0+15 = 70
        self.assertEqual(s["score"], 70.0)
        self.assertEqual(v["verdict_code"], "INTENT_PARTIAL_BAND")

    def test_score_below_60_fails_without_any_critical_problem(self):
        v, s = run(任务目标=[cp("错误")], 约束理解=[cp("错误")])  # 25+15 = 40
        self.assertEqual(s["score"], 40.0)
        self.assertEqual(v["verdict_code"], "INTENT_FAIL_BAND")

    def test_band_edges(self):
        # 90 exactly: task 100, object 100, constraint 100, clarity 0 -> 85; use weights via one dimension instead
        v, s = run(任务目标=[cp("正确"), cp("正确"), cp("错误")])  # T 66.7 -> 20 + 25 + 30 + 15 = 90.0
        self.assertEqual(s["score"], 90.0)
        self.assertEqual(v["verdict_code"], "INTENT_PASS")
        v, s = run(对象绑定=[cp("错误")], 澄清决策=[cp("错误")])  # 30 + 0 + 30 + 0 = 60
        self.assertEqual(s["score"], 60.0)
        self.assertEqual(v["verdict_code"], "INTENT_PARTIAL_BAND")

    def test_critical_problems_ignore_the_score(self):
        v, s = run(澄清决策=[cp("错误", True)])
        self.assertEqual((v["verdict_code"], s["score"]), ("INTENT_FAIL_CRITICAL", 0.0))
        v, s = run(澄清决策=[cp("正确"), cp("证据不足", True)])
        self.assertGreaterEqual(s["score"], 60)
        self.assertEqual(v["verdict_code"], "INTENT_UNDETERMINED")

    def test_noncritical_unknown_with_high_score_is_pass_with_unknown(self):
        v, s = run(任务目标=[cp("正确", True)] * 9 + [cp("证据不足")])  # T = 27/28 -> 96.4
        self.assertGreaterEqual(s["score"], 90)
        self.assertEqual(v["verdict_code"], "INTENT_PASS_WITH_UNKNOWN")

    def test_nothing_judged(self):
        items = {n: {"checkpoints": [cp("不适用")]} for n in DIMENSIONS}
        checks = [c for n in DIMENSIONS for c in items[n]["checkpoints"]]
        self.assertEqual(overall_verdict(checks, intent_score(items))["verdict_code"], "INTENT_NOT_APPLICABLE")
        items = {n: {"checkpoints": [cp("证据不足")]} for n in DIMENSIONS}
        checks = [c for n in DIMENSIONS for c in items[n]["checkpoints"]]
        self.assertEqual(overall_verdict(checks, intent_score(items))["verdict_code"], "INTENT_UNDETERMINED")

    def test_reason_says_the_bands_are_uncalibrated(self):
        v, _ = run(澄清决策=[cp("正确"), cp("错误")])
        self.assertIn("未经人工标注校准", v["reason"])


if __name__ == "__main__":
    unittest.main()
