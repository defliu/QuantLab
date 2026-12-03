# coding: utf-8
# ============================================================
# 项目16 LightGBM股票大师 · 定时任务调度器
# 用法:
#   powershell -NoProfile -ExecutionPolicy Bypass -File run_scheduled.ps1 -Mode daily
#   powershell -NoProfile -ExecutionPolicy Bypass -File run_scheduled.ps1 -Mode monitor           # 只读监控（默认，仅预警）
#   powershell -NoProfile -ExecutionPolicy Bypass -File run_scheduled.ps1 -Mode monitor -AutoSell # 外部自动卖出（与内置风控双跑，谨慎）
#   powershell -NoProfile -ExecutionPolicy Bypass -File run_scheduled.ps1 -Mode retrain
#   powershell -NoProfile -ExecutionPolicy Bypass -File run_scheduled.ps1 -Mode factor
# 日志输出到: <项目>/data/schedules/<mode>_<时间戳>.log
# 各模式对应 WORKFLOW_DEPLOY.md 第九节规划:
#   daily   = 盘后增量+选股 (交易日 16:30)
#   monitor = 午间盯盘快照   (交易日 13:00)
#   retrain = 周更重训       (周一 17:00)
#   factor  = 月度因子监控   (每月1日 20:00)
# ============================================================
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("daily", "monitor", "retrain", "factor")]
    [string]$Mode,
    [switch]$AutoSell
)
$ErrorActionPreference = "Continue"
# ---- 停机开关护栏（AGENTS §9「编辑被计划任务调用的脚本前先落开关」；T-20261115-002 补，为第二批权益账本滚动铺路）----
# 用法：编辑 daily 链路（strategy_capital.py / reconcile_trades.py 等）前，创建空文件
#   D:\QuantLab\projects\Project_16_LightGBM股票大师\data\schedules\run_scheduled_daily_off
# 改完 → 跑回归 → 删开关 → 看下一槽日志。开关存在时本轮整轮跳过，exit 0 不算失败。
# ⚠️ 2026-11-15 立护栏时【未创建该 off 文件】：周一 11-16 16:30 quant_daily_update
#    是正常生产任务（盘后增量+面板刷新+次日候选），绝不能因护栏而跳过。
#    只加「能力」不「激活」；真正改第二批代码时才落开关。
$offSwitch = Join-Path (Join-Path (Join-Path $PSScriptRoot "data") "schedules") "run_scheduled_daily_off"
if ($Mode -eq 'daily' -and (Test-Path $offSwitch)) {
    Write-Host "[STOP] daily 停机开关存在（$offSwitch）——本轮整轮跳过（AGENTS §9）"
    exit 0
}
# Python 子进程 stdout 统一 UTF-8，防 GBK 控制台对 ✅ 等字符 UnicodeEncodeError（2026-08-28 daily 链路 3 处崩溃根因）
$env:PYTHONIOENCODING = "utf-8"
# 配套：PowerShell 侧解码也必须 UTF-8，否则 Run-Py 用管道把 Python 的 UTF-8 输出交给 Log 时
# 会按 GBK（中文 Windows 默认 [Console]::OutputEncoding）解码，中文日志落成乱码
# （2026-08-31 发现：retrain_20260831 日志全篇乱码，导致周更结果不可读，只能靠猜）
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

# ---- 项目路径 ----
$proj = Split-Path -Parent $MyInvocation.MyCommand.Path
$dataDir = Join-Path $proj "data"
$logDir = Join-Path $dataDir "schedules"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$log = Join-Path $logDir "$Mode`_$stamp.log"

# ---- 日志函数（先定义，供后续 Python 选择段使用）----
function Log($m) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $m"
    Write-Host $line
    Add-Content -Path $log -Value $line -Encoding UTF8
}

# ---- 飞书通知（2026-09-15，T-20260903-027 延续：诚哥要求"失败成功都飞书通知"）----
# 复用 qmt_bridge_client.notify_feishu（g2_config.LARK_CLI/FEISHU_OPEN_ID 已配置）；$py 在 L62 赋值，
# 本函数只在脚本流程中调用（$py 必已就绪）；任何异常静默（通知失败不影响任务本身）。
function Notify-Feishu($msg) {
    try {
        $env:P16_ALERT_MSG = $msg
        & $py -c "import os,sys; sys.path.insert(0, r'D:\QuantLab\projects\Project_16_LightGBM股票大师'); from qmt_bridge_client import notify_feishu; notify_feishu(os.environ.get('P16_ALERT_MSG',''))" 2>&1 | Out-Null
    } catch { }
}

