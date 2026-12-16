# QMT 信号 hub 启停（2026-10-29 立）
#
# 作用：把外部算好的换仓计划，用只读 HTTP 暴露给 QMT 内置执行壳。
#   ★ 2026-10-30 起为**单实例 58610 + 按路径区分三路由**（白名单内唯一可用回环口）：
#     /signal/g2    -> 主号 STRATEGY_P16_G2_EXEC（67014907）
#     /signal/g2sbx -> 沙箱 STRATEGY_P16_G2_SELFCONTAINED（70180771，镜像计划目录）
#                      ★ 2026-12-05（W44）：旧注释写 EXEC_SBX 是漂移。沙箱自 2026-11-25
#                      起跑自闭环信号版（零 GET 信号），该路由现在只承接策略侧
#                      POST /report/g2sbx（账本落盘 + 回补建仓日），不再分发信号。
#                      D:\QMT交易端模拟\python\STRATEGY_P16_G2_EXEC_SBX.py 自 2026-12-01
#                      起装的是 P19 可转债探针，与 G2 无关。
#     /signal/v13   -> 主号 STRATEGY_P16_V13_EXEC（67014907）
#     /signal/ens   -> 主号 ENS 融合桥（67014907；成交回报走 /report/ens 独立账本）
#   旧注释曾写「实例2（58611）：沙箱镜像」，该双实例拓扑已被推翻：58611/58612 不在
#   客户端 `python_anti_plugin_monitor` 白名单内，连上会被判 illegal ip 并 try stop 策略。
#   2026-11-04 仅订正注释，$instances 实际早已只有 58610 单实例。
#
# 为什么用计划任务而非常驻：hub 只在交易日盘中需要；白天起、收盘停，不给系统留长跑进程。
# 为什么 hub 挂了也没事：拿不到信号 = 不下单（fail-safe），不会出现半截指令。
#
# 用法：
#   .\qmt_signal_hub.ps1 -Mode Start     # 起（已在跑的端口自动 SKIP）
#   .\qmt_signal_hub.ps1 -Mode Stop      # 停（只杀命令行含 qmt_signal_hub.py 的进程）
#   .\qmt_signal_hub.ps1 -Mode Status    # 只读查看
#
# 退出码：0 正常 / 2 有实例启动失败 / 3 环境缺失（python 或脚本不在）
param(
    [ValidateSet("Start", "Stop", "Status")][string]$Mode = "Start"
)
$ErrorActionPreference = "Continue"

$dir    = "D:\QuantLab\projects\Project_16_LightGBM股票大师"
$sched  = Join-Path $dir "data\schedules"
$log    = Join-Path $sched "qmt_signal_hub.log"
# hub 与 mirror 只用标准库，**不依赖 miniQMT / xtquant** —— 直接用系统 3.11。
# （`envs\miniqmt\Scripts\python.exe` 这个名字是历史遗留：当初为跑 xtquant 装的 3.11 venv；
#   而且它是 wrapper，会再拉起 `D:\Python311\python.exe` 子进程，杀父时子进程消失会让 Stop 判失败。
#   直连后一个进程搞定，也免得再有人以为这条链要靠 miniQMT。）
$python = "D:\Python311\python.exe"
$pythonFallback = "D:/venvs/p16_chain/Scripts/python.exe"
if (!(Test-Path $python)) { $python = $pythonFallback }
# pythonw + run_hidden.py：常驻 hub 起在无控制台的进程里，不再占一个黑窗口。
$pythonw   = Join-Path (Split-Path $python -Parent) "pythonw.exe"
$runHidden = "D:\QuantLab\scripts\run_hidden.py"
$hubPy  = Join-Path $dir "qmt_signal_hub.py"
$mirror = Join-Path $dir "qmt_signal_mirror.py"

