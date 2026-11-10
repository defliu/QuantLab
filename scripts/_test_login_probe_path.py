# -*- coding: utf-8 -*-
"""qmt_login_probe 路径匹配与进程判定回归（只读，零副作用）

动机（2026-10-29 02:1x 实测踩到）：探针用 WMI 的 `ExecutablePath.StartsWith($d)` 判断
「这台客户端在不在跑」，而 WMI 永远返回反斜杠路径。传入 `D:/QMT交易端模拟`（正斜杠）时
匹配不到 ⇒ pid=None ⇒ 报 **EXIT=4「客户端进程不在（未启动）」**，而当时两台客户端明明在跑
（pid 6568 / 17932）。EXIT=4 会把排障方向带去「本机没启动/计划任务没拉起」，真根因却是券商侧
200003 登录超时（EXIT=2）——误报方向比漏报贵得多，故必须锁进测试。

覆盖：
  T1 四种写法（反斜杠 / 正斜杠 / 带尾分隔符 / 大小写混）都必须匹到同一个 pid
  T2/T2b 前缀边界：StartsWith 带尾分隔符 ⇒ 截断的目录名前缀不得误匹到真实客户端
  T3 禁扫真实交易客户端（正/反斜杠两种写法都要拒绝，rc=5）
  T4 兜底：进程匹配不到、但主日志 90 秒内仍在写 ⇒ rc=2 且状态不得出现「进程不在」
  T5 真没跑：不存在且无日志的目录 ⇒ rc=4（兜底不得把死目录也放行）

X1~X15（2026-11-10 T-20261110-004，跨零点误判 + WMI 启动时间解析）：
  X1 跨零点沿用正例（昨日登录后进程跨日、当日无登录事件、主日志新鲜 ⇒ rc=0 且自述证据）
  X2/X3 当日有引擎等待 / 200003 超时 ⇒ 绝不沿用（误报方向比漏报贵）
  X4/X5 昨日登录早于本轮进程启动 / 登录后又超时 ⇒ 不沿用
  X6/X7 主日志陈旧 / 启动日日志缺失 ⇒ 缺第二证据，不沿用
  X8 同日普通路径不受影响；X8b「重启前 login success 不算」老护栏复活（此前 start 恒为 null）
  X9 历史回放不推断当下；X10 pid=None 时不沿用且不误报「进程不在」
  X11 start 解析失败显式置 start_parse_failed；X12 verdict 字段序（STATE 必须最后）
  X14 WMI 时间串解析（invariant / zh-CN / 非法 pid 段）；X15 真机 pid→start 非空
  X16 大日志（>600KB）里早期的 login success 仍被流式扫到（旧尾部窗口必漏）

用法：
  C:/Users/Administrator/.workbuddy/binaries/python/envs/miniqmt/Scripts/python.exe \
      scripts/_test_login_probe_path.py
"""
import datetime as dt
import os
import shutil
import sys
import tempfile

# 控制台默认 GBK，正文里的 ⇒/─ 会 UnicodeEncodeError 吞掉后半轮结果 ⇒ 统一转 UTF-8 + 兜底替换
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from qmt_login_probe import find_process_start, norm_client_dir, probe_client  # noqa: E402

SANDBOX = r"D:\QMT交易端模拟"
PROD = r"D:\国金QMT交易端模拟"
FORBIDDEN = r"D:\国金证券QMT交易端"

results = []


def check(name, ok, info=""):
    results.append((name, bool(ok), info))
    print("%s %-58s %s" % ("PASS" if ok else "FAIL", name, info))


def pid_of(path):
    pid, _start, err = find_process_start(path)
    return pid, err


# ---- T1 同一目录四种写法，pid 必须一致且非空 -------------------------------
running = None
for cand in (SANDBOX, PROD):
    pid0, _ = pid_of(cand)
    if pid0:
        running = cand
        break

if running is None:
    check("T1 四种写法匹配同一 pid（跳过：两台客户端均未运行）", True,
          "本机此刻没有 XtItClient 进程，无法做正例——改由 T4 的合成日志验证兜底分支")
