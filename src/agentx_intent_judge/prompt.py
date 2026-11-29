"""The judge prompt (spec original) and the one-line follow-up sent with each packet."""

from __future__ import annotations

from pathlib import Path

FOLLOW_UP_SENTENCE = "请按提示词评审下面评判材料，只输出五项判定、意图层总评、执行层问题、技能选择杂质、不确定需抽查的点。"

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "judge-prompt.txt"


def render_prompt() -> str:
    """Return judge-prompt.txt unchanged. The rubric switch stays on the packet."""
    return PROMPT_PATH.read_text(encoding="utf-8")
