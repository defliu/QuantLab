# -*- coding: utf-8 -*-
"""QMT 客户端登录状态探针（确定性脚本，零 LLM 依赖）

用途：夜间闭环 `Quant_P16_QMT_NightlyDeploy` 的失败绝大多数不是「产物/构建」问题，
而是客户端根本没登上券商柜台——策略压根不会被加载，于是轮询 BUILD_TAG 300s 超时，
报告只写「当日无任何输出」，看不出根因。本脚本把「登没上、为什么没登上」一次说清。

判据（全部来自本机实测日志签名，2026-10-29 校准）：
  登录成功  `[LOGIN][RESP] account [...] login success`
            `[AutoRunStrategy]account:70180771 login success`
  连接建立  `[TC::CProxyClient::onConnected] ... remote_addr = <ip>:<port>`（TCP 层已通）
  应用层超时 `onLogin ... ErrorID: 200003, ErrorMsg: "超时"`（TCP 通、柜台不应答 = 券商侧）
  端口拒连  `login status: 1 description: 由于目标计算机积极拒绝，无法连接。`（TCP 层就被拒）
  引擎等待  `[LOGIN] Proxy client not logged`（策略引擎空转，没账户）

跨零点（2026-11-10 T-20261110-004）：客户端 20:54/21:10 重启后进程会跨日，`login success`
  留在启动那天的日志里。当日无登录事件时回扫启动日日志（三条放行条件见 probe_client 内注释），
  命中则 `cross_day=true`、rc=0，状态串明写「跨日沿用」及其证据，绝不静默当普通已登录。
  同批修掉另两处让判定静默失效的根因：WMI CreationDate 按 zh-CN 带星期格式化导致
  `process_start` 恒为 null；以及只读 600KB 日志尾部会把开盘前的登录行挤出窗口。
  现改为区域无关时间串 + **流式扫整份日志**（内存有界）。`--verdict` 新增 STARTFAIL 键，
  且 STATE 必须保持最后一个字段（retry.ps1 用 `STATE=(.+)$` 取到行尾）。

安全边界（硬编码，不接受参数放宽）：
  只读日志 + 只探 TCP；绝不启动/重启/杀任何进程；
  目录命中 `国金证券QMT交易端`（真实交易账号）直接拒绝并报错退出。

用法：
  python scripts/qmt_login_probe.py                      # 主号 + 沙箱
  python scripts/qmt_login_probe.py --json               # 机器可读
  python scripts/qmt_login_probe.py --client "D:\\QMT交易端模拟"
退出码：0=全部已登录  2=有客户端未登录  4=进程不在  5=参数/路径违规
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import socket
import sys

FORBIDDEN_MARK = "国金证券QMT交易端"  # 真实交易客户端，禁止任何读写/扫描
DEFAULT_CLIENTS = [r"D:\国金QMT交易端模拟", r"D:\QMT交易端模拟"]
DEFAULT_NODE = ("180.169.107.19", 56001)

RE_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[,.]\d+")
RE_REMOTE = re.compile(r"remote_addr = (\d+\.\d+\.\d+\.\d+):(\d+)")
SIGN_SUCCESS = ("login success",)
SIGN_TIMEOUT_200003 = ("200003",)
SIGN_REFUSE = ("积极拒绝",)
SIGN_WAIT_ENGINE = ("Proxy client not logged",)

# 跨零点沿用（2026-11-10 T-20261110-004）：当日主日志必须在 300 秒内写过，才认「进程还活着」
# ——WMI 里的 pid 可能是挂死残留，不能只信它。
CROSS_DAY_LOG_FRESH_SEC = 300


def is_login_line(line):
    return "[LOGIN]" in line or "CProxyClient" in line or "CLoginDialog" in line


def iter_login_lines(path):
    """流式扫**整份**日志，只 yield 登录相关行。

    ★ 2026-11-10（T-20261110-004 第三层）：旧实现只读尾部 600KB，而 `login success` 是
      一次性事件（进程启动后 30~90s 写一条），日志却全天增长。实测 11:00 两台客户端日志
      均约 3.8MB、登录行在 2.9MB 处、600KB 尾巴从 3.2MB 才开始 ⇒ 开盘后必然把「已登录」
      判成 rc=2，整个日间补跑窗静默失效。故改为逐行流式扫描：既不漏早期登录事件，也不把
      数十 MB 日志整份读进内存。跨日回扫启动日日志同样走这里，不再设尾部字节上限。
      QMT 引擎日志是**混合编码**（英文行 ASCII、部分中文 UTF-8、部分中文 GBK），逐行先试
      UTF-8、失败退回 GBK；登录标记是 ASCII，先在 bytes 上过滤可省掉绝大部分解码开销。
    """
    try:
        f = open(path, "rb")
    except OSError:
        return
    with f:
        for chunk in f:
            if not (b"[LOGIN]" in chunk or b"CProxyClient" in chunk or b"CLoginDialog" in chunk):
                continue
            try:
                yield chunk.decode("utf-8")
            except UnicodeDecodeError:
                yield chunk.decode("gbk", "replace")


def parse_ts(line):
    m = RE_TS.match(line)
    if not m:
        return None
    try:
        return dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def tcp_ok(host, port, timeout=3.0):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def norm_client_dir(dir_path):
    """把调用方给的客户端目录归一成 WMI `ExecutablePath` 能对齐的反斜杠形式。

    WMI 的 ExecutablePath 永远是 `D:\\QMT交易端模拟\\bin.x64\\XtItClient.exe`（反斜杠、
    大小写随安装），而调用方完全可能传正斜杠（`D:/QMT交易端模拟`，配置文件里很常见）或多带
    尾分隔符。原样做 StartsWith 会**静默匹配不到** ⇒ pid=None ⇒ 报 EXIT=4「客户端进程不在
    （未启动）」。这个误报比漏报更贵：EXIT=4 的排障方向是「本机没启动/计划任务没拉起」，
    能把一上午的判定带偏（真根因是券商侧 200003 超时，EXIT=2）。
    """

    d = os.path.normpath(str(dir_path).strip())
    return d.rstrip("\\/")


def log_age_seconds(path):
    """主日志距上次写入多少秒；文件不存在/读不到返回 None（只读，绝不创建）。"""
    try:
        return (dt.datetime.now() - dt.datetime.fromtimestamp(os.path.getmtime(path))).total_seconds()
    except OSError:
        return None


def find_process_start(dir_path):
    """用 WMI 查该目录下 XtItClient.exe 的启动时间（只读查询，不碰进程）。

    ★ 2026-11-10（T-20261110-004）：必须让 PowerShell 输出**区域无关**的时间串。
      旧写法 `'{0}|{1}' -f $_.ProcessId, $_.CreationDate` 走当前文化的 DateTime.ToString()，
      本机 zh-CN 实测输出 `2026/11/9/周一 20:54:06`（带星期、月/日/时不补零），下面两种
      strptime 全解不了 ⇒ start=None。后果不是报错而是**两道护栏静默失效**：
      ①「本轮进程启动之前的 login success 属上一轮」过滤（2026-10-29 加）从来没生效过，
         重启后立刻拿重启前的登录成功当现状；②跨零点沿用分支要求 start 非空，永远进不去。
      现改为 DateTime 时显式 ToString('yyyyMMddHHmmss', InvariantCulture)；非 DateTime
      （Get-WmiObject 的 CIM_DATETIME 串 `20261109205406.123456+480`）则剥非数字取前 14 位。
    """
    base = norm_client_dir(dir_path) + "\\"  # 带尾分隔符再前缀匹配，防 D:\\X 误配 D:\\X2
    ps = (
        "$d='%s'; $r=@(); Get-CimInstance Win32_Process -Filter \"Name='XtItClient.exe'\" | "
        "ForEach-Object { if ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($d, "
        "[StringComparison]::OrdinalIgnoreCase)) { "
        "$cd=$_.CreationDate; "
        "if ($cd -is [datetime]) { $t=$cd.ToString('yyyyMMddHHmmss', "
        "[Globalization.CultureInfo]::InvariantCulture) } "
        "else { $t=(([string]$cd) -replace '[^0-9]',''); "
        "if ($t.Length -gt 14) { $t=$t.Substring(0,14) } }; "
        "$r += ('{0}|{1}' -f $_.ProcessId, $t) } }; $r -join ';'" % base.replace("'", "''")
    )
    import subprocess

    try:
        out = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            capture_output=True, timeout=30,
        ).stdout.decode("gbk", "replace")
    except Exception as exc:  # noqa: BLE001
        return None, None, "WMI 查询失败: %s" % exc
    pid, start = None, None
    for chunk in out.strip().split(";"):
        if "|" not in chunk:
            continue
        a, b = chunk.split("|", 1)
        try:
            pid = int(a.strip())
        except ValueError:
            continue
        b = b.strip()
        try:  # 区域无关主格式（上面 PowerShell 显式指定的那种）
            start = dt.datetime.strptime(b[:14], "%Y%m%d%H%M%S")
        except ValueError:
            try:  # 兜底：某些区域格式 2026/10/29 0:23:09
                start = dt.datetime.strptime(b[:19], "%Y/%m/%d %H:%M:%S")
            except ValueError:
                start = None
        break
    return pid, start, None


def classify_login(lines):
    """把已过滤的日志行归成「最近一次登录事件」。

    返回 `(kind, ts, line, engine_wait)`，kind ∈ {None, "login success", "200003 超时", "端口拒连"}。
    `Proxy client not logged` 每 5 秒刷一条、永远是"最新一行"，会盖掉真正的登录尝试结论，
    因此它不参与排序，只在三种登录事件全部缺席时兜底。
    """
    last_ok = last_timeout = last_refuse = last_engine_wait = None
    for l in lines:
        ts = parse_ts(l)
        if any(s in l for s in SIGN_SUCCESS):
            last_ok = (ts, l)
        elif any(s in l for s in SIGN_TIMEOUT_200003):
            last_timeout = (ts, l)
        elif any(s in l for s in SIGN_REFUSE):
            last_refuse = (ts, l)
        elif any(s in l for s in SIGN_WAIT_ENGINE):
            last_engine_wait = (ts, l)
    cands = [("login success", last_ok), ("200003 超时", last_timeout), ("端口拒连", last_refuse)]
    cands = [(k, v) for k, v in cands if v]
    cands.sort(key=lambda kv: kv[1][0] or dt.datetime.min)
    if cands:
        kind, (ts, line) = cands[-1]
        return kind, ts, line, last_engine_wait
    return None, None, None, last_engine_wait


def probe_client(dir_path, date_str=None, as_of=None):
    res = {
        "client": dir_path,
        "process_pid": None,
        "process_start": None,
        "logged_in": False,
        "cross_day": False,
        "state": "未知",
        "login_node": None,
        "tcp_node_ok": None,
        "last_success": None,
        "last_failure": None,
        "detail": "",
    }
    if FORBIDDEN_MARK in dir_path:
        res["state"] = "禁止扫描真实交易客户端"
        res["detail"] = "命中 %s" % FORBIDDEN_MARK
        return res, 5

    dir_path = norm_client_dir(dir_path)
    res["client"] = dir_path

    live = as_of is None
    pid, start, err = find_process_start(dir_path) if live else (None, None, None)
    res["process_pid"] = pid
    res["process_start"] = start.strftime("%Y-%m-%d %H:%M:%S") if start else None
    # 拿到了 pid 却解不出启动时间 = 两道护栏（重启前登录过滤 / 跨日沿用）静默降级，
    # 必须显式喊出来，不能像 2026-11-10 之前那样只在 JSON 里留一个 null。
    res["start_parse_failed"] = bool(live and pid is not None and start is None)
    if err:
        res["detail"] = err

    if date_str is None:
        date_str = dt.date.today().strftime("%Y%m%d")
    res["log_date"] = date_str
    main_log = os.path.join(dir_path, "userdata", "log", "XtClient_%s.log" % date_str)
    res["main_log"] = main_log
    lines = list(iter_login_lines(main_log))
    cutoff = None
    if as_of is not None:
        day = dt.datetime.strptime(date_str, "%Y%m%d")
        cutoff = day + dt.timedelta(hours=int(as_of[:2]), minutes=int(as_of[2:4]), seconds=int(as_of[4:6]))
        lines = [l for l in lines if (parse_ts(l) or dt.datetime.max) <= cutoff]
        res["as_of"] = cutoff.strftime("%Y-%m-%d %H:%M:%S")

    node = None
    for l in reversed(lines):
        m = RE_REMOTE.search(l)
        if m:
            node = (m.group(1), int(m.group(2)))
            break
    if node is None:
        node = DEFAULT_NODE
    res["login_node"] = "%s:%d" % node
    # 历史回放不探活 TCP（当下的连通性不代表当时）
    res["tcp_node_ok"] = tcp_ok(*node) if live else None

    kind, ts, line, last_engine_wait = classify_login(lines)
    if kind:
        res["last_failure"] = ts.strftime("%H:%M:%S") if ts else None
        if kind == "login success":
            res["logged_in"] = True
            res["state"] = "已登录"
            res["last_success"] = ts.strftime("%Y-%m-%d %H:%M:%S") if ts else None
        elif kind == "200003 超时":
            res["state"] = "未登录：TCP 已通、柜台登录报文 120s 不应答（券商侧，非本机；人工点登录同样超时）"
        else:
            res["state"] = "未登录：登录节点拒绝 TCP（券商侧断连）"
        res["detail"] = (line or "")[-180:]
    elif last_engine_wait:
        res["state"] = "未登录：策略引擎报 Proxy client not logged（当日无登录尝试记录）"
        res["detail"] = last_engine_wait[1][-180:]

    # 实时判定时，本轮进程启动之前的 login success 属于上一轮，不能算已登录
    # （夜间闭环每轮都会重启客户端，重启后到登录成功之间有 30~90s 窗口）。
    if live and res["logged_in"] and start is not None and ts is not None and ts < start:
        res["logged_in"] = False
        res["state"] = "未登录：本轮进程启动（%s）之后尚无 login success" % start.strftime("%H:%M:%S")

    # ★ 跨零点沿用（2026-11-10 T-20261110-004）：客户端 20:54 自重启 / 21:10 闭环重启之后
    #   进程会跨过零点，`login success` 留在**启动那天**的日志里，而当天的日志一条登录事件
    #   都没有 ⇒ 旧实现判 state=未知 / rc=2「未登录」。实测沙箱 pid 未变、当日 229 条
    #   `onPushDatas ...70180771` 且 07:37:38 仍在更新账户资金，交易会话明确活着。
    #   这个误报会让夜间补跑 00:00–08:45 与日间 08:50–20:00 的**每一个槽位**都记 WAIT，
    #   整段补跑窗静默失效（AGENTS：误报方向比漏报贵；方向性结论必须有第二证据）。
    #   放行条件三条同时成立，缺一不可（宁可继续 WAIT，也不放一个假登录出去触发无谓重启）：
    #     ① 当日日志既无三类登录事件、也无 `Proxy client not logged`（引擎没账户会每 5s 刷一条）；
    #     ② 回扫**进程启动日**日志，最近一次登录事件是 login success 且 ts >= 进程启动时刻
    #        （证明是本轮进程登的；登录后又超时/拒连则说明会话已断，不得沿用）；
    #     ③ 当日主日志 300 秒内仍在写（进程活着的独立证据，不只信 WMI 的 pid）。
    #   历史回放（as_of）一律不走这条：当下的进程/日志新鲜度代表不了当时。
    if (live and not res["logged_in"] and kind is None and last_engine_wait is None
            and pid is not None and start is not None
            and start.strftime("%Y%m%d") != date_str):
        prev_date = start.strftime("%Y%m%d")
        prev_log = os.path.join(dir_path, "userdata", "log", "XtClient_%s.log" % prev_date)
        prev_lines = [l for l in iter_login_lines(prev_log)
                      if (parse_ts(l) or dt.datetime.min) >= start]
        p_kind, p_ts, p_line, _p_wait = classify_login(prev_lines)
        age = log_age_seconds(main_log)
        res["cross_day_log"] = prev_log
        res["cross_day_login"] = p_ts.strftime("%Y-%m-%d %H:%M:%S") if p_ts else None
        res["main_log_age_sec"] = round(age, 1) if age is not None else None
        if p_kind == "login success" and age is not None and age < CROSS_DAY_LOG_FRESH_SEC:
            res["logged_in"] = True
            res["cross_day"] = True
            res["last_success"] = p_ts.strftime("%Y-%m-%d %H:%M:%S")
            res["state"] = ("已登录（跨日沿用：本轮进程 %s 启动后于 %s 登录成功；当日无新登录事件、"
                            "无引擎等待，主日志 %.0f 秒前仍在写）" % (
                                start.strftime("%m-%d %H:%M:%S"), p_ts.strftime("%m-%d %H:%M:%S"), age))
            res["detail"] = (p_line or "")[-180:]

    if live and pid is None and not res["logged_in"]:
        # 兜底：pid 匹配不到有两种可能——进程真没起，或目录串没对齐/WMI 出错。
        # 主日志只有客户端进程自己在写，因此「刚才还在写」就是它在跑的硬证据，
        # 此时按 EXIT=2（在跑但未登录）处理，绝不报 EXIT=4 把排障方向带去「本机没启动」。
        age = log_age_seconds(main_log)
        if age is not None and age < 90:
            res["state"] = (
                "未登录：按目录匹配不到 XtItClient 进程，但主日志 %.0f 秒前仍在写（进程在跑，勿判为未启动）；"
                "日志签名：%s" % (age, res["state"] or "无")
            )
            return res, 2
        res["state"] = "客户端进程不在（未启动）"
        return res, 4

    if res["logged_in"]:
        # 登录后策略是否真被加载（FormulaOutput 有新增行）
        fo = glob.glob(os.path.join(dir_path, "userdata", "log", "XtClient_FormulaOutput_%s.log" % date_str))
        fresh = False
        if fo:
            try:
                ref = dt.datetime.now() if live else cutoff
                fresh = (ref - dt.datetime.fromtimestamp(os.path.getmtime(fo[0]))).total_seconds() < 3 * 3600
            except OSError:
                fresh = False
        res["formula_output_fresh"] = fresh
        return res, 0
    return res, 2


def main():
    # 输出可能是中文状态串；GBK 控制台的编码由调用方（PowerShell 把 [Console]::OutputEncoding
    # 设为 UTF-8）决定，这里只兜底「遇到当前编码放不下的字符不要抛 UnicodeEncodeError 把整个
    # 判定吞掉」——探针崩了定时任务就只剩 rc，比读到乱码严重得多。
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description="QMT 客户端登录状态探针（只读）")
    ap.add_argument("--client", action="append", default=None,
                    help="客户端目录，可多次；默认主号 + 沙箱")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--verdict", action="store_true",
                    help="输出 shell 可解析的单行键值（LOGGED=0/1 RC=n EXIT=n），"
                         "给定时任务旁路调用，避免 PowerShell 受控制台编码影响解不了 JSON")
    ap.add_argument("--date", default=None, help="回放指定日期日志 YYYYMMDD")
    ap.add_argument("--as-of", default=None,
                    help="回放到该时刻 HHMMSS（只统计此刻之前的登录事件；历史复盘用，不探活 TCP/进程）")
    args = ap.parse_args()

    clients = args.client or DEFAULT_CLIENTS
    rc_all = 0
    results = []
    rcs = []
    for c in clients:
        r, rc = probe_client(c, date_str=args.date, as_of=args.as_of)
        results.append(r)
        rcs.append(rc)
        rc_all = rc_all if rc == 0 else rc
    if args.verdict:
        # 单客户端旁路调用（定时任务用）：只输出可正则的稳定键值，状态原文附在后面。
        # ★ STATE 必须是最后一个字段：qmt_nightly_retry.ps1 用 `STATE=(.+)$` 取到行尾，
        #   任何新增键都要插在 STATE 之前，否则会被吞进状态串（2026-11-10 加 STARTFAIL 时钉住）。
        r = results[-1]
        print("LOGGED=%d EXIT=%d NODE=%s TCP=%s STARTFAIL=%d STATE=%s" % (
            1 if r["logged_in"] else 0, rcs[-1], r["login_node"],
            "1" if r.get("tcp_node_ok") else "0",
            1 if r.get("start_parse_failed") else 0, r["state"]))
        return rc_all
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for r in results:
            print("[%s] %s pid=%s 节点=%s TCP=%s 状态=%s" % (
                "OK " if r["logged_in"] else "DOWN", r["client"], r["process_pid"],
                r["login_node"], r["tcp_node_ok"], r["state"]))
            if r["detail"]:
                print("      last: %s" % r["detail"])
            if r.get("start_parse_failed"):
                print("      [WARN] WMI 拿到 pid=%s 但启动时间解析失败：「重启前登录过滤」与"
                      "「跨日沿用」两道护栏已降级，本次判定只依据当日日志" % r["process_pid"])
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
