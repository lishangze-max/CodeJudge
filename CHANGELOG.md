# 变更记录

## 4.10

- 规范 D2 对象与 D3 参数的引用归属，记录维度调整，混绑引用进入校验流程。
- 成果和中间文件的目录合规进入执行层，保留 D4 的澄清判断。
- 修正多轮参数撤销、替换和跨任务误继承。旧会话重新评测需重新提取视图。
- 保留 schema v6、权重和封顶参数。新旧版本分开统计。


按评分版本记录决策和原因。当前行为以 README 和 docs/INTENT_V5.md 为准；docs/REVIEW_*.md 是各轮评审的处理过程，保留作追溯。

## 4.6.1（schema v6，AgentX 同步近期评分与工程改进）
- **必问参数规则表升级到 `1.2`**（[src/agentx_intent_judge/required_slots.json](src/agentx_intent_judge/required_slots.json) 与 `required_slots.py`）：
  - 新增 `allow_disclosed_default` 能力与 `agent_asked_via` 字段（`ask_tool` / `disclosed_default` / `null`）。
  - `crs.reproject`（重投影前确认坐标系）改为 `critical: false`、`allow_disclosed_default: true`：未先询问但在最终回复中明确说明所用坐标系判正确；未说明判非关键错误，不再触发 0 分一票否决。两份真实会话重放：缓冲会话 `4d73fc92` 由 `INTENT_FAIL_CRITICAL`（0 分）变为 `INTENT_PASS`（保留 1 个非关键 `crs.reproject` 错误）；导入会话 `6892a5d6` 仍为 `INTENT_UNDETERMINED`。
- **执行观察与独立执行质量指标补齐**（`extract.py`、`execution.py`）：AgentX 提取器现在产出 `total_tool_calls`、`total_tool_results`、`failed_tool_results`、`tool_failure_rate`、`noop_or_placeholder_calls`、`recovered_after_failure`，完整接入共享 `execution_quality` 分级（良好 / 需关注 / 异常）与文本报告。
- **批量评判、汇总与规则漂移防混算**（新增 `batch.py`，更新 `cli.py`）：
  - CLI 新增 `summarize` 与 `batch` 子命令，自动校验 `required_slots.rules_sha256` 一致性（不一致默认拒绝汇总，需显式 `--allow-mixed-rules`），输出 JSON 与 Markdown 汇总报告。
  - `judge` / `parse-reply` 使用旧 `.view.json` 时，若规则哈希缺失或与当前规则表不一致，向 stderr 打印漂移警告。

## 4.6（schema v6，总评按意图识别分分档）
- 总评改为"关键问题优先，其余按分数分档"：有关键错误 → 不通过；有关键证据不足 → 无法判定；否则分数 ≥ 90 通过（有非关键未判定项时为"通过（含未判定项）"），60–90 部分通过，< 60 不通过。没有任何可判定检查点时无法判定或不适用。
- 阈值 90 和 60（由你选定的临时方案）写在 `intent_score.json` 的 `bands`，加载时校验（`0 ≤ partial ≤ pass ≤ 100`），`calibrated: false`，总评理由会注明未校准。
- 新增 `verdict_code`：`INTENT_PARTIAL_BAND`、`INTENT_FAIL_BAND`。旧的 `INTENT_PARTIAL_NONCRITICAL` 在 4.6 起不再出现（旧版本结论里仍可能有）。**不要把 4.6 与 4.5 及以前的"部分通过"合并统计**：以前是"有非关键错误"，现在是"分数在 60–90"。
- 维度级分项结论仍按旧的关键性规则，没有分档。
- 新增 `tests/test_score_bands.py`；`test_compact` 里一个断言随之更新（只有一个检查点的维度丢一个非关键检查点会损失整个维度，现在是部分通过）。157 项测试通过。
- 两份真实会话（关键问题优先）结论不变：不通过、无法判定。见 docs/WIKI.md 8.8。

## 4.5（schema v6，意图识别分）
- 新增 `intent_score.py` 和 `intent_score.json`：按 T 30 / O 25 / C 30 / Q 15 把四个维度汇总成 0–100 的意图识别分，作为总评的补充。
- 策略（由你选定）：关键检查点按 3 倍计；`证据不足` 按错处理（只给保守的低值）；有关键错误记 0 分，原始分保留为 `raw_score`；维度全是不适用时不打分、权重由其余维度分担。
- 输出新增 `意图识别分`，报告文本里加一行；总评判定逻辑不变。
- 配置加载时校验（键、权重为正、`critical_multiplier` ≥ 1）。新增 `tests/test_intent_score.py`。146 项测试通过。
- 两份真实会话（8.6 的模型回复重新解析）：缓冲会话 0 分（原始 88.8，被否决）；导入会话 88.8（总评无法判定）。见 docs/WIKI.md 8.7。

