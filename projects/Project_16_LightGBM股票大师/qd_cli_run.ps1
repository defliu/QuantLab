# coding: utf-8
# QD CLI 通用 LLM 执行层（T-20261110-003）：把 DevEco(deveco) 的「读任务书 → 写报告」抽象成
# 可被任意 Windows schtasks 包装脚本调用的确定性入口。
#
# 用法（PowerShell）：
#   & qd_cli_run.ps1 -PromptFile <utf8 任务书> -OutFile <报告.md> -WorkDir D:\QuantLab `
#                    -Model "GLM-5.3-Flash" -TimeoutMinutes 30 -LogFile <utf8 日志>
#   退出码：0 成功（产物已落盘且非空）/ 2 参数错 / 3 CLI 版本不符 / 4 模型未生效 /
#          5 产物未落盘或为空 / 6 超时 / 7 CLI 进程异常（含 rc!=0 且无产物）
#
# 为什么需要这一层（2026-11-10 实测）：
#   1) Qoder CLI 1.1.81 的 `-p` headless 返回 `sdk_worker_removed` 且 **rc=0**（假成功），
#      必须钉 1.1.80 并对「产物是否落盘」做独立校验，绝不只看退出码。
#   2) 从 Qoder 桌面会话派生的子进程带 QODER_AGENT_SDK_* 环境变量，CLI 会被误判成
#      SDK worker（`sdk_invalid_args`）。schtasks 独立会话没有，但手动补跑会踩 →
#      本层用 .NET ProcessStartInfo.Environment 显式清理（AGENTS 的 _env_for_cli 同款）。
#   3) `-m` 只有 `-m "GLM-5.3-Flash"` 生效；用 displayName「GLM-5.3-Flash Free」或
#      routing key `auto/glm-5.3-flash-free` 会**静默回退 auto 且 rc=0**。故对 stderr
#      做「not available right now」检测，模型没生效一律 fail-loud。
#   4) `--tools ""` 在 PowerShell 传空串会 rc=42（空参数被吞）；本层不传 --tools，
#      改用 --permission-mode accept_edits，配合 prompt 的硬约束实现只读白名单。
#   5) CLI 无内建 timeout；沿用 factor_design_weekend.ps1 的 .NET Process + 异步排空 +
#      30s 轮询范式（V3=3 / V4=0 已验证），避免 ReadToEnd 与超时轮询互斥死锁。
#
# 账号/成本：CLI 账号 nick2934866109 (personal_standard, Auth Source=local)，与桌面账号
# 不共享；单次 headless 消耗 Qoder 额度（deveco 走华为 oauth 免费）。凭据为本地持久，
# 无需每次 login。可在 data\schedules\de_engine_deveco 落开关一键回退 deveco。
param(
    [Parameter(Mandatory=$true)][string]$PromptFile,
    [Parameter(Mandatory=$true)][string]$OutFile,
    [string]$WorkDir = "D:\QuantLab",
    [string]$Model = "GLM-5.3-Flash",
    [int]$TimeoutMinutes = 30,
    [int]$MinOutputBytes = 300,
    [string]$LogFile = "",
    # 2026-11-10：QD CLI 1.1.81 的 -p headless 返回 sdk_worker_removed 且 rc=0（假成功）。
    # 修好之前钉死 1.1.80；将来官方修复后，只需改这一处默认值或调用方传参即可放开，
    # 不必逐个改脚本。-CliPath / -ExpectedVersion 成对使用。
    [string]$CliPath = "C:\Users\Administrator\.qoder-cn\bin\qoderclicn\qoderclicn-1.1.80.exe",
    [string]$ExpectedVersion = "1.1.80"
)

$ErrorActionPreference = "Continue"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$utf8 = New-Object System.Text.UTF8Encoding($false)

# 独立 UTF-8 日志（绝不混进 PS 5.1 `*>>` 写出的 UTF-16LE 主日志，否则花屏）
if (-not $LogFile) { $LogFile = [System.IO.Path]::ChangeExtension($OutFile, ".qd.log") }
function Write-QLog([string]$line) {
    try {
        [System.IO.File]::AppendAllText($LogFile,
            ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $line) + [Environment]::NewLine, $utf8)
    } catch { Write-Host "[qd] log write failed: $($_.Exception.Message)" }
}

# ---- 1) 参数校验 ----
if (-not (Test-Path $PromptFile)) { Write-QLog "FAIL args: PromptFile missing $PromptFile"; exit 2 }
if (-not (Test-Path $WorkDir))   { Write-QLog "FAIL args: WorkDir missing $WorkDir"; exit 2 }

