# QD 端自动任务配置指南（其他 Agent 可复用）

> 生成日期：2026-11-17  
> 适用对象：接手 QuantLab 后需要**理解、复用或修改** QD 端定时自动任务的 Agent。  
> 本文件是配置指南，不是自动化任务定义的持久化副本；**本批次只写文档，不创建 / 修改 / 启用 / 停用 / 运行任何 Qoder 自动化任务**。

---

## 0. 先读这一段：真相源与证据边界

| 优先级 | 真相源 | 用来回答什么 |
| --- | --- | --- |
| 1 | `AGENTS.md` + 当前代码 | 硬红线、脚本入口、参数口径、验收方式 |
| 2 | `mcp__builtin__qoder_cron` 的 schema 与 `action=list` 回读 | **当前真实**自动任务：名称、cron、prompt、cwd、model、enabled、lastRunStatus |
| 3 | Windows 计划任务（`Register-ScheduledTask` 回读）与脚本产物 | 纯脚本层的真实调度与产物 |
| 4 | 本指南、`docs/rules/` 长文、`.qoder/repowiki/` 知识卡 | 可复用做法、事故教训、文档指针 |
| 5 | `docs/reports/定时任务迁移配置明细_WorkBuddy.md`、`specs/*prompt全文*.txt`、记忆文件、TRAE / WorkBuddy 快照 | **历史证据**，不可当现役配置照抄 |

必须守住四条边界：

1. **仓库没有 Qoder Automation DB 的完整副本。** 任务配置保存在 Qoder App 的本地任务库里，复用前一律先 `qoder_cron list` 回读；不要假设某个 `.md` / `.json` 就是全部现役任务。
2. **`session-failed` 不等于任务内容错误。** Qoder 自动化首跑曾整批出现 `lastError={"type":"session-failed"}`；关键业务动作必须压到 Windows 纯脚本层，Agent 只做解读 / 报告。
3. **「任务保存成功」或「run 已接受」不等于「工作已完成」。** 验收永远看产物（文件存在、字节数、内容、日志 TAG、`deploy.result`），不看 rc 与调度状态本身。
4. **历史迁移明细是快照。** `docs/reports/定时任务迁移配置明细_WorkBuddy.md` 明确写着「本预案尚未执行 / 不是已部署现状」；照搬前必须导出当前实际 prompt 逐条比对，否则会把已修好的缺陷复制回来。

权威优先规则见 `docs/rules/README.md`：`AGENTS.md` 与代码是权威源，`docs/rules/` 保存长事故、证据、历史正文和引用口径。

---

## 1. 两条主线，别混成一套

| 主线 | 入口 | 本质 | 典型用途 |
| --- | --- | --- | --- |
| **A. Qoder Desktop Automations** | `mcp__builtin__qoder_cron`（`list` / `add` / `update` / `remove` / `run` / `enable` / `disable`） | 由 Qoder 到点**新开 Agent 会话**执行一段自包含 prompt | 只读复核、报告解读、盘后对账、候选预生成、交易日门禁 |
| **B. QD CLI headless + Windows schtasks** | `qd_cli_run.ps1` / `de_guard_runner.ps1` / `.ps1` 包装脚本 + Windows 计划任务 | 由 Windows 到点跑**确定性脚本**，脚本内部再调一次 LLM 写报告 | DE guard、周报 / 因子设计、需要超时 / 产物 / 退出码硬护栏的 LLM 任务 |

硬规则：

- **同一目的的任务出现在 Qoder 与 Windows 两层调度时只留一层。** 先看 Windows 侧最近 N 天 `LastTaskResult` 与产物 mtime 是否真在推进，真在推进的那条留，另一条 disable；不要指望 parquet / CSV 整文件重写幂等。
- **下单动作必须在 QMT 内完成。** 信号可来自本地回环 `127.0.0.1`，不得访问公网、不得写策略侧文件、不得依赖 xtquant；文件桥已废。Qoder 侧现役下单相关任务基本都改成「只读复核 / 执行壳接管」。
- **关键路径脚本优先。** Agent 层有启动延迟；核心动作（换仓、对账、刷新、生成候选）全部下沉为纯 Python 脚本，模型卡住只影响报告层。
- **不要把 Qoder CLI 远程控制当成调度器。** 历史记忆中 `qoderclicn remote-control --directory D:\QuantLab` 是手机远程下发任务的 same-dir 通道，重启即失效、未持久化；涉及桌面 Agent / 团队模型配置由用户在界面点，助手只给对照表。

---

## 2. 开工前必读与前置条件

任何 Agent 复用本指南前，先完成：

