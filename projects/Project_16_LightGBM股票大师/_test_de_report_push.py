# -*- coding: utf-8 -*-
"""de_report_daily.ps1 分支矩阵回归（2026-11-10）。

背景：14:50 `Quant_P16_DE_Report_Pregenerate` 跑 de_report_daily.ps1 -Task close，
2026-11-10 DE 报 `Sign in with HUAWEI ID to use built-in models.`，报告文件未生成，
旧实现把「路径 + 退出码 + 解析统计」拼成一条**空壳告警**推到飞书（诚哥：看不到内容
推送没有意义）。修复：无报告内容 -> 不推飞书，改为本地日志 + .extract_failed + exit 10；
deveco.cmd -> 原生 exe；新增停机开关护栏。

测试策略（AGENTS「成功分支从未执行过必须跑分支矩阵」）：把真实 PS1 按行正则改写
路径/时钟常量复制进临时目录，deveco / 抽取器 / 推送 / is_trade_day 全部换成桩，
**任一替换未命中即 AssertionError**（防生产脚本漂移让测试变假绿）。
生产目录全程只读（仅快照前后对比），零真实飞书推送。
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "de_report_daily.ps1")
PROD_SCHED = r"D:\QuantLab\data\schedules"
PY = r"D:\Python311\python.exe"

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


def _sub1(text, pattern, repl, label, flags=0):
    """替换必须恰好命中 1 处，否则 AssertionError。

    用 lambda 返回字面量：repl 里含 Windows 路径 `\\U...`，交给 sub 的模板解析会
    被当成转义序列炸掉（bad escape \\U）。
    """
    new, n = re.subn(pattern, lambda m: repl, text, count=1, flags=flags)
    if n != 1:
        raise AssertionError("桩替换未命中(%s): %r (hits=%d)" % (label, pattern, n))
    return new


def _build(tmp, mode, off=False, preset_deveco_error=False):
    """把真实 PS1 改写为桩版，返回 (ps1_path, sched, push_counter_path)。"""
    src = io.open(SRC, encoding="utf-8-sig").read()
    proj = os.path.join(tmp, "proj")
    sched = os.path.join(tmp, "sched")
    os.makedirs(proj)
    os.makedirs(sched)
    counter = os.path.join(tmp, "push_calls.txt")

    # 路径常量：全部指向临时目录（生产目录零副作用）。
    # 必须用 PowerShell 单引号字符串：r"..." 是 Python 语法，PS 会解析成两个 token。
    src = _sub1(src, r'\$sched = "D:\\QuantLab\\data\\schedules"',
                "$sched = '%s'" % sched.replace("\\", "/"), "sched")
    src = _sub1(src, r'\$proj = "D:\\QuantLab\\projects\\Project_16_LightGBM股票大师"',
                "$proj = '%s'" % proj.replace("\\", "/"), "proj")
    src = _sub1(src, r'\$py = "C:/Users/Administrator/\.workbuddy/binaries/python/envs/miniqmt/Scripts/python\.exe"',
                "$py = '%s'" % PY.replace("\\", "/"), "py")
    src = _sub1(src, r'\$date = Get-Date -Format "yyyyMMdd"',
                '$date = "20261110"', "date")

    # deveco 用真实 python.exe 当桩：`& $py run $msg ...` 必然找不到脚本 run -> 非零退出，
    # 天然模拟「DE 生成失败、报告文件不存在」，且不需要伪造 exe。
    src = _sub1(src, r'\$deveco = "[^"]*deveco\.exe"', '$deveco = $py', "deveco")

    # 时钟/等待桩：预生成闸 25min、DE 重试 60s 全部压到毫秒
    src = _sub1(src, r'\(Get-Date\)\.AddMinutes\(25\)', '(Get-Date).AddSeconds(2)', "wait25")
    src = _sub1(src, r'Start-Sleep -Seconds 30', 'Start-Sleep -Milliseconds 10', "sleep30")
    src = _sub1(src, r'Start-Sleep -Seconds 60', 'Start-Sleep -Milliseconds 10', "sleep60")

    # 抽取器桩
    src = _sub1(src, r'"\$proj\\extract_de_report_push\.py"',
                '"$proj\\stub_extract.py"', "extract")

    # 经营指标卡片桩（close 任务会单独推，与本测试无关，但不能真发）
    io.open(os.path.join(proj, "push_strategy_metrics_card.py"), "w", encoding="utf-8").write(
        "print('stub metrics card')\n")
    # is_trade_day 桩：固定交易日
    io.open(os.path.join(proj, "is_trade_day.py"), "w", encoding="utf-8").write(
        "import sys; sys.exit(0)\n")

    # 抽取器桩：success=输出正文 / empty=空正文+非零
    if mode == "success":
        stub = ("import sys\n"
                "sys.stdout.write('📊 P16 盘后持仓复盘 · 2026-11-10 ｜ 7 只\\n逐票明细..\\n')\n"
                "sys.stderr.write('[抽取] hold=7\\n')\n"
                "sys.exit(0)\n")
    else:
        stub = ("import sys\n"
                "sys.stdout.write('')\n"
                "sys.stderr.write('[抽取] FAIL_NO_ROWS\\n')\n"
                "sys.exit(1)\n")
    io.open(os.path.join(proj, "stub_extract.py"), "w", encoding="utf-8").write(stub)

    # 推送桩：把每次真实调用追加到 counter，模拟 notify_feishu 成功。
    # Python 代码必须用单引号（PS 调原生命令会剥掉双引号，生产脚本原写法也是如此），
    # 再整段包进 PS 单引号字符串（内部单引号写成 ''）。
    py_code = ("import sys,io; "
               "io.open('%s','a',encoding='utf-8').write('PUSH\\n'); "
               "sys.exit(0)") % counter.replace("\\", "/")
    src = _sub1(src, r'\$nsCode = "import io,sys;[^"]*"',
                "$nsCode = '%s'" % py_code.replace("'", "''"), "nsCode")

    # 报告文件：success/empty 预置（幂等分支：当日已存在 -> 跳过 DE 重跑）；
    # missing 不预置，让 DE 桩失败走「报告不存在」分支。
    if mode in ("success", "empty"):
        io.open(os.path.join(sched, "de_report_close_20261110.md"), "w",
                encoding="utf-8").write("# stub report\n")
    else:
        # 预置一份 UTF-16LE 的 deveco 错误输出，验证 .NET 自动识别 BOM 能摘出报错
        if preset_deveco_error:
            err = ('{"type":"error","error":{"name":"UnknownError",'
                   '"data":{"message":"Sign in with HUAWEI ID to use built-in models."}}}')
            io.open(os.path.join(sched, "de_report_close_20261110.deveco.txt"), "w",
                    encoding="utf-16").write(err)

    if off:
        io.open(os.path.join(sched, "de_report_off"), "w", encoding="utf-8").write("off\n")

    # UTF-8 BOM 恰好 1 个（含中文 .ps1 的硬规则）
    ps1 = os.path.join(tmp, "stub_de_report_daily.ps1")
    io.open(ps1, "w", encoding="utf-8-sig").write(src)
    return ps1, sched, counter


def _run(ps1):
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", ps1, "-Task", "close"],
            capture_output=True, timeout=180)
        out = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
        return r.returncode, out
    except subprocess.TimeoutExpired:
        return -99, "TIMEOUT"


def _pushes(counter):
    if not os.path.exists(counter):
        return 0
    return io.open(counter, encoding="utf-8").read().count("PUSH")


def _log(sched):
    p = os.path.join(sched, "de_report_close_20261110.log")
    return io.open(p, encoding="utf-8", errors="replace").read() if os.path.exists(p) else ""


def main():
    before = _snapshot(PROD_SCHED)

    # L1：报告不存在 + DE 失败 -> 不推、exit 10、留痕、日志含 DE 报错
    tmp = tempfile.mkdtemp(prefix="de_rep_l1_")
    try:
        ps1, sched, counter = _build(tmp, "missing", preset_deveco_error=True)
        rc, out = _run(ps1)
        log = _log(sched)
        _check("L1 报告不存在时零飞书推送", _pushes(counter) == 0, _pushes(counter))
        _check("L1 退出码 10（无内容未推，非推送失败）", rc == 10, (rc, out[-300:]))
        _check("L1 写 .extract_failed 留痕",
               os.path.exists(os.path.join(sched, "de_report_close_20261110.extract_failed")))
        _check("L1 日志写明「本次不推飞书」", "本次不推飞书" in log, log[-500:])
        _check("L1 UTF-16LE deveco 输出能摘出华为 ID 报错",
               "Sign in with HUAWEI ID" in log, log[-800:])
        _check("L1 未写 .pushed（修好后可重推）",
               not os.path.exists(os.path.join(sched, "de_report_close_20261110.pushed")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # L2：报告存在 + 抽取成功 -> 推 1 次、exit 0、写 .pushed（成功分支从未跑过，必须验）
    tmp = tempfile.mkdtemp(prefix="de_rep_l2_")
    try:
        ps1, sched, counter = _build(tmp, "success")
        rc, out = _run(ps1)
        log = _log(sched)
        _check("L2 有内容时推送 1 次", _pushes(counter) == 1, (_pushes(counter), out[-300:]))
        _check("L2 退出码 0", rc == 0, (rc, out[-300:]))
        _check("L2 写 .pushed 幂等标记",
               os.path.exists(os.path.join(sched, "de_report_close_20261110.pushed")))
        _check("L2 日志写明推送成功", "飞书推送 成功" in log, log[-500:])
        body = os.path.join(sched, "de_report_close_20261110.pushmsg.txt")
        _check("L2 推送正文含报告内容（不是空壳）",
               os.path.exists(body) and "盘后持仓复盘" in io.open(body, encoding="utf-8", errors="replace").read())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # L3：报告存在但抽取为空 -> 同样不推
    tmp = tempfile.mkdtemp(prefix="de_rep_l3_")
    try:
        ps1, sched, counter = _build(tmp, "empty")
        rc, out = _run(ps1)
        _check("L3 抽取为空时零飞书推送", _pushes(counter) == 0, _pushes(counter))
        _check("L3 退出码 10", rc == 10, (rc, out[-300:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # L4：停机开关存在 -> 整轮跳过
    tmp = tempfile.mkdtemp(prefix="de_rep_l4_")
    try:
        ps1, sched, counter = _build(tmp, "success", off=True)
        rc, out = _run(ps1)
        _check("L4 停机开关生效（退出 0、零推送）", rc == 0 and _pushes(counter) == 0,
               (rc, _pushes(counter), out[-200:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    after = _snapshot(PROD_SCHED)
    _check("L5 生产 data/schedules 快照前后一致（零副作用）", before == after,
           "diff keys=%s" % sorted(set(before) ^ set(after))[:5])

    # L6：源码级护栏断言（防重构把「不推」改回「推失败详情」）
    src = io.open(SRC, encoding="utf-8-sig").read()
    _check("L6 源码不再拼接空壳告警文案", "本次未推送报告内容" not in src)
    _check("L6 源码含「本次不推飞书」日志", "本次不推飞书" in src)
    _check("L6 deveco 用原生 exe", "deveco-code\\bin\\deveco.exe" in src and "npm\\deveco.cmd" not in src)
    _check("L6 含停机开关护栏", "de_report_off" in src)


if __name__ == "__main__":
    print("== de_report_daily.ps1 分支矩阵回归（2026-11-10）==")
    main()
    print("\nPASS=%d FAIL=%d" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)
