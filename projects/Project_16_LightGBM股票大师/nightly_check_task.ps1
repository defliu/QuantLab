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

# Python 探测（T-20261129-001 重写）
# 旧口径 `import numpy, lightgbm` 是历史遗留：nightly_check.py 模块级只 import 标准库，
# lightgbm 从头到尾没被它 import（模型训练/预测由 deploy_predict*.py 另跑）。真正需要的是
# pandas + pyarrow（A1 主库/ A3 moneyflow / B1 面板 / B6 merged 全走 read_parquet，A1 首选
# pyarrow row-group statistics），外加 --fix 腿调 refresh_panel_v3.py 需要的 numpy。
#
# 2026-11-29 断链根因：首选候选 `C:\Users\Administrator\.workbuddy\...\miniqmt\Scripts\python.exe`
# 随 WorkBuddy 于 2026-11-28 上午被整体移除（目录已不存在，非解释器损坏）。其余候选本机实测
# 全部测不过——`Get-Command python` = WindowsApps 商店 stub；$FALLBACK_PY = TRAE SOLO 内置
# 缺 encodings（No module named 'encodings'）——于是 11-29 01:00 起每轮都打
# `!! 未找到带 numpy/lightgbm 的 Python` 并 exit 1，检修报告停更（11-28 01:13 exit=0 是最后一轮）。
#
# 现口径：以本机常驻研究环境 D:\Python311\python.exe（3.11.15 + numpy 2.4.6 / pandas 3.0.5 /
# pyarrow 25.0.1）为首选，与 scripts/qmt_signal_hub.ps1 的 $python 同源；旧 miniqmt 路径保留为
# 次选（将来 WorkBuddy 若恢复无需再改）。候选清单同时进日志，失败时能直接看出试过哪些。
$PRIMARY_PY = "D:\Python311\python.exe"
$MINIQMT_PY = "C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe"
$FALLBACK_PY = "C:\Users\Administrator\AppData\Roaming\TRAE SOLO CN\ModularData\ai-agent\vm\tools\python\python.exe"
$PROBE = "import numpy, pandas, pyarrow; print('OK')"
$py = $null
$cands = @()
if (Test-Path $PRIMARY_PY) { $cands += $PRIMARY_PY }
if (Test-Path $MINIQMT_PY) { $cands += $MINIQMT_PY }
$p = (Get-Command python -ErrorAction SilentlyContinue).Source
if ($p) { $cands += $p }
if (Test-Path $FALLBACK_PY) { $cands += $FALLBACK_PY }
foreach ($c in $cands) {
    try {
        $v = & $c -c $PROBE 2>$null | Select-Object -Last 1
        if ($v -eq 'OK') { $py = $c; break }
    } catch { }
}
if (-not $py) {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] !! 未找到带 numpy/pandas/pyarrow 的 Python（候选: $($cands -join ' | ')）" -Encoding UTF8
    exit 1
}
Add-Content -Path $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Python = $py" -Encoding UTF8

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
