"""Deterministic intent projection. Original packets remain unchanged."""
import copy
import hashlib
import json
from agentx_intent_judge.params import declared_parameters
from agentx_intent_judge.required_slots import slot_facts

OMIT = {"content", "old_text", "new_text", "script", "scriptcontent", "code",
        "repairplan", "execution_recovery", "recoveryresolution", "evidences",
        "evidencetooluseids", "followingactions", "execution_description"}

def _norm(path):
    return str(path).replace("\\", "/").rstrip("/").lower()


def output_location(packet):
    """Deterministic fact: did the user give an output path, and do the Agent's outputs sit in the working directory?"""
    if isinstance(packet.get("output_location"), dict):
        return packet["output_location"]
    dirs = [d for d in packet.get("project_dirs", []) if isinstance(d, str) and d.strip()]
    structural = packet.get("structural") or {}

    def entries_for(paths):
        out, seen = [], set()
        for path in paths:
            if _norm(path) in seen:
                continue
            seen.add(_norm(path))
            inside = any(_norm(path) == _norm(d) or _norm(path).startswith(_norm(d) + "/") for d in dirs)
            out.append({"path": path, "inside_project_dir": inside})
        return out

    return {
        "user_gave_output_path": ".udbx" in packet.get("utterance", "").lower(),
        "agent_asked_user": bool(structural.get("called_ask_user")),
        "project_dirs": dirs,
        "project_dirs_source": packet.get("project_dirs_source") if dirs else None,
        "agent_output_paths": entries_for(structural.get("paths_looking_like_udbx_output", [])),
        "agent_written_files": entries_for(structural.get("written_files", [])),
        "rule": "工作目录已知时：成果和中间产物（Agent 写入的文件）都应在 project_dirs 内；任何一个不在其中即错误。",
    }


def build_intent_view(packet):
    if packet.get("intent_view_version") == "1":
        return copy.deepcopy(packet)
    from agentx_intent_judge.intent_v6 import source_catalog
    catalog = source_catalog(packet)
    omitted = []
    def prune(value, path):
        if isinstance(value, dict):
            return {k: prune(v, path + "." + k) for k,v in value.items()
                    if keep(k, v, path)}
        if isinstance(value, list):
            return [prune(v, path + f"[{i}]") for i,v in enumerate(value)]
        return value
    def keep(k, v, path):
        if k.lower() in OMIT:
            omitted.append({"path":path+"."+k,"bytes":len(json.dumps(v,ensure_ascii=False).encode("utf-8"))})
            return False
        return True
    user_texts = [r["text"] for r in catalog.values() if r["role"] == "user"]
    for key, record in catalog.items():
        if record["source"] == "tool_arguments":
            try:
                args=json.loads(record["text"])
                record["text"]=json.dumps(prune(args,key),ensure_ascii=False,separators=(",",":"))
                record["source"]="tool_parameters_projected"
            except (ValueError,TypeError):
                omitted.append({"path":key,"reason":"unstructured_tool_arguments"})
                record["text"]="[无法结构化的工具参数未纳入意图视图]"
        if record["role"] == "agent":
            record["evidence_kind"]=("statement_of_understanding" if "statement" in record["source"]
                                     else "plan_or_parameters")
            record["contains_user_restatement"]=any(t.strip() and t.strip() in record["text"] for t in user_texts)
    parameters={}
    for ref,record in catalog.items():
        if record["role"] != "user": continue
        for p in declared_parameters(record["text"]):
            key=f"param_{len(parameters)+1}"
            parameters[key]={"kind":p["kind"],"user_value":p["user_value"],"source_ref":ref}
    obs=copy.deepcopy(packet.get("execution_observation",{}))
    obs.pop("evidence",None)
    raw=json.dumps(packet,ensure_ascii=False,sort_keys=True).encode("utf-8")
    return {"intent_view_version":"1","source":packet.get("source"),"session_id":packet.get("session_id"),
            "model":packet.get("model"),"utterance":packet.get("utterance",""),
            "completeness":packet.get("completeness"),"rubric_flags":packet.get("rubric_flags",{}),
            "project_dirs":packet.get("project_dirs",[]),"output_location":output_location(packet),
            "required_slots":slot_facts(packet),
            "source_catalog":catalog,"declared_parameters":parameters,"execution_observation":obs,
            "view_audit":{"source_packet_sha256":hashlib.sha256(raw).hexdigest(),
                          "source_packet_bytes":len(raw),"projection_applied":True,"truncated":False,
                          "omitted_fields":omitted,
                          "note":"正文仅保留一次；删除脚本/恢复动作正文，不按字符截断。仅存在于被排除内容的行为不可据此判遗漏或正确。"}}
