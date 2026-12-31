"""Judge backend for any OpenAI-compatible chat completions endpoint (stdlib only).

Config comes from a JSON file (default ./judge.config.json, or --config). It is gitignored
because it holds the API key. See judge.config.example.json. Environment variables are not read.
"""

from __future__ import annotations

import copy
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from agentx_intent_judge.prompt import FOLLOW_UP_SENTENCE, render_prompt

DEFAULT_CONFIG_PATH = Path("judge.config.json")
REQUIRED_KEYS = ("base_url", "api_key", "model")
CONFIG_KEYS = (*REQUIRED_KEYS, "timeout", "retries", "temperature", "max_input_bytes", "max_input_tokens", "max_timeout", "independent", "max_tokens", "extra_body")
FORBIDDEN_JUDGE_MODELS: tuple[str, ...] = ()


@dataclass
class JudgeConfig:
    base_url: str
    api_key: str
    model: str
    timeout: float = 120.0
    retries: int = 2
    temperature: float = 0.0
    max_input_bytes: int = 2_000_000
    max_input_tokens: int = 64_000
    max_timeout: float = 300.0
    independent: bool | None = None
    max_tokens: int | None = None
    extra_body: dict | None = None

    @property
    def host(self) -> str:
        return urlparse(self.base_url).netloc or self.base_url

    @property
    def url(self) -> str:
        base = self.base_url.rstrip("/")
        return base if base.endswith("/chat/completions") else base + "/chat/completions"


def load_config(path: Path | None = None) -> JudgeConfig:
    """Read the endpoint config from a JSON file. The environment is not consulted."""
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    if not path.is_file():
        raise ValueError(
            f"找不到评判端点配置文件 {path}。复制 judge.config.example.json 为 {DEFAULT_CONFIG_PATH.name} 并填写，"
            "或用 --config 指定路径。"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"配置文件不是合法 JSON: {path}（{exc}）") from None
    if not isinstance(data, dict):
        raise ValueError(f"配置文件顶层必须是 JSON 对象: {path}")
    unknown = sorted(set(data) - set(CONFIG_KEYS))
    if unknown:
        raise ValueError(f"配置文件里有不认识的键: {'、'.join(unknown)}。允许的键: {'、'.join(CONFIG_KEYS)}")
    missing = [k for k in REQUIRED_KEYS if not str(data.get(k) or "").strip() or str(data[k]).startswith("<")]
    if missing:
        raise ValueError(f"配置文件 {path} 缺少或没填写: {'、'.join(missing)}")
    name = str(data["model"]).strip()
    if any(bad in name.lower().replace("\u200b", "") for bad in FORBIDDEN_JUDGE_MODELS):
        raise ValueError(f"不要用 {name} 当评判模型，它是样本会话里被评的模型。")
    if data.get("independent") is not None and type(data["independent"]) is not bool:
        raise ValueError("independent 必须为布尔值")
    for field in ("max_input_bytes", "max_input_tokens", "max_tokens"):
        if field in data and (type(data[field]) is not int or data[field] <= 0):
            raise ValueError(f"{field} 必须为正整数")
    extra = data.get("extra_body")
    if extra is not None:
        if not isinstance(extra, dict):
            raise ValueError("extra_body 必须是 JSON 对象")
        clash = sorted({"model", "messages", "temperature", "max_tokens"} & set(extra))
        if clash:
            raise ValueError(f"extra_body 不能覆盖 {'、'.join(clash)}")
    return JudgeConfig(
        base_url=str(data["base_url"]).strip(),
        api_key=str(data["api_key"]).strip(),
        model=name,
        timeout=float(data.get("timeout", 120.0)),
        retries=int(data.get("retries", 2)),
        temperature=float(data.get("temperature", 0.0)),
        max_input_bytes=data.get("max_input_bytes", 2_000_000),
        max_input_tokens=data.get("max_input_tokens", 64_000),
        max_timeout=float(data.get("max_timeout", 300)),
        independent=data.get("independent"),
        max_tokens=data.get("max_tokens"),
        extra_body=extra,
    )


def build_messages(packet: dict[str, Any], *, missing_udbx_output_path: str) -> list[dict[str, str]]:
    from agentx_intent_judge.intent_view import build_intent_view
    pasted = build_intent_view(packet)
    flags = dict(pasted.get("rubric_flags") or {})
    geoai = pasted.get("adapter") == "geoai-chat"
    if not geoai:
        flags["missing_udbx_output_path"] = missing_udbx_output_path
    pasted["rubric_flags"] = flags
    # Strip verbose per-tool accuracy breakdown before sending to LLM (0 token overhead; kept in .view.json/.judge.json).
    obs_for_llm = pasted.get("execution_observation")
    if isinstance(obs_for_llm, dict) and "tool_call_accuracy" in obs_for_llm:
        pasted = copy.deepcopy(pasted)
        pasted["execution_observation"].pop("tool_call_accuracy", None)
    # Compact separators: indentation is pure token overhead for the model. The saved .view.json stays indented.
    packet_text = json.dumps(pasted, ensure_ascii=False, separators=(",", ":"))
    # Output format lives in judge-prompt.txt so the paste path and the API path match.
    user = f"{FOLLOW_UP_SENTENCE}\n\n{packet_text}\n"
    return [
        {"role": "system", "content": render_prompt("geoai-chat" if geoai else "supermap")},
        {"role": "user", "content": user},
    ]


class JudgeRequestError(ValueError):
    """Keep the HTTP disposition separate from the potentially sensitive error body."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status
        self.retryable = status is None or status in (408, 429) or status >= 500


def call_judge(config: JudgeConfig, messages: list[dict[str, str]]) -> str:
    request_body = {"model": config.model, "messages": messages, "temperature": config.temperature}
    if config.max_tokens:
        request_body["max_tokens"] = config.max_tokens
    # Vendor-specific switches (for example a reasoning toggle) are passed through as the user wrote them.
    request_body.update(config.extra_body or {})
    body = json.dumps(request_body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        config.url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {config.api_key}"},
    )
    from agentx_intent_judge.audit import token_estimate, effective_timeout
    estimate = token_estimate("".join(m["content"] for m in messages))
    if estimate > config.max_input_tokens:
        raise ValueError(f"估算token {estimate} 超过 max_input_tokens={config.max_input_tokens}；未发送。")
    timeout = effective_timeout(config.timeout, estimate, config.max_timeout)
    last_error = "未知错误"
    status = None
    for attempt in range(config.retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            return _extract_text(payload)
        except urllib.error.HTTPError as exc:
            status = exc.code
            detail = exc.read().decode("utf-8", "replace")[:300]
            last_error = f"HTTP {exc.code}: {detail}"
            if exc.code not in (408, 429) and exc.code < 500:
                break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            status = None
            last_error = f"网络错误: {exc}"
        if attempt < config.retries:
            time.sleep(2**attempt)
    raise JudgeRequestError(f"调用评判端点失败（{config.host}）: {last_error}", status)


def _extract_text(payload: Any) -> str:
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("评判端点返回的形状不是 chat completions。") from None
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not isinstance(content, str) or not content.strip():
        raise ValueError("评判端点返回了空内容。")
    return content
