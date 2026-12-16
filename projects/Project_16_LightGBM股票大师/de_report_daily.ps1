# coding: utf-8
# ★ 2026-11-10（T-20261110-004）：本脚本对应定时任务已停用（旧口径死腿）。
#   停用任务：Quant_P16_DE_Report_Pregenerate (14:50)
#   原因：产物无下游消费、读的是 10-15 已废止的文件桥 cmd/state（V2 已退出、ENS 已搁置），
#   且 14:50 旧四策略盘后卡已被推送策略 A 组静默。脚本保留仅供回滚/审计，不再调度。
#   恢复命令：Enable-ScheduledTask -TaskName 〔任务名〕（需先修复口径，勿直接启用）。
# DE 报告流水线（T-20260903-023）：TRAE 端协调下指令 → DE(GLM5.3) 生成报告 → 飞书推送
# 用法：powershell.exe -File de_report_daily.ps1 -Task close|midday [-ForcePush] [-DryRun] [-DevecoTimeoutMin 35]
#   close  = 盘后持仓复盘（15:40 后，当日四策略执行痕迹+行情 → 复盘报告 + 风险核对）
#   midday = 午休持仓报告（11:35 后，半日持仓/盘面 → 简报告）
#   -ForcePush = 同日已推送过也强制重发；报告生成失败不写 .pushed，修好后重跑会自动推
#   -DryRun    = 只产出推送正文文件、不真发飞书（验证正文完整度用）
#   -DevecoTimeoutMin = 单次 deveco 调用超时分钟数（默认 35）；超时终止进程树、不重试，
#                       按「报告未生成」处理（exit 10 + .extract_failed 留痕）
# 流程：is_trade_day 校验 → 生成 UTF-8 prompt → deveco run 生成报告到 data/schedules/de_report_<task>_<date>.md
#       → 抽取正文（stdout=正文 / stderr=统计，分开落盘）→ 飞书全文推送（超长自动分片）。
# 退出码：0 正常 / 3 参数错 / 10 抽取失败(不推飞书，仅本地留痕) / 11 推送失败
# 2026-11-10：报告未生成或抽取为空时**不再推任何飞书消息**（原来推一条只有路径/退出码
# 的空壳告警，用户看不到内容、只多一条噪声）；失败可见性改由本地日志 + .extract_failed
# 留痕 + 任务 LastTaskResult=10 承担，修好 DE 后用 -ForcePush 重推。
param(
    [string]$Task = "close",
    [switch]$ForcePush,
    [switch]$DryRun,
    [int]$DevecoTimeoutMin = 35
)
$Task = $Task.ToLower()
if ($Task -notin @("close", "midday")) {
    Write-Error "Task 必须为 close/midday"
    exit 3
}
if ($DevecoTimeoutMin -lt 1) {
    Write-Error "DevecoTimeoutMin 必须 >= 1"
    exit 3
}
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$proj = "D:\QuantLab\projects\Project_16_LightGBM股票大师"
$sched = "D:\QuantLab\data\schedules"
New-Item -ItemType Directory -Force -Path $sched | Out-Null

$date = Get-Date -Format "yyyyMMdd"
$tag = "de_report_" + $Task + "_" + $date
$log = Join-Path $sched ($tag + ".log")
$promptFile = Join-Path $sched ($tag + ".prompt.txt")
$outFile = Join-Path $sched ($tag + ".md")
$sentFile = Join-Path $sched ($tag + ".pushed")
$failFile = Join-Path $sched ($tag + ".extract_failed")
$devecoOut = Join-Path $sched ($tag + ".deveco.txt")
$exOut = Join-Path $sched ($tag + ".push.txt")
$exErr = Join-Path $sched ($tag + ".push.err.txt")
$pushFile = Join-Path $sched ($tag + ".pushmsg.txt")
# 2026-12-03（T-20261016-002）：原 miniqmt venv 已于 2026-11-28 删除，Test-Path=False；
# 继续用会在 is_trade_day 一步直接失败/被当成非交易日跳过。统一到 p16_chain 解释器。
$py = "D:\venvs\p16_chain\Scripts\python.exe"
# 2026-11-10：deveco.cmd 的引号会被 cmd.exe 二次解析吞掉（AGENTS 11-01 订正），
# 与 de_guard_runner.ps1 一致改用原生 exe（v0.2.4，路径无空格）直传 argv。
$deveco = "C:\Users\Administrator\AppData\Roaming\npm\node_modules\@deveco\deveco-code\bin\deveco.exe"
$utf8 = New-Object System.Text.UTF8Encoding($false)

