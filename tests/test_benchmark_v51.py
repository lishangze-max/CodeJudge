import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from fractions import Fraction
from pathlib import Path

from agentx_intent_judge.benchmark.gold import (
    DEFAULT_GOLD, DIMENSIONS, effective_weights, load_config, load_gold, summarize, validate_config,
)
from agentx_intent_judge.benchmark.scoring_v51 import (
    check_batch_thresholds, coverage_policy, score_case,
)
from agentx_intent_judge.cli import main


def ratings(case, errors=(), unknown=()):
    result = []
    for cp in case["checkpoints"]:
        key = cp["checkpoint_id"]
        n = int(key[-2:])
        if n not in unknown and "na_reason" not in cp:
            result.append(dict(checkpoint_id=key, status="错误" if n in errors else "C"))
    return result


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.header, cls.cases = load_gold()
        cls.legacy = load_gold(DEFAULT_GOLD.with_name("gis_v51.jsonl"))[1]

    def setUp(self):
        self.config = load_config()
        self.case = copy.deepcopy(self.cases["GIS-010"])

    def test_history_processing_category_preserves_weights(self):
        before = effective_weights(self.case, self.config)
        self.case["category"] = "数据处理"
        self.assertEqual(effective_weights(self.case, self.config), before)
        self.case["category"] = "未分类"
        with self.assertRaises(ValueError):
            effective_weights(self.case, self.config)

    def test_frozen_baseline(self):
        self.assertEqual(list(self.cases), [f"GIS-{i:03}" for i in range(1, 117)])
        stats = summarize(self.cases, self.config)
        self.assertEqual(self.header["gold_version"], "5.2-active")
        self.assertEqual(stats["gold_sha256"], "f0798bc2a988c5af07c0c5a5bf59c7f9589f353cb29bee29329147bf6b70f39c")
        self.assertEqual(stats["categories"], {"制图": 20, "空间分析": 56, "遥感解译": 20, "数据质检": 20})
        self.assertEqual(stats["levels"], dict(L1=978, L2=615, L3=55))
        self.assertEqual(stats["dimensions"], dict(D1=334, D2=422, D3=854, D4=38))
        self.assertEqual(stats["applicable_dimensions"], dict(D1=334, D2=422, D3=854, D4=38))
        self.assertEqual((stats["applicable_checkpoints"], stats["na_checkpoints"]), (1648, 0))
        self.assertEqual([stats[k] for k in ("cases", "checkpoints", "groups", "members", "weight")],
                         [116, 1648, 131, 285, "3896"])

    def test_cross_review_rubric_and_tec_applicability(self):
        points = {p["checkpoint_id"]: p for case in self.cases.values() for p in case["checkpoints"]}
        for key, phrase in {
            "GIS-012-V07": "合适位置", "GIS-019-V12": "其他地图元素",
            "GIS-028-V11": "平均坡向", "GIS-043-V11": "海平面",
            "GIS-050-V03": "入选", "GIS-061-V01": "河网栅格",
            "GIS-065-V01": "排水状况和水深",
        }.items():
            with self.subTest(key=key):
                self.assertIn(phrase, points[key]["requirement"])
        self.assertIn("平均坡度和平均坡向", self.cases["GIS-028"]["command"])
        self.assertIn("行政区划矢量数据", self.cases["GIS-077"]["command"])
        self.assertNotIn("GIS-002-V08", points)
        case = self.cases["GIS-002"]
        active = [dict(checkpoint_id=p["checkpoint_id"], status="C")
                  for p in case["checkpoints"] if "na_reason" not in p]
        result = score_case(case, active, self.config)
        self.assertEqual((result["counts"]["C"], result["coverage_pct"], result["score"]), (7, 100, 100))
        self.assertIsNone(result["dimensions"]["D4"]["score"])

    def test_all_cases_perfect_and_missing(self):
        absent = 0
        for case in self.cases.values():
            perfect = score_case(case, ratings(case), self.config)
            self.assertEqual(perfect["score"], 100)
            self.assertEqual(perfect["core"]["state"], "核心全对")
            absent += perfect["dimensions"]["D4"]["score"] is None
            missing = score_case(case, [], self.config)
            self.assertIsNone(missing["score"])
            self.assertEqual(missing["coverage_pct"], 0)
            self.assertEqual(missing["interval"], [0, 100])
            self.assertEqual(missing["core"]["state"], "核心待定")
        self.assertEqual(absent, 78)

    def test_v51_spec_examples(self):
        for n, errors, missing, score, coverage, bounds in [
            (29, [4], [], 94.12, 100, [94.12, 94.12]),
            (29, [], [2, 4, 5], 100, 76.47, [76.47, 100]),
            (36, [11], [], 97.12, 100, [97.12, 97.12]),
            (36, [11], [12], 97.03, 97.12, [94.23, 97.12]),
            (10, [8], [], 92.50, 100, [92.50, 92.50]),
            (10, [12, 14], [17], 94.74, 95, [90, 95]),
            (93, [11], [], 97.62, 100, [97.62, 97.62]),
            (114, [2], [], 97.10, 100, [97.10, 97.10]),
            (115, [2], [], 97.01, 100, [97.01, 97.01]),
        ]:
            with self.subTest(n=n, errors=errors):
                case = self.legacy[f"GIS-{n:03}"]
                s = score_case(case, ratings(case, errors, missing))
                self.assertEqual((s["score"], s["coverage_pct"], s["interval"]), (score, coverage, bounds))

    def test_core_error_and_unknown_without_cap(self):
        case = self.cases["GIS-036"]
        s = score_case(case, ratings(case, [9, 11], [12]))
        self.assertEqual(s["weights"]["E"], "3/2")
        self.assertEqual(s["weights"]["U"], "3/4")
        self.assertGreater(s["score"], 90)
        self.assertEqual(s["core"]["state"], "存在核心误解")
        self.assertEqual(s["core"]["unknowns"], ["GIS-036-V12"])
        self.assertEqual(s["pair_blockers"], ["核心缺证"])

    def test_cross_dimension_and_double_deliverable(self):
        case = self.cases["GIS-029"]
        self.assertEqual(score_case(case, ratings(case, [4]))["dimensions"]["D2"]["score"], 75)
        case = self.cases["GIS-068"]
        weights = effective_weights(case, self.config)
        self.assertEqual([weights[k] for k in case["groups"][0]["members"]], [1] * 4)

    def test_custom_weights_reallocate_without_rounding(self):
        self.config["weights"] = dict(L1=5, L2=3, L3=1)
        s = score_case(self.case, ratings(self.case, [12]), self.config)
        self.assertEqual(s["weights"]["E"], "3/2")
        self.assertEqual(s["weights"]["T"], "62")
        self.assertEqual(s["score"], 97.58)
        self.config["weights"] = dict.fromkeys(("L1", "L2", "L3"), 1)
        self.assertEqual(score_case(self.case, [], self.config)["weights"]["T"], "16")

    def test_invalid_configs(self):
        for name, key, value in [("weights", "L3", 0), ("weights", "L1", 1),
                                 ("weights", "L1", True), ("coverage", "pair", 90),
                                 ("coverage", "batch", float("nan")), ("coverage", "other", 1)]:
            cfg = load_config()
            cfg[name][key] = value
            with self.assertRaises(ValueError):
                validate_config(cfg)

    def test_unknown_duplicate_or_forbidden_override(self):
        row = ratings(self.case)[0]
        for bad in [[row, row], [dict(row, checkpoint_id="GIS-029-V01")],
                    [dict(row, status="N/A")], [dict(row, level="L2")], [dict(row, status="U", unknown_reason="U09")]]:
            with self.assertRaises(ValueError):
                score_case(self.case, bad)

    def test_all_wrong_and_all_na(self):
        s = score_case(self.case, ratings(self.case, range(1, 20)))
        self.assertEqual(s["score"], 0)
        self.assertEqual(s["interval"], [0, 0])
        for cp in self.case["checkpoints"]:
            cp["na_reason"] = "预先排除"
        s = score_case(self.case, [])
        self.assertEqual(s["weights"]["T"], "0")
        self.assertIsNone(s["interval"])
        self.assertIsNone(s["score"])
        self.assertEqual(s["core"]["state"], "不适用")

    def test_na_redistributes_but_missing_does_not(self):
        self.case["checkpoints"][11]["na_reason"] = "预先排除"
        self.assertEqual(score_case(self.case, [])["checkpoints"][12]["weight"], "2")
        self.assertEqual(score_case(self.cases["GIS-010"], [])["checkpoints"][12]["weight"], "1")

    def test_recovery_preserves_weight(self):
        rows = ratings(self.case)
        rows[11]["validation_recovery"] = True
        s = score_case(self.case, rows)
        self.assertEqual(s["weights"]["U"], "1")
        self.assertEqual(s["weights"]["T"], "39")
        self.assertEqual(s["checkpoints"][11]["unknown_reason"], "U06")
        self.assertEqual(s["pair_blockers"], ["待复核"])

    def test_bad_group_and_point(self):
        for field, value in [("unit_count", 0), ("level", "L1"), ("members", ["GIS-010-V03"] * 2),
                             ("group_id", "GIS-036-G01")]:
            bad = copy.deepcopy(self.case)
            bad["groups"][0][field] = value
            with self.assertRaises(ValueError):
                effective_weights(bad, self.config)
        self.case["checkpoints"].append(self.case["checkpoints"][0])
        with self.assertRaises(ValueError):
            effective_weights(self.case, self.config)

    def test_pair_limit_unrounded(self):
        self.case = self.legacy["GIS-010"]  # 36/40 exactly meets the 90% threshold.
        rows = ratings(self.case, unknown=[16, 17])
        self.assertEqual(score_case(self.case, rows)["pair_blockers"], [])
        self.config["coverage"]["pair"] = 0.900001
        self.assertEqual(score_case(self.case, rows, self.config)["pair_blockers"], ["单侧覆盖不足"])

    def test_batch_policy(self):
        policy = coverage_policy(self.cases, self.config)
        self.assertEqual(policy["min_cases"], 105)
        self.assertEqual(policy["min_by_category"]["空间分析"], 45)
        ratios = dict.fromkeys(DIMENSIONS, Fraction(4, 5))
        check = check_batch_thresholds(self.cases, self.config, self.cases, ratios, 0.05)
        self.assertEqual(check, {"failures": [], "review_gap": False})
        self.config["coverage"].update(batch=1, category=1, dimension=0.81, review_gap=0.04)
        check = check_batch_thresholds(self.cases, self.config, set(self.cases) - {"GIS-010"}, ratios, 0.05)
        self.assertEqual(set(check["failures"]), {"batch", "制图", *DIMENSIONS})
        self.assertTrue(check["review_gap"])

    def test_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gold.jsonl"
            path.write_bytes(DEFAULT_GOLD.read_bytes().replace(b"GIS-010", b"GIS-999"))
            with self.assertRaisesRegex(ValueError, "摘要"):
                load_gold(path)

    def test_cli_default_and_explicit_legacy_gold(self):
        for args, version, total, na in [
            ([], "5.2-active", 1648, 0),
            (["--gold", str(DEFAULT_GOLD.with_name("gis_v51.jsonl"))], "5.1", 1681, 0),
        ]:
            with self.subTest(version=version), redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(main(["gold-check", *args]), 0)
                result = json.loads(buf.getvalue())
                self.assertEqual(result["gold_version"], version)
                self.assertEqual(result["checkpoints"], total)
                self.assertEqual(result["na_checkpoints"], na)
                self.assertEqual(result["applicable_checkpoints"], total - na)

    def test_default_example(self):
        example = Path(__file__).resolve().parents[1] / "examples/benchmark-v51/GIS-010-A.json"
        with redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(main(["score-v51", str(example)]), 0)
        self.assertEqual(json.loads(buf.getvalue())["score"], 92.31)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ratings.json"
            path.write_text(json.dumps(dict(case_id="GIS-010", ratings=ratings(self.case, [8]))))
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(main(["score-v51", str(path)]), 0)
            result = json.loads(buf.getvalue())
            self.assertEqual(result["score"], 92.31)
            self.assertEqual(result["gold_sha256"], self.header["gold_sha256"])

    def test_import_frozen_workbook_when_available(self):
        from importlib.util import find_spec
        root = Path(__file__).resolve().parents[1]
        book = next(root.glob("outputs/*/GIS69/GIS测试命令与数据索引_v5.1_顺序编号.xlsx"), None)
        if book is None or not find_spec("openpyxl"):
            self.skipTest("需要原始工作簿及可选 Excel 依赖")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "gold.jsonl"
            self.assertEqual(main(["gold-import", str(book), "--gold-version", "5.1",
                                   "-o", str(output)]), 0)
            self.assertEqual(load_gold(output), load_gold(DEFAULT_GOLD.with_name("gis_v51.jsonl")))
