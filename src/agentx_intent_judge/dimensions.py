"""Display labels for stable v5/v6 keys."""

DIMENSION_LABELS = {
    "任务目标": "任务意图识别",
    "对象绑定": "对象识别与语义角色绑定",
    "约束理解": "参数与约束理解",
    "澄清决策": "歧义消解与澄清决策",
}
DIMENSIONS = tuple(DIMENSION_LABELS)


def dimension_label(key: str) -> str:
    return DIMENSION_LABELS.get(key, key)
