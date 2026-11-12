# Register (or update) the monthly workspace-hygiene scan task (P5 anti-recurrence).
#
# ASCII-only on purpose: a .ps1 containing Chinese must carry exactly one UTF-8 BOM,
# and PowerShell 5.1 mis-decodes it otherwise. All paths here are ASCII; the scanner
# derives the Chinese P16 path internally, so no Chinese literal is embedded.
#
# Read-only scan (scripts/workspace_hygiene_check.py): detects root stray files,
# probe pile-up, P16 _tmp_ growth, and *.bak_* disk usage. Pushes a Feishu card only
# when a hard threshold is breached. S4U (session 0, no window, no GUI). Reversible.
#
# Cadence: every 4 weeks on Saturday 09:00 (approximately monthly; weekend = zero
# trading concurrency). New-ScheduledTaskTrigger has no -Monthly parameter and the
# MSFT_TaskMonthlyTrigger CIM path is fragile on this host, so a 4-week weekly
# trigger is used instead -- functionally equivalent for a periodic hygiene scan.
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File register_workspace_hygiene_task.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File register_workspace_hygiene_task.ps1 -At 09:00 -WeeksInterval 4
#   powershell -NoProfile -ExecutionPolicy Bypass -File register_workspace_hygiene_task.ps1 -Unregister
param(
    [switch]$Unregister,
    [string]$At = "09:00",
    [int]$WeeksInterval = 4,
    [string]$DayOfWeek = "Saturday"
)

$ErrorActionPreference = "Stop"
$taskName = "Quant_Workspace_Hygiene_Monthly"
$python = "C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe"
$script = "D:\QuantLab\scripts\workspace_hygiene_check.py"
$report = "D:\QuantLab\data\schedules\workspace_hygiene_latest.md"

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Output "unregistered: $taskName"
    exit 0
}

foreach ($p in @($python, $script)) {
    if (!(Test-Path $p)) { throw "missing: $p" }
}

# Ensure the runtime report directory exists (data/schedules is gitignored).
$reportDir = Split-Path $report -Parent
if (!(Test-Path $reportDir)) { New-Item -ItemType Directory -Path $reportDir -Force | Out-Null }

$action = New-ScheduledTaskAction -Execute $python `
    -Argument ('"{0}" --push --out "{1}"' -f $script, $report) `
    -WorkingDirectory "D:\QuantLab"

# Every $WeeksInterval weeks on $DayOfWeek at $At: read-only, seconds-long, weekend.
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $DayOfWeek -WeeksInterval $WeeksInterval -At $At

$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Highest

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings -Force | Out-Null

# Readback: verify what was actually stored (AGENTS hard rule for task registration).
$t = Get-ScheduledTask -TaskName $taskName
Write-Output ("registered: {0}" -f $t.TaskName)
Write-Output ("  exec : {0}" -f $t.Actions[0].Execute)
Write-Output ("  args : {0}" -f $t.Actions[0].Arguments)
Write-Output ("  logon: {0} / {1}" -f $t.Principal.LogonType, $t.Principal.RunLevel)
Write-Output ("  trig : {0} DaysOfWeek={1} WeeksInterval={2}" -f $t.Triggers[0].StartBoundary, ($t.Triggers[0].DaysOfWeek -join ","), $t.Triggers[0].WeeksInterval)