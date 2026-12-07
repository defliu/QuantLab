# coding: utf-8
# ============================================================
# QuantLab 夸克数据分享每周更新检查 · 计划任务包装脚本
# 用法:
#   powershell -NoProfile -ExecutionPolicy Bypass -File run_quark_share_update.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File run_quark_share_update.ps1 -DryRun
# 业务逻辑全部在 scripts/quark_share_update.py（纯标准库，不依赖 LLM）。
# 本脚本只负责: 固定解释器路径 / 固定 node PATH / 落盘调度层日志 / 透传退出码。
#
# 关键点（勿删）:
#   1) 必须用绝对 python 路径。S4U 计划任务环境下 PATH 里没有 python。
#   2) 必须显式补 node 目录。quark_share_update.py 内部 shutil.which("node") 找不到就退 2。
#   3) 日志用 UTF8 追加，避免中文落盘乱码。
# 退出码透传: 0 正常 / 1 有失败项 / 2 前置不满足 / 3 脚本异常
# ============================================================
param(
    [switch]$DryRun,
    [switch]$NoPush,
    [switch]$NoShare1
)
$ErrorActionPreference = "Continue"

# 停机开关（AGENTS §9：编辑被计划任务调用的脚本前先落开关；本脚本自身也认开关）
$offSwitch = "D:/QuantLab/data/schedules/quark_share_update_off"
if (Test-Path $offSwitch) {
    Write-Host "[STOP] 停机开关存在（$offSwitch）——本轮跳过"
    exit 0
}

# 2026-11-30（T-20261130-003）：原硬编码
#   `C:/Users/Administrator/.workbuddy/binaries/python/envs/miniqmt/Scripts/python.exe`
# 该 venv 整树在 11-28 17:40~11-29 01:00 之间被删，任务 11-30 03:00 起 Result=2。
# 改为候选链：p16_chain（实测 3.11.15）优先，旧路径留作回退；quark_share_update.py 仅标准库。
$script = "D:/QuantLab/scripts/quark_share_update.py"
$log = "D:/QuantLab/data/quark_share_update/scheduler.log"
$pyCands = @(
    "D:/venvs/p16_chain/Scripts/python.exe",
    "C:/Users/Administrator/.workbuddy/binaries/python/envs/miniqmt/Scripts/python.exe"
)
$py = $null
foreach ($c in $pyCands) { if (Test-Path $c) { $py = $c; break } }
if (-not $py) {
    $g = Get-Command python -ErrorAction SilentlyContinue
    if ($g) { $py = $g.Source }
}
if (-not $py) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log) | Out-Null
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] !! 找不到可用 Python（候选：$($pyCands -join ' | ')）" -Encoding UTF8
    exit 2
}

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    $nodeDir = "C:\Program Files\nodejs"
    if (Test-Path $nodeDir) {
        $env:Path = $nodeDir + ";" + $env:Path
    }
}

$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
# 2026-12-06（配置新夸克 CLI 时发现）：CLI 的「渠道标识」靠环境变量判定
#   （quark-drive.cjs 内 Lw()：DSH_SESSION_ID 或 DSH_HOME 存在 => deepseek 渠道）。
# 计划任务以 S4U 启动时这两个变量都不存在，渠道退化成 openclaw，
# 读不到 deepseek 目录下的授权，命令直接报「未登录，请先执行 login 命令完成登录授权」。
# 这里补一个锚点变量（值不参与业务逻辑，只用于命中判定），保证渠道稳定为 deepseek。
if (-not $env:DSH_HOME) { $env:DSH_HOME = "C:\QuantLab\data\quark_share_update\.channel-anchor" }

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log) | Out-Null

$pyArgs = @($script)
if ($DryRun)   { $pyArgs += "--dry-run" }
if ($NoPush)   { $pyArgs += "--no-push" }
if ($NoShare1) { $pyArgs += "--no-share1" }

$ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
Add-Content -Path $log -Value "[$ts] ==== quark share update 启动 dry_run=$DryRun ====" -Encoding UTF8

if (-not (Test-Path $py)) {
    Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] !! 解释器不存在: $py" -Encoding UTF8
    exit 2
}

& $py @pyArgs 2>&1 | ForEach-Object {
    Add-Content -Path $log -Value $_ -Encoding UTF8
}
$rc = $LASTEXITCODE
Add-Content -Path $log -Value "[$(Get-Date -Format 'HH:mm:ss')] quark share update exit=$rc" -Encoding UTF8
exit $rc
