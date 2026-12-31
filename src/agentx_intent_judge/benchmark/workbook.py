"""One-time import from the reviewed workbook. Runtime scoring needs no Excel library."""
import json
from math import isclose
from zipfile import BadZipFile

from ..audit import digest
from .gold import effective_weights, load_config, require


def _rows(book, name, columns, aliases=None):
    require(name in book.sheetnames, f"缺少工作表 {name}")
    rows = iter(book[name].values)
    header = next(rows, ())
    if aliases:
        header = tuple(aliases.get(label, label) for label in header)
    require(set(columns) <= set(header) and len(header) == len(set(header)), f"{name} 表头不匹配")
    for row in rows:
        if any(x is not None for x in row):
            yield dict(zip(header, row + (None,) * (len(header) - len(row))))


def _na_reason(row, key):
    reason = row.get("na_reason")
    if isinstance(reason, str):
        reason = reason.strip() or None
    require(reason is None or isinstance(reason, str), f"不适用依据须为文本 {key}")
    if "适用状态" in row:
        status = str(row["适用状态"]).strip()
        require(status in ("正常计分", "N/A", "不适用"), f"适用状态无效 {key}")
        require((status != "正常计分") == bool(reason), f"适用状态与不适用依据不符 {key}")
    return reason


def compile_book(book):
    cases = {}
    sizes = {}
    case_aliases = {"意图检查点数": "检查点总数",
                    "可直接发送的命令（AgentX 与 GeoAIChat 通用）": "可直接发送的命令（各平台通用）"}
    for r in _rows(book, "用例与数据", ["用例编号", "任务名称", "主类别", "检查点总数",
                                      "可直接发送的命令（各平台通用）"], case_aliases):
        cid = r["用例编号"]
        require(cid not in cases, f"重复用例 {cid}")
        sizes[cid] = {k: r[k] for k in ("检查点总数", "不适用数", "计分项数") if k in r}
        cases[cid] = dict(case_id=cid, title=r["任务名称"], category=r["主类别"],
                          command=r["可直接发送的命令（各平台通用）"],
                          checkpoints=[], groups=[])
    expected = {}
    for r in _rows(book, "意图检查点", ["用例编号", "检查点编号", "正确理解的判定条件", "维度", "级别",
                                     "分级依据", "判定边界与等价表达", "用户依据（命令原文）",
                                     "计分组编号", "有效权重", "主类别", "任务名称"],
                   {"不适用依据（na_reason）": "na_reason"}):
        cid, key, gid = r["用例编号"], r["检查点编号"], r["计分组编号"]
        require(cid in cases and cases[cid]["category"] == r["主类别"]
                and cases[cid]["title"] == r["任务名称"] and gid, f"检查点与用例不符 {key}")
        point = dict(
            checkpoint_id=key, requirement=r["正确理解的判定条件"], dimension=r["维度"],
            level=r["级别"], level_reason=r["分级依据"], boundary=r["判定边界与等价表达"],
            basis=r["用户依据（命令原文）"], group_id=None if gid == "独立" else gid)
        reason = _na_reason(r, key)
        if reason:
            point["na_reason"] = reason
        cases[cid]["checkpoints"].append(point)
        expected[key] = r["有效权重"]
    # Excel reports the original 3:2:1 allocation even when runtime weights are customized.
    baseline = {**load_config(), "weights": {"L1": 3, "L2": 2, "L3": 1}}
    for r in _rows(book, "共享权重", ["用例编号", "计分组编号", "计分组类别", "组级别", "要求份数",
                                   "子项数", "组总权重", "每项权重", "子项编号", "共享依据"]):
        cid, gid, level = r["用例编号"], r["计分组编号"], r["组级别"]
        members = r["子项编号"].split("、")
        require(cid in cases and len(members) == r["子项数"] and level in baseline["weights"]
                and r["组总权重"] == baseline["weights"][level] * r["要求份数"]
                and isclose(r["每项权重"] * len(members), r["组总权重"]), f"组权重错误 {gid}")
        cases[cid]["groups"].append(dict(group_id=gid, kind=r["计分组类别"], level=level,
                                         unit_count=r["要求份数"], members=members, reason=r["共享依据"]))
    require(cases, "工作簿没有用例")
    for cid, case in cases.items():
        weights = effective_weights(case, baseline)
        active = sum(weight > 0 for weight in weights.values())
        counts = {"检查点总数": len(weights), "不适用数": len(weights) - active, "计分项数": active}
        for label, expected_count in sizes[cid].items():
            require(counts[label] == expected_count, f"{label}不符 {cid}")
        for key, weight in weights.items():
            require(isclose(expected[key], weight), f"有效权重不符 {key}")
    return cases


def freeze(path, version):
    try:
        import openpyxl
    except ImportError as exc:
        raise ValueError("导入 Excel 需要安装 openpyxl") from exc
    require(version.strip(), "请指定金标准版本")
    try:
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            cases = compile_book(book)
        finally:
            book.close()
    except (BadZipFile, TypeError, AttributeError, KeyError, openpyxl.utils.exceptions.InvalidFileException) as exc:
        raise ValueError(f"工作簿格式或字段无效 {exc}") from exc
    header = dict(gold_version=version, gold_sha256=digest(cases))
    return "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                   for row in [header, *cases.values()])
