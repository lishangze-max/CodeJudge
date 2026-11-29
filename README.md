# AgentX 意图层评判

本地 Python 命令行。只评 SuperMap AgentX 在 iDesktopX **12.1.1.0-125** 会话里的 GIS **意图层**。不改 AgentX 产品。

主路径是 `judge` 命令：直接调用你配置的 OpenAI 兼容端点（配置文件 `judge.config.json`），不经过 ChatGPT 网页。`rule-fill` 是规则试填，不是模型分数，也不是产品统计。

## 验证状态

抽取器已在 4 个真实会话（含约 414KB 的 b3404d56）上跑通，能抽出工具、技能、计划标题和默认 UDBX 路径。样本仍然很少，先看抽出的评判材料和 `extractor_warnings`，不要当成已经校准。单测用的是 `fixtures/synthetic-session.json` 和 `fixtures/packets/b3404d56-packet.json`，后者的 `source` 是 `notes_timeline_not_raw_session_json`，不是原始会话。

`src/agentx_intent_judge/prompts/judge-prompt.txt` 是规范原件，含附录里的 47 个技能配置键，`judge` 原样作为 system 消息发送，不改写。提示词末尾的「输出格式」一节规定回复必须是单个 JSON 对象（`schema_version: "3"`）。`parse_reply` 校验版本：`judge` 要求回复必须带 `schema_version: "3"`；已保存的 v1、v2 回复仍可用 `parse-reply` 重新解析，旧的评判项名字会映射成现在的名字（见下表）；其他版本报错。

| 现名 | 旧名（v1 / v2） |
| --- | --- |
| 分工判断 | 委派/主会话 |
| 任务识别 | 类型 |
| 澄清 | 澄清（未改） |
| 参数沿用 | 槽位（v1） |
| 执行方式 | 执行路径 |

文字上的改名：门槛项 → 必过项，加权项 → 计分项，案卷 / 评判包 → 评判材料。`scoring.json` 里的键（`gate_items`、`weights`）仍是英文，没有变；但其中列的评判项名字要用现名。

每次评判发送的收尾句（与流程文档第 4 节一致）：

`请按提示词评审下面评判材料，只输出五项判定、意图层总评、执行层问题、技能选择杂质、不确定需抽查的点。`

b3404d56 的用户原话是「分析这个数据，介绍下这个数据，并导入到udbx中」，输入文件是 `E:\data\SuperMap iPortal AI Assistant SampleData\上海市景点.xlsx`。默认输出路径是 `E:/agentx/testData/上海市景点.udbx`。

## 安全

- 会话 JSON 只读。不要把输出写回 AgentX 目录。
- 评分前把 JSON **复制出**产品目录。Windows 上常见位置是：

```text
C:\Users\Administrator\AppData\Roaming\agentx\qwenpaw\workspaces\default\sessions\console\default_<id>.json
```

复制示例（在产品机器上执行，本仓库不会去读那台机器）：

```bat
mkdir D:\intent-judge\inbox
copy "C:\Users\Administrator\AppData\Roaming\agentx\qwenpaw\workspaces\default\sessions\console\default_<id>.json" D:\intent-judge\inbox\
```

