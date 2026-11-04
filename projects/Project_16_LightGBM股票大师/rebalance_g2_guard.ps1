# coding: utf-8
# ============================================================
# Project_16 G2 每日换仓**只读巡检**（T-20260915-001 建；2026-11-04 B7 改为不再下单）
#
# ★ 现役架构（2026-11-04 口径）：下单只在 QMT 内置执行壳 STRATEGY_P16_G2_EXEC 完成
#   （09:40 计划 → hub 58610 /signal/g2 → 执行壳 passorder）。xtquant 外部腿在
#   客户端 2.1.33 上已不可用，`rebalance_g2.py --live` 见 g2_exec_shell_live 即 [ABORT]。
#   本脚本的 --live 兜底腿已删除（T-20261104-004 B7）：那会白跑一次 ABORT 并推
#   「补跑失败」假告警卡，极端情况下还有与执行壳重复下单的风险。
#
#   现在的职责（纯只读）：
#     - 执行壳接管闸：data/schedules/g2_exec_shell_live 存在 ⇒ 整轮跳过（正常路径）；
#     - 幂等复核：账本当日成交 / 正式 plan json / 兜底锁 → 已执行则跳过；
#     - 若都没证据 ⇒ 只读核对 09:40 计划文件 + 推 warning 卡，请人工查执行壳/hub，
#       **绝不外部下单、不写锁**；
#     - in-flight 扫描保留（防误判「正在跑」），但不再触发任何下单。
# 触发时点 10:07：避开 10:05 V13 guard、10:10 DE 核验。
# 用法:
#   powershell -NoProfile -ExecutionPolicy Bypass -File rebalance_g2_guard.ps1             # 今日
#   powershell ... -File rebalance_g2_guard.ps1 -Date 20260915 -CheckOnly                  # 只检测不执行
# 日志: data/schedules/rebalance_g2_guard_<时间戳>.log
# 锁  : data/schedules/rebalance_g2_guard_<date>.lock
# ============================================================
param(
    [string]$Date = "",
    [switch]$CheckOnly
)
$ErrorActionPreference = "Continue"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$proj = "D:\QuantLab\projects\Project_16_LightGBM股票大师"
$dataDir = Join-Path $proj "data"
$logDir = Join-Path $dataDir "schedules"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss_fff"
$log = Join-Path $logDir "rebalance_g2_guard_$stamp.log"
function Log($m) { $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $m"; Write-Host $line; Add-Content -Path $log -Value $line -Encoding UTF8 }

$miniqmtPy = "C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe"
$FALLBACK_PY = "C:\Users\Administrator\AppData\Roaming\TRAE SOLO CN\ModularData\ai-agent\vm\tools\python\python.exe"
$py = $null
if (Test-Path $miniqmtPy) { $py = $miniqmtPy }
elseif (Test-Path $FALLBACK_PY) { $py = $FALLBACK_PY }
if (-not $py) { Log "!! 未找到 Python（miniqmt / TRAE SOLO），G2 兜底任务无法运行"; exit 1 }
Log "使用 Python: $py"

if (-not $Date) { $Date = Get-Date -Format "yyyyMMdd" }
$bridgeCmd = "D:\QMT_POOL\g2_bridge\cmd"
Push-Location $proj
try {
    & $py "is_trade_day.py" --json *> $null
    if ($LASTEXITCODE -ne 0) { Log "非 A 股交易日，跳过 [$Date]"; exit 0 }
    Log "确认 A 股交易日，检查 G2 09:50 换仓是否已执行 [$Date]"

    # ---- 执行壳接管闸（★ 2026-11-04，T-20261104-004 B7）----
    # STRATEGY_P16_G2_EXEC 上线后，下单在 QMT 内置侧完成（计划 09:40 → hub 58610
    # /signal/g2 → 执行壳 passorder），xtquant 外部腿在 2.1.33 已死，
    # `rebalance_g2.py --live` 被 data/schedules/g2_exec_shell_live 接管闸直接 ABORT。
    # 旧实现没有这道闸 ⇒ 在「账本当日无成交 + 正式 json 不存在 + 无锁」时会走到
    # :145 的 --live 兜底死腿，白跑一次 ABORT 并推「补跑失败」假告警卡。
    # 与 V13 guard（rebalance_daily_guard.ps1:56-65）同款：标记存在即整轮跳过。
    $takeover = Join-Path $proj (Join-Path "data" (Join-Path "schedules" "g2_exec_shell_live"))
    if (Test-Path $takeover) {
        Log "执行壳已接管 G2 下单（标记 g2_exec_shell_live 存在）=> 本 guard 不再兜底，跳过"
        Pop-Location
        exit 0
    }

    # ---- in-flight 进程扫描（T-20261009-001，对齐 V1.x T-20261008-009）：标记检查看不见「正在跑」的换仓 ----
    # 2026-10-08 V1.x 事故形态：TRAE 09:50 任务迟到时 orders/plan 标记尚未落盘，guard 按「无标记」
    # 误判未执行 → 与 in-flight 的 TRAE run 并发写桥（重复指令）。
    # json/orders 标记都要等 run 结束才存在，唯一可靠的「正在执行」信号是进程本身。
    # 策略：发现 in-flight rebalance_g2.py 进程 → 轮询等其结束（最多 20 分钟）再复查标记；
    #       超时未结束（疑似挂死）→ 放弃自动兜底 + 飞书告警人工核查（绝不并发写桥）。
    # 注：DE 10:10 只读核验调 reconcile_g2.py，不匹配本模式；其 rebalance_g2.py dry-run（de_rebalance_guard_daily）
    #     会匹配 → 极端交错下 guard 多等其 1-2 分钟，安全无害（宁等勿并发）。
    $scanDeadline = (Get-Date).AddMinutes(20)
    while ((Get-Date) -lt $scanDeadline) {
        $inflight = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -match 'rebalance_g2\.py' }
        if (-not $inflight) { break }
        Log "  检测到 in-flight G2 换仓进程（pid=$($inflight.ProcessId -join ',')），等待其结束后再判定是否兜底"
        Start-Sleep -Seconds 60
    }
    $stillInflight = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match 'rebalance_g2\.py' }
    if ($stillInflight) {
        $msg = "G2 $Date 换仓进程(pid=$($stillInflight.ProcessId -join ',')) 超过 20 分钟未结束（疑似挂死），guard 放弃自动兜底。请人工核查该进程与当日 orders，勿并发重跑。"
        Log "!! $msg"
        & $py "push_alert_card.py" --title "G2 guard: in-flight 换仓疑似挂死" --body $msg --level error 2>&1 | ForEach-Object { Log $_ }
        Pop-Location
        exit 1
    }

    $already = $false
    # 标记1（2026-10-22 起）：账本当日有成交 → G2 已真实下单
    # 原标记「桥 cmd/orders_<date>.json 已存在」随文件桥作废（改为 xtquant 直连）。
    $tradeLog = "D:\QMT_POOL\g2_bridge\g2_trade_log.csv"
    if (Test-Path $tradeLog) {
        $datePrefix2 = $Date.Substring(0,4) + "-" + $Date.Substring(4,2) + "-" + $Date.Substring(6,2)
        # ★ 2026-11-04（T-20261104-004 B7）：用 @(...) 强制数组。
        #   Import-Csv 只有 1 行时返回单个 PSCustomObject（不是数组），`.Count` 为空
        #   ⇒ 2026-11-04 10:07 日志打出「当日有  条成交」（数量缺失），虽不影响跳过
        #   判定（$trows 非空即 true），但读日志的人会以为账本解析坏了。
        $trows = @(Import-Csv $tradeLog | Where-Object { $_.time -like "$datePrefix2*" })
        if ($trows.Count -gt 0) { $already = $true; Log "  账本 g2_trade_log.csv 当日有 $($trows.Count) 条成交 → G2 已下单，跳过" }
    }
    # 标记2：正式 plan json 存在（非 .dryrun）→ 当日 rebalance_g2 已执行（含 NOOP 无买卖也算执行，T-20260915-001 修正）
    if (-not $already) {
        $planJson = Join-Path $dataDir "rebalance_g2\rebalance_g2_$Date.json"
        if (Test-Path $planJson) {
            try {
                $plan = Get-Content $planJson -Raw -Encoding UTF8 | ConvertFrom-Json
                # 正式 json 由 --live 执行写出（NOOP 时 orders 空但 json 存在，written 可能缺失）
                $already = $true; Log "  rebalance_g2_$Date.json 已存在 → G2 已执行（含 NOOP），跳过"
                if ($plan.orders -and $plan.orders.Count -gt 0) { Log "    当日计划含 $($plan.orders.Count) 条指令" }
            } catch { Log "  !! 读取 $planJson 失败: $_" }
        }
    }
    # 标记3：兜底锁
    $lock = Join-Path $logDir "rebalance_g2_guard_$Date.lock"
    if (-not $already -and (Test-Path $lock)) { $already = $true; Log "  兜底锁已存在（$lock）→ $Date 已兜底过，跳过" }
    if ($already) {
        if ($CheckOnly) { Log "[CheckOnly] 检测完成：G2 已执行，无需兜底"; exit 0 }
        exit 0
    }
    Log "  $Date G2 09:50 换仓未执行，启动兜底"

    # 候选就绪检查（Quant_P16_G2Candidates_Night 20:05 预生成；宁缺毋滥由 rebalance_g2 内置）
    $g2Sel = Join-Path $dataDir "selections\g2"
    $candFiles = Get-ChildItem $g2Sel -Filter "*_g2_top10.csv" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending
    if (-not $candFiles) {
        $msg = "G2 $Date 09:50 换仓未执行，且候选目录 $g2Sel 无任何 _g2_top10.csv（候选管道 20:05 未产出）。兜底无法补跑，请人工核查 Quant_P16_G2Candidates_Night。"
        Log "!! $msg"
        if (-not $CheckOnly) {
            & $py "push_alert_card.py" --title "G2 09:50 换仓漏触发(候选缺失)" --body $msg --level error 2>&1 | ForEach-Object { Log $_ }
            # 失败不写锁（保留人工重试入口），exit 1 可见
            Pop-Location
            exit 1
        }
        Pop-Location
        exit 0
    }
    $latestCand = ($candFiles | Select-Object -First 1).Name
    Log "  最新候选: $latestCand"

    if ($CheckOnly) { Log "[CheckOnly] 检测完成：G2 未见执行标记，但执行壳已接管下单；本 guard 只读告警、绝不外部下单"; exit 0 }

    # ★ 2026-11-04（T-20261104-004 B7）：**删除 --live 兜底死腿**。
    # 旧实现在这里跑 `rebalance_g2.py --date $Date --live`（xtquant 外部下单）。
    # 现役架构下单只在 QMT 内置执行壳完成；xtquant 在 2.1.33 上不可用，且
    # rebalance_g2.py 见到 g2_exec_shell_live 标记就 [ABORT] ⇒ 这段必然失败并推
    # 「补跑失败」假告警卡。即使接管标记被误删，也**绝不**从 Windows 侧外部下单
    # （那条路已废，且会与执行壳重复下单）。改为只读核对 + 明确告警：
    #   1) 查 09:40 的 .plan.json 是否存在；
    #   2) 查当天执行壳日志里该模型的 INIT/PLAN/ORDER/FILL；
    #   3) 推一张 warning 卡说明「请查执行壳/hub，不要重跑外部 --live」。
    $planFile = Join-Path $dataDir "rebalance_g2\rebalance_g2_$Date.plan.json"
    $planExists = Test-Path $planFile
    Log "  09:40 计划文件存在=$planExists（$planFile）"
    $msg = ("G2 $Date guard 未见『已执行』标记，但下单已由 QMT 内置执行壳 " +
            "STRATEGY_P16_G2_EXEC 接管（hub 58610 /signal/g2）。本 guard 不做外部 --live 兜底，" +
            "避免与执行壳重复下单。请人工核对：①09:40 计划文件（存在=$planExists）；" +
            "②主号 FormulaOutput 日志里该模型的 INIT/PLAN/ORDER/FILL；" +
            "③data/schedules/g2_exec_shell_live 标记是否被误删。")
    Log "!! $msg"
    & $py "push_alert_card.py" --title "G2 guard 未见证据（执行壳接管，未外部下单）" --body $msg --level warning 2>&1 | ForEach-Object { Log $_ }
    Log "[guard] 完成（只读核对，未下单未写锁）"
    Pop-Location
    exit 0
} catch {
    Log "[guard] 异常: $_"
    Pop-Location
    exit 1
}
Pop-Location
exit 1
