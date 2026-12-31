import unittest
from agentx_intent_judge.recovery import sanitize_reply
from agentx_intent_judge.intent_v6 import parse_intent
class RecoveryTests(unittest.TestCase):
 def setup_data(self):
  cp={"requirement":"缓冲","basis":"缓冲300米","basis_refs":["user_1"],"evidence":["按300米缓冲"],"evidence_refs":["agent_1"],"critical":True,"critical_reason":"核心","status":"正确","reason":"明确"}
  import copy
  return {"schema_version":"6","items":{n:{"checkpoints":[copy.deepcopy(cp)]} for n in ("任务目标","对象绑定","约束理解","澄清决策")}},{"utterance":"缓冲300米","intent_evidence":[{"source":"assistant_statement","text":"按300米缓冲"}],"declared_parameters":{"p":{"kind":"path","source_ref":"user_1","user_value":"x.xlsx"}}}
 def test_unbound_records_critical_unknown(self):
  p,v=self.setup_data();r=parse_intent(p,v,"must_ask")
  self.assertEqual(len(r["意图层总评"]["critical_unknowns"]),1)
  self.assertLess(r["最终分数"],100.0)
 def test_bad_reference_isolated(self):
  p,v=self.setup_data();p["items"]["任务目标"]["checkpoints"][0]["evidence_refs"]=["missing"]
  clean,errors=sanitize_reply(p,v)
  self.assertEqual(len(errors),1)
  self.assertEqual(clean["items"]["任务目标"]["checkpoints"][0]["status"],"证据不足")
  self.assertEqual(clean["items"]["对象绑定"]["checkpoints"][0]["status"],"正确")
