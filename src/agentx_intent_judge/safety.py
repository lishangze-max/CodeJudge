"""Read/write guards. Session JSON may be read. Product trees are not written."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

FORBIDDEN_FILE_NAMES = {"qwenpaw.secret", "credentials.key"}
AGX1_MAGIC = b"AGX1"

SENSITIVE_KEY_RE = re.compile(
    r"^(?:db_?secret|pass(?:word|wd)?|pwd|secret|api_?key|access_?token|auth_?token|client_?secret|private_?key)$",
    re.IGNORECASE,
)
_NON_SECRET_HINT_RE = re.compile(r"下方填写|口令（|请填写|请输入|^\[REDACTED\]$|^<[^>]+>$")
_JSON_SECRET_KV_RE = re.compile(
    r'((?:\\)?"(?P<k>db_?secret|password|passwd|pwd|api_?key|access_?token|auth_?token|client_?secret)(?:\\)?"\s*:\s*(?:\\)?")(?P<v>[^"\\\r\n]+)((?:\\)?")',
    re.IGNORECASE,
)
_LINE_SECRET_KV_RE = re.compile(
    r"(?m)(^|[\r\n,;，；|（(\s])(?P<k>db_?secret|password|passwd|pwd|api_?key|access_?token|auth_?token)(?P<sep>\s*[:=]\s*)(?P<v>[^\s,;，；|)）\"'\\\r\n]+)",
    re.IGNORECASE,
)
_SETTER_SECRET_RE = re.compile(
    r"(?i)(\bset(?:Password|Passwd|Secret|ApiKey|Token)\s*\(\s*\\?['\"])(?P<v>[^'\"\\\r\n]+)(\\?['\"]\s*\))"
)
_ASSIGN_SECRET_RE = re.compile(
    r"(?i)\b(?P<k>db_?secret|password|passwd|pwd|api_?key|access_?token)(?P<sep>\s*=\s*)(?P<q>['\"])(?P<v>[^'\"\r\n]+)(?P=q)"
)
_URI_SECRET_RE = re.compile(
    r"(?i)\b(postgres(?:ql)?|mysql|mariadb|oracle|mssql|sqlserver|mongodb|redis)://([^:/@\s\"']+):([^@/\s\"']+)@"
)


def _is_non_secret_placeholder(val: str) -> bool:
    s = val.strip()
    if not s or s in {"None", "null", "''", '""'}:
        return True
    if s.startswith(("我提供", "[REDACTED]")):
        return True
    return bool(_NON_SECRET_HINT_RE.search(s))


def redact_secrets_in_text(text: str) -> str:
    """Mask inline passwords, dbSecret values, API keys, and credentialed DB URIs in arbitrary text."""
    if not isinstance(text, str) or not text:
        return text
    out = _URI_SECRET_RE.sub(r"\1://\2:[REDACTED]@", text)
    out = _SETTER_SECRET_RE.sub(
        lambda m: m.group(0) if _is_non_secret_placeholder(m.group("v")) else f"{m.group(1)}[REDACTED]{m.group(3)}",
        out,
    )
    out = _JSON_SECRET_KV_RE.sub(
        lambda m: m.group(0) if _is_non_secret_placeholder(m.group("v")) else f'{m.group(1)}[REDACTED]{m.group(4)}',
        out,
    )
    out = _ASSIGN_SECRET_RE.sub(
        lambda m: m.group(0)
        if _is_non_secret_placeholder(m.group("v"))
        else f"{m.group('k')}{m.group('sep')}{m.group('q')}[REDACTED]{m.group('q')}",
        out,
    )
    out = _LINE_SECRET_KV_RE.sub(
        lambda m: m.group(0)
        if _is_non_secret_placeholder(m.group("v"))
        else f"{m.group(1)}{m.group('k')}{m.group('sep')}[REDACTED]",
        out,
    )
    return out


def redact_secrets(value: Any) -> Any:
    """Recursively mask sensitive credential fields in dicts, lists, and strings."""
    if isinstance(value, str):
        return redact_secrets_in_text(value)
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and SENSITIVE_KEY_RE.match(k.replace("-", "_")):
                if isinstance(v, str) and not _is_non_secret_placeholder(v):
                    out[k] = "[REDACTED]"
                    continue
            out[k] = redact_secrets(v)
        return out
    return value


class SafetyError(RuntimeError):
    """Raised when a path would read secrets or write into AgentX."""


def resolve_path(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _parts(path: Path) -> list[str]:
    return [part.lower() for part in path.parts]


def is_forbidden_file(path: Path) -> bool:
    name = path.name.lower()
    if name in FORBIDDEN_FILE_NAMES:
        return True
    if name.endswith(".agx1") or "agx1" in name:
        return True
    parts = set(_parts(path))
    return bool(parts & FORBIDDEN_FILE_NAMES)


def is_product_tree(path: Path) -> bool:
    """True when a path sits in an AgentX/qwenpaw session or product directory."""
    parts = _parts(path)
    for index in range(len(parts) - 1):
        left, right = parts[index], parts[index + 1]
        if left == "roaming" and right.startswith("agentx.products-"):
            return True
        if (left, right) in {
            ("qwenpaw", "workspaces"),
            ("sessions", "console"),
            ("roaming", "agentx"),
            ("idesktopx", "expert-transcripts"),
            ("roaming", "geoaichat"),
            ("agentx", "qwenpaw"),
        }:
            return True
    return False


def assert_readable_session(path: Path) -> Path:
    resolved = resolve_path(path)
    if is_forbidden_file(path) or is_forbidden_file(resolved):
        raise SafetyError(
            f"拒绝读取 {path} 。不会打开 qwenpaw.secret、credentials.key 或 AGX1 加密配置。"
        )
    if not resolved.is_file():
        raise SafetyError(f"找不到会话或评判材料文件: {path}")
    with resolved.open("rb") as handle:
        magic = handle.read(len(AGX1_MAGIC))
    if magic.startswith(AGX1_MAGIC):
        raise SafetyError(f"拒绝读取 AGX1 加密配置: {path}")
    return resolved


def assert_writable_output(path: Path) -> Path:
    resolved = resolve_path(path)
    if is_forbidden_file(path) or is_forbidden_file(resolved):
        raise SafetyError(f"拒绝把输出写到 {path}")
    if is_product_tree(resolved) or is_product_tree(path):
        raise SafetyError(
            "拒绝写入 AgentX 产品目录或会话目录。请把 JSON 复制出来，输出写到产品目录之外。"
        )
    parent = resolved.parent
    if is_product_tree(parent):
        raise SafetyError(
            "拒绝写入 AgentX 产品目录或会话目录。请把输出写到产品目录之外。"
        )
    return resolved


def read_warning_for_source(path: Path) -> str | None:
    resolved = resolve_path(path)
    if is_product_tree(resolved) or is_product_tree(path):
        return (
            "会话文件仍在 AgentX 产品或会话目录内。程序只读它，但评分前应先把 JSON "
            "复制到产品目录之外。"
        )
    return None