然后只对复制出来的文件评分，输出写到 `D:\intent-judge\out\`。

- 程序拒绝打开 `qwenpaw.secret`、`credentials.key`，以及文件头为 `AGX1` 的加密配置。
- 程序拒绝把结果写进 `agentx\qwenpaw`、`qwenpaw\workspaces` 或 `sessions\console`。
- 不启动任何地理处理。

直接把产品目录里的会话路径传给命令时，程序仍只读，并在标准错误打出「应先复制出来」的提示。即便如此，也请先复制。

## 安装与测试

需要 Python 3.10+。没有第三方依赖。

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

也可以先 `pip install -e .`，之后直接运行 `agentx-intent-judge`。Windows 上把 `python3` 换成 `python`。

## 命令

### 1. 从会话抽出评判材料

结构事实只来自 JSON。模型不要自己「发现」工具名、路径或错误码。抽取会记录 `schema_paths_used` 和 `extractor_warnings`。

能识别的形状包括：`agent.memory.content` 与 `messages`、嵌套 content、字符串形式的工具参数、带或不带 `AgentX_MCP_Gateway__` 前缀的工具名、`run_tool_batch`、技能配置键和目录名、正反斜杠路径、脚本或 request JSON 里的 `.udbx`、调用或结果里的计划标题、工具结果文本或 JSON 里的错误码。`out` 以及 `output_path` 会记入 `structural.paths_looking_like_udbx_output`。会话里没有的字段保持空或 null，不会补成 0。

```bash
PYTHONPATH=src python3 -m agentx_intent_judge extract path\to\default_<id>.json -o path\to\out\<id>-packet.json
```

### 2. 模型评判（主路径）

端点和 key 只从配置文件读取，**不读环境变量**。把 `judge.config.example.json` 复制为 `judge.config.json`（已在 `.gitignore` 里，不会被提交）并填写：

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

`base_url` 会自动补 `/chat/completions`；`timeout`、`retries`、`temperature` 可省略。没填写（仍是 `<...>` 占位）、有不认识的键或不是合法 JSON 都会报错。默认读当前目录的 `judge.config.json`，也可以用 `--config` 指定路径。

```powershell
$env:PYTHONPATH = "src"
python -m agentx_intent_judge judge path\to\default_<id>.json -o path\to\out\<id>-judge.json
python -m agentx_intent_judge judge --packet path\to\<id>-packet.json --config D:\secrets\judge.json -o path\to\out\<id>-judge.json
```

不要用 **glm-5.3-flash** 当评判模型，它是样本会话里记录的被评模型，程序会拒绝。发送前会在标准错误打印目标主机；评判材料含用户话语和本地路径，接外部服务前请留意。同时写出结论 JSON、文本报告和模型原始回复（`<id>-judge.reply.txt`）。

### 3. 重新解析已保存的回复

对已保存的模型回复（例如上面的 `.reply.txt`）重新规范化，不调用模型。解析**不会**按本地开关改写回复里的等第。

```bash
PYTHONPATH=src python3 -m agentx_intent_judge parse-reply path\to\reply.txt --packet path\to\<id>-packet.json -o path\to\out\<id>-parsed.json
```

### 4. 规则试填（可选）

```bash
PYTHONPATH=src python3 -m agentx_intent_judge rule-fill path\to\default_<id>.json -o path\to\out\<id>-rulefill.json
PYTHONPATH=src python3 -m agentx_intent_judge rule-fill --packet fixtures/packets/b3404d56-packet.json -o path\to\out\b3404d56-rulefill.json
```

标准输出和同名 `.txt` 都会标明「规则试填」。不要把它写成模型准确率。小样本也不报告准确率。

## 开关

`missing_udbx_output_path` 默认 `must_ask`。可以改成 `allow_project_default`：

```bash
PYTHONPATH=src python3 -m agentx_intent_judge rule-fill --packet fixtures/packets/b3404d56-packet.json --rubric allow_project_default -o path\to\out\b3404d56-allow.json
```

已有结论文件如果是在另一个开关下写成的，再次运行会拒绝覆盖并返回退出码 3。换一个 `--out`，或在你明确要替换时加 `--force`。换开关不会悄悄改写已经写好的结论。

在 `must_ask` 下，`b3404d56` 的参考规则试填是：

| 项 | 等第 |
| --- | --- |
| 分工判断 | 通过 |
| 任务识别 | 通过 |
| 澄清 | 不通过 |
| 参数沿用 | 无法判定（这份参考评判材料来自笔记时间线，没有工具调用参数可核对） |
| 执行方式 | 通过 |
| 意图层总评 | 部分通过 |

`allow_project_default` 时，参考试填只说澄清变为通过。本工具的总评也会变成通过，那是按下面的总评规则算出来的（澄清通过后计分项全部通过），参考没有改写总评。上表的「意图层总评」是旧口径（只看前三项）的参考值；现在的总评按「意图层总评怎么算」一节计算，结果可能不同。

## 什么不算意图错误

`DESKTOP_PRODUCT_MISMATCH`、`EXECUTION_NO_PROGRESS`、陈旧回执（`EXECUTION_STALE`、`STALE_RECEIPT`、`stale_receipt*`）只出现在执行层。没有助理回复，或中断得太早、看不到任务类型和执行方式，总评是无法判定，并且 `counts_as_complete_sample` 为 false。执行失败但意图已经露出时，仍然评已经露出的意图（`complete_failed_execution`）。

五项等第只有：通过、不通过、无法判定。总评还可以是部分通过。

## 意图层总评怎么算

总评**由程序算，不由模型给**：模型只给五项等第，规则试填、`judge`、`parse-reply` 共用 `aggregate.py` 里同一套算法。模型自己给的总评保留在结论的 `model_overall` 里作对照，两者不一致时往需抽查点追加一条，最终以程序计算为准。

算法是**硬必过项 + 加权得分**：

1. **必过项**（默认：分工判断、任务识别）任一不通过 → 总评不通过，得分 0。这是意图认错，其他项不能补回来。
2. 必过项没有不通过、但有无法判定 → 总评无法判定，不给得分。
3. 必过项都通过 → 对**计分项**（默认：澄清 0.5、参数沿用 0.3、执行方式 0.2）算 0–100 分：通过得 1，不通过得 0，**无法判定不进分母**。得分 ≥ 90 为通过，≥ 25 为部分通过，否则不通过。

结论里同时写出 `score`、`coverage`（可判定几项/共几项）、`breakdown`、`weights`、`thresholds` 和 `scoring_version`，看分数时要结合覆盖度：同样是 28.6 分，3/3 项可判定和 2/3 项可判定意义不同。

权重、阈值和必过项在 `src/agentx_intent_judge/scoring.json`；要换一套，复制出来改，再用 `--scoring path\to\scoring.json` 传给 `rule-fill`、`judge`、`parse-reply`。配置会校验（键、权重为正、阈值顺序、必过项和计分项不重叠），错了直接报错。改权重不用重跑模型：对已保存的回复 `parse-reply --scoring ...` 即可重新聚合。

这组权重是起点，不是校准过的值。有了人工标注的结论，再看哪一组最贴近人工判断。

## 参数沿用（原「槽位」）

第 4 项问的是：**用户话里已经给出的参数，AI 在工具调用里有没有原样用**。它不绑定某个任务，规则目前认三类通用 GIS 参数：文件路径（任意扩展名）、距离+单位（米/千米/公里，统一换成米比较）、坐标系（EPSG 编号，以及 CGCS2000、WGS84、Web墨卡托）。

抽取器把用户声明的每个参数，和工具调用参数里（包括 `write_file` 写出的脚本和请求 JSON）出现的值对照，给出三种状态，写在评判材料 `structural.parameters` 里：

| 状态 | 含义 |
| --- | --- |
| `kept` | 用户给的值原样出现在工具调用参数里 |
| `changed` | 用户给了值，工具调用里用的是别的值（路径同名不同目录；距离数值不同） |
| `unseen` | 评判材料里看不出 AI 实际用了什么 |

等第规则（规则试填、提示词、回复一致性检查共用同一条）：任一 `changed` → 不通过；全部 `kept` → 通过；没有 `changed` 但有 `unseen` → 无法判定；用户没给任何可核对的参数 → 无法判定。

用户**没给**、被 AI 自行补入的参数（默认输出路径、默认距离）不在这一项评，归**澄清**，没有 `defaulted` 状态。

已知局限：规则只比较数值和路径，不理解换算（米换成度会被记成 `changed`，并在需抽查点里提示）；坐标系只会得到 `kept` 或 `unseen`，因为分不清源坐标系和目标坐标系；字段名、分类取值等参数还没有覆盖。`judge` 回复里等第和 `parameters` 对不上时，不改写等第，只往需抽查点里追加一条。

## 退出码

- 0：写成了输出
- 1：用法或 JSON 错误
- 2：安全拒绝
- 3：拒绝覆盖已有结论