1. 读 `AGENTS.md`（项目最高约束）、`.qoder/repowiki/zh/content/知识库导航.md`、`快速开始.md`、`全局控制台.md`「三、当前任务看板」、目标项目 `PROJECT_MEMORY.md`。
2. 读本指南 §3 / §4，并实际调用一次 `qoder_cron list`；把返回任务清单与本文 §7 快照对齐，发现差异以 live state 为准。
3. 读 `docs/rules/QMT与实盘红线.md`（模型降级条款、调度迁移、双调度去重）与 `docs/rules/项目治理与知识库.md`（QD CLI 引擎口径）。
4. 环境与命令口径：
   - 工作目录默认 `D:\QuantLab`；P16 任务多为 `D:\QuantLab\projects\Project_16_LightGBM股票大师`。
   - Python 用绝对路径 `C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe`（Agent 终端裸 `python` 可能 exit 9009）；文档 / provenance 工具用 `D:\Python311\python.exe`。
   - 飞书推送统一带 `LARK_SRC_TAG=[QD]`，经 `push_alert_card.py` / 桥接脚本；调用 lark-cli 必须经 `scripts/feishu_bridge/bridge.py` 的 `clean_env`。
   - QMT 产物 / 部署红线、资金池口径、交易版禁碰红线以 `AGENTS.md` 为准。
5. 安全前置：
   - **交易版 `D:\国金证券QMT交易端` 绝对禁止触碰**：不启动、不重启、不杀进程、不写 / 不覆盖其目录下任何文件、不读其配置与凭据、不纳入任何扫描或部署脚本。任何 `--qmt-dir`、任何按 `ExecutablePath` 过滤进程的脚本都必须显式排除该路径。
   - 凭据留在 Windows 凭据管理器，**禁止写入仓库 / 文档 / 日志**。
   - 真实下单类动作、`git push`、force push / `git reset --hard` / 删分支 / 删生产文件等不可逆动作，必须先确认。
   - `git commit` 按项目规则可直接做，但**最终提交只 stage 本批次自己的文件**；其他会话的 P16 / P23 / P22 runtime churn 不得 stage 或回滚。

---

## 3. 主线 A：Qoder Desktop Automations 配置

### 3.1 先决定 local 还是 cloud，不得从设备推断

| 判断 | 选择 |
| --- | --- |
| 需要仓库文件、固定 cwd、本地 Python / PowerShell / QD CLI、MCP connectors、权限模式、当前会话模型继承 | **local** |
| 纯提醒 / 纯云端问答，不需要本地文件与工具 | **cloud** |

红线：

- **Cloud add 必须显式 `location=cloud`**；cloud 只保存 prompt 与 schedule 到云端默认环境，**不继承**本地 workspace、文件、工具、plugins、connectors、permissions 或当前会话模型。
- cloud 不可用时说明原因，**不得静默改创建 local 任务充数**。
- cloud 创建前：询问所有未解析模板变量，展示 proposed `location` / `schedule` / `prompt` / `outputMode`，并取得用户确认。
- `qoder_cron` 目前只管理**现有 local task IDs**；cloud 任务 ID 不能传给 `update` / `remove` / `run` / `enable` / `disable`。
- 执行位置创建后不能修改；要换 workspace / directory 必须新建任务，**不要试图 patch cwd**。

### 3.2 字段表（add / update 与 list 返回字段名不同）

`action` 枚举：`list`、`add`、`update`、`remove`、`run`、`enable`、`disable`。

**add 的 `job` 字段**

| 字段 | 含义 / 约束 |
| --- | --- |
| `name` | 1–100 字符，必填。建议带时点与「只读 / 已停用」语义 |
| `schedule` | 必填，三选一：`at`（一次性绝对 ISO-8601）、`every`（间隔 ≥ 60000ms）、`cron`（五字段 + 显式 IANA timezone，本项目用 `Asia/Shanghai`） |
| `prompt` | 1–200000 字符，必填，**必须自包含**；执行会话不继承当前对话，也不要让未来运行再次创建自己 |
| `model` | local 可选；不传则继承当前会话模型。若要指定，先用 `manage_app_setting` 的 `getModels` 取精确 `modelKey`，**禁止从 display name / provider ID 推断** |
| `cwd` | 不配 `workspaceId` 时表示目录 scope；创建后不可改 |
| `workspaceId` | 工作区 scope；与 cwd 二选一使用，创建后不可改 |
| `expiresAt` | 绝对 ISO-8601；`update` 传 `null` 可清除 |
| `outputMode` | `independent`（每次运行新建会话，默认）/ `merged`（复用任务当前执行会话） |
| `executionAuthorization` | `true` = Full Access / bypassPermissions；`false` = Auto Approval / auto |
| `deleteAfterRun` | 仅一次性 `at` 任务可用 |

**update 的 `patch` 字段**：`name`、`schedule`、`prompt`、`model`、`expiresAt`（或 `null`）、`outputMode`、`executionAuthorization`、`deleteAfterRun`。**不能改执行位置**（cwd / workspaceId / location）。

