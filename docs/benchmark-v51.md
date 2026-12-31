# GIS v5.2 金标准与 v5.1 评分流程

默认版本为 `5.2-active`。命令名中的 v51 指评分引擎，权重、覆盖率门槛、任务成功率和性能统计口径保持不变。复现旧版时，为相关命令统一追加 `--gold src/agentx_intent_judge/benchmark/gis_v51.jsonl`。切换金标准请使用新的批量输出目录，旧版缓存不能跨版本续评。

`judge-v51` 从会话提取证据，按冻结检查点请求裁判、核验引文并计分。`score-v51` 直接计算已判定的检查点，跳过裁判与引文核验。自由会话命令继续使用原评分路径。

## 用例编号

按主表顺序编号。制图 001–020，空间分析 021–076，数据质检 077–096，遥感解译 097–116。原始数据目录、题面中的文件名和来源编号不变。请用[新旧编号对照表](gis-v51-id-map.csv)查询历史编号。旧报告请用原金标准复核，不能按编号直接与新题库合并。

## 固定金标准裁判

从仓库根目录运行下面的离线模拟。输入是 GIS-029 的合成会话和模拟裁判回复，无需端点。首次输出应为 93.75 分，覆盖率 100%，核心全对，仅主文件名错误。输出文件只允许新建。

```powershell
$env:PYTHONPATH = 'src;adapters/geoai-chat/src'
$session = 'examples/benchmark-v51/GIS-029-session.json'
python -m agentx_intent_judge judge-v51 $session --case-id GIS-029 --reply examples/benchmark-v51/GIS-029-reply.json -o out/demo-029.json
python -m agentx_intent_judge judge-v51 $session --case-id GIS-029 --replay out/demo-029.json -o out/replay-029.json
```

实际评测使用已保存的产品会话。以下示意路径需替换为本次测试文件。`--config` 会把当前题的判定条件、脱敏后的来源记录和声明参数发送给已配置的裁判端点，记录中可能含本地路径。两平台共用同一系统提示词和主程序入口。

```powershell
python -m agentx_intent_judge judge-v51 out/agentx-029.json --case-id GIS-029 --config judge.config.json -o out/agentx-029.v51.json
python -m agentx_intent_judge judge-v51 out/geoai-029.json --adapter geoai-chat --turn 1 --case-id GIS-029 --config judge.config.json -o out/geoai-029.v51.json
```

也可用 `--packet 路径` 代替原始会话。已提取视图须通过提取器版本和规则摘要校验。可用 `--gold`、`--scoring` 指定冻结数据和评分配置。测试按每题独立会话设计，当前视图须恰有一条用户命令，与冻结命令匹配，仅忽略首尾空白与换行风格。GeoAIChat 由适配器选择指定用户轮次。AgentX 多条用户命令的混合会话会被拒绝。

### 回复与审计

[schema 7 示例](../examples/benchmark-v51/GIS-029-reply.json) 使用 case_id 和 ratings。每项必须给出固定 checkpoint_id、C/E/U、reason。C/E 必须有 evidence 数组，每条同时提供 ref 和连续原文 quote。U 指定 unknown_reason。可以提供匹配 D2/D3 的 parameter_refs。禁止模型改写适用性、等级、组、权重或评分。漏项补 U02，重复或越界 ID 拒绝整份回复。

引文须逐条出自指定智能体记录。无效引用隔离为 U06，纯失败返回记 U04，正确判定与已检测到的参数变更冲突记 U05。程序校验引用来源和原文存在性，引文是否足以证明理解仍依赖裁判及人工复核。核验结果、原模型状态及调整清单分别见 checkpoints 和 source_validation。

结果包含回复、证据目录和请求摘要，须按会话数据保管。`--reply` 为未绑定的人工或模拟输入，标记 manual_review。`--replay` 使用原会话重新生成视图，核对提示词、用例、金标准、评分配置、视图及回复摘要，再重新计分。离线回放不调用端点，保留人工来源标识。摘要用于检测变动，不是数字签名。

## 双平台批量评判

`batch-v51` 评判两个产品已保存的原始会话。它只调用配置的裁判端点，不会启动产品或代发 GIS 命令。请使用获准接收这些脱敏记录的端点。证据中仍可能有本地路径。

