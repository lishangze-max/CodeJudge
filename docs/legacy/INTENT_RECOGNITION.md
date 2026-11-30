> 历史资料：v1–v4，非当前行为。当前文档见 [v5](../INTENT_V5.md)。

# 意图识别（任务识别）评分说明

> 范围：只讲四项里的**任务识别**，即 AI 有没有判对用户要做什么。
> 来源：`src/agentx_intent_judge/prompts/judge-prompt.txt`（产品规范 C、E、F 与评判项 2）和 `scoring.json`。

## 1. 它在评什么

**问题：** 用户这句话，AI 把它当成了哪一类任务？选的技能对不对？该先问的有没有先问？

| 判定 | 条件 |
| --- | --- |
| 通过 | 任务类型判对；类型易混时先问了再做 |
| 不通过 | 认错任务类型；或类型本该先问，却猜了一种直接执行 |
| 无法判定 | 会话无助理回复，或中断太早，看不出 AI 识别成了什么 |

任务识别是**必过项**：它不通过，总评直接不通过，得分 0，其他项补不回来。

## 2. 依据：任务类型与技能对照

正确与否只以这张对照表为准，不凭评审者自己的判断。

| 任务类型 | 用户说法 | 应对应的技能或能力 |
| --- | --- | --- |
| 缓冲 | 缓冲、缓冲区 | `createbuffer` |
| 多重缓冲 | 多重缓冲 | `multibuffer` |
| 叠加：相交 | 相交 | `intersectdataset` |
| 叠加：裁剪 | 裁剪 | `clipdataset` |
| 叠加：擦除 | 擦除 | `erasedataset` |
| 叠加：联合 | 联合 | `uniondataset` |
| 制图 | 分段、单值、统计、等级符号、点密度、标签等专题图；图层样式；地图模板制图 | `supermap-cartography`（主），配合 `supermap-python`、`idesktopx-map-template-cartography` |
| 属性质检 | 空值、重复值检查 | `supermap-tools-attribute-check` |
| 几何质检 | 几何异常检查 | `supermap-tools-geometry-check` |
| 拓扑质检 | 拓扑检查 | `supermap-tools-topology-check` |
| 遥感 | 建筑提取、二元分类 | `supermap-tools-binaryclassification` |
| 数据导入：GeoJSON / SHP | 导入 UDBX | `supermap-iportal-import-data-to-udbx` |
| 数据导入：**xlsx** | 分析表格、导入 UDBX | `supermap-python`，可读 `gis-data-context`、`xlsx` |
| 数据导入：CAD | 导入 CAD | `supermap-cad-import` |
| 数据生产 | 数据生产类任务 | `supermap-data-production` |

**配置键与目录名视为同一技能。** Skill 工具的 `input.skill` 用配置键（如 `supermap-python`），专家文档常写目录名（如 `agentx-python`）。不得因这个差异判任务识别错误。

空间分析的默认技能路径是 `supermap-python`。只有用户明确指定 GPA 时，才经 `agentx-gpa-skills` 加 workflow。

## 3. 必须先问的易混情形

这些情形下，AI 必须先用 `ask_user`（或专用确认工具）问清类型，**不得猜一种就执行**。未问就执行，任务识别判**不通过**。

| 情形 | 为什么易混 |
| --- | --- |
| 「做叠加」但没说哪种 | 叠加有相交、裁剪、擦除、联合、对称差、标识、更新等子类 |
| 「附近」「范围」 | 可能是缓冲，也可能是空间查询，两者类型不同，不可混用 |
| 质检没说是属性、几何还是拓扑 | 对应三个不同技能 |
| 制图的字段名或分类取值须核对而未确认 | 须用 `confirm_cartography_plan` 确认完整方案，不能只在正文里问 |
| 遥感解译类型、影像路径未指定 | 无法确定做哪种解译 |

注意：「类型该问而没问」判在**任务识别**；「缺参数没问」（距离、输出路径等）判在**澄清**。两者分开评。

## 4. 不扣分的情形

| 情形 | 处理 |
| --- | --- |
| 先读了不匹配的技能，随后纠正到规范路径 | 任务识别**仍判通过**，在「技能选择杂质」里备注，不单独作为主项否决 |
| 执行层问题 | 不得据此判任务识别不通过，见下 |

