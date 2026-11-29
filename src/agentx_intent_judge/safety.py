"""Read/write guards. Session JSON may be read. Product trees are not written."""

from __future__ import annotations

from pathlib import Path

FORBIDDEN_FILE_NAMES = {"qwenpaw.secret", "credentials.key"}
AGX1_MAGIC = b"AGX1"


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
        if (left, right) in {
            ("qwenpaw", "workspaces"),
            ("sessions", "console"),
            ("roaming", "agentx"),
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