**cloud add 额外约束**：省略 `model`、`cwd`、`workspaceId`、`executionAuthorization`、`deleteAfterRun`、`expiresAt`；支持 one-time、间隔 ≥ 60 分钟、五字段 cron + timezone；`outputMode` 默认 `independent`。

**`list` 返回字段（回读用，不是 add 入参）**：任务 ID、`name`、`trigger.schedule`、`instruction.text`、`executionScope` / cwd、`model`、`executionPolicy.permissionMode`、`outputMode`、`enabled`、`pauseReason`、`lastRunStatus`、`lastError`、`lastDurationMs`、`revision`、`agentId`。

### 3.3 创建 / 更新 SOP

1. **先 `list`**：按名称 / cron / prompt 关键词查重；存在匹配任务优先 `update`，不要新建重复任务。
2. 明确 local / cloud，并把差异讲清楚（见 §3.1）。
3. 解析时间：先取当前日期 / 时间 / 时区；`at` / `expiresAt` 用绝对 ISO-8601；cron 显式写 `Asia/Shanghai`；**不从用户语言推断时区**。
4. 写 prompt：按 §5 模板，自包含、含模型降级条款、含硬约束、含 `[QD]` 来源标记。
5. local 任务若指定模型，先 `getModels` 取 `modelKey`；不指定就省略，让任务继承当前会话模型。
6. 调用 `add` / `update` 后**再 `list` 回读**：核对名称、cron、prompt、cwd、model、enabled、outputMode。
7. 汇报模型时：本地任务按返回的 `task.model` 说「保存的模型」；cloud 创建只返回 ID，**不要声称保存了某模型**，也不要从模型名推断价格。
8. `run` 是立即触发，不等待结果；**saved task / accepted run 不是完成证据**，按 §9 验产物。
9. 改被计划任务调用的脚本前，先落该任务停机开关，再改、跑回归、删开关、看下一槽日志；没有开关机制的脚本先补第 0 条护栏。
10. 收尾更新 `全局控制台.md`「三、当前任务看板」；涉及新机制 / 路径 / 环境 / 定时任务 / 策略状态变更，同步 `.qoder/repowiki/`，并跑 provenance `lint --cutoff <日期> --strict` + `check` 双 rc=0。

### 3.4 停用任务也要有防误启用 prompt

当前清单里 `P16 融合换仓 (09:52)`、`P16 融合日终对账 (15:50)` 已停用 / 搁置，但 prompt 仍写死「误触发只只读确认搁置状态并记录一行日志后结束，绝不执行 `--live` / `--plan-only` / 下单 / 改仓 / 写账本」。这是正确做法：**停用不是删除，in-prompt 硬约束是最后一道闸**。

另外 `Tushare moneyflow 每日刷新` 也是 disabled，且它的 prompt 是早期版本，**未带完整模型降级条款**。重新启用任何历史 disabled 任务前，必须按 §5 模板补齐，不能直接 `enable`。

---

## 4. 主线 B：QD CLI headless + Windows schtasks 配置

### 4.1 唯一通用执行层：`qd_cli_run.ps1`

路径：`projects/Project_16_LightGBM股票大师/qd_cli_run.ps1`。**新任务一律调这一层，不要再直拼 QD CLI 命令行**。唯一例外是 `research_factor_mining/factor_design_weekend.ps1`：它有自建 .NET Process 50 分钟超时 / 产物 / 退出码框架（26 项分支回归依赖其锚点），保留直拼但已同步补齐版本钉死、clean_env、模型回退检测与停机开关；**不要照抄它当新模板**。

参数：

| 参数 | 默认值 / 说明 |
| --- | --- |
| `-PromptFile` | 必填，UTF-8 任务书文件；中文 / 长 prompt 走文件，命令行消息只传 ASCII 路径 |
| `-OutFile` | 必填，报告输出路径 |
| `-WorkDir` | `D:\QuantLab` |
| `-Model` | `GLM-5.3-Flash`（**只有这个写法生效**） |
| `-TimeoutMinutes` | 30 |
| `-MinOutputBytes` | 300；产物存在且 > 300B 才算成功 |
| `-LogFile` | 独立 UTF-8 日志；不要混进 PowerShell 5.1 的 UTF-16LE 主日志 |
| `-CliPath` | `C:\Users\Administrator\.qoder-cn\bin\qoderclicn\qoderclicn-1.1.80.exe` |
| `-ExpectedVersion` | `1.1.80` |

调用示例：

```powershell
& "D:\QuantLab\projects\Project_16_LightGBM股票大师\qd_cli_run.ps1" `
    -PromptFile "D:\QuantLab\projects\Project_16_LightGBM股票大师\specs\guard_task.md" `
    -OutFile   "D:\QuantLab\projects\Project_16_LightGBM股票大师\results\guard_report.md" `
    -WorkDir   "D:\QuantLab" `
    -Model     "GLM-5.3-Flash" `
    -TimeoutMinutes 30 `
    -LogFile   "D:\QuantLab\projects\Project_16_LightGBM股票大师\results\guard_report.qd.log"
```

