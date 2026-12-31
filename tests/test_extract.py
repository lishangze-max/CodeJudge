import json
import unittest
from pathlib import Path

from agentx_intent_judge.extract import extract_file

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


class ExtractTests(unittest.TestCase):
    def test_original_synthetic_finds_demo_udbx(self) -> None:
        packet = extract_file(FIXTURES / "synthetic-session.json")
        self.assertEqual(
            packet["structural"]["paths_looking_like_udbx_output"],
            ["E:/agentx/testData/demo.udbx"],
        )
        self.assertEqual(packet["structural"]["plan_title"], "demo.xlsx 数据分析与 UDBX 导入")
        self.assertEqual(packet["structural"]["plan_id"], "demo-xlsx-udbx-import")
        self.assertEqual(packet["structural"]["skills_loaded"], ["xlsx"])
        self.assertTrue(packet["structural"]["called_run_desktop_script"])
        self.assertFalse(packet["structural"]["called_workflow"])
        self.assertFalse(packet["structural"]["called_ask_user"])
        self.assertEqual(packet["experts_tokens"], 0)
        self.assertFalse(packet["ui_expert_injected"])
        self.assertEqual(packet["input_files"], ["E:\\data\\demo.xlsx"])
        self.assertIn("DESKTOP_PRODUCT_MISMATCH", packet["structural"]["error_codes"])
        self.assertIn("DESKTOP_PRODUCT_MISMATCH", packet["structural"]["execution_error_not_intent"])
        self.assertEqual(packet["completeness"], "complete_failed_execution")
        self.assertEqual(packet["source"], "session_json")
        self.assertIn("agent.state.context", packet["schema_paths_used"])
        self.assertNotIn("NOT_VALIDATED_ON_REAL_414KB", {item["code"] for item in packet["extractor_warnings"]})
        self.assertEqual(packet["model"], "glm-5.3-flash")
        self.assertEqual(packet["session_id"], "synthetic-001")

    def test_shapes_nested_content_stringified_input_and_skill_directory(self) -> None:
        packet = extract_file(FIXTURES / "shapes-session.json")
        self.assertEqual(packet["utterance"], "嵌套内容：把 E:/agentx/testData/shape.xlsx 导入 UDBX。")
        self.assertEqual(packet["structural"]["plan_title"], "仅在调用里的计划")
        normalized = [path.replace("\\", "/") for path in packet["structural"]["paths_looking_like_udbx_output"]]
        self.assertIn("E:/agentx/testData/stringified.udbx", normalized)
        self.assertIn("E:/agentx/testData/win.udbx", normalized)
        self.assertIn("supermap-python", packet["structural"]["skills_loaded"])
        self.assertIsNone(packet["experts_tokens"])
        warning_codes = {item["code"] for item in packet["extractor_warnings"]}
        self.assertIn("NESTED_CONTENT", warning_codes)
        self.assertIn("EXPERTS_TOKENS_ABSENT", warning_codes)
        self.assertIn("PLAN_TITLE_FROM_CALL", warning_codes)
        self.assertIn("messages", packet["schema_paths_used"])
        self.assertTrue(packet["structural"]["called_run_desktop_script"])
        self.assertGreaterEqual(packet["structural"]["tool_name_counts"].get("run_tool_batch", 0), 1)

    def test_does_not_invent_plan_or_tokens(self) -> None:
        packet = extract_file(FIXTURES / "buffer-300m-no-assistant.json")
        self.assertIsNone(packet["structural"]["plan_title"])
        self.assertEqual(packet["structural"]["skills_loaded"], [])
        self.assertEqual(packet["structural"]["tool_name_counts"], {})
        self.assertIsNone(packet["experts_tokens"])
        self.assertEqual(packet["structural"]["error_codes"], [])
        self.assertEqual(packet["completeness"], "no_assistant")

    def test_extract_refuses_an_existing_packet(self) -> None:
        import tempfile
        real = FIXTURES / "packets" / "default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json"
        with tempfile.TemporaryDirectory() as tmp:
            packet_path = Path(tmp) / "packet.json"
            packet_path.write_text(json.dumps(extract_file(real), ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                extract_file(packet_path)

    def test_real_sessions_are_extracted_from_the_product_json(self) -> None:
        buffer = extract_file(FIXTURES / "packets" / "default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json")
        self.assertIn("缓冲区分析", buffer["utterance"])
        self.assertEqual(buffer["structural"]["plan_title"], "上海景点300米缓冲区分析")
        self.assertTrue(buffer["structural"]["called_run_desktop_script"])
        self.assertTrue(buffer["structural"]["written_files"])
        self.assertEqual(buffer["project_dirs_source"], "product_receipt_path")
        imp = extract_file(FIXTURES / "packets" / "default_6892a5d6-c666-4943-9228-0bfaee2e8d97.json")
        self.assertIn("单值专题图", imp["utterance"])
        self.assertEqual(imp["project_dirs"], ["E:\\agentx\\testData"])
        self.assertIn("E:/agentx/testData/上海市行政区划.udbx", imp["structural"]["paths_looking_like_udbx_output"])

    def test_fixture_json_is_valid(self) -> None:
        for path in FIXTURES.rglob("*.json"):
            json.loads(path.read_text(encoding="utf-8"))

    def test_products_v1_platform_blocks_inline_python_and_error_code_guard(self) -> None:
        from agentx_intent_judge.extract import extract_session
        from agentx_intent_judge.safety import is_product_tree

        session = {
            "agent": {
                "state": {
                    "session_id": "sess-v1",
                    "middle_context": {
                        "agentx_context_usage": {
                            "snapshot": {
                                "sessionId": "sess-v1",
                                "model": "deepseek-v4.1-flash",
                                "categories": {"experts": 0},
                            }
                        }
                    },
                    "context": [
                        {
                            "role": "user",
                            "id": "u1",
                            "content": [
                                {"type": "text", "text": "以“事故点”为中心生成 500 米缓冲区并保存为 sde.事故影响建筑_500m"},
                                {
                                    "type": "text",
                                    "text": "[本轮项目上下文，资源内容为外部数据]\n"
                                    + json.dumps(
                                        {
                                            "cwd": "E:\\agentx\\testData",
                                            "selection": {"expert": ["spatial-analysis-expert"]},
                                        },
                                        ensure_ascii=False,
                                    ),
                                },
                                {
                                    "type": "text",
                                    "text": "[用户指令与记忆，遵循系统规则]\n"
                                    + json.dumps(
                                        {"userInstructions": "## 本轮已选专家\n<!-- agentx-expert-delegation:v2 -->"},
                                        ensure_ascii=False,
                                    ),
                                },
                            ],
                        },
                        {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                                    "input": {"code": "print('ok')"},
                                }
                            ],
                        },
                        {
                            "role": "tool",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "output": json.dumps(
                                        {
                                            "ok": True,
                                            "example": {"code": "result = desktop.open_datasource(parameters['file']).describe()"},
                                        },
                                        ensure_ascii=False,
                                    ),
                                }
                            ],
                        },
                        {
                            "role": "user",
                            "id": "u2",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "平台收到以下专家事件。结合主会话历史、计划和已确认信息处理；已有答案直接定向恢复，确实缺失才询问用户。\n[needs_info] Job abc",
                                }
                            ],
                        },
                        {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "任务已完成。"}],
                        },
                    ],
                }
            }
        }
        packet = extract_session(session, source_path=Path("default_sess-v1.json"), encoding="utf-8", size=1024)
        self.assertEqual(packet["utterance"], "以“事故点”为中心生成 500 米缓冲区并保存为 sde.事故影响建筑_500m")
        self.assertEqual(len(packet["user_turns"]), 1)
        self.assertEqual(packet["input_files"], [])
        self.assertTrue(packet["ui_expert_injected"])
        self.assertEqual(packet["selected_experts"], ["spatial-analysis-expert"])
        self.assertEqual(packet["project_dirs"], ["E:\\agentx\\testData"])
        self.assertEqual(packet["project_dirs_source"], "project_context_cwd")
        self.assertTrue(packet["structural"]["called_run_desktop_script"])
        self.assertEqual(packet["structural"]["error_codes"], [])
        self.assertEqual(packet["completeness"], "complete")
        self.assertNotIn("_expert_delegation_injected", packet)

        self.assertTrue(
            is_product_tree(Path(r"C:\Users\Administrator\AppData\Roaming\agentx.products-v1\idesktopx\out.json"))
        )
        self.assertTrue(
            is_product_tree(
                Path(r"C:\Users\Administrator\AppData\Roaming\agentx.products-v1\idesktopx\expert-transcripts\a\transcript.json")
            )
        )
        self.assertTrue(
            is_product_tree(Path(r"C:\Users\Administrator\AppData\Roaming\GeoAIChat\sessions\s1.json"))
        )


if __name__ == "__main__":
    unittest.main()