# ---- Python 解释器（优先 miniqmt venv，但必须带 numpy/lightgbm；否则回退 PATH / 内置）----
# T-20261012-001：候选顺序修正。原实现只看 `Get-Command python` + $FALLBACK_PY，
# 而本机 python=WindowsApps 商店桩（退出码 9009）、$FALLBACK_PY 缺 encodings 已损坏，
# 两者均测不过 → Get-GoodPy 返回 null → 09:45 换仓任务直接 exit 1（2026-10-12 实证：
# monitor_20261012_094502.log 全程仅一行"未找到带 numpy/lightgbm 的 Python"）。
# 唯一实测可用的解释器是 miniqmt venv（与全部 *_guard.ps1 一致），故列为首选。
# 2026-11-30（T-20261130-003）：`...\.workbuddy\binaries\python` 整树在 11-28 17:40~11-29 01:00
# 之间被删，上面这条首选变成死路径 → 16:30 daily / 17:30 retrain 连续两槽
# `!! 未找到带 numpy, lightgbm 的 Python` RC=1，面板停在 11-27。新首选改为 p16_chain venv
# （实测 2026-11-30：Python 3.11.15 + numpy 2.4.6 + lightgbm 4.6.0 + pandas 3.0.5 + scipy 1.17.1
#  + pyarrow 25.0.1 + tushare 1.4.29；retrain 另需 optuna，已同批安装 optuna 5.1.0 + optuna-integration）。
$PRIMARY_PY = "D:\venvs\p16_chain\Scripts\python.exe"
$MINIQMT_PY = "C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe"  # 已删，仅留作历史回退
$FALLBACK_PY = "C:\Users\Administrator\AppData\Roaming\TRAE SOLO CN\ModularData\ai-agent\vm\tools\python\python.exe"
# T-20261013-002：retrain 模式调用 train_optuna.py，额外依赖 optuna；若探针只测
# numpy/lightgbm，则缺 optuna 的解释器会被判为"可用"，运行到 train_optuna 才崩溃
# （2026-10-12 17:00 周更静默断链即此因）。故按模式收紧探针：
# 所有模式要求 numpy/lightgbm；retrain 额外要求 optuna。
$REQUIRED_IMPORTS = "numpy, lightgbm"
# 2026-11-30（T-20261130-003）：探针从「能 import optuna」升级为「能 import 真正用到的符号」。
# 实测教训：p16_chain 装好 optuna 5.1.0 后 `import optuna` 通过，但
# `from optuna.integration import LightGBMPruningCallback` 报 KeyError: 'LGBMModel'
# （optuna 的 lightgbm 集成依赖 scikit-learn，venv 缺 sklearn 时静默跳过类注册）。
# 只测 `import optuna` 会让 retrain 跑到 train_optuna 才崩，故按模式用真实符号探针。
$PY_PROBE = "import numpy, lightgbm; print('OK')"
if ($Mode -eq 'retrain') {
    $REQUIRED_IMPORTS = "numpy, lightgbm, optuna, sklearn"
    $PY_PROBE = "import numpy, lightgbm, optuna; from optuna.integration import LightGBMPruningCallback; print('OK')"
}
function Get-GoodPy {
    param([string]$Probe = "import numpy, lightgbm; print('OK')")
    $cands = @()
    if (Test-Path $PRIMARY_PY) { $cands += $PRIMARY_PY }
    if (Test-Path $MINIQMT_PY) { $cands += $MINIQMT_PY }
    $p = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($p) { $cands += $p }
    if (Test-Path $FALLBACK_PY) { $cands += $FALLBACK_PY }
    $cands = @($cands | Select-Object -Unique)
    foreach ($c in $cands) {
        try {
            $v = & $c -c $Probe 2>$null | Select-Object -Last 1
            if ($v -eq 'OK') { return $c }
        } catch { }
    }
    return $null
}
$py = Get-GoodPy -Probe $PY_PROBE
if (-not $py) {
    Log "!! 未找到带 $REQUIRED_IMPORTS 的 Python，定时任务无法运行"
    exit 1
}
Log "使用 Python: $py"

function Run-Py($argsStr) {
    Log ">> python $argsStr"
    $pyArgs = @($argsStr -split '\s+')
    & $py $pyArgs 2>&1 | ForEach-Object { Log $_ }
    Log ">> exit=$LASTEXITCODE"
}

# ---- 门禁事件追加式历史（T-20261203-003 / W22）----
# 背景：model_panel_binding.json 的 gate_rejected 是原地覆盖写，且该文件曾被 git 跟踪。
# 2026-12-02 18:07:59 一次 `git reset --hard` 把它连同 11-09~11-30 四次周更的拒绝记录
# 一起回滚到 11-08 版，B2 长期误显「上次门禁拒绝 2026-11-02」。
# 这里另写一份只追加的 data/schedules/gate_history.jsonl（该目录已被 .gitignore:91-92 覆盖，
# git 动不到），每次门禁拒绝 / promote 成功各追加一行，永不覆盖。
# 写失败只告警，绝不阻断调度链（沿用本脚本既有 fail-soft 风格）。
# 记录体走 base64 传参，避免 PowerShell 与 Python 之间的引号/中文/换行转义地狱。
function Write-GateHistory($record) {
    try {
        $json = $record | ConvertTo-Json -Depth 5 -Compress
        $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
        $script = Join-Path $proj "..\..\scripts\gate_history.py"
        $script = [System.IO.Path]::GetFullPath($script)
        if (-not (Test-Path $script)) {
            Log "!! [门禁历史] 脚本不存在 $script —— 跳过追加（不阻断）"
            return
        }
        $out = & $py -X utf8 $script append --b64 $b64 2>&1
        if ($LASTEXITCODE -ne 0) {
            Log "!! [门禁历史] 追加失败（exit=$LASTEXITCODE）：$($out -join ' ') —— 不阻断"
        } else {
            Log "[门禁历史] 已追加 event=$($record.event) layer=$($record.layer)"
        }
    } catch {
        Log "!! [门禁历史] 追加异常: $_ —— 不阻断"
    }
}

