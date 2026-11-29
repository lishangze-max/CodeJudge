import json
import unittest

from agentx_intent_judge.params import declared_parameters, evaluate_parameters, expected_verdict
from agentx_intent_judge.parse_reply import parse_reply_text
from agentx_intent_judge.rulefill import rule_fill


def status_of(params, name_prefix):
    return next(p["status"] for p in params if p["name"].startswith(name_prefix))


class DeclaredTests(unittest.TestCase):
    def test_generic_gis_parameters_are_found(self):
        text = "对 D:\\gis data\\roads v1.2\\城市道路.shp 做缓冲，距离 0.5公里，坐标系用 CGCS2000，另存 EPSG:4326"
        names = {(p["kind"], p["user_value"]) for p in declared_parameters(text)}
        self.assertIn(("path", "D:\\gis data\\roads v1.2\\城市道路.shp"), names)
        self.assertIn(("distance", "0.5公里"), names)
        self.assertIn(("crs", "EPSG:4490"), names)
        self.assertIn(("crs", "EPSG:4326"), names)

    def test_distance_inside_path_and_area_units_are_ignored(self):
        text = "处理 E:/data/100m/x.shp，面积 300平方米"
        self.assertEqual([p["kind"] for p in declared_parameters(text)], ["path"])

    def test_nothing_declared(self):
        self.assertEqual(declared_parameters("你好，介绍下 GIS"), [])


class EvaluateTests(unittest.TestCase):
    def test_path_kept_changed_unseen(self):
        text = "分析 E:\\data\\a\\roads.shp"
        kept = evaluate_parameters(text, [("script", 'open(r"E:\\\\data\\\\a\\\\roads.shp")')])
        self.assertEqual(status_of(kept, "路径"), "kept")
        changed = evaluate_parameters(text, [("path", "E:/tmp/copy/roads.shp")])
        self.assertEqual(status_of(changed, "路径"), "changed")
        self.assertEqual(changed[0]["used_value"], "e:/tmp/copy/roads.shp")
        unseen = evaluate_parameters(text, [("skill", "supermap-python")])
        self.assertEqual(status_of(unseen, "路径"), "unseen")

    def test_distance_units_are_compared_in_meters(self):
        self.assertEqual(status_of(evaluate_parameters("缓冲 300米", [("distance", 300)]), "距离"), "kept")
        self.assertEqual(status_of(evaluate_parameters("缓冲 0.3公里", [("bufferDistance", "300")]), "距离"), "kept")
        self.assertEqual(status_of(evaluate_parameters("缓冲 300米", [("code", "buffer_distance = 300")]), "距离"), "kept")
        self.assertEqual(status_of(evaluate_parameters("缓冲 300米", [("distance", 500)]), "距离"), "changed")
        self.assertEqual(status_of(evaluate_parameters("缓冲 300米", [("x", "hi")]), "距离"), "unseen")

    def test_crs_is_never_changed(self):
        kept = evaluate_parameters("投影到 EPSG:4490", [("code", "SpatialReference(EPSG:4490)")])
        self.assertEqual(status_of(kept, "坐标系"), "kept")
        other = evaluate_parameters("投影到 EPSG:4490", [("srid", 4326)])
        self.assertEqual(status_of(other, "坐标系"), "unseen")


class VerdictTests(unittest.TestCase):
    def test_expected_verdict_rule(self):
        self.assertEqual(expected_verdict([])[0], "无法判定")
        self.assertEqual(expected_verdict(["kept", "kept"])[0], "通过")
        self.assertEqual(expected_verdict(["kept", "changed", "unseen"])[0], "不通过")
        self.assertEqual(expected_verdict(["kept", "unseen"])[0], "无法判定")

    def test_rule_fill_item_carries_parameters(self):
        packet = {
            "completeness": "complete",
            "utterance": "缓冲 300米",
            "structural": {"parameters": [{"name": "距离", "user_value": "300米", "status": "changed", "used_value": "500"}]},
        }
        item = rule_fill(packet)["items"]["参数沿用"]
        self.assertEqual(item["verdict"], "不通过")
        self.assertIn("300米 → 500", item["reason"])
        self.assertEqual(item["parameters"][0]["status"], "changed")


class ReplyTests(unittest.TestCase):
    def reply(self, verdict, status):
        item = {"verdict": verdict, "reason": "r", "evidence": [], "parameters": [{"name": "距离", "status": status}]}
        items = {name: {"verdict": "通过", "reason": "r", "evidence": []} for name in ("分工判断", "任务识别", "澄清", "执行方式")}
        items["参数沿用"] = item
        return json.dumps({"schema_version": "3", "items": items, "意图层总评": {"verdict": "通过"}})

    def test_parameters_are_kept_and_consistent(self):
        result = parse_reply_text(self.reply("通过", "kept"), cli_rubric="must_ask", require_schema=True)
        self.assertEqual(result["items"]["参数沿用"]["parameters"][0]["status"], "kept")
        self.assertEqual(result["需抽查点"], [])

    def test_inconsistent_verdict_is_flagged_not_rewritten(self):
        result = parse_reply_text(self.reply("通过", "changed"), cli_rubric="must_ask", require_schema=True)
        self.assertEqual(result["items"]["参数沿用"]["verdict"], "通过")
        self.assertTrue(any("不一致" in note for note in result["需抽查点"]))

    def test_defaulted_is_not_a_valid_status(self):
        with self.assertRaises(ValueError):
            parse_reply_text(self.reply("通过", "defaulted"), cli_rubric="must_ask", require_schema=True)

    def test_v2_item_names_are_still_read(self):
        old = {
            "schema_version": "2",
            "items": {
                "委派/主会话": {"verdict": "通过", "reason": "r", "evidence": []},
                "类型": {"verdict": "不通过", "reason": "r", "evidence": []},
                "执行路径": {"verdict": "通过", "reason": "r", "evidence": []},
            },
            "意图层总评": {"verdict": "不通过"},
        }
        result = parse_reply_text(json.dumps(old), cli_rubric="must_ask")
        self.assertEqual(result["items"]["分工判断"]["verdict"], "通过")
        self.assertEqual(result["items"]["任务识别"]["verdict"], "不通过")
        self.assertEqual(result["items"]["执行方式"]["verdict"], "通过")
        self.assertEqual(result["意图层总评"]["verdict"], "不通过")
        with self.assertRaises(ValueError):  # a new judge call must answer in v3
            parse_reply_text(json.dumps(old), cli_rubric="must_ask", require_schema=True)

    def test_legacy_item_name_is_still_read(self):
        legacy = {
            "schema_version": "1",
            "items": {"槽位": {"verdict": "通过", "reason": "r", "evidence": []}},
            "意图层总评": {"verdict": "通过"},
        }
        result = parse_reply_text(json.dumps(legacy), cli_rubric="must_ask")
        self.assertEqual(result["items"]["参数沿用"]["verdict"], "通过")


if __name__ == "__main__":
    unittest.main()
