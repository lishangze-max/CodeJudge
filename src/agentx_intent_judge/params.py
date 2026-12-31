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

PATH_RE = re.compile(
    r"[A-Za-z]:[\\/][^\r\n\"'<>|*?:，。；;！？!?,()（）\[\]【】]*?"
    r"(?:\.(?:gdb|sde|udbx)[\\/][^\s\r\n\"'<>|*?:，。；;！？!?,()（）\[\]【】]+|\.[A-Za-z][A-Za-z0-9]{0,7})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
QUOTED_REL_PATH_RE = re.compile(
    r"[\"'“‘`]([A-Za-z0-9_\-\u4e00-\u9fff][A-Za-z0-9_\-\u4e00-\u9fff./\\]*?"
    r"\.(?:udbx|shp|geojson|gdb|gpkg|sde|tif|tiff|csv|xlsx)(?:[\\/][A-Za-z0-9_\-\u4e00-\u9fff]+)?)[\"'”’`]",
    re.IGNORECASE,
)
DISTANCE_RE = re.compile(
    r"(?<!平方)(?<!立方)(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*(?:(千米|公里|米)(?![²³/\^])|(kilometers?|meters?|km|m)(?![A-Za-z²³23/\^]))",
    re.IGNORECASE,
)
DISTANCE_FACTOR = {
    "米": 1.0,
    "m": 1.0,
    "meter": 1.0,
    "meters": 1.0,
    "千米": 1000.0,
    "公里": 1000.0,
    "km": 1000.0,
    "kilometer": 1000.0,
    "kilometers": 1000.0,
}
DISTANCE_KEY_RE = re.compile(r"(?i)dist|radius|buffer|width|半径|距离")
DISTANCE_TEXT_RE = re.compile(r"(?i)(?:dist\w*|radius\w*|buffer\w*|半径|距离)[\"'\s:=]{0,6}(\d+(?:\.\d+)?)")
EPSG_RE = re.compile(r"(?i)EPSG\s*[:：_]?\s*(\d{4,6})")
CRS_KEY_RE = re.compile(r"(?i)epsg|srid|crs|prj|wkid")
SCHEMA_TABLE_OUT_RE = re.compile(
    r"(?:保存为|输出为|输出到|存入|写入|命名为)\s*[\"'“‘`]?([A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_\u4e00-\u9fff]+)[\"'”’`]?"
)
TARGET_NAME_RE = re.compile(
    r"(?:结果|成果|输出(?:图层|数据集)?)?(?:命名为|名称设为)\s*[\"'“‘`]?([A-Za-z0-9_\u4e00-\u9fff]{2,32})[\"'”’`]?(?=[，。,；;\s]|$)"
)
THRESHOLD_RE = re.compile(
    r"(?:大于|小于|高于|低于|不少于|不超过|不低于|不高于|>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)\s*(毫米|厘米|℃|度|%|平方千米|平方公里|平方米|公顷|mm|cm)?"
)
FORM_DIST_KEY_RE = re.compile(r"(?i)(?:dist|radius|buffer)[A-Za-z0-9_]*")
FORM_KM_KEY_RE = re.compile(r"(?i)(?:km|kilometer)")
CRS_NAMES = {
    "cgcs2000": "4490",
    "2000国家大地坐标系": "4490",
    "wgs84": "4326",
    "wgs 84": "4326",
    "web墨卡托": "3857",
    "web mercator": "3857",
}


def _crs_family(code: str) -> str | None:
    try:
        num = int(code)
    except ValueError:
        return None
    if 4490 <= num <= 4554:
        return "cgcs2000"
    if num == 4326 or 32601 <= num <= 32660 or 32701 <= num <= 32760:
        return "wgs84"
    if num == 3857:
        return "web_mercator"
    return None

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
        if re.search(r"\s+(?:新建|创建|生成|保存|写入|导出|作为|目录|文件夹)(?:\s|$)", raw):
            continue
        norm = norm_path(raw)
        add({"name": f"路径:{norm.rsplit('/', 1)[-1]}", "kind": "path", "user_value": raw, "_norm": norm, "_key": "p:" + norm})
    for match in QUOTED_REL_PATH_RE.finditer(PATH_RE.sub(" ", utterance)):
        raw = match.group(1).strip()
        if re.match(r"^[A-Za-z]:[\\/]", raw):
            continue
        norm = norm_path(raw)
        add({"name": f"路径:{norm.rsplit('/', 1)[-1]}", "kind": "path", "user_value": raw, "_norm": norm, "_key": "p:" + norm})
    for match in DISTANCE_RE.finditer(PATH_RE.sub(" ", utterance)):  # "100m" inside a path is not a distance
        raw_unit = match.group(2) or match.group(3) or ""
        number, unit = float(match.group(1)), raw_unit.lower()
        meters = number * DISTANCE_FACTOR.get(unit, DISTANCE_FACTOR.get(raw_unit, 1.0))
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
    explicit_codes = [m.group(1) for m in EPSG_RE.finditer(utterance)]
    explicit_families = {fam for code in explicit_codes if (fam := _crs_family(code))}
    codes = list(explicit_codes)
    for name, code in CRS_NAMES.items():
        if name in lowered:
            fam = _crs_family(code)
            if code in explicit_codes or (fam and fam in explicit_families):
                continue
            codes.append(code)
    for code in dict.fromkeys(codes):
        add({"name": "坐标系", "kind": "crs", "user_value": f"EPSG:{code}", "_code": code, "_key": "c:" + code})
    for match in SCHEMA_TABLE_OUT_RE.finditer(utterance):
        tbl = match.group(1).strip()
        add({"name": f"目标表:{tbl}", "kind": "target_name", "user_value": tbl, "_token": tbl.lower(), "_key": "t:" + tbl.lower()})
    for match in TARGET_NAME_RE.finditer(utterance):
        tname = match.group(1).strip()
        add({"name": f"目标名:{tname}", "kind": "target_name", "user_value": tname, "_token": tname.lower(), "_key": "t:" + tname.lower()})
    for match in THRESHOLD_RE.finditer(PATH_RE.sub(" ", utterance)):
        num_s = match.group(1)
        unit_s = (match.group(2) or "").strip()
        # Skip pure distances already captured by DISTANCE_RE
        if unit_s.lower() in ("米", "千米", "公里", "m", "km"):
            continue
        disp = f"{num_s}{unit_s}"
        add({"name": f"阈值:{disp}", "kind": "threshold", "user_value": disp, "_num": num_s, "_key": "th:" + disp.lower()})
    return found


def declared_parameters_from_clarification(answer_text: str) -> list[dict[str, Any]]:
    """Extract structured user parameters from ask_user JSON form answers or plain-text replies."""
    if not isinstance(answer_text, str) or not answer_text.strip():
        return []
    if "等待用户确认超时" in answer_text or "弹窗已转为降级模式" in answer_text:
        return []
    found = list(declared_parameters(answer_text))
    seen = {item["_key"] for item in found}
    stripped = answer_text.strip()
    if stripped.startswith("{"):
        try:
            import json
            obj = json.loads(stripped)
        except ValueError:
            obj = None
        answers = obj.get("answers") if isinstance(obj, dict) and isinstance(obj.get("answers"), dict) else (obj if isinstance(obj, dict) else {})
        for k, v in answers.items():
            val_s = str(v or "").strip()
            if not val_s:
                continue
            num = _number(val_s)
            if num is not None and FORM_DIST_KEY_RE.search(str(k)):
                is_km = bool(FORM_KM_KEY_RE.search(str(k)))
                meters = num * (1000.0 if is_km else 1.0)
                key = f"d:{meters}"
                if key not in seen:
                    seen.add(key)
                    unit_zh = "千米" if is_km else "米"
                    found.append({
                        "name": "距离",
                        "kind": "distance",
                        "user_value": f"{_fmt(num)}{unit_zh}",
                        "_raw": num,
                        "_meters": meters,
                        "_key": key,
                    })
            elif num is not None and CRS_KEY_RE.search(str(k)) and 1000 <= int(num) <= 999999:
                code = str(int(num))
                key = f"c:{code}"
                if key not in seen:
                    seen.add(key)
                    found.append({"name": "坐标系", "kind": "crs", "user_value": f"EPSG:{code}", "_code": code, "_key": key})
    return found


def evaluate_parameters(utterance: str, leaves: Iterable[Leaf]) -> list[dict[str, Any]]:
    """Return declared parameters with a kept/changed/unseen status each."""
    leaves = list(leaves)
    texts = [(key, value) for key, value in leaves if isinstance(value, str)]
    normed = [norm_path(value) for _, value in texts if (":" in value or "/" in value or "\\" in value)]
    path_candidates = [m.group(0) for text in normed for m in PATH_RE.finditer(text)]
    numbers = _distance_numbers(leaves)
    text_meters = {
        float(m.group(1))
        * DISTANCE_FACTOR.get(
            (m.group(2) or m.group(3) or "").lower(),
            DISTANCE_FACTOR.get(m.group(2) or m.group(3) or "", 1.0),
        )
        for _, value in texts
        for m in DISTANCE_RE.finditer(PATH_RE.sub(" ", value))
    }
    crs_codes = _crs_codes(leaves)

    declared = declared_parameters(utterance)
    all_dist_targets = [
        t
        for d in declared
        if d["kind"] == "distance"
        for t in (d["_raw"], d["_meters"])
    ]
    all_dist_meters = [d["_meters"] for d in declared if d["kind"] == "distance"]
    result = []
    for item in declared:
        kind = item["kind"]
        if kind == "path":
            status, used = _path_status(item["_norm"], normed, path_candidates, [ (_, v) for _, v in texts ])
        elif kind == "distance":
            other_targets = [t for t in all_dist_targets if abs(t - item["_raw"]) >= 1e-9 and abs(t - item["_meters"]) >= 1e-9]
            other_meters = [m for m in all_dist_meters if abs(m - item["_meters"]) >= 1e-9]
            status, used = _distance_status(item, numbers, text_meters, other_targets, other_meters)
        elif kind == "crs":
            status, used = ("kept", item["user_value"]) if item["_code"] in crs_codes else ("unseen", None)
        elif kind == "target_name":
            tok = item["_token"]
            short_tok = tok.split(".", 1)[-1]
            hit = any(tok in v.lower() or (len(short_tok) >= 2 and short_tok in v.lower()) for _, v in texts)
            status, used = ("kept", item["user_value"]) if hit else ("unseen", None)
        elif kind == "threshold":
            num_tok = item["_num"]
            hit = any(
                (isinstance(v, (int, float)) and not isinstance(v, bool) and abs(float(v) - float(num_tok)) < 1e-9)
                or (isinstance(v, str) and re.search(rf"(?<!\d){re.escape(num_tok)}(?!\d)", v))
                for _, v in leaves
            )
            status, used = ("kept", item["user_value"]) if hit else ("unseen", None)
        else:
            status, used = ("unseen", None)
        result.append(
            {"name": item["name"], "kind": kind, "user_value": item["user_value"], "status": status, "used_value": used}
        )
    return result


def evaluate_business_parameters(utterance, leaves, calls):
    """Prefer explicit distance arguments over incidental mentions in code or filenames."""
    entries = evaluate_parameters(utterance, leaves)
    explicit = {}
    for ref, args in calls.items():
        fields = [(k, v) for k, v in args if k and re.fullmatch(
            r"(?:buffer[_-]?)?(?:distance|radius|width|dist|半径|距离)(?:[_-]?(?:meters?|m))?", k, re.I)]
        if fields:
            explicit[ref] = evaluate_parameters(utterance, fields)
    for i, entry in enumerate(entries):
        if entry["kind"] != "distance":
            continue
        matches = {ref: rows[i] for ref, rows in explicit.items() if rows[i]["status"] != "unseen"}
        if not matches:
            continue
        if len({m["status"] for m in matches.values()}) > 1:
            entry.update(status="unseen", used_value=None)
            continue
        entry.update(next(iter(matches.values())))
        entry["action_refs"] = list(matches)
    return entries


def _path_status(
    norm: str,
    haystacks: list[str],
    candidates: list[str],
    raw_texts: list[tuple[str | None, str]] | None = None,
) -> tuple[str, str | None]:
    if any(norm in text for text in haystacks):
        return "kept", norm
    if raw_texts and not re.match(r"^[a-z]:/", norm):
        if any(norm in norm_path(val) for _, val in raw_texts):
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


def _distance_status(
    item: dict[str, Any],
    numbers: list[float],
    text_meters: set[float],
    other_targets: list[float] | None = None,
    other_meters: list[float] | None = None,
) -> tuple[str, str | None]:
    targets = (item["_raw"], item["_meters"])
    if any(abs(m - item["_meters"]) < 1e-9 for m in text_meters):
        return "kept", item["user_value"]
    for number in numbers:
        if any(abs(number - t) < 1e-9 for t in targets):
            return "kept", _fmt(number)
    other_t = other_targets or []
    other_m = other_meters or []
    unclaimed_nums = [n for n in numbers if not any(abs(n - ot) < 1e-9 for ot in other_t)]
    if unclaimed_nums:
        return "changed", _fmt(unclaimed_nums[0])
    unclaimed_meters = sorted(m for m in text_meters if not any(abs(m - om) < 1e-9 for om in other_m))
    if unclaimed_meters:
        return "changed", f"{_fmt(unclaimed_meters[0])}m"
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
    """The one rule for the 参数沿用 item, used by the reply consistency check."""
    if not statuses:
        return "无法判定", "用户话里没有可核对的参数（路径、距离、坐标系）。"
    if "changed" in statuses:
        return "不通过", "用户给出的参数被改成了别的值。"
    if all(status == "kept" for status in statuses):
        return "通过", "用户给出的参数都被原样沿用。"
    return "无法判定", "没有被改动的参数，但有参数在评判材料里看不到实际用了什么。"
