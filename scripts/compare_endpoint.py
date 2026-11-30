import json,time
from pathlib import Path
from dataclasses import replace
from agentx_intent_judge.judge_api import load_config,call_judge,build_messages
from agentx_intent_judge.intent_view import build_intent_view
from agentx_intent_judge.extract import extract_file
config=replace(load_config(),timeout=20,max_timeout=20,retries=0)
view=build_intent_view(extract_file(Path("fixtures/packets/default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json")))
full=build_messages(view,missing_udbx_output_path="must_ask")
cases={"simple":[{"role":"system","content":"根据材料仅输出任务类型和距离的短JSON，不需要引用。"},full[1]],"full":full}
rows=[]
for name,messages in cases.items():
 start=time.monotonic();row={"case":name}
 try:
  reply=call_judge(config,messages);row.update(success=True,reply=reply)
 except ValueError as e: row.update(success=False,error=str(e))
 row["seconds"]=round(time.monotonic()-start,2);rows.append(row)
 Path("examples/endpoint-comparison.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
 print(name,row["success"],row["seconds"],flush=True)