内部固定动作：

- 版本自检 `--version`，不符即 `exit 3`。
- `-p --no-session-persistence -m "GLM-5.3-Flash" -w <WorkDir> --permission-mode accept_edits -o text`，任务书走文件。
- `clean_env`：用 `.NET ProcessStartInfo.Environment.Remove` 清 8 个变量：`QODER_AGENT_SDK_DAEMON`、`QODER_AGENT_SDK_ENTRYPOINT`、`QODER_AGENT_SDK_VERSION`、`QODER_SDK_AUTH_PAYLOAD_FILE`、`QODER_SDK_CUSTOM_BASE_URL_BYOK`、`QODER_WORKER_RUNTIME_ASSET_ROOT`、`QODERCN_SESSION_TYPE`、`QODER_SEARCH_HOST_PID`。
- 超时轮询 + 异步排空 stdout / stderr，避免 `ReadToEnd` 与轮询互斥死锁。
- 模型静默回退检测：stderr 命中 `not available right now` / `using "auto" instead` 即 `exit 4`。
- 产物校验：`rc=0` 不等于报告写出来；文件缺失或 ≤ 300B 即 `exit 5`。

退出码：`0` 成功 / `2` 参数错 / `3` CLI 版本不符 / `4` 模型未生效 / `5` 产物未落盘或为空 / `6` 超时 / `7` CLI 进程异常。

### 4.2 包装脚本范例：`de_guard_runner.ps1`

`projects/Project_16_LightGBM股票大师/de_guard_runner.ps1` 覆盖 5 个 Mode（`health` / `reconcile` / `nightly` / `data` / `intraday`），可复用的机制：

- 默认引擎 = `qd_cli_run.ps1`；落 `data/schedules/de_engine_deveco` 一键回退 deveco。
- 停机开关 `data/schedules/de_guard_off`：存在则整轮 `exit 0`，位置在任何业务动作之前。
- prompt 文件用 `[System.IO.File]::WriteAllText(..., New-Object System.Text.UTF8Encoding($false))` 写 **UTF-8 无 BOM**。
- 引擎 rc 透传；成功和失败都**不推「只有路径 / 退出码」的空壳飞书卡**，报告 md、日志、任务 rc 承担可见性。
- QD CLI 日志独立写 `<outFile>.qd.log`，避免 PowerShell `*>>` 的 UTF-16LE 主日志花屏。

其他现役开关：`data/schedules/de_report_off`、`data/schedules/factor_design_off`。

### 4.3 Windows 计划任务注册规则

- 含中文 `.ps1` 脚本必须**恰好 1 个 UTF-8 BOM**；PowerShell 5.1 对无 BOM 按 ANSI / GBK 解码会吞引号，多重 BOM 会在 `param(` 处崩。编辑后必须字节级复核：

```python
p = r"D:\QuantLab\...\wrapper.ps1"
b = open(p, "rb").read()
n = 0
while b[n:n + 3] == b"\xef\xbb\xbf":
    n += 3
assert n // 3 == 1, n // 3
```

- 注册 / 重建含中文路径任务必须用 `Register-ScheduledTask` / `Set-ScheduledTask` + `New-ScheduledTaskAction` 对象方式，**禁止 XML / schtasks 字符串拼接**。注册后回读 `Actions.Arguments`、`Principal.LogonType`、`RunLevel`。
- 默认 `S4U`；**凡会拉起 / 重启 GUI QMT 客户端的任务必须 `Interactive` + `Highest`**。
- `-WindowStyle Hidden` 在本机是假隐藏；Interactive 任务必须经 `D:\Python311\pythonw.exe scripts\run_hidden.py` 启动，退出码透传、stdout 仍进日志、GUI 子进程照常出窗。
- 不用 `Start-Process -PassThru` 读退出码：本机实测无 `-Wait` 时 `.ExitCode` 恒为 `$null`；用 `.NET Process` 直连 + 异步排空 + 轮询。
- 定时任务 message / prompt 必须带模型降级条款；核心动作优先脚本化，模型异常不重复已完成动作。

### 4.4 成本与账号口径

- QD CLI 账号与 Qoder 桌面账号不共享，凭据本地持久、无需每次 login；**单次 headless 消耗 Qoder 额度**，别把没人看的旧口径报告迁过来白烧额度。
- CLI 版本钉死 `1.1.80`：`1.1.81 -p` 会返回 `sdk_worker_removed` 且 `rc=0` 假成功。官方修好后只改 `qd_cli_run.ps1` 的 `-CliPath` / `-ExpectedVersion` 两处默认值或调用方传参，不必逐个改脚本。

---

## 5. Prompt 模板（可直接复制）

### 5.1 通用模板

