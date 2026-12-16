<#
.SYNOPSIS
    hub 58610 盘中看门狗：探 /health，连续失败则拉起 hub。

.DESCRIPTION
    为什么是「短任务 + 状态文件」而不是「09:20 起长跑循环到 14:57」：
      1. 与 AGENTS「hub 只在交易日盘中需要，不给系统留长跑进程」同一条精神 —— 看门狗自己
         更不该是个长跑进程：它比 hub 更简单，没有理由占一个进程一整天。
      2. 长跑循环一旦自己崩掉，没有人看它（看门狗需要一个看门狗）；短任务由 Windows
         任务计划驱动，崩一次只丢一个 5 分钟周期，下一轮自动恢复。
      3. 连续失败计数 / 重启配额必须跨进程存活 —— 落状态文件后语义与进程生命周期解耦，
         长跑循环放内存里反而在重启后丢失配额，容易打爆重启次数。
    代价：每 5 分钟起一个 powershell 进程（约 0.3–0.6 秒），相对 5 分钟周期可忽略。

    判定口径（与午报 `p16_midday_report.py` 的 hub 段一致）：
      · 探通 = HTTP 200 且能解析出 JSON（不要求 ok=true：计划未落盘时 ok=false 属正常）；
      · 连续失败 2 次才重启，单次抖动不动作（hub 每 3 秒被壳轮询，偶发 1 次超时很常见）；
      · 拉起后立即再探一次确认，确认失败才算 RESTART FAIL；
      · 同一时段（同一自然日）最多重启 3 次，超了停手并告警一次，不再重试。

    红线：本脚本**不修改** `qmt_signal_hub.ps1` 的 Start/Stop 语义，只调用它的 `-Mode Start`；
    不碰 09:15 / 15:10 两个既有计划任务的时间。

.PARAMETER NoPush
    不推飞书卡（只写日志）。测试与本地联调用。

.PARAMETER BaseUrl
    hub 基址，默认 http://127.0.0.1:58610。

.PARAMETER HubScript
    hub 启停脚本路径，默认 D:\QuantLab\scripts\qmt_signal_hub.ps1。测试时可指向假脚本。

.PARAMETER StateFile
    状态文件路径（连续失败计数 / 重启配额 / 心跳节流）。默认 data\schedules\hub_watchdog_state.json。

.PARAMETER LogFile
    日志文件路径。默认 data\schedules\hub_watchdog.log。

.PARAMETER Force
    跳过「交易日」与「09:20–14:57 时间窗」两道闸。仅供测试，生产任务不带此参数。

.PARAMETER TimeoutSec
    单次 /health 探测超时，默认 5 秒。
#>
param(
    [switch]$NoPush,
    [string]$BaseUrl = "http://127.0.0.1:58610",
    [string]$HubScript = "D:\QuantLab\scripts\qmt_signal_hub.ps1",
    [string]$StateFile = "",
    [string]$LogFile = "",
    [switch]$Force,
    [int]$TimeoutSec = 5
)

$ErrorActionPreference = "Continue"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$OutputEncoding = [System.Text.Encoding]::UTF8

$proj = "D:\QuantLab\projects\Project_16_LightGBM股票大师"
$sched = Join-Path $proj "data\schedules"
if (-not $StateFile) { $StateFile = Join-Path $sched "hub_watchdog_state.json" }
if (-not $LogFile) { $LogFile = Join-Path $sched "hub_watchdog.log" }
$calendar = Join-Path $proj "data\ashare_trade_dates.txt"
$pushScript = Join-Path $proj "push_alert_card.py"

# Python 解释器（脚本级：Test-TradeDay 与 Send-Alert 共用，别放进函数里变成局部变量）
$py = "D:\Python311\python.exe"
if (-not (Test-Path $py)) { $py = "D:/venvs/p16_chain/Scripts/python.exe" }

$MAX_RESTART = 3          # 同一自然日最多重启次数
$FAIL_THRESHOLD = 2       # 连续失败几次才重启
$HEARTBEAT_GAP_MIN = 30   # 正常时心跳日志最小间隔（分钟）
$WINDOW_START = "0920"
$WINDOW_END = "1457"

function Write-Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    try {
        $dir = Split-Path -Parent $LogFile
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        Add-Content -Path $LogFile -Value $line -Encoding UTF8
    } catch { }
    Write-Host $line
}