# port | 计划目录 | 账号 | 资金 | 是否先镜像
# ★★ 2026-10-30：QMT 客户端只把 **58610** 放进连接白名单，其他回环端口会被
#   python_anti_plugin_monitor 判 "illegal ip" 并**主动停掉策略**（实测 58710/58711 均被杀）。
#   故改为「一个 hub 监听 58610，按路径区分策略」：
#     /signal/g2     G2 主号（67014907）
#     /signal/g2sbx  G2 沙箱（70180771；自 2026-11-25 起为自闭环壳的 /report 回报通道）
#     /signal/v13    V1.3（67014907）
#     /signal/ens    ENS 融合桥（67014907；与 g2sbx 账本/hold_dates 完全隔离）
$PROJ = "D:\QuantLab\projects\Project_16_LightGBM股票大师"
$G2DIR = Join-Path $PROJ (Join-Path "data" "rebalance_g2")
$V13DIR = Join-Path $PROJ (Join-Path "data" "rebalance_v13")
$ENSDIR = Join-Path $PROJ (Join-Path "data" "rebalance_g2_ens")
$instances = @(
    @{ Port = 58610;
       PlanDir      = $G2DIR;
       Account      = "67014907";
       Ledger       = "D:\QMT_POOL\g2_bridge\g2_trade_log.csv";
       LedgerStyle  = "g2";
       # P1-3（2026-11-03 对账告警）：执行壳文件 IO 全封，建仓日没人写 → hub /report 回补
       HoldDates    = (Join-Path $G2DIR "g2_hold_dates.json");
       SbxPlanDir   = (Join-Path $G2DIR "sbx");
       SbxAccount   = "70180771";
       SbxLedger    = (Join-Path (Join-Path $G2DIR "sbx") "sbx_trade_log.csv");
       # 2026-11-25：自闭环信号版恢复后，沙箱成交由策略 POST /report/g2sbx 回报，
       # hub 回补建仓日；不传此参数则次日客户端重启后信号持仓变孤儿（无持有期/无风控）。
       SbxHoldDates = (Join-Path (Join-Path $G2DIR "sbx") "g2_hold_dates.json");
       V13PlanDir   = $V13DIR;
       V13Account   = "67014907";
       V13Ledger    = (Join-Path $PROJ (Join-Path "data" "qmt_trade_log.csv"));
       EnsPlanDir   = $ENSDIR;
       EnsAccount   = "67014907";
       EnsLedger    = "D:\QMT_POOL\p16_ensemble_bridge\ens_trade_log.csv";
       EnsHoldDates = (Join-Path $ENSDIR "g2_ens_hold_dates.json");
       Mirror       = $false }
)

function Write-Log([string]$msg) {
    $msg = ($msg -replace "\r?\n", " | ")
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    try {
        if (!(Test-Path $sched)) { New-Item -ItemType Directory -Force -Path $sched | Out-Null }
        Add-Content -Path $log -Value $line -Encoding UTF8
    } catch { }
    Write-Host $line
}

function Test-Port([int]$port) {
    try {
        $c = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction Stop
        return ($null -ne $c)
    } catch {
        try {
            $t = New-Object System.Net.Sockets.TcpClient
            $null = $t.Connect("127.0.0.1", $port)
            $t.Close(); return $true
        } catch { return $false }
    }
}

function Get-HubProcs([int]$port) {
    $out = @()
    try {
        $out = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction Stop |
                 Where-Object { $_.CommandLine -and $_.CommandLine.Contains("qmt_signal_hub.py") -and
                                $_.CommandLine.Contains("--port $port") })
    } catch { }
    return $out
}

if ($Mode -eq "Status") {
    foreach ($i in $instances) {
        $listen = Test-Port $i.Port
        $procs = Get-HubProcs $i.Port
        Write-Log ("STATUS port={0} listen={1} pid={2} planDir={3}" -f $i.Port, $listen,
            (($procs | ForEach-Object { $_.ProcessId }) -join ","), $i.PlanDir)
    }
    exit 0
}

