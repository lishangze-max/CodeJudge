"""Human-readable paired report, with no raw session text or endpoint credentials."""
from collections import Counter
from fractions import Fraction
from statistics import mean

from ..dimensions import DIMENSION_LABELS
from .comparison import _pct
from .gold import DIMENSIONS
from .scoring_v51 import UNKNOWN

PLATFORMS = {"agentx": "AgentX", "geoai_chat": "GeoAIChat"}


def diagnostics(report):
    """Keep macro scores separate from pooled coverage and count core states per run."""
    dims = {}
    for dim in report["dimensions"]:
        values = []
        for case in report["cases"]:
            runs = case["runs"]
            if not case["selected"] or not all(dim in p["dimension_correct"] for p in runs):
                continue
            values.append([mean(Fraction(p["dimension_correct"][dim][side]) /
                                Fraction(p["dimension_weights"][dim]["common"]) for p in runs)
                           for side in (0, 1)])
        a, b = (mean(v[i] for v in values) if values else None for i in (0, 1))
        dims[dim] = dict(cases=len(values), agentx=_pct(a), geoai_chat=_pct(b),
                         delta=_pct(a - b) if values else None)
    runs = [p for case in report["cases"] for p in case["runs"]]
    core = {k: dict(Counter(p[k]["core"]["state"] for p in runs)) for k in PLATFORMS}
    unknown = {k: dict(Counter(row[k] for p in runs for row in p["omitted"] if row[k] in UNKNOWN))
               for k in PLATFORMS}
    return dict(dimensions=dims, core_states=core, unknown_reasons=unknown)


def _fmt(value):
    return "—" if value is None else f"{value:.2f}"


def _interval(row):
    rounded = row["full_delta_interval"]
    exact = row.get("full_delta_interval_exact", rounded)
    # Preserve sign when rounding to two decimals would falsely suggest a tie.
    values = [f"{float(Fraction(x)):.4g}" if not v and Fraction(x) else _fmt(v)
              for v, x in zip(rounded, exact)]
    return "[" + ", ".join(values) + "]"


def _cell(text):
    return str(text).replace("|", "／").replace("\n", " ").replace("\r", " ")


