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
PACKET = ROOT / "fixtures" / "packets" / "b3404d56-packet.json"

REPLY = {
    "schema_version": "3",
    "items": {
        name: {"verdict": "通过", "reason": "r", "evidence": ["e"]}
        for name in ("分工判断", "任务识别", "澄清", "执行方式")
    },
    "意图层总评": {"verdict": "通过", "reason": "r", "evidence": ["e"]},
    "rubric": {"missing_udbx_output_path": "must_ask"},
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
            code = main(["judge", "--packet", str(PACKET), "--config", str(cfg), "-o", str(out)])
            server.shutdown()
            self.assertEqual(code, 0)
            result = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(result["judge_kind"], "model_api")
            self.assertEqual(result["意图层总评"]["verdict"], "通过")
            self.assertTrue(out.with_suffix(".reply.txt").exists())
        self.assertEqual(Handler.seen["auth"], "Bearer test-key")
        self.assertEqual(Handler.seen["path"], "/v1/chat/completions")
        self.assertEqual(Handler.seen["body"]["model"], "judge-x")

    def test_missing_config_file_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.json"
            code = main(["judge", "--packet", str(PACKET), "--config", str(missing), "-o", str(Path(tmp) / "r.json")])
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
        with tempfile.TemporaryDirectory() as tmp:
            cfg = write_config(Path(tmp), base_url="http://x", api_key="k", model="glm-5.3-flash")
            with self.assertRaises(ValueError):
                judge_api.load_config(cfg)


if __name__ == "__main__":
    unittest.main()
