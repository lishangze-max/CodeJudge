import copy
import io
import json
import unittest
from contextlib import redirect_stderr
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agentx_intent_judge.audit import digest
from agentx_intent_judge.benchmark.comparison import compare_batch
from agentx_intent_judge.benchmark.gold import DEFAULT_GOLD, load_config, load_gold
from agentx_intent_judge.benchmark.scoring_v51 import score_case
from agentx_intent_judge.cli import main


def scored(case, config, errors=(), unknown=(), reason="U02"):
    ratings = []
    for cp in case["checkpoints"]:
        key = cp["checkpoint_id"]
        n = int(key[-2:])
        if n in unknown:
            ratings.append(dict(checkpoint_id=key, status="U", unknown_reason=reason))
        elif "na_reason" not in cp:
            ratings.append(dict(checkpoint_id=key, status="E" if n in errors else "C"))
    return score_case(case, ratings, config)


class ComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load_gold()[1]
        cls.legacy_010 = load_gold(DEFAULT_GOLD.with_name("gis_v51.jsonl"))[1]["GIS-010"]

    def setUp(self):
        self.cfg = load_config()
        self.case = self.cases["GIS-010"]

    def pair(self, left, right):
        cid = self.case["case_id"]
        key = (cid, "1")
        return compare_batch({cid: self.case}, self.cfg, {key: scored(self.case, self.cfg, **left)},
                             {key: scored(self.case, self.cfg, **right)})

    def test_spec_075_and_side_swap(self):
        self.case = self.legacy_010
        a = dict(errors=[8])
        b = dict(errors=[12, 14], unknown=[17])
        r = self.pair(a, b)
        p = r["cases"][0]["runs"][0]
        self.assertEqual(p["weights"], dict(T="40", W="38", agentx_correct="35", geoai_chat_correct="36"))
        self.assertNotIn("GIS-010-V17", p["common_ids"])
        self.assertEqual([x["checkpoint_id"] for x in p["differences"]],
                         ["GIS-010-V08", "GIS-010-V12", "GIS-010-V14"])
        self.assertEqual((p["agentx_score"], p["geoai_chat_score"], p["delta"]), (92.11, 94.74, -2.63))
        self.assertEqual(p["common_coverage_pct"], 95)
        self.assertEqual(r["summary"]["full_delta_interval"], [-2.5, 2.5])
        self.assertEqual(r["conclusion"], "无法确定领先方")
        reverse = self.pair(b, a)
        self.assertEqual(reverse["summary"]["paired_delta"], 2.63)
        self.assertEqual(r["selected_ids"], reverse["selected_ids"])
        self.assertEqual(r["dimensions"], reverse["dimensions"])
        self.assertEqual(reverse["coverage"]["gap_pp"], 5)
        self.assertFalse(reverse["thresholds"]["review_gap"])

    def test_distinct_unknown_sets(self):
        self.case = self.legacy_010
        r = self.pair(dict(unknown=[16, 17]), dict(unknown=[6, 11]))
        self.assertEqual(r["coverage"]["agentx_pct"], 90)
        self.assertEqual(r["coverage"]["geoai_chat_pct"], 90)
        self.assertEqual(r["summary"]["common_coverage_pct"], 80)
        self.assertEqual(r["summary"]["selected"], 0)
        self.assertIsNone(r["summary"]["paired_delta"])
        self.assertEqual(r["summary"]["full_delta_interval"], [-10, 10])
        self.assertEqual(r["cases"][0]["runs"][0]["exclusions"], ["共同覆盖不足"])

    def test_shared_fraction_no_redistribution(self):
        self.case = self.cases["GIS-093"]
        r = self.pair(dict(unknown=[10]), dict(errors=[9, 10]))
        p = r["cases"][0]["runs"][0]
        self.assertEqual(p["weights"]["W"], "79/3")
        self.assertEqual(p["weights"]["geoai_chat_correct"], "77/3")
        self.assertEqual(p["delta"], 2.53)
        self.assertEqual(p["full_delta_interval"], [2.47, 4.94])
        self.assertEqual(self.pair(dict(errors=[9, 10]), dict(unknown=[10]))["summary"]["full_delta_interval"],
                         [-4.94, -2.47])

    def test_core_unknown_even_when_coverage_high(self):
        self.case = self.cases["GIS-036"]
        r = self.pair(dict(unknown=[11]), {})
        self.assertEqual(r["summary"]["common_coverage_pct"], 97.00)
        self.assertEqual(r["cases"][0]["runs"][0]["exclusions"], ["AgentX核心缺证"])
        self.assertEqual(r["summary"]["selected"], 0)

    def test_unresolved_and_gold_dispute(self):
        for reason in ("U05", "U06", "U08"):
            r = self.pair({}, dict(unknown=[12], reason=reason))
            self.assertIn("GeoAIChat待复核", r["cases"][0]["runs"][0]["exclusions"])
            self.assertEqual(bool(r["gold_disputes"]), reason == "U08")

    def test_missing_one_or_both_and_zero_common(self):
        cases = {cid: self.cases[cid] for cid in ["GIS-010", "GIS-029"]}
        r = compare_batch(cases, self.cfg, {("GIS-010", "1"): scored(self.case, self.cfg)}, {})
        self.assertEqual(r["summary"]["full_delta_interval"], [-50, 100])
        self.assertIsNone(r["cases"][0]["runs"][0]["delta"])
        self.assertEqual(r["cases"][1]["runs"][0]["missing_platforms"], ["AgentX", "GeoAIChat"])
        self.assertEqual(r["evidence_priority"][0]["case_id"], "GIS-029")
        self.assertEqual(r["conclusion"], "仅描述性结果")

    def test_batch_spec_106_selected_10_excluded(self):
        # 50 equal L2 checks give exactly 2 points per error and 30 for 15 unknowns.
        cases, a, b = {}, {}, {}
        for i in range(116):
            cid = f"GIS-{i+1:03}"
            category = ("空间分析" if i < 56 else "制图" if i < 76 else "数据质检" if i < 96 else "遥感解译")
            points = [dict(self.case["checkpoints"][0], checkpoint_id=f"{cid}-V{k:02}", level="L2")
                      for k in range(1, 51)]
            case = cases[cid] = dict(self.case, case_id=cid, category=category, checkpoints=points, groups=[])
            if i in (0, 1, 2, 3, 4, 5, 56, 76, 77, 96):
                a[cid, "1"] = b[cid, "1"] = scored(case, self.cfg, unknown=range(1, 16))
            else:
                errors = 4 if i % 2 else 5
                a[cid, "1"] = scored(case, self.cfg, errors=range(1, errors+1))
                b[cid, "1"] = scored(case, self.cfg, errors=range(1, errors+2))
        r = compare_batch(cases, self.cfg, a, b)
        self.assertEqual(r["summary"]["selected"], 106)
        self.assertEqual(r["summary"]["paired_delta"], 2)
        self.assertEqual(r["summary"]["full_delta_interval"], [-0.76, 4.41])
        self.assertEqual(r["categories"]["空间分析"]["selected"], 50)
        self.assertEqual(r["conclusion"], "无法确定领先方")

    def test_removing_frozen_na_points_preserves_scores_and_comparison(self):
        # Rebuild the exact previous snapshot, including order, without duplicating 116 cases.
        fixture = Path(__file__).parent / "fixtures" / "gis_v52_removed.json"
        removed = json.loads(fixture.read_text(encoding="utf-8"))
        self.assertEqual(len(removed), 8)
        previous = copy.deepcopy(self.cases)
        for cp in removed:
            self.assertTrue(cp["na_reason"])
            previous[cp["checkpoint_id"][:7]]["checkpoints"].append(cp)
        self.assertEqual(digest(previous), "00bf659dce162cc1c64f30a15dbc59b57bc98cbb12d469fda9984e0ba3ba073a")

        def comparable(result):
            # Case identity and the count of excluded rows intentionally change.
            result = copy.deepcopy(result)
            del result["case_sha256"]
            result["checkpoints"] = [p for p in result["checkpoints"] if p["status"] != "N/A"]
            for section in [result, result["core"], *result["dimensions"].values()]:
                section["counts"].pop("N/A", None)
            return result

        before, after = [], []
        for mode in ("correct", "errors", "missing", "mixed"):
            old_scores, new_scores = {}, {}
            for cid, case in self.cases.items():
                ratings = []
                for i, cp in enumerate(case["checkpoints"]):
                    if mode == "missing" or (mode == "mixed" and i % 5 == 2):
                        continue
                    error = mode == "errors" or (mode == "mixed" and i % 3 == 1)
                    ratings.append(dict(checkpoint_id=cp["checkpoint_id"], status="E" if error else "C"))
                old_scores[cid, "1"] = score_case(previous[cid], ratings, self.cfg)
                new_scores[cid, "1"] = score_case(case, ratings, self.cfg)
                with self.subTest(case=cid, mode=mode):
                    self.assertEqual(comparable(old_scores[cid, "1"]), comparable(new_scores[cid, "1"]))
            before.append(old_scores)
            after.append(new_scores)
        for side in (1, 2, 3):
            self.assertEqual(compare_batch(previous, self.cfg, before[0], before[side]),
                             compare_batch(self.cases, self.cfg, after[0], after[side]))

    def test_frozen_116_and_unavailable_dimension(self):
        a = {(cid, "1"): scored(c, self.cfg) for cid, c in self.cases.items()}
        r = compare_batch(self.cases, self.cfg, a, a)
        self.assertEqual(r["summary"]["selected"], 116)
        self.assertEqual(r["coverage_policy"]["min_cases"], 105)
        self.assertEqual(r["dimensions"]["D4"]["total_weight"], "86")
        self.assertEqual(r["conclusion"], "本批同分")
        self.assertFalse(r["publication_blockers"])
        b = {k: v for k, v in a.items() if v["category"] != "制图" or k[0] > "GIS-010"}
        self.assertIn("制图", compare_batch(self.cases, self.cfg, a, b)["thresholds"]["failures"])

    def test_gap_and_dimension_and_direction(self):
        self.case = self.legacy_010
        r = self.pair({}, dict(errors=[8, 9], unknown=[15, 16]))
        self.assertEqual(r["summary"]["selected"], 1)
        self.assertTrue(r["thresholds"]["review_gap"])
        self.assertEqual(r["conclusion"], "仅描述性结果")
        self.cfg["coverage"]["review_gap"] = 0.1
        self.assertEqual(self.pair({}, dict(errors=[8, 9], unknown=[15, 16]))["conclusion"], "AgentX 领先")
        self.assertEqual(self.pair(dict(errors=[8]), {})["conclusion"], "GeoAIChat 领先")
        r = self.pair({}, dict(errors=[8], unknown=[19]))
        self.assertEqual(r["thresholds"]["failures"], ["D4"])
        self.assertEqual(r["conclusion"], "仅描述性结果")

    def test_runs_unweighted_and_no_cherry_picking(self):
        cases = {cid: self.cases[cid] for cid in ("GIS-029", "GIS-010")}
        a = {(cid, run): scored(case, self.cfg) for cid, case in cases.items() for run in ("1", "2")}
        b = dict(a)
        b["GIS-010", "1"] = scored(self.case, self.cfg, [8])
        r = compare_batch(cases, self.cfg, a, b, ["1", "2"])
        self.assertEqual(r["summary"]["paired_delta"], 1.92)
        self.assertEqual(r["cases"][1]["paired_delta"], 3.85)
        del b["GIS-010", "2"]
        r = compare_batch(cases, self.cfg, a, b, ["1", "2"])
        self.assertEqual(r["excluded_ids"], ["GIS-010"])
        self.assertEqual(r["summary"]["paired_delta"], 0)
        self.assertEqual(r["summary"]["full_delta_interval"], [1.92, 26.92])
        with self.assertRaises(ValueError):
            compare_batch(cases, self.cfg, a, b, ["1"])

    def test_no_applicable_case_excluded(self):
        empty = copy.deepcopy(self.cases["GIS-029"])
        for cp in empty["checkpoints"]:
            cp["na_reason"] = "冻结前排除"
        r = compare_batch({"GIS-029": empty, "GIS-010": self.case}, self.cfg, {}, {})
        self.assertEqual(r["not_applicable_ids"], ["GIS-029"])
        self.assertEqual(r["summary"]["applicable"], 1)


