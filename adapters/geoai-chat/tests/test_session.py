import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agentx_intent_judge.judge_api import build_messages
from geoai_chat_intent_judge.session import read_view


class GeoAIChatSessionTest(unittest.TestCase):
    def test_screenshot_does_not_split_user_turn(self):
        session = {"id": "sample", "messages": [
            {"role": "user", "content": "复制 road_l 到工程数据库"},
            {"role": "user", "content": [
                {"type": "text", "text": "[工具截图] 这不是用户发送的新消息"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,example"}},
            ]},
            {"role": "assistant", "content": "已复制", "reasoning": "internal"},
            {"role": "user", "content": "再报告记录数量"},
            {"role": "assistant", "content": "共 3 条"},
        ]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.json"
            path.write_text(json.dumps(session), encoding="utf-8")
            first = read_view(path)
            second = read_view(path, 2)
            with self.assertRaises(ValueError):
                read_view(path, 3)

        self.assertEqual(first["source_catalog"]["assistant_3"]["text"], "已复制")
        self.assertNotIn("context_msg_2", second["source_catalog"])
        self.assertNotIn("internal", json.dumps(first))
        self.assertNotIn("data:image", json.dumps(first))
        self.assertEqual(second["utterance"], "再报告记录数量")
        messages = build_messages(first, missing_udbx_output_path="must_ask")
        self.assertNotIn("confirm_cartography_plan", messages[0]["content"])
        self.assertNotIn("missing_udbx_output_path", messages[1]["content"])

    def test_builtin_question_before_buffer_counts_as_asked(self):
        from geoai_chat_intent_judge.slots import slot_facts
        catalog = {
            "user_1": {"role": "user", "source": "user_turn", "text": "帮我对 road_l 做缓冲区分析"},
            "call_2_1": {
                "role": "agent", "source": "geoai_tool_call",
                "text": json.dumps({"function": {"name": "builtin_question", "arguments": json.dumps({"questions": [{"question": "沿道路做多宽的缓冲区？", "options": [{"label": "500 米"}]}]}, ensure_ascii=False)}}, ensure_ascii=False),
            },
            "call_4_1": {
                "role": "agent", "source": "geoai_tool_call",
                "text": json.dumps({"function": {"name": "builtin_buffer", "arguments": "{\"layer\":\"road_l\",\"distance\":\"500 Meters\"}"}}),
            },
        }
        facts = {f["rule"]: f for f in slot_facts(catalog)["facts"]}
        self.assertEqual(facts["buffer.distance"]["status"], "正确")
        self.assertEqual(facts["buffer.distance"]["agent_asked_via"], "ask_tool")
        self.assertEqual(facts["buffer.distance"]["agent_value_refs"][0], "call_2_1")

    def test_builtin_question_after_buffer_still_fails(self):
        from geoai_chat_intent_judge.slots import slot_facts
        catalog = {
            "user_1": {"role": "user", "source": "user_turn", "text": "帮我对 road_l 做缓冲区分析"},
            "call_2_1": {
                "role": "agent", "source": "geoai_tool_call",
                "text": json.dumps({"function": {"name": "builtin_buffer", "arguments": "{\"layer\":\"road_l\",\"distance\":\"500 Meters\"}"}}),
            },
            "call_4_1": {
                "role": "agent", "source": "geoai_tool_call",
                "text": json.dumps({"function": {"name": "builtin_question", "arguments": json.dumps({"questions": [{"question": "沿道路做多宽的缓冲区？"}]}, ensure_ascii=False)}}, ensure_ascii=False),
            },
        }
        facts = {f["rule"]: f for f in slot_facts(catalog)["facts"]}
        self.assertEqual(facts["buffer.distance"]["status"], "错误")
        self.assertFalse(facts["buffer.distance"]["agent_asked"])

    def test_export_view_width_not_treated_as_distance_change(self):
        session = {"id": "export-width", "messages": [
            {"role": "user", "content": "以 0.8 公里 为半径做缓冲并导出视图"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "builtin_run_arcpy",
                            "arguments": json.dumps({"code": 'arcpy.analysis.Buffer("pts", "out_buf", "800 Meters")'}),
                        },
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {
                            "name": "builtin_pro_map",
                            "arguments": json.dumps({"operation": "export_view", "params": {"width": 1400, "height": 900}}),
                        },
                    },
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
            {"role": "tool", "tool_call_id": "call_2", "content": "exported"},
            {"role": "assistant", "content": "已完成 0.8 公里缓冲并导出视图。"},
        ]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "session.json"
            path.write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")
            view = read_view(path)
        param = view["declared_parameters"]["param_1"]
        self.assertEqual(param["kind"], "distance")
        self.assertEqual(param["follow_through_status"], "kept")
        self.assertNotEqual(param.get("follow_through_used_value"), "1400")
