# Register the daily QMT down_queue rotation task (2026-12-02).
#
#   Quant_QMT_DownQueueRotate   daily 20:00 -> qmt_down_queue_rotate.py --apply
#
# Why 20:00: after the 20:54/21:10 client self-restarts and after the trading
# session, so a rotation run never races a client restart or an order window.
# The client does not lock these buffers (verified 2026-12-02: rename works while
# the client runs), so no stop/restart is needed.
#
# Safety: the python script itself hard-codes the only allowed client dir
# (D:\国金QMT交易端模拟) and exits 5 for anything else, so a bad argument can never
# reach the real-money client or the sandbox. This wrapper only wires the task.
#
# Stop switch: if data\schedules\qmt_down_queue_rotate_off exists the script exits 0
# without touching anything (same convention as other QMT wrappers).
#
# This file does NOT register anything on import; run it by hand:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/register_qmt_down_queue_rotate_task.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/register_qmt_down_queue_rotate_task.ps1 -Unregister
#
# ASCII-only on purpose (PS 5.1 decodes BOM-less files as ANSI/GBK); all Chinese
# paths are produced by the python script, never embedded here.
param(
    [switch]$Unregister,
    [string]$At = "20:00"
)
$ErrorActionPreference = "Stop"

$taskName = "Quant_QMT_DownQueueRotate"
$python = "D:\venvs\p16_chain\Scripts\python.exe"
$script = "D:\QuantLab\scripts\qmt_down_queue_rotate.py"
$offSwitch = "D:\QuantLab\data\schedules\qmt_down_queue_rotate_off"

if ($Unregister) {
    try {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction Stop
        Write-Output ("UNREGISTERED " + $taskName)
    } catch {
        Write-Output ("SKIP " + $taskName + " (" + $_.Exception.Message + ")")
    }
    exit 0
}

foreach ($p in @($python, $script)) {
    if (!(Test-Path $p)) { throw ("missing: " + $p) }
}

$schedDir = Split-Path $offSwitch -Parent
if (!(Test-Path $schedDir)) { New-Item -ItemType Directory -Path $schedDir -Force | Out-Null }

# The stop switch is enforced inside the python script (exit 0, nothing touched),
# so the task action stays a plain direct invocation with no shell quoting layer.
$action = New-ScheduledTaskAction -Execute $python `
    -Argument ('"{0}" --apply' -f $script) `
    -WorkingDirectory "D:\QuantLab"

$trigger = New-ScheduledTaskTrigger -Daily -At $At

# S4U: console process only, no GUI client is started or restarted by this task.
$userId = "$env:USERDOMAIN\$env:USERNAME"
if ([string]::IsNullOrWhiteSpace($env:USERDOMAIN)) { $userId = "Administrator" }
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType S4U -RunLevel Highest

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings -Force | Out-Null

$t = Get-ScheduledTask -TaskName $taskName
$i = Get-ScheduledTaskInfo -TaskName $taskName
Write-Output ("READBACK {0} state={1} logon={2}/{3} at={4} args={5} next={6}" -f `
    $t.TaskName, $t.State, $t.Principal.LogonType, $t.Principal.RunLevel,
    $t.Triggers[0].StartBoundary, $t.Actions[0].Arguments, $i.NextRunTime)
