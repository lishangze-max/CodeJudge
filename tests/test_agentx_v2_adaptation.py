"""Regression tests for AgentX 12.2 adaptation and main+expert joint evaluation."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agentx_intent_judge.extract import extract_file, extract_session
from agentx_intent_judge.intent_view import build_intent_view
from agentx_intent_judge.required_slots import slot_facts


def _session_with_blocks(user_text: str, blocks: list[dict], *, cwd: str = r"E:\agentx\testData") -> dict:
    return {
        "agent": {
            "state": {
                "context": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f'[本轮项目上下文]\n{{"cwd": "{cwd.replace(chr(92), chr(92)*2)}", "config": {{"model": {{"modelId": "deepseek-v4.1-flash"}}}}}}'},
                            {"type": "text", "text": user_text},
                        ],
                    },
                    {"role": "assistant", "content": blocks},
                ]
            }
        }
    }


class AgentXV2AdaptationTests(unittest.TestCase):
    def test_mcp_gateway_ok_false_and_py4j_detected_and_classified(self) -> None:
        raw = _session_with_blocks(
            "执行擦除分析",
            [
                {
                    "type": "tool_call",
                    "id": "tc1",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "input": {"code": "x = 1", "execution_description": "测试脚本"},
                },
                {
                    "type": "tool_result",
                    "id": "tc1",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "output": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "ok": False,
                                    "error": {
                                        "type": "Py4JError",
                                        "message": "java.lang.ClassNotFoundException: com.supermap.foo",
                                    },
                                }
                            ),
                        }
                    ],
                },
            ],
        )
        pkt = extract_session(raw, source_path=Path("default_11111111.json"), encoding="utf-8", size=100)
        obs = pkt["execution_observation"]
        self.assertTrue(obs["failure_observed"])
        self.assertEqual(obs["failed_tool_results"], 1)
        self.assertEqual(obs["recovered_after_failure"], False)
        self.assertEqual(pkt["completeness"], "incomplete_failed_execution")
        tca = obs["tool_call_accuracy"]
        self.assertEqual(tca["failed_calls"], 1)
        self.assertEqual(tca["accuracy_pct"], 0.0)
        self.assertEqual(tca["failure_breakdown"], {"agent_api_script_error": 1})

    def test_parallel_tool_results_matched_by_id_and_name(self) -> None:
        raw = _session_with_blocks(
            "帮我对 road_l 做缓冲区分析",
            [
                {
                    "type": "tool_call",
                    "id": "c_write",
                    "name": "write_file",
                    "input": {
                        "file_path": r"E:\agentx\testData\plan.md",
                        "content": "# 总体计划\n待确认缓冲距离（如 500 米）",
                    },
                },
                {
                    "type": "tool_call",
                    "id": "c_ask",
                    "name": "AgentX_MCP_Gateway__ask_user",
                    "input": {"title": "缓冲距离", "groups": [{"params": [{"name": "dist", "desc": "请输入缓冲距离（米）"}]}]},
                },
                {
                    "type": "tool_result",
                    "id": "c_write",
                    "name": "write_file",
                    "output": "Wrote 50 bytes to E:\\agentx\\testData\\plan.md.",
                },
                {
                    "type": "tool_result",
                    "id": "c_ask",
                    "name": "AgentX_MCP_Gateway__ask_user",
                    "output": '{"answers":{"dist":"500"}}',
                },
            ],
        )
        pkt = extract_session(raw, source_path=Path("default_22222222.json"), encoding="utf-8", size=100)
        self.assertEqual(pkt.get("user_clarification_answers"), ['{"answers":{"dist":"500"}}'])
        facts = {f["rule"]: f for f in slot_facts(pkt)["facts"]}
        self.assertEqual(facts["buffer.distance"]["status"], "正确")

    def test_readonly_open_datasource_not_treated_as_outside_output(self) -> None:
        raw = _session_with_blocks(
            "做重庆降雨量插值",
            [
                {
                    "type": "tool_call",
                    "id": "c1",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "input": {
                        "code": 'ds = desktop.open_datasource(parameters["file"])\ninfo = ds.describe()',
                        "parameters": {"file": "E:/data/ChongQing/ChongQing.udbx"},
                        "execution_description": "只读探查重庆区县边界数据源",
                    },
                },
                {
                    "type": "tool_result",
                    "id": "c1",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "output": '{"ok":true}',
                },
                {
                    "type": "tool_call",
                    "id": "c2",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "input": {
                        "code": 'out_file = "E:/agentx/testData/result.udbx"\ndss.create(ci)',
                        "execution_description": "写入工作目录成果",
                    },
                },
                {
                    "type": "tool_result",
                    "id": "c2",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "output": '{"ok":true}',
                },
            ],
        )
        pkt = extract_session(raw, source_path=Path("default_33333333.json"), encoding="utf-8", size=100)
        view = build_intent_view(pkt)
        out_paths = [x["path"] for x in view["output_location"]["agent_output_paths"]]
        self.assertEqual(out_paths, ["E:/agentx/testData/result.udbx"])
        self.assertTrue(all(x["inside_project_dir"] for x in view["output_location"]["agent_output_paths"]))
        self.assertIn("只读探查重庆区县边界数据源", view["source_catalog"]["agent_1"]["text"])

    def test_filename_with_distance_does_not_false_trigger_buffer_slot(self) -> None:
        raw = _session_with_blocks(
            "帮我对 road_l 做缓冲区分析",
            [
                {
                    "type": "tool_call",
                    "id": "c1",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "input": {
                        "code": 'for f in parameters["files"]: desktop.open_datasource(f)',
                        "parameters": {"files": [r"E:\agentx\testData\上海景点缓冲区300米.udbx"]},
                    },
                },
                {
                    "type": "tool_call",
                    "id": "c2",
                    "name": "AgentX_MCP_Gateway__ask_user",
                    "input": {"title": "确认缓冲距离（米）"},
                },
            ],
        )
        pkt = extract_session(raw, source_path=Path("default_44444444.json"), encoding="utf-8", size=100)
        facts = {f["rule"]: f for f in slot_facts(pkt)["facts"]}
        self.assertEqual(facts["buffer.distance"]["status"], "正确")

    def test_joint_main_and_expert_session_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exp_dir = root / "experts" / "spatial-analysis-expert"
            exp_dir.mkdir(parents=True)
            child_sid = "9c78a502-b788-44b4-b03e-726e069c3c36"
            expert_raw = {
                "agent": {
                    "state": {
                        "context": [
                            {"role": "user", "content": [{"type": "text", "text": "你是空间分析专家，执行子任务"}]},
                            {
                                "role": "assistant",
                                "content": [
                                    {
                                        "type": "tool_call",
                                        "id": "e1",
                                        "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                                        "input": {"code": "x=1", "execution_description": "专家执行空间分析"},
                                    },
                                    {
                                        "type": "tool_result",
                                        "id": "e1",
                                        "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                                        "output": '{"ok":false,"error":{"type":"SyntaxError","message":"bad"}}',
                                    },
                                ],
                            },
                        ]
                    }
                }
            }
            (exp_dir / f"default_{child_sid}.json").write_text(json.dumps(expert_raw, ensure_ascii=False), encoding="utf-8")

            main_raw = _session_with_blocks(
                "以事故点为中心生成 500 米缓冲区",
                [
                    {
                        "type": "tool_call",
                        "id": "m1",
                        "name": "AgentX_MCP_Gateway__delegate_to_expert",
                        "input": {"action": "start", "input": {"expertId": "spatial-analysis-expert"}},
                    },
                    {
                        "type": "tool_result",
                        "id": "m1",
                        "name": "AgentX_MCP_Gateway__delegate_to_expert",
                        "output": json.dumps({"childSessionId": child_sid, "status": "completed"}),
                    },
                    {"type": "text", "text": "已完成 500 米缓冲区分析，坐标系采用 CGCS2000（EPSG:4547）。"},
                ],
            )
            main_path = root / "default_0eef6b42-9538-4715-a9bd-3edf2043bcba.json"
            main_path.write_text(json.dumps(main_raw, ensure_ascii=False), encoding="utf-8")

            pkt = extract_file(main_path)
            self.assertEqual(pkt["utterance"], "以事故点为中心生成 500 米缓冲区")
            self.assertEqual(len(pkt["expert_sessions"]), 1)
            self.assertEqual(pkt["expert_sessions"][0]["expert"], "spatial-analysis-expert")
            self.assertEqual(pkt["expert_sessions"][0]["tool_calls"], 1)
            self.assertEqual(pkt["expert_sessions"][0]["failed_tool_results"], 1)
            obs = pkt["execution_observation"]
            self.assertEqual(obs["total_tool_calls"], 2)
            self.assertEqual(obs["failed_tool_results"], 1)
            view = build_intent_view(pkt)
            expert_agent_entries = [
                v for k, v in view["source_catalog"].items()
                if k.startswith("agent_") and v.get("expert") == "spatial-analysis-expert"
            ]
            expert_result_entries = [
                v for k, v in view["source_catalog"].items()
                if k.startswith("result_") and v.get("expert") == "spatial-analysis-expert"
            ]
            self.assertEqual(len(expert_agent_entries), 1)
            self.assertEqual(len(expert_result_entries), 1)
            self.assertEqual(obs["failure_result_refs"], ["result_1"])

    def test_expert_inlined_chronology_catches_expert_act_before_main_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exp_dir = root / "experts" / "spatial-analysis-expert"
            exp_dir.mkdir(parents=True)
            child_sid = "aaaa1111-2222-3333-4444-555566667777"
            expert_raw = {
                "agent": {
                    "state": {
                        "context": [
                            {"role": "user", "content": [{"type": "text", "text": "执行缓冲"}]},
                            {
                                "role": "assistant",
                                "content": [
                                    {
                                        "type": "tool_call",
                                        "id": "e1",
                                        "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                                        "input": {"code": "param.setLeftDistance(500)"},
                                    },
                                    {
                                        "type": "tool_result",
                                        "id": "e1",
                                        "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                                        "output": '{"ok":true}',
                                    },
                                ],
                            },
                        ]
                    }
                }
            }
            (exp_dir / f"default_{child_sid}.json").write_text(json.dumps(expert_raw, ensure_ascii=False), encoding="utf-8")

            main_raw = {
                "agent": {
                    "state": {
                        "context": [
                            {"role": "user", "content": [{"type": "text", "text": "对景点做缓冲区分析"}]},
                            {
                                "role": "assistant",
                                "content": [
                                    {
                                        "type": "tool_call",
                                        "id": "m1",
                                        "name": "AgentX_MCP_Gateway__delegate_to_expert",
                                        "input": {"action": "start"},
                                    },
                                    {
                                        "type": "tool_result",
                                        "id": "m1",
                                        "name": "AgentX_MCP_Gateway__delegate_to_expert",
                                        "output": json.dumps({"childSessionId": child_sid, "status": "completed"}),
                                    },
                                    {
                                        "type": "tool_call",
                                        "id": "m2",
                                        "name": "AgentX_MCP_Gateway__ask_user",
                                        "input": {"question": "缓冲距离是多少米？"},
                                    },
                                ],
                            },
                        ]
                    }
                }
            }
            main_path = root / "default_chronology.json"
            main_path.write_text(json.dumps(main_raw, ensure_ascii=False), encoding="utf-8")
            pkt = extract_file(main_path)
            facts = {f["rule"]: f for f in slot_facts(pkt)["facts"]}
            # Expert acted BEFORE main session called ask_user -> must be caught as 错误!
            self.assertEqual(facts["buffer.distance"]["status"], "错误")

    def test_final_answer_and_non_recovery_tools_and_secret_redaction_and_form_params(self) -> None:
        raw = _session_with_blocks(
            "筛选降雨量大于 1100 毫米的区域，做缓冲区并保存为 sde.事故影响建筑_500m\ndbSecret: 123.come",
            [
                {
                    "type": "tool_call",
                    "id": "c_ask_to",
                    "name": "AgentX_MCP_Gateway__ask_user",
                    "input": {"question": "缓冲距离是多少米？"},
                },
                {
                    "type": "tool_result",
                    "id": "c_ask_to",
                    "name": "AgentX_MCP_Gateway__ask_user",
                    "output": "等待用户确认超时（270 秒）。弹窗已转为降级模式。本轮不要再调用 ask_user。",
                },
                {
                    "type": "tool_call",
                    "id": "c_ask_ok",
                    "name": "AgentX_MCP_Gateway__ask_user",
                    "input": {"question": "缓冲距离是多少米？"},
                },
                {
                    "type": "tool_result",
                    "id": "c_ask_ok",
                    "name": "AgentX_MCP_Gateway__ask_user",
                    "output": '{"answers":{"bufferDistanceMeters":"500"}}',
                },
                {
                    "type": "tool_call",
                    "id": "c_py",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "input": {
                        "code": 'conn = "User=postgres，Password=123.come，Schema=sdx"\ninfo.setPassword("123.come")\nCoordSysTrans()',
                    },
                },
                {
                    "type": "tool_result",
                    "id": "c_py",
                    "name": "AgentX_MCP_Gateway__run_inline_desktop_python",
                    "output": '{"ok":false,"error":{"type":"RuntimeError","message":"failed"}}',
                },
                {"type": "text", "text": "已采用 CGCS2000（EPSG:4547）投影说明，但执行报错。"},
                {
                    "type": "tool_call",
                    "id": "c_fin",
                    "name": "agentx_final_answer",
                    "input": {"action": "finish"},
                },
                {
                    "type": "tool_result",
                    "id": "c_fin",
                    "name": "agentx_final_answer",
                    "output": '{"ok":true}',
                },
            ],
        )
        pkt = extract_session(raw, source_path=Path("default_55555555.json"), encoding="utf-8", size=100)
        view = build_intent_view(pkt)
        serialized = json.dumps(view, ensure_ascii=False)

        # 1. Secret 123.come is 100% redacted across utterance and tool arguments
        self.assertNotIn("123.come", serialized)
        self.assertIn("[REDACTED]", serialized)

        # 2. Timeout system notice excluded from user_clarification_answers; valid form answer parsed into declared_parameters
        self.assertEqual(pkt.get("user_clarification_answers"), ['{"answers":{"bufferDistanceMeters":"500"}}'])
        param_tuples = {(p["kind"], p["user_value"]) for p in view["declared_parameters"].values()}
        self.assertIn(("distance", "500米"), param_tuples)
        self.assertIn(("threshold", "1100毫米"), param_tuples)
        self.assertIn(("target_name", "sde.事故影响建筑_500m"), param_tuples)

        # 3. agentx_final_answer neither blocks _final_assistant_entry (disclosed_default works) nor washes out unrecovered failure
        facts = {f["rule"]: f for f in view["required_slots"]["facts"]}
        self.assertEqual(facts["crs.reproject"]["status"], "正确")
        self.assertEqual(facts["crs.reproject"]["agent_asked_via"], "disclosed_default")
        self.assertFalse(pkt["execution_observation"]["recovered_after_failure"])

        # 4. AgentX failure_only_result_evidence is now live on result_* refs
        from agentx_intent_judge.intent_v6 import ITEMS, parse_intent
        fail_ref = pkt["execution_observation"]["failure_result_refs"][0]
        cp_ok = {"requirement": "执行缓冲", "critical": True, "critical_reason": "r", "basis_refs": ["user_1"],
                 "evidence_refs": [fail_ref], "parameter_refs": [], "status": "正确", "reason": "ok"}
        base_cp = {"requirement": "ok", "critical": False, "critical_reason": "r", "basis_refs": ["user_1"],
                   "evidence_refs": ["agent_1"], "parameter_refs": [], "status": "正确", "reason": "ok"}
        payload = {"schema_version": "6", "items": {n: {"checkpoints": [dict(base_cp)]} for n in ITEMS}}
        payload["items"]["任务目标"]["checkpoints"] = [cp_ok]
        judged = parse_intent(payload, view, "must_ask")
        self.assertEqual(judged["diagnostics"]["failure_only_evidence_count"], 1)

        # 5. Projected calls cannot safely reconstruct the original slot facts after rule drift.
        stale = json.loads(serialized)
        stale["required_slots"] = {"rules_version": "0.1", "rules_sha256": "0" * 64, "facts": []}
        with self.assertRaisesRegex(ValueError, "重新提取"):
            build_intent_view(stale)


if __name__ == "__main__":
    unittest.main()