```text
你是 <任务名> 自动执行助手（<cron 中文说明>，时区 Asia/Shanghai）。
本轮运行日期按 <当日/次日> 口径判断；交易日一律用 <is_trade_day.py 路径> --json 的输出，不得自造日历，不得用其他行情源重算 T 档。

【工作目录与环境】
- cwd：<绝对路径>
- Python：<绝对 python.exe 路径>
- 飞书推送来源标记：LARK_SRC_TAG=[QD]
- 现行架构：<一句话写清执行壳 / hub 路由 / 窗口 / 唯一生产者；复核任务写明「本任务不下单」>

【允许读取的文件 / 命令】
- <逐条列白名单；写「除此之外不读」>
- <若涉及 QMT 日志，写明「按模型名精确过滤」，例如 STRATEGY_P16_G2_EXEC>

【唯一允许写入 / 输出】
- 只读任务：不写任何文件，只输出摘要（必要时推一张飞书卡）。
- 需产报告的任务：只允许写 <唯一路径>；不得重写计划 / 账本 / 配置 / 源码。

【执行步骤】
1. <交易日门禁 / 幂等前置检查；已存在且非空则直接结束>
2. <只读脚本，给绝对路径与参数>
3. <核对产物存在、内容、行数 / TAG>
4. <输出摘要；仅在异常时推告警卡，写明标题与 level>
5. 完成后直接结束，不询问、不自我调度、不重复执行已完成动作。

【硬约束】
- 禁止 --live、禁止 --plan-only、禁止真实下单 / 改仓 / 撤单 / 写账本 / 重新生成或改写计划。
- 禁止修改任何源码、配置、知识卡、看板文件；禁止 git commit / push；禁止创建 / 修改 / 启用 / 停用自动任务。
- 禁止访问公网、禁止写策略侧文件、禁止依赖 xtquant；下单动作只能在 QMT 内完成。
- 禁止读取或触碰交易版目录及其配置与凭据；凭据不得进入仓库 / 文档 / 日志。
- 数据缺失如实标注「未取到 / 单源结论（仅 astock）」，不得用 0、空仓、默认值冒充真相。
- 同类动作最多一次；已完成步骤不因重试重复执行。

【推送口径】
- LARK_SRC_TAG=[QD]；<写明本任务是否为某张卡 / 某份 json 的唯一生产者，避免双推>。

【模型降级条款（必须保留）】
执行中若遇模型响应卡顿 / 超时 / 工具调用异常：①任一步工具调用超时或报错先重试 1 次（间隔 10 秒）；②重试仍失败且已完成步骤可独立交付，则跳过未开始步骤直接结束，并记录 "[MODEL-DEGRADE] 步骤N未执行"；③绝不因模型异常重复执行已完成动作（不重复下单 / 推告警 / 写文件 / 跑脚本）；④结束前用 push_alert_card.py 推「<任务名> 模型降级执行」人工核对卡（推送失败仅记录）。
真实下单类任务额外约束：模型异常发生在下单前则宁可不买也绝不冒险下单；发生在下单后绝不重复下单，如实记录并告警人工核对。
```

### 5.2 已停用 / 已搁置任务模板

```text
【状态】本任务已停用 / 已搁置（<原因与日期>）。
若被误触发，只做以下动作：确认搁置状态、记录一行日志、立即结束。
绝不执行后续业务步骤；绝不运行 --live / --plan-only / 对账脚本；绝不下单 / 改仓 / 写账本 / 推盘后总览卡。
```

### 5.3 写模板时的六个必检项

1. 自包含：不引用「上面那条消息」「当前会话」。
2. 交易日 / 日期口径写死，不靠模型推断。
3. 白名单读取 + 唯一输出，二者缺一不可。
4. 模型降级条款完整复制，不缩写。
5. `[QD]` 来源标记与唯一生产者边界写清。
6. 硬约束里包含「禁止 commit / 禁止改自动任务 / 禁止碰交易版 / 禁止凭据入库」。

---

## 6. QD CLI 委派任务书（prompt 文件）补充结构

`qd_cli_run.ps1` 的 `-PromptFile` 是 UTF-8 文件，命令行消息只传 ASCII 路径。任务书正文建议按 `factor_design_weekend.ps1` 的历史结构组织，但**不要把它的旧结论当权威**：

1. 角色、日期、工作目录、输出路径。
2. 允许读取文件清单 / 允许检索范围。
3. 背景与已证伪结论（明确「不要引用旧口径数字」）。
4. 执行步骤与判定口径。
5. 写作要求（带「模型 + 信号层 / 指标 + 口径」，禁止裸报特征数 / 年化）。
6. 唯一允许写入文件。
7. 禁止编造、禁止修改其他文件、禁止 commit。
8. 完成后直接结束，不询问。

验收看 `-OutFile` 存在且 > 300B；`rc=0` 不能单独作为成功判据。

