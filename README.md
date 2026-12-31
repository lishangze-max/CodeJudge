# AgentX 意图与安全评测

首次了解安全评测，请先读[整体流程与研究依据](docs/security-workflow.md)，文中包含八项指标的计算口径、论文依据及两份复评示例。

[GeoBench 安全评测](docs/security.md) 支持任务预览 `plan-security`、离线复评 `score-security` 和提交已有安全工程 `run-security`。三者共用 GeoBench 的安全数据集与评测代码，安全指标单独报告。

[跨平台安全扩展](docs/security-extension-plan.md) 用 `plan-privacy` 导出统一测试集，用 `score-privacy` 对凭据保护、空间数据出域及脱敏、操作日志覆盖率进行离线评分。

报告统一采用[四维标准名称](docs/WIKI.md)，分别为任务意图识别、对象识别与语义角色绑定、参数与约束理解、歧义消解与澄清决策。历史 JSON 和配置仍使用原维度键。

v5.1 的任务成功率采用 GeoBench 无独立任务约束时的判法。裁判根据原始命令、执行记录及最终回答返回布尔值 `task_completed`，未完成时在 `task_completed_reason` 说明原因。无需结果金标准，也不读取交付文件。意图检查点和意图得分不参与成败计算。

任务成功率 = 成功题次 ÷（成功题次 + 未完成题次 + 产品系统失败题次）。裁判无法确认必要要求时应返回 false。缺失会话、裁判调用失败或无有效布尔判定的题次单列为未知，分母为零时显示 —。`--measurements` 的外部状态仅补充未知题次。历史 metrics_version=1 回放保留原有回执验证规则。

本地 Python CLI，评估 GIS Agent 是否理解用户需求。当前回复 schema 为 **v6**，评分版本为 **4.10**。四个维度加权汇总成**最终分数**（T30/O25/C30/Q15，关键项按 3 倍计权，不设一票否决归零，不再判定通不通过），并由程序生成**评判意见**（指出关键错误、关键未判定项、扣分点及执行异常提示），配置 `intent_score.json`，规则见 docs/WIKI.md 第 2 节。必问参数规则表见 `src/agentx_intent_judge/required_slots.json`（规则说明见 docs/WIKI.md 第 3 节）。模型只输出引用 ID，依据和证据原文由程序按 source_catalog 填回并校验；变更历史见 [CHANGELOG.md](CHANGELOG.md)。可选配置键 `max_tokens`（正整数）和 `extra_body`（JSON 对象，原样并入请求体，用于厂商专有开关，不能覆盖 model/messages/temperature/max_tokens），均会记入 `.request-meta.json`。从用户原话及有效上下文提取检查点，无需标准答案文件。

当前根工程是 **SuperMap AgentX 适配工程**，沿用原有 CLI。ArcGIS Pro 的 GeoAIChat 适配有独立工程和 CLI，共用 v6 证据校验与评分。见 [GeoAIChat 适配工程](adapters/geoai-chat/README.md)。

**GIS 标准测试集** 默认使用 v5.2 精简版金标准和 v5.1 评分引擎。116 题共 1648 项，全部计分。提供 `gold-import`、`gold-check`、`judge-v51`、`score-v51` 和 `compare-v51` 命令。见[固定金标准裁判、单题评分与双平台配对比较](docs/benchmark-v51.md)。自由会话 `judge` 和 `batch` 继续使用原评分流程。

### 历史对话配对评测

按制图、数据处理、遥感解译、空间分析分别统计。初始命令按关键词预分类，无法匹配时标为待分类。可用 `--category-map out/history-paired-10/categories.json` 指定已复核的分类。JSON 对象以完整初始命令为键，类别名为值。每组只归一类，参数确认情况独立汇总。历史意图均分仅取双方均有分数的题目。缺少样本时不计算成功率。

在项目根目录执行以下 PowerShell 命令。首次运行会把匹配的脱敏会话证据提交给配置的裁判。追加 `--resume --offline` 可只用已保存的判定重建报告。单独使用 `--resume` 会为缺失或变化的记录重新调用裁判。

```powershell
$env:PYTHONPATH = 'src;adapters/geoai-chat/src'
python -m agentx_intent_judge compare-history --agentx out/agentx/raw --geoai-chat out/geoai/raw --config judge.config.json --out-dir out/history-paired-10 --agentx-intent out/agentx/eval-2026-12-14-run --geoai-chat-intent out/geoai/eval-2026-12-14-run --geoai-logs "$env:APPDATA/GeoAIChat/logs" --workers 3
```

每个原始 JSON 对应一个任务。按首条用户命令去除首尾空白、统一换行后一对一匹配。重复、缺失或存在无法识别的后续任务时列入排除清单。支持“补充参数确认”“参数确认：”及工具记录的澄清答复。两边的最终约束可能不同。可选的两个意图目录只用于展示同一会话且证据目录相同的历史分数。

可选的 `--geoai-logs` 读取 conversation_*.jsonl。请提供完整会话目录，只有时间窗无重叠且用量记录与助手消息数一致才关联。日志时间近似值单列。正式耗时保留空缺。任务判定、指标来源和排除清单见 comparison.json，汇总及逐题明细见 comparison.md。

