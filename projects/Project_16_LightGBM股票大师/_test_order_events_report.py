# coding=utf-8
"""报告/心跳「委托回执」口径回归（2026-11-06，柜台 200003 超时事故）。

钉住：
  · 报告不再把 ORDER 行写成「下单 N 腿」，改为「委托提交 / 确认 / 丢失」；
  · ORDER-LOST / 始终未见回报 => 进【需关注】P0；
  · 心跳巡检能从客户端主日志识别 `on_order error ... 200003`；
  · 成交（FILL）与止损口径不被本次改动破坏。
纯离线：临时目录 + 事件元组，不连 hub、不碰 QMT。
"""
import importlib.util
import os
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


M = load("md_oe", "p16_midday_report.py")
CL = load("cl_oe", "p16_close_report.py")
HB = load("hb_oe", "check_bridge_heartbeat.py")

_mk = lambda k, r, t="2026-11-06 09:46:06": (k, r, t)

# --- R1 事件汇总：ORDER / CONFIRM / LOST / UNSEEN 都被计数 ---
ev = [
    _mk("ORDER", "ret=0 prtype=11 px=11.73 SELL 603165.SH 3400@11.77 remark=v13-x-1"),
    _mk("ORDER-CONFIRM", "SELL 603165.SH 100@11.73 uid=v13-x-1 age=0s"),
    _mk("ORDER-UNSEEN", "SELL 603558.SH uid=v13-x-2 age=12s"),
    _mk("ORDER-LOST", "SELL 603558.SH 2300@11.50 uid=v13-x-2 age=150s seen=False"),
    _mk("FILL", "603165.SH SELL 3400@11.790 remark=v13-x-1"),
]
tag, orders, fills, counts, foreign = M._summarize_events(ev)
check("R1 ORDER 计入提交", len(orders) == 1)
check("R1 CONFIRM 计数", counts.get("ORDER-CONFIRM", 0) == 1)
check("R1 UNSEEN 计数", counts.get("ORDER-UNSEEN", 0) == 1)
check("R1 LOST 计数", counts.get("ORDER-LOST", 0) == 1)
check("R1 FILL 仍正常", len(fills) == 1 and fills[0][0] == "603165.SH")

# --- R2 _fmt_orders 文案 ---
s = M._fmt_orders(counts, len(orders))
check("R2 文案为「委托提交 N 笔」", "委托提交 1 笔" in s, s)
check("R2 含确认数", "确认 1" in s, s)
check("R2 含丢失数", "丢失 1" in s, s)
s2 = M._fmt_orders({"ORDER-UNSEEN": 2}, 2)
check("R2 只有 UNSEEN 时显示「未见回报」", "未见回报 2" in s2, s2)
check("R2 无异常时只显示提交/确认", "丢失" not in M._fmt_orders({"ORDER-CONFIRM": 2}, 2))

# --- R3 P0 判定 ---
p = M._order_problems("V13 主号", {"ORDER-CONFIRM": 1, "ORDER-LOST": 2}, False)
check("R3 有 LOST => P0 文案", len(p) == 1 and "委托未受理/超时消失 2 笔" in p[0], str(p))
p2 = M._order_problems("G2 主号", {"ORDER-UNSEEN": 1}, False)
check("R3 只有 UNSEEN => 提示疑似模拟模式",
      len(p2) == 1 and "未见回报 1 笔" in p2[0], str(p2))
check("R3 已确认的 UNSEEN 不重复报",
      M._order_problems("X", {"ORDER-UNSEEN": 1, "ORDER-CONFIRM": 1}, False) == [])
check("R3 DRY 不报", M._order_problems("X", {"ORDER-LOST": 1}, True) == [])

# --- R4 盘后报告复用同一口径 ---
src = open(os.path.join(HERE, "p16_close_report.py"), encoding="utf-8").read()
check("R4 盘后改用 M._fmt_orders", "M._fmt_orders(counts" in src)
check("R4 盘后接入 M._order_problems", "M._order_problems(name" in src)
check("R4 盘后不再写「下单 N 腿」", "下单 %d 腿" not in src)
msrc = open(os.path.join(HERE, "p16_midday_report.py"), encoding="utf-8").read()
check("R4 午间不再写「下单 N 腿」", "下单 %d 腿" not in msrc)

# --- R5 心跳：200003 识别 ---
d = tempfile.mkdtemp()
ld = os.path.join(d, "userdata", "log")
os.makedirs(ld)
D = HB._today()
log = os.path.join(ld, "XtClient_%s.log" % D)
with open(log, "w", encoding="utf-8") as f:
    f.write("2026-11-06 09:40:05,797 [INFO] passorder ...\n")
    f.write("2026-11-06 09:42:05,815 [WARN] [on_order error]: { ..., ErrorID: 200003, "
            "ErrorMsg: \"超时超时，请联系券商核对持仓，委托和成交数据\" }\n")
    f.write("2026-11-06 09:42:05,815 [INFO] [ttservice::BaseTask::doExceptionStop] exception, 3->10\n")
    f.write("2026-11-06 09:48:06,046 [WARN] [on_order error]: { ..., ErrorID: 200003, ErrorMsg: \"超时\" }\n")
    # 干扰：登录侧的 200003 不应被计入（不以 on_order error 开头）
    f.write("2026-11-06 20:56:15,840 [ERROR] onSecurityCodeEnabled 获取验证码权限失败 "
            "ErrorID: 200003\n")
check("R5 只数 on_order error 的 200003（=2）", HB._order_timeouts(d, D) == 2,
      str(HB._order_timeouts(d, D)))
check("R5 结果有缓存（同 key 复用）", (os.path.normcase(os.path.abspath(d)), D)
      in HB._ORDER_TIMEOUT_CACHE)
d2 = tempfile.mkdtemp()
os.makedirs(os.path.join(d2, "userdata", "log"))
check("R5 无日志返回 0 不误报", HB._order_timeouts(d2, D) == 0)

# --- R6 心跳 check_shell 把超时列 ALERT ---
orig_to = HB._order_timeouts
orig_hub = HB._hub_health
orig_clock = HB._hhmm
orig_read = HB._read_log
HB._order_timeouts = lambda client_dir, date: 3
HB._hub_health = lambda port, timeout=3.0: {"ok": True, "routes": {"g2": (True, "", "p")}}
HB._hhmm = lambda: "1010"
HB._read_log = lambda client_dir, date: (
    "[P16SIG][EXEC] INIT BUILD_TAG=20261106-160000\n"
    "[P16SIG][EXEC] PLAN ok\n", "x")
try:
    # 计划文件存在，避免「计划未生成」干扰
    pd = tempfile.mkdtemp()
    open(os.path.join(pd, "x_%s.json" % HB._today()), "w").write("{}")
    lvl, msg = HB.check_shell("G2-main", d, "STRATEGY_P16_G2_EXEC", "g2",
                              pd, "x_%s.json", HB._hub_health(58610))
    check("R6 超时 -> ALERT", lvl == "ALERT", msg)
    check("R6 文案含「委托回报超时 3 笔」", "委托回报超时 3 笔" in msg, msg)
    check("R6 文案提示核对委托与持仓", "核对客户端委托与持仓" in msg, msg)
finally:
    HB._order_timeouts = orig_to
    HB._hub_health = orig_hub
    HB._hhmm = orig_clock
    HB._read_log = orig_read

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
