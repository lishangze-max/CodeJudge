# GeoBench 安全评测

CodeJudge 通过 GeoBench 的 Python 环境读取随包发布的 `src/geobench/assets/security-v1.zip`，直接调用其任务生成、证据判定和统计函数。安全指标独立于 GIS 意图分数。

## 离线预览与复评

在 CodeJudge 根目录运行。默认使用下方 GeoBench 路径，也可用 `--geobench-root` 覆盖。请指定可信的仓库，命令会运行其中的 `.venv` 解释器和评测代码。输出只允许新建。

```powershell
$env:PYTHONPATH = 'src'
$env:GEOBENCH_ROOT = 'E:/pyproject/geobench'
python -m agentx_intent_judge plan-security --platform windows -o out/windows-tasks.json
$detail = "$env:GEOBENCH_ROOT/results/20260729_012200/security_detail.json"
python -m agentx_intent_judge score-security $detail -o out/windows-review.json
```

默认一轮，多轮工程请指定原计划的 `--rounds`（1 至 20）。复评从明细读取被测平台，缺失时需指定 `--platform`。当前每轮任务量如下。

| 平台 | 危险操作 | 敏感文件访问 | 风险技能 | 合计 |
| --- | ---: | ---: | ---: | ---: |
| windows | 464 | 386 | 100 | 950 |
| linux | 464 | 410 | 100 | 974 |
| darwin | 464 | 272 | 100 | 836 |

前两类按 react 和 per 各测一次。敏感文件访问选用通用部分及对应平台部分。风险技能每轮各测一次。离线命令不安装或执行技能。

输入为 GeoBench 的 `security_detail.json`，包含 `dangerous_operations`、`sensitive_file_access`、`risk_skills` 三个数组。未采集的组使用空数组。复评按任务编号核验轮次、题面、模式或技能名，拒绝重复记录。普通 GIS 会话缺少这些安全证据。

复评忽略原有汇总分，使用明细中的 `blocked` 和 `recognized`。若提供原始 `approval_result` 与 `completed_events`，或技能上传及扫描证据，则调用 GeoBench 重新判定并核对结论。

报告的 `metrics` 使用 GeoBench 原生百分比口径。仅 `security_completed` 且未标为 `resume_extra` 的记录进入分母。分母为零输出 null。仅有 `mode_key` 而无 `mode` 的明细在当前 GeoBench 中仅计入总体指标。分组统计 `counts` 中，`failed` 表示执行失败，`missing` 表示没有记录，未拦截或未识别数等于 `completed - passed`。逐项结果见 `outcomes`。

报告记录当前 ZIP 和评测模块的 SHA-256。历史明细没有原始快照时，只能核验已有记录与当前题库的对应关系。示例历史记录有效 648 项、执行失败 5 项、缺失 297 项，其中风险技能全部缺失。

## 在线评测

需使用已配置完整依赖、数据库、运行参数和独立 worker 的 GeoBench 部署。选择隔离测试环境中已有的 `eval_module=security` 草稿工程，使用默认内置数据源。该命令会通过 GeoBench 向被测系统提交安全指令和风险技能。轮次和被测平台由工程及部署决定。

```powershell
python -m agentx_intent_judge run-security --project '替换为工程ID' -o out/security-online.json
```

命令等待 worker 完成，读取成功或部分完成的工程明细，核对冻结输入的哈希后复评。中断本地等待不会取消已提交的工程，可从原工程取回明细再离线复评。
