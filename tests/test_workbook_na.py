import tempfile
import unittest
from fractions import Fraction
from importlib.util import find_spec
from pathlib import Path

from agentx_intent_judge.benchmark.gold import load_gold
from agentx_intent_judge.benchmark.scoring_v51 import score_case
from agentx_intent_judge.benchmark.workbook import compile_book
from agentx_intent_judge.cli import main


@unittest.skipUnless(find_spec("openpyxl"), "需要可选 Excel 依赖")
class WorkbookApplicabilityTests(unittest.TestCase):
    def book(self):
        from openpyxl import Workbook

        book = Workbook()
        cases = book.active
        cases.title = "用例与数据"
        cases.append(["用例编号", "任务名称", "主类别", "检查点总数", "不适用数", "计分项数",
                      "可直接发送的命令（各平台通用）"])
        cases.append(["GIS-001", "制图任务", "制图", 3, 1, 2, "绘制道路图"])
        points = book.create_sheet("意图检查点")
        points.append(["用例编号", "检查点编号", "正确理解的判定条件", "维度", "级别", "分级依据",
                       "判定边界与等价表达", "用户依据（命令原文）", "计分组编号", "有效权重",
                       "主类别", "任务名称", "适用状态", "不适用依据（na_reason）"])
        for n, level, weight in [(1, "L1", 3), (2, "L3", 1), (3, "L1", 0)]:
            points.append(["GIS-001", f"GIS-001-V{n:02}", "判断条件", "D4" if n == 3 else "D1",
                           level, "分级理由", "判断边界", "绘制道路图", "独立", weight, "制图",
                           "制图任务", "正常计分" if weight else "N/A", None if weight else "数据已明确"])
        book.create_sheet("共享权重").append(["用例编号", "计分组编号", "计分组类别", "组级别",
                                           "要求份数", "子项数", "组总权重", "每项权重", "子项编号", "共享依据"])
        return book

    def test_excludes_na_from_score_coverage_and_core_unknowns(self):
        case = compile_book(self.book())["GIS-001"]
        first, second, last = case["checkpoints"]
        self.assertNotIn("na_reason", first)
        self.assertEqual(last["na_reason"], "数据已明确")
        ratings = [dict(checkpoint_id=first["checkpoint_id"], status="C")]
        partial = score_case(case, ratings)
        self.assertEqual(partial["coverage_pct"], 75)
        self.assertEqual(partial["core"]["unknowns"], [])
        ratings.append(dict(checkpoint_id=second["checkpoint_id"], status="E"))
        result = score_case(case, ratings)
        self.assertEqual((result["score"], result["coverage_pct"]), (75, 100))
        self.assertEqual(result["counts"], {"C": 1, "E": 1, "N/A": 1})
        self.assertEqual(result["checkpoints"][-1]["weight"], "0")

    def test_legacy_headers_and_optional_columns(self):
        book = self.book()
        cases = book["用例与数据"]
        cases["D1"] = "意图检查点数"
        cases["G1"] = "可直接发送的命令（AgentX 与 GeoAIChat 通用）"
        cases.delete_cols(5, 2)
        points = book["意图检查点"]
        points["N1"] = "na_reason"
        points.delete_cols(13)
        self.assertEqual(compile_book(book)["GIS-001"]["checkpoints"][-1]["na_reason"], "数据已明确")
        points.delete_cols(13)
        points["J4"] = 3
        self.assertTrue(all("na_reason" not in p for p in compile_book(book)["GIS-001"]["checkpoints"]))

    def test_rejects_inconsistent_applicability(self):
        for cell, value in [("N4", None), ("N4", "  "), ("N4", 123), ("M4", "正常计分"),
                            ("M4", "未知"), ("J4", 3)]:
            with self.subTest(cell=cell, value=value):
                book = self.book()
                book["意图检查点"][cell] = value
                with self.assertRaisesRegex(ValueError, "GIS-001-V03"):
                    compile_book(book)
        for cell in ("E2", "F2"):
            with self.subTest(cell=cell):
                book = self.book()
                book["用例与数据"][cell] = 0
                with self.assertRaisesRegex(ValueError, "GIS-001"):
                    compile_book(book)

    def test_import_active_workbook_when_available(self):
        root = Path(__file__).resolve().parents[1]
        book = next(root.glob("outputs/*/GIS69/GIS_116条指令与1648项检查点_v5.2_精简版.xlsx"), None)
        if book is None:
            self.skipTest("需要本地精简版工作簿")
        header, expected = load_gold()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "imported.jsonl"
            self.assertEqual(main(["gold-import", str(book), "--gold-version", header["gold_version"],
                                   "-o", str(output)]), 0)
            self.assertEqual(load_gold(output), (header, expected))

    def test_import_reviewed_116_cases_when_available(self):
        root = Path(__file__).resolve().parents[1]
        book = next(root.glob("outputs/*/GIS69/GIS_116条意图金标准与修订对照_v5.2_交叉验证冻结版.xlsx"), None)
        if book is None:
            self.skipTest("需要本地 116 题交叉验证冻结工作簿")
        header, expected = load_gold(book.with_name("GIS_116条意图金标准_v5.2_交叉验证冻结版.jsonl"))
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "imported.jsonl"
            self.assertEqual(main(["gold-import", str(book), "--gold-version", header["gold_version"],
                                   "-o", str(output)]), 0)
            imported, cases = load_gold(output)
        self.assertEqual(imported, header)
        active = {cid: dict(t, checkpoints=[v for v in t["checkpoints"] if "na_reason" not in v])
                  for cid, t in cases.items()}
        self.assertEqual(load_gold()[1], active)
        self.assertEqual(cases, expected)
        self.assertEqual(len(cases), 116)
        excluded = set()
        total = active = 0
        for case in cases.values():
            ratings = [dict(checkpoint_id=p["checkpoint_id"], status="C")
                       for p in case["checkpoints"] if "na_reason" not in p]
            result = score_case(case, ratings)
            self.assertEqual((result["score"], result["coverage_pct"]), (100, 100))
            self.assertFalse(result["pair_blockers"])
            total += Fraction(result["weights"]["T"])
            active += result["counts"]["C"]
            for row in result["checkpoints"]:
                if row["status"] == "N/A":
                    self.assertEqual(row["weight"], "0")
                    self.assertTrue(row["na_reason"])
                    excluded.add(row["checkpoint_id"])
        self.assertEqual((active, total), (1648, 3896))
        self.assertEqual(excluded, {"GIS-002-V08", "GIS-021-V15", "GIS-041-V13", "GIS-045-V13", "GIS-053-V12",
                                    "GIS-060-V11", "GIS-100-V10", "GIS-114-V27"})
