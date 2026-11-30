"""The judge prompt (spec original) and the one-line follow-up sent with each packet."""

from __future__ import annotations

from pathlib import Path

FOLLOW_UP_SENTENCE = "请按提示词评审下面评判材料，按 schema v6 输出任务目标、对象绑定、约束理解、澄清决策的检查点，以及执行层问题、技能选择杂质、需抽查点。"

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "judge-prompt.txt"


def render_prompt() -> str:
    """Return judge-prompt.txt unchanged. The rubric switch stays on the packet."""
    return PROMPT_PATH.read_text(encoding="utf-8")
