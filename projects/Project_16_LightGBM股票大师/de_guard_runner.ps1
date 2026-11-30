# coding: utf-8
# DE 保障框架（T-20260903-024，2026-09-11）：5 个保障方向统一入口。
# 用法：powershell.exe -File de_guard_runner.ps1 -Mode health|reconcile|nightly|data|intraday
#   health    = 周度体系体检（周五盘后，直接跑 DE 7 维度体检）
#   reconcile = 日终对账异常复核（对账报告有 issues → DE 独立排查根因）
#   nightly   = 夜间检修 FAIL 分析（检修报告含 FAIL → DE 定位根因给建议）
#   data      = 数据断更诊断（新鲜度滞后/缺失 → DE 沿链路定位断点）
#   intraday  = 盘中异动归因（心跳超时/持仓波动>5% → DE 归因）
# 流程：交易日/窗口校验 → 触发检测（无异常则跳过）→ 生成 UTF-8 prompt → deveco run
#       → 写报告到 data/schedules/de_<mode>_<date>.md → 飞书推送。
param([string]$Mode = "health")
$Mode = $Mode.ToLower()
if ($Mode -notin @("health", "reconcile", "nightly", "data", "intraday")) {
    Write-Error "Mode 必须为 health/reconcile/nightly/data/intraday"
    exit 3
}
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$proj = "D:\QuantLab\projects\Project_16_LightGBM股票大师"
$sched = "D:\QuantLab\data\schedules"
New-Item -ItemType Directory -Force -Path $sched | Out-Null

$date = Get-Date -Format "yyyyMMdd"
$dateDash = Get-Date -Format "yyyy-MM-dd"
$tag = "de_" + $Mode + "_" + $date
$log = Join-Path $sched ($tag + ".log")
$promptFile = Join-Path $sched ($tag + ".prompt.txt")
$outFile = Join-Path $sched ($tag + ".md")
# 2026-11-30（T-20261130-003）：原路径 `...\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe`
# 整树在 11-28 17:40~11-29 01:00 之间被删 → 12 次 intraday + nightly + reconcile 全被误判「非交易日」。
# 改用 p16_chain venv（实测 3.11.15 + numpy 2.4.6 + lightgbm 4.6.0 + pandas 3.0.5）。
$py = "D:/venvs/p16_chain/Scripts/python.exe"
# 2026-11-10（T-20261110-003）：LLM 执行引擎默认切到 QD CLI headless（qd_cli_run.ps1），
# 原因：deveco 华为 ID 登录态 11-10 失效（`Sign in with HUAWEI ID...`）导致 4 个 DE 任务
# 全部 rc=1；QD CLI 本地凭据持久、单次进程无会话依赖、连续 5/5 rc=0。
# 保留 deveco.exe 定义作为一键回退：落 data\schedules\de_engine_deveco 即回退。
$deveco = "C:\Users\Administrator\AppData\Roaming\npm\node_modules\@deveco\deveco-code\bin\deveco.exe"
$engineFallback = Join-Path $sched "de_engine_deveco"
$qdRunner = Join-Path $proj "qd_cli_run.ps1"

# ============ 飞书完成通知（2026-09-16 T-20260915-003 延续：所有完成路径都推送） ============
# 每日一次任务（health/reconcile/nightly/data）无论结果都推；intraday 每 30 分钟一次，仅触发/异常才推，
# 避免窗口外跳过/无异常刷屏。
# 停机开关（AGENTS 硬规则：编辑被计划任务调用的脚本前先落开关）
$offSwitch = Join-Path $sched "de_guard_off"
if (Test-Path $offSwitch) {
    Write-Host "[STOP] 停机开关存在（$offSwitch）——本轮跳过"
    exit 0
}

function Send-Notify([string]$text) {
    $pyPush = "import sys; sys.path.insert(0, r'D:\QuantLab\projects\Project_16_LightGBM股票大师'); from qmt_bridge_client import notify_feishu; notify_feishu(sys.argv[1])"
    $oPush = (& $py -c $pyPush "$text" 2>&1 | Out-String)
    $pushTry = 1
    while ($pushTry -lt 3 -and $oPush -match "飞书失败|not_configured") {
        Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] 飞书推送失败(第${pushTry}次)，15s 后重试" -Encoding UTF8
        Start-Sleep -Seconds 15
        $pushTry++
        $oPush = (& $py -c $pyPush "$text" 2>&1 | Out-String)
    }
    Add-Content -Path $log -Value $oPush -Encoding UTF8
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] 飞书推送: $text" -Encoding UTF8
}