# ---- 2) 版本自检：默认钉死 1.1.80（可由 -CliPath / -ExpectedVersion 一处放开）----
$cli = $CliPath
if (-not (Test-Path $cli)) { Write-QLog "FAIL cli missing: $cli"; exit 3 }
$ver = (& $cli --version 2>&1 | Out-String).Trim()
if ($ver -ne $ExpectedVersion) {
    Write-QLog "FAIL cli version=$ver (expected $ExpectedVersion)"; exit 3
}
Write-QLog "cli=$cli version=$ver model=$Model workdir=$WorkDir timeout=${TimeoutMinutes}min"

# ---- 3) 清理 SDK 注入变量 + 组装 argv ----
$dropEnv = @(
    "QODER_AGENT_SDK_DAEMON", "QODER_AGENT_SDK_ENTRYPOINT", "QODER_AGENT_SDK_VERSION",
    "QODER_SDK_AUTH_PAYLOAD_FILE", "QODER_SDK_CUSTOM_BASE_URL_BYOK",
    "QODER_WORKER_RUNTIME_ASSET_ROOT", "QODERCN_SESSION_TYPE", "QODER_SEARCH_HOST_PID"
)
# 任务书走文件、消息只传 ASCII 路径：中文长 prompt 经 argv 既有长度压力又有引号转义风险
$msg = "Read the file $PromptFile and strictly follow every instruction in it. This is a READ-ONLY guard task. Do NOT place orders, do NOT use --live, do NOT modify any source files, do NOT commit. Write your report to $OutFile."
$argv = @(
    "-p", "--no-session-persistence",
    "-m", "`"$Model`"",
    "-w", "`"$WorkDir`"",
    "--permission-mode", "accept_edits",
    "-o", "text",
    "`"$msg`""
)
$argLine = ($argv -join " ")

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $cli
$psi.Arguments = $argLine
$psi.WorkingDirectory = $WorkDir
$psi.UseShellExecute = $false
$psi.CreateNoWindow = $true
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
$psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
foreach ($k in $dropEnv) { $psi.Environment.Remove($k) | Out-Null }

$proc = New-Object System.Diagnostics.Process
$proc.StartInfo = $psi
$deadline = (Get-Date).AddMinutes($TimeoutMinutes)
$outTask = $null
$errTask = $null
$launched = $false
try { $launched = $proc.Start() } catch {
    Write-QLog "FAIL launch: $($_.Exception.Message)"; exit 7
}
if (-not $launched) { Write-QLog "FAIL launch returned false"; exit 7 }
$outTask = $proc.StandardOutput.ReadToEndAsync()
$errTask = $proc.StandardError.ReadToEndAsync()
Write-QLog "launched pid=$($proc.Id)"

$done = $false
$timedOut = $false
while ((Get-Date) -lt $deadline -and (-not $proc.HasExited)) {
    Start-Sleep -Seconds 30
    if (Test-Path $OutFile) {
        $sz = (Get-Item $OutFile).Length
        $mt = (Get-Item $OutFile).LastWriteTime
        if ($sz -gt $MinOutputBytes -and ((Get-Date) - $mt).TotalMinutes -lt 10) { $done = $true; break }
    }
}
$stillRunning = -not $proc.HasExited
if ($stillRunning) {
    try { $proc.Kill() } catch { }
}
$timedOut = $stillRunning -and (-not $done)
try { $proc.WaitForExit() } catch { }

$stdout = ""
$stderr = ""
try { $stdout = $outTask.Result } catch { }
try { $stderr = $errTask.Result } catch { }
[System.IO.File]::WriteAllText([System.IO.Path]::ChangeExtension($OutFile, ".qd.out.txt"), $stdout, $utf8)
[System.IO.File]::WriteAllText([System.IO.Path]::ChangeExtension($OutFile, ".qd.err.txt"), $stderr, $utf8)
Write-QLog ("exitcode={0} stdout={1}B stderr={2}B" -f $proc.ExitCode, $stdout.Length, $stderr.Length)
if ($stderr) { Write-QLog ("stderr head: " + $stderr.Substring(0, [Math]::Min(400, $stderr.Length))) }

# ---- 4) 模型生效校验：静默回退 auto 也算失败 ----
if ($stderr -match "not available right now|using `"auto`" instead") {
    Write-QLog "FAIL model not effective ($Model) -> auto fallback"; exit 4
}

if ($timedOut) { Write-QLog "FAIL timeout ${TimeoutMinutes}min"; exit 6 }

# ---- 5) 产物校验：rc=0 不等于报告写出来 ----
if (-not (Test-Path $OutFile)) { Write-QLog "FAIL output missing: $OutFile"; exit 5 }
$outSize = (Get-Item $OutFile).Length
if ($outSize -le $MinOutputBytes) { Write-QLog "FAIL output too small: $outSize B (min=$MinOutputBytes)"; exit 5 }
if ($proc.ExitCode -ne 0) { Write-QLog "WARN cli rc=$($proc.ExitCode) but output landed ($outSize B)" }
Write-QLog "OK output=$OutFile size=$outSize B"
exit 0
