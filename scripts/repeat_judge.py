"""Repeat an actual judge request, retaining failures and checking checkpoint stability."""
import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
from agentx_intent_judge.cli import main

def run():
    parser=argparse.ArgumentParser()
    parser.add_argument("session")
    parser.add_argument("--out",required=True)
    parser.add_argument("--config",default="judge.config.json")
    parser.add_argument("--runs",type=int,default=3)
    args=parser.parse_args()
    if args.runs < 2: parser.error("runs must be >= 2")
    folder=Path(args.out); folder.mkdir(parents=True,exist_ok=True)
    rows=[]
    for i in range(args.runs):
        target=folder/f"run-{i+1}.json"
        if target.exists() or target.with_suffix(".reply.txt").exists():
            raise ValueError(f"Refusing to overwrite experiment {target}")
        capture=io.StringIO()
        with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture):
            code=main(["judge",args.session,"--config",args.config,"-o",str(target)])
        (folder/f"run-{i+1}.log").write_text(capture.getvalue(),encoding="utf-8")
        row={"run":i+1,"exit_code":code}
        if code==0:
            r=json.loads(target.read_text(encoding="utf-8"))
            row["verdict"]=r["意图层总评"]["verdict"]
            row["counts"]={n:len(v["checkpoints"]) for n,v in r["items"].items()}
            cps=[(n,c["requirement"],c["critical"],c["status"]) for n,v in r["items"].items() for c in v["checkpoints"]]
            row["checkpoints"]=cps
            row["messages_sha256"]=r["request_audit"]["messages_sha256"]
        rows.append(row)
        print(f"run {i+1}: exit={code}, verdict={row.get('verdict')}",flush=True)
        summary={"requested_runs":args.runs,"runs":rows,"successful_runs":sum(r["exit_code"]==0 for r in rows),
                 "all_runs_successful":len(rows)==args.runs and all(r["exit_code"]==0 for r in rows),
                 "note":"No automatic repair; failures retained. Equal labels do not prove semantic agreement."}
        if summary["all_runs_successful"]:
            summary["overall_stable"]=len({r["verdict"] for r in rows})==1
            summary["checkpoints_exactly_stable"]=len({json.dumps(r["checkpoints"],ensure_ascii=False) for r in rows})==1
        transport_failed = code != 0 and "调用评判端点失败" in capture.getvalue()
        if transport_failed:
            summary["stopped_reason"] = "端点请求在重试后失败；停止后续请求，不声称获得稳定性证据。"
        (folder/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
        if transport_failed:
            break
if __name__=="__main__": run()