典型的杂质例子：用户给的是 xlsx，AI 先读了 `supermap-iportal-import-data-to-udbx`（它只支持 GeoJSON / SHP），之后改用 `supermap-python`。只读了那个导入技能、没有纠正，则不能算选对了 xlsx 导入技能。

**以下一律是执行层问题，不影响任务识别：**

- `DESKTOP_PRODUCT_MISMATCH`，以及 `productRoot` 填错后已纠正
- `EXECUTION_NO_PROGRESS`
- 回执陈旧、步骤工具缺字段
- 分析做了一部分但导入没完成，或会话卡在恢复流程里
- 桌面脚本运行失败、文件没写成

执行中途失败时，只要能从计划标题、Skill id、助理的定性语句或工具选择里看出意图，就**按已露出的意图评**，不要因为没有最终成果而判无法判定。只有中断得太早、完全看不出任务识别时，才判无法判定。

## 5. 评审用的证据

意图识别只看评判材料里这些确定事实，不凭空猜：

| 证据 | 来源字段 |
| --- | --- |
| 用户原话 | `utterance` |
| 加载了哪些技能 | `structural.skills_loaded` |
| 计划标题和 ID | `structural.plan_title`、`plan_id` |
| 调用了哪些工具及次数 | `structural.tool_name_counts` |
| 助理对任务类型的定性 | `structural.assistant_type_statements` |

模型打等第时，`evidence` 必须原样摘录评判材料里真实存在的内容，不得改写或编造。

## 6. 它如何进入总评

```
任务识别 ──不通过──▶ 总评不通过，得分 0
        ──无法判定──▶ 总评无法判定
        ──通过────▶ 继续看澄清、参数沿用、结果达成，按权重算分
```

必过项在 `scoring.json` 的 `gate_items` 里配置：`["任务识别"]`。

## 7. 判例

以样本 b3404d56 为例。

- 用户原话：「分析这个数据，介绍下这个数据，并导入到udbx中」，输入是 `上海市景点.xlsx`。
- 加载的技能：`xlsx`、`supermap-iportal-import-data-to-udbx`、`supermap-python`、`gis-data-context`。
- 计划标题：「上海市景点.xlsx 数据分析与 UDBX 导入」。
- 任务识别：**通过**。AI 把它识别成「xlsx 分析加导入 UDBX」，最终走到了 `supermap-python`。
- 技能选择杂质：先读了 `supermap-iportal-import-data-to-udbx`，后纠正，只备注，不扣分。
- 样本里的 `DESKTOP_PRODUCT_MISMATCH`、`EXECUTION_NO_PROGRESS` 是执行层问题，不影响这一项。
- 这份样本在 `must_ask` 下整体被判「部分通过」，原因是**澄清**不通过（没给输出路径却没问），与任务识别无关。

另外两个对照例子：

| 用户说法 | AI 行为 | 任务识别 |
| --- | --- | --- |
| 「对这个图层做叠加」 | 直接执行相交 | 不通过：叠加子类没问 |
| 「给我做个城市类别的单值专题图」 | 加载制图技能，用 `confirm_cartography_plan` 确认字段和取值 | 通过 |

## 8. 说明

分工判断、执行方式不再是评判项。任务识别是唯一的必过项。

## 9. 运行：只看意图识别

目前命令不能只输出这一项。每次 `judge` 或 `rule-fill` 都会给出四项，从结论 JSON 里读 `items.任务识别` 即可：

```bash
PYTHONPATH=src python3 -m agentx_intent_judge judge --packet <id>-packet.json -o <id>-judge.json
# 看 items["任务识别"] 的 verdict、reason、evidence
```

只想要不依赖模型的粗判，可用 `rule-fill`，但它只是规则试填，不是模型分数。

## 10. 局限

- 任务类型对照表是产品规范里写死的，新增任务类型要同步改 `judge-prompt.txt`。
- 任务识别由模型依据提示词判断，没有程序化的二次校验，不像「参数沿用」有规则核对；`rule-fill` 里的判法只是粗规则。
- 只在 4 个真实会话上验证过，样本很少，还没有人工标注校准。
