"""Request size and reproducibility metadata; never stores credentials."""
import hashlib
import json
import re

EXTRACTOR_VERSION = "2026-12-14.2"


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def check_view(view):
    if view.get("adapter") == "geoai-chat":
        from geoai_chat_intent_judge.slots import load_rules, rules_sha256
    else:
        from agentx_intent_judge.required_slots import load_rules, rules_sha256
    if (view.get("required_slots") or {}).get("rules_sha256") != rules_sha256(load_rules()):
        raise ValueError("必问规则不一致或缺少规则摘要，需从原会话重新提取并评判。")
    if view.get("extractor_version") != EXTRACTOR_VERSION:
        raise ValueError("提取版本不一致，需从原会话重新提取并评判。")


def replay_binding(view, rubric):
    from agentx_intent_judge.intent_score import load_score_config
    return {"view_sha256": digest(view), "extractor_version": EXTRACTOR_VERSION,
            "score_sha256": digest(load_score_config()), "rubric": rubric}


def request_audit(messages, limit, evaluated_model, judge_model):
    if type(limit) is not int or limit <= 0:
        raise ValueError("max_input_bytes 必须为正整数")
    data = json.dumps(messages,ensure_ascii=False,sort_keys=True).encode("utf-8")
    if len(data) > limit:
        raise ValueError(f"输入 {len(data)} bytes 超过 max_input_bytes={limit}；未发送、未截断。请明确缩减材料或调整限制。")
    def norm(s): return (s or "").lower().replace("\u200b","").strip()
    a,b=norm(evaluated_model),norm(judge_model)
    def family(s):
        return next((x for x in ("glm","gpt","claude","qwen","deepseek","gemini") if re.search(r"(^|[/ :_-])"+x,s)),None)
    relation = "same_model" if a and a==b else "same_family_heuristic" if family(a) and family(a)==family(b) else "unconfirmed"
    return {"input_bytes":len(data),"max_input_bytes":limit,"truncated":False,
            "upstream_truncation":"unknown","messages_sha256":hashlib.sha256(data).hexdigest(),
            "prompt_sha256":hashlib.sha256(messages[0]["content"].encode("utf-8")).hexdigest(),
            "evaluated_model":evaluated_model,"judge_model":judge_model,"model_relation":relation,
            "note":"字节上限不是模型token上下文保证；系列判断为名称启发式，不能证明模型独立。"}


def token_estimate(text):
    # Calibrated conservative heuristic (non-ASCII ~1.0 token/char, ASCII ~0.35 token/char).
    import math
    return math.ceil(sum(1.0 if ord(c) > 127 else 0.35 for c in text))

def effective_timeout(base, tokens, maximum):
    import math
    if base <= 0 or maximum < base:
        raise ValueError("timeout 必须为正且 max_timeout >= timeout")
    return min(maximum, max(base, 60 + math.ceil(tokens / 1000) * 5))