# 停机开关（AGENTS 硬规则：编辑被计划任务调用的脚本前先落开关）
$offSwitch = Join-Path $sched "de_report_off"
if (Test-Path $offSwitch) {
    Write-Host "[STOP] 停机开关存在（$offSwitch）——本轮跳过"
    exit 0
}

# 本脚本用 UTF-8 追加日志；历史日志由 `*>>` 写成 UTF-16LE，两者混在一个文件里会花屏。
# 检测到旧编码日志就改名留档，本轮从新文件开始，绝不混写。
if (Test-Path $log) {
    $fs = [System.IO.File]::OpenRead($log)
    $bom = New-Object byte[] 2
    $null = $fs.Read($bom, 0, 2)
    $fs.Close()
    if ($bom[0] -eq 0xFF -and $bom[1] -eq 0xFE) {
        $bak = $log + ".utf16.bak"
        if (Test-Path $bak) {
            $bak = $log + ".utf16." + (Get-Date -Format "HHmmss") + ".bak"
        }
        Move-Item -Path $log -Destination $bak -Force
    }
}

function Write-Log([string]$line) {
    [System.IO.File]::AppendAllText($log, $line + [Environment]::NewLine, $utf8)
}

function Read-Text8([string]$path) {
    if (-not (Test-Path $path)) { return "" }
    return [System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)
}

# 抽取器需要 stdout(正文) 与 stderr(统计) 严格分离。
# PS 5.1 的 `1>` 写 UTF-16LE、`2>` 会把 stderr 包成 NativeCommandError、`2>&1` 会把统计混进正文，
# 三种都不能用；Start-Process 走句柄级重定向，保留原始 UTF-8 字节且能拿到退出码。
# 入参限制：只用于「无空格路径」的原生命令（is_trade_day / extract），带空格长文本一律不走这里。
function Run-NativeSplit([string]$exe, [string[]]$argv, [string]$outF, [string]$errF) {
    $p = Start-Process -FilePath $exe -ArgumentList $argv -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $outF -RedirectStandardError $errF
    return $p.ExitCode
}

# deveco 超时兜底（2026-12-03，T-20261016-002）：
# 原实现 `& $deveco run ...` 是同步阻塞——模型服务卡住会一直挂到计划任务
# ExecutionTimeLimit 硬杀（PT20M/PT3H），日志里看不出卡在哪一步。
# 现在用 Start-Job + Wait-Job 超时 + taskkill /T 杀进程树：
#   · Job 内仍用 `&` 传 argv，中文/空格的 prompt 不拼命令行；
#   · 超时返回 124，调用方跳过 60 秒重试，直接按「报告未生成」走抽取失败分支；
#   · 非超时路径从 Job 取回 $LASTEXITCODE，行为与改造前一致。
function Invoke-DevecoWithTimeout([string]$exe, [string]$prompt, [string]$outPath, [int]$timeoutSec) {
    $pidPath = Join-Path $sched ("deveco_job_" + [guid]::NewGuid().ToString("N") + ".pid")
    $job = Start-Job -ScriptBlock {
        param($exePath, $msg, $out, $pidFile)
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        $OutputEncoding = [System.Text.Encoding]::UTF8
        Set-Content -LiteralPath $pidFile -Value $PID -Encoding ASCII
        & $exePath run $msg --dangerously-skip-permissions --dir D:\QuantLab --format json *>> $out
        return $LASTEXITCODE
    } -ArgumentList $exe, $prompt, $outPath, $pidPath

    if (Wait-Job $job -Timeout $timeoutSec) {
        $rc = @(Receive-Job $job -ErrorAction SilentlyContinue)[-1]
        Remove-Job $job -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
        if ($null -eq $rc) { return 1 }
        return [int]$rc
    }

    Write-Log "[$(Get-Date -Format 'HH:mm:ss')] [TIMEOUT] deveco 超过 ${timeoutSec}s 未返回，终止进程树"
    $jobPid = 0
    if (Test-Path -LiteralPath $pidPath) {
        $raw = Get-Content -LiteralPath $pidPath -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($raw) { $jobPid = [int]$raw }
    }
    if ($jobPid -gt 0) {
        & taskkill.exe /T /F /PID $jobPid 2>&1 | Out-Null
    }
    Stop-Job $job -ErrorAction SilentlyContinue
    Remove-Job $job -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
    return 124
}

