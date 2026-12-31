"""Batch aggregation and rules-consistency audit for GeoAIChat evaluations."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from agentx_intent_judge.batch import (
    render_summary_markdown as _shared_render_summary_markdown,
    resolve_result_paths as _shared_resolve_result_paths,
    summarize_results_with_sig,
)
from geoai_chat_intent_judge.slots import load_rules, rules_sha256


def resolve_result_paths(targets: list[Path], pattern: str = "*-turn-1.judge.json") -> list[Path]:
    return _shared_resolve_result_paths(targets, pattern)


def summarize_results(result_paths: list[Path], *, allow_mixed_rules: bool = False) -> dict[str, Any]:
    current_rules = load_rules()
    current_sig = f"{current_rules['version']}:{rules_sha256(current_rules)[:12]}"
    return summarize_results_with_sig(
        result_paths,
        current_sig=current_sig,
        allow_mixed_rules=allow_mixed_rules,
        rejudge_hint="重新 extract",
    )


def render_summary_markdown(summary: dict[str, Any]) -> str:
    return _shared_render_summary_markdown(summary, product_title="GeoAIChat")
