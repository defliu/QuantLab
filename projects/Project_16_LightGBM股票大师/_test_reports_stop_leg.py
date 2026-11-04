# coding=utf-8
"""止损腿与换仓腿分流的回归（2026-11-04 立，T-20261104-004 A2）。

背景：BUILD_TAG=20261104-121808 起两个执行壳带 -7% 止损腿，委托/成交 remark 是
`<8位token>ST`（换仓腿是 `<token>-N`）。午间/盘后报告原先把**所有** `FILL` 并进换仓
fills，于是：
  · 同 code 恰好也在换仓计划里被 SELL ⇒ 止损成交量叠加，假 ✔；
  · 计划 0 腿时报告显示「成交 1 腿」，读报告的人以为计划漏了。
本套钉住：ST 标记的成交不进 fills、单独计数并在报告里呈现；换仓成交不受影响；
旧版 `FILL? ...ST（非本策略，不回写）` 仍计入 foreign_fills 且单列「需回填」。

纯离线：直接喂事件元组 / 造临时日志走真 `_scan_log`，不连 hub、不碰 QMT。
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


def load(mod_name, filename):
    spec = importlib.util.spec_from_file_location(mod_name, os.path.join(HERE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


MD = load("md_stop", "p16_midday_report.py")
CL = load("cl_stop", "p16_close_report.py")
HB = load("hb_stop", "check_bridge_heartbeat.py")

_mk = lambda k, r, t="2026-11-04 09:40:05": (k, r, t)

# --- S1 STOP_MARK_RE 只认 ST 后缀，不误伤换仓腿 ---
check("S1 uid=<token>ST 命中", bool(MD.STOP_MARK_RE.search(
    "ret=0 SELL 300223.SZ 100@102.610 uid=12d3356eST reason=STOP")))
check("S1 remark=<token>ST 命中", bool(MD.STOP_MARK_RE.search(
    "FILL 300223.SZ SELL 100@102.910 remark=12d3356eST")))
check("S1 换仓腿 <token>-N 不命中", not MD.STOP_MARK_RE.search(
    "FILL 603165.SH BUY 3400@11.790 remark=1609118d-2"))
check("S1 STOP-<token>（plan remark）不命中", not MD.STOP_MARK_RE.search(
    "remark=STOP-12d3356e"))
check("S1 大小写/位数不敏感的 token 也命中", bool(MD.STOP_MARK_RE.search(
    "remark=abcd1234ST")))

# --- S2 止损 FILL 不并入换仓 fills（核心）---
ev = [
    _mk("INIT", "BUILD_TAG=20261104-121808 account=67014907"),
    _mk("STOP", "HIT 300223.SZ 100@102.610 线105.862"),
    _mk("STOP-ORDER", "ret=0 prtype=11 px=102.30 SELL 300223.SZ 100@102.610 "
                      "uid=12d3356eST reason=STOP"),
    _mk("FILL", "300223.SZ SELL 100@102.910 remark=12d3356eST"),
    _mk("ORDER", "ret=0 prtype=11 px=11.81 BUY 603165.SH 3400@11.70 remark=1609118d-2"),
    _mk("FILL", "603165.SH BUY 3400@11.790 remark=1609118d-2"),
]
tag, orders, fills, counts, foreign = MD._summarize_events(ev)
check("S2 返回仍是 5 元组（不破坏现有解包）", isinstance(counts, dict) and len(ev) >= 1)
check("S2 换仓 ORDER 仍在 orders", len(orders) == 1 and orders[0][1] == "603165.SH")
check("S2 换仓 FILL 仍在 fills", len(fills) == 1 and fills[0][0] == "603165.SH")
check("S2 止损 FILL 不进 fills", all(f[0] != "300223.SZ" for f in fills))
check("S2 止损 FILL 单独计数 = 1", counts.get("_STOP_FILL", 0) == 1)
check("S2 STOP / STOP-ORDER 事件计数仍在 counts",
      counts.get("STOP", 0) == 1 and counts.get("STOP-ORDER", 0) == 1)
check("S2 foreign 不受止损 FILL 影响", foreign == 0)

# --- S3 旧版缺陷 FILL? ...ST：仍算 foreign，另单列需回填 ---
ev_old = [
    _mk("FILL?", "300223.SZ 100@102.910 remark=12d3356eST（非本策略，不回写）"),
    _mk("FILL?", "603165.SH 3400@11.790 remark=1609118d-2（非本策略，不回写）"),
]
_t, _o, _f, _c, _fg = MD._summarize_events(ev_old)
check("S3 两条 FILL? 都不进 fills", _f == [])
check("S3 foreign_fills 仍 = 2（既有口径不回退）", _fg == 2)
check("S3 仅 ST 那条计入 _STOP_FILL_FOREIGN", _c.get("_STOP_FILL_FOREIGN", 0) == 1)
check("S3 旧版场景 _STOP_FILL = 0", _c.get("_STOP_FILL", 0) == 0)

# --- S4 _fmt_stop 呈现止损段；无止损事件时不占行 ---
stop_txt = MD._fmt_stop(counts)
check("S4 止损段含 触线/委托/成交", "止损 触线1/委托1/成交1" in stop_txt, stop_txt)
old_txt = MD._fmt_stop(_c)
check("S4 旧版段（无本模型止损委托）不误报需回填",
      "回填" not in old_txt, old_txt)
# 本模型自己下过止损单 ⇒ 才提示回填（G2 当天形态）
g2_counts = {"STOP": 1, "STOP-ORDER": 1, "_STOP_FILL": 0, "_STOP_FILL_FOREIGN": 1}
check("S4 本模型止损委托 + 漏记 ⇒ 提示需回填",
      "未回写1" in MD._fmt_stop(g2_counts) and "回填" in MD._fmt_stop(g2_counts))
check("S4 无止损事件返回空串", MD._fmt_stop({"SKIP": 3}) == "")
exc_txt = MD._fmt_stop({"STOP-EXC": 2, "STOP-RETRY-NEXT-TICK": 1})
check("S4 异常/重试单独呈现", "异常2/重试1" in exc_txt, exc_txt)
check("S4 盘后复用午间的 _fmt_stop", CL.M._fmt_stop(counts) == stop_txt)

# --- S5 计划含同 code SELL 时，止损成交不得造成假 ✔ ---
#   构造：计划 SELL 300223.SZ 100 股，当日唯一成交是止损的 100 股 SELL。
#   分流后 filled 里应没有 ("SELL","300223.SZ")，该腿判 ✘（提示需人工核对计划来源），
#   而不是把止损卖出算作「计划已完成」。
plan = {"orders": [{"action": "SELL", "code": "300223.SZ", "vol": 100}]}
filled = {}
for code, vol, px, side in fills:
    filled[(side, code)] = filled.get((side, code), 0) + vol
fv = filled.get(("SELL", "300223.SZ"), 0)
check("S5 止损成交不计入计划腿成交量", fv == 0, str(filled))
check("S5 同 code SELL 计划腿不判 ✔", not (fv >= 100 and 100 > 0))
check("S5 换仓 BUY 成交仍在对齐表里", filled.get(("BUY", "603165.SH"), 0) == 3400)

# --- S6 走真 _scan_log：混合日志（G2 首行带 reqid + 续行）仍能分流 ---
tmpd = tempfile.mkdtemp()
logdir = os.path.join(tmpd, "userdata", "log")
os.makedirs(logdir)
PFX = ("2026-11-04 09:40:05,670 [INFO] [0x1] reqid = "
       "0D:\\国金QMT交易端模拟\\python\\STRATEGY_P16_G2_EXEC.py_0003007, output = ")
raw = (
    PFX + "[P16SIG][EXEC] INIT BUILD_TAG=20261104-121808 account=67014907\n"
    + PFX + "[P16SIG][EXEC] STOP-ORDER ret=0 prtype=11 px=102.30 "
            "SELL 300223.SZ 100@102.610 uid=12d3356eST reason=STOP\n"
    "[P16SIG][EXEC] FILL 300223.SZ SELL 100@102.910 remark=12d3356eST\n"   # 续行
    + PFX + "[P16SIG][EXEC] ORDER ret=0 prtype=11 px=11.81 "
            "BUY 603165.SH 3400@11.70 remark=1609118d-2\n"
    "[P16SIG][EXEC] FILL 603165.SH BUY 3400@11.790 remark=1609118d-2\n"      # 续行
)
date = MD.D
with open(os.path.join(logdir, "XtClient_FormulaOutput_%s.log" % date), "w",
          encoding="utf-8") as f:
    f.write(raw)
e = MD._scan_log(tmpd, "STRATEGY_P16_G2_EXEC")
_t2, _o2, _f2, _c2, _fg2 = MD._summarize_events(e)
check("S6 _scan_log 吃到续行的 FILL（旧 P0 坑）", len(_f2) == 1, str(_f2))
check("S6 续行里的止损 FILL 被分流", _c2.get("_STOP_FILL", 0) == 1, str(_c2))
check("S6 止损成交不进 fills", all(x[0] != "300223.SZ" for x in _f2))
check("S6 换仓 BUY 成交保留", _f2 and _f2[0][0] == "603165.SH")

# --- S7 心跳：STOP-EXC 告警、STOP-RETRY 不告警 ---
orig_hub = HB._hub_health
orig_clock = HB._hhmm
HB._hub_health = lambda port, timeout=3.0: {"ok": True, "routes": {"g2": (True, "", "p")}}
try:
    HB._hhmm = lambda: "1010"     # 避开 0950-1000 的 PLAN 闸
    def _shell_log(extra):
        d = tempfile.mkdtemp()
        ld = os.path.join(d, "userdata", "log")
        pd = os.path.join(d, "plans")
        os.makedirs(ld)
        os.makedirs(pd)
        # 造当天计划文件，避免 10:10 触发「计划未生成」告警干扰 STOP 分支断言
        with open(os.path.join(pd, "x_%s.json" % HB._today()), "w",
                  encoding="utf-8") as f:
            f.write('{"orders": []}')
        lines = [PFX + "[P16SIG][EXEC] INIT BUILD_TAG=20261104-121808",
                 PFX + "[P16SIG][EXEC] PLAN legs=0"] + extra
        with open(os.path.join(ld, "XtClient_FormulaOutput_%s.log" % HB._today()), "w",
                  encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return d

    d_exc = _shell_log([PFX + "[P16SIG][EXEC] STOP-EXC ValueError: bad tick"])
    lvl, msg = HB.check_shell("G2-main", d_exc, "STRATEGY_P16_G2_EXEC", "g2",
                              os.path.join(d_exc, "plans"), "x_%s.json",
                              HB._hub_health(58610))
    check("S7 STOP-EXC 判 ALERT", lvl == "ALERT", msg)
    check("S7 告警文案说明「该轮未评估止损」", "未评估止损" in msg, msg)

    d_retry = _shell_log([PFX + "[P16SIG][EXEC] STOP-RETRY-NEXT-TICK 300223.SZ ret=-1"])
    lvl2, msg2 = HB.check_shell("G2-main", d_retry, "STRATEGY_P16_G2_EXEC", "g2",
                                os.path.join(d_retry, "plans"), "x_%s.json",
                                HB._hub_health(58610))
    check("S7 STOP-RETRY 设计内重试不报 ALERT", lvl2 != "ALERT", msg2)
    check("S7 STOP-RETRY 不出现「未评估止损」", "未评估止损" not in msg2, msg2)
finally:
    HB._hub_health = orig_hub
    HB._hhmm = orig_clock

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
