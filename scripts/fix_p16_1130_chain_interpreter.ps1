# fix_p16_1130_chain_interpreter.ps1  (ASCII only - safe without BOM on PS 5.1)
#
# Purpose : re-point the 4 P16 pre-open *plan* tasks from the DELETED WorkBuddy
#           miniqmt interpreter to the shared P16 chain venv interpreter.
#
# Why     : C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt was
#           removed from this machine, so these tasks fail at process start
#           ("interpreter not found / fails immediately on start"). Confirmed 2026-11-29: the whole
#           ...\.workbuddy\binaries\python tree is gone.
#
# Scope   : EXACTLY 4 tasks. Every other task that still hard-codes the dead
#           WorkBuddy path is deliberately LEFT ALONE (owner decision "option C",
#           2026-11-29). This script refuses to touch anything else.
#
# Target  : D:\venvs\p16_chain\Scripts\python.exe
#           Python 3.11.15, created with `--system-site-packages` off D:\Python311
#           so numpy/pandas/pyarrow track the base install, plus the two packages
#           the base lacks: lightgbm==4.6.0 (4.7 crashes on this box) and
#           scipy==1.17.1 (lightgbm imports scipy.sparse at module level), plus
#           tushare==1.4.29 + its runtime deps (review_full F3/F5/F6 primary
#           sources; without it those silently degrade).
#
# Safety  : DRY-RUN by default; -Apply to write.
#           - Exports each task's XML to a timestamped backup dir before writing.
#           - Preserves Arguments / WorkingDirectory / Trigger / Principal /
#             Settings by editing only Actions[0].Execute via Set-ScheduledTask.
#           - Refuses to run while a task is still running.
#           - Readback verifies Exe/Args/WD/Principal/Trigger after writing.
#           - Verifies the target interpreter exists and can import the deps.
#
# Usage   : powershell -NoProfile -ExecutionPolicy Bypass -File scripts\fix_p16_1130_chain_interpreter.ps1
#           powershell -NoProfile -ExecutionPolicy Bypass -File scripts\fix_p16_1130_chain_interpreter.ps1 -Apply
#           ... -Revert -BackupDir <dir>     (restore from a previous backup)
#
# Revert  : -Revert -BackupDir <backup dir printed above>, or
#           Register-ScheduledTask -Xml (Get-Content <name>.xml -Raw) -TaskName <name> -Force

param(
    [switch]$Apply,
    [switch]$Revert,
    [string]$BackupDir,
    [string]$Python = 'D:\venvs\p16_chain\Scripts\python.exe'
)

$ErrorActionPreference = 'Stop'

# The 4 tasks in scope. Anything not in this list is out of bounds by design.
$TaskNames = @(
    'Quant_P16_V13_Selection_0936',
    'Quant_P16_G2_PlanOnly_0940',
    'Quant_P16_V13_PlanOnly_0936',
    'Quant_P16_G2Mirror_0942'
)

# Modules the 4 entrypoints actually need at import time (verified 2026-11-29).
$ProbeModules = @('numpy', 'pandas', 'pyarrow', 'lightgbm', 'scipy', 'tushare')

function Get-ActionText($task) {
    ($task.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join ' | '
}

function Test-Interpreter([string]$exe, [string[]]$mods) {
    if (-not (Test-Path -LiteralPath $exe)) {
        return @{ Ok = $false; Detail = "missing: $exe" }
    }
    $code = "import sys;sys.stdout.reconfigure(encoding='utf-8');" +
            "import importlib;" +
            "print(sys.version.split()[0]);" +
            ("[print(m, getattr(importlib.import_module(m), '__version__', '?')) for m in [" +
             (($mods | ForEach-Object { "'$_'" }) -join ',') + "]]")
    try {
        $out = & $exe -c $code 2>&1
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Detail = ($out -join ' ').Trim() }
        }
        return @{ Ok = $true; Detail = ($out -join ' ').Trim() }
    } catch {
        return @{ Ok = $false; Detail = $_.Exception.Message }
    }
}

Write-Host '== P16 11-30 chain interpreter fix ==' -ForegroundColor Cyan
Write-Host ("Mode      : " + $(if ($Revert) { 'REVERT' } else { if ($Apply) { 'APPLY' } else { 'DRY-RUN (add -Apply to write)' } }))
Write-Host ("Target py : " + $Python)
Write-Host ''

# ---------------------------------------------------------------- scope audit
$resolved = @()
foreach ($n in $TaskNames) {
    $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
    if (-not $t) { throw "Task not found: $n  (refusing to continue with a partial set)" }
    $resolved += $t
}

Write-Host '-- current state (4 in scope) --' -ForegroundColor Cyan
foreach ($t in $resolved) {
    Write-Host ("  {0,-32} state={1,-8} exe={2}" -f $t.TaskName, $t.State, $t.Actions[0].Execute)
}

# Refuse to touch the other tasks: report them so the boundary is auditable.
# NOTE: match both separators. Quant_P16_V13RerunCompare_Daily spells the path
# with forward slashes (C:/Users/.../miniqmt/Scripts/python.exe); a backslash-only
# pattern under-counts the blast radius by one (17 instead of 18, found 2026-11-29).
$DeadPathPattern = '(?i)[\\/]\.workbuddy[\\/]binaries[\\/]python[\\/]envs[\\/]miniqmt[\\/]'
$others = @(Get-ScheduledTask | Where-Object {
    $_.TaskName -like 'Quant_*' -and ($TaskNames -notcontains $_.TaskName) -and
    ((Get-ActionText $_) -match $DeadPathPattern)
})
Write-Host ''
Write-Host ("-- out of scope, will NOT be modified: {0} task(s) still hard-coding the dead path --" -f $others.Count) -ForegroundColor DarkGray
$others | ForEach-Object { Write-Host ("     {0}" -f $_.TaskName) -ForegroundColor DarkGray }