else:
    variants = [
        running,
        running.replace("\\", "/"),
        running + "\\",
        running + "/",
        running[0].lower() + running[1:],
        os.path.join(running, "bin.x64", ".."),
    ]
    pids = []
    for v in variants:
        p, err = pid_of(v)
        pids.append(p)
        if err:
            check("T1 无 WMI 错误", False, "%s ⇒ %s" % (v, err))
    check("T1 四种写法匹配同一 pid（正例=%s）" % running,
          all(p == pids[0] and p is not None for p in pids),
          "变体=%s pids=%s" % (len(variants), sorted(set(str(x) for x in pids))))

# ---- T2 前缀边界：目录名前缀（缺边界）不得吃掉同前缀的兄弟目录 -------------
tmp_root = tempfile.mkdtemp(prefix="qmtprobe_")
try:
    base = os.path.join(tmp_root, "boundary_parent")
    os.makedirs(os.path.join(base, "userdata", "log"))
    p_base, _ = pid_of(base)
    check("T2 前缀边界：临时目录及其截断前缀都不得误匹到真实客户端",
          p_base is None, "parent=%s" % p_base)
    if running:
        cut = running[:-1]  # 少一个字 = 真目录名的前缀，缺分隔符边界
        p_cut, _ = pid_of(cut)
        check("T2b 截断前缀不匹配（StartsWith 带尾分隔符）",
              p_cut is None, "%s ⇒ pid=%s（非 None 即边界失效）" % (cut, p_cut))
    else:
        check("T2b 截断前缀不匹配（跳过：无运行中的客户端）", True, "无正例可比")

    # ---- T4 兜底：无进程但主日志刚写过 ⇒ rc=2，不得报「进程不在」 ----------
    today = dt.date.today().strftime("%Y%m%d")
    log = os.path.join(base, "userdata", "log", "XtClient_%s.log" % today)
    with open(log, "w", encoding="utf-8") as f:
        f.write("%s.000 [LOGIN] Proxy client not logged\n" % dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    r4, rc4 = probe_client(base)
    check("T4 日志新鲜但目录没匹到进程 ⇒ rc=2（不误报未启动）",
          rc4 == 2 and "不在" not in r4["state"], "rc=%s state=%s" % (rc4, r4["state"][:70]))

    # ---- T5 真没跑：既没进程也没有日志 ⇒ 仍须 rc=4 -----------------------
    dead = os.path.join(tmp_root, "nope")
    r5, rc5 = probe_client(dead)
    check("T5 无进程无日志 ⇒ rc=4（兜底不得放水）",
          rc5 == 4 and r5["state"] == "客户端进程不在（未启动）", "rc=%s state=%s" % (rc5, r5["state"]))
finally:
    shutil.rmtree(tmp_root, ignore_errors=True)

# ---- T3 禁扫真实交易客户端（两种写法）------------------------------------
for form in (FORBIDDEN, FORBIDDEN.replace("\\", "/")):
    r, rc = probe_client(form)
    check("T3 禁扫真实交易客户端 rc=5（%s）" % ("反斜杠" if "\\" in form else "正斜杠"),
          rc == 5, "rc=%s state=%s" % (rc, r["state"]))

# ---- 归一函数自身 --------------------------------------------------------
check("norm_client_dir 统一为正斜杠无关的反斜杠无尾串",
      norm_client_dir("D:/QMT交易端模拟/") == r"D:\QMT交易端模拟"
      and norm_client_dir(r"D:\QMT交易端模拟\\") == r"D:\QMT交易端模拟",
      repr(norm_client_dir("D:/QMT交易端模拟/")))

# ---- X 跨零点沿用 + WMI 启动时间解析（2026-11-10 T-20261110-004）-------------
# 事故形态：客户端 20:54 自重启后进程跨零点，`login success` 留在昨天日志里，当天日志
# 一条登录事件都没有 ⇒ 旧探针判 state=未知 / rc=2「未登录」。实测两台客户端都在正常
# 推账户数据（沙箱 229 条 / 主号 236 条 onPushDatas），交易会话明确活着。这个误报会让
# 夜间补跑 00:00–08:45 与日间 08:50–20:00 的每个槽位都记 WAIT，整段补跑窗静默失效。
# 挖下去还发现第二层：WMI CreationDate 被 PowerShell 按 zh-CN 格式化成
# `2026/11/9/周一 20:54:06`，两种 strptime 全解不了 ⇒ process_start 恒为 null ⇒
# 「重启前的 login success 不算已登录」这道 2026-10-29 加的护栏从来没生效过。
import io                        # noqa: E402
import re                        # noqa: E402
import subprocess                # noqa: E402
import qmt_login_probe as mod    # noqa: E402


class fake_wmi(object):
    """把 find_process_start / log_age_seconds / tcp_ok 三处外部依赖换成确定性桩。

    跨日分支是 live-only（历史回放不得用当下的进程状态推断当时），所以必须桩掉 WMI
    才能用临时目录测；tcp_ok 也桩掉，保证整套回归离线可跑、不依赖券商节点。
    """

    def __init__(self, pid, start, age, tcp=True):
        self.pid, self.start, self.age, self.tcp = pid, start, age, tcp

    def __enter__(self):
        self._orig = (mod.find_process_start, mod.log_age_seconds, mod.tcp_ok)
        mod.find_process_start = lambda d: (self.pid, self.start, None)
        mod.log_age_seconds = lambda p: self.age
        mod.tcp_ok = lambda *a, **k: self.tcp
        return self

    def __exit__(self, *exc):
        mod.find_process_start, mod.log_age_seconds, mod.tcp_ok = self._orig
        return False


def mk_client(root, name, today, today_lines, prev_date=None, prev_lines=None):
    base = os.path.join(root, name)
    ld = os.path.join(base, "userdata", "log")
    os.makedirs(ld, exist_ok=True)

    def w(date_str, lines):
        with open(os.path.join(ld, "XtClient_%s.log" % date_str), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    w(today, today_lines)
    if prev_date is not None:
        w(prev_date, prev_lines or [])
    return base


def at(day, hms):
    return "%s %s,000 [INFO] [LOGIN]" % (day.strftime("%Y-%m-%d"), hms)


TODAY = dt.date.today()
YDAY = TODAY - dt.timedelta(days=1)
START = dt.datetime.combine(YDAY, dt.time(20, 54, 6))
OK_LINE = at(YDAY, "20:54:12") + " [RESP] account [2_10125_106210_70180771] login success"
NOISE = ["%s.000 [WARN] [threadpool] dispatchThread_0 is alive" % TODAY.strftime("%Y-%m-%d 07:30:00")]
WAIT_LINE = at(TODAY, "07:30:00") + " Proxy client not logged"
TIMEOUT_LINE = at(TODAY, "07:30:00") + ' onLogin ErrorID: 200003, ErrorMsg: "超时"'

xroot = tempfile.mkdtemp(prefix="qmtprobe_x_")
try:
    # X1 正例：昨日登录 + 今日无登录事件 + 主日志新鲜 ⇒ rc=0 且明写跨日沿用
    b = mk_client(xroot, "x1", TODAY.strftime("%Y%m%d"), NOISE, YDAY.strftime("%Y%m%d"), [OK_LINE])
    with fake_wmi(4328, START, 31.0):
        r, rc = mod.probe_client(b)
    check("X1 跨零点沿用判已登录（rc=0 cross_day=True）",
          rc == 0 and r["logged_in"] and r["cross_day"], "rc=%s cross=%s" % (rc, r["cross_day"]))
    check("X1b 状态串必须自述「跨日沿用」+ 三条证据，不得冒充普通已登录",
          "跨日沿用" in r["state"] and "仍在写" in r["state"], r["state"][:90])
    check("X1c last_success 取昨日那条登录时间", r["last_success"] == "2026-11-09 20:54:12"
          or r["last_success"] == START.strftime("%Y-%m-%d") + " 20:54:12", str(r["last_success"]))

    # X2 今日有引擎等待 ⇒ 说明引擎确实没账户，绝不沿用
    b = mk_client(xroot, "x2", TODAY.strftime("%Y%m%d"), NOISE + [WAIT_LINE],
                  YDAY.strftime("%Y%m%d"), [OK_LINE])
    with fake_wmi(4328, START, 31.0):
        r, rc = mod.probe_client(b)
    check("X2 今日 Proxy client not logged ⇒ 不沿用（rc=2）",
          rc == 2 and not r["logged_in"] and not r["cross_day"], "rc=%s state=%s" % (rc, r["state"][:60]))

    # X3 今日有 200003 超时 ⇒ 券商侧真故障，不得被昨日成功盖掉
    b = mk_client(xroot, "x3", TODAY.strftime("%Y%m%d"), NOISE + [TIMEOUT_LINE],
                  YDAY.strftime("%Y%m%d"), [OK_LINE])
    with fake_wmi(4328, START, 31.0):
        r, rc = mod.probe_client(b)
    check("X3 今日 200003 超时 ⇒ 不沿用且归因券商侧（rc=2）",
          rc == 2 and not r["cross_day"] and "券商侧" in r["state"] and "120s" in r["state"],
          r["state"][:70])

    # X4 昨日那条登录早于本轮进程启动 ⇒ 属上一轮，不得沿用
    early = at(YDAY, "20:53:00") + " [RESP] account [x] login success"
    b = mk_client(xroot, "x4", TODAY.strftime("%Y%m%d"), NOISE, YDAY.strftime("%Y%m%d"), [early])
    with fake_wmi(4328, START, 31.0):
        r, rc = mod.probe_client(b)
    check("X4 昨日登录早于进程启动 ⇒ 不沿用（rc=2）",
          rc == 2 and not r["logged_in"], "rc=%s cross=%s" % (rc, r["cross_day"]))

    # X5 昨日登录之后又超时 ⇒ 会话已断，不得沿用
    later_to = at(YDAY, "23:10:00") + ' onLogin ErrorID: 200003, ErrorMsg: "超时"'
    b = mk_client(xroot, "x5", TODAY.strftime("%Y%m%d"), NOISE,
                  YDAY.strftime("%Y%m%d"), [OK_LINE, later_to])
    with fake_wmi(4328, START, 31.0):
        r, rc = mod.probe_client(b)
    check("X5 昨日登录后又超时 ⇒ 不沿用（rc=2）",
          rc == 2 and not r["logged_in"], "rc=%s cross=%s" % (rc, r["cross_day"]))

    # X6 主日志陈旧（进程可能挂死）⇒ 缺第二证据，不沿用
    b = mk_client(xroot, "x6", TODAY.strftime("%Y%m%d"), NOISE, YDAY.strftime("%Y%m%d"), [OK_LINE])
    with fake_wmi(4328, START, 9999.0):
        r, rc = mod.probe_client(b)
    check("X6 主日志陈旧 ⇒ 不沿用（rc=2，宁可 WAIT 不放假登录）",
          rc == 2 and not r["logged_in"] and r.get("main_log_age_sec") == 9999.0,
          "rc=%s age=%s" % (rc, r.get("main_log_age_sec")))

    # X7 启动日日志不存在 ⇒ 无从取证，不沿用
    b = mk_client(xroot, "x7", TODAY.strftime("%Y%m%d"), NOISE)
    with fake_wmi(4328, START, 31.0):
        r, rc = mod.probe_client(b)
    check("X7 启动日日志缺失 ⇒ 不沿用（rc=2）", rc == 2 and not r["logged_in"], "rc=%s" % rc)

    # X8 同日正常路径不受影响（进程今天启动、今天登录）
    st_today = dt.datetime.combine(TODAY, dt.time(7, 40, 2))
    ok_today = at(TODAY, "07:40:10") + " [RESP] account [x] login success"
    b = mk_client(xroot, "x8", TODAY.strftime("%Y%m%d"), NOISE + [ok_today])
    with fake_wmi(14688, st_today, 5.0):
        r, rc = mod.probe_client(b)
    check("X8 同日登录仍走普通路径（rc=0 cross_day=False）",
          rc == 0 and r["logged_in"] and not r["cross_day"] and r["state"] == "已登录",
          "rc=%s state=%s" % (rc, r["state"]))

    # X8b 同日但登录早于本轮启动 ⇒ 老护栏必须真的生效（此前因 start=None 从未生效）
    b = mk_client(xroot, "x8b", TODAY.strftime("%Y%m%d"),
                  NOISE + [at(TODAY, "07:00:00") + " [RESP] account [x] login success"])
    with fake_wmi(14688, st_today, 5.0):
        r, rc = mod.probe_client(b)
    check("X8b 重启前的 login success 不算已登录（老护栏复活）",
          rc == 2 and not r["logged_in"] and "本轮进程启动" in r["state"], r["state"][:70])

    # X9 历史回放不得用当下进程状态推断当时
    b = mk_client(xroot, "x9", TODAY.strftime("%Y%m%d"), NOISE, YDAY.strftime("%Y%m%d"), [OK_LINE])
    r, rc = mod.probe_client(b, as_of="080000")
    check("X9 历史回放（as_of）不走跨日沿用", rc == 2 and not r["cross_day"], "rc=%s" % rc)

    # X10 WMI 匹不到进程 ⇒ 不得借跨日分支宣布已登录，仍走「日志新鲜」兜底
    b = mk_client(xroot, "x10", TODAY.strftime("%Y%m%d"), NOISE, YDAY.strftime("%Y%m%d"), [OK_LINE])
    with fake_wmi(None, None, 31.0):
        r, rc = mod.probe_client(b)
    check("X10 pid=None 时不沿用，且不误报「进程不在」",
          rc == 2 and not r["logged_in"] and "不在" not in r["state"], r["state"][:70])

    # X11 拿到 pid 却解不出启动时间 ⇒ 必须显式喊降级，不能再静默留 null
    b = mk_client(xroot, "x11", TODAY.strftime("%Y%m%d"), NOISE + [ok_today])
    with fake_wmi(6256, None, 5.0):
        r, rc = mod.probe_client(b)
    check("X11 start 解析失败要置 start_parse_failed（护栏降级可见）",
          r.get("start_parse_failed") is True, str(r.get("start_parse_failed")))

    # X12 verdict 行字段序：STATE 必须最后（retry.ps1 用 `STATE=(.+)$` 取到行尾）
    fake_res = {"logged_in": True, "login_node": "1.2.3.4:56001", "tcp_node_ok": True,
                "state": "已登录（跨日沿用：xxx）", "start_parse_failed": False,
                "detail": "", "process_pid": 1}
    orig_probe, orig_argv = mod.probe_client, sys.argv
    buf = io.StringIO()
    orig_stdout = sys.stdout
    try:
        mod.probe_client = lambda *a, **k: (fake_res, 0)
        sys.argv = ["qmt_login_probe.py", "--verdict", "--client", SANDBOX]
        sys.stdout = buf
        mod.main()
    finally:
        sys.stdout = orig_stdout
        mod.probe_client, sys.argv = orig_probe, orig_argv
    line = buf.getvalue().strip()
    m_state = re.search(r"STATE=(.+)$", line)
    check("X12 verdict 含 STARTFAIL 且插在 STATE 之前",
          "STARTFAIL=0" in line and line.index("STARTFAIL=") < line.index("STATE="), line[:110])
    check("X12b retry.ps1 的 `STATE=(.+)$` 不会吞掉别的键",
          m_state is not None and m_state.group(1) == fake_res["state"],
          m_state.group(1) if m_state else "无匹配")
    check("X12c LOGGED=1 仍可被 retry.ps1 的 -match 命中", "LOGGED=1" in line, line[:40])

    # X13 classify_login 语义：引擎等待不参与排序；三类事件取时间最新
    eng = at(TODAY, "09:00:00") + " Proxy client not logged"
    ok9 = at(TODAY, "08:00:00") + " [RESP] account [x] login success"
    to9 = at(TODAY, "08:30:00") + ' ErrorID: 200003, ErrorMsg: "超时"'
    k, ts, _l, ew = mod.classify_login([ok9, to9, eng])
    check("X13 引擎等待不得盖掉登录事件排序", k == "200003 超时" and ew is not None, "kind=%s" % k)
    k2, _t2, _l2, ew2 = mod.classify_login([to9, ok9.replace("08:00:00", "08:45:00"), eng])
    check("X13b 三类事件取最新一条", k2 == "login success", "kind=%s" % k2)
    k3, _t3, _l3, ew3 = mod.classify_login([eng])
    check("X13c 只有引擎等待时 kind=None 且兜底可见", k3 is None and ew3 is not None, "kind=%s" % k3)

    # X14 WMI 时间串解析：区域无关主格式 + CIM_DATETIME 剥数字后的 14 位
    class _R(object):
        def __init__(self, out):
            self.stdout = out
    orig_run = subprocess.run
    try:
        subprocess.run = lambda *a, **k: _R(b"6256|20261109205406\r\n")
        pid14, st14, err14 = mod.find_process_start(SANDBOX)
        check("X14 invariant 格式 yyyyMMddHHmmss 可解析",
              pid14 == 6256 and st14 == dt.datetime(2026, 11, 9, 20, 54, 6) and err14 is None,
              "pid=%s start=%s" % (pid14, st14))
        subprocess.run = lambda *a, **k: _R(b"6256|2026/11/9/\xd6\xdc\xd2\xbb 20:54:06\r\n")
        _p15, st15, _e15 = mod.find_process_start(SANDBOX)
        check("X14b zh-CN 带星期的旧格式解不了（正是本次事故根因，必须靠 PS 侧 invariant 修）",
              st15 is None, "start=%s" % st15)
        # 真实 PowerShell 输出是 `$r -join ';'`，桩也必须用分号拼（换行不是契约的一部分）
        subprocess.run = lambda *a, **k: _R(b"not-a-pid|x;6256|20261109205406\r\n")
        pid16, st16, _ = mod.find_process_start(SANDBOX)
        check("X14c 非法 pid 段不得抛异常，继续找下一段",
              pid16 == 6256 and st16 is not None, "pid=%s" % pid16)
    finally:
        subprocess.run = orig_run

    # X16 尾部窗口回归：登录行在文件开头，之后堆 700KB 噪声（旧 600KB read_tail 必漏）。
    # 11:00 真机实测两台日志均 ~3.8MB、login success 在 2.9MB 处、600KB 尾巴从 3.2MB 开始。
    big = [ok_today] + ["%s.000 [WARN] [threadpool] dispatchThread_%d is alive" % (
        TODAY.strftime("%Y-%m-%d 09:00:00"), i % 8) for i in range(12000)]
    b = mk_client(xroot, "x16", TODAY.strftime("%Y%m%d"), big)
    _sz = os.path.getsize(os.path.join(b, "userdata", "log", "XtClient_%s.log" % TODAY.strftime("%Y%m%d")))
    with fake_wmi(14688, st_today, 5.0):
        r, rc = mod.probe_client(b)
    check("X16 大日志（%d B > 600KB）里早期的 login success 仍能被流式扫到" % _sz,
          _sz > 600000 and rc == 0 and r["logged_in"], "size=%s rc=%s state=%s" % (_sz, rc, r["state"][:60]))
    check("X16b 流式扫描不得把跨日逻辑误触发（同日进程）", not r["cross_day"], str(r["cross_day"]))
finally:
    shutil.rmtree(xroot, ignore_errors=True)

# X15 真机正例：本机有客户端在跑时，pid 非空就必须解得出 start（事故前恒为 null）
_live_pid, _live_start, _live_err = mod.find_process_start(SANDBOX)
if _live_pid is None:
    _live_pid, _live_start, _live_err = mod.find_process_start(PROD)
if _live_pid is None:
    check("X15 真机 pid→start 非空（跳过：本机此刻无客户端进程）", True, "无正例")
else:
    check("X15 真机 pid→start 非空（zh-CN 区域下也必须解得出）",
          _live_start is not None, "pid=%s start=%s err=%s" % (_live_pid, _live_start, _live_err))

bad = [n for n, ok, _ in results if not ok]
print("\n==== %d/%d 项通过 ====" % (len(results) - len(bad), len(results)))
if bad:
    print("失败项: %s" % ", ".join(bad))
sys.exit(1 if bad else 0)
