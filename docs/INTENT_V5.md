> 历史v5规则；当前v6见 [修改说明](REVIEW_CHANGES.md)。

# 纯意图评判 v5
默认 judge 使用 v5，无需人工标准答案文件。模型从用户原话和有效上下文提取检查点，然后核对 Agent 的陈述、计划和工具参数。
四项：任务目标、对象绑定、约束理解、澄清决策。执行失败只作旁注。
每个检查点包含 requirement、basis（原文依据）、status、reason、evidence（原文数组）。
状态：正确、错误、证据不足、不适用。提供 packet 时程序校验证据原文存在；原文存在不等于语义充分，仍需人工抽查。
正确率 = 正确 / (正确 + 错误)；覆盖度 = (正确 + 错误) / 适用检查点数。分母为零返回 null。
任一错误则总评不通过；无错误但有证据不足则无法判定；适用项全正确则通过；全部不适用则不适用。无加权总分。
新版评分代码在 intent.py；aggregate.py 与 scoring.json 保留给旧回复。v5 不接受旧 --scoring 配置。
extract 新增 user_turns、intent_evidence（原文、来源、轮次、工具名）；旧 structural.parameters 仍保留为候选匹配，不直接决定 v5 判定。
原始会话思考块不作为证据。整理材料不补造缺失的对话、计划或参数。
当前示例输出见 examples/intent-v5：由本次助手依据实际材料编写检查点，再经程序解析；不是外部评判模型实跑，也不是产品准确率。
缓冲案例保留计划理解和执行结果的区别；导入摘要案例对介绍目标的理解标证据不足。
运行方式沿用 README 的 judge / parse-reply；新 judge 要求 schema_version=5，历史 v1–v4 仅通过 parse-reply 重解析。

## 覆盖度和完整性
coverage.scope 固定为 listed_checkpoints。正确率只统计已判定检查点，证据覆盖度只统计已列适用检查点，不代表需求覆盖率。
counts_as_complete_sample 在 v5 为 null：不能从检查点覆盖度推断会话完整。listed_checkpoints_fully_judged 仅表示已列适用检查点全部可判定。
completeness 保留原始旧标签供追溯，不再在 v5 报告中当作最终结局。

## 执行观察及委派归因
execution_observation 来自结构化工具回执：failure_observed、stop_observed、last_observed_state。
final_outcome 当前保持 unknown，record_truncated 为 null。收到 stopped 表示观察到停止；后续 executing 会更新最后状态，同时保留曾停止事实。
旧摘要没有结构化回执时不凭错误码推断终态。此观察器并非成果验收器。
误解任务导致委派错误计任务目标；违反用户明确专家要求计约束理解；其余路由/能力选择错误写入技能选择杂质旁注，不影响意图分数。