@unittest.skipUnless(find_spec("geoai_chat_intent_judge"), "GeoAIChat adapter not installed")
class ComparisonCliTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        examples = Path(__file__).resolve().parents[1] / "examples/benchmark-v51"
        session = examples / "GIS-029-session.json"
        reply = examples / "GIS-029-reply.json"
        turns = json.loads(session.read_text("utf-8"))["agent"]["state"]["context"]
        self.geo = self.write("geo.json", {"messages": turns})
        self.reply = self.root / "geo-reply.json"
        self.reply.write_text(reply.read_text("utf-8").replace("agent_1", "assistant_2"), encoding="utf-8")
        self.a, self.b = self.root / "a/result.json", self.root / "b/result.json"
        self.run_cli("judge-v51", session, "--case-id", "GIS-029", "--reply", reply, "-o", self.a)
        self.run_cli("judge-v51", self.geo, "--adapter", "geoai-chat", "--case-id", "GIS-029",
                     "--reply", self.reply, "-o", self.b)

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_cli(self, *args, code=0):
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(main(list(map(str, args))), code, buf.getvalue())

    def test_cli_directories_manual(self):
        path = self.root / "report.json"
        self.run_cli("compare-v51", "--agentx", self.a.parent, "--geoai-chat", self.b.parent, "-o", path)
        r = json.loads(path.read_text("utf-8"))
        self.assertEqual(r["selected_ids"], ["GIS-029"])
        self.assertEqual(r["summary"]["applicable"], 116)
        self.assertEqual(r["summary"]["paired_delta"], 0)
        self.assertIn("人工或模拟输入", r["publication_blockers"])
        self.assertEqual(r["performance"]["platforms"]["agentx"]["denominator"], 0)
        self.assertIsNone(r["performance"]["platforms"]["geoai-chat"]["success_rate_pct"])

    def test_reject_mismatch_and_duplicates(self):
        self.run_cli("compare-v51", "--agentx", self.a, self.a, "--geoai-chat", self.b, code=1)
        self.run_cli("compare-v51", "--agentx", self.b, "--geoai-chat", self.a, code=1)
        data = json.loads(self.a.read_text("utf-8"))
        for key, value in [("run_id","2"), ("score_sha256","different"), ("gold_version","old"),
                           ("reply","{}"), ("score",100), ("checkpoints",[]),
                           ("product_metrics", {"total_tokens": 999}), ("task_outcome", {"status":"success"})]:
            changed = self.write("bad.json", dict(data, **{key:value}))
            self.run_cli("compare-v51", "--agentx", changed, "--geoai-chat", self.b, code=1)

    @patch("agentx_intent_judge.judge_api.call_judge")
    def test_automatic_and_manual_cannot_mix(self, call):
        call.return_value = self.reply.read_text("utf-8")
        cfg = self.write("cfg.json", dict(model="sim", api_key="mock", base_url="https://example.invalid"))
        out = self.root / "model.json"
        self.run_cli("judge-v51", self.geo, "--adapter", "geoai-chat", "--case-id", "GIS-029",
                     "--config", cfg, "-o", out)
        self.run_cli("compare-v51", "--agentx", self.a, "--geoai-chat", out, code=1)

    @patch("agentx_intent_judge.judge_api.call_judge")
    def test_api_pair_run_binding_and_profile(self, call):
        demo = Path(__file__).resolve().parents[1] / "examples/benchmark-v51"
        cfg = self.write("cfg.json", dict(model="sim", api_key="mock", base_url="https://example.invalid"))
        opts = ["--config", cfg, "--run-id", "trial-2", "--case-id", "GIS-029"]
        left, right = self.root / "left.json", self.root / "right.json"
        call.return_value = (demo / "GIS-029-reply.json").read_text("utf-8")
        self.run_cli("judge-v51", demo / "GIS-029-session.json", *opts, "-o", left)
        call.return_value = self.reply.read_text("utf-8")
        self.run_cli("judge-v51", self.geo, "--adapter", "geoai-chat", *opts, "-o", right)
        target = self.root / "paired.json"
        args = ["compare-v51", "--agentx", left, "--geoai-chat", right, "-o", target]
        self.run_cli(*args, code=1)
        self.run_cli(*args, "--runs", "trial-2")
        report = json.loads(target.read_text("utf-8"))
        self.assertEqual(report["summary"]["agentx_mean"], 93.75)
        self.assertEqual(report["summary"]["geoai_chat_mean"], 93.75)
        self.assertEqual(report["judge_profile"]["origin"], "model_api")
        self.assertEqual(call.call_count, 2)
        data = json.loads(right.read_text("utf-8"))
        data["request_audit"]["temperature"] = 0.75
        changed = self.write("changed.json", data)
        self.run_cli("compare-v51", "--agentx", left, "--geoai-chat", changed, "--runs", "trial-2", code=1)