def _performance_lines(perf):
    def rate(stats):
        value = stats["success_rate_pct"]
        return "—" if value is None else f"{value:.2f}%（{stats['counts']['success']}/{stats['denominator']}）"

    sides = (("agentx", "AgentX"), ("geoai-chat", "GeoAIChat"))
    lines = ["## 任务成功率与性能", "",
             "以下指标独立于意图得分。按产品题次统计，成功率分母为成功、业务失败及明确系统失败之和。"
             "默认由裁判依据会话判断完成情况，未读取成果文件核验。未知题次不计入分母，含裁判异常。未记录的测量值显示为 —。", "",
             "|范围|平台|任务成功率|未完成|系统失败|未知|其中裁判异常|可判覆盖率|平均 token（样本数）|平均秒数（样本数）|",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for label, group in [("全批", perf["platforms"]), *perf["categories"].items()]:
        for key, name in sides:
            stats = group[key]
            if not stats["planned"]:
                lines.append(f"|{label}|{name}|暂无样本|—|—|—|—|—|—|—|")
                continue
            counts = stats["counts"]
            tokens, seconds = stats["total_tokens"], stats["task_total_time_seconds"]
            lines.append(f"|{label}|{name}|{rate(stats)}|{counts['failed']}|{counts['system_failure']}|"
                         f"{counts['unknown']}|{stats['evaluation_failure_count']}|{stats['coverage_pct']:.2f}%|"
                         f"{_fmt(tokens['mean'])}（{tokens['n']}）|{_fmt(seconds['mean'])}（{seconds['n']}）|")
    paired = perf["paired"]
    lines += ["", f"双方均可判 {paired['outcome_count']} 题次，AgentX 成功率 {rate(paired['agentx'])}，"
              f"GeoAIChat 成功率 {rate(paired['geoai-chat'])}。双方都成功 {paired['both_success']} 题次。", "",
              "|平台|测量项|有效题次|合计|均值|中位数|P95|", "|---|---|---:|---:|---:|---:|---:|"]
    for key, name in sides:
        for field, label in (("input_tokens", "输入 token"), ("output_tokens", "输出 token"),
                             ("total_tokens", "总 token"), ("task_total_time_seconds", "任务耗时（秒）"),
                             ("successful_time_seconds", "成功任务耗时（秒）"),
                             ("session_seconds", "单任务会话跨度（秒，仅参考）")):
            stats = perf["platforms"][key][field]
            lines.append(f"|{name}|{label}|{stats['n']}|" +
                         "|".join(_fmt(stats[k]) for k in ("total", "mean", "median", "p95")) + "|")
    lines += ["", "仅比较双方都成功且该项都有记录的同题同轮样本。计量范围和模型分词方式可能不同。", "",
              "|测量项|配对题次|AgentX 均值|GeoAIChat 均值|", "|---|---:|---:|---:|"]
    for field, label in (("total_tokens", "总 token"), ("task_total_time_seconds", "任务耗时（秒）")):
        a, b = (paired[field][key] for key, _ in sides)
        lines.append(f"|{label}|{a['n']}|{_fmt(a['mean'])}|{_fmt(b['mean'])}|")
    return lines + ["", "任务结果依据裁判可见的执行证据或补录的验收记录。逐题状态、原因和测量来源见 comparison.json 的 performance.runs。", ""]


def render_report(report):
    s, batch, diag = report["summary"], report["batch"], report["diagnostics"]
    cov, policy = report["coverage"], report["coverage_policy"]
    counts = batch["counts"]
    profile = report["judge_profile"] or {}
    labels = {"batch": "入选题数不足", **{d: d + " 共同覆盖不足" for d in DIMENSIONS},
              **{cat: cat + "入选不足" for cat in report["categories"]}}
    lines = [
        "# GIS 智能体意图识别对比报告 v5.1", "",
        f"**意图识别结论为{report['conclusion']}**　差值取 AgentX 减 GeoAIChat，单位为分。", "",
        f"入选 **{s['selected']}/{s['applicable']}** 题，配对均分差 **{_fmt(s['paired_delta'])}**。"
        f"全部适用题的差值区间为 **{_interval(s)}**。这个区间表示缺证造成的不确定性。", "",
        f"轮次 {', '.join(report['run_ids'])}。计划评判 {batch['planned']} 条会话，"
        f"本次完成 {counts.get('completed', 0)} 条，复用 {counts.get('reused', 0)} 条，"
        f"未完成 {len(batch['issues'])} 条，额外重试 {batch['retries']} 次。", "",
    ]
    if report["publication_blockers"]:
        lines += ["结论限制包括" + "、".join(labels.get(b, b) for b in report["publication_blockers"]) + "。", ""]
    lines += [
        "## 配对结果", "",
        "|范围|入选 / 适用|最低入选|共同覆盖率|AgentX|GeoAIChat|差值|全量差值区间|",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, row in [("全批", s), *report["categories"].items()]:
        minimum = policy["min_by_category"].get(label, policy["min_cases"])
        lines.append(f"|{label}|{row['selected']} / {row['applicable']}|{minimum}|{row['common_coverage_pct']:.2f}%|"
                     f"{_fmt(row['agentx_mean'])}|{_fmt(row['geoai_chat_mean'])}|{_fmt(row['paired_delta'])}|{_interval(row)}|")
    lines += [
        "", f"AgentX 平均覆盖率 {cov['agentx_pct']:.2f}%，GeoAIChat 为 {cov['geoai_chat_pct']:.2f}%。"
        f"相差 {cov['gap_pp']:.2f} 个百分点。复核门槛为 {100*policy['review_gap']:g} 个百分点，"
        f"{'已超出，需复核' if report['thresholds']['review_gap'] else '未超出'}。", "",
        f"每轮共同覆盖率至少 {policy['pair']:.1%}，双方核心项均可判且无待复核项。"
        "全部计划轮次均通过才入选。先按题平均，再跨题等权平均。缺失会话按全题未知计入区间。", "",
        *_performance_lines(report["performance"]),
        "## 维度诊断", "",
        f"共同覆盖率按全部适用权重计算，最低要求为 {policy['dimension']:.1%}。"
        "均分只使用已入选且每轮该维度都存在共同可判项的题。破折号表示无可比分数。", "",
        "|维度|共同覆盖率|可比题数|AgentX|GeoAIChat|差值|", "|---|---:|---:|---:|---:|---:|",
    ]
    for dim, name in zip(DIMENSIONS, DIMENSION_LABELS.values()):
        if dim in diag["dimensions"]:
            row = diag["dimensions"][dim]
            lines.append(f"|{dim} {name}|{report['dimensions'][dim]['common_coverage_pct']:.2f}%|{row['cases']}|"
                         f"{_fmt(row['agentx'])}|{_fmt(row['geoai_chat'])}|{_fmt(row['delta'])}|")
    lines += ["", "## 核心状态与缺证", "", "按题次统计核心状态，包括未入选题次。", "",
              "|平台|核心全对|存在核心误解|核心待定|不适用|", "|---|---:|---:|---:|---:|"]
    for side, name in PLATFORMS.items():
        stats = diag["core_states"][side]
        lines.append(f"|{name}|" + "|".join(str(stats.get(k, 0)) for k in
                                          ("核心全对", "存在核心误解", "核心待定", "不适用")) + "|")
    lines += ["", "|缺证检查点数|AgentX|GeoAIChat|", "|---|---:|---:|"]
    for code, reason in UNKNOWN.items():
        nums = [diag["unknown_reasons"][k].get(code, 0) for k in PLATFORMS]
        lines.append(f"|{code} {reason}|{nums[0]}|{nums[1]}|")
    errors = [(case["case_id"], p["run_id"], name, p[k]["core"]["errors"])
              for case in report["cases"] for p in case["runs"]
              for k, name in PLATFORMS.items() if p[k]["core"]["errors"]]
    if errors:
        lines += ["", "### 核心误解定位", "", "|题号|轮次|平台|错误检查点|", "|---|---|---|---|"]
        for cid, run, name, ids in errors:
            lines.append(f"|{cid}|{run}|{name}|{'、'.join(ids)}|")
    if report["evidence_priority"]:
        lines += ["", "## 优先补证", "", "按单题差值区间宽度排序，完整清单见 comparison.json。", ""]
        for row in report["evidence_priority"][:10]:
            lines.append(f"- {row['case_id']} 第 {row['run_id']} 轮，区间宽度 {row['interval_width']:.2f} 分")
    if batch["issues"]:
        lines += ["", "## 未完成的评判", "", "|题号|轮次|平台|原因|请求次数|", "|---|---|---|---|---:|"]
        for item in batch["issues"]:
            lines.append(f"|{item['case_id']}|{item['run_id']}|{item['adapter']}|{item['error']}|{item['attempts']}|")
    lines += ["", "## 逐题结果", "", "|题号|类别|AgentX|GeoAIChat|差值|全量区间|入选或排除原因|",
              "|---|---|---:|---:|---:|---:|---|"]
    for row in report["cases"]:
        reason = "；".join(p["run_id"] + " 轮 " + "、".join(p["exclusions"])
                          for p in row["runs"] if p["exclusions"]) or "入选"
        lines.append(f"|{row['case_id']}|{row['category']}|{_fmt(row['agentx_score'])}|"
                     f"{_fmt(row['geoai_chat_score'])}|{_fmt(row['paired_delta'])}|{_interval(row)}|{reason}|")
    lines += ["", "## 复核信息", "",
              f"- 裁判模型 {_cell(profile.get('judge_model', '无有效请求'))}",
              f"- 金标准 {_cell(report['gold_version'])}，摘要 `{report['gold_sha256']}`",
              f"- 评分版本 {report['scoring_version']}，配置摘要 `{report['score_sha256']}`",
              "- 单题原始证据、检查点判定及请求审计见平台子目录。各轮差异见 comparison.json。", ""]
    return "\n".join(lines)
