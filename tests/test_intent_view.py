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
  # The view also carries the working-directory and required-slot facts; the raw session is ~1 MB.
  self.assertLess(len(json.dumps(v,ensure_ascii=False)),35000)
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
  self.assertEqual(summarize([out])["verdict_code"],"INTENT_FAIL_CRITICAL")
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
