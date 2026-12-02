<#
p16_report_timeout.ps1 — P16 报告链路超时包装器
创建：2026-12-03（W15 / A1 方案，YG 拍板「8 加上」）

为什么需要：Quant_P16_DE_Report_Close(16:50) / Midday(12:00) 原先直接跑
python.exe <script>.py，卡住时只能等计划任务 ExecutionTimeLimit(PT20M) 硬杀，
日志里看不出「卡在哪一步、被谁杀」。本包装器先于任务层落 TIMEOUT 证据。

关键口径：
  · 默认超时 900 秒（15 分钟），必须小于任务层 PT20M，否则永远轮不到本包装器触发；
  · 超时返回 124，正常结束透传子进程退出码；
  · 超时用 taskkill /T /F 杀进程树（含 push_alert_card.py 子进程）；
  · 日志 data/schedules/p16_report_timeout_<task>_<yyyyMMdd>.log（UTF-8 无 BOM，追加）。

实现说明（2026-12-03 实测修正）：本机 PS 5.1 下，`Start-Job` 宿主里再 `Start-Process`
重定向 stdout/stderr 会让 python 卡在启动阶段（CPU=0、输出 0 字节，连 `python -c "print(1)"`
都挂）；直接 `Start-Process -PassThru` 则正常。故改为**不用 Job**：直接拿真实 PID，
轮询 `HasExited` 等超时，超时按该 PID 杀整棵树。语义与 W14 验证版一致。

参数：
  -Task close|midday     必填，映射到 p16_close_report.py / p16_midday_report.py
  -TimeoutSec            默认 900；仅故障注入时改小
  -NoPush                透传 --no-push（验证用，不推飞书）
  -PythonScript          仅测试用：覆盖 -Task 映射的脚本路径

退出码：子进程退出码原样透传 / 124 超时 / 2 环境缺失（解释器或脚本不存在）
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("close", "midday")]
    [string]$Task,

    [int]$TimeoutSec = 900,

    [switch]$NoPush,

    [string]$PythonScript = ""
)

$ErrorActionPreference = "Continue"

$py = "D:\venvs\p16_chain\Scripts\python.exe"
$map = @{ "close" = "p16_close_report.py"; "midday" = "p16_midday_report.py" }
$sched = Join-Path $PSScriptRoot "data\schedules"
if (-not (Test-Path -LiteralPath $sched)) {
    New-Item -ItemType Directory -Path $sched -Force | Out-Null
}
$day = Get-Date -Format "yyyyMMdd"
$log = Join-Path $sched ("p16_report_timeout_" + $Task + "_" + $day + ".log")
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Write-Log([string]$line) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    [System.IO.File]::AppendAllText($log, "[$ts] " + $line + [Environment]::NewLine, $utf8)
}

if ($PythonScript -ne "") {
    $target = $PythonScript
} else {
    $target = Join-Path $PSScriptRoot $map[$Task]
}

Write-Log "==== 报告包装器开始 task=$Task timeout=${TimeoutSec}s pid=$PID ===="
Write-Log "PY=$py"
Write-Log "TARGET=$target"

if (-not (Test-Path -LiteralPath $py)) {
    Write-Log "[ERROR] 解释器不存在：$py"
    exit 2
}
if (-not (Test-Path -LiteralPath $target)) {
    Write-Log "[ERROR] 脚本不存在：$target"
    exit 2
}

# 停机开关（AGENTS 硬规则）：存在即整轮跳过，连 python 都不拉起。
$offSwitch = Join-Path $sched ("p16_" + $Task + "_report_off")
if (Test-Path -LiteralPath $offSwitch) {
    Write-Log "[SKIP] 停机开关存在（$offSwitch）——本轮不执行"
    Write-Log "==== 报告包装器结束 rc=0（skip） ===="
    exit 0
}

$extra = @()
if ($NoPush) { $extra += "--no-push" }
$argLine = '"' + $target + '"'
foreach ($a in $extra) { $argLine = $argLine + " " + $a }

$tag = [guid]::NewGuid().ToString("N")
$outF = Join-Path $sched ("p16_report_timeout_" + $tag + ".out.txt")
$errF = Join-Path $sched ("p16_report_timeout_" + $tag + ".err.txt")

# 直接拿真实 PID：只等 python 自己，超时按该 PID 杀整棵树
# （push_alert_card.py 这类孙进程一并清掉）。
$started = Get-Date
$proc = Start-Process -FilePath $py -ArgumentList $argLine -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $outF -RedirectStandardError $errF
# PS 5.1 坑：Start-Process -PassThru 返回的 Process 对象若不先取 Handle，
# 子进程退出后句柄被回收，$proc.ExitCode 恒为 0。先固化句柄再等退出。
$null = $proc.Handle
$childPid = $proc.Id
Write-Log "CHILD_PID=$childPid"

$rc = $null
while ($true) {
    if ($proc.HasExited) {
        $proc.WaitForExit()
        $rc = [int]$proc.ExitCode
        $elapsed = [int]((Get-Date) - $started).TotalSeconds
        Write-Log "[DONE] rc=$rc elapsed=${elapsed}s"
        break
    }
    $elapsed = ((Get-Date) - $started).TotalSeconds
    if ($elapsed -ge $TimeoutSec) {
        Write-Log "[TIMEOUT] 超过 ${TimeoutSec}s 未返回，终止进程树 pid=$childPid"
        & taskkill.exe /T /F /PID $childPid 2>&1 | ForEach-Object { Write-Log ("[taskkill] " + $_) }
        Start-Sleep -Seconds 2
        $left = Get-Process -Id $childPid -ErrorAction SilentlyContinue
        if ($null -eq $left) { Write-Log "[TIMEOUT] LEFTOVER_PROC=0" }
        else { Write-Log "[TIMEOUT] LEFTOVER_PROC=1 pid=$childPid" }
        Write-Log "[TIMEOUT] elapsed=$([int]$elapsed)s rc=124"
        $rc = 124
        break
    }
    Start-Sleep -Milliseconds 500
}

foreach ($f in @($outF, $errF)) {
    if (Test-Path -LiteralPath $f) {
        $body = [System.IO.File]::ReadAllText($f, [System.Text.Encoding]::UTF8)
        if ($body.Length -gt 0) {
            $label = if ($f -eq $outF) { "STDOUT" } else { "STDERR" }
            Write-Log "---- $label begin ----"
            [System.IO.File]::AppendAllText($log, $body.TrimEnd() + [Environment]::NewLine, $utf8)
            Write-Log "---- $label end ----"
        }
        Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue
    }
}

Write-Log "==== 报告包装器结束 task=$Task rc=$rc ===="
exit $rc