Write-Log "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ==== DE 报告 $Task 开始 ($date) ===="

$isoRc = Run-NativeSplit $py @("$proj\is_trade_day.py") (Join-Path $sched ($tag + ".trade_day.txt")) (Join-Path $sched ($tag + ".trade_day.err.txt"))
if ($isoRc -ne 0) {
    Write-Log "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] 非交易日($date)，跳过 $Task DE 报告"
    Write-Log "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ==== DE 报告 $Task 结束 ===="
    exit 0
}

if ($Task -eq "midday") {
    $prompt = @"
你是 Project_16 午休持仓报告助手（DE 生成，只读，绝不下单）。工作目录：D:\QuantLab。
允许读取：D:\QuantLab\projects\Project_16_LightGBM股票大师\data\（qmt_trade_log.csv、selections\、rebalance_g2\、reconcile_g2\、real\）、D:/QMT_POOL/g2_bridge/state/、p16_ensemble_bridge/state/、p16_v13_risk/state/、D:/QMT_POOL/g2_bridge/cmd/、p16_ensemble_bridge/cmd/、p16_v13_risk/cmd/、D:/QMT_POOL/v2_holdings_state.json、D:/QMT_POOL/strategy_log_v2.txt、D:\QuantLab\config\value_smallcap_v2_config.yaml 的 json/csv。
任务：汇总当日（$date）截至午休（11:30）的四策略（V1.3 账号67014907 / 价值小盘V2 账号67014907 / G2 与融合 账号70180771）持仓报告，输出：
①**逐票持仓明细表**（每只持仓一行，必含）：代码、名称、所属策略、持仓股数、成本价（含费）、现价（用腾讯行情 qt.gtimg.cn 实时取价，格式 q=sh601058/q=sz300475，cost 从 positions_cfg 读）、当日涨跌幅%、持仓市值（现价×股数）、浮盈/浮亏金额（(现价-成本)×股数）与浮盈/浮亏百分比、距止损线（成本×0.93）与止盈线（成本×1.15）的百分比缓冲；
②当日已成交动作（V1.3 qmt_trade_log / G2与融合 fills）买卖明细；
③桥健康（G2/融合/V13 三桥心跳时间/build_tag/pending/peak；价值小盘V2 无桥，心跳取 strategy_log_v2.txt 最后更新时间及其 hb 行的持仓数/现金/nav）；
④午后关注点：浮亏最大、最接近止损/止盈线、当日跌幅最大的持仓优先提示。
数据只读当日与最近历史；腾讯取价失败则该票标"取价失败"并说明。
输出：写报告到 $outFile（markdown，含完整逐票明细表格与结论）。
硬约束：禁止 --live、禁止下单/改仓、禁止修改任何文件、禁止 commit；数据缺失如实标注。
"@
} else {
    $prompt = @"
你是 Project_16 盘后持仓复盘助手（DE 生成，只读，绝不下单）。工作目录：D:\QuantLab。
允许读取：D:\QuantLab\projects\Project_16_LightGBM股票大师\data\（qmt_trade_log.csv、selections\、rebalance_g2\、reconcile_g2\、reconcile\、real\）、D:/QMT_POOL/g2_bridge/state/、p16_ensemble_bridge/state/、p16_v13_risk/state/、D:/QMT_POOL/g2_bridge/cmd/、p16_ensemble_bridge/cmd/、p16_v13_risk/cmd/、D:/QMT_POOL/v2_holdings_state.json、D:/QMT_POOL/strategy_log_v2.txt、D:\QuantLab\config\value_smallcap_v2_config.yaml、data\schedules\de_g2_compare_$date.md（若有）的 json/csv。
任务：汇总当日（$date）收盘后四策略（V1.3 账号67014907 / 价值小盘V2 账号67014907 / G2 与融合 账号70180771）持仓复盘，输出：
①**逐票持仓明细表**（每只持仓一行，必含）：代码、名称、所属策略、持仓股数、成本价（含费，positions_cfg 读）、当日收盘价（腾讯行情 qt.gtimg.cn 实时取价，格式 q=sh601058/q=sz300475；失败标"取价失败"）、当日涨跌幅%、当日开盘/最高/最低、持仓市值、浮盈/浮亏金额（(现价-成本)×股数）与百分比、距止损线（成本×0.93）与止盈线（成本×1.15）的百分比缓冲、持有起始日与已持交易日/满期剩余日；
②**已实现盈亏明细**：当日卖出成交（G2/融合 fills、V1.3 qmt_trade_log）每笔：代码/股数/卖出价/估算盈亏；以及四策略资金池当前值（g2/ens/v13 的 strategy_capital、价值小盘V2 的 v2_holdings_state.json 现金+持仓市值）；
③当日各策略动作汇总（换仓/对账结果/持有期）；
④桥健康（G2/融合/V13 三桥心跳时间/build_tag/pending/peak；价值小盘V2 无桥，心跳取 strategy_log_v2.txt 最后更新时间及其 hb 行、异常标注）；
⑤风控体检：逐票列"距止损/止盈线最近"风险排行（缓冲<3% 标 🔴）；
⑥明日关注点（候选 top 变化、数据新鲜度、临近到期的持仓）。
数据只读当日与最近历史。
输出：写报告到 $outFile（markdown，含完整逐票明细表格、盈亏排行、风险分级）。
硬约束：禁止 --live、禁止下单/改仓、禁止修改任何文件、禁止 commit；数据缺失如实标注。
"@
}
[System.IO.File]::WriteAllText($promptFile, $prompt, $utf8)

