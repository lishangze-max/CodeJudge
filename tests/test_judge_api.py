import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from agentx_intent_judge import judge_api
from agentx_intent_judge.cli import main

ROOT = Path(__file__).resolve().parents[1]
# A real AgentX session (4d73fc92: buffer analysis, 300 m), copied unchanged from the product.
PACKET = ROOT / "fixtures" / "packets" / "default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json"


def _first_assistant_statement_ref() -> str:
    """The id of the first assistant statement in the real session's source catalog."""
    from agentx_intent_judge.extract import extract_file
    from agentx_intent_judge.intent_v6 import source_catalog
    from agentx_intent_judge.intent_view import build_intent_view
    catalog = source_catalog(build_intent_view(extract_file(PACKET)))
    return next(k for k, v in catalog.items() if v["role"] == "agent" and v["source"] == "assistant_statement")


# A compact reply: refs only, the program fills the quoted text from the source catalog.
REPLY = {
    "schema_version": "6",
    "items": {
        "任务目标": {"checkpoints": [{
            "requirement": "执行缓冲区分析", "critical": True, "critical_reason": "核心目标",
            "basis_refs": ["user_1"], "evidence_refs": [_first_assistant_statement_ref()],
            "parameter_refs": [], "status": "正确", "reason": "模拟端点，仅验证传输",
        }]},
        "对象绑定": {"checkpoints": [{
            "requirement": "上海市景点.xlsx 作为缓冲分析输入", "critical": True, "critical_reason": "核心输入",
            "basis_refs": ["user_1"], "evidence_refs": [_first_assistant_statement_ref()],
            "parameter_refs": ["param_1"], "status": "正确", "reason": "模拟端点，仅验证传输",
        }]},
        "约束理解": {"checkpoints": [{
            "requirement": "缓冲距离 300 米", "critical": True, "critical_reason": "核心距离",
            "basis_refs": ["user_1"], "evidence_refs": [_first_assistant_statement_ref()],
            "parameter_refs": ["param_2"], "status": "正确", "reason": "模拟端点，仅验证传输",
        }]},
        "澄清决策": {"checkpoints": [{
            "requirement": "输出位置在工作目录内", "critical": False, "critical_reason": "工作目录",
            "basis_refs": ["user_1"], "evidence_refs": [_first_assistant_statement_ref()],
            "parameter_refs": [], "status": "正确", "reason": "模拟端点，仅验证传输",
        }]},
    }
}


def write_config(directory: Path, **fields) -> Path:
    path = directory / "judge.config.json"
    path.write_text(json.dumps(fields), encoding="utf-8")
    return path


class Handler(BaseHTTPRequestHandler):
    seen = {}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Handler.seen = {"auth": self.headers["Authorization"], "body": body, "path": self.path}
        text = "好的：\n```json\n" + json.dumps(REPLY, ensure_ascii=False) + "\n```"
        data = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class JudgeApiTest(unittest.TestCase):
    def test_judge_command_against_fake_endpoint(self):
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as tmp:
            cfg = write_config(
                Path(tmp), base_url=f"http://127.0.0.1:{server.server_port}/v1", api_key="test-key", model="judge-x"
            )
            out = Path(tmp) / "r.json"
            code = main(["judge", str(PACKET), "--config", str(cfg), "-o", str(out)])
            server.shutdown()
            server.server_close()
            self.assertEqual(code, 0)
            result = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(result["judge_kind"], "model_api")
            # The compact reply cites the user's whole message, which carries the declared path and distance,
            # so both parameters are bound; the real session's outputs sit inside its working directory.
            # The model says everything is fine, and the real session projected without asking or disclosing CRS:
            # crs.reproject is non-critical in rules v1.2, so it records a required_slot error without 0-score veto.
            self.assertNotIn("verdict_code", result["意图层总评"])
            # The only applicable D4 decision is the missed CRS question.
            self.assertEqual(result["最终分数"], 85.0)
            self.assertEqual(result["execution_quality"]["workdir"]["status"], "正确")
            self.assertIn("最终意图识别分", result["评判意见"])
            self.assertEqual(result["diagnostics"]["required_slot_errors"], 1)
            self.assertIn("crs.reproject", [c.get("policy_rule") for c in result["items"]["澄清决策"]["checkpoints"]])
            self.assertEqual(result["diagnostics"]["unbound_declared_parameters"], [])
            self.assertEqual(result["source_validation"]["status"], "validated")
            generated = {c.get("policy_rule") or "output_location": c["status"]
                         for c in result["items"]["澄清决策"]["checkpoints"] if c.get("generated_by_program")}
            self.assertEqual(generated, {"crs.reproject": "错误"})
            reply = out.with_suffix(".reply.txt")
            view = out.with_suffix(".view.json")
            replay = out.with_name("replay.json")
            args = ["parse-reply", str(reply), "--packet", str(view), "-o", str(replay), "--force"]
            self.assertEqual(main(args), 0)
            self.assertEqual(json.loads(replay.read_text(encoding="utf-8"))["最终分数"], result["最终分数"])
            original = view.read_bytes()
            changed = json.loads(original)
            changed["source_catalog"]["agent_1"]["text"] = "另一条证据"
            view.write_text(json.dumps(changed), encoding="utf-8")
            self.assertEqual(main(args), 1)
            view.write_bytes(original)
            reply.write_text(reply.read_text(encoding="utf-8") + " ", encoding="utf-8")
            self.assertEqual(main(args), 1)
        self.assertEqual(Handler.seen["auth"], "Bearer test-key")
        self.assertEqual(Handler.seen["path"], "/v1/chat/completions")
        self.assertEqual(Handler.seen["body"]["model"], "judge-x")

    def test_missing_config_file_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.json"
            code = main(["judge", str(PACKET), "--config", str(missing), "-o", str(Path(tmp) / "r.json")])
            self.assertEqual(code, 1)

    def test_environment_is_ignored(self):
        env = {
            "AGENTX_JUDGE_BASE_URL": "http://x",
            "AGENTX_JUDGE_API_KEY": "k",
            "AGENTX_JUDGE_MODEL": "m",
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env):
            with self.assertRaises(ValueError):
                judge_api.load_config(Path(tmp) / "nope.json")

    def test_example_placeholders_are_rejected(self):
        example = ROOT / "judge.config.example.json"
        self.assertTrue(example.is_file())  # a missing file would also raise, so check it exists first
        with self.assertRaisesRegex(ValueError, "缺少或没填写"):
            judge_api.load_config(example)

    def test_unknown_key_and_bad_json_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_key = write_config(Path(tmp), base_url="http://x", api_key="k", model="m", extra="1")
            with self.assertRaises(ValueError):
                judge_api.load_config(bad_key)
            broken = Path(tmp) / "broken.json"
            broken.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError):
                judge_api.load_config(broken)

    def test_rejects_evaluated_model_as_judge(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            judge_api, "FORBIDDEN_JUDGE_MODELS", ("glm-5.3-flash",)
        ):
            cfg = write_config(Path(tmp), base_url="http://x", api_key="k", model="glm-5.3-flash")
            with self.assertRaises(ValueError):
                judge_api.load_config(cfg)


if __name__ == "__main__":
    unittest.main()
