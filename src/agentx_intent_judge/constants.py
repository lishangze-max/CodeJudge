"""Item names and verdict values shared by reply parsing, aggregation and reports."""

from __future__ import annotations

VERDICTS = ("通过", "不通过", "无法判定")
OVERALL = ("通过", "不通过", "部分通过", "无法判定")
# Legacy schema v1–v4 only; v5 names are intent.ITEMS.
ITEM_NAMES = ("任务识别", "澄清", "参数沿用", "结果达成")
PARAM_ITEM = "参数沿用"


def normalize_rubric(value: str | None) -> str:
    if value in (None, "", "must_ask"):
        return "must_ask"
    if value == "allow_project_default":
        return "allow_project_default"
    raise ValueError("missing_udbx_output_path 只能是 must_ask 或 allow_project_default。")