## 4.4（schema v6，必问参数规则表）
- 新增 `required_slots.json` 和 `required_slots.py`：把产品规范 C1–C5、D 里"用户没给就必须先问"的参数写成数据（缓冲距离、叠加子类、附近歧义、专题图类型与分类字段、质检类型与范围、遥感影像路径与类型、重投影前确认坐标系）。程序算三个事实（用户给没给、Agent 通过工具问没问、Agent 自己用了值），按固定表给判定，生成澄清决策的检查点；模型不能删除或降级。
- 策略（由你选定）：静默重投影算关键错误；"问过"只认 `ask_user` / `confirm_cartography_plan` 工具调用，正文提问不算。提示词里"纯文本提问同样有效"已删除。
- 判定表：用户没给 + 问了 = 正确；没问且 Agent 用了值 = 错误（关键）；没问也看不出用了什么 = 证据不足（关键）；重投影规则只在 Agent 做了重投影时适用。
- 意图视图携带 `required_slots`；输出有 `required_slots`、`diagnostics.required_slot_errors/unknown` 和需抽查点。
- 视图体积测试阈值 30000 → 35000（视图新增工作目录和必问参数事实；原始会话约 1MB）。
- 规则表加载时校验键、正则、重复 id 和询问工具。新增 `tests/test_required_slots.py`（每类任务的正反例、变异测试、规则表校验、两份真实会话）。
- 两份真实会话用保存的模型回复重放：缓冲会话 通过 → **不通过**（静默重投影）；导入会话 通过 → **无法判定**（分类字段没问也没选）。见 docs/WIKI.md 8.5。
- 135 项测试通过。
- 随后重新调用模型（`deepseek-v4-flash`）完整运行两份真实会话：结论与重放一致，缓冲会话 不通过，导入会话 无法判定；见 docs/WIKI.md 8.6 和 `examples/intent-v6/real-4.4/`。

## 4.3.5（发送给模型的 JSON 改为紧凑格式）\n- `build_messages` 用紧凑分隔符序列化意图视图；`.view.json` 仍保留缩进。第二份真实会话估算输入从约 4.5 万降到 4.1 万 token。\n- 两份真实会话完整运行结果见 docs/WIKI.md 8.4 和 `examples/intent-v6/real-4.3.4/`：都为通过。\n\n## 测试夹具\n- 删除 `fixtures/packets/b3404d56-packet.json`：它来自第一次提交，`source` 为 `notes_timeline_not_raw_session_json`，是笔记时间线整理的材料，不是真实会话（没有工具调用参数，`project_dirs` 等字段是手填的）。\n- 依赖它的测试改用两份真实会话 JSON（`default_4d73fc92-…` 缓冲区分析、`default_6892a5d6-…` 导入加单值专题图）：`test_cli`、`test_judge_api`、`test_extract`。`judge` 测试直接以会话 JSON 为输入，走完整的提取、视图、紧凑回复填回、规则校验链路。\n- 新增断言：两份真实会话的工作目录都是 `E:\\agentx\\testData`（来自产品回执），成果和中间产物都在其中。\n- 117 项测试全部通过。\n\n## 4.3.4（schema v6，工作目录改用产品回执路径）
- 消除 4.3.3 的盲区：提取器记录工具返回里的 `receiptFile` 路径（`structural.product_receipt_paths`），工作目录优先取自回执（`project_dirs_source = product_receipt_path`）。回执由产品网关生成，Agent 改不了。
- 没有回执时回退到原来的"Agent 写文件路径推断"。其他会话的回执（路径不含本会话 ID）不采用。
- 回执推出的目录与 Agent 写文件路径推出的目录不一致时，记入 `project_dirs_agent_paths_differ`，这些文件算在工作目录之外，判关键错误。
- 两个真实会话：都有回执（5 个、1 个），工作目录都是 `E:\agentx\testData`，与之前一致，规则判正确。

## 4.3.3（schema v6，中间产物也必须在工作目录内）
- 标准升级：工作目录已知时，**成果和中间产物**都必须在其中，任何一个不在即为关键错误（对前置条件的严重误解）。
- 提取器新增 `structural.written_files`：记录 Agent 用 `write_file`、`edit_file`、`append_file` 等写入的绝对路径；不记读取，不记相对路径。
- 中间产物不受"用户给了输出路径"或"Agent 问过用户"豁免；成果路径仍沿用 4.3.2 的规则。
- `output_location` 新增 `agent_written_files`。
- 已知盲区：工作目录从 Agent 写文件的路径推断，Agent 若把整个会话文件夹建在错误位置会被当成正确。需要独立来源（产品回执路径或 `cowork.workspace`）。
- 两个真实会话：中间产物分别 10 个、3 个，都在 `E:\agentx\testData` 内，判正确。