# 交易日检查（0=交易日，1=非交易日 -> 跳过）
# 2026-11-30（T-20261130-003）修正：原实现是
#   `& $py ... *>> $log ; if ($LASTEXITCODE -ne 0) { 判非交易日 }`
# 解释器路径被删后 `& $py` 抛 CommandNotFoundException 且**不刷新** $LASTEXITCODE，
# 残留值把 11-30 全天 12 次 intraday + nightly + reconcile 全判成「非交易日」并推飞书（假阴性）。
# 现改为三段判定：交易日只由 is_trade_day.py 的**正常返回**（0=交易日 / 1=非交易日）决定；
# 解释器缺失、探针跑不起来、返回其他码，一律报错退出（exit 2），绝不判成非交易日。
if (-not (Test-Path $py)) {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] !! 解释器不存在：$py" -Encoding UTF8
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] !! 本轮 $Mode DE 保障无法判定交易日，报错退出（不判非交易日）" -Encoding UTF8
    exit 2
}
$LASTEXITCODE = -1
$tdOut = (& $py "$proj\is_trade_day.py" 2>&1 | Out-String)
$tdRc = $LASTEXITCODE
if ($tdOut.Trim().Length -gt 0) { Add-Content -Path $log -Value $tdOut.TrimEnd() -Encoding UTF8 }
# 注意：Python 未捕获异常也返回 1，与「非交易日」同码。故 rc=1 必须同时看到
# is_trade_day.py 的正常输出（`<date> A股交易日: 否`）才算非交易日；只有 traceback → 报错。
if ($tdRc -eq 1 -and $tdOut -match 'A股交易日:\s*否') {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] 非交易日($date)，跳过 $Mode DE 保障" -Encoding UTF8
    if ($Mode -ne "intraday") { Send-Notify "【DE保障 $Mode $date】非交易日，跳过（任务已调度未执行）" }
    exit 0
}
if ($tdRc -ne 0) {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] !! 交易日判定失败 rc=$tdRc（$py `"$proj\is_trade_day.py`"），报错退出（不判非交易日）" -Encoding UTF8
    exit 2
}

# 时间窗口
$hhmm = [int](Get-Date -Format "HHmm")
if ($Mode -eq "intraday") {
    if ($hhmm -lt 930 -or $hhmm -gt 1510) {
        Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] $Mode 窗口外(09:30-15:10)，跳过" -Encoding UTF8
        exit 0
    }
}

# ============ 触发检测 ============
$triggerInfo = ""
switch ($Mode) {
    "health" {
        $triggerInfo = "周度体系体检（周五盘后例行）"
    }
    "reconcile" {
        $hits = @()
        # G2（TRAE 15:45）：json 存在则查 issues；缺失=对账未跑 → 先自动补跑修复（确定性脚本，安全）
        $g2 = "$proj\data\reconcile_g2\reconcile_g2_$date.json"
        if (-not (Test-Path $g2)) {
            Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] G2 对账产物缺失，自动补跑 reconcile_g2.py" -Encoding UTF8
            $o = (& $py "$proj\reconcile_g2.py" --date $date 2>&1 | Out-String)
            Add-Content -Path $log -Value $o -Encoding UTF8
        }
        if (Test-Path $g2) {
            $txt = Get-Content $g2 -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
            if ($txt -match '"issues"\s*:\s*\[\s*[^\]]') { $hits += "G2 对账有 issues" }
        } else {
            $hits += "G2 对账补跑后仍无产物（reconcile_g2.py 失败？）"
        }
        # 2026-11-03（T-20261103-005 B）砍掉三条死口径触发腿：
        #   · ENS：2026-10-30 拍板搁置，不对账（触发源 reconcile_g2_ens 任务已停用）；
        #   · V1.3 的 data/reconcile_<D>.md：reconcile_xt（xtquant 死通道）产物，任务已停用；
        #     V1.3 成交对账已由 hub 账本（data/qmt_trade_log.csv）+ p16_close_report 承担；
        #   · 价值小盘V2：2026-10-22 清仓退出，reconcile_v2.py 每日崩溃（L220 TypeError），腿删。
        if ($hits.Count -gt 0) {
            $triggerInfo = "对账核查：" + ($hits -join "；")
        }
    }
    "nightly" {
        $nf = "$proj\data\cache\nightly_check_$date.md"
        if (Test-Path $nf) {
            $txt = Get-Content $nf -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
            # ★ 2026-11-04（T-20261104-004 B6）：旧判据 `$txt -match "FAIL"` 会命中
            #   报告表格里任意一行的 `**FAIL**` 字样，甚至「FAIL 0 / WARN 7」这行标题，
            #   ⇒ 即使 0 个 FAIL 也每天把 DE 调起来（11-03/11-04 连续两天无 md 空转）。
            #   改为解析结论行的数字：`**结论**：FAIL N / WARN M`，仅 N>0 才触发。
            if ($txt -match '\*\*结论\*\*：FAIL\s+(\d+)') {
                $nFail = [int]$Matches[1]
                if ($nFail -gt 0) { $triggerInfo = "夜间检修含 FAIL $nFail 项（$nf）" }
                else { Add-Content -Path $log -Value "[$((Get-Date).ToString('HH:mm:ss'))] 夜间检修 FAIL=0，不触发 DE" -Encoding UTF8 }
            } elseif ($txt -match "\*\*FAIL\*\*") {
                # 兜底：结论行格式变了但有 FAIL 行 ⇒ 仍触发（宁可多查不可漏报）
                $triggerInfo = "夜间检修报告含 FAIL 行（结论行格式未识别，$nf）"
            }
        } else {
            $triggerInfo = "夜间检修报告缺失（$nf）"
        }
    }
    "data" {
        $o = (& $py "$proj\detect_data_stale.py" 2>&1 | Out-String)
        Add-Content -Path $log -Value $o -Encoding UTF8
        if ($LASTEXITCODE -eq 2) {
            $lines = ($o -split "`r?`n" | Where-Object { $_ -match "⚠|滞后|缺失" })
            $triggerInfo = "数据滞后/缺失：" + (($lines | Select-Object -First 6) -join " | ")
        }
    }
    "intraday" {
        $o = (& $py "$proj\detect_intraday_anomaly.py" 2>&1 | Out-String)
        Add-Content -Path $log -Value $o -Encoding UTF8
        if ($LASTEXITCODE -eq 2) {
            $lines = ($o -split "`r?`n" | Where-Object { $_ -match "⚠" })
            $triggerInfo = "盘中异动：" + (($lines | Select-Object -First 6) -join " | ")
        }
    }
}

