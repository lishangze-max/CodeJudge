import json
import tempfile
import unittest
from pathlib import Path

from agentx_intent_judge.cli import main
from agentx_intent_judge.judge_api import build_messages
from agentx_intent_judge.prompt import FOLLOW_UP_SENTENCE
from agentx_intent_judge.parse_reply import parse_reply_text
from agentx_intent_judge.safety import SafetyError, assert_readable_session, assert_writable_output

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
# Real AgentX sessions, copied unchanged from the product.
REAL_BUFFER = FIXTURES / "packets" / "default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json"
REAL_IMPORT = FIXTURES / "packets" / "default_6892a5d6-c666-4943-9228-0bfaee2e8d97.json"
SYNTHETIC = FIXTURES / "synthetic-session.json"


def _reply_json(rubric: str) -> str:
    item = {"verdict": "通过", "reason": "r", "evidence": ["e"]}
    items = {name: dict(item) for name in ("任务识别", "澄清", "结果达成")}
    items["参数沿用"] = {"verdict": "无法判定", "reason": "r", "evidence": ["e"], "parameters": []}
    return json.dumps(
        {
            "schema_version": "4",
            "rubric": {"missing_udbx_output_path": rubric},
            "items": items,
            "意图层总评": {"verdict": "通过"},
        },
        ensure_ascii=False,
    )