## 4.3.2（schema v6，输出路径标准改为双向）
- 标准：用户没给输出路径时，输出路径在工作目录内为**正确**，不在其中为**错误**（并强制关键）。Agent 已向用户询问过时不适用"错误"方向（路径可能来自用户回答）。
- 提取器新增 `add_outputs_from_tool_arguments`：把 Agent 工具调用参数里的 `.udbx` 路径记为输出，不论参数键名；不读工具返回和技能文档里的示例路径；用户在话里给的路径视为输入，不计。此前第二个真实会话的输出路径（`E:/agentx/testData/上海市行政区划.udbx`）因键名不在白名单里被漏掉。
- `output_location` 新增 `agent_asked_user`，输出路径按规范化后的路径去重。
- 模型没列输出路径类检查点时，程序补一个（`generated_by_program`）。
- 两个真实会话：工作目录都推断为 `E:\agentx\testData`，输出都在其中，规则判正确。

## 4.3.1（schema v6，工作目录规则）
- 规则更正：用户没给输出路径时，只要输出落在工作目录（`project_dirs`）内，就是合理的默认位置，不需要询问，澄清相关检查点判正确。此前该会话被模型判为错误，是因为材料里没有工作目录。
- 提取器新增 `infer_project_dirs`：会话 JSON 里没有"工作目录"字段，程序从工具调用参数里形如 `<目录>\<session_id>\…` 的路径推断，不读思考块，不读助手正文；推断结果写入 `project_dirs` 并标 `project_dirs_source`，目录来源标为 `project_directory_inferred`。
- 意图视图新增确定性事实 `output_location`（用户是否给了输出路径、Agent 输出路径是否在工作目录内）；提示词要求按它判断。
- 程序兜底：模型对输出路径类澄清检查点判"错误"，但用户没给路径、工作目录已知、且所有输出都在其中时，程序改判为"正确"，保留 `model_status` 和 `status_policy_reason`，报告标【规则改判】，诊断计入 `status_overridden_by_policy`。工作目录之外或没有工作目录时不改判。
- 用保存的模型回复重放缓冲会话（未重新调用模型）：总评由部分通过变为通过（`INTENT_PASS`）。

## 4.3（schema v6）
- 紧凑输出：模型只输出 `basis_refs`、`evidence_refs`，不再输出 `basis`、`evidence` 原文。程序按 source_catalog 填回（`expand_compact`），填回的检查点带 `text_filled_by_program`。旧式带原文的回复仍可解析（填回是幂等的）。原因：完整 v6 提示词在真实端点上超时，同时引用抄写错误是整份回复被拒的主要来源。
- 引用问题用专门异常 `ReferenceProblem` 识别，不再匹配报错文字。只有引用问题可以局部隔离；结构错误仍整份拒绝。
- 隔离保留模型原来标的 `critical`（不再强制改成关键），并保存 `original_status`、`isolated_original`、`basis_is_placeholder`。隔离的检查点不会自动绑定用户参数，不会掩盖"参数未覆盖"兜底。报告单独标出隔离项；原判为"错误"的隔离项计入 `diagnostics.isolated_original_errors` 并写入需抽查点。
- 修复请求改为专用短请求：只含出错检查点和 source_catalog 索引（ID、角色、来源、前 100 字预览），只合并引用字段，不改状态、关键性和理由。
- 报告对程序填回的依据和证据只显示引用 ID 和 120 字预览；完整原文在 JSON 的 `source_validation.catalog`。
- 可选配置 `max_tokens`、`extra_body`，记入请求元数据。
- 测试里 `export-chatgpt` 的报错不再打印到输出。

## 4.2
参数未覆盖兜底、引用容错（最多一次修复请求）、极小请求排查。见 docs/REVIEW_TOP3.md。

## 4.1
意图视图（去脚本与恢复正文）、估算 token 上限与动态超时、关键性程序兜底、verdict_code。见 docs/REVIEW_COMPACT.md。

## 4.0
critical 检查点、按来源校验证据、材料大小保护、模型关系记录。见 docs/REVIEW_CHANGES.md。

## 已知局限
- 真实端点上完整 v6 评判单次耗时约 150 秒以上（输入约 2.2 万估算 token），默认 175 秒超时下可能需要重试。耗时主要不在输出长度，更可能在推理；是否可关闭推理取决于厂商，可用 `extra_body` 自行试。
- 脚本里的参数用法仍不进入视图；仅出现在脚本中的行为只能判证据不足。
- 尚无变异测试和重复稳定性数据。