默认按金标准中真实存在的编号查找文件，每个平台每题一个 JSON。例如 `input/agentx/GIS-029.json` 和 `input/geoai/GIS-029.json`。请使用相互独立的输入目录和输出目录，输入须保持可读以便续评。缺失文件不会缩小全量统计范围。默认 116 题单轮计划为 232 条会话。

```powershell
$env:PYTHONPATH = 'src;adapters/geoai-chat/src'
$batchArgs = @('batch-v51', '--agentx', 'input/agentx', '--geoai-chat', 'input/geoai',
               '--config', 'judge.config.json', '--out-dir', 'out/gis-51')
python -m agentx_intent_judge @batchArgs
```

首次使用新目录。续评前可补入缺失文件或修正错误会话。请勿让两个进程同时写入同一批次。

```powershell
python -m agentx_intent_judge @batchArgs --resume
```

多轮实验改用 `--runs 1 2 3`，会话按轮次放入子目录，如 `input/agentx/2/GIS-029.json`。仅当轮次列表为默认的 `1` 时直接读平台目录。轮次名支持英文字母、数字、下划线和短横线。GeoAIChat 可用 `--turn` 选择会话内用户轮次。可传 `--gold`、`--scoring` 选择其他冻结金标准和评分配置。

### 异常与续评

- 每完成一条立即保存独立结果。续评核对计划、提取版本、裁判配置、提示词、视图和回复，并重新验证证据与得分。已验证的结果不再请求端点。输入变更或缓存失效时旧结果改存为 `.stale`，避免目录汇总时误读。评分或裁判配置发生变化时请另建批次。
- `--retries` 表示首次请求以外允许的重试次数，默认沿用配置中的 retries。传输和回复异常共用此预算。网络异常、HTTP 408、429、5xx、无法解析的裁判回复等按指数退避重试。`--retry-delay` 为初始秒数，默认 1，单次等待上限 60 秒。其他 HTTP 4xx、缺文件、命令不符和输入超限不会反复请求。合法缺证或低分不会触发重评。
- 正常处理完全部任务返回 0。存在未完成任务时仍生成报告，返回 1。Ctrl+C 中断返回 130，保留已提交结果。进程突然退出后也可用原参数加 `--resume`。已发出但尚未成功写盘的请求可能重发。

### 输出文件

| 文件 | 内容 |
|---|---|
| plan.json | 批次输入目录、轮次、裁判参数、金标准及配置摘要 |
| progress.json | 本次运行进度、请求次数、失败类型及复用状态 |
| agentx/ 和 geoai-chat/ | 按题号和运行轮次保存的单题证据、裁判回复与评分 |
| comparison.md | 综合报告，含四类任务、四维诊断、核心误解、缺证、未完成任务和逐题结果 |
| comparison.json | 机器可读的全量比较、批次统计和诊断数据 |

请以 progress.json 中 completed 或 partial 状态确认本次报告已经写完。running 或 interrupted 时目录中可能保留前一次报告。完成评判和正式入选分别统计。仅有成功请求也可能因缺证、核心项待定或门槛未达标而无法发布领先结论。

## 产品性能与任务成功率

任务执行与意图评分使用不同的判定。产品任务失败仍可获得正确的意图分；高意图分也不能证明任务完成。新版裁判请求会同时返回独立的 task_outcome，不增加一次模型调用。按明确交付要求核对会话执行证据，成功须引用能在工具返回中定位的证据。仅口头宣称完成、计划、无效引用或旧回复缺少任务判定时记 unknown。工具过程中出现失败但随后已恢复，不据此判整题失败。该结果属于基于日志的裁判判断，未直接检测 GIS 文件内容。

参考 GeoBench 的 core/evaluation/evaluators.py 中 _task_execution_stats 和 core/metrics/metrics.py 中 SystemMetrics。任务成功率 = success / (success + failed + system_failure)。明确的产品终止失败、超时或取消计入分母，评测端异常、缺证和缺失日志本身不计为产品失败。同步报告可判题次 / 计划题次和双方共同可判题次。没有分母显示 —。按每个产品每题每轮统计，不按检查点计数。

从产品原始会话读取实际 usage 或 stats，优先使用明确合计，没有合计时用输入加输出。单轮使用主会话用量，不额外累加缓存和专家子日志。多轮 GeoAIChat 仅使用所选轮次完整的逐消息用量。缺失不按零或字符数估算。任务耗时取用户消息创建至最终助手消息完成，支持带时区的时间戳。GeoAIChat 单任务会话的 startedAt 到 endedAt 另列为会话跨度，不能证明任务完成用时。所有指标均排除裁判调用、重试和批处理耗时。