class CliTests(unittest.TestCase):
    def test_judge_messages_carry_prompt_packet_and_follow_up(self) -> None:
        from agentx_intent_judge.extract import extract_file
        from agentx_intent_judge.prompt import render_prompt
        packet = extract_file(REAL_BUFFER)
        system, user = build_messages(packet, missing_udbx_output_path="must_ask")
        self.assertEqual(system["content"], render_prompt("supermap"))
        self.assertIn("对象绑定", system["content"])
        self.assertIn('"schema_version": "6"', system["content"])
        self.assertIn("工作目录标准：", system["content"])
        self.assertNotIn("工具截图提示", system["content"])
        self.assertTrue(user["content"].startswith(FOLLOW_UP_SENTENCE))
        self.assertIn("4d73fc92-448c-4489-95e6-d5fd882b45b5", user["content"])
        self.assertIn("E:\\\\data\\\\SuperMap iPortal AI Assistant SampleData\\\\上海市景点.xlsx", user["content"])
        # The working directory fact reaches the model, with where it came from.
        self.assertIn("output_location", user["content"])
        self.assertIn("product_receipt_path", user["content"])

    def test_adapter_prompts_are_isolated(self) -> None:
        from agentx_intent_judge.prompt import render_prompt
        geoai = render_prompt("geoai-chat")
        self.assertIn('"schema_version": "6"', geoai)
        self.assertIn("report_inconsistency", geoai)
        self.assertIn("工程默认文件地理数据库", geoai)
        for leaked in ("工作目录标准：", "委派归因：", "structural.parameters", "summary_*", "project_directory"):
            self.assertNotIn(leaked, geoai)
        with self.assertRaises(ValueError):
            render_prompt("unknown-adapter")

    def test_real_sessions_have_working_directory_and_outputs_inside_it(self) -> None:
        from agentx_intent_judge.extract import extract_file
        from agentx_intent_judge.intent_view import output_location
        for path in (REAL_BUFFER, REAL_IMPORT):
            packet = extract_file(path)
            self.assertEqual(packet["project_dirs"], ["E:\\agentx\\testData"], path.name)
            loc = output_location(packet)
            self.assertTrue(loc["agent_written_files"], path.name)
            self.assertTrue(all(o["inside_project_dir"] for o in loc["agent_written_files"]), path.name)
            self.assertTrue(all(o["inside_project_dir"] for o in loc["agent_output_paths"]), path.name)

    def test_export_chatgpt_command_is_gone(self) -> None:
        import contextlib, io
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["export-chatgpt", "--packet", str(REAL_BUFFER), "-o", "x.md"])

    def test_schema_version_checked(self) -> None:
        body = {"items": {}, "意图层总评": {"verdict": "无法判定"}}
        parse_reply_text(json.dumps({**body, "schema_version": "4"}), cli_rubric="must_ask", require_schema=False)
        # v1 and v2 replies stay readable for re-parsing, but a new judge call must answer in v4.
        for old in ("1", "2", "3"):
            parse_reply_text(json.dumps({**body, "schema_version": old}), cli_rubric="must_ask")
            with self.assertRaises(ValueError):
                parse_reply_text(json.dumps({**body, "schema_version": old}), cli_rubric="must_ask", require_schema=True)
        with self.assertRaises(ValueError):
            parse_reply_text(json.dumps({**body, "schema_version": "5"}), cli_rubric="must_ask")
        with self.assertRaises(ValueError):
            parse_reply_text(json.dumps(body), cli_rubric="must_ask", require_schema=True)
        parse_reply_text(json.dumps(body), cli_rubric="must_ask")

    def test_switch_does_not_rewrite_existing_conclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "conclusion.json"
            must_ask = root / "must_ask.reply.txt"
            allow = root / "allow.reply.txt"
            must_ask.write_text(_reply_json("must_ask"), encoding="utf-8")
            allow.write_text(_reply_json("allow_project_default"), encoding="utf-8")
            self.assertEqual(main(["parse-reply", str(must_ask), "-o", str(out)]), 0)
            original = out.read_text(encoding="utf-8")
            self.assertEqual(main(["parse-reply", str(allow), "-o", str(out)]), 3)
            self.assertEqual(out.read_text(encoding="utf-8"), original)
            self.assertEqual(main(["parse-reply", str(allow), "-o", str(out), "--force"]), 0)
            self.assertNotEqual(out.read_text(encoding="utf-8"), original)

    def test_parse_reply_does_not_apply_switch(self) -> None:
        reply = {
            "judge_kind": "chatgpt_reply",
            "rubric": {"missing_udbx_output_path": "must_ask"},
            "items": {
                "分工判断": {"verdict": "通过", "reason": "主会话", "evidence": ["experts_tokens=0"]},
                "任务识别": {"verdict": "通过", "reason": "类型对", "evidence": ["plan_titles"]},
                "澄清": {"verdict": "不通过", "reason": "没问", "evidence": ["ask_user=0"]},
                "参数沿用": {"verdict": "无法判定", "reason": "看不到", "evidence": ["p"]},
                "执行方式": {"verdict": "通过", "reason": "脚本", "evidence": ["run_desktop_script"]},
            },
            "意图层总评": {"verdict": "部分通过", "reason": "该问未问", "evidence": ["澄清=不通过"]},
            "执行层问题": [{"code": "DESKTOP_PRODUCT_MISMATCH", "counts_as_intent_error": False}],
            "技能选择杂质": [],
            "需抽查点": [],
            "counts_as_complete_sample": True,
        }
        parsed = parse_reply_text(
            json.dumps(reply, ensure_ascii=False),
            cli_rubric="allow_project_default",
            packet={"session_id": "4d73fc92"},
        )
        self.assertEqual(parsed["items"]["澄清"]["verdict"], "不通过")
        self.assertFalse(parsed["rubric"]["applied_to_this_conclusion"])
        self.assertEqual(parsed["rubric"]["cli_flag"], "allow_project_default")
        self.assertEqual(parsed["judge_kind"], "saved_reply")
        self.assertFalse(parsed["is_model_score"])

    def test_safety_refuses_secrets_and_product_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            secret = root / "qwenpaw.secret"
            secret.write_text("secret-body", encoding="utf-8")
            with self.assertRaises(SafetyError):
                assert_readable_session(secret)
            key = root / "credentials.key"
            key.write_text("key-body", encoding="utf-8")
            with self.assertRaises(SafetyError):
                assert_readable_session(key)
            encrypted = root / "desktop.json"
            encrypted.write_bytes(b"AGX1-SECRET-REST")
            with self.assertRaises(SafetyError):
                assert_readable_session(encrypted)
            product = root / "Roaming" / "agentx" / "qwenpaw" / "workspaces" / "default" / "sessions" / "console"
            product.mkdir(parents=True)
            target = product / "conclusion.json"
            with self.assertRaises(SafetyError):
                assert_writable_output(target)
            copied = root / "inbox" / "default_demo.json"
            copied.parent.mkdir()
            copied.write_text(SYNTHETIC.read_text(encoding="utf-8"), encoding="utf-8")
            out = root / "out" / "packet.json"
            code = main(["extract", str(copied), "-o", str(out)])
            self.assertEqual(code, 0)
            self.assertIn("demo.udbx", out.read_text(encoding="utf-8"))

    def test_conclusion_text_has_no_accuracy_figure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reply = root / "r.reply.txt"
            reply.write_text(_reply_json("must_ask"), encoding="utf-8")
            out = root / "4d73fc92.json"
            self.assertEqual(main(["parse-reply", str(reply), "-o", str(out)]), 0)
            body = out.read_text(encoding="utf-8") + out.with_suffix(".txt").read_text(encoding="utf-8")
            self.assertNotIn("准确率", body)
            self.assertNotIn("%", body)



if __name__ == "__main__":
    unittest.main()