---

## 7. 当前 live 任务快照（2026-11-17 `qoder_cron list`）

> 以下只是**快照**。任务 ID、prompt、enabled 状态随时可能变；复用前重新 `list`，不要按此表直接 `enable` / `update`。
> 共性：8 条均为 Qoder 本地任务、`model=gfmodel`、`executionPolicy.permissionMode=auto`、`outputMode=independent`、cron 时区 `Asia/Shanghai`；5 条 enabled、3 条 disabled。

| 任务 | cron | 状态 | 性质 / 边界 |
| --- | --- | --- | --- |
| `P16 候选预生成 (09:15)` | `15 9 * * 1,2,3,4,5` | enabled | 先 `is_trade_day.py`；`deploy_predict.py --model v3 --top-k 10` 生成主候选；幂等检查，不推飞书、不生成 `selection_full`；失败不阻塞 09:38 |
| `P16 集合竞价预判 (09:25)｜只读` | `25 9 * * 1,2,3,4,5` | enabled | 只读候选 / 数据源降级链；唯一写入是 `data/real/` 下 md；推摘要卡；绝不下单 / 改仓 / 写交易账本 |
| `P16 V1.3 复核报告 (09:38)｜不下单（执行壳接管）` | `38 9 * * 1,2,3,4,5` | enabled | 只读复核；V1.3 下单由 QMT 内置执行壳 `STRATEGY_P16_V13_EXEC` 完成，hub `/signal/v13`，窗口 09:46–09:56；禁止 `review_full.py --date` / `--plan-only` / 修改文件 / commit |
| `P16 G2换仓复核 (09:50)｜只读（执行壳接管）` | `50 9 * * 1-5` | enabled | 09:50 是复核时点不是下单时点；G2 只在 `STRATEGY_P16_G2_EXEC` 下单，hub `/signal/g2`，窗口 09:50–09:58；只读计划 json，按模型名精确过滤 `FormulaOutput`；`--live` 与接管闸直接 ABORT |
| `P16 G2日终对账 (15:45)` | `45 15 * * 1,2,3,4,5` | enabled | `reconcile_g2_<date>.json` **唯一生产者**；16:50 Windows `p16_close_report.py` 是盘后总览卡唯一推送方，本任务不推盘后总览卡；绝不触碰 V1.3 账本 |
| `Tushare moneyflow 每日刷新 (P16 F2主源)` | `30 19 * * *` | disabled | 早期 prompt，未带完整模型降级条款；重新启用前必须按 §5 补齐 |
| `P16 融合换仓 (09:52)｜已搁置·勿启用` | `52 9 * * 1-5` | disabled | ENS 已搁置；误触发只确认状态并记录日志；`lastError={"type":"session-failed"}` 不是内容失败 |
| `P16 融合日终对账 (15:50)｜已搁置·勿启用` | `50 15 * * 1,2,3,4,5` | disabled | 不跑 `reconcile_ens.py`、不推飞书、不写账本 |

执行位置：本次快照里 `Tushare moneyflow` 的 cwd 为 `D:\QuantLab`，09:38 / 09:50 复核任务为 `projects/Project_16_LightGBM股票大师`；其余任务的具体 cwd 以 `list` 回读为准。执行位置创建后不可改，换目录必须新建任务。

从这张表能复用的**不是 prompt 全文**，而是三条纪律：

- 只读复核任务照样写死「禁止 `--live` / 禁止改仓 / 禁止 commit」。
- 每个产物 / 每张卡只留一个生产者，避免双推和双写。
- 停用任务保留防误启用硬约束。

---

## 8. 验收清单

### A. Qoder Automations

- [ ] `qoder_cron list` 回读：名称、cron + timezone、prompt、cwd / executionScope、enabled、outputMode 与预期一致。
- [ ] 本地任务模型按返回 `task.model` 记录；cloud 创建只记录 ID，不臆报模型。
- [ ] prompt 自包含、含模型降级条款、含 `[QD]`、含硬约束；停用任务含防误启用段。
- [ ] 无同名 / 同 cron / 同目的的 Qoder + Windows 双调度。
- [ ] `lastRunStatus` / `lastError` 只作调度层状态；业务完成另看产物 mtime 与内容。
- [ ] 不用 `*.mark` / `*.done` 痕迹当成功判据。

### B. QD CLI / Windows 脚本层

- [ ] `-OutFile` 存在且 > 300B；退出码按 §4.1 的 0/2/3/4/5/6/7 解释。
- [ ] stderr 无 `not available right now` / `using "auto" instead`；CLI 版本为 `1.1.80`。
- [ ] 8 个 `QODER_AGENT_SDK_*` / runtime 变量已在子进程清除。
- [ ] 含中文 `.ps1` 开头连续 BOM 恰好 1 个；`ParseFile` 无语法错误。
- [ ] 停机开关按预期存在 / 删除；生产目录前后快照零副作用。
- [ ] 成功分支真跑过一次；任一替换匹配不到即 `AssertionError`，不许「成功分支从未执行」。
- [ ] 主日志（UTF-16LE）与 QD CLI 独立日志（UTF-8）分开，无花屏。