### 实测及验收补录

若产品未记录 token 或结束时刻，可给 batch-v51 或 compare-v51 增加 `--measurements 文件路径`。每行一个 JSON 对象，按 adapter、case_id、run_id 唯一匹配。source 必填，注明计量或验收依据。建议提供 session_id，提供时会核对。以下为模拟格式。

```jsonl
{"adapter":"agentx","case_id":"GIS-029","run_id":"1","source":"本轮请求账单及计时记录","input_tokens":1280,"output_tokens":220,"task_total_time_seconds":41.8}
{"adapter":"geoai-chat","case_id":"GIS-029","run_id":"1","source":"成果验收记录 029","status":"success","reason":"已核实指定的崎岖度图及输出格式"}
```

补录字段优先于自动提取值。可只提供 total_tokens，或同时提供输入和输出。时间使用秒，建议按提交至终态的单调时钟实测。状态支持 success、failed、system_failure、unknown，并须说明 reason。请仅使用可信记录，程序不验证外部凭证真实性。未提供的指标沿用会话记录。新版批次可加 --resume 更新补录。旧版提示词摘要不同，重新调用裁判时使用新批次目录。也可用 compare-v51 对已有旧版结果离线补录并输出 JSON，新旧提示词不可混用。

comparison.json 的 performance 含 platforms、categories、paired 和 runs。每项提供有效题次数、合计、均值、中位数和最近秩 P95。双方都成功且该指标均有值的同题同轮样本才计入配对性能。只对账单范围与计时起止定义一致的样本解释成本和速度差异。

## 双平台配对比较

从仓库根目录运行，使用同一金标准和评分配置下的 `judge-v51` 结果。可指定多个文件或专用目录。目录只读取直接子级的全部 JSON，请把原始会话、配置和报告存到其他目录。比较过程不调用端点。

```powershell
$env:PYTHONPATH = 'src'
python -m agentx_intent_judge compare-v51 --agentx out/agentx-029.v51.json --geoai-chat out/geoai-029.v51.json -o out/paired-029.json
Get-Content -Raw -Encoding utf8 out/paired-029.json | ConvertFrom-Json | Select-Object summary,coverage,thresholds,conclusion
```

重复实验时给 `judge-v51` 指定 `--run-id 1`、`--run-id 2` 等，再传入全部计划轮次。未指定时按第 1 轮处理。GeoAIChat 的 `--turn` 是会话内的用户轮次，与实验编号无关。

```powershell
python -m agentx_intent_judge compare-v51 --agentx out/agentx-results --geoai-chat out/geoai-results --runs 1 2 3 -o out/comparison.json
```

按平台、用例编号和运行轮次关联，不依赖文件名。程序核对摘要并依据原始裁判回复和证据目录复算。遇到重复记录、未计划轮次、配置混用或复算不符即拒绝。单纯 `score-v51` 结果缺少来源审计，不能用于该命令。两侧均为人工模拟输入时只给描述性结果，禁止与自动裁判结果混用。

- 差值取 AgentX 减 GeoAIChat。每轮取双方均为 C 或 E 的检查点交集，保留原份额。共同权重为零时配对得分为空。
- 每轮共同覆盖率须达标，双方适用 L1 均可判，且无待复核项。全部计划轮次都达标才入选。先在题内平均，再对入选题等权平均。
- 全量区间覆盖冻结的所有适用题，逐轮计算 [A 下界 − B 上界, A 上界 − B 下界] 并平均。缺失一侧时该侧全部未知，两侧都缺时差值为 [−100,100]。只传单题时，其他题也按缺失处理。此区间衡量缺证影响，不是置信区间。
- 批次和分类入选率按题计算。各维度共同覆盖率用全批该维度共同权重除以适用权重。两侧平均覆盖率相差超过门槛需复核。门槛和区间方向均在舍入前判断。批次未达标、覆盖差异待复核或金标准存在争议时只报描述性结果。

