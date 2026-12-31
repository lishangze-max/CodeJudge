import unittest
from agentx_intent_judge.intent_v6 import summarize, validate_checkpoint, source_catalog
from agentx_intent_judge.audit import request_audit

class V6Tests(unittest.TestCase):
 def test_criticality(self):
  s1=summarize([{"status":"错误","critical":False}])
  self.assertNotIn("verdict",s1)
  self.assertEqual(s1["critical_error_count"],0)
  s2=summarize([{"status":"证据不足","critical":False},{"status":"正确","critical":True}])
  self.assertEqual(s2["critical_unknown_count"],0)
  s3=summarize([{"status":"证据不足","critical":True}])
  self.assertEqual(s3["critical_unknown_count"],1)
 def test_wrong_source_rejected(self):
  cat=source_catalog({"utterance":"用户需求","intent_evidence":[{"id":"e1","source":"assistant_statement","text":"代理计划"}]})
  cp={"requirement":"需求","basis":"代理计划","basis_refs":["e1"],"evidence":["代理计划"],"evidence_refs":["e1"],"critical":True,"critical_reason":"核心目标","status":"正确","reason":"依据"}
  with self.assertRaises(ValueError): validate_checkpoint(cp,cat)
 def test_user_text_cannot_be_behavior(self):
  cat=source_catalog({"utterance":"用户需求"})
  cp={"requirement":"需求","basis":"用户需求","basis_refs":["user_1"],"evidence":["用户需求"],"evidence_refs":["user_1"],"critical":True,"critical_reason":"核心目标","status":"正确","reason":"依据"}
  with self.assertRaises(ValueError): validate_checkpoint(cp,cat)
 def test_size_guard(self):
  with self.assertRaises(ValueError): request_audit([{"role":"user","content":"long"}],1,"a","b")
 def test_model_relation(self):
  audit=request_audit([{"role":"user","content":"x"}],100,"glm-5.3-flash","glm-5.3")
  self.assertEqual(audit["model_relation"],"same_family_heuristic")
  self.assertFalse(audit["truncated"])

class V6IntegrationTests(unittest.TestCase):
 def packet(self):
  return {"utterance":"缓冲300米", "intent_evidence":[{"source":"assistant_statement","text":"按300米缓冲"}]}
 def payload(self):
  from agentx_intent_judge.intent_v6 import ITEMS
  cp={"requirement":"300米缓冲","basis":"缓冲300米","basis_refs":["user_1"],"evidence":["按300米缓冲"],"evidence_refs":["agent_1"],"critical":True,"critical_reason":"影响核心结果","status":"正确","reason":"明确理解"}
  return {"schema_version":"6","items":{n:{"checkpoints":[dict(cp)]} for n in ITEMS}}
 def test_valid_refs_and_critical_failure(self):
  import json
  from agentx_intent_judge.parse_reply import parse_reply_text
  r=parse_reply_text(json.dumps(self.payload()),packet=self.packet(),cli_rubric="must_ask",require_schema=True)
  self.assertEqual(r["最终分数"],100.0)
  self.assertNotIn("verdict",r["意图层总评"])
  self.assertIn("100.0",r["评判意见"])
  self.assertEqual(r["source_validation"]["status"],"validated")
 def test_no_packet_rejected(self):
  import json
  from agentx_intent_judge.parse_reply import parse_reply_text
  with self.assertRaises(ValueError):
   parse_reply_text(json.dumps(self.payload()),cli_rubric="must_ask")
 def test_agent_basis_cannot_define_requirement(self):
  from agentx_intent_judge.intent_v6 import source_catalog,validate_checkpoint
  cp=self.payload()["items"]["任务目标"]["checkpoints"][0]
  cp["basis"]="按300米缓冲"; cp["basis_refs"]=["agent_1"]
  with self.assertRaisesRegex(ValueError,"来源角色"):
   validate_checkpoint(cp,source_catalog(self.packet()))
 def test_context_allowed(self):
  from agentx_intent_judge.intent_v6 import source_catalog,validate_checkpoint
  packet=self.packet();packet["project_dirs"]=["E:/project"]
  cp=self.payload()["items"]["任务目标"]["checkpoints"][0]
  cp["basis"]="E:/project";cp["basis_refs"]=["context_1"]
  validate_checkpoint(cp,source_catalog(packet))
 def test_unknown_quote_rejected(self):
  from agentx_intent_judge.intent_v6 import source_catalog,validate_checkpoint
  cp=self.payload()["items"]["任务目标"]["checkpoints"][0]
  cp["evidence"]=["不存在的300千米"]
  with self.assertRaisesRegex(ValueError,"原文不在"):
   validate_checkpoint(cp,source_catalog(self.packet()))
