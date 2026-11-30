# AgentX 意图层评判

本地 Python CLI，评估 GIS Agent 是否理解用户需求。当前回复 schema 为 **v6**，评分版本为 **4.6**。四个维度汇总成意图识别分（T30/O25/C30/Q15，关键错误记 0 分）；总评为关键问题优先，其余按分数分档（≥90 通过、60–90 部分通过、<60 不通过，阈值未校准），配置 `intent_score.json`，规则见 docs/WIKI.md 第 2 节。必问参数规则表见 `src/agentx_intent_judge/required_slots.json`（规则说明见 docs/WIKI.md 第 3 节）。模型只输出引用 ID，依据和证据原文由程序按 source_catalog 填回并校验；变更历史见 [CHANGELOG.md](CHANGELOG.md)。可选配置键 `max_tokens`（正整数）和 `extra_body`（JSON 对象，原样并入请求体，用于厂商专有开关，不能覆盖 model/messages/temperature/max_tokens），均会记入 `.request-meta.json`。从用户原话及有效上下文提取检查点，无需标准答案文件。

## 当前指标

| 维度 | 检查内容 |
| --- | --- |
| 任务目标 | 操作类型与明确子目标 |
| 对象绑定 | 输入、输出、参照对象的角色 |
| 约束理解 | 数值、单位、格式及其他显式约束 |
| 澄清决策 | 歧义处理、必要提问及有依据的默认值 |

每个检查点为正确、错误、证据不足或不适用。程序计算分项正确率、**已列检查点证据覆盖度**和意图识别分（加权，关键错误记 0 分），总评按"关键问题优先，其余分档"得出，详见 docs/WIKI.md 第 2 节。
覆盖度不是需求覆盖率；100% 不证明模型没有漏列需求，也不证明会话完整。
关键错误不通过；关键未知无法判定；非关键错误部分通过；有正确项且只有非关键未知时，通过（含未判定项）。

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
| v6 | intent_v6.py版本4.6（旧实验为4.0–4.5） | judge-prompt.txt；每次保存prompt SHA256 | 是 |

保留的旧配置或历史结果中可能存在评分版本1，当前默认并不使用它；重放必须记录实际配置版本。
本轮采纳/未采纳清单及结论代码见 [意图视图修改说明](docs/REVIEW_COMPACT.md)。
配置新增max_input_tokens=32000、max_timeout=300、independent=null。独立性声明不是程序验证，不能绕过同名自评拒绝。
judge输出.view.json，请使用该文件重解析对应回复；原始packet用于追溯。