if ($Mode -eq "Stop") {
    $rc = 0
    foreach ($i in $instances) {
        $procs = Get-HubProcs $i.Port
        if (-not $procs) { Write-Log ("STOP port={0} 无在跑的 hub（跳过）" -f $i.Port); continue }
        foreach ($p in $procs) {
            # miniqmt 的 python.exe 是个 wrapper：它还会拉起 D:\Python311\python.exe 子进程，
            # 杀掉父进程时子进程往往同时消失。所以「进程已不存在」必须算成功，不能记失败
            # （否则 Stop 恒返 2，任务调度里看起来永远失败）。
            if (-not (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue)) {
                Write-Log ("STOP port={0} pid={1} 已随父进程退出" -f $i.Port, $p.ProcessId); continue
            }
            try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Write-Log ("STOP port={0} pid={1} 已停" -f $i.Port, $p.ProcessId) }
            catch { Write-Log ("STOP port={0} pid={1} 失败：{2}" -f $i.Port, $p.ProcessId, $_.Exception.Message); $rc = 2 }
        }
    }
    exit $rc
}

# ---- Start ----
# ★ 2026-11-05（AGENTS 硬规则「编辑被计划任务调用的脚本前先落停机开关」）：
#   改 qmt_signal_hub.py 期间先建 data/schedules/p16_chain_edit_off，验证通过后再删。
#   只挡 Start，不挡 Status/Stop（Stop 必须随时可用）。
if (Test-Path "D:\QuantLab\data\schedules\p16_chain_edit_off") {
    Write-Log ("SKIP 停机开关 p16_chain_edit_off 存在，不启动 hub")
    exit 0
}
if (!(Test-Path $python)) { Write-Log ("FAIL python 不存在：{0}" -f $python); exit 3 }
if (!(Test-Path $pythonw)) { Write-Log ("FAIL pythonw 不存在：{0}" -f $pythonw); exit 3 }
if (!(Test-Path $runHidden)) { Write-Log ("FAIL 隐藏启动器不存在：{0}" -f $runHidden); exit 3 }
if (!(Test-Path $hubPy)) { Write-Log ("FAIL hub 脚本不存在：{0}" -f $hubPy); exit 3 }