# 预生成等待闸（2026-10-20 T-20261020-004 错峰）：close 报告原 15:40 启动 DE（耗 20~30 分钟），
# 与其他重任务集中在 16:20~17:30；现改为 16:50 触发，且先看当日预生成报告
# （Quant_P16_DE_Report_Pregenerate 14:50 产出）：存在 -> 直接推送；不存在 -> 最多等 25 分钟。
if ($Task -eq "close") {
    $preGen = $outFile
    $waitUntil = (Get-Date).AddMinutes(25)
    while ((-not (Test-Path $preGen)) -and ((Get-Date) -lt $waitUntil)) {
        Start-Sleep -Seconds 30
    }
    $preAge = -1
    if (Test-Path $preGen) { $preAge = [int]((Get-Date) - (Get-Item $preGen).LastWriteTime).TotalMinutes }
    $preOk = Test-Path $preGen
    Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 预生成报告就绪=$preOk 龄期=${preAge}min"
}

# 幂等（T-20260903-023）：当日报告已生成 → 不重跑 DE，直接推送既有报告（TRAE/Windows 双触发保护）
$timeoutNote = ""
if ((Test-Path $outFile) -and ((Get-Item $outFile).LastWriteTime.Date -eq (Get-Date).Date)) {
    Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 当日报告已存在，跳过 DE 重跑: $outFile"
    $rc = 0
} else {
    $msg = "Read the file $promptFile and strictly follow every instruction in it. This is a READ-ONLY report generation task. Do NOT place orders, do NOT use --live, do NOT modify any files, do NOT commit. Write your report to the output path specified in the file."
    # deveco 的提示词含空格与中文，仍交给 `&` 由 PowerShell 自己转义（Job 内执行），不拼命令行。
    # 输出独立落盘：本文件内始终是同一种编码，日志只摘要前 2000 字符，不整包灌进主日志。
    # 2026-12-03（T-20261016-002）：带超时调用；超时 rc=124，不重试，直接按报告未生成处理。
    $rc = Invoke-DevecoWithTimeout $deveco $msg $devecoOut ($DevecoTimeoutMin * 60)
    # 失败重试（2026-09-14）：模型服务过载等导致 exit!=0 或报告未生成 → 等 60 秒用同一 prompt 重跑 1 次；
    # 仍失败则按原逻辑结束。幂等：外层"当日报告已存在则跳过 DE"保护不变，重跑为只读报告生成，无副作用。
    if ($rc -eq 124) {
        $timeoutNote = "TIMEOUT ${DevecoTimeoutMin}min"
        Write-Log "[$(Get-Date -Format 'HH:mm:ss')] [TIMEOUT] deveco 首次运行超过 $DevecoTimeoutMin 分钟，已终止进程树；跳过重试"
    } elseif (($rc -ne 0) -or (-not (Test-Path $outFile))) {
        Write-Log "[$(Get-Date -Format 'HH:mm:ss')] deveco 首次运行未成功(exit=$rc，报告已生成=$((Test-Path $outFile)))，60 秒后重试 1 次"
        Start-Sleep -Seconds 60
        $rc = Invoke-DevecoWithTimeout $deveco $msg $devecoOut ($DevecoTimeoutMin * 60)
        if ($rc -eq 124) {
            $timeoutNote = "TIMEOUT ${DevecoTimeoutMin}min"
            Write-Log "[$(Get-Date -Format 'HH:mm:ss')] [TIMEOUT] deveco 重试超过 $DevecoTimeoutMin 分钟，已终止进程树"
        } else {
            Write-Log "[$(Get-Date -Format 'HH:mm:ss')] deveco 重试 exit=$rc，报告已生成=$((Test-Path $outFile))"
        }
    }
    $devecoLog = (Get-Content -Raw -Path $devecoOut -ErrorAction SilentlyContinue)
    if ($devecoLog) { Write-Log "[$(Get-Date -Format 'HH:mm:ss')] deveco 输出: $($devecoLog.Substring(0, [Math]::Min(2000, $devecoLog.Length)))" }
}
Write-Log "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] deveco exit=$rc"