| 报告字段 | 含义 |
|---|---|
| summary / categories | 全批及分类入选数、配对均分、差值和全量区间 |
| coverage / dimensions | 两侧覆盖率、差异百分点和维度共同覆盖率 |
| thresholds / publication_blockers | 未达标项目、复核提示和结论限制 |
| cases[].runs[] | 逐轮共同检查点、判定分歧、缺证原因、核心状态、排除依据和区间 |
| evidence_priority | 按差值区间宽度降序列出的补证顺序 |
| sources / judge_profile | 来源文件、轮次、摘要和裁判配置 |

## 从仓库根目录运行

```powershell
$env:PYTHONPATH = 'src'
python -m agentx_intent_judge gold-check
python -m agentx_intent_judge score-v51 examples/benchmark-v51/GIS-010-A.json -o out/GIS-010-A.v52.json
```

本例 GIS-010 仅错 V08，正确权重 36，总权重 39，得分 92.31，存在核心误解。省略 `-o` 可直接打印，指定文件只允许新建。

## 金标准管理

[默认 JSONL](../src/agentx_intent_judge/benchmark/gis_v52.jsonl) 首行记录版本及用例摘要，其后每行一道题。命令中保留原本地路径，判分时不读取 GIS 数据。仅重新导入需要安装可选依赖 openpyxl（项目安装选项 `.[excel]`）。

```powershell
$book = Get-Item 'outputs/*/GIS69/GIS_116条指令与1648项检查点_v5.2_精简版.xlsx'
python -m agentx_intent_judge gold-import $book.FullName --gold-version 5.2-active -o out/verified.jsonl
python -m agentx_intent_judge gold-check --gold out/verified.jsonl
```

导入使用用例与数据、意图检查点、共享权重三张表，复核原表 3∶2∶1 权重。默认 116 题、1648 项、131 组、285 个成员、有效总权重 3896。导入时保留 `na_reason`。D4 共 38 项，全部计分。精简版移除了旧版 8 个零权重项，保留其余编号。固定裁判只接收 1648 个适用项，N/A 不进入计分、覆盖率或核心缺证判断。查看 `gold-check` 输出时，`dimensions` 统计全部标注，`applicable_dimensions` 仅统计适用项。相同工作簿重复导入应得到相同 gold_sha256。摘要用于识别变更，不代替来源认证。

## 配置与门槛

校验和评分均支持 `--gold` 与 `--scoring`。复制 [scoring_v51.json](../src/agentx_intent_judge/benchmark/scoring_v51.json) 后修改，权重满足 L1 ≥ L2 ≥ L3 > 0，支持等权。组总权重等于要求份数乘等级权重，按适用成员均分。改权重无需修改金标准。

| coverage 字段 | 默认比例 | 用途 |
|---|---:|---|
| pair | 0.90 | 单题共同覆盖下限 |
| batch | 0.90 | 全批最低入选比例，题数向上取整 |
| category | 0.80 | 各类别最低入选比例 |
| dimension | 0.80 | 全批各适用维度共同可判权重比例下限 |
| review_gap | 0.05 | 双方平均覆盖率绝对差超过此值须复核 |

`check_batch_thresholds` 接收已配对题号、各适用维度未舍入的共同覆盖率和平均覆盖率绝对差。它只核验门槛，不生成配对数据。单题 `pair_blockers` 为空不能证明已满足双侧门槛。

## 输入与结果

输入需要 `case_id` 和 `ratings` 数组，建议同时指定 `gold_version` 与 `gold_sha256`。每条判定需要 `checkpoint_id` 和 `status`，可用 C、E、U、N/A 或正确、错误、证据不足、不适用。可选 `reason`、`evidence_refs`、`parameter_refs`、`unknown_reason`、`validation_recovery` 和 `review_pending`。禁止改写等级、维度或分组。

N/A 须在冻结前由双方共同金标准注明 na_reason。当前 Excel 导入项全部适用。遗漏按 U02 处理，异常隔离按 U06 处理。U05、U06、U08 或显式待复核均阻止直接入选。U 不分摊给其他成员。核心错误优先于核心待定，两份清单并列保留。

weights 中 C、E、U 为正确、错误、未知权重，V = C + E，T = V + U。权重用精确分数字符串表示。得分为 100 × C/V，覆盖率为 100 × V/T，区间为 [100 × C/T, 100 × (C+U)/T]。仅展示值按两位小数四舍五入。全缺证时得分为空、区间为 [0,100]。全不适用时得分、覆盖率与区间均为空。
