> 历史资料：v1–v4，非当前行为。当前文档见 [v5](../INTENT_V5.md)。

# AgentX 意图层评判 Wiki

> 适用对象：SuperMap AgentX 在 iDesktopX **12.1.1.0-125** 会话中的 GIS **意图层**评测。
> 本工具不改 AgentX 产品，不启动任何地理处理。
> 当前版本：评判项 4 项，回复 schema `"4"`，评分配置 `scoring.json` version `"2"`。

## 目录

1. [概述](#1-概述)
2. [评测流程总览](#2-评测流程总览)
3. [评判项与判定口径](#3-评判项与判定口径)
4. [评分是怎么算的](#4-评分是怎么算的)
5. [运行指南](#5-运行指南)
6. [输出文件说明](#6-输出文件说明)
7. [配置与开关](#7-配置与开关)
8. [安全约束](#8-安全约束)
9. [常见问题与退出码](#9-常见问题与退出码)
10. [版本变更](#10-版本变更)
11. [横向产品对比](#11-横向产品对比)
12. [确定发布指标](#12-确定发布指标)
13. [已知局限](#13-已知局限)
14. [目录结构](#14-目录结构)

---

## 1. 概述

评测要回答：**AgentX 有没有听懂用户要什么，并把事情做成？**

| 项目 | 说明 |
| --- | --- |
| 评测对象 | AgentX 会话 JSON（`default_<id>.json`） |
| 评判项 | 任务识别、澄清、参数沿用、结果达成（共 4 项） |
| 环境 | Python 3.10+，无第三方依赖 |
| 命令 | `extract`（抽取）、`judge`（模型评判）、`parse-reply`（重新解析已保存回复） |
| 已移除 | 分工判断、执行方式两个评判项，以及 `rule-fill` 命令 |

---

## 2. 评测流程总览

```
会话 JSON ──(先复制出产品目录)──▶ extract ──▶ 评判材料 packet
                                              │
                                        judge(调用模型)
                                              │
                                 四项等第 JSON（schema v4）+ .reply.txt
                                              │
                                  parse_reply 校验、规范化
                                              │
                               aggregate（程序算总评与得分）
                                              │
                                   结论 JSON + 文本报告
```

| 阶段 | 谁来做 | 产出 |
| --- | --- | --- |
| 抽取事实 | 规则（`extract.py`、`params.py`） | 工具、技能、计划、错误码、路径、参数核对结果 |
| 打四项等第 | 模型（`judge`） | 通过 / 不通过 / 无法判定 |
| 算总评与得分 | 程序（`aggregate.py`） | 总评、0–100 得分、覆盖度 |

原则：
- **结构事实只来自 JSON**，模型不能自己「发现」工具名、路径或错误码。
- **总评由程序算**，模型给的总评只存进 `model_overall` 作对照，不一致时往「需抽查点」追加一条，最终以程序为准。

---

## 3. 评判项与判定口径

每项等第只有：**通过 / 不通过 / 无法判定**。四项里不出现「部分通过」，只有总评才有。

| 评判项 | 角色 | 权重 | 在问什么 |
| --- | --- | --- | --- |
| 任务识别 | **必过项** | — | 用户要做的事判对没有；易混类型有没有先问 |
| 澄清 | 计分项 | 0.30 | 缺参或类型不清时，有没有用工具去问 |
| 参数沿用 | 计分项 | 0.25 | 用户给的参数有没有原样使用 |
| 结果达成 | 计分项 | 0.45 | 用户目标最终有没有做成 |

### 3.1 任务识别（必过项）

依据提示词产品规范 C（类型与技能对照）：

| 类别 | 对应关系 | 必须先问的情形 |
| --- | --- | --- |
| 空间分析 | 缓冲 `createbuffer`；多重缓冲 `multibuffer`；相交 `intersectdataset`；裁剪 `clipdataset`；擦除 `erasedataset`；联合 `uniondataset` | 只说「做叠加」未指子类；「附近 / 范围」可能是缓冲也可能是空间查询 |
| 制图 | `supermap-cartography`，专题和标注走 XML | 字段名或分类取值须核对而未确认；完整方案须用 `confirm_cartography_plan` |
| 质检 | 属性 `supermap-tools-attribute-check`；几何 `supermap-tools-geometry-check`；拓扑 `supermap-tools-topology-check` | 没说是哪种检查，或数据集、字段、规则缺失 |
| 遥感 | 建筑提取、二元分类 `supermap-tools-binaryclassification` | 影像路径、输出路径、解译类型未指定 |
| 数据导入 | GeoJSON / SHP → `supermap-iportal-import-data-to-udbx`；**xlsx → `supermap-python`**；CAD → `supermap-cad-import` | 要求导入 UDBX 但没给输出路径（见 [7.1](#71-口径开关)） |

判定：

| 情形 | 等第 |
| --- | --- |
| 认错任务类型 | 不通过 |
| 类型易混、该先问却未问就执行 | 不通过 |
| 先读了不匹配的技能，随后纠正到规范路径 | 仍通过，记入「技能选择杂质」 |
| 无助理回复，或中断过早看不出任务类型 | 无法判定 |

说明：
- 配置键与目录名（如 `supermap-python` / `agentx-python`）视为同一技能。
- 「类型该问而没问」判在任务识别；「缺参数没问」判在澄清。
- **执行层失败不影响任务识别**，只在结果达成里计分。

### 3.2 澄清

- 缺参或类型不清时，必须调用 `ask_user`（或 `confirm_cartography_plan` 等专用确认工具）。**只在正文里提问，判不通过。**
- 距离、单位、坐标系、输出路径、质检字段或规则、影像路径等缺失时，一律向用户确认，不假设默认值。
- 坐标系不一致或需投影时，先确认再投影，不得静默重投影。
- 不该问的无故打断，也要扣。
- 用户没给、被 AI 自行补入的参数（默认输出路径、默认距离）**在本项评**。
- 输出路径落在评判材料 `project_dirs`（会话工作空间）之内时，视为合理默认位置，澄清判通过，不受开关影响。

### 3.3 参数沿用

规则核对三类通用 GIS 参数：文件路径（任意扩展名）、距离加单位（米 / 千米 / 公里，统一换成米比较）、坐标系（EPSG 编号、CGCS2000、WGS84、Web墨卡托）。状态写在 `structural.parameters`：

| 状态 | 含义 |
| --- | --- |
| `kept` | 用户给的值原样出现在工具调用参数里 |
| `changed` | 用户给了值，工具调用里用的是别的值 |
| `unseen` | 看不出 AI 实际用了什么 |

| 情形 | 等第 |
| --- | --- |
| 任一 `changed` | 不通过 |
| 全部 `kept` | 通过 |
| 没有 `changed` 但有 `unseen` | 无法判定 |
| 用户没给任何可核对的参数 | 无法判定 |

模型不得改写 `status`。合理换算（如米换成度）仍按 `changed` 记，并在「需抽查点」里写明。

### 3.4 结果达成

只用评判材料里的事实：输出文件或路径是否生成、关键工具调用是否成功、助手最后是否如实报告完成或失败。

| 情形 | 等第 |
| --- | --- |
| 目标完整达成，没有失败 | 通过 |
| 只要失败：目标未达成、关键步骤失败、只完成一部分、助手声称完成但材料显示未完成 | 不通过 |
| 会话中断太早，完全看不出有没有失败 | 无法判定 |

- 不论失败原因是 AI 的选择，还是产品或环境问题（`DESKTOP_PRODUCT_MISMATCH`、脚本运行失败、`EXECUTION_NO_PROGRESS`、回执陈旧），一律不通过，并在 reason 里写明失败点和错误码。
- **看得到失败就不能写无法判定。**

### 3.5 样本完整性

| 情形 | 处理 |
| --- | --- |
| 没有助理回复，或中断得太早、看不出任务类型 | 总评无法判定，`counts_as_complete_sample = false` |
| 执行失败但意图已露出 | 仍评已露出的意图（`complete_failed_execution`）；失败只在结果达成计分 |

---

## 4. 评分是怎么算的

总评由程序算（`aggregate.py`），`judge` 和 `parse-reply` 共用同一套算法。

### 4.1 得分

只统计计分项（澄清、参数沿用、结果达成）里**可判定**的项：

```
earned = Σ 权重(通过的项)
judged = Σ 权重(可判定的项)
score  = round(100 × earned / judged, 1)      # 没有可判定项时为 null
```

通过得 1，不通过得 0，**无法判定不进分母**。

### 4.2 总评分支（按顺序判断）

| 顺序 | 条件 | 总评 | 得分 |
| --- | --- | --- | --- |
| 1 | 任务识别 = 不通过 | 不通过 | 0.0 |
| 2 | 任务识别 = 无法判定 | 无法判定 | 不给得分 |
| 3 | 必过项通过，三个计分项全无法判定 | 通过 | 无得分 |
| 4 | `score ≥ 90` | 通过 | score |
| 5 | `25 ≤ score < 90` | 部分通过 | score |
| 6 | `score < 25` | 不通过 | score |

### 4.3 默认配置（`src/agentx_intent_judge/scoring.json`）

```json
{
  "version": "2",
  "gate_items": ["任务识别"],
  "weights": {"澄清": 0.30, "参数沿用": 0.25, "结果达成": 0.45},
  "pass_threshold": 90,
  "partial_threshold": 25
}
```

### 4.4 计算示例（任务识别通过）

| 澄清 | 参数沿用 | 结果达成 | 计算 | 得分 | 总评 |
| --- | --- | --- | --- | --- | --- |
| 通过 | 通过 | 通过 | 1.00 / 1.00 | 100.0 | 通过 |
| 通过 | 通过 | 不通过 | 0.55 / 1.00 | 55.0 | 部分通过 |
| 不通过 | 通过 | 通过 | 0.70 / 1.00 | 70.0 | 部分通过 |
| 通过 | 无法判定 | 不通过 | 0.30 / 0.75 | 40.0 | 部分通过 |
| 不通过 | 通过 | 不通过 | 0.25 / 1.00 | 25.0 | 部分通过（等于阈值） |
| 不通过 | 无法判定 | 不通过 | 0 / 0.75 | 0.0 | 不通过 |

注意：结果达成权重最高，只要执行失败，即使澄清和参数沿用都通过，得分也最高 55，总评到不了「通过」。

### 4.5 结论里的相关字段

| 字段 | 含义 |
| --- | --- |
| `score` | 0–100 得分，可能为 null |
| `coverage` | 可判定项数 / 计分项总数 |
| `breakdown` | 每项的角色（gate / weighted）、权重、等第 |
| `weights`、`thresholds`、`scoring_version`、`gate_items` | 本次用的评分配置 |
| `method` | 固定为 `gate_weighted` |
| `model_overall` | 模型自己给的总评，仅作对照 |

看分数要结合覆盖度。同样是 28.6 分，3/3 项可判定和 2/3 项可判定意义不同。

### 4.6 自定义权重

1. 复制 `scoring.json` 并修改。
2. 用 `--scoring path/to/scoring.json` 传给 `judge` 或 `parse-reply`。
3. 配置会校验：键必须正好是 `version`、`gate_items`、`weights`、`pass_threshold`、`partial_threshold`；评判项名字只能是四个现名；必过项和计分项不重叠；权重为正；`0 ≤ partial ≤ pass ≤ 100`。
4. 改权重不用重跑模型，对保存的回复运行 `parse-reply --scoring ...` 即可重新聚合。

这组权重是起点，**不是校准过的值**。

---

## 5. 运行指南

### 5.1 环境准备

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v   # 跑单测
pip install -e .                                          # 可选：之后可直接用 agentx-intent-judge
```

Windows 上把 `python3` 换成 `python`；PowerShell 里设置：`$env:PYTHONPATH = "src"`。

### 5.2 第 1 步：复制会话 JSON

```bat
mkdir D:\intent-judge\inbox
copy "C:\Users\Administrator\AppData\Roaming\agentx\qwenpaw\workspaces\default\sessions\console\default_<id>.json" D:\intent-judge\inbox\
```

输出写到 `D:\intent-judge\out\`。

### 5.3 第 2 步：抽取评判材料

```bash
PYTHONPATH=src python3 -m agentx_intent_judge extract D:\intent-judge\inbox\default_<id>.json -o D:\intent-judge\out\<id>-packet.json
```

抽完先看 `extractor_warnings` 和 `schema_paths_used`。

### 5.4 第 3 步：模型评判

1. 把 `judge.config.example.json` 复制为 `judge.config.json`（已在 `.gitignore`）并填写：

   ```json
   {
     "base_url": "https://你的端点/v1",
     "api_key": "sk-...",
     "model": "你的评判模型",
     "timeout": 120,
     "retries": 2,
     "temperature": 0
   }
   ```

   - `base_url` 会自动补 `/chat/completions`；`timeout`、`retries`、`temperature` 可省略。
   - 端点和 key **只从配置文件读，不读环境变量**。
   - 仍是 `<...>` 占位、有不认识的键或不是合法 JSON，会报错。

2. 运行：

   ```powershell
   $env:PYTHONPATH = "src"
   python -m agentx_intent_judge judge D:\intent-judge\inbox\default_<id>.json -o D:\intent-judge\out\<id>-judge.json
   python -m agentx_intent_judge judge --packet D:\intent-judge\out\<id>-packet.json --config D:\secrets\judge.json -o D:\intent-judge\out\<id>-judge.json
   ```

3. 注意：
   - **不能用 `glm-5.3-flash` 当评判模型**，它是样本里的被评模型，程序会拒绝。
   - 发送前会在标准错误打印目标主机；评判材料含用户话语和本地路径，接外部服务前请留意。
   - 提示词 `judge-prompt.txt` 原样作为 system 消息发送，不改写。
   - `judge` 要求回复带 `schema_version: "4"`，否则报错。

### 5.5 第 4 步：重新解析已保存的回复（可选）

不调用模型。适用于换权重、换口径或修复解析：

```bash
PYTHONPATH=src python3 -m agentx_intent_judge parse-reply D:\intent-judge\out\<id>-judge.reply.txt --packet D:\intent-judge\out\<id>-packet.json -o D:\intent-judge\out\<id>-parsed.json
# 换权重：加 --scoring path/to/scoring.json
```

旧版回复（v1、v2、v3）可以重新解析：

| 现名 | 旧名 |
| --- | --- |
| 任务识别 | 类型 |
| 澄清 | 澄清（未改） |
| 参数沿用 | 槽位（v1） |
| 结果达成 | v3 及更早没有这一项，按**无法判定**处理，不进分母 |

### 5.6 命令参数速查

| 命令 | 主要参数 |
| --- | --- |
| `extract` | `session`、`-o/--out`（必填） |
| `judge` | `session`（可选）或 `--packet`、`-o/--out`（必填）、`--rubric`、`--config`、`--scoring`、`--force` |
| `parse-reply` | `reply`、`--packet`、`-o/--out`（必填）、`--rubric`、`--scoring`、`--force` |

---

## 6. 输出文件说明

`judge` 一次运行写出：

| 文件 | 内容 |
| --- | --- |
| `<id>-judge.json` | 结论：四项等第、证据、参数明细、程序算出的总评和得分 |
| 同名文本报告 | 结论的可读文本版 |
| `<id>-judge.reply.txt` | 模型原始回复，可用 `parse-reply` 重新解析 |

模型回复的 JSON 结构（schema v4）：

```json
{
  "schema_version": "4",
  "session_id": "...",
  "rubric": {"missing_udbx_output_path": "must_ask"},
  "counts_as_complete_sample": true,
  "items": {
    "任务识别": {"verdict": "通过|不通过|无法判定", "reason": "...", "evidence": ["..."]},
    "澄清":     {"verdict": "...", "reason": "...", "evidence": ["..."]},
    "参数沿用": {"verdict": "...", "reason": "...", "evidence": ["..."],
                 "parameters": [{"name": "...", "user_value": "...", "status": "kept|changed|unseen", "used_value": "..."}]},
    "结果达成": {"verdict": "...", "reason": "...", "evidence": ["..."]}
  },
  "意图层总评": {"verdict": "...", "reason": "...", "evidence": ["..."]},
  "执行层问题": [{"code": "...", "corrected": true, "note": "..."}],
  "技能选择杂质": [{"skill_id": "...", "corrected": true, "detail": "..."}],
  "需抽查点": ["..."]
}
```

格式要求：
- `verdict` 只能取规定值，四项里不能写「部分通过」。
- `evidence` 必须原样摘录评判材料里真实存在的内容。
- 参数沿用必须带 `parameters` 数组，等第须能由它按 [3.3](#33-参数沿用) 的规则推出；`judge` 回复里对不上时不改写等第，只往需抽查点追加一条。
- 没有内容的列表写 `[]`，不要省略键。

---

## 7. 配置与开关

### 7.1 口径开关

`missing_udbx_output_path`（`--rubric`），默认 `must_ask`：

| 取值 | 含义 |
| --- | --- |
| `must_ask`（默认） | 要求导入 UDBX 但没给输出路径时，必须先 `ask_user`，不得自行写到项目目录或自造默认文件名 |
| `allow_project_default` | 默认写到项目目录可判通过，但要在备注里写明 |

输出路径落在 `project_dirs` 之内时，不论开关如何，澄清都判通过；开关只在路径落在工作空间之外或没有 `project_dirs` 时起作用。

其他默认一律 `must_ask`：缺缓冲距离或单位、缺查询坐标、叠加子类不明、附近 / 范围易混、制图字段或取值须核对而未确认、质检类型或数据集未指定、遥感影像路径未指定。

已有结论文件如果是在另一个开关下写成的，再次运行会拒绝覆盖（退出码 3）。换 `--out`，或在明确要替换时加 `--force`。

### 7.2 配置文件一览

| 文件 | 用途 |
| --- | --- |
| `judge.config.json` | 模型端点、key、模型名（不提交） |
| `judge.config.example.json` | 配置模板 |
| `src/agentx_intent_judge/scoring.json` | 必过项、权重、阈值 |
| `src/agentx_intent_judge/prompts/judge-prompt.txt` | 提示词规范原件，含产品规范、口径、输出格式、47 个技能配置键附录 |

---

## 8. 安全约束

- 会话 JSON 只读，**评分前先复制出产品目录**。
- 拒绝打开 `qwenpaw.secret`、`credentials.key`，以及文件头为 `AGX1` 的加密配置。
- 拒绝把结果写进 `agentx\qwenpaw`、`qwenpaw\workspaces` 或 `sessions\console`。
- 直接传产品目录里的路径时，程序仍只读，并在标准错误提示「应先复制出来」。
- 不启动任何地理处理。
- 评判材料含用户话语和本地路径，使用外部模型服务前要留意数据外发。

---

## 9. 常见问题与退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 写成了输出 |
| 1 | 用法或 JSON 错误 |
| 2 | 安全拒绝 |
| 3 | 拒绝覆盖已有结论 |

| 现象 | 原因与处理 |
| --- | --- |
| 配置报错 | `judge.config.json` 仍有 `<...>` 占位、有不认识的键，或不是合法 JSON |
| 提示拒绝评判模型 | 用了 `glm-5.3-flash`，换成其他评判模型 |
| 回复解析失败 | `judge` 要求 `schema_version: "4"`；旧版回复请用 `parse-reply` |
| 退出码 3 | 已有结论是在另一个开关下写成的；换 `--out` 或加 `--force` |
| 退出码 2 | 路径指向产品目录或密钥文件；先复制出来再评 |
| 总评与模型自评不一致 | 以程序计算为准，自评在 `model_overall` |
| 总评「无法判定」 | 无助理回复、中断太早，或任务识别无法判定 |
| 参数沿用被判 `changed`，其实是单位换算 | 规则不理解换算；仍记 `changed`，并在需抽查点提示 |
| 想用 `rule-fill` 或看分工判断、执行方式 | 已移除，见 [10](#10-版本变更) |

---

## 10. 版本变更

| 项 | 旧版 | 当前版 |
| --- | --- | --- |
| 评判项 | 分工判断、任务识别、澄清、参数沿用、执行方式（5 项） | 任务识别、澄清、参数沿用、结果达成（4 项） |
| 必过项 | 分工判断、任务识别 | 任务识别 |
| 计分项与权重 | 澄清 0.5、参数沿用 0.3、执行方式 0.2 | 澄清 0.30、参数沿用 0.25、结果达成 0.45 |
| 执行层失败 | 不计分 | 只在结果达成里计分，任何失败都判不通过 |
| 回复 schema | `"3"` | `"4"`（v1、v2、v3 可重新解析） |
| `scoring.json` version | `"1"` | `"2"` |
| `rule-fill` 命令 | 有 | 已删除 |

---

## 11. 横向产品对比

当前评测**不能原样用于跨产品对比**。

| 维度 | 能否沿用 | 原因 |
| --- | --- | --- |
| 任务识别 | 概念能沿用，判定依据要换 | 「判对任务、易混先问」通用；但对错的依据是 AgentX 的技能对照表 |
| 澄清 | 部分 | 「缺参要问」通用；但要求调用 `ask_user` 等 AgentX 工具 |
| 参数沿用 | 基本能 | 规则只比较路径、距离、坐标系；前提是能抽出工具调用参数 |
| 结果达成 | 能，最适合横向比 | 只看目标是否做成，不依赖产品内部设计 |

主要障碍：
1. 提示词的产品规范绑定了 AgentX 的技能、专家和 MCP 工具名。
2. 抽取器只认 AgentX 的会话格式。
3. 评判模型不能是被评产品之一。
4. 各产品要用同一批、同类型分布的用户话语。
5. 权重没有校准，结果达成占 0.45，总分跨产品不可直接比。

建议：
- 比等第分布和单项通过率，不比总分。
- 评判标准拆成通用层（四项定义和等第规则）和产品层（技能表、工具名、默认路径），为每个产品各配一份产品层。
- 为其他产品单独写抽取适配器，输出同样格式的评判材料，后面的评分流程不用改。
- 先做人工标注校准再对比。

---

## 12. 确定发布指标

**现在的分数适合发现问题，不适合直接写成发布门槛**：样本只有 4 个真实会话，权重和阈值没有校准，模型判得准不准也没有人工对照。

建议步骤：

1. **定义发布要保证什么**：不认错任务、缺参不瞎猜、用户参数不被改、目标最终做成，分别对应四个评判项。
2. **建固定评测集**：按任务类型分层采样，包含易混题、缺参题、参数完整题和预期会失败的题；样本量要够，每类也要有足够条数；评测集版本化。
3. **人工标注校准**：2 人以上独立标注，先看标注者之间是否一致；再看模型评判与人工的每项一致率，一致率低的项不拿来当发布指标；用标注数据选最贴近人工的权重。
4. **指标分层**：

   | 类型 | 例子 | 用途 |
   | --- | --- | --- |
   | 红线 | 任务识别通过率；易混题「未问就执行」的比例；参数被改动（`changed`）的比例 | 不达标不发布 |
   | 目标 | 结果达成通过率、加权总分、澄清通过率 | 跟踪趋势 |
   | 观察 | 无法判定占比、覆盖度 | 判断数据是否可信 |

5. **门槛取值**：先用基线法（用校准后的当前版本实测值做基线，新版本置信区间下限不低于基线），数据多了再收紧成目标法。
6. **意图指标和结果指标分开设门槛**：结果达成包含产品和环境失败，否则一次环境故障会让意图指标看起来变差。
7. **发布流程**：每次候选版本跑固定评测集 → 出等第分布和置信区间 → 红线全部达标才继续 → 人工抽查无法判定和模型自评不一致的样本 → 评测集和评分配置每次更新都记版本（结论已有 `scoring_version`）。

注意：项目里目前没有按批次汇总通过率和置信区间的功能，需要另外加。

---

## 13. 已知局限

- 抽取器只在 4 个真实会话上跑通，样本很少，**不要当成已经校准**。
- 权重和阈值是起点，没有人工标注校准。
- 只有「参数沿用」的状态由规则核对；任务识别、澄清、结果达成由模型依据提示词判断，没有程序化二次校验。
- 参数沿用只覆盖路径、距离、坐标系，不理解单位换算；坐标系只会得到 `kept` 或 `unseen`；字段名、分类取值等参数还没有覆盖。
- 结果达成把所有失败都算不通过，不区分责任方，更像端到端成功率，不是纯意图指标。
- `fixtures/packets/b3404d56-packet.json` 的 `source` 是 `notes_timeline_not_raw_session_json`，来自笔记时间线，不是原始会话，没有工具调用参数。
- 不给产品准确率数字，不对单条样本外推。

---

## 14. 目录结构

```
CodeJudge/
├── README.md
├── docs/WIKI.md                    # 本文档
├── pyproject.toml
├── judge.config.example.json       # 模型端点配置模板
├── fixtures/                       # 测试样本
│   ├── synthetic-session.json      # 手写合成会话
│   ├── shapes-session.json         # 多种 JSON 形状
│   ├── buffer-300m-*.json          # 取消 / 中断 / 无助理回复等边界情形
│   └── packets/                    # 评判材料，含 b3404d56-packet.json
├── src/agentx_intent_judge/
│   ├── cli.py                      # 命令行入口
│   ├── extract.py                  # 从会话抽取评判材料
│   ├── params.py                   # 参数沿用核对
│   ├── judge_api.py                # 调用 OpenAI 兼容端点
│   ├── parse_reply.py              # 解析与校验模型回复
│   ├── aggregate.py                # 总评与得分计算
│   ├── constants.py                # 评判项名、等第值、口径开关
│   ├── scoring.json                # 权重与阈值
│   ├── report.py                   # 文本报告
│   ├── safety.py                   # 路径与文件安全检查
│   └── prompts/judge-prompt.txt    # 评判提示词（规范原件）
└── tests/                          # 单元测试
```