# ---- 各策略经营指标卡片（2026-10-14）：close 任务单独推一张账户全景卡片 ----
# 独立于主报告：有自己的同日幂等标记（de_metrics_card_<date>.pushed），推送失败不影响主报告退出码。
if ($Task -eq "close") {
    $metricsSent = Join-Path $sched ("de_metrics_card_" + $date + ".pushed")
    if ($DryRun) {
        Write-Log "[$(Get-Date -Format 'HH:mm:ss')] -DryRun：跳过经营指标卡片发送"
    } elseif ((Test-Path $metricsSent) -and (-not $ForcePush)) {
        Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 经营指标卡片同日已推过，跳过（-ForcePush 可强制重发）"
    } else {
        $mOut = (& $py "$proj\push_strategy_metrics_card.py" 2>&1 | Out-String).Trim()
        $mRc = $LASTEXITCODE
        if ($mOut) { Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 经营指标卡片日志: $mOut" }
        if ($mRc -eq 0) {
            [System.IO.File]::WriteAllText($metricsSent, ((Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " metrics card pushed"), $utf8)
            Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 经营指标卡片推送成功"
        } else {
            Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 经营指标卡片推送失败 exit=$mRc（不影响主报告）"
        }
    }
}

# 推送幂等（2026-09-28）：此前只对 DE 重跑做了幂等，推送没有。
# 日志可见同日 16:12 与 16:20 重复收到同一条降级消息。
if ((Test-Path $sentFile) -and (-not $ForcePush)) {
    Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 同日推送已成功过，跳过重复推送（-ForcePush 可强制重发）: $sentFile"
    Write-Log "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ==== DE 报告 $Task 结束 ===="
    exit $rc
}

# ---- 抽取推送正文：stdout=正文，stderr=统计，分开落盘 ----
$pushMsg = ""
$pushStat = ""
$exRc = 1
if (Test-Path $outFile) {
    $exRc = Run-NativeSplit $py @("$proj\extract_de_report_push.py", "$outFile") $exOut $exErr
    $pushMsg = (Read-Text8 $exOut).Trim()
    $pushStat = (Read-Text8 $exErr).Trim()
} else {
    $pushStat = "报告文件不存在: $outFile"
}
Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 抽取 exit=$exRc，正文=$($pushMsg.Length) 字符"
if ($pushStat) { Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 抽取统计: $pushStat" }

# 2026-11-10（诚哥「看不到内容推送没有意义」）：**没报告内容就不推飞书**。
# 旧实现把「路径 + 退出码 + 解析统计」拼成一条空壳告警发出去，用户看不到任何报告
# 内容、只多一条噪声。现在改为：正文置空（下方推送块天然跳过）+ 本地日志 + 留痕，
# 任务退出码 10 让 schtasks 的 LastTaskResult 非 0 承担「失败可见」。
$extractFailed = ($exRc -ne 0 -or [string]::IsNullOrWhiteSpace($pushMsg))
if ($extractFailed) {
    $pushMsg = ""
    $reason = if ($pushStat) { $pushStat } else { "(无解析统计)" }
    if ($timeoutNote) { $reason = "$timeoutNote; $reason" }
    # 把 DE 侧真实报错摘出来落日志，方便一眼看出是「未登录/额度/服务异常」哪一类。
    # 注意：$devecoOut 由 `*>>` 追加，PS 5.1 默认是 UTF-16LE（带 BOM），
    # 不能按 UTF-8 读（字符间全是 NUL，正则匹配不到）；交给 .NET 自动识别 BOM。
    $devecoTail = ""
    if (Test-Path $devecoOut) {
        try {
            $devecoRaw = [System.IO.File]::ReadAllText($devecoOut)
        } catch {
            $devecoRaw = ""
        }
        if ($devecoRaw) {
            $hits = [regex]::Matches($devecoRaw, '"message"\s*:\s*"([^"]{5,180})"')
            if ($hits.Count -gt 0) {
                $devecoTail = ($hits | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique) -join " | "
            }
        }
    }
    [System.IO.File]::WriteAllText($failFile,
        ((Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " extract_failed exRc=$exRc $reason DE=$devecoTail"), $utf8)
    Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 报告无内容，本次不推飞书（详见 $failFile）"
    Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 失败原因: $reason"
    if ($devecoTail) { Write-Log "[$(Get-Date -Format 'HH:mm:ss')] DE 报错: $devecoTail" }
} elseif (Test-Path $failFile) {
    Remove-Item -Path $failFile -Force
}

# ---- 推送：正文全文进飞书，由 notify_feishu 负责分片与失败可见 ----
# 正文经文件传递而非 argv：6K 中文经 Windows 命令行既有长度压力又有引号/换行转义风险。
$ok = $false
if (-not [string]::IsNullOrWhiteSpace($pushMsg)) {
    [System.IO.File]::WriteAllText($pushFile, $pushMsg, $utf8)
    Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 推送正文已落盘: $pushFile（$($pushMsg.Length) 字符）"
    if ($DryRun) {
        Write-Log "[$(Get-Date -Format 'HH:mm:ss')] -DryRun：跳过真实飞书发送"
        $ok = $true
    } else {
        $nsCode = "import io,sys; sys.path.insert(0, r'$proj'); from qmt_bridge_client import notify_feishu; sys.exit(0 if notify_feishu(io.open(sys.argv[1],encoding='utf-8').read()) else 3)"
        $oPush = (& $py -c $nsCode $pushFile 2>&1 | Out-String).Trim()
        $nsRc = $LASTEXITCODE
        $ok = ($nsRc -eq 0)
        if ($oPush) { Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 推送日志: $oPush" }
        if (-not $ok) { Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 推送失败 exit=$nsRc（分片可能残缺，需人工核对）" }
    }
}

# 幂等标记只在"真发成功且正文不是失败告警"时落盘：
# 抽取失败即便告警发出去了也不能写 .pushed，否则抽取器修好后当天再也推不出真报告。
if ($ok -and (-not $extractFailed) -and (-not $DryRun)) {
    [System.IO.File]::WriteAllText($sentFile, ((Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " pushed by de_report_daily.ps1"), $utf8)
}

$exitCode = $rc
if ($DryRun) {
    $exitCode = 0
} elseif ($extractFailed) {
    # 10 = 无报告内容、未推飞书（有意跳过，不是推送失败）
    $exitCode = 10
} elseif (-not $ok) {
    $exitCode = 11
}
$pushState = if ($DryRun) { 'DRYRUN 已生成正文' } elseif ($extractFailed) { '跳过(无报告内容)' } elseif ($ok) { '成功' } else { '失败' }
Write-Log "[$(Get-Date -Format 'HH:mm:ss')] 飞书推送 $pushState，推送正文=$($pushMsg.Length) 字符"
Write-Log "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ==== DE 报告 $Task 结束 exit=$exitCode ===="
exit $exitCode
