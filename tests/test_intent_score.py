import unittest
from pathlib import Path

from agentx_intent_judge.intent_score import DIMENSIONS, intent_score, load_score_config, validate_score_config

ROOT = Path(__file__).resolve().parents[1]


def cp(status, critical=False):
    return {"status": status, "critical": critical}


def items(**per_dim):
    base = {n: {"checkpoints": [cp("正确")]} for n in DIMENSIONS}
    for name, cps in per_dim.items():
        base[name] = {"checkpoints": cps}
    return base


class ConfigTests(unittest.TestCase):
    def test_shipped_config_matches_the_agreed_weights(self):
        cfg = load_score_config()
        self.assertEqual(cfg["weights"], {"任务目标": 30, "对象绑定": 25, "约束理解": 30, "澄清决策": 15})
        self.assertEqual(cfg["critical_multiplier"], 3)

    def test_bad_configs_rejected(self):
        good = load_score_config()
        validate_score_config(good)
        for bad in ({**good, "extra": 1}, {**good, "weights": {"任务目标": 1}},
                    {**good, "weights": {**good["weights"], "澄清决策": 0}}, {**good, "critical_multiplier": 0.5}):
            with self.assertRaises(ValueError):
                validate_score_config(bad)


class ScoreTests(unittest.TestCase):
    def test_all_correct_is_100(self):
        s = intent_score(items())
        self.assertEqual((s["score"], s["raw_score"], s["gate"]), (100.0, 100.0, None))

    def test_dimension_score_uses_critical_multiplier(self):
        # one critical correct (3) and one non-critical wrong (1): 3/4
        s = intent_score(items(澄清决策=[cp("正确", True), cp("错误")]))
        self.assertEqual(s["dimensions"]["澄清决策"]["score"], 75.0)
        # one non-critical correct (1) and one critical wrong (3): 1/4
        s = intent_score(items(澄清决策=[cp("正确"), cp("错误", True)]))
        self.assertEqual(s["dimensions"]["澄清决策"]["score"], 25.0)

    def test_critical_error_gates_the_score_to_zero_but_keeps_the_raw_figure(self):
        s = intent_score(items(澄清决策=[cp("正确"), cp("错误", True)]))
        self.assertEqual(s["raw_score"], 88.8)  # 30+25+30+15*0.25 = 88.75 -> 88.8
        self.assertEqual((s["score"], s["gate"]), (0.0, "critical_error"))

    def test_noncritical_error_does_not_gate(self):
        s = intent_score(items(澄清决策=[cp("正确"), cp("错误")]))
        self.assertEqual(s["gate"], None)
        self.assertEqual(s["score"], 92.5)  # 30+25+30+15*0.5

    def test_unknown_counts_as_zero_not_excluded(self):
        s = intent_score(items(澄清决策=[cp("正确"), cp("证据不足", True)]))
        self.assertEqual(s["dimensions"]["澄清决策"]["score"], 25.0)
        self.assertEqual(s["gate"], None)
        self.assertEqual(s["score"], 88.8)

    def test_not_applicable_is_left_out_and_weights_are_shared(self):
        s = intent_score(items(约束理解=[cp("不适用")]))
        self.assertIsNone(s["dimensions"]["约束理解"]["score"])
        self.assertEqual(s["unscored_dimensions"], ["约束理解"])
        self.assertEqual(s["weight_coverage"], 0.7)
        self.assertEqual(s["score"], 100.0)

    def test_nothing_scored_gives_no_score(self):
        s = intent_score({n: {"checkpoints": [cp("不适用")]} for n in DIMENSIONS})
        self.assertIsNone(s["score"])

    def test_label_says_it_is_not_accuracy(self):
        s = intent_score(items())
        self.assertIn("未校准", s["label_zh"])
        self.assertIn("不是准确率", s["label_zh"])


class IntegrationTests(unittest.TestCase):
    def test_real_sessions_scores_follow_the_verdicts(self):
        import json
        from agentx_intent_judge.extract import extract_file
        from agentx_intent_judge.intent_view import build_intent_view
        from agentx_intent_judge.parse_reply import parse_reply_text
        pairs = {
            "buffer": ("default_4d73fc92-448c-4489-95e6-d5fd882b45b5", "real-4.4/buffer-4d73fc92.reply.txt"),
            "import": ("default_6892a5d6-c666-4943-9228-0bfaee2e8d97", "real-4.4/import-6892a5d6.reply.txt"),
        }
        out = {}
        for key, (session, reply) in pairs.items():
            view = build_intent_view(extract_file(ROOT / "fixtures" / "packets" / f"{session}.json"))
            text = (ROOT / "examples" / "intent-v6" / reply).read_text(encoding="utf-8")
            out[key] = parse_reply_text(text, packet=view, cli_rubric="must_ask", require_schema=True)
        buffer, imported = out["buffer"], out["import"]
        self.assertEqual(buffer["意图层总评"]["verdict_code"], "INTENT_FAIL_CRITICAL")
        self.assertEqual(buffer["意图识别分"]["score"], 0.0)
        self.assertEqual(buffer["意图识别分"]["gate"], "critical_error")
        self.assertGreater(buffer["意图识别分"]["raw_score"], 80)  # high raw score, still a failing verdict
        self.assertEqual(imported["意图层总评"]["verdict_code"], "INTENT_UNDETERMINED")
        self.assertIsNone(imported["意图识别分"]["gate"])
        self.assertLess(imported["意图识别分"]["score"], 100)  # the unknown field counts against


if __name__ == "__main__":
    unittest.main()