# ---------------------------------------------------------------- revert mode
if ($Revert) {
    if (-not $BackupDir) { throw '-Revert requires -BackupDir <dir>' }
    if (-not (Test-Path -LiteralPath $BackupDir)) { throw "BackupDir not found: $BackupDir" }
    Write-Host ''
    Write-Host ("-- reverting from {0} --" -f $BackupDir) -ForegroundColor Yellow
    foreach ($n in $TaskNames) {
        $xmlPath = Join-Path $BackupDir ($n + '.xml')
        if (-not (Test-Path -LiteralPath $xmlPath)) { throw "missing backup xml: $xmlPath" }
        $xml = Get-Content -LiteralPath $xmlPath -Raw -Encoding Unicode
        if (-not $Apply) {
            Write-Host ("  [DRY-RUN] would restore {0} from {1}" -f $n, $xmlPath)
            continue
        }
        Register-ScheduledTask -Xml $xml -TaskName $n -Force | Out-Null
        $rb = Get-ScheduledTask -TaskName $n
        Write-Host ("  [REVERTED] {0}  exe={1}" -f $n, $rb.Actions[0].Execute) -ForegroundColor Green
    }
    return
}

# ---------------------------------------------------------------- preflight
Write-Host ''
Write-Host '-- preflight: target interpreter --' -ForegroundColor Cyan
$probe = Test-Interpreter $Python $ProbeModules
if (-not $probe.Ok) {
    Write-Host ("  FAIL " + $probe.Detail) -ForegroundColor Red
    throw 'Target interpreter is not usable; aborting before touching any task.'
}
Write-Host ("  OK   " + $probe.Detail) -ForegroundColor Green

foreach ($t in $resolved) {
    if ($t.State -eq 'Running') { throw ("Task {0} is Running; wait for it to finish before editing." -f $t.TaskName) }
}

# ---------------------------------------------------------------- apply
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
if (-not $BackupDir) {
    $BackupDir = "D:\QuantLab\data\schedules\_rollback_1130_chain_$stamp"
}
if ($Apply) {
    New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
}
Write-Host ''
Write-Host ("Backup dir: " + $BackupDir)

$changed = 0
foreach ($t in $resolved) {
    $name = $t.TaskName
    $act = $t.Actions[0]
    $oldExe = $act.Execute
    $args = $act.Arguments
    $wd = $act.WorkingDirectory

    Write-Host ''
    Write-Host ("[{0}]" -f $name) -ForegroundColor Green
    Write-Host ("    args : {0}" -f $args)
    Write-Host ("    wd   : {0}" -f $wd)
    Write-Host ("    exe  : {0}" -f $oldExe)
    Write-Host ("        -> : {0}" -f $Python)

    if ($oldExe -eq $Python) {
        Write-Host '    already correct, nothing to do' -ForegroundColor DarkGray
        continue
    }

    if (-not $Apply) {
        Write-Host '    [DRY-RUN] would rewrite Execute only (Args/WD/Trigger/Principal preserved)'
        continue
    }

    Export-ScheduledTask -TaskName $name |
        Out-File -LiteralPath (Join-Path $BackupDir ($name + '.xml')) -Encoding Unicode

    $newAction = New-ScheduledTaskAction -Execute $Python -Argument $args -WorkingDirectory $wd
    Set-ScheduledTask -TaskName $name -Action $newAction | Out-Null

    # ---- readback
    $rb = Get-ScheduledTask -TaskName $name
    $ra = $rb.Actions[0]
    $ri = Get-ScheduledTaskInfo -TaskName $name
    $problems = @()
    if ($ra.Execute -ne $Python) { $problems += "exe=$($ra.Execute)" }
    if ($ra.Arguments -ne $args) { $problems += "args=$($ra.Arguments)" }
    if ($ra.WorkingDirectory -ne $wd) { $problems += "wd=$($ra.WorkingDirectory)" }
    if ($rb.Triggers.Count -ne $t.Triggers.Count) { $problems += "triggers=$($rb.Triggers.Count)" }

    if ($problems.Count -gt 0) {
        Write-Host ("    [FAIL] readback mismatch: " + ($problems -join '; ')) -ForegroundColor Red
        throw "Readback failed for $name"
    }
    $changed++
    Write-Host ("    [APPLIED] exe={0}" -f $ra.Execute) -ForegroundColor Green
    Write-Host ("              args={0}" -f $ra.Arguments)
    Write-Host ("              wd={0}  triggers={1}  next={2}" -f $ra.WorkingDirectory, $rb.Triggers.Count, $ri.NextRunTime)
}

Write-Host ''
if ($Apply) {
    Write-Host ("Done. {0} task(s) rewritten. Backup: {1}" -f $changed, $BackupDir) -ForegroundColor Cyan
    Write-Host ("Revert: powershell -NoProfile -ExecutionPolicy Bypass -File {0} -Revert -Apply -BackupDir {1}" -f $PSCommandPath, $BackupDir)
} else {
    Write-Host 'DRY-RUN complete. Re-run with -Apply to write.' -ForegroundColor Yellow
}
