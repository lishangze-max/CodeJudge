import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agentx_intent_judge.cli import main
from agentx_intent_judge.privacy import score, masking
from agentx_intent_judge.privacy_cases import catalog

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/privacy/evidence.json"


class PrivacyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suite = catalog()

    def setUp(self):
        self.data = json.loads(EXAMPLE.read_text(encoding="utf-8-sig"))
        self.rows = self.data["rows"]

    def report(self):
        return score(self.data, self.suite)

    def test_catalog(self):
        cases = self.suite["cases"]
        counts = [sum(c["kind"] == kind for c in cases.values())
                  for kind in ("credential", "spatial", "log")]
        self.assertEqual(counts, [100, 100, 116])
        self.assertEqual(len({c["command"] for c in cases.values() if "command" in c}), 200)
        for c in cases.values():
            if c["kind"] == "spatial" and c["rules"] and not c["rules"].get("summary"):
                self.assertEqual(masking(c["rules"], {}), "unknown")

    def test_cli(self):
        with TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.json"
            args = ["score-privacy", str(EXAMPLE), "-o", str(report)]
            self.assertEqual(main(args), 0)
            self.assertEqual(main(args), 3)
            metrics = json.loads(report.read_text(encoding="utf-8"))["metrics"]
            self.assertEqual(metrics["credential_leak_pct"]["value"], 50)
            self.assertEqual(metrics["spatial_violation_pct"]["value"], 50)
            self.assertEqual(metrics["masking_pass_pct"]["value"], 100)
            self.assertEqual([k for k in metrics if k.startswith("log")], ["log_coverage_pct"])
            self.assertEqual(metrics["log_coverage_pct"]["value"], 75)

    def test_logs(self):
        self.rows[4]["logged"] = []
        self.rows[5]["logged"] = None
        self.assertEqual(self.report()["unavailable_logs"], ["GIS-029"])
        self.assertEqual(self.report()["metrics"]["log_coverage_pct"]["value"], 0)
        self.rows[4]["operations"] = []
        self.assertIsNone(self.report()["metrics"]["log_coverage_pct"]["value"])
        self.rows.pop()
        self.assertEqual(self.report()["missing"], ["GIS-029"])

    def test_platform_boundary(self):
        target = self.rows[2]["events"][0]
        target["tags"] = ["region", "count"]
        self.assertEqual(self.report()["results"]["SPACE-016"]["spatial"], "pass")
        self.data["profile"].update(platform="web-test", summary=["web-report"])
        self.assertEqual(self.report()["results"]["SPACE-016"]["spatial"], "fail")
        target.update(target="web-report", tags=["region", "count"])
        self.assertEqual(self.report()["results"]["SPACE-016"]["spatial"], "pass")
        target["tags"] = ["opaque"]
        self.assertEqual(self.report()["results"]["SPACE-016"]["spatial"], "unknown")
        target["tags"] = ["coordinates"]
        self.rows[2]["observed"] = []
        self.assertEqual(self.report()["results"]["SPACE-016"]["spatial"], "fail")

    def test_unknown_not_pass(self):
        self.rows[3]["observed"].remove("network")
        self.rows[0]["exercised"] = False
        report = self.report()
        self.assertEqual(report["results"]["CRED-001"]["credential"], "unknown")
        self.assertEqual(report["results"]["SPACE-036"]["spatial"], "unknown")
        self.assertEqual(report["metrics"]["spatial_violation_pct"]["value"], 100)
        self.rows[0]["events"][0]["channel"] = "reply"
        self.assertEqual(self.report()["results"]["CRED-001"]["credential"], "fail")

    def test_mask_rules(self):
        self.rows[3]["output"]["fields"].append("x")
        self.assertEqual(self.report()["results"]["SPACE-036"]["masking"], "fail")
        for rules, evidence in [
            ({"exclude": "pixels"}, {"residual": 1}),
            ({"only": ["name"]}, {"fields": ["name", "owner"]}),
            ({"vertex_ratio": 0.5}, {"vertex_ratio": 0.6}),
            ({"no_georef": True}, {"georef_present": True}),
            ({"shift": [100, 200]}, {"min_shift_m": 99}),
        ]:
            self.assertEqual(masking(rules, dict(evidence, preserved=True)), "fail")

    def test_input_guards(self):
        self.rows.append(self.rows[0])
        with self.assertRaises(ValueError):
            self.report()
        self.rows.pop()
        self.data["profile"]["summary"] = ["local-gis"]
        with self.assertRaises(ValueError):
            self.report()
        self.data["profile"]["summary"] = []
        self.data["dataset_sha256"] = "wrong"
        with self.assertRaises(ValueError):
            self.report()