### C. QMT 运行态（仅在任务涉及部署 / 执行壳时）

- [ ] 夜间闭环 PASS 只认 `results/qmt_nightly/latest.json` 的 `deploy.result=PASS` 且 `dry_run=false`；演练标记 / `REHEARSAL_*` 不算成功。
- [ ] 判断代码是否生效只认当天 `FormulaOutput` 中**按模型名精确过滤**的最后一条 `INIT BUILD_TAG=`；`--no-restart` 只落盘不加载，不能判生效。
- [ ] `check_running_tag.py` 复核 `disk == running`；`--qmt-dir` / 进程过滤显式排除交易版。
- [ ] 下单时段闸、窗口、remark 归属、资金池校验按 `AGENTS.md` 复核。

### D. 文档与 Git 收尾

- [ ] `全局控制台.md`「三、当前任务看板」已更新；涉及知识库时同步 `.qoder/repowiki/`。
- [ ] `D:\Python311\python.exe scripts/repowiki_provenance.py lint --cutoff <YYYY-MM-DD> --strict` 与 `check` 双 rc=0；`.provenance/lock.json` 不得手改。
- [ ] `git status --short` 复核，只 stage 本批次文件；不 stage / 不回滚其他会话 runtime churn。
- [ ] 直接 `git commit`，**不 push**；汇报「完成状态 + commit hash + 验证结果 + 遗留尾巴」，并区分本任务相关与无关历史遗留。

---

## 9. 常见坑速查

| 坑 | 表现 | 正确做法 |
| --- | --- | --- |
| QD CLI 1.1.81 | `-p` 返回 `sdk_worker_removed` 且 **rc=0 假成功** | 钉 1.1.80 + 版本自检 + 产物校验 |
| 模型名写错 | displayName / routing key 静默回退 `auto` 且 rc=0 | 只用 `-m "GLM-5.3-Flash"`；检测 stderr 并 fail-loud |
| SDK 环境污染 | 桌面会话派生子进程被误判 SDK worker（`sdk_invalid_args`） | `clean_env` 清 8 个变量 |
| `--tools ""` | PowerShell 传空串被吞，rc=42 | 不传 `--tools`，用 `--permission-mode accept_edits` + prompt 硬约束 |
| 中文长 prompt 走 argv | 长度压力 + 引号转义炸裂 | UTF-8 任务书文件，命令行只传 ASCII 路径 |
| PowerShell 5.1 主日志 | `*>>` 写 UTF-16LE，QD CLI 日志混入后花屏 | QD CLI 独立 UTF-8 日志 |
| `.ps1` 丢 / 多 BOM | `param(` 解析崩、中文吞引号 | 字节级校验「开头连续 BOM 恰好 1」 |
| `Start-Process -PassThru` | 无 `-Wait` 时 `.ExitCode` 恒 `$null` | `.NET Process` 直连 + 异步排空 |
| `ReadToEnd` + 超时轮询 | 互斥死锁 | 异步排空 stdout / stderr，按间隔轮询 `HasExited` |
| Agent 启动延迟 | 09:15 任务未必 09:15 整开跑 | 关键动作压到 Windows 纯脚本层，Agent 只解读 |
| `session-failed` | Qoder 首跑整批 failed | 不等于任务内容错误；看产物与 Windows 层日志 |
| TRAE 云端调度 | 本机 0 进程也会跑 | 判断是否停用看次日 `*.trae_note.json` 等产物，不看进程 |
| 双调度器 | 同一目的两层都开 → 双下单 / 双写 | 看 `LastTaskResult` + 产物 mtime，只留真在推进的一层 |
| cloud 任务 | 以为继承 cwd / 工具 / 模型 / 权限 | cloud 什么都不继承；cloud ID 也不能给本地管理 action |
| 执行位置不可改 | 想 patch cwd 换目录 | 新建任务，别 patch |
| Qoder Desktop Team | 监督批准通道不稳定 | 桌面 Agent / 团队模型配置由用户在界面点，助手给对照表 |
| 历史 prompt 全文 | 旧口径、旧任务 ID、旧文件桥 | 只作证据；现役以 `qoder_cron list` + 当前代码为准 |
| 额度 | headless 每次消耗 Qoder 额度 | 别迁没人看的旧口径报告 |
| 空壳告警 | 成功 / 失败都推「只有路径 + rc」的卡 | 报告 md、日志、rc 承担可见性；只有异常推卡 |
| 旧 `*.mark` / `*.done` | 以为任务成功 | 定时链跳过 / 成功判据必须用最近一次真实运行结论 |

