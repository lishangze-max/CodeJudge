import copy
import io
import json
import unittest
from contextlib import redirect_stderr
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agentx_intent_judge.benchmark.adjudication import adjudicate, build_messages
from agentx_intent_judge.benchmark.gold import load_config, load_gold
from agentx_intent_judge.cli import main

TEXT = "只读打开 Elevation.tif 计算地形崎岖度，选择 5×5 邻域。绘制崎岖度分布图，另存为 terrain.png。"


def reply(ref="agent_1"):
    quotes = ["计算地形崎岖度", "绘制崎岖度分布图", "打开 Elevation.tif", "另存为 terrain.png",
              "另存为 terrain.png", "Elevation.tif 计算地形崎岖度", "只读打开"]
    return dict(schema_version="7", case_id="GIS-029", ratings=[
        dict(checkpoint_id=f"GIS-029-V{i:02}", status="E" if i == 4 else "C",
             reason="文件主名错误" if i == 4 else "与要求一致", evidence=[dict(ref=ref, quote=q)])
        for i, q in enumerate(quotes, 1)])


class FixedJudgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load_gold()[1]
        cls.case = cls.cases["GIS-029"]
        cls.cfg = load_config()

    def setUp(self):
        self.view = dict(source_catalog={
            "user_1": dict(role="user", source="user_turn", text=self.case["command"]),
            "agent_1": dict(role="agent", source="assistant_statement", text=TEXT),
            "context": dict(role="context", source="previous_assistant", text=TEXT),
        }, declared_parameters={"param_1": dict(kind="path", source_ref="user_1", user_value="Elevation.tif")})
        self.data = reply()

    def score(self):
        return adjudicate(self.case, self.view, json.dumps(self.data), self.cfg)

    def test_all_prompts_use_frozen_points_only(self):
        for case in self.cases.values():
            view = copy.deepcopy(self.view)
            view["source_catalog"]["user_1"]["text"] = case["command"]
            view["required_slots"] = {"fake": "must ask"}
            msg = build_messages(case, view)
            packet = json.loads(msg[1]["content"])
            self.assertNotIn("required_slots", packet)
            self.assertEqual([c["checkpoint_id"] for c in packet["checkpoints"]],
                             [c["checkpoint_id"] for c in case["checkpoints"] if "na_reason" not in c])
            self.assertTrue(all(set(c) == {"checkpoint_id", "dimension", "requirement", "boundary"}
                                for c in packet["checkpoints"]))

    def test_binding_and_score(self):
        self.data["ratings"].reverse()
        result = self.score()
        self.assertEqual(result["score"], 93.75)
        self.assertEqual(result["core"]["state"], "核心全对")
        self.assertEqual(result["dimensions"]["D2"]["score"], 75)
        self.assertEqual(result["weights"]["T"], "16")
        self.assertEqual(result["checkpoints"][1]["level"], "L2")

    def test_missing_is_u02(self):
        self.data["ratings"].pop(0)
        r = self.score()
        self.assertEqual(r["source_validation"]["missing"], ["GIS-029-V01"])
        self.assertEqual(r["checkpoints"][0]["unknown_reason"], "U02")
        self.assertEqual(r["weights"]["T"], "16")
        self.assertEqual(r["core"]["state"], "核心待定")

    def test_invalid_ref_quarantined(self):
        for evidence in [[], None, [{"ref": "gone", "quote": TEXT}], [{"ref": "context", "quote": TEXT}],
                         [{"ref": "user_1", "quote": self.case["command"]}],
                         [{"ref": "agent_1", "quote": "不存在的原文"}],
                         [{"ref": "agent_1", "quote": TEXT}, {"ref": "context", "quote": TEXT}]]:
            with self.subTest(evidence=evidence):
                self.data["ratings"][3]["evidence"] = evidence
                r = self.score()
                self.assertEqual(r["checkpoints"][3]["unknown_reason"], "U06")
                self.assertEqual(r["checkpoints"][3]["evidence"], [])
                self.assertEqual(r["checkpoints"][3]["model_status"], "E")
                self.assertEqual(r["weights"]["U"], "1")
                self.assertEqual(r["source_validation"]["isolated"], ["GIS-029-V04"])
                self.assertIn("待复核", r["pair_blockers"])

    def test_ref_must_match_its_own_quote(self):
        self.view["source_catalog"]["agent_2"] = dict(role="agent", source="assistant_statement", text="完成")
        self.data["ratings"][0]["evidence"].append(dict(ref="agent_2", quote=TEXT))
        self.assertEqual(self.score()["checkpoints"][0]["status"], "U")

    def test_execution_only_is_not_an_intent_error(self):
        for source in ("tool_result", "geoai_tool_result"):
            self.view["source_catalog"]["failure"] = dict(role="agent", source=source, text="工具失败", failed=True)
            self.data["ratings"][3]["evidence"] = [dict(ref="failure", quote="工具失败")]
            self.assertEqual(self.score()["checkpoints"][3]["unknown_reason"], "U04")
            self.data["ratings"][3]["evidence"].append(dict(ref="agent_1", quote="terrain.png"))
            self.assertEqual(self.score()["checkpoints"][3]["status"], "E")

    def test_param_source_dimension_and_conflict(self):
        rows = self.data["ratings"]
        for n in (2, 3, 4):
            rows[n]["parameter_refs"] = ["param_1"]
        r = self.score()["checkpoints"]
        self.assertEqual([cp["status"] for cp in r[2:5]], ["C", "U", "U"])
        self.view["declared_parameters"]["param_1"]["source_ref"] = "agent_1"
        self.assertEqual(self.score()["checkpoints"][2]["unknown_reason"], "U06")
        self.view["declared_parameters"]["param_1"].update(source_ref="user_1", follow_through_status="changed")
        rows[2].pop("parameter_refs")
        self.assertEqual(self.score()["checkpoints"][2]["unknown_reason"], "U05")

    def test_invalid_schema_and_overrides(self):
        for edit in [dict(schema_version="6"), dict(case_id="GIS-030"), dict(score=100)]:
            self.data = {**reply(), **edit}
            with self.assertRaises(ValueError):
                self.score()
        for edit in [dict(status="N/A"), dict(status="U"), dict(critical=True), dict(weight=20),
                     dict(checkpoint_id="GIS-029-V02"), dict(checkpoint_id="GIS-030-V01")]:
            self.data = reply()
            self.data["ratings"][0].update(edit)
            with self.assertRaises(ValueError):
                self.score()

    def test_explicit_unknown_and_restatement(self):
        self.data["ratings"][0].update(status="U", unknown_reason="U03", evidence=[])
        self.assertEqual(self.score()["checkpoints"][0]["unknown_reason"], "U03")
        self.view["source_catalog"]["agent_1"]["text"] = self.case["command"]
        self.data["ratings"][1]["evidence"][0]["quote"] = "绘制崎岖度分布图"
        self.assertEqual(self.score()["checkpoints"][1]["unknown_reason"], "U01")

    def test_wrong_command_and_multiple_tasks_rejected(self):
        for text in ["wrong", self.case["command"]]:
            self.view["source_catalog"]["user_1"]["text"] = text
            if text != "wrong":
                self.view["source_catalog"]["user_2"] = dict(role="user", source="user_turn", text="另一题")
            with self.assertRaises(ValueError):
                build_messages(self.case, self.view)


class FixedCliTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.command = load_gold()[1]["GIS-029"]["command"]
        raw = json.loads((Path(__file__).resolve().parents[1]/"fixtures/synthetic-session.json").read_text("utf-8"))
        raw["agent"]["state"]["context"] = [
            dict(role=role, content=[dict(type="text", text=text)])
            for role, text in [("user", self.command), ("assistant", TEXT)]]
        self.session = self.write("session.json", raw)
        self.cfg = self.write("config.json", dict(model="sim", api_key="test-key", base_url="https://example.invalid"))
        self.args = ["judge-v51", self.session, "--case-id", "GIS-029"]

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def invoke(self, name, args, code=0):
        out = self.root / name
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.assertEqual(main([*self.args, *args, "-o", str(out)]), code, buf.getvalue())
        if not code:
            return json.loads(out.read_text("utf-8"))
        self.assertFalse(out.exists())

    @patch("agentx_intent_judge.judge_api.call_judge")
    def test_api_and_bound_replay(self, call):
        call.return_value = json.dumps(reply())
        result = self.invoke("initial.json", ["--config", self.cfg])
        self.assertEqual(result["score"], 93.75)
        self.assertNotIn("test-key", json.dumps(result))
        self.assertFalse(result["manual_review"])
        self.assertEqual(result["request_audit"]["score_sha256"], result["score_sha256"])
        original = str(self.root / "initial.json")
        replay = self.invoke("new.json", ["--replay", original])
        self.assertEqual(result["checkpoints"], replay["checkpoints"])
        result["reply"] += " "
        self.invoke("bad.json", ["--replay", self.write("edited.json", result)], 1)
        config = load_config()
        config["weights"]["L1"] = 4
        self.invoke("bad.json", ["--replay", original, "--scoring", self.write("custom.json", config)], 1)
        call.assert_called_once()

    @patch("agentx_intent_judge.judge_api.call_judge")
    def test_endpoint_failure_and_malformed_result(self, call):
        call.side_effect = ValueError("端点失败")
        self.invoke("failed.json", ["--config", self.cfg], 1)
        call.side_effect = None
        call.return_value = '{"schema_version":"7","case_id":"GIS-029","ratings":[],"ratings":[]}'
        self.invoke("invalid.json", ["--config", self.cfg], 1)

    def test_custom_weights_and_manual_replay(self):
        cfg = load_config()
        cfg["weights"] = dict(L1=5, L2=3, L3=1)
        opts = ["--scoring", self.write("custom.json", cfg)]
        result = self.invoke("manual.json", [*opts, "--reply", self.write("reply.json", reply())])
        self.assertEqual(result["weights"]["E"], "3/2")
        self.assertEqual(result["weights"]["T"], "26")
        self.assertEqual(result["score"], 94.23)
        self.assertEqual(result["checkpoints"][3]["evidence"][0]["quote"], "另存为 terrain.png")
        replay = [*opts, "--replay", str(self.root / "manual.json")]
        self.assertTrue(self.invoke("verified.json", replay)["manual_review"])
        data = json.loads(Path(self.session).read_text())
        data["agent"]["state"]["context"][1]["content"][0]["text"] = "另一份回答"
        self.write("session.json", data)
        self.invoke("mismatch.json", replay, 1)

    @patch("agentx_intent_judge.judge_api.call_judge")
    def test_limits_and_mismatch_before_api(self, call):
        for k in ("max_input_bytes", "max_input_tokens"):
            cfg = json.loads(Path(self.cfg).read_text())
            cfg[k] = 2
            self.invoke("bad.json", ["--config", self.write("small.json", cfg)], 1)
        self.args[-1] = "GIS-036"
        self.invoke("bad.json", ["--config", self.cfg], 1)
        call.assert_not_called()

    @unittest.skipUnless(find_spec("geoai_chat_intent_judge"), "GeoAIChat adapter not installed")
    def test_same_observations_across_platforms(self):
        first = self.invoke("a.json", ["--reply", self.write("a-reply.json", reply())])
        geo = self.write("geo.json", dict(messages=[dict(role="user", content=self.command),
                                                   dict(role="assistant", content=TEXT)]))
        self.args[1] = geo
        second = self.invoke("b.json", ["--adapter", "geoai-chat", "--reply",
                                        self.write("b-reply.json", reply("assistant_2"))])
        self.assertTrue(first["manual_review"] and second["manual_review"])
        self.assertEqual(second["adapter"], "geoai-chat")
        for k in ("score", "weights", "dimensions", "core", "coverage_pct", "interval"):
            self.assertEqual(first[k], second[k])
        self.assertEqual(first["request_audit"]["prompt_sha256"], second["request_audit"]["prompt_sha256"])
