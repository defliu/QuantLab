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

$py = "C:/Users/Administrator/.workbuddy/binaries/python/envs/miniqmt/Scripts/python.exe"
$script = "D:/QuantLab/scripts/quark_share_update.py"
$log = "D:/QuantLab/data/quark_share_update/scheduler.log"

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    $nodeDir = "C:\Program Files\nodejs"
    if (Test-Path $nodeDir) {
        $env:Path = $nodeDir + ";" + $env:Path
    }
}

$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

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
