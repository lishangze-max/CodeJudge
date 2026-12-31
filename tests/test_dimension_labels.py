import unittest

from agentx_intent_judge.intent_score import intent_score
from agentx_intent_judge.intent_v6 import overall_opinion
from agentx_intent_judge.report import render_text


class DimensionLabelTests(unittest.TestCase):
    def test_report_and_opinion_keep_schema_keys(self):
        labels = {
            "任务目标": "任务意图识别",
            "对象绑定": "对象识别与语义角色绑定",
            "约束理解": "参数与约束理解",
            "澄清决策": "歧义消解与澄清决策",
        }
        checks = [
            {"status": "正确", "critical": False, "critical_reason": "示例",
             "requirement": key, "basis": "要求", "reason": "符合", "evidence": ["记录"]}
            for key in labels
        ]
        items = {k: {"checkpoints": [cp]} for k, cp in zip(labels, checks)}
        score = intent_score(items)
        opinion = overall_opinion(checks, score)["opinion"]
        for adapter in ("agentx", "geoai-chat"):
            report = render_text({"schema_version": "6", "adapter": adapter,
                                  "items": items, "意图识别分": score})
            for label in labels.values():
                self.assertIn(label + ":", report)
                self.assertIn(label + " 100", report)
                self.assertIn(label + " 100", opinion)
        self.assertEqual(list(score["dimensions"]), list(labels))
        self.assertEqual(score["score"], 100)
