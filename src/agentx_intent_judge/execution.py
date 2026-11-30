"""Observed execution facts only; no inference of final task success from a partial log."""
import json

def observe_result(packet, text):
    events = packet.setdefault("_execution_events", [])
    # Tool text can contain a JSON receipt after a human-readable first line.
    decoder = json.JSONDecoder()
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj, _ = decoder.raw_decode(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        context = obj.get("context")
        schedule = obj.get("schedule")
        wrapped = obj.get("agentxExecution")
        if isinstance(wrapped, dict):
            context = wrapped.get("context")
        phase = next((v.get("phase") for v in (context, schedule)
                      if isinstance(v, dict) and isinstance(v.get("phase"), str)), None)
        code = obj.get("code")
        failure = (obj.get("success") is False or obj.get("accepted") is False
                   or (isinstance(code, str) and any(t in code for t in ("FAIL", "ERROR", "NO_PROGRESS", "MISMATCH"))))
        if phase or failure:
            events.append({"phase": phase, "failure": failure, "code": code, "evidence": line})

def execution_summary(packet):
    if isinstance(packet.get("execution_observation"), dict):
        return packet["execution_observation"]
    events = packet.get("_execution_events", [])
    phases = [e["phase"] for e in events if e["phase"]]
    return {
        "failure_observed": any(e["failure"] for e in events),
        "stop_observed": "stopped" in phases,
        "last_observed_state": phases[-1] if phases else "unknown",
        "final_outcome": "unknown",
        "record_truncated": None,
        "evidence": events[-1]["evidence"] if events else None,
        "note": "仅记录日志中的状态；出现失败或停止不证明任务最终失败，日志是否截断未知。"
    }