function Read-State {
    $blank = [ordered]@{
        date = ""; fail_streak = 0; restart_count = 0
        last_heartbeat_ts = ""; alerted = $false
    }
    try {
        if (Test-Path $StateFile) {
            $o = Get-Content -Path $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
            foreach ($k in @("date", "fail_streak", "restart_count", "last_heartbeat_ts", "alerted")) {
                if ($null -ne $o.$k) { $blank[$k] = $o.$k }
            }
        }
    } catch { }
    return $blank
}

function Write-State($st) {
    try {
        $dir = Split-Path -Parent $StateFile
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        $json = ($st | ConvertTo-Json -Depth 4)
        $tmp = "$StateFile.tmp"
        [System.IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
        Move-Item -LiteralPath $tmp -Destination $StateFile -Force
    } catch {
        Write-Log "[WATCHDOG] 状态写入失败：$($_.Exception.Message)"
    }
}

function Test-TradeDay {
    # 判不出来一律当非交易日（fail-closed）：非交易日误跑会去拉起 hub，
    # 留下一个没人停的长跑进程，比漏检一天的代价大得多。
    try {
        if (-not (Test-Path $py)) { return $false }
        $code = "import sys; sys.path.insert(0, r'$proj'); import is_trade_day as ITD, datetime; " +
                "r = ITD.is_trade_day(datetime.date.today(), ITD.load_calendar()); " +
                "sys.stdout.write('1' if (r.get('is_trade_day') if isinstance(r, dict) else r) else '0')"
        $out = & $py -c $code 2>&1
        $txt = ($out | Out-String).Trim()
        return ($txt -match "1\s*$")
    } catch {
        return $false
    }
}

function Test-Health {
    # 只要 HTTP 200 且能解析成 JSON 就算「活着」。**不判 ok=true**：
    # 当日计划未落盘时 /health 的 ok=false、reason=plan_file_missing 属设计内状态，
    # 拿它当「hub 挂了」会导致每天 09:20 就误重启一次。
    try {
        $r = Invoke-WebRequest -Uri ("{0}/health" -f $BaseUrl.TrimEnd('/')) -TimeoutSec $TimeoutSec -UseBasicParsing
        if ($r.StatusCode -ne 200) { return @{ ok = $false; why = "HTTP $($r.StatusCode)" } }
        $body = $r.Content
        if ($body -is [byte[]]) { $body = [System.Text.Encoding]::UTF8.GetString($body) }
        $null = ($body | ConvertFrom-Json)
        return @{ ok = $true; why = "" }
    } catch {
        return @{ ok = $false; why = $_.Exception.Message }
    }
}

function Invoke-HubStart {
    if (-not (Test-Path $HubScript)) { return @{ ok = $false; why = "hub 脚本不存在：$HubScript" } }
    try {
        $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $HubScript -Mode Start 2>&1
        $rc = $LASTEXITCODE
        $txt = (($out | Out-String) -split "`r?`n" | Where-Object { $_.Trim() }) -join " | "
        if ($txt.Length -gt 300) { $txt = $txt.Substring($txt.Length - 300) }
        return @{ ok = ($rc -eq 0); why = "exit=$rc $txt" }
    } catch {
        return @{ ok = $false; why = $_.Exception.Message }
    }
}

function Send-Alert($title, $body) {
    if ($NoPush) { Write-Log "[WATCHDOG] --NoPush：跳过告警推送"; return }
    try {
        if (-not (Test-Path $pushScript)) { Write-Log "[WATCHDOG] 告警脚本不存在，仅日志留痕"; return }
        $env:LARK_SRC_TAG = "[QD]"
        & $py -X utf8 $pushScript --title $title --body $body --level warn 2>&1 | ForEach-Object { Write-Log "  push: $_" }
    } catch {
        Write-Log "[WATCHDOG] 告警推送异常：$($_.Exception.Message)"
    }
}

# ---------------- main ----------------
$today = Get-Date -Format "yyyyMMdd"
$hhmm = Get-Date -Format "HHmm"

if (-not $Force) {
    if ($hhmm -lt $WINDOW_START -or $hhmm -gt $WINDOW_END) {
        Write-Host "[WATCHDOG] 时间窗外（$hhmm 不在 $WINDOW_START-$WINDOW_END），退出"
        exit 0
    }
    if (-not (Test-TradeDay)) {
        Write-Log "[WATCHDOG] 非交易日或日历不可判，跳过（fail-closed）"
        exit 0
    }
}

$st = Read-State
if ($st["date"] -ne $today) {
    # 跨日重置配额与计数（失败计数也不该跨日继承）
    $st["date"] = $today
    $st["fail_streak"] = 0
    $st["restart_count"] = 0
    $st["last_heartbeat_ts"] = ""
    $st["alerted"] = $false
}

$probe = Test-Health
if ($probe.ok) {
    if ($st["fail_streak"] -ne 0) {
        Write-Log "[WATCHDOG] 探通（此前连续失败 $($st['fail_streak']) 次，清零）"
        $st["fail_streak"] = 0
    }
    $last = [string]$st["last_heartbeat_ts"]
    $due = $true
    if ($last) {
        try {
            $dt = [datetime]::ParseExact($last, "yyyy-MM-dd HH:mm:ss", $null)
            $due = ((Get-Date) - $dt).TotalMinutes -ge $HEARTBEAT_GAP_MIN
        } catch { $due = $true }
    }
    if ($due) {
        Write-Log "[WATCHDOG] HEARTBEAT ok $BaseUrl（失败计数 0，已重启 $($st['restart_count'])/$MAX_RESTART）"
        $st["last_heartbeat_ts"] = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    }
    Write-State $st
    exit 0
}

# ---- 探不通 ----
$st["fail_streak"] = [int]$st["fail_streak"] + 1
# 不写成 "(3/2)" 这种分子超分母的形式：streak 会一直累加（用于记录「连续坏了多久」），
# 而阈值是触发条件不是上限，混在一起读像 bug。阈值只在需要时单独标注。
$streak_txt = if ([int]$st["fail_streak"] -le $FAIL_THRESHOLD) {
    "$($st['fail_streak'])/$FAIL_THRESHOLD"
} else {
    "$($st['fail_streak'])（已过阈值 $FAIL_THRESHOLD）"
}
Write-Log "[WATCHDOG] PROBE FAIL $streak_txt $BaseUrl 原因：$($probe.why)"

if ($st["fail_streak"] -lt $FAIL_THRESHOLD) {
    Write-State $st
    exit 0
}

if ([int]$st["restart_count"] -ge $MAX_RESTART) {
    if (-not $st["alerted"]) {
        Write-Log "[WATCHDOG] RESTART FAIL 已达本时段重启上限（$MAX_RESTART 次），停手不再重试"
        Send-Alert "hub 58610 看门狗停手" ("连续探测失败 $($st['fail_streak']) 次；本日已重启 $($st['restart_count']) 次（上限 $MAX_RESTART），看门狗已停手。" +
            "`n最后错误：$($probe.why)`n需人工核对 hub 进程与 qmt_signal_hub.log。")
        $st["alerted"] = $true
    }
    Write-State $st
    exit 1
}

Write-Log "[WATCHDOG] 连续失败 $($st['fail_streak']) 次，尝试拉起 hub（本日第 $([int]$st['restart_count'] + 1)/$MAX_RESTART 次）"
$st["restart_count"] = [int]$st["restart_count"] + 1
$start = Invoke-HubStart
Start-Sleep -Milliseconds 800
$again = Test-Health
if ($again.ok) {
    Write-Log "[WATCHDOG] RESTART ok $BaseUrl（第 $($st['restart_count']) 次）"
    $st["fail_streak"] = 0
    $st["last_heartbeat_ts"] = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-State $st
    exit 0
}

$why = "拉起后仍不可达：$($again.why)；start: $($start.why)"
Write-Log "[WATCHDOG] RESTART FAIL $why"
if ([int]$st["restart_count"] -ge $MAX_RESTART -and -not $st["alerted"]) {
    Send-Alert "hub 58610 看门狗停手" ("本日已重启 $($st['restart_count']) 次（上限 $MAX_RESTART），最后一次仍失败。" +
        "`n$why`n需人工核对 hub 进程与 qmt_signal_hub.log。")
    $st["alerted"] = $true
}
Write-State $st
exit 1
