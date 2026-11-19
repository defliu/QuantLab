# coding: utf-8
# Project_16 夜间检修计划任务包装（T-20260910-006，每日 01:00）
# 背景：nightly_check.py 体检脚本（A-G 模块：数据/面板/模型/数据源/QMT/环境/报告）
#       自 2026-09-03 建立以来无计划任务调度，纯手动/agent 会话跑。
# 挂载后：每日 01:00 自动体检 + --fix 自动修复（面板重刷/增量重下/熔断恢复），
#         FAIL 时 exit 1（LastTaskResult 可观察），报告落 data/cache/nightly_check_<date>.md。
# 注：--push-alert 未启用（推送由检修指令按报告执行飞书推送，脚本内当前无实际推送实现）。
# 注：不设 $ErrorActionPreference = "Stop"——PS5.1 下 Native 命令(python) stderr 经重定向会触发
# ErrorRecord，Stop 策略会静默终止脚本（17:17 首跑失败的根因，T-20260910-006）。run_scheduled.ps1 同口径。
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$proj = "D:\QuantLab\projects\Project_16_LightGBM股票大师"
$log = Join-Path $proj "data\schedules\nightly_check_task.log"
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null

# 停机开关（AGENTS 硬规则：改被计划任务调用的脚本前先落开关；2026-11-19 补）
# 存在即整轮跳过，exit 0；改脚本/排障期间落这个文件，改完删掉再看下一槽日志。
$stopSwitch = Join-Path $proj "data\schedules\nightly_check_off"
if (Test-Path $stopSwitch) {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] !! 停机开关存在（$stopSwitch），本轮跳过" -Encoding UTF8
    exit 0
}

# Python 探测（与 run_scheduled.ps1 Get-GoodPy 同口径：需带 numpy/lightgbm）
# T-20261012-001：候选顺序修正，与 run_scheduled.ps1 同批修复。原候选只有
# `Get-Command python`（本机=WindowsApps 商店 stub，exit 9009）与 $FALLBACK_PY
# （TRAE SOLO 内置，缺 encodings 已损坏），均测不过即 exit 1；唯一可用的
# miniqmt venv 未列入候选，故必须补为首选。
$MINIQMT_PY = "C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe"
$FALLBACK_PY = "C:\Users\Administrator\AppData\Roaming\TRAE SOLO CN\ModularData\ai-agent\vm\tools\python\python.exe"
$py = $null
$cands = @()
if (Test-Path $MINIQMT_PY) { $cands += $MINIQMT_PY }
$p = (Get-Command python -ErrorAction SilentlyContinue).Source
if ($p) { $cands += $p }
if (Test-Path $FALLBACK_PY) { $cands += $FALLBACK_PY }
foreach ($c in $cands) {
    try {
        $v = & $c -c "import numpy, lightgbm; print('OK')" 2>$null | Select-Object -Last 1
        if ($v -eq 'OK') { $py = $c; break }
    } catch { }
}
if (-not $py) {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] !! 未找到带 numpy/lightgbm 的 Python" -Encoding UTF8
    exit 1
}

$ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
Add-Content -Path $log -Value "[$ts] ==== 夜间检修开始（fix 开启）====" -Encoding UTF8
& $py -u (Join-Path $proj "scripts\nightly_check.py") --fix *>> $log
$rc = $LASTEXITCODE
Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] nightly_check exit=$rc（非 0 = 有 FAIL 项）" -Encoding UTF8

# 2026-11-19：TRAE 面板退役后 01:00 晨报/飞书推送断链（data/real/盘前就绪晨报_*.md 停在 10-28），
# 迁到脚本层：读本轮检修报告 → 写晨报 md → 推一张飞书卡。推送失败不改变检修任务退出码。
$reportScript = Join-Path $proj "scripts\nightly_report.py"
if (Test-Path $reportScript) {
    & $py -u $reportScript *>> $log
    $rcReport = $LASTEXITCODE
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] nightly_report exit=$rcReport（0=已推/已跳过，非 0 见日志）" -Encoding UTF8
} else {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] !! nightly_report.py 缺失，本轮跳过晨报推送" -Encoding UTF8
}
exit $rc
