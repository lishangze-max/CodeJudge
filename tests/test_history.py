import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from importlib.util import find_spec

from agentx_intent_judge.cli import main
from agentx_intent_judge.benchmark.history import classify_task, pair_sessions, supplement_geo


class BusinessCategories(TestCase):
    def test_mixed_tasks_and_unclassified(self):
        for command, expected in [
            ("先缓冲裁剪，最后制作专题图", "制图"),
            ("汇总区县字段并导出", "数据处理"),
            ("检查拓扑连通性后做缓冲区统计", "数据处理"),
            ("按 ndwi 提取水体", "遥感解译"),
            ("按年降雨量字段做 IDW 插值", "空间分析"),
            ("处理一下", "待分类"),
        ]:
            self.assertEqual(classify_task(command), expected)


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")


def message(role, text, **kwargs):
    return dict(role=role, content=[dict(type="text", text=text)], **kwargs)


@skipUnless(find_spec("geoai_chat_intent_judge"), "需要 GeoAIChat 适配器")
class HistoryTests(TestCase):
    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.ax = self.root / "ax"
        self.geo = self.root / "geo"
        self.ax.mkdir()
        self.geo.mkdir()
        self.roots = {"agentx":self.ax, "geoai-chat":self.geo}
        self.start = "2026-12-12T23:59:50+08:00"
        self.finish = "2026-12-13T00:00:10+08:00"
        self.turns = [message("user", "分析水系", created_at=self.start),
                      message("assistant", "确认吗", usage=dict(total_tokens=7)),
                      message("user", "平台收到以下专家事件：反馈"),
                      message("assistant", "请确认", usage=dict(total_tokens=5)),
                      message("user", "补充参数确认：500m"),
                      message("assistant", "已处理", usage=dict(total_tokens=9), finished_at=self.finish)]
        self.agent = dict(agent=dict(state=dict(session_id="a", context=self.turns)))
        self.session = dict(id="g", startedAt=self.start, endedAt=self.finish, messages=[
            message("user", "分析水系"), message("assistant", "完成")])
        write(self.ax/"a.json", self.agent)
        write(self.geo/"g.json", self.session)
        self.log = self.root / "conversation_2026-12-13.jsonl"
        self.event = dict(timestamp="2026-12-13T00:00:04+08:00",
                          usage=dict(input_tokens=12, output_tokens=3, cache_read_input_tokens=8))
        write(self.log, self.event)

    def test_full_task_and_time_window(self):
        pairs, excluded = pair_sessions(self.roots)
        self.assertFalse(excluded)
        task = pairs[0]["agentx"]
        self.assertEqual(task["commands"], ["分析水系", "补充参数确认：500m"])
        self.assertEqual(task["product_metrics"]["total_tokens"], 21)
        self.assertEqual(task["product_metrics"]["task_total_time_seconds"], 20)
        supplement_geo(pairs, self.geo, self.root)
        metrics = pairs[0]["geoai-chat"]["product_metrics"]
        self.assertEqual(metrics["total_tokens"], 15)
        self.assertEqual(metrics["last_usage_seconds"], 14)
        self.assertIsNone(metrics["task_total_time_seconds"])

    def test_unmatched_duplicate_unrelated(self):
        write(self.geo/"g2.json", self.session)
        pairs, excluded = pair_sessions(self.roots)
        self.assertEqual((len(pairs),len(excluded)), (0,3))
        self.turns[4] = message("user", "新任务")
        write(self.ax/"a.json", self.agent)
        self.assertFalse(pair_sessions(self.roots)[0])

    def test_geo_confirmation_and_missing_usage(self):
        self.session["messages"] += [message("user", "参数确认：200m"), message("assistant", "确认")]
        write(self.geo/"g.json", self.session)
        pairs, _ = pair_sessions(self.roots)
        self.assertEqual(len(pairs[0]["geoai-chat"]["commands"]), 2)
        supplement_geo(pairs, self.geo, self.root)
        self.assertIsNone(pairs[0]["geoai-chat"]["product_metrics"]["total_tokens"])

    def test_ambiguous_time_window(self):
        pairs, _ = pair_sessions(self.roots)
        write(self.geo/"other.json", self.session)
        supplement_geo(pairs, self.geo, self.root)
        self.assertIsNone(pairs[0]["geoai-chat"]["product_metrics"]["total_tokens"])

    def test_interactive_tool_answer_without_extra_user_turn(self):
        self.session["messages"][1:1] = [
            message("assistant", "", tool_calls=[dict(id="q", type="function",
                    function=dict(name="builtin_question", arguments="{}"))]),
            message("tool", "用户已回答：500 米", tool_call_id="q")]
        write(self.geo/"g.json", self.session)
        pairs, _ = pair_sessions(self.roots)
        self.assertEqual(pairs[0]["geoai-chat"]["confirmation_refs"], ["user_answer_3"])
        self.session["messages"][2] = message("tool", "[失败] 工具名格式错误", tool_call_id="q")
        write(self.geo/"g.json", self.session)
        pairs, _ = pair_sessions(self.roots)
        self.assertFalse(pairs[0]["geoai-chat"]["confirmation_refs"])

    @patch("agentx_intent_judge.judge_api.call_judge")
    def test_compare_and_replay(self, judge):
        cfg = self.root / "cfg.json"
        write(cfg, dict(model="sim", base_url="https://example.invalid", api_key="test"))
        dest = self.root / "result"
        args = list(map(str, ["compare-history","--agentx",self.ax,"--geoai-chat",self.geo,
                              "--config",cfg,"--out-dir",dest,"--geoai-logs",self.root]))
        judge.side_effect = ['{"task_completed":true}', '{"task_completed":false,"task_completed_reason":"遗漏"}']
        self.assertEqual(main(args), 0)
        self.assertIn("500m",judge.call_args_list[0].args[1][1]["content"])
        result = json.loads((dest/"comparison.json").read_text("utf8"))
        self.assertEqual(result["performance"]["paired"]["agentx"]["success_rate_pct"],100)
        self.assertEqual(result["performance"]["paired"]["geoai-chat"]["success_rate_pct"],0)
        self.assertEqual(main(args + ["--resume","--offline"]),0)
        self.assertEqual(judge.call_count,2)
        self.assertIn("遗漏",(dest/"comparison.md").read_text("utf8"))
        self.assertEqual(result["comparison_counts"]["agentx_only"],1)
        mapping = self.root / "categories.json"
        write(mapping, {"分析水系":"空间分析"})
        args += ["--category-map", str(mapping)]
        self.assertEqual(main(args + ["--resume","--offline"]),0)
        result = json.loads((dest/"comparison.json").read_text("utf8"))
        self.assertEqual(result["categories"], ["制图","数据处理","遥感解译","空间分析"])
        self.assertEqual(result["business"]["空间分析"]["case_ids"], ["H-01"])
        self.assertEqual(result["business"]["空间分析"]["paired"]["both_success"], 0)
        self.assertEqual(result["business"]["空间分析"]["intent"]["agentx"]["n"], 0)
        self.assertEqual(result["confirmation_groups"]["含参数确认"]["agentx"]["planned"], 1)
        self.assertIsNone(result["performance"]["categories"]["遥感解译"]["agentx"]["success_rate_pct"])
        self.assertIn("暂无样本", (dest/"comparison.md").read_text("utf8"))
        self.session["messages"][1] = message("assistant", "更新了结果")
        write(self.geo/"g.json", self.session)
        self.assertEqual(main(args + ["--resume","--offline"]),1)
        self.assertEqual(judge.call_count,2)
        self.assertEqual(result,json.loads((dest/"comparison.json").read_text("utf8")))
