"""Minimal real endpoint probe. No session material or credentials in output."""
import json,time
from pathlib import Path
from dataclasses import replace
from agentx_intent_judge.judge_api import load_config,call_judge
config=replace(load_config(),timeout=20,max_timeout=20,retries=0)
messages=[{"role":"user","content":"只输出JSON：{\"ok\":true}，不要解释。"}]
start=time.monotonic()
record={"model":config.model,"host":config.host,"input":"minimal_json","timeout":20,"retries":0}
try:
 record["reply"]=call_judge(config,messages)
 record["success"]=True
except ValueError as e:
 record.update(success=False,error=str(e))
record["elapsed_seconds"]=round(time.monotonic()-start,2)
path=Path("examples/endpoint-probe.json");path.parent.mkdir(exist_ok=True)
path.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding="utf-8")
print(json.dumps(record,ensure_ascii=False))