$rc = 0
foreach ($i in $instances) {
    # 沙箱要先把主号计划镜像成自己账号/资金的计划；源不存在只记一条，不阻断主号实例
    if ($i.Mirror) {
        # 优先镜像 09:40 的 .plan.json（不下单的正式计划），没有才回退 live 产物
        $src = Join-Path $instances[0].PlanDir ("rebalance_g2_{0}.plan.json" -f (Get-Date -Format "yyyyMMdd"))
        if (!(Test-Path $src)) {
            $src = Join-Path $instances[0].PlanDir ("rebalance_g2_{0}.json" -f (Get-Date -Format "yyyyMMdd"))
        }
        if (Test-Path $src) {
            $mo = & $python $mirror --src $src --dst-dir $i.PlanDir --account $i.Account --capital $i.Capital 2>&1
            Write-Log ("MIRROR " + (($mo | Out-String).Trim()))
        } else {
            Write-Log ("MIRROR skip 源计划不存在：{0}" -f $src)
        }
    }
    if ((Test-Port $i.Port) -or (Get-HubProcs $i.Port)) {
        Write-Log ("SKIP port={0} 已在监听（幂等）" -f $i.Port)
        continue
    }
    try {
        # ★ 不能用 Start-Process：它起的子进程会被计划任务的 job 收编，任务于是「一直在运行」
        # （LastTaskResult=0x41301），30 分钟执行上限一到就把 hub 一起 TERMINATE 掉。
        # Win32_Process.Create 建的是独立进程（父进程是 services），任务可以立刻以 0 结束。
        #
        # ★ 也不能用 cmd.exe /c：Win11 把控制台交给 Windows Terminal，会一直占着一个黑窗口
        # 到 15:10 Stop 才消失。改用 pythonw.exe + scripts\run_hidden.py：pythonw 是 GUI 子系统
        # 进程本身没有控制台，子进程用 CREATE_NO_WINDOW 起，全程零窗口，日志由启动器写。
        $outLog = Join-Path $sched ("qmt_signal_hub_{0}.out.log" -f $i.Port)
        $ledgerArg = ""
        if ($i.ContainsKey("Ledger") -and $i.Ledger) {
            $ledgerArg = ' --ledger "{0}" --ledger-style {1}' -f $i.Ledger, $i.LedgerStyle
        }
        if ($i.ContainsKey("HoldDates") -and $i.HoldDates) {
            $ledgerArg += ' --hold-dates "{0}"' -f $i.HoldDates
        }
        $routeArg = ""
        if ($i.ContainsKey("SbxPlanDir") -and $i.SbxPlanDir) {
            $routeArg += ' --sbx-plan-dir "{0}" --sbx-account {1}' -f $i.SbxPlanDir, $i.SbxAccount
            if ($i.ContainsKey("SbxLedger") -and $i.SbxLedger) { $routeArg += ' --sbx-ledger "{0}"' -f $i.SbxLedger }
            if ($i.ContainsKey("SbxHoldDates") -and $i.SbxHoldDates) { $routeArg += ' --sbx-hold-dates "{0}"' -f $i.SbxHoldDates }
        }
        if ($i.ContainsKey("V13PlanDir") -and $i.V13PlanDir) {
            $routeArg += ' --v13-plan-dir "{0}" --v13-account {1}' -f $i.V13PlanDir, $i.V13Account
            if ($i.ContainsKey("V13Ledger") -and $i.V13Ledger) { $routeArg += ' --v13-ledger "{0}"' -f $i.V13Ledger }
        }
        if ($i.ContainsKey("EnsPlanDir") -and $i.EnsPlanDir) {
            $routeArg += ' --ens-plan-dir "{0}" --ens-account {1}' -f $i.EnsPlanDir, $i.EnsAccount
            if ($i.ContainsKey("EnsLedger") -and $i.EnsLedger) { $routeArg += ' --ens-ledger "{0}"' -f $i.EnsLedger }
            if ($i.ContainsKey("EnsHoldDates") -and $i.EnsHoldDates) { $routeArg += ' --ens-hold-dates "{0}"' -f $i.EnsHoldDates }
        }
        $hubArgs = '--plan-dir "{0}" --account {1} --port {2}{3}{4}' -f `
            $i.PlanDir, $i.Account, $i.Port, $ledgerArg, $routeArg
        $cmdLine = '"{0}" "{1}" --log "{2}" -- "{3}" "{4}" {5}' -f `
            $pythonw, $runHidden, $outLog, $python, $hubPy, $hubArgs
        $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
            -Arguments @{ CommandLine = $cmdLine; CurrentDirectory = $dir }
        if ($r.ReturnValue -ne 0) { throw ("Win32_Process.Create ReturnValue=" + $r.ReturnValue) }
        Write-Log ("SPAWN port={0} launcherPid={1} out={2}" -f $i.Port, $r.ProcessId, $outLog)
    } catch {
        Write-Log ("FAIL port={0} 启动异常：{1}" -f $i.Port, $_.Exception.Message); $rc = 2; continue
    }
    $ok = $false
    for ($k = 0; $k -lt 20; $k++) {
        Start-Sleep -Milliseconds 500
        if (Test-Port $i.Port) { $ok = $true; break }
    }
    if ($ok) { Write-Log ("OK port={0} 已监听 planDir={1} account={2}" -f $i.Port, $i.PlanDir, $i.Account) }
    else { Write-Log ("FAIL port={0} 10s 内未监听（看 python 是否报错）" -f $i.Port); $rc = 2 }
}
exit $rc
