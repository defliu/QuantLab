# coding: utf-8
# ============================================================
# Project_16 融合(ENS) 每日换仓兜底（T-20260915-001 延续，2026-09-15 建）
# 背景：ENS 换仓仅 TRAE 任务 051bc2d9（09:52）+ DE 只读核验（10:12，不下单不补跑）。
#       TRAE 会话中断（V1.3 09-15 同类事故）时无 Windows 兜底能补跑。本脚本补上：
#         - 幂等：当日已换仓（桥 cmd/orders_<date>.json 已写 或 rebalance_g2_ens_<date>.json written=true）→ 跳过
#         - 兜底：未换仓 → dry-run 校验（桥存活/候选新鲜/宁缺毋滥）→ --live 写桥
#         - exit code 检查：失败不写锁 + 飞书告警（人工可重跑）
#         - in-flight 扫描（T-20261009-001，对齐 V1.x T-20261008-009）：发现 rebalance_ens.py 仍在跑 →
#           等待（≤20 分钟）后再判定；超时疑似挂死 → 放弃兜底 + 告警（绝不并发写桥）
# 触发时点 10:08：TRAE 09:52 任务 ~10:02 完成，10:08 可区分已执行/未执行；避开 10:05 V13 guard、10:10 G2 DE、10:12 DE 核验。
# ENS 候选由 Quant_P16_G2Candidates_Night（20:05，含 --ens-live 副本块）预生成 → 补跑无需实时取数。
# 用法:
#   powershell -NoProfile -ExecutionPolicy Bypass -File rebalance_ens_guard.ps1             # 今日
#   powershell ... -File rebalance_ens_guard.ps1 -Date 20260915 -CheckOnly                  # 只检测不执行
# 日志: data/schedules/rebalance_ens_guard_<时间戳>.log
# 锁  : data/schedules/rebalance_ens_guard_<date>.lock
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
$log = Join-Path $logDir "rebalance_ens_guard_$stamp.log"
function Log($m) { $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $m"; Write-Host $line; Add-Content -Path $log -Value $line -Encoding UTF8 }

$miniqmtPy = "C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe"
$FALLBACK_PY = "C:\Users\Administrator\AppData\Roaming\TRAE SOLO CN\ModularData\ai-agent\vm\tools\python\python.exe"
$py = $null
if (Test-Path $miniqmtPy) { $py = $miniqmtPy }
elseif (Test-Path $FALLBACK_PY) { $py = $FALLBACK_PY }
if (-not $py) { Log "!! 未找到 Python（miniqmt / TRAE SOLO），ENS 兜底任务无法运行"; exit 1 }
Log "使用 Python: $py"

if (-not $Date) { $Date = Get-Date -Format "yyyyMMdd" }
$bridgeCmd = "D:\QMT_POOL\p16_ensemble_bridge\cmd"
Push-Location $proj
try {
    & $py "is_trade_day.py" --json *> $null
    if ($LASTEXITCODE -ne 0) { Log "非 A 股交易日，跳过 [$Date]"; exit 0 }
    Log "确认 A 股交易日，检查 ENS 09:52 换仓是否已执行 [$Date]"

    # ---- in-flight 进程扫描（T-20261009-001，对齐 V1.x T-20261008-009）：标记检查看不见「正在跑」的换仓 ----
    # 2026-10-08 V1.x 事故形态：TRAE 09:52 任务迟到时 orders/plan 标记尚未落盘，guard 按「无标记」
    # 误判未执行 → 与 in-flight 的 TRAE run 并发写桥（重复指令）。
    # json/orders 标记都要等 run 结束才存在，唯一可靠的「正在执行」信号是进程本身。
    # 策略：发现 in-flight rebalance_ens.py 进程 → 轮询等其结束（最多 20 分钟）再复查标记；
    #       超时未结束（疑似挂死）→ 放弃自动兜底 + 飞书告警人工核查（绝不并发写桥）。
    # 注：DE 10:12 只读核验的 rebalance_ens.py dry-run（de_rebalance_guard_daily）会匹配本模式 →
    #     极端交错下 guard 多等其 1-2 分钟，安全无害（宁等勿并发）。
    $scanDeadline = (Get-Date).AddMinutes(20)
    while ((Get-Date) -lt $scanDeadline) {
        $inflight = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -match 'rebalance_ens\.py' }
        if (-not $inflight) { break }
        Log "  检测到 in-flight ENS 换仓进程（pid=$($inflight.ProcessId -join ',')），等待其结束后再判定是否兜底"
        Start-Sleep -Seconds 60
    }
    $stillInflight = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match 'rebalance_ens\.py' }
    if ($stillInflight) {
        $msg = "ENS $Date 换仓进程(pid=$($stillInflight.ProcessId -join ',')) 超过 20 分钟未结束（疑似挂死），guard 放弃自动兜底。请人工核查该进程与当日 orders，勿并发重跑。"
        Log "!! $msg"
        & $py "push_alert_card.py" --title "ENS guard: in-flight 换仓疑似挂死" --body $msg --level error 2>&1 | ForEach-Object { Log $_ }
        Pop-Location
        exit 1
    }

    $already = $false
    # 标记1（2026-10-22 起）：账本当日有成交 → ENS 已真实下单
    # 原标记「桥 cmd/orders_<date>.json 已存在」随文件桥作废（改为 xtquant 直连）。
    $ensTradeLog = "D:\QMT_POOL\p16_ensemble_bridge\ens_trade_log.csv"
    if (Test-Path $ensTradeLog) {
        $ensDatePrefix = $Date.Substring(0,4) + "-" + $Date.Substring(4,2) + "-" + $Date.Substring(6,2)
        $ensRows = Import-Csv $ensTradeLog | Where-Object { $_.time -like "$ensDatePrefix*" }
        if ($ensRows) { $already = $true; Log "  账本 ens_trade_log.csv 当日有 $($ensRows.Count) 条成交 → ENS 已下单，跳过" }
    }
    # 标记2：正式 plan json 存在（非 .dryrun）→ 当日 rebalance_ens 已执行（含 NOOP 无买卖也算执行，T-20260915-001 修正）
    if (-not $already) {
        $planJson = Join-Path $dataDir "rebalance_g2_ens\rebalance_g2_ens_$Date.json"
        if (Test-Path $planJson) {
            try {
                $plan = Get-Content $planJson -Raw -Encoding UTF8 | ConvertFrom-Json
                # 正式 json 由 --live 执行写出（NOOP 时 orders 空但 json 存在）
                if ($plan.written -eq $true) {
                    $already = $true; Log "  rebalance_g2_ens_$Date.json written=true → ENS 已执行（含 NOOP），跳过"
                    if ($plan.orders -and $plan.orders.Count -gt 0) { Log "    当日计划含 $($plan.orders.Count) 条指令" }
                } elseif ($null -eq $plan.written) {
                    # 旧格式无 written 字段：文件存在视为已执行（兼容历史）
                    $already = $true; Log "  rebalance_g2_ens_$Date.json 已存在（旧格式）→ ENS 已执行，跳过"
                } else {
                    Log "  plan 存在但 written=false（dry-run 残留？），继续兜底"
                }
            } catch { Log "  !! 读取 $planJson 失败: $_" }
        }
    }
    # 标记3：兜底锁
    $lock = Join-Path $logDir "rebalance_ens_guard_$Date.lock"
    if (-not $already -and (Test-Path $lock)) { $already = $true; Log "  兜底锁已存在（$lock）→ $Date 已兜底过，跳过" }
    if ($already) {
        if ($CheckOnly) { Log "[CheckOnly] 检测完成：ENS 已执行，无需兜底"; exit 0 }
        exit 0
    }
    Log "  $Date ENS 09:52 换仓未执行，启动兜底"

    # 候选就绪检查（Quant_P16_G2Candidates_Night 20:05 预生成，含 g2_ens 副本；宁缺毋滥由 rebalance_ens 内置）
    $ensSel = Join-Path $dataDir "selections\g2_ens"
    $candFiles = Get-ChildItem $ensSel -Filter "*_g2_top10.csv" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending
    if (-not $candFiles) {
        $msg = "ENS $Date 09:52 换仓未执行，且候选目录 $ensSel 无任何 _g2_top10.csv（候选管道 20:05 未产出）。兜底无法补跑，请人工核查 Quant_P16_G2Candidates_Night。"
        Log "!! $msg"
        if (-not $CheckOnly) {
            & $py "push_alert_card.py" --title "ENS 09:52 换仓漏触发(候选缺失)" --body $msg --level error 2>&1 | ForEach-Object { Log $_ }
            # 失败不写锁，exit 1 可见
            Pop-Location
            exit 1
        }
        Pop-Location
        exit 0
    }
    $latestCand = ($candFiles | Select-Object -First 1).Name
    Log "  最新候选: $latestCand"

    if ($CheckOnly) { Log "[CheckOnly] 检测完成：ENS 需兜底，将 dry-run 校验后 rebalance_ens.py --date $Date --live（本次仅检测，不执行）"; exit 0 }

    # 第一步：dry-run 校验（候选新鲜/门控 均内置；文件桥已作废，不再查桥存活）
    Log "  >> python rebalance_ens.py --date $Date (dry-run 校验)"
    & $py "rebalance_ens.py" --date $Date 2>&1 | ForEach-Object { Log $_ }
    $rc = $LASTEXITCODE
    Log "  >> dry-run exit=$rc"
    if ($rc -ne 0) {
        $msg = "ENS $Date guard 补跑 dry-run 校验失败（exit=$rc），未下单未写锁。请人工核查（候选新鲜/门控）。"
        Log "!! $msg"
        & $py "push_alert_card.py" --title "ENS guard 补跑 dry-run 失败" --body $msg --level error 2>&1 | ForEach-Object { Log $_ }
        Pop-Location
        exit 1
    }

    # 第二步：--live 真实下单（xtquant 直连 67014907，2026-10-22 起）
    Log "  >> python rebalance_ens.py --date $Date --live"
    & $py "rebalance_ens.py" --date $Date --live 2>&1 | ForEach-Object { Log $_ }
    $rc2 = $LASTEXITCODE
    Log "  >> live exit=$rc2"
    if ($rc2 -ne 0) {
        $msg = "ENS $Date guard 补跑 rebalance_ens --live 失败（exit=$rc2），未写锁供人工重试。请核对 ens_trade_log.csv 与账户持仓。"
        Log "!! $msg"
        & $py "push_alert_card.py" --title "ENS guard 补跑 rebalance 失败" --body $msg --level error 2>&1 | ForEach-Object { Log $_ }
        Pop-Location
        exit 1
    } else {
        New-Item -ItemType File -Path $lock -Force | Out-Null
        # P2-5（2026-11-03 对账告警）：live exit=0 ≠ 已下单——NOOP（零买卖指令）也 exit 0，
        # 旧文案一律打「已真实下单」会误导复盘。按 plan orders 数 + 账本当日成交如实区分。
        $nOrders = 0
        try {
            $planJson2 = Join-Path $dataDir "rebalance_g2_ens\rebalance_g2_ens_$Date.json"
            if (Test-Path $planJson2) {
                $plan2 = Get-Content $planJson2 -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($plan2.orders) { $nOrders = @($plan2.orders).Count }
            }
        } catch { Log "  !! 读取 plan json 失败（不影响锁与退出码）: $_" }
        $nFills = 0
        if (Test-Path $ensTradeLog) {
            $frows = Import-Csv $ensTradeLog | Where-Object { $_.time -like "$ensDatePrefix*" }
            if ($frows) { $nFills = @($frows).Count }
        }
        if ($nOrders -eq 0) {
            Log "  ENS 补跑完成：NOOP（无买卖指令，未下单）"
        } else {
            Log "  ENS 补跑成功：计划 $nOrders 条指令，账本当日成交 $nFills 条"
        }
    }
    Log "[guard] 完成"
    Pop-Location
    exit 0
} catch {
    Log "[guard] 异常: $_"
    Pop-Location
    exit 1
}
Pop-Location
exit 1
