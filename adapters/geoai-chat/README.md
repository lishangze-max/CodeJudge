# ArcGIS Pro GeoAIChat 意图评判

报告统一采用[四维标准名称](../../docs/WIKI.md)，分别为任务意图识别、对象识别与语义角色绑定、参数与约束理解、歧义消解与澄清决策。历史 JSON 和配置仍使用原维度键。

从已保存的会话 JSON 提取一轮真实用户对话，保留助手正文、工具调用和工具返回作为可回溯证据。此前的用户和助手正文作为上下文。插件截图提示、非文字附件和模型思考字段排除在评判视图之外。

本工程与根目录的 SuperMap AgentX 适配共用 v6 来源引用校验和 T30/O25/C30/Q15 评分。输出位置按 ArcGIS Pro 工程上下文判断。澄清可由明确向用户提出并等待答复的问题或确认工具证明。

在仓库根目录运行，也可用 `python -m pip install -e . -e ./adapters/geoai-chat` 安装。

```powershell
$env:PYTHONPATH = 'src;adapters/geoai-chat/src'
$session = Join-Path $env:APPDATA 'GeoAIChat/sessions/session-2026-12-02-002.json'
python -m geoai_chat_intent_judge extract $session --turn 1 -o out/geoai/session-002-turn-1.view.json   # 已存在时加 --force
python -m geoai_chat_intent_judge parse-reply review.json --manual-review --packet out/geoai/session-002-turn-1.view.json -o out/geoai/replay.json
python -m geoai_chat_intent_judge judge --packet out/geoai/session-002-turn-1.view.json --config judge.config.json -o out/geoai/judge.json
```

`--turn` 从 1 开始，对真实用户消息计数。`parse-reply` 回放时使用 judge 生成的 .reply.txt、.view.json 及同目录同前缀的 .request-meta.json。人工 JSON 需加 --manual-review，仅供核查，不参与批量评分。`judge` 会将选定轮次的评判材料发送到配置指定的端点，材料可能含本地路径、工具参数和业务数据。评判模型不得与会话被评模型同名，也不要选同系列；根工程另禁止 `glm-5.3-flash`。

## 与 AgentX 适配的差异（仅本目录实现，根工程未改动）

| 项目 | GeoAIChat 适配做法 |
| --- | --- |
| 必问参数规则 | 使用本目录 `required_slots.json`（`geoai-1`）。规则种类同根工程（缓冲距离、叠加子类、附近歧义、专题图类型/字段、质检类型/范围、遥感、重投影确认），`agent_value_any` 按 arcpy 写法（如 `500 Meters`、`PairwiseIntersect`、`management.Project(`）。视图里的 `required_slots` 由 `slots.py` 计算，不再为空 |
| “Agent 用了值” | 只在 Agent 的**工具调用**里找，不看助手正文里的打算或建议 |
| “Agent 问过” | ① 工具名匹配 `ask/confirm/clarif` 且参数含关键词；② 本轮最后一条助手消息无工具调用、含问号和关键词，且本轮此前没有工具调用已自行使用该值（先做后问不算） |
| 执行观察 | 由工具返回文字中的 `[失败]`、`Traceback`、`ERROR 000xxx` 等识别 `failure_observed`，并列出 `failure_result_refs`；无结构化回执，`stop_observed` 恒为 false，`final_outcome` 恒为 unknown |
| 视图大小 | 保留 arcpy 脚本（GeoAIChat 的参数几乎都在脚本里，删掉会无从核验）；单条工具返回超过 4000 字符时保留前 3000、后 500 字符，每处记入 `view_audit.omitted_fields`（`tool_result_shortened`），`view_audit.truncated` 随之为 true |
| 输出位置 | `output_location` 为空，不适用根工程的 UDBX 工作目录规则 |

## 已知局限

- 用户有没有给参数、Agent 有没有用值都靠正则，规则需要用更多真实会话校准。
- “本轮以问题结束”只是启发式，不检查用户的回答；问号落在已完成结果后的“需要我再…吗？”不算提问（因为已先做）。
- 评分框架没有“多做了什么”的维度：额外保存工程、另存副本、改符号化均不扣意图分。
- 检查点由模型生成，漏列的需求不会被发现；权重和分档阈值未经人工标注校准。
- 单元测试在 `adapters/geoai-chat/tests`：`python -m unittest discover -s adapters/geoai-chat/tests`。