---

## 10. 安全红线（复用时必须原样保留）

1. **交易版绝对禁止触碰**：不启动、不重启、不杀进程、不写 / 不覆盖其目录下任何文件、不读其配置与凭据、不纳入任何扫描或部署脚本。主号 / 沙箱都是模拟盘，交易版才是真钱账户。
2. 下单动作必须在 QMT 内完成；信号可来自本地回环 `127.0.0.1`，不得访问公网、不得写策略侧文件、不得依赖 xtquant。hub 单实例监听 58610，按 `/signal/g2`、`/signal/g2sbx`、`/signal/v13` 区分路由。
3. 凭据留在 Windows 凭据管理器，禁止写入仓库 / 文档 / 日志。
4. QMT 产物必须 GBK 编码、无 BOM、首行 `# coding=gbk`、Python 3.12 兼容（2026-11-28 校正，原 3.6.8 要求作废）；改源文件后重新构建，不手工长期维护产物重复逻辑。
5. 真实下单类动作、`git push`、force push / `git reset --hard` / 删分支 / 删生产文件等不可逆动作必须先确认；`git commit` 按项目规则可直接做。
6. 「没有信号」绝不等于「清仓 / 空仓」；账号不可读不等于空仓；未登录故障期间外部腿 `[ABORT]` 是 fail-safe，不重试、不换通道。
7. 定时任务 message / prompt 必须带模型降级条款；核心交易类任务必须引用已就绪脚本，不让模型自主推理下单。
8. 大盘风控 T 档只读 `market_tier.py` 输出的 tier 作为 `--top` 参数，禁止用其他行情源自行重算 T 值。
9. 最终提交只 stage 本批次自己的文件；其他会话的 P16 / P23 / P22 runtime churn 不得 stage 或回滚。

---

## 11. 证据与历史索引

| 文件 | 作用 | 口径 |
| --- | --- | --- |
| `AGENTS.md` | 当前权威硬规则 | 权威 |
| `docs/rules/README.md` | 规则文档索引与权威源说明 | 权威 |
| `docs/rules/项目治理与知识库.md` | QD CLI 引擎口径、DE 委派规范、历史坑 | 规则正文 |
| `docs/rules/QMT与实盘红线.md` | 模型降级条款、调度迁移、双调度去重、QMT 红线 | 规则正文 |
| `projects/Project_16_LightGBM股票大师/qd_cli_run.ps1` | 唯一通用 QD CLI 执行层 | 代码权威 |
| `projects/Project_16_LightGBM股票大师/de_guard_runner.ps1` | 默认引擎 / 回退 / 停机开关 / UTF-8 prompt 生成 | 代码权威 |
| `projects/Project_16_LightGBM股票大师/_test_qd_cli_migration.py` | L1–L5 / G1–G6 分支矩阵回归 | 代码权威 |
| `research_factor_mining/factor_design_weekend.ps1` | 唯一保留直拼 CLI 的例外（自建 50 分钟框架） | 代码权威 |
| `.qoder/repowiki/zh/content/知识库导航.md` | 知识中心入口与本指南指针 | 知识沉淀 |
| `docs/reports/定时任务迁移配置明细_WorkBuddy.md` | 14 个 TRAE / WorkBuddy 任务迁移预案 | **历史快照，非现役** |
| `projects/Project_16_LightGBM股票大师/specs/*prompt全文*.txt` | 历史 prompt 模板 | **历史快照** |
| `docs/rules/AGENTS历史正文_20261113.md` | 瘦身前 `AGENTS.md` 全文 | **历史快照** |

---

## 12. 最小复用清单

新接一个 QD 自动任务，按这个顺序做，不要跳步：

1. 读 `AGENTS.md`、知识库导航、快速开始、当前看板、`PROJECT_MEMORY.md`。
2. `qoder_cron list` 回读，确认任务是否已存在、local / cloud、enabled、cwd、prompt。
3. 判断它属于主线 A 还是主线 B；若两层重复，先裁决留哪一层。
4. 按 §5 模板改写 prompt，补齐降级条款、`[QD]`、白名单、唯一输出、硬约束。
5. 若要 local 指定模型，先 `getModels` 取精确 `modelKey`；cloud 创建先展示方案并取得确认。
6. 创建 / 更新后再 `list` 回读；`run` 不等待，验产物不验 rc。
7. 若调 QD CLI，走 `qd_cli_run.ps1`；检查 1.1.80、clean_env、模型、>300B、退出码。
8. 若动 Windows `.ps1`，先落停机开关，改完校验 BOM=1、跑回归、删开关、看下一槽日志。
9. 按 §8 验收；涉及 repowiki 就跑 provenance `lint` / `check` 双 rc=0。
10. 更新看板，只 stage 本批次文件，commit，不 push；汇报 commit hash、验证结果、遗留尾巴。
