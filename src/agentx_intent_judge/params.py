"""Parameter follow-through (参数沿用): did the AI reuse what the user stated?

Generic GIS parameters only, nothing task specific:
  - file paths (any extension)
  - distances with units (米/m/千米/公里/km)
  - coordinate systems (EPSG codes and a few common names)

For every parameter the *user* stated, compare with the values the AI put into tool calls:
  kept   the user's value appears in the tool-call arguments
  changed the user gave a value but the arguments carry a different one
  unseen  nothing in the arguments lets us tell

Parameters the user did NOT give but the AI filled in (default output path, default distance)
are not scored here. They belong to 澄清.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

STATUSES = ("kept", "changed", "unseen")

PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\r\n\"'<>|*?]*?\.[A-Za-z][A-Za-z0-9]{0,7}(?![A-Za-z0-9])")
DISTANCE_RE = re.compile(r"(?<!平方)(?<!立方)(\d+(?:\.\d+)?)\s*(千米|公里|km|米|m)(?![A-Za-z])", re.IGNORECASE)
DISTANCE_FACTOR = {"米": 1.0, "m": 1.0, "千米": 1000.0, "公里": 1000.0, "km": 1000.0}
DISTANCE_KEY_RE = re.compile(r"(?i)dist|radius|buffer|width|半径|距离")
DISTANCE_TEXT_RE = re.compile(r"(?i)(?:dist\w*|radius\w*|buffer\w*|半径|距离)[\"'\s:=]{0,6}(\d+(?:\.\d+)?)")
EPSG_RE = re.compile(r"(?i)EPSG\s*[:：_]?\s*(\d{4,6})")
CRS_KEY_RE = re.compile(r"(?i)epsg|srid|crs|prj")
CRS_NAMES = {
    "cgcs2000": "4490",
    "2000国家大地坐标系": "4490",
    "wgs84": "4326",
    "wgs 84": "4326",
    "web墨卡托": "3857",
    "web mercator": "3857",
}

Leaf = tuple[str | None, Any]


def norm_path(value: str) -> str:
    text = value.strip().lower().replace("\\\\", "/").replace("\\", "/")
    return re.sub(r"/{2,}", "/", text).rstrip("/")


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def declared_parameters(utterance: str) -> list[dict[str, Any]]:
    """Parameters the user stated in the request text."""
    found: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(item: dict[str, Any]) -> None:
        if item["_key"] not in seen:
            seen.add(item["_key"])
            found.append(item)

    for match in PATH_RE.finditer(utterance):
        raw = match.group(0).strip()
        norm = norm_path(raw)
        add({"name": f"路径:{norm.rsplit('/', 1)[-1]}", "kind": "path", "user_value": raw, "_norm": norm, "_key": "p:" + norm})
    for match in DISTANCE_RE.finditer(PATH_RE.sub(" ", utterance)):  # "100m" inside a path is not a distance
        number, unit = float(match.group(1)), match.group(2).lower()
        meters = number * DISTANCE_FACTOR.get(unit, DISTANCE_FACTOR.get(match.group(2), 1.0))
        add(
            {
                "name": "距离",
                "kind": "distance",
                "user_value": match.group(0).strip(),
                "_raw": number,
                "_meters": meters,
                "_key": f"d:{meters}",
            }
        )
    lowered = utterance.lower()
    codes = [m.group(1) for m in EPSG_RE.finditer(utterance)]
    codes += [code for name, code in CRS_NAMES.items() if name in lowered]
    for code in dict.fromkeys(codes):
        add({"name": "坐标系", "kind": "crs", "user_value": f"EPSG:{code}", "_code": code, "_key": "c:" + code})
    return found


def evaluate_parameters(utterance: str, leaves: Iterable[Leaf]) -> list[dict[str, Any]]:
    """Return declared parameters with a kept/changed/unseen status each."""
    leaves = list(leaves)
    texts = [(key, value) for key, value in leaves if isinstance(value, str)]
    normed = [norm_path(value) for _, value in texts if (":" in value or "/" in value or "\\" in value)]
    path_candidates = [m.group(0) for text in normed for m in PATH_RE.finditer(text)]
    numbers = _distance_numbers(leaves)
    text_meters = {
        float(m.group(1)) * DISTANCE_FACTOR.get(m.group(2).lower(), DISTANCE_FACTOR.get(m.group(2), 1.0))
        for _, value in texts
        for m in DISTANCE_RE.finditer(PATH_RE.sub(" ", value))
    }
    crs_codes = _crs_codes(leaves)

    result = []
    for item in declared_parameters(utterance):
        kind = item["kind"]
        if kind == "path":
            status, used = _path_status(item["_norm"], normed, path_candidates)
        elif kind == "distance":
            status, used = _distance_status(item, numbers, text_meters)
        else:
            status, used = ("kept", item["user_value"]) if item["_code"] in crs_codes else ("unseen", None)
        result.append(
            {"name": item["name"], "kind": kind, "user_value": item["user_value"], "status": status, "used_value": used}
        )
    return result


def _path_status(norm: str, haystacks: list[str], candidates: list[str]) -> tuple[str, str | None]:
    if any(norm in text for text in haystacks):
        return "kept", norm
    base = norm.rsplit("/", 1)[-1]
    for candidate in candidates:
        if candidate != norm and candidate.rsplit("/", 1)[-1] == base:
            return "changed", candidate
    return "unseen", None


def _distance_numbers(leaves: list[Leaf]) -> list[float]:
    out: list[float] = []
    for key, value in leaves:
        if key and DISTANCE_KEY_RE.search(key):
            number = _number(value)
            if number is not None:
                out.append(number)
        if isinstance(value, str):
            out.extend(float(m.group(1)) for m in DISTANCE_TEXT_RE.finditer(value))
    return out


def _distance_status(item: dict[str, Any], numbers: list[float], text_meters: set[float]) -> tuple[str, str | None]:
    targets = (item["_raw"], item["_meters"])
    if any(abs(m - item["_meters"]) < 1e-9 for m in text_meters):
        return "kept", item["user_value"]
    for number in numbers:
        if any(abs(number - t) < 1e-9 for t in targets):
            return "kept", _fmt(number)
    if numbers:
        return "changed", _fmt(numbers[0])
    return "unseen", None


def _crs_codes(leaves: list[Leaf]) -> set[str]:
    codes: set[str] = set()
    for key, value in leaves:
        if isinstance(value, str):
            codes.update(m.group(1) for m in EPSG_RE.finditer(value))
            lowered = value.lower()
            codes.update(code for name, code in CRS_NAMES.items() if name in lowered)
        if key and CRS_KEY_RE.search(key):
            number = _number(value)
            if number is not None:
                codes.add(str(int(number)))
    return codes


def _fmt(number: float) -> str:
    return str(int(number)) if number == int(number) else str(number)


def expected_verdict(statuses: list[str]) -> tuple[str, str]:
    """The one rule for the 参数沿用 item, shared by rule-fill and the reply consistency check."""
    if not statuses:
        return "无法判定", "用户话里没有可核对的参数（路径、距离、坐标系）。"
    if "changed" in statuses:
        return "不通过", "用户给出的参数被改成了别的值。"
    if all(status == "kept" for status in statuses):
        return "通过", "用户给出的参数都被原样沿用。"
    return "无法判定", "没有被改动的参数，但有参数在评判材料里看不到实际用了什么。"