if (-not $triggerInfo) {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] $Mode 无异常/未触发，跳过 DE" -Encoding UTF8
    if ($Mode -ne "intraday") { Send-Notify "【DE保障 $Mode $date】执行完成，无异常未触发 DE" }
    exit 0
}

# 幂等：当日报告已生成则不重跑 DE
if ((Test-Path $outFile) -and ((Get-Item $outFile).LastWriteTime.Date -eq (Get-Date).Date)) {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] 当日报告已存在，跳过 DE 重跑: $outFile" -Encoding UTF8
    Send-Notify "【DE保障 $Mode $date】当日报告已存在，跳过重跑（幂等）"
    exit 0
}

# ============ 生成 prompt ============
switch ($Mode) {
    "health" {
        $prompt = @"
你是 Project_16 交易体系周度体检助手（DE 保障，只读，绝不下单）。工作目录：D:\QuantLab。
现行架构（2026-11-03 口径）：G2 与 V1.3 双执行壳（STRATEGY_P16_G2_EXEC 09:50–09:58 / STRATEGY_P16_V13_EXEC 09:46–09:56）在主号客户端 D:\国金QMT交易端模拟（账号 67014907）；信号 hub 单实例 127.0.0.1:58610 按路径区分 /signal/g2、/signal/g2sbx、/signal/v13；G2 账本 D:\QMT_POOL\g2_bridge\g2_trade_log.csv + data\rebalance_g2\g2_hold_dates.json；V1.3 账本 data\qmt_trade_log.csv（hub /report 回写）。已死通道勿当故障报：xtquant（2.1.33 不可用）、文件桥 cmd/state（10-15 废止，仅历史证据）、data_live 增量库（10-23 冻结，主库 17:40 Tushare 保鲜）、ENS（2026-10-30 搁置）、价值小盘V2（2026-10-22 清仓退出）。
允许读取：D:\QuantLab\projects\Project_16_LightGBM股票大师\ 下 config/data/data\rebalance_g2/data\rebalance_v13/data\reconcile_g2/data\selections/data\schedules、D:\QMT_POOL\g2_bridge\g2_trade_log.csv、data\rebalance_g2\g2_hold_dates.json、data\qmt_trade_log.csv、D:\QuantLab\config、D:\QuantLab\全局控制台.md、D:\QuantLab\AGENTS.md、D:\QuantLab\data\schedules\ 下当日 de_* 报告。
任务：对本周（截至 $dateDash）交易体系做 7 维度体检：①现役策略（G2/V1.3 双执行壳）配置一致性（账号/资金池/隔离/持有期/红线，均在 67014907）；②账本健康（G2 g2_trade_log+g2_hold_dates 幽灵持仓/建仓日陈旧；V1.3 qmt_trade_log 净持仓与计划对齐）；③链路健康（hub 58610 是否在听、/health 三路由、执行壳当天 FormulaOutput INIT BUILD_TAG、check_running_tag 口径「只认日志 INIT，不认盘上 TAG」）；④定时任务（Windows schtasks 与看板对照，重复/错峰/缺失；停用任务勿报缺失）；⑤数据新鲜度（主库 D:\astock\stock_daily.parquet/moneyflow/面板/候选，以主库 17:40 Tushare 为基准，增量库冻结属已知）；⑥风控门控（G2 门控/V1.3 tier/止损口径）；⑦产物完整性（计划/selection/对账/报告）。逐项给 PASS/FAIL/风险分级（P0/P1/P2），每项附证据（文件路径+关键值）；对比上周（若 data\schedules\de_health_<上周日期>.md 存在）给出变化。
输出：写完整周报到 $outFile（markdown：摘要/7 维度明细/风险分级清单/下周建议）。
硬约束：禁止 --live、禁止下单/改仓、禁止修改任何文件、禁止 commit；数据缺失如实标注。
"@
    }
    "reconcile" {
        $prompt = @"
你是 Project_16 日终对账异常复核助手（DE 保障，只读，绝不下单）。工作目录：D:\QuantLab。
触发：当日（$dateDash）G2 活口径对账（reconcile_g2.py，Qoder 15:45）含 issues。允许读取：data\reconcile_g2\reconcile_g2_$date.json、D:\QMT_POOL\g2_bridge\g2_trade_log.csv（G2 账本）、data\rebalance_g2\g2_hold_dates.json（G2 持仓/建仓日）、data\rebalance_g2\ 下当日计划 json、data\qmt_trade_log.csv（V1.3 hub 账本）、data\rebalance_v13\ 当日 plan.json、D:\QuantLab\data\schedules\p16_close_$date.md。
任务：对每个异常项（持仓差额/孤儿/未终态 fills/资产异常）独立排查根因：①对照 g2_trade_log fills 与 g2_hold_dates 推导账本 vs 账户持仓；②判断紧急度 P0/P1/P2；③给出处理建议（人工操作/脚本修复/仅观察）；④标注是否与昨日对账同源（历史遗留还是新发）。注意：ENS 已搁置（2026-10-30）不对账；价值小盘V2 已清仓退出（2026-10-22）；同账号 67014907 上 G2 与 V1.3 各有独立账本，对方策略持仓非孤儿。
输出：写报告到 $outFile（markdown：异常清单/逐项根因/紧急度/处理建议）。
硬约束：禁止 --live、禁止下单/改仓、禁止修改任何文件、禁止 commit；数据缺失如实标注。
"@
    }
    "nightly" {
        $prompt = @"
你是 Project_16 夜间检修 FAIL 分析助手（DE 保障，只读，绝不下单）。工作目录：D:\QuantLab。
触发：当日（$dateDash）夜间检修报告含 FAIL。允许读取：data\cache\nightly_check_$date.md（及其引用的日志/产物文件）、D:\QuantLab\data\schedules\ 下相关日志。
任务：对每个 FAIL 项独立分析根因（读引用日志定位，不臆测），评估影响（次日开盘前是否必须处理），给出精确修复动作建议（命令/脚本路径/人工步骤）。
输出：写报告到 $outFile（markdown：FAIL 清单/逐项根因证据/影响评估/修复建议）。
硬约束：禁止 --live、禁止下单/改仓、禁止修改任何文件、禁止 commit；数据缺失如实标注。
"@
    }
    "data" {
        $prompt = @"
你是 Project_16 数据断更诊断助手（DE 保障，只读，绝不下单）。工作目录：D:\QuantLab。
触发：当日（$dateDash）数据新鲜度检测发现滞后/缺失（详见 $log 末尾输出）。允许读取：D:\astock\moneyflow\moneyflow.parquet 元信息、data_live\（incremental_daily/merged_daily_full/feature_panel_v3/update_meta.json）、data\selections\、refresh_tushare_moneyflow.py、run_scheduled.ps1（daily 分支）、相关定时任务日志。
任务：对每个滞后/缺失项沿数据链路定位断点（上游刷新任务未跑？管道步骤失败？文件损坏？数据源不可用？），给出恢复动作建议（重跑命令/排查路径/人工步骤）。
输出：写报告到 $outFile（markdown：滞后清单/逐项链路诊断/恢复建议）。
硬约束：禁止 --live、禁止下单/改仓、禁止修改任何文件、禁止 commit；数据缺失如实标注。
"@
    }
    "intraday" {
        $prompt = @"
你是 Project_16 盘中异动归因助手（DE 保障，只读，绝不下单）。工作目录：D:\QuantLab。
触发：当日（$dateDash）盘中检测到异常（详见 $log 末尾输出：hub 58610 不可达/路由无信号 或 持仓单日波动>5%）。允许读取：D:\QMT_POOL\g2_bridge\g2_trade_log.csv（G2 账本）、data\rebalance_g2\g2_hold_dates.json（G2 持仓）、data\qmt_trade_log.csv（V1.3 账本）、data\rebalance_g2\ 与 data\rebalance_v13\ 当日计划、data\selections\、主号客户端 userdata\log\ 下 FormulaOutput 当日日志（按模型名过滤）、如可用再读相关新闻/公告（官方公告/财联社）。
任务：对每个异动项独立归因（hub 进程异常/执行壳未启动/大盘带动/个股消息/板块联动/止损触发等），评估持续性与风险（是否可能引发连锁止损），给出关注/处置建议（盯盘重点/是否需人工干预）。注意：同账号 67014907 上 G2 与 V1.3 各有独立账本与资金额度，异动须先按策略归属拆分后归因；ENS 已搁置、价值小盘V2 已退出，其残留文件不动不算异常。
输出：写报告到 $outFile（markdown：异动清单/逐项归因/风险评级/处置建议）。
硬约束：禁止 --live、禁止下单/改仓、禁止修改任何文件、禁止 commit；数据缺失如实标注。
"@
    }
}
[System.IO.File]::WriteAllText($promptFile, $prompt, (New-Object System.Text.UTF8Encoding($false)))

Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ==== DE 保障 $Mode 开始 ($date) ====" -Encoding UTF8
Add-Content -Path $log -Value "触发: $triggerInfo" -Encoding UTF8
if (Test-Path $engineFallback) {
    # 回退通道：deveco 原样调用（登录态恢复后或 QD CLI 异常时人工落开关启用）
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] engine=deveco (fallback switch)" -Encoding UTF8
    $msg = "Read the file $promptFile and strictly follow every instruction in it. This is a READ-ONLY guard task. Do NOT place orders, do NOT use --live, do NOT modify any files, do NOT commit. Write your report to the output path specified in the file. Trigger info: $triggerInfo"
    & $deveco run $msg --dangerously-skip-permissions --dir D:\QuantLab --format json *>> $log
    $rc = $LASTEXITCODE
} else {
    # 默认：QD CLI headless（版本钉死 / clean_env / GLM-5.3-Flash / 超时轮询 / 产物校验
    # 全部封装在 qd_cli_run.ps1；其日志独立写 <outFile>.qd.log，不混进本 UTF-16 主日志）
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] engine=qdcli (GLM-5.3-Flash)" -Encoding UTF8
    & $qdRunner -PromptFile $promptFile -OutFile $outFile -WorkDir "D:\QuantLab" `
        -Model "GLM-5.3-Flash" -TimeoutMinutes 30 -LogFile ([System.IO.Path]::ChangeExtension($outFile, ".qd.log"))
    $rc = $LASTEXITCODE
}
Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] engine exit=$rc" -Encoding UTF8
Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ==== DE 保障 $Mode 结束 ====" -Encoding UTF8

if ($rc -ne 0) {
    # 2026-11-10：引擎失败时**不再推空壳告警**（只有路径/退出码，用户看不到内容）。
    # 失败可见性由 本地日志 + qd_cli_run 的 .qd.log/.qd.err.txt + 任务 LastTaskResult 承担。
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] 引擎失败 exit=$rc，本次不推飞书（详见 .qd.log）" -Encoding UTF8
} else {
    # 2026-11-11（诚哥「看不到内容推送没有意义」）：成功时同样**不推**。
    # 旧实现推「执行完成 + 报告路径 + ⚠报告含风险项」，但 $risky 是用
    # `"P0|P1|风险|⚠|FAIL|异常|不一致"` 扫报告前 150 行——任何诊断报告的
    # 章节标题都含「风险归因 / 系统性风险：无 / 异常」⇒ 恒真，于是每天推一条
    # 既没有报告内容、又带假风险标记的空壳消息。现统一改为本地可见：
    # 报告 md + 本日志 + 任务 rc=0；真 P0 由 C-真P0 白名单的心跳巡检/盘后复盘链承担。
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] 引擎成功 exit=0，报告: $outFile（本次不推飞书）" -Encoding UTF8
}
exit $rc