Push-Location $proj
try {
    # ---- A股交易日判断（锁死交易时间：周末/法定节假日不执行任何模式）----
    # T-20261130-004：旧实现把「is_trade_day.py 任何非 0 退出」都当非交易日静默 exit 0；
    # Python 异常同样返回 1，会伪装成休市。现在只认 rc=1 且 JSON 明确 is_trade_day=false。
    $tdJson = (& $py "is_trade_day.py" --json 2>&1 | Select-Object -Last 1)
    $tdRc = $LASTEXITCODE
    $isTd = $false
    if ($tdRc -eq 0) {
        try { $isTd = [bool](($tdJson | ConvertFrom-Json).is_trade_day) } catch { $isTd = $false }
    }
    if ($tdRc -eq 1 -and -not $isTd) {
        Log "非 A 股交易日，跳过 [$Mode]（$tdJson）"
        exit 0
    }
    if ($tdRc -ne 0 -or -not $isTd) {
        Log "!! 交易日判定失败 rc=$tdRc（$tdJson）—— 不当作非交易日，报错退出"
        exit 2
    }
    Log "确认 A 股交易日，执行 [$Mode]"
    # ---- 确保飞书卡片回调服务存活（长驻守护；未运行则拉起，已运行则跳过）----
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $proj "start_card_webhook.ps1")

    switch ($Mode) {
        "daily" {
            Log "[盘后链路] 开始"
            # miniQMT 已永久停服务（T-20261130-011）：不再调用 xtdata_update，避免每日无谓连接等待。
            $incrRc = 0
            $fresh = $false
            Log "[增量] miniQMT 已永久停服务，跳过 xtdata_update；由面板守卫与盘前 Tushare 链负责数据新鲜度"

            # ---- 面板守卫（T-20261130-004）：无论增量成败都执行，保证 16:30 段至少把面板对齐主库 ----
            # ensure_panel_current 幂等：面板 >= 主库最新日即 SKIP；落后才调 refresh_panel_v3 重建。
            Run-Py "ensure_panel_current.py"
            if ($LASTEXITCODE -ne 0) {
                Log "!! [面板守卫] ensure_panel_current 失败（exit=$LASTEXITCODE）—— 面板可能落后主库，需核查"
            } else {
                Log "[面板守卫] ensure_panel_current 完成（已对齐主库或无需重建，详见上方 [PANEL] 行）"
            }
            # ---- enh 面板日更挂载（T-20261203-001）：daily 链补刷 enh 慢变量 ----
            # refresh_panel_enh.py 是 feature_panel_v3_enh.parquet 的唯一 writer，原来只挂 retrain
            # （周一 17:30，:274）→ 名义日更、实际周更；而 nightly_check.py:70 ENH_MAX_LAG_DAYS=7
            # 零容错，11-30 周更死在 Python 探针就断更 12 天。
            # fail-soft：失败只告警、绝不中断 16:30 主链（G2 build/deploy 不能因 enh 刷失败而全停）；
            # refresh_panel_enh.py 自带校验门禁（行数坍缩/口径漂移/负值回归），失败保留旧面板。
            # 串行紧跟面板守卫，不叠加内存（max 非 sum），符合 T-20261020-001 错峰前提。
            # 开关继承：run_scheduled_daily_off（:32）与 refresh_panel_enh_off（refresh_panel_enh.py:97）。
            Run-Py "refresh_panel_enh.py"
            if ($LASTEXITCODE -ne 0) {
                Log "!! [enh面板] refresh_panel_enh 失败（exit=$LASTEXITCODE）—— 本轮继续，旧面板保留"
            }
            if (-not $fresh) {
                $panelPath = Join-Path $proj "data\feature_panel_v3.parquet"
                $panelDate = (& $py -c "import pandas as pd; d=pd.read_parquet(r'$panelPath', columns=['trade_date']); print(pd.Timestamp(d['trade_date'].max()).strftime('%Y%m%d'))" 2>$null | Select-Object -Last 1)
                if ($panelDate -and $panelDate.Trim() -eq (Get-Date -Format 'yyyyMMdd')) {
                    Log "[候选] 面板已到今日（$panelDate），补跑 deploy_predict"
                    Run-Py "deploy_predict.py --model v3 --top-k 10"
                    if ($LASTEXITCODE -ne 0) {
                        Log "!! [候选] deploy_predict 失败（exit=$LASTEXITCODE）—— 次日候选可能缺失"
                    }
                } else {
                    Log "!! [候选] 面板最新日=$panelDate 未到今日，跳过 deploy_predict（20:20 FinalList 会 ensure+build 兜底）"
                }
            }
            # ---- 盘后交易对账（P0，2026-08-27 加入）：本地成交记录 vs QMT 实测，异常告警 ----
            # 应对 8/24 超买 939万 / 7,600股未入账 / 601865 未成交误记等数据与风控事故；
            # 每次盘后核对持仓一致性 + 已实现盈亏 + 异常检测，不一致或异常时退出码非 0 并在日志告警。
            Run-Py "reconcile_trades.py --no-qmt"
            if ($LASTEXITCODE -ne 0) {
                Log "!! [对账] 持仓不一致或成交记录异常，需人工核查（见 data/reconcile_<date>.md）"
            } else {
                Log "[对账] 持仓一致，无异常"
            }
            # ---- 资金池滚动（DE 体检 P1-2，2026-09-11）：初始+已实现+浮盈 → strategy_capital.json ----
            # 历史：strategy_capital.py 无调度调用 → 资金池恒 95,897.60 超配；对账后更新保证买入预算真实。
            Run-Py "strategy_capital.py"
            if ($LASTEXITCODE -ne 0) {
                Log "!! [资金池] strategy_capital.py 更新失败，需人工核查（data/strategy_capital.json）"
            } else {
                Log "[资金池] strategy_capital.json 已按当日已实现+浮盈滚动"
            }
            # ---- 模型-面板同步校验（T-20260828-005 固化）：面板重建后若正式模型未同步 promote 则告警 ----
            # 防"新面板喂旧模型"=训练/推理分布不一致（8/14 冻结面板教训）；retrain 后 promote 前会在此报警。
            Run-Py "verify_model_panel_sync.py"
            if ($LASTEXITCODE -ne 0) {
                Log "!! [模型-面板同步] 面板与正式模型版本不一致，需重训+promote 或检查绑定记录（data/model_panel_binding.json）"
            } else {
                Log "[模型-面板同步] 面板与正式模型同版，OK"
            }
            # ---- G4 观察期回滚检查（T-20260910-005 固化，只读→2026-09-13 M3 深度劣化自动回退）：每日盘后检查 live 模型观察期 ----
            # 背景：rollback_check_g2.py 此前无任何调度调用（纯手动），G2 观测期回滚永不触发。
            # 2026-09-13 起 --auto：深度劣化（劣于基线 >0.05pp）自动回退 + 飞书；轻度劣化仍 exit 2 人工确认。
            Run-Py "rollback_check_g2.py --auto"
            if ($LASTEXITCODE -eq 2) {
                Log "!! [G4观察期] 观察期结束且前向轻度劣于基线 —— 建议人工回退（python rollback_check_g2.py --apply；深度劣化已自动处理）"
            } elseif ($LASTEXITCODE -eq 3) {
                # T-20261018-003：超宽限期仍样本不足（前向纸面管道断更）不再伪装成 OK，显式告警
                Log "!! [G4观察期] ALERT 观察期已超宽限期但到期样本仍不足（前向纸面管道疑似断更）—— 核查 data/real/g2_pipeline_daily.log 的 paper_forward --backfill 段"
            } elseif ($LASTEXITCODE -eq 4) {
                # 2026-11-25：次级源口径不可比（带 -7% 止损的实盘均值 vs 无止损基线）→ 禁止自动回退，
                # 也**不可**照「建议人工回退」的提示直接 --apply；须人工核对两套口径后再决定。
                Log "!! [G4观察期] 口径不可比：主源样本不足，次级源(live_trail_ret 带止损)劣于无止损基线 —— 需人工复核，切勿直接 --apply"
            } elseif ($LASTEXITCODE -eq 0) {
                Log "[G4观察期] exit=0（情形见上方输出与 VERDICT 标记：no_trial / in_window / pass / auto_rollback）"
            } else {
                Log "[G4观察期] 检查异常（exit=$LASTEXITCODE），见上方脚本输出"
            }
        }
        "monitor" {
            # 2026-09-09 起默认只读（仅预警不自动卖出）：V1.3 内置 tick 风控（QMT 内置运行）已接管自动卖出，
            # 外部 monitor 若再带 --auto-sell 会与内置风控双跑重复卖出（2026-09-09 300413 双挂单教训）。
            # 如需恢复外部自动卖出，显式传 -AutoSell 开关。
            if ($AutoSell) {
                Log "[盯盘快照] 开始（--auto-sell: 触发信号自动卖出——与内置风控双跑，需谨慎）"
                Run-Py "qmt_monitor.py --once --auto-sell"
            } else {
                Log "[盯盘快照] 开始（只读监控: 仅预警不自动卖出，内置 tick 风控负责卖出）"
                Run-Py "qmt_monitor.py --once"
            }
        }
        "retrain" {
            Log "[周更重训] 开始（约1.5-2小时，含 G2 模型重训）"
            # -1) 特征健康周报前置（2026-09-13 立，T-20260913-001 F1）：逐特征近4周 IC/缺失率监控，
            #      ALERT 特征（IC趋零+缺失率>5%）飞书告警；仅告警不阻断训练（去留人工裁决）。
            #      先于面板刷新跑：用上周期数据评估（refresh 后跑等于看新面板，失去"训练前核查"意义）
            Run-Py "feature_health_weekly.py"
            if ($LASTEXITCODE -eq 2) {
                Log "!! [特征健康] 有 ALERT 特征（近4周IC趋零+缺失率>5%），已飞书告警——训练继续，特征去留待人工裁决"
            }
            # -0.5) G2 特征健康补盲周报（2026-09-13 立，P0-2）：G2 43 特征（27 v3 + 6 enh + 10 g2 增强）监控，
            #       重点抓 enh 慢变量与 G2_EXTRA 外部表断源（北向/研报/行业源停更 → 特征退化 NaN）。
            #       与 v3 周报同点位（面板刷新前，用上周期数据评估）；只告警不阻断训练（去留人工裁决）。
            Run-Py "feature_health_weekly.py --panel g2"
            if ($LASTEXITCODE -eq 2) {
                Log "!! [特征健康G2] 有 ALERT 特征（近4周IC趋零+缺失率>5%），已飞书告警——G2 特征去留/断源需人工核查"
            }
            # 0) 重训前备份当前正式模型，防止覆盖（SERVER_DEPLOY.md 六、安全与备份 第2条要求）
            $formalModel = "D:/QuantLab/models/lgb_model_v3.txt"
            # 2026-09-14 修复：备份目录从 versions\models\（含中文"股票大师"）改到 D:/QuantLab/models/bak/
            # （LightGBM C++ 库打不开中文路径模型，gate_strategy_layer 加载 --live 备份时 Could not open）
            $modelBakDir = "D:/QuantLab/models/bak"
            New-Item -ItemType Directory -Force -Path $modelBakDir | Out-Null
            if (Test-Path $formalModel) {
                $modelBak = Join-Path $modelBakDir ("lgb_model_v3_pre_retrain_" + (Get-Date -Format 'yyyyMMdd_HHmmss') + ".txt")
                Copy-Item $formalModel $modelBak -Force
                Log "已备份正式模型 -> $modelBak"
            }
            Run-Py "refresh_panel_v3.py"
            if ($LASTEXITCODE -ne 0) {
                Log "!! [周更重训] refresh_panel_v3 失败（exit=$LASTEXITCODE）—— 面板未重建，跳过 V1.3 候选训练与自动上线（避免在旧面板上训练候选，模型与数据必须同版联动）；G2 重训使用独立面板，继续执行"
                $skipV13 = $true
            } else {
                $skipV13 = $false
            }
            # ---- 刷新 enh 面板（T-20260912-001）：train_g2 的 6 个慢变量来源，必须在 train_g2 之前 ----
            # 失败不跳过 G2 重训：旧 enh 面板若为近日刷新（daily 链维护）仅落后数日，可接受；
            # refresh_panel_enh 自带校验门禁（行数坍缩/口径漂移/负值回归），失败保留旧面板。
            Run-Py "refresh_panel_enh.py"
            if ($LASTEXITCODE -ne 0) {
                Log "!! [周更重训] refresh_panel_enh 失败（exit=$LASTEXITCODE）—— train_g2 将用旧 enh 面板（asof 落后天数见训练日志），需核查"
            }
            # ---- enh 面板新鲜度硬门禁（2026-09-13 立，T-20260913-001 F2）：绝对日历锚，>7 天阻断 G2 重训 ----
            # 背景：refresh_panel_enh 有相对门禁（vs merged），但若 daily 刷新链断流 N 天无人发现，
            #       train_g2 会用陈旧 enh 慢变量训练（asof 落后），越训越差。此门禁用"最近交易日"兜底。
            Run-Py "check_enh_freshness.py"
            if ($LASTEXITCODE -eq 2) {
                Log "!! [enh新鲜度] enh 面板落后 >7 天 —— 阻断 G2 重训（train_g2 跳过），先核查 refresh_panel_enh/daily 链"
                $skipG2 = $true
            } elseif ($LASTEXITCODE -eq 1) {
                # P2-3 修复：exit 1 = 数据缺失 fail-safe 放行（不是"新鲜"），须告警区分
                Log "!! [enh新鲜度] 无法判定（merged_daily_full 缺失，fail-safe 放行）——继续 G2 重训，但需核查数据链"
            } else {
                Log "[enh新鲜度] enh 面板新鲜，继续 G2 重训"
            }
            # 写入带日期后缀的候选模型（lgb_model_v3_retrain_YYYYMMDD.txt），不覆盖正式模型 lgb_model_v3.txt
            if (-not $skipV13) {
                $retrainTag = "_retrain_" + (Get-Date -Format 'yyyyMMdd')
                Run-Py "train_optuna.py --panel-file data/feature_panel_v3.parquet --meta-file data/features_v3.json --n-trials 20 --model-tag $retrainTag"
                # ---- 条件式自动上线（2026-08-31 立）：门禁全过才 promote，任一不过则拒绝上线并告警 ----
                # 背景：promote_model.py 是唯一写生产模型的入口且默认交互确认，无人值守的 retrain 调不动它，
                #       导致「面板已更新、正式模型未同步」，若无人接管次日 09:15 会旧模型吃新面板。
                # 机制：auto_promote.py 把人工拍板编码为 G0~G6 门禁（IC 下限/不退步/ICIR/分位方向/新面板），
                #       全过才自动 promote；任一不过则 exit 1，正式模型保持不变，交人工介入。
                # T-20260903 修复：G6 面板同步只在 promote 成功后做硬校验（确认绑定已更新）；
                #       门禁拒绝（坏模型被拦）属设计行为，不再触发面板同步硬校验，避免「拒绝被误报为系统故障」。
                $candModel = "D:/QuantLab/models/lgb_model_v3$retrainTag.txt"
                if (Test-Path $candModel) {
                    # ---- T-20260923-005 核心：策略层门禁 BEFORE promote（消除 promote→回滚→绑定不一致循环）----
                    # 旧序：auto_promote(模型层) → 策略层 → FAIL回滚模型+绑定 —— 每次拒绝都留一次「半吊子回滚」窗口；
                    # 新序：先策略层(candidate vs pre_retrain备份) → PASS才进auto_promote(模型层)；
                    #       策略层FAIL = 从未promote，只写gate_rejected状态，无需回滚任何文件。
                    $v13Meta = Join-Path $proj "data\features_v3.json"
                    $oldFormal = Get-ChildItem (Join-Path $modelBakDir "lgb_model_v3_pre_retrain_*.txt") -ErrorAction SilentlyContinue |
                        Sort-Object LastWriteTime | Select-Object -Last 1 | ForEach-Object { $_.FullName }
                    $strategyGateOk = $false
                    $strategyGateSkip = $false
                    if ((Test-Path $v13Meta) -and (Test-Path $oldFormal)) {
                        Log "[策略层门禁] V1.4 最优配置（fixed/N10/红线58/TOP2+lite）候选 vs 旧正式 复核 BEFORE promote（约10分钟）..."
                        Run-Py "gate_strategy_layer.py --strategy V1.4 --candidate $candModel --meta $v13Meta --live $oldFormal --live-meta $v13Meta"
                        if ($LASTEXITCODE -eq 0) {
                            $strategyGateOk = $true
                            Log "[策略层门禁] PASS —— 候选在 V1.4 最优配置下不差于旧正式，允许进入模型层门禁"
                        } elseif ($LASTEXITCODE -eq 2) {
                            # 策略层FAIL：从未promote，只写gate_rejected供B2识别设计内等待
                            Log "!! [策略层门禁] FAIL —— 候选差于旧正式，拒绝进入模型层门禁/promote；写入 gate_rejected 等待下次周更"
                            $nextMonday = (Get-Date).Date.AddDays(7 - (([int](Get-Date).DayOfWeek + 6) % 7))
                            if ($nextMonday -le (Get-Date).Date) { $nextMonday = $nextMonday.AddDays(7) }
                            $bindingFile = Join-Path $proj "data\model_panel_binding.json"
                            try {
                                $b = Get-Content $bindingFile -Raw -Encoding UTF8 | ConvertFrom-Json
                                $b | Add-Member -NotePropertyName gate_rejected -NotePropertyValue ([ordered]@{
                                    at = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
                                    layer = "strategy"
                                    candidate = (Split-Path $candModel -Leaf)
                                    reason = "V1.4策略层门禁FAIL（excess差>容差0.0002）"
                                    next_retrain = $nextMonday.ToString("yyyy-MM-dd")
                                }) -Force
                                $b | ConvertTo-Json -Depth 5 | Set-Content $bindingFile -Encoding UTF8
                                Log "[策略层门禁] 已写入 gate_rejected（next_retrain=$($nextMonday.ToString('yyyy-MM-dd'))）—— B2将显示WARN直至下次周更"
                            } catch {
                                Log "!! [策略层门禁] 写入 gate_rejected 失败: $_"
                            }
                            # T-20261203-003：另写追加式历史（不覆盖，git 回滚抹不掉）
                            Write-GateHistory ([ordered]@{
                                event = "gate_rejected"
                                layer = "strategy"
                                candidate = (Split-Path $candModel -Leaf)
                                reason = "V1.4策略层门禁FAIL（excess差>容差0.0002）"
                                next_retrain = $nextMonday.ToString("yyyy-MM-dd")
                                at = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
                            })
                            Run-Py "verify_model_panel_sync.py --warn-only"
                            $strategyGateSkip = $true
                        } else {
                            Log "!! [策略层门禁] 运行异常（exit=$LASTEXITCODE）—— 无法评估，fail-closed 拒绝 promote，需人工核查"
                            $strategyGateSkip = $true
                        }
                    } else {
                        Log "!! [策略层门禁] 未找到 V1.3 meta 或旧模型备份（$v13Meta / $oldFormal）—— 无法做策略层复核，fail-closed 拒绝 promote，需人工核查"
                        $strategyGateSkip = $true
                    }
                    if ($strategyGateOk) {
                        Run-Py "auto_promote.py --candidate $candModel --yes"
                        if ($LASTEXITCODE -ne 0) {
                            Log "!! [自动上线] 模型层门禁（G0~G6）未通过，候选未上线 —— 正式模型保持不变（G0~G6 拒绝坏模型属设计行为，非故障）"
                            $nextMonday = (Get-Date).Date.AddDays(7 - (([int](Get-Date).DayOfWeek + 6) % 7))
                            if ($nextMonday -le (Get-Date).Date) { $nextMonday = $nextMonday.AddDays(7) }
                            $bindingFile = Join-Path $proj "data\model_panel_binding.json"
                            try {
                                $b = Get-Content $bindingFile -Raw -Encoding UTF8 | ConvertFrom-Json
                                $b | Add-Member -NotePropertyName gate_rejected -NotePropertyValue ([ordered]@{
                                    at = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
                                    layer = "model"
                                    candidate = (Split-Path $candModel -Leaf)
                                    reason = "auto_promote G0~G6模型层门禁FAIL"
                                    next_retrain = $nextMonday.ToString("yyyy-MM-dd")
                                }) -Force
                                $b | ConvertTo-Json -Depth 5 | Set-Content $bindingFile -Encoding UTF8
                                Log "[自动上线] 已写入 gate_rejected（next_retrain=$($nextMonday.ToString('yyyy-MM-dd'))）"
                            } catch {
                                Log "!! [自动上线] 写入 gate_rejected 失败: $_"
                            }
                            # T-20261203-003：另写追加式历史（不覆盖，git 回滚抹不掉）
                            Write-GateHistory ([ordered]@{
                                event = "gate_rejected"
                                layer = "model"
                                candidate = (Split-Path $candModel -Leaf)
                                reason = "auto_promote G0~G6模型层门禁FAIL"
                                next_retrain = $nextMonday.ToString("yyyy-MM-dd")
                                at = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
                            })
                            Run-Py "verify_model_panel_sync.py --warn-only"
                            Log "[模型-面板同步]（门禁拒绝后 warn-only，仅供信息，不阻断）"
                        } else {
                            Log "[自动上线] 模型层门禁（G0~G6）通过，候选已提升为正式模型（promote自动清除gate_rejected）"
                            # T-20261203-003：promote 成功也追加一条，历史才完整（有拒绝无成功 = 链断）
                            Write-GateHistory ([ordered]@{
                                event = "promote"
                                layer = "promote"
                                candidate = (Split-Path $candModel -Leaf)
                                reason = "auto_promote G0~G6模型层门禁PASS"
                                at = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
                            })
                            # 仅 promote 成功后做硬校验：绑定必须与面板同版（gap=0），失败说明绑定写入异常
                            Run-Py "verify_model_panel_sync.py"
                            if ($LASTEXITCODE -ne 0) {
                                Log "!! [模型-面板同步] promote 后绑定仍不一致 —— 绑定写入异常，需人工介入（data/model_panel_binding.json）"
                            } else {
                                Log "[模型-面板同步] 面板与正式模型同版，OK"
                            }
                        }
                    } else {
                        Log "!! [自动上线] 策略层门禁未过/异常，跳过 auto_promote —— 正式模型保持不变（设计内拒绝，gate_rejected已写或需人工）"
                    }
                } else {
                    Log "!! [自动上线] 未找到候选模型 $candModel，跳过（重训可能失败）"
                }
            }
            # ---- G2 模型周更重训（2026-09-01 补：g2_strong_real 生产主模型，V2.0 审计认定）----
            # 背景：此前 g2_strong_real 只在 08-25 通宵研究训练一次后冻结，周更只 promote V1.3；
            # train_g2.py 构建 43 特征面板 + 训练 + 门禁（IC>=max(0.03,当前live)）+ 提升 live 指针，
            # deploy_predict_g2 / build_g2_daily 自动读最新 live（data/g2_live_model.json）。
            $g2LivePointer = Join-Path $proj "data\g2_live_model.json"
            $g2Cur = $null
            $g2OldMeta = $null
            if (Test-Path $g2LivePointer) {
                # T-20260923-005 尾巴：g2_live_model.json 含非标准 Infinity（Python 写入），
                # ConvertFrom-Json 抛异常被吞 → $g2Cur=null → 备份被误跳过。
                # 用正则提取 model_path/meta_path（不依赖 JSON 解析器接受 Infinity）。
                $raw = Get-Content $g2LivePointer -Raw
                $mPath = [regex]::Match($raw, '"model_path"\s*:\s*"([^"]+)"')
                $mMeta = [regex]::Match($raw, '"meta_path"\s*:\s*"([^"]+)"')
                if ($mPath.Success) { $g2Cur = $mPath.Groups[1].Value }
                if ($mMeta.Success) { $g2OldMeta = $mMeta.Groups[1].Value }
            }
            if ($g2Cur -and (Test-Path $g2Cur)) {
                $g2LiveBak = Join-Path $modelBakDir ("lgb_model_v3_g2_strong_real_pre_retrain_" + (Get-Date -Format 'yyyyMMdd_HHmmss') + ".txt")
                Copy-Item $g2Cur $g2LiveBak -Force
                Log "已备份 G2 live 模型 -> $g2LiveBak"
                # T-20260923-005：同时捕获 promote 前 live 的 meta 路径，供 gate --live-meta 使用（防自比较）
                if (-not $g2OldMeta -or -not (Test-Path $g2OldMeta)) {
                    $g2OldStamp = [regex]::Match($g2Cur, 'g2_strong_real_(\d{8})_').Groups[1].Value
                    $g2OldMeta = Join-Path $proj "data\features_v3_g2_strong_real_$g2OldStamp.json"
                }
                Log "G2 promote 前 live meta: $g2OldMeta"
            } else {
                Log "G2 live 指针缺失或 model_path 无效，跳过备份（train_g2 失败时回退 08-25 初始 live）"
                $g2OldMeta = $null
            }
            # ---- G2 外部表在线增量补充（2026-09-14 立，诚哥拍板"全做"）----
            # 背景：G2_EXTRA 中 lhb/北向/研报/mf 来自 D:/astock 表，若离线包未及时下载，
            #       train_g2 训练面板这些特征会退化（断源→NaN/0）。本步用 Tushare 在线增量
            #       把 lhb/top_list、research/report_rc_daily、northbound/hk_hold_full 三表
            #       刷到 T-1（moneyflow 已有每日 19:30 独立刷新；同花顺板块 2 特征需 5000 积分档，
            #       诚哥拍板暂不升级，继续靠 E 盘离线包）。
            # 仅 best-effort：失败/限频只告警不阻断 train_g2（用现有数据训练，断源由特征健康周报兜底告警）。
            Log "[在线增量] Tushare 补充 lhb/研报/北向到 T-1（best-effort，失败不阻断训练）..."
            & $py "D:/QuantLab/scripts/refresh_online_incremental.py" --apply --days 30 2>&1 | ForEach-Object { Log $_ }
            if ($LASTEXITCODE -ne 0) {
                Log "!! [在线增量] refresh_online_incremental 异常（exit=$LASTEXITCODE）—— G2_EXTRA 训练数据可能未补齐，由特征健康周报兜底告警"
            }
            if (-not $skipG2) {
                Run-Py "train_g2.py --promote"
                if ($LASTEXITCODE -ne 0) {
                    Log "!! [G2重训] 门禁未过或训练失败，G2 live 保持不变，需人工核查（data/g2_live_model.json）"
                } else {
                Log "[G2重训] 模型层门禁（G1-G3 strict）通过，G2 live 已更新"
                # ---- 策略层回测门禁（T-20260910-003）：promote 后立即用官方引擎复核 ----
                # 模型层门禁只保证 IC/尾部IC/Top2 模拟不退步，但 IC 与实盘收益隔着评分卡选股/过滤/出场，
                # 需在历史最优配置（G2=live_trail/N15/红线60/TOP2）下跑官方引擎回测，
                # 候选（新 live）不得差于 promote 前 live；FAIL 则自动回滚到 prev_model（train_g2 写入 trial.prev_model）。
                $g2New = $null
                if (Test-Path $g2LivePointer) {
                    try { $g2New = (Get-Content $g2LivePointer -Raw | ConvertFrom-Json).model_path } catch { }
                }
                if ($g2New -and (Test-Path $g2New)) {
                    # 新 live 的 meta：从模型文件名推导 features_v3_g2_strong_real_<date>.json
                    $g2Stamp = [regex]::Match($g2New, 'g2_strong_real_(\d{8})_').Groups[1].Value
                    $g2Meta = Join-Path $proj "data\features_v3_g2_strong_real_$g2Stamp.json"
                    if (Test-Path $g2Meta) {
                        Log "[策略层门禁] G2 最优配置（live_trail/N15/红线60/TOP2）候选 vs live 复核（约10分钟）..."
                        # T-20260923-005 P1：显式传 --live $g2LiveBak（promote前备份），否则 promote后指针==候选 → 自比较恒PASS
                        Run-Py "gate_strategy_layer.py --strategy G2 --candidate $g2New --meta $g2Meta --live $g2LiveBak --live-meta $g2OldMeta --rollback"
                        if ($LASTEXITCODE -eq 0) {
                            Log "[策略层门禁] PASS —— 新 G2 live 在最优配置下不差于旧 live，保留上线"
                        } elseif ($LASTEXITCODE -eq 2) {
                            Log "!! [策略层门禁] FAIL —— 新 G2 live 在最优配置下差于旧 live，已自动回滚到 prev_model；需人工核查重训质量"
                        } else {
                            Log "!! [策略层门禁] 运行异常（exit=$LASTEXITCODE）—— 无法评估，需人工核查，G2 live 暂保持 promote 状态"
                        }
                    } else {
                        Log "!! [策略层门禁] 未找到新 live 对应 meta（$g2Meta），跳过策略层复核，需人工核查"
                    }
                } else {
                    Log "!! [策略层门禁] 无法读取 promote 后 G2 live 指针，跳过策略层复核"
                }
                }
            } else {
                Log "!! [G2重训] enh 面板陈旧被阻断（check_enh_freshness exit=2），本周围更未重训 G2——核查 refresh_panel_enh/daily 链后人工补跑"
            }
            # ---- 配置漂移复查（2026-09-13 立，T-20260913-001 P1）：G2 promote 成功后复查最优配置是否漂移 ----
            # 只登记不改实盘；3 个关键邻域点（N10/15/20 × live_trail）约 30 分钟。
            # P2-2 修复：gate 段可能已把 live 回滚（FAIL → prev_model），此时 $g2New 指向的是被拒候选，
            #            复查被拒候选无意义。故此处重读 live 指针，与 $g2New 比对，已回滚则跳过并说明。
            $g2CurFinal = $null
            if (Test-Path $g2LivePointer) {
                try { $g2CurFinal = (Get-Content $g2LivePointer -Raw | ConvertFrom-Json).model_path } catch { }
            }
            if (-not $g2New -or -not $g2CurFinal -or $g2New -ne $g2CurFinal) {
                Log "!! [配置漂移复查] G2 promote 被 gate 回滚或指针异常（live=$g2CurFinal），跳过本轮漂移复查（复查被拒候选无意义）"
            } elseif ($g2New -and (Test-Path $g2New)) {
                $g2Meta = $null
                try { $g2Meta = (Get-Content $g2LivePointer -Raw | ConvertFrom-Json).meta_path } catch { }
                if ($g2Meta -and (Test-Path $g2Meta)) {
                    Log "[配置漂移复查] G2 promote 成功，邻域小网格（N10/15/20 × live_trail，约30分钟）..."
                    Run-Py "config_drift_recheck.py --strategy G2 --model $g2New --meta $g2Meta"
                    if ($LASTEXITCODE -ne 0) {
                        Log "!! [配置漂移复查] 运行异常（exit=$LASTEXITCODE）——仅登记功能受影响，实盘配置未动"
                    }
                } else {
                    Log "!! [配置漂移复查] 新 live meta 读取失败，跳过"
                }
            } else {
                Log "[配置漂移复查] 本轮未 promote G2，跳过（仅 promote 后复查，省算力）"
            }
        }
        "factor" {
            Log "[月度因子监控] 开始"
            Run-Py "factor_ic_monitor.py"
        }
    }
    Log "[$Mode] 完成"
    Notify-Feishu "[$Mode] 完成"
}
catch {
    Log "[$Mode] 异常: $_"
    # 加固（2026-09-15，T-20260903-027）：此前 catch 吞掉终止性错误 + 无退出码 →
    # schtasks Last Result 恒 0 → 周训/任务中断无任何告警（09-14 周训实证：L255 语法错误中断，
    # G2 重训未执行却显示"成功"）。①所有模式异常飞书告警（成功也通知，诚哥 2026-09-15 要求）；
    # ②retrain 中断置退出码非 0（周训失败必须可见）。
    Notify-Feishu ("[$Mode] 异常: " + $_.ToString())
    # 所有模式异常 exit 1（此前仅 retrain 置码，daily/monitor 异常仍 exit 0 导致 LastTaskResult 恒成功）
    exit 1
}
Pop-Location
