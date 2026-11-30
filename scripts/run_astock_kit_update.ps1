# astock_kit 在线补充数据每日更新包装脚本 (Windows 计划任务入口)
# 工作日下午盘后 17:30 执行, 落地 data/astock_kit_data/<YYYYMMDD>/
$ErrorActionPreference = "Stop"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# 停机开关（AGENTS §9：编辑被计划任务调用的脚本前先落开关；本脚本自身也认开关）
$offSwitch = "D:\QuantLab\data\schedules\astock_kit_update_off"
if (Test-Path $offSwitch) {
    Write-Host "[STOP] 停机开关存在（$offSwitch）——本轮跳过"
    exit 0
}

# 2026-11-30（T-20261130-003）：原硬编码
#   `C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe`
# 该 venv 整树在 11-28 17:40~11-29 01:00 之间被删，任务 11-30 17:30 起 Result=1。
# 改为候选链：p16_chain（实测 3.11.15）优先，旧路径留作回退。
# 依赖实测：update_astock_kit.py 只用标准库 + `data.astock_kit`（零第三方依赖；
# mootdx 是 astock_kit 的可选行情源，未安装时只有 tdx_* 系列函数不可用，不影响主流程）。
$pyCands = @(
    "D:\venvs\p16_chain\Scripts\python.exe",
    "C:\Users\Administrator\.workbuddy\binaries\python\envs\miniqmt\Scripts\python.exe"
)
$py = $null
foreach ($c in $pyCands) { if (Test-Path $c) { $py = $c; break } }
if (-not $py) {
    $g = Get-Command python -ErrorAction SilentlyContinue
    if ($g) { $py = $g.Source }
}
if (-not $py) { Write-Error "找不到可用 Python（候选：$($pyCands -join ' | ')）"; exit 2 }

$script = "D:\QuantLab\scripts\update_astock_kit.py"
if (-not (Test-Path $script)) { Write-Error "更新脚本不存在: $script"; exit 2 }

# 依赖预检：astock_kit 导入失败必须报错，不能带着坏解释器跑到一半
& $py -c "import sys; sys.path.insert(0, r'D:\QuantLab'); import data.astock_kit" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Error "依赖预检失败（$py -c import data.astock_kit）"; exit 2 }

& $py $script
exit $LASTEXITCODE
