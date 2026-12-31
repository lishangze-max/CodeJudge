import unittest

from agentx_intent_judge.intent_score import DIMENSIONS, intent_score, load_score_config, validate_score_config
from agentx_intent_judge.intent_v6 import overall_opinion


def cp(status, critical=False, requirement="检查点", reason="说明"):
    return {"status": status, "critical": critical, "requirement": requirement, "reason": reason}


def run(**per_dim):
    items = {n: {"checkpoints": [cp("正确")]} for n in DIMENSIONS}
    for name, cps in per_dim.items():
        items[name] = {"checkpoints": cps}
    checks = [c for n in DIMENSIONS for c in items[n]["checkpoints"]]
    score = intent_score(items)
    return overall_opinion(checks, score), score


class ScoreAndOpinionTests(unittest.TestCase):
    def test_shipped_config_has_no_pass_fail_bands(self):
        cfg = load_score_config()
        self.assertNotIn("bands", cfg)

    def test_bands_key_is_rejected_in_score_config(self):
        good = load_score_config()
        with self.assertRaises(ValueError):
            validate_score_config({**good, "bands": {"pass": 90, "partial": 60, "calibrated": False}})

    def test_all_correct_gives_100_and_positive_opinion_without_verdict(self):
        v, s = run()
        self.assertEqual((v["score"], s["score"]), (100.0, 100.0))
        self.assertNotIn("verdict", v)
        self.assertNotIn("verdict_code", v)
        self.assertIn("100.0", v["opinion"])
        self.assertIn("全部正确", v["opinion"])

    def test_noncritical_error_reduces_score_and_is_described_in_opinion(self):
        v, s = run(澄清决策=[cp("正确"), cp("错误", requirement="缺少次要说明")])  # 30+25+30+7.5 = 92.5
        self.assertEqual((v["score"], s["score"]), (92.5, 92.5))
        self.assertNotIn("verdict", v)
        self.assertIn("非关键错误 1 项", v["opinion"])
        self.assertIn("缺少次要说明", v["opinion"])

    def test_critical_error_caps_score_and_highlights_issue_in_opinion(self):
        v, s = run(澄清决策=[cp("正确"), cp("错误", True, requirement="静默重投影")])
        self.assertEqual((v["score"], s["score"], s["raw_score"]), (59.0, 59.0, 88.8))
        self.assertEqual(s["gate"], "critical_error_cap")
        self.assertEqual(v["critical_errors"], ["静默重投影"])
        self.assertIn("触发关键错误封顶", v["opinion"])
        self.assertIn("关键错误 1 项", v["opinion"])
        self.assertIn("静默重投影", v["opinion"])

    def test_critical_unknown_reduces_score_and_is_highlighted(self):
        v, s = run(澄清决策=[cp("正确"), cp("证据不足", True, requirement="分类字段未确认")])
        self.assertEqual((v["score"], s["score"]), (88.8, 88.8))
        self.assertEqual(v["critical_unknowns"], ["分类字段未确认"])
        self.assertIn("关键证据不足 1 项", v["opinion"])

    def test_nothing_applicable_gives_none_score_and_clear_opinion(self):
        items = {n: {"checkpoints": [cp("不适用")]} for n in DIMENSIONS}
        checks = [c for n in DIMENSIONS for c in items[n]["checkpoints"]]
        v = overall_opinion(checks, intent_score(items))
        self.assertIsNone(v["score"])
        self.assertIn("无适用计分检查点", v["opinion"])


if __name__ == "__main__":
    unittest.main()
