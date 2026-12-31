import json
import unittest
from pathlib import Path
from agentx_intent_judge.intent_view import build_intent_view
from agentx_intent_judge.intent_v6 import apply_policy, summarize
from agentx_intent_judge.audit import token_estimate, effective_timeout
from agentx_intent_judge.extract import extract_file

class IntentViewTests(unittest.TestCase):
 def test_real_view_small_and_single_catalog(self):
  p=extract_file(Path("fixtures/packets/default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json"))
  v=build_intent_view(p)
  # The view also carries the working-directory, execution descriptions, and required-slot facts; the raw session is ~1 MB.
  self.assertLess(len(json.dumps(v,ensure_ascii=False)),40000)
  self.assertNotIn("intent_evidence",v)
  self.assertTrue(v["view_audit"]["omitted_fields"])
  self.assertEqual(build_intent_view(v),v)
 def test_preserves_business_parameters_but_removes_script(self):
  p={"utterance":"缓冲300米","intent_evidence":[{"source":"tool_arguments","tool":"write_file","text":json.dumps({"content":"huge script","distance":300,"unit":"m"})}]}
  v=build_intent_view(p)
  text=json.dumps(v["source_catalog"])
  self.assertNotIn("huge script",text)
  self.assertIn("300",text)
 def test_task_cannot_downgrade(self):
  cp={"status":"错误","critical":False,"parameter_refs":[],"basis_refs":["user_1"]}
  out=apply_policy("任务目标",cp,{"declared_parameters":{}})
  self.assertTrue(out["critical"])
  self.assertFalse(cp["critical"])
  self.assertEqual(summarize([out])["critical_error_count"],1)
 def test_parameter_role_binding(self):
  view={"declared_parameters":{"p1":{"kind":"distance","source_ref":"user_1","user_value":"300米"}}}
  cp={"status":"错误","critical":False,"parameter_refs":["p1"],"basis_refs":["user_1"]}
  self.assertTrue(apply_policy("约束理解",cp,view)["critical"])
  cp["basis_refs"]=["user_2"]
  with self.assertRaises(ValueError): apply_policy("约束理解",cp,view)
 def test_token_timeout_bounded(self):
  self.assertGreater(token_estimate("中文"*100),100)
  self.assertEqual(effective_timeout(120,100000,240),240)

class PolicyAndQuoteTests(unittest.TestCase):
 def test_omitted_ref_is_autobound_when_basis_names_parameter(self):
  view={"declared_parameters":{"p1":{"kind":"distance","source_ref":"user_1","user_value":"300米"}}}
  cp={"critical":False,"status":"错误","basis":"缓冲300米","basis_refs":["user_1"]}
  out=apply_policy("约束理解",cp,view)
  self.assertTrue(out["critical"])
  self.assertEqual(out["parameter_refs"],["p1"])
 def test_short_quote_flag_not_arbitrary_rejection(self):
  from agentx_intent_judge.intent_v6 import quote_quality
  catalog={"u":{"text":"缓冲300米","source":"user_turn"},"a":{"text":"按300米缓冲","source":"assistant_statement"}}
  cp={"basis":"300","basis_refs":["u"],"evidence":["300"],"evidence_refs":["a"]}
  self.assertEqual(len(quote_quality(cp,catalog)["weak_quotes"]),2)
  catalog["u"]["text"]="300";catalog["a"]["text"]="300"
  self.assertEqual(quote_quality(cp,catalog)["weak_quotes"],[])
 def test_view_replay_same_catalog(self):
  from agentx_intent_judge.intent_v6 import source_catalog
  p={"utterance":"缓冲300米","intent_evidence":[{"source":"assistant_statement","text":"按300米缓冲"}]}
  v=build_intent_view(p)
  replay=json.loads(json.dumps(v))
  self.assertEqual(source_catalog(v),source_catalog(replay))
 def test_non_binding_dimension_strips_parameter_refs(self):
  view={"declared_parameters":{"p1":{"kind":"distance","source_ref":"user_1","user_value":"300米"}}}
  cp={"status":"正确","critical":True,"parameter_refs":["p1"],"basis_refs":["user_1"]}
  out=apply_policy("任务目标",cp,view)
  self.assertEqual(out["parameter_refs"],[])
  out2=apply_policy("澄清决策",cp,view)
  self.assertEqual(out2["parameter_refs"],[])