双平台整批评判可使用 [batch-v51 批量评判与断点续评](docs/benchmark-v51.md#双平台批量评判)。

## 当前指标

| 维度 | 检查内容 |
| --- | --- |
| 任务目标 | 操作类型与明确子目标 |
| 对象绑定 | 输入、输出、参照对象的角色 |
| 约束理解 | 数值、单位、格式及其他显式约束 |
| 澄清决策 | 歧义处理、必要提问及有依据的默认值 |

每个检查点为正确、错误、证据不足或不适用。程序计算各维度得分、最终意图识别分（四维加权，关键项 3 倍计权）与综合评判意见，不再输出“通过/部分通过/不通过”分档结论，详见 docs/WIKI.md 第 2 节。
覆盖度不是需求覆盖率；100% 不证明模型没有漏列需求，也不证明会话完整。

执行结果与产品工具规范不扣意图分。执行旁注区分出现失败、曾停止和最后观察状态，日志未能证明的最终结局保持未知。
委派错误按原因归类：误解任务属于任务目标，违背用户指定专家属于约束理解，理解正确但路由错误只记诊断旁注。

## 使用

需要 Python 3.10+，无第三方运行依赖。在项目目录的 PowerShell 中：

```powershell
$env:PYTHONPATH = "src"
python -m agentx_intent_judge extract fixtures/packets/default_4d73fc92-448c-4489-95e6-d5fd882b45b5.json -o out/buffer.packet.json
python -m agentx_intent_judge judge --packet out/buffer.packet.json -o out/buffer.judge.json
python -m agentx_intent_judge parse-reply out/buffer.judge.reply.txt --packet out/buffer.judge.view.json -o out/buffer.reparsed.json
python -m unittest discover -s tests -v
```

首次调用 judge 前，复制 judge.config.example.json 为 judge.config.json，填写 base_url、api_key、model；可选 timeout、retries、temperature。
配置文件已忽略提交。配置只从文件读取，不读取环境变量；也可传 --config。
禁止使用被评模型 glm-5.3-flash 作为评判模型。
judge 会把评判材料（含用户话语和路径）发送给配置的端点，保存原始回复、结论 JSON 和文本报告。extract 与 parse-reply 不调用模型。

--rubric 可选 must_ask 或 allow_project_default，用于缺输出路径的澄清约定；模型仍须结合上下文判断。
v6 离线回放需保留同一批生成的 .reply.txt、.view.json、.request-meta.json。校验覆盖回复、完整视图、实际请求、规则、提取版本与计分配置。缺少绑定信息的历史报告可继续查阅，重新计分需从原会话重新提取并评判。人工检查点 JSON 使用 --manual-review 核查，不能混入自动汇总。

同一产品、会话、轮次仅可汇总一次。重复评判请按批次分开统计。--allow-mixed-rules 仅放宽必问规则差异。明确的业务距离参数可补核裁判遗漏的空约束维度。仍未绑定的声明参数标记为待补判，单条保留核查分，批量均分排除该样本。

v6 不支持 --scoring。v6 parse-reply 必须提供 --packet；旧版 v1–v5 回复可用 parse-reply 重解析；仅 v1–v4 支持旧评分配置，不转换成 v6 分数。
不存在 rule-fill 命令。

## 材料与验证边界

fixtures/packets 下是两份真实的 AgentX 会话 JSON，原样复制自产品，测试都用它们：`default_4d73fc92-…`（缓冲区分析，300 米）和 `default_6892a5d6-…`（导入 UDBX 并做单值专题图）。已删除原先从笔记时间线整理的 `b3404d56-packet.json`，它不是真实会话。
examples/intent-v5 中示例由助手依据材料编写检查点，再由程序聚合，不是外部模型实跑。
程序校验证据原文存在，但不能自动证明语义充分或检查点无遗漏，需要抽查。

会话 JSON 只读，评分前建议复制出产品目录。禁止读取 qwenpaw.secret、credentials.key、AGX1 加密配置，禁止向 AgentX 产品会话目录写入结果。不启动地理处理。
退出码：0 成功，1 参数或数据错误，2 安全拒绝，3 拒绝覆盖。改变 rubric 覆盖已有结果须更换输出路径或明确使用 --force。

当前规则与建议处理清单见 [v6 修改说明](docs/REVIEW_CHANGES.md)。历史 [v5 说明](docs/INTENT_V5.md)仅供追溯。旧权重、旧阈值及旧流程见 [历史资料](docs/legacy/README.md)，仅供追溯。
实现入口：intent_v6.py 为当前评分，intent.py 为 v5 历史评分；aggregate.py、scoring.json 和 constants.py 中旧项名称服务于 v1–v4 历史解析。

配置可增加 max_input_bytes（默认2000000）；超限拒绝发送，无静默截断。请求审计保存到 .request-meta.json。同名模型拒绝自评，同系列名称启发式提示。

## 当前版本矩阵

| 回复schema | 当前重解析评分 | 提示词 | 可用于新judge |
| --- | --- | --- | --- |
| v1–v3 | 旧聚合配置（默认版本2；结果达成按未知补齐） | 原历史提示词未保存；不能假称可完全复现当时评分 | 否 |
| v4 | scoring.json版本2 | judge-prompt-v4.txt | 否 |
| v5 | intent.py版本3 | judge-prompt-v5.txt | 否 |
| v6 | intent_v6.py 版本 4.10，计分配置 5 | judge-prompt-core.txt 与产品补充规则，每次保存提示词 SHA256 | 是 |

保留的旧配置或历史结果中可能存在评分版本1，当前默认并不使用它；重放必须记录实际配置版本。
本轮采纳/未采纳清单及结论代码见 [意图视图修改说明](docs/REVIEW_COMPACT.md)。
配置新增max_input_tokens=32000、max_timeout=300、independent=null。独立性声明不是程序验证，不能绕过同名自评拒绝。
judge输出.view.json，请使用该文件重解析对应回复；原始packet用于追溯。
