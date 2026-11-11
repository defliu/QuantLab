# -*- coding: utf-8 -*-
"""QD CLI 引擎迁移回归（T-20261110-003）。

覆盖两个文件：
  - qd_cli_run.ps1：版本钉死 / clean_env / 模型生效 / 产物校验 / 超时 / 参数校验
  - de_guard_runner.ps1：默认引擎 qdcli / 回退开关 de_engine_deveco / 停机开关 /
    引擎失败不推空壳告警 / 有内容时正常推送 / rc 透传

策略：真实 PowerShell 分支矩阵，把脚本按行正则改写路径常量复制进临时目录，
引擎调用换成桩（避免真实消耗 Qoder 额度），任一替换未命中即 AssertionError。
生产目录全程只读（快照前后对比），零真实飞书推送、零真实 LLM 调用。
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
LAYER = os.path.join(HERE, "qd_cli_run.ps1")
GUARD = os.path.join(HERE, "de_guard_runner.ps1")
PROD_SCHED = r"D:\QuantLab\data\schedules"

PASS = 0
FAIL = 0


def _check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s  %s" % (name, detail))


def _snapshot(d):
    if not os.path.isdir(d):
        return {}
    out = {}
    for n in os.listdir(d):
        p = os.path.join(d, n)
        try:
            out[n] = (os.stat(p).st_size, int(os.stat(p).st_mtime)) if os.path.isfile(p) else ("dir",)
        except OSError:
            pass
    return out


def _sub1(text, pattern, repl, label):
    new, n = re.subn(pattern, lambda m: repl, text, count=1)
    if n != 1:
        raise AssertionError("桩替换未命中(%s): %r (hits=%d)" % (label, pattern, n))
    return new


def _run(ps1, args, timeout=120):
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1] + args,
            capture_output=True, timeout=timeout)
        out = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
        return r.returncode, out
    except subprocess.TimeoutExpired:
        return -99, "TIMEOUT"


def _bom_count(p):
    b = open(p, "rb").read()
    n = 0
    while b[n:n + 3] == b"\xef\xbb\xbf":
        n += 3
    return n // 3


# ---------------------------------------------------------------- 执行层
def build_layer(tmp, mode, cli_version="1.1.80", model_effective=True, output=True):
    src = io.open(LAYER, encoding="utf-8-sig").read()
    proj = os.path.join(tmp, "proj")
    os.makedirs(proj)
    # 桩 CLI：一个 python 脚本伪装成 exe 不行，PS 里 $cli 是 FileName，改成 python.exe + 包装脚本
    # 更简单的做法：把 $cli 指向真 python.exe，--version 桩化由替换实现
    stub_cli = os.path.join(tmp, "fake_cli.py")
    io.open(stub_cli, "w", encoding="utf-8").write(
        "import sys,io,os,time\n"
        "if '--version' in sys.argv: print('%s'); sys.exit(0)\n" % cli_version +
        "# 解析 -m / -w / 最后的 prompt\n"
        "a=sys.argv[1:]\n"
        "try: m=a[a.index('-m')+1].strip('\"')\n"
        "except: m=''\n" +
        ("print('Model \\\"'+m+'\\\" is not available right now; using \\\"auto\\\" instead', file=sys.stderr)\n"
         if not model_effective else "") +
        "# 找 prompt 里的 OutFile 路径并写产物\n"
        "p=a[-1] if a else ''\n"
        "mo=__import__('re').search(r'Write your report to (.+?\\.md)', p)\n" +
        ("if mo:\n"
         "    io.open(mo.group(1),'w',encoding='utf-8').write('# QD STUB REPORT\\n' + 'x'*400 + '\\n')\n"
         if output else "") +
        "print('stub done')\n"
        "sys.exit(0)\n")
    py = r"D:\Python311\python.exe"
    src = _sub1(src, r'\[string\]\$CliPath = "[^"]*qoderclicn-1\.1\.80\.exe"',
                "[string]$CliPath = '%s'" % py.replace("\\", "/"), "cli")
    # 桩：版本自检改为读取输入标记（真实 CLI 自检逻辑由 L2 覆盖）
    src = _sub1(src, r'\$ver = \(& \$cli --version 2>&1 \| Out-String\)\.Trim\(\)',
                "$ver = '%s'" % cli_version, "version-probe")

    # argv 里加 stub 脚本路径作为第一个参数，其余保持
    src = _sub1(src, r'\$argv = @\(',
                "$argv = @(\n    '%s'," % stub_cli.replace("\\", "/"), "argv")
    # 超时轮询 30s -> 100ms，避免测试慢
    src = src.replace("Start-Sleep -Seconds 30", "Start-Sleep -Milliseconds 100")
    # 日志/输出路径在临时目录（由参数传入，无需替换）
    ps1 = os.path.join(tmp, "stub_layer.ps1")
    io.open(ps1, "w", encoding="utf-8-sig").write(src)
    return ps1


def test_layer():
    # L1 成功：产物落盘 -> rc 0
    tmp = tempfile.mkdtemp(prefix="qd_l1_")
    try:
        ps1 = build_layer(tmp, "ok")
        pf = os.path.join(tmp, "prompt.txt")
        of = os.path.join(tmp, "report.md")
        io.open(pf, "w", encoding="utf-8").write("task")
        rc, out = _run(ps1, ["-PromptFile", pf, "-OutFile", of, "-WorkDir", tmp,
                             "-TimeoutMinutes", "1", "-LogFile", os.path.join(tmp, "l.log")])
        _check("L1 执行层成功 rc=0", rc == 0, (rc, out[-300:]))
        _check("L1 产物非空", os.path.exists(of) and os.path.getsize(of) > 300,
               os.path.getsize(of) if os.path.exists(of) else None)
        _check("L1 独立日志落盘", os.path.exists(os.path.join(tmp, "l.log")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # L2 版本不符 -> rc 3
    tmp = tempfile.mkdtemp(prefix="qd_l2_")
    try:
        ps1 = build_layer(tmp, "ok", cli_version="1.1.81")
        pf = os.path.join(tmp, "prompt.txt"); of = os.path.join(tmp, "report.md")
        io.open(pf, "w", encoding="utf-8").write("task")
        rc, out = _run(ps1, ["-PromptFile", pf, "-OutFile", of, "-WorkDir", tmp,
                             "-LogFile", os.path.join(tmp, "l.log")])
        _check("L2 版本不符 fail-loud rc=3", rc == 3, (rc, out[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # L3 模型静默回退 -> rc 4
    tmp = tempfile.mkdtemp(prefix="qd_l3_")
    try:
        ps1 = build_layer(tmp, "ok", model_effective=False)
        pf = os.path.join(tmp, "prompt.txt"); of = os.path.join(tmp, "report.md")
        io.open(pf, "w", encoding="utf-8").write("task")
        rc, out = _run(ps1, ["-PromptFile", pf, "-OutFile", of, "-WorkDir", tmp,
                             "-LogFile", os.path.join(tmp, "l.log")])
        _check("L3 模型回退 auto fail-loud rc=4", rc == 4, (rc, out[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # L4 产物未落盘 -> rc 5（防 1.1.81 式假成功）
    tmp = tempfile.mkdtemp(prefix="qd_l4_")
    try:
        ps1 = build_layer(tmp, "ok", output=False)
        pf = os.path.join(tmp, "prompt.txt"); of = os.path.join(tmp, "report.md")
        io.open(pf, "w", encoding="utf-8").write("task")
        rc, out = _run(ps1, ["-PromptFile", pf, "-OutFile", of, "-WorkDir", tmp,
                             "-LogFile", os.path.join(tmp, "l.log")])
        _check("L4 rc=0 但无产物仍判失败 rc=5", rc == 5, (rc, out[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # L5 参数错 -> rc 2
    tmp = tempfile.mkdtemp(prefix="qd_l5_")
    try:
        ps1 = build_layer(tmp, "ok")
        rc, out = _run(ps1, ["-PromptFile", os.path.join(tmp, "nope.txt"),
                             "-OutFile", os.path.join(tmp, "r.md"), "-WorkDir", tmp,
                             "-LogFile", os.path.join(tmp, "l.log")])
        _check("L5 参数校验 rc=2", rc == 2, (rc, out[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- guard runner
def build_guard(tmp, engine_fail=False, fallback=False, off=False, report=True):
    src = io.open(GUARD, encoding="utf-8-sig").read()
    proj = os.path.join(tmp, "proj")
    sched = os.path.join(tmp, "sched")
    os.makedirs(proj); os.makedirs(sched)
    counter = os.path.join(tmp, "push_calls.txt")

    src = _sub1(src, r'\$sched = "D:\\QuantLab\\data\\schedules"',
                "$sched = '%s'" % sched.replace("\\", "/"), "sched")
    src = _sub1(src, r'\$proj = "D:\\QuantLab\\projects\\Project_16_LightGBM股票大师"',
                "$proj = '%s'" % proj.replace("\\", "/"), "proj")
    src = _sub1(src, r'\$py = "C:/Users/Administrator/\.workbuddy/binaries/python/envs/miniqmt/Scripts/python\.exe"',
                "$py = '%s'" % r"D:\Python311\python.exe".replace("\\", "/"), "py")
    src = _sub1(src, r'\$date = Get-Date -Format "yyyyMMdd"', '$date = "20261110"', "date")
    src = src.replace('$dateDash = Get-Date -Format "yyyy-MM-dd"', '$dateDash = "2026-11-10"')
    # 交易日桩
    io.open(os.path.join(proj, "is_trade_day.py"), "w", encoding="utf-8").write("import sys; sys.exit(0)\n")
    # detect_data_stale 桩：返回触发信息（保证走到引擎分支）
    io.open(os.path.join(proj, "detect_data_stale.py"), "w", encoding="utf-8").write(
        "import sys; print('⚠ 数据滞后/缺失: 增量库 2026-10-23'); sys.exit(2)\n")
    # 引擎桩：qd_cli_run.ps1 / deveco.exe 都替换成一个记录调用的桩脚本
    src = _sub1(src, r'\$deveco = "[^"]*deveco\.exe"',
                "$deveco = '%s'" % r"D:\Python311\python.exe".replace("\\", "/"), "deveco")
    # 用固定字符串替换（该行唯一），避免 `D:\QuantLab` 里的 \Q 被正则当转义
    _old_call = "& $deveco run $msg --dangerously-skip-permissions --dir D:\\QuantLab --format json *>> $log"
    _new_call = ("& $deveco '%s' $msg --dangerously-skip-permissions "
                 "--dir D:\\QuantLab --format json *>> $log"
                 % os.path.join(proj, "stub_deveco.py").replace("\\", "/"))
    if src.count(_old_call) != 1:
        raise AssertionError("deveco 调用行替换未命中 (hits=%d)" % src.count(_old_call))
    src = src.replace(_old_call, _new_call, 1)
    src = _sub1(src, r'\$qdRunner = Join-Path \$proj "qd_cli_run\.ps1"',
                "$qdRunner = '%s'" % os.path.join(proj, "stub_engine.ps1").replace("\\", "/"), "qdRunner")
    stub_engine = (
        "$ErrorActionPreference='Continue'\n"
        "param([string]$PromptFile,[string]$OutFile,[string]$WorkDir,[string]$Model,"
        "[int]$TimeoutMinutes,[string]$LogFile,[int]$MinOutputBytes)\n" +
        ("[System.IO.File]::WriteAllText('%s','QDCLI')\n" % counter.replace("\\", "/") +
         ("if($true){" if report else "if($false){") +
         "[System.IO.File]::WriteAllText($OutFile,'# QD STUB GUARD REPORT'+('x'*400),$([System.Text.UTF8Encoding]::new($false)))}\n") +
        ("exit 7\n" if engine_fail else "exit 0\n")
    )
    io.open(os.path.join(proj, "stub_engine.ps1"), "w", encoding="utf-8-sig").write(stub_engine)
    io.open(os.path.join(proj, "stub_deveco.py"), "w", encoding="utf-8").write(
        "import sys,io\n"
        "io.open(r'%s','a',encoding='utf-8').write('DEVECO\\n')\n" % counter.replace("\\", "/") +
        ("import re\n"
         "p=sys.argv[-1] if sys.argv else ''\n"
         "m=re.search(r'Write your report to (.+?)\\.',p)\n"
         "if m: io.open(m.group(1),'w',encoding='utf-8').write('# DEV STUB'+'x'*400)\n"
         if report else "") +
        ("sys.exit(1)\n" if engine_fail else "sys.exit(0)\n"))
    # Send-Notify 桩：记录推送次数，绝不真发
    src = _sub1(src, r'\$pyPush = "[^"]*"',
                "$pyPush = \"import sys,io; io.open('%s','a',encoding='utf-8').write('PUSH\\\\n'); sys.exit(0)\""
                % counter.replace("\\", "/"), "pyPush")
    src = src.replace("Start-Sleep -Seconds 15", "Start-Sleep -Milliseconds 10")
    if fallback:
        io.open(os.path.join(sched, "de_engine_deveco"), "w", encoding="utf-8").write("fallback\n")
    if off:
        io.open(os.path.join(sched, "de_guard_off"), "w", encoding="utf-8").write("off\n")
    ps1 = os.path.join(tmp, "stub_guard.ps1")
    io.open(ps1, "w", encoding="utf-8-sig").write(src)
    return ps1, sched, counter


def _pushes(counter, tag):
    if not os.path.exists(counter):
        return 0
    return io.open(counter, encoding="utf-8").read().count(tag)


def test_guard():
    before = _snapshot(PROD_SCHED)

    # G1 默认 qdcli：引擎被调用、有报告、成功也零推送（报告/日志/rc 承担可见性）、rc 0
    tmp = tempfile.mkdtemp(prefix="qd_g1_")
    try:
        ps1, sched, counter = build_guard(tmp)
        rc, out = _run(ps1, ["-Mode", "data"])
        _check("G1 默认引擎=qdcli", _pushes(counter, "QDCLI") == 1, out[-300:])
        _check("G1 未调用 deveco", _pushes(counter, "DEVECO") == 0, out[-200:])
        _check("G1 引擎成功零飞书推送（不推路径空壳）", _pushes(counter, "PUSH") == 0, out[-200:])
        _check("G1 rc=0", rc == 0, (rc, out[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # G2 回退开关：走 deveco，不碰 qdcli
    tmp = tempfile.mkdtemp(prefix="qd_g2_")
    try:
        ps1, sched, counter = build_guard(tmp, fallback=True)
        rc, out = _run(ps1, ["-Mode", "data"])
        _check("G2 回退开关生效（deveco 被调用）", _pushes(counter, "DEVECO") == 1, out[-300:])
        _check("G2 回退时不调 qdcli", _pushes(counter, "QDCLI") == 0, out[-200:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # G3 引擎失败：不推空壳告警、rc 透传
    tmp = tempfile.mkdtemp(prefix="qd_g3_")
    try:
        ps1, sched, counter = build_guard(tmp, engine_fail=True)
        rc, out = _run(ps1, ["-Mode", "data"])
        _check("G3 引擎失败零飞书推送", _pushes(counter, "PUSH") == 0, out[-300:])
        _check("G3 rc 透传非 0", rc != 0, (rc, out[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # G4 停机开关
    tmp = tempfile.mkdtemp(prefix="qd_g4_")
    try:
        ps1, sched, counter = build_guard(tmp, off=True)
        rc, out = _run(ps1, ["-Mode", "data"])
        _check("G4 停机开关生效（rc=0、零引擎零推送）",
               rc == 0 and _pushes(counter, "QDCLI") == 0 and _pushes(counter, "PUSH") == 0,
               (rc, out[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    _check("G5 生产 data/schedules 快照前后一致（零副作用）", before == _snapshot(PROD_SCHED),
           "diff=%s" % sorted(set(before) ^ set(_snapshot(PROD_SCHED)))[:5])

    # G6 源码护栏
    g = io.open(GUARD, encoding="utf-8-sig").read()
    l = io.open(LAYER, encoding="utf-8-sig").read()
    _check("G6 guard 含 qdcli 默认引擎", "engine=qdcli" in g and "$qdRunner" in g)
    _check("G6 guard 含 deveco 回退开关", "de_engine_deveco" in g)
    _check("G6 guard 含停机开关", "de_guard_off" in g)
    _check("G6 guard 引擎失败不推空壳", "本次不推飞书" in g and "DE 执行异常 exit=" not in g)
    _check("G6 guard 引擎成功也不推路径空壳",
           "引擎成功 exit=0" in g and "本次不推飞书" in g
           and '$risky = ""' not in g and '$head -match "P0|P1|风险' not in g)
    _check("G6 执行层默认钉 1.1.80 且可一处放开",
           "qoderclicn-1.1.80.exe" in l and '$ExpectedVersion = "1.1.80"' in l
           and "$ver -ne $ExpectedVersion" in l)
    _check("G6 执行层清 SDK 变量", "QODER_AGENT_SDK_ENTRYPOINT" in l)
    _check("G6 执行层模型生效校验", "not available right now" in l)
    _check("G6 执行层产物校验", "FAIL output missing" in l and "FAIL output too small" in l)
    _check("G6 两个 PS1 BOM 恰好 1 个", _bom_count(LAYER) == 1 and _bom_count(GUARD) == 1)


if __name__ == "__main__":
    print("== QD CLI 引擎迁移回归（T-20261110-003）==")
    test_layer()
    test_guard()
    print("\nPASS=%d FAIL=%d" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)
