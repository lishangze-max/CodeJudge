"""Pure intent checkpoint scoring; legacy weighted scores remain version isolated."""
from collections import Counter
from agentx_intent_judge.execution import execution_summary
from agentx_intent_judge.dimensions import DIMENSIONS as ITEMS

STATUSES = ("正确", "错误", "证据不足", "不适用")

def summarize(checkpoints):
    counts = Counter(c["status"] for c in checkpoints)
    judged = counts["正确"] + counts["错误"]
    applicable = judged + counts["证据不足"]
    verdict = ("不通过" if counts["错误"] else "无法判定" if counts["证据不足"]
               else "通过" if judged else "不适用")
    return {"verdict": verdict, "accuracy": round(100 * counts["正确"] / judged, 1) if judged else None,
            "coverage": {"scope": "listed_checkpoints", "judged": judged, "applicable": applicable,
                         "percent": round(100 * judged / applicable, 1) if applicable else None},
            "counts": dict(counts)}

def parse_intent(payload, packet, rubric):
    raw_items = payload.get("items")
    if not isinstance(raw_items, dict) or set(raw_items) != set(ITEMS):
        raise ValueError("v5 items 必须完整包含任务目标、对象绑定、约束理解、澄清决策。")
    items, all_checks = {}, []
    corpus = None
    if packet:
        import json
        corpus = json.dumps(packet, ensure_ascii=False)
    for name in ITEMS:
        raw = raw_items[name]
        checkpoints = raw.get("checkpoints") if isinstance(raw, dict) else None
        if not isinstance(checkpoints, list) or not checkpoints:
            raise ValueError(f"{name} 必须提供非空 checkpoints；不适用也须说明。")
        for cp in checkpoints:
            if not isinstance(cp, dict) or cp.get("status") not in STATUSES:
                raise ValueError("检查点 status 非法。")
            for key in ("requirement", "basis", "reason"):
                if not isinstance(cp.get(key), str) or not cp[key].strip():
                    raise ValueError(f"检查点缺少 {key}。")
            evidence = cp.get("evidence")
            if not isinstance(evidence, list) or any(not isinstance(e, str) or not e.strip() for e in evidence):
                raise ValueError("evidence 必须为非空字符串组成的数组。")
            if cp["status"] in ("正确", "错误") and not evidence:
                raise ValueError("正确或错误必须有证据。")
            if corpus is not None:
                # Compare against serialized facts, including escaped multiline quotations.
                import json
                for quote in [cp["basis"], *evidence]:
                    if json.dumps(quote, ensure_ascii=False)[1:-1] not in corpus:
                        raise ValueError(f"证据不在评判材料中: {quote[:80]}")
        summary = summarize(checkpoints)
        items[name] = {**summary, "reason": "按检查点计算，执行结果不参与。",
                       "evidence": [], "checkpoints": checkpoints}
        all_checks.extend(checkpoints)
    overall = summarize(all_checks)
    overall.update({"score": None, "method": "intent_checkpoints", "scoring_version": "3",
                    "reason": "任一错误则不通过；无错误但有证据不足则无法判定；全部适用项正确才通过。"})
    return {"schema_version": "5", "judge_kind": "saved_reply", "is_model_score": False,
            "is_product_accuracy": False, "label_zh": "基于对话证据的意图评判；无加权总分。",
            "session_id": (packet or {}).get("session_id"),
            "model_recorded": (packet or {}).get("model"),
            "completeness": {"status": (packet or {}).get("completeness", "unknown")},
            "counts_as_complete_sample": None,
            "listed_checkpoints_fully_judged": overall["coverage"]["percent"] == 100,
            "execution_observation": execution_summary(packet or {}),
            "rubric": {"missing_udbx_output_path": rubric, "note": "只用于澄清决策；产品交互规范不计意图分。"},
            "items": items, "意图层总评": overall,
            "执行层问题": payload.get("执行层问题", []),
            "技能选择杂质": payload.get("技能选择杂质", []),
            "需抽查点": payload.get("需抽查点", [])}