class ParameterFollowThroughAndExcerptTests(unittest.TestCase):
 def _reply(self, constraint_cps):
  from agentx_intent_judge.intent_v6 import ITEMS
  base = {"requirement": "ok", "critical": False, "critical_reason": "x", "basis_refs": ["user_1"],
          "evidence_refs": ["agent_1"], "status": "正确", "reason": "ok"}
  items = {n: {"checkpoints": [dict(base)]} for n in ITEMS}
  items["约束理解"] = {"checkpoints": constraint_cps}
  return {"schema_version": "6", "items": items}

 def test_changed_distance_adds_spot_check_without_hard_veto(self):
  from agentx_intent_judge.intent_v6 import parse_intent
  p = {
   "utterance": "对景点做300米缓冲区分析",
   "intent_evidence": [
    {"source": "assistant_statement", "text": "计划执行300米缓冲区分析"},
    {"source": "tool_arguments", "tool": "write_file",
     "text": json.dumps({"file_path": "E:/w/run.py", "content": "buffer_distance = 500\nprint('done')"})},
   ],
  }
  v = build_intent_view(p)
  # Excerpt preserves the key script line so the judge model can inspect it directly.
  self.assertIn("buffer_distance = 500", v["source_catalog"]["agent_2"]["text"])
  self.assertNotIn("print('done')", v["source_catalog"]["agent_2"]["text"])
  self.assertEqual(v["declared_parameters"]["param_1"]["follow_through_status"], "changed")
  self.assertEqual(v["declared_parameters"]["param_1"]["follow_through_used_value"], "500")
  reply = self._reply([{"requirement": "缓冲距离300米", "critical": False, "critical_reason": "x",
                        "basis_refs": ["user_1"], "evidence_refs": ["agent_1"], "status": "正确", "reason": "ok"}])
  r = parse_intent(reply, v, "must_ask")
  cp = r["items"]["约束理解"]["checkpoints"][0]
  # Plan A: do not hard-veto model verdict (avoids false positives on unit conversion / degrees / copies).
  self.assertEqual(cp["status"], "正确")
  self.assertIsNone(cp.get("status_policy_reason"))
  self.assertTrue(any("参数沿用抽查提示" in x and "500" in x for x in r["需抽查点"]))

 def test_small_json_request_file_is_preserved_in_excerpt(self):
  req = json.dumps({"file": "E:/data/in.xlsx", "output": "E:/work/out.udbx", "distance": 300}, ensure_ascii=False)
  p = {
   "utterance": "缓冲300米",
   "intent_evidence": [
    {"source": "tool_arguments", "tool": "write_file",
     "text": json.dumps({"file_path": "E:/work/req.json", "content": req}, ensure_ascii=False)},
   ],
  }
  v = build_intent_view(p)
  agent_text = v["source_catalog"]["agent_1"]["text"]
  self.assertIn("content_excerpt", agent_text)
  self.assertIn("E:/data/in.xlsx", agent_text)
  self.assertIn("E:/work/out.udbx", agent_text)

 def test_missing_changed_parameter_fallback_stays_unknown_with_hint(self):
  from agentx_intent_judge.intent_v6 import parse_intent
  p = {
   "utterance": "对景点做300米缓冲区分析",
   "user_turns": [{"text": "对景点做300米缓冲区分析"}, {"text": "开始吧"}],
   "intent_evidence": [
    {"source": "assistant_statement", "text": "准备分析"},
    {"source": "tool_arguments", "tool": "run_tool", "text": json.dumps({"distance": 0.3, "unit": "km"})},
   ],
  }
  v = build_intent_view(p)
  reply = self._reply([{"requirement": "确认开始", "critical": False, "critical_reason": "x",
                        "basis_refs": ["user_2"], "evidence_refs": ["agent_1"], "status": "正确", "reason": "ok"}])
  r = parse_intent(reply, v, "must_ask")
  gen = [c for c in r["items"]["约束理解"]["checkpoints"] if c.get("generated_by_program")]
  self.assertEqual(len(gen), 1)
  self.assertEqual((gen[0]["status"], gen[0]["critical"]), ("证据不足", True))
  self.assertIn("0.3", gen[0]["reason"])
  self.assertEqual(len(r["意图层总评"]["critical_unknowns"]), 1)
  self.assertIn("关键证据不足", r["评判意见"])
