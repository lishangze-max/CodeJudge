"""The judge prompt (core + adapter-specific rules) and the one-line follow-up sent with each packet."""

from __future__ import annotations

from pathlib import Path

FOLLOW_UP_SENTENCE = "请按提示词评审下面评判材料，按 schema v6 输出任务目标、对象绑定、约束理解、澄清决策的检查点，以及执行层问题、技能选择杂质、需抽查点。"

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
CORE_PROMPT_PATH = PROMPTS_DIR / "judge-prompt-core.txt"
ADAPTER_PROMPTS = {
    "supermap": PROMPTS_DIR / "judge-prompt-supermap.txt",
    "geoai-chat": PROMPTS_DIR / "judge-prompt-geoai-chat.txt",
}
# Kept for backwards compatibility with any caller inspecting PROMPT_PATH.
PROMPT_PATH = CORE_PROMPT_PATH


def render_prompt(adapter: str = "supermap") -> str:
    """Render the system prompt by combining the shared v6 core with the adapter-specific rules."""
    adapter_path = ADAPTER_PROMPTS.get(adapter)
    if adapter_path is None:
        raise ValueError(f"未知的提示词适配器: {adapter!r}（支持：{', '.join(sorted(ADAPTER_PROMPTS))}）")
    core = CORE_PROMPT_PATH.read_text(encoding="utf-8").strip()
    extra = adapter_path.read_text(encoding="utf-8").strip()
    return f"{core}\n\n{extra}\n"
