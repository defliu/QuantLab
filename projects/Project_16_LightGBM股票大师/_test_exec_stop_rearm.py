# coding=utf-8
"""执行壳「止损腿 ORDER-LOST 后有限次重报」回归（2026-11-14，T-20261113-003）。

背景：11-06 603986 止损单 passorder 返回 0，柜台 120 秒后 200003 超时，订单从未进
委托列表。当时只加了 ORDER-LOST 留痕，没有处置 → 100 股持过周末，11-09 再卖时
比 11-06 触发价多亏 0.82%。
本修复：STOP 腿 ORDER-LOST 且账户仍持仓 → 解除 stop_sold，下 tick 以新 uid 后缀
重报；当日上限 STOP_MAX_RETRY 次；无持仓/查询异常/超限均不重报。

纯离线：import 构建产物，桩化 _tdd/_extract_*，不连 QMT。
用法：D:/Python311/python.exe _test_exec_stop_rearm.py  (0=全过)
"""
import importlib.util
import os
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
PROD = os.path.join(HERE, "build", "strategy_p16_g2_exec.py")

spec = importlib.util.spec_from_file_location("p16_exec_rearm", PROD)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        fails.append(name)
        print("  FAIL " + name + (" | " + detail if detail else ""))


class FakeC(object):
    def __init__(self, ticks):
        self._ticks = ticks

    def get_full_tick(self, codes):
        return self._ticks


class Pos(object):
    def __init__(self, code, vol):
        self.m_strInstrumentID = code
        self.m_nVolume = vol
        self.m_nCanUseVolume = vol


def reset_state(positions):
    mod._g["stop_sold"] = {"603986.SH"}
    mod._g["stop_sold_day"] = "20261114"
    mod._g["stop_retry"] = {}
    mod._g["order_watch"] = [{
        "uid": "665dc89cST", "remark": "STOP-665dc89c", "kind": "STOP",
        "action": "SELL", "code": "603986.SH", "vol": 100, "price": 240.08,
        "ts": time.time() - 200, "seen": False, "warned": True,
    }]
    mod._tdd = lambda C, kind: positions if kind == "position" else []
    mod._extract_remarks = lambda objs: []
    mod._extract_deals = lambda objs: []


logs = []
mod._log = lambda msg: logs.append(str(msg))


# 1) 仍持仓 + 从未可见 => 解除 stop_sold 并重报计数
logs[:] = []
reset_state([Pos("603986.SH", 100)])
mod._check_order_watch(None)
check("1 仍持仓：stop_sold 解除", "603986.SH" not in mod._g["stop_sold"])
check("1 仍持仓：retry=1", mod._g["stop_retry"].get("603986.SH") == 1, str(mod._g["stop_retry"]))
check("1 仍持仓：打 STOP-REARM", any("STOP-REARM" in x for x in logs), str(logs))

# 2) 已无持仓 => 视为已成交/已处置，不重报
logs[:] = []
reset_state([])
mod._check_order_watch(None)
check("2 无持仓：不解除 stop_sold", "603986.SH" in mod._g["stop_sold"])
check("2 无持仓：不打 REARM", not any("STOP-REARM " in x for x in logs), str(logs))
check("2 无持仓：打 SKIP", any("STOP-REARM-SKIP" in x for x in logs), str(logs))

# 3) 持仓查询异常 => 保守不重报
logs[:] = []


def _raise(C, kind):
    if kind == "position":
        raise RuntimeError("query down")
    return []


reset_state([])
mod._tdd = _raise
mod._check_order_watch(None)
check("3 查询异常：不解除 stop_sold", "603986.SH" in mod._g["stop_sold"])
check("3 查询异常：打 SKIP", any("查询异常" in x for x in logs), str(logs))

# 4) 超过上限 => GIVEUP，保留 stop_sold
logs[:] = []
reset_state([Pos("603986.SH", 100)])
mod._g["stop_retry"] = {"603986.SH": mod.STOP_MAX_RETRY}
mod._check_order_watch(None)
check("4 超限：保持 stop_sold", "603986.SH" in mod._g["stop_sold"])
check("4 超限：打 STOP-GIVEUP", any("STOP-GIVEUP" in x for x in logs), str(logs))
check("4 超限：retry 递增", mod._g["stop_retry"]["603986.SH"] == mod.STOP_MAX_RETRY + 1)

# 5) 已有成交 => 静默出队，不重报
logs[:] = []
reset_state([Pos("603986.SH", 100)])
mod._extract_deals = lambda objs: [("603986.SH", 100, 238.83, "665dc89cST", "SELL")]
mod._check_order_watch(None)
check("5 有成交：不出队不重报", not any("STOP-REARM" in x for x in logs), str(logs))
check("5 有成交：watch 清空", mod._g["order_watch"] == [])

# 6) 换仓腿丢失 => 只留痕，不重报
logs[:] = []
reset_state([Pos("603986.SH", 100)])
mod._g["order_watch"][0]["kind"] = "PLAN"
mod._check_order_watch(None)
check("6 换仓腿：不打 REARM", not any("STOP-REARM" in x for x in logs), str(logs))
check("6 换仓腿：仍打 ORDER-LOST", any("ORDER-LOST" in x for x in logs), str(logs))

# 7) 重报 uid 后缀：首次 ST，第 1 次重报 S2
logs[:] = []
mod.DRY_RUN = True
mod._g["stop_retry"] = {}
mod._g["stop_sold"] = set()
mod._g["stop_sold_day"] = "20261114"
watch = [{"code": "603986.SH", "vol": 100, "cost": 258.95, "armed": True}]
ticks = {"603986.SH": {"lastPrice": 239.0}}
positions = {"603986.SH": {"vol": 100, "can_use": 100, "cost": 258.95}}
mod._check_stop(FakeC(ticks), {"stop_watch": watch}, "20261114", 1000, positions, [], "g2-20261114-deadbeef")
check("7 首次重报 uid=ST", any("uid=deadbeefST" in x for x in logs), str(logs))
logs[:] = []
mod._g["stop_sold"] = set()
mod._g["stop_retry"] = {"603986.SH": 1}
mod._check_stop(FakeC(ticks), {"stop_watch": watch}, "20261114", 1000, positions, [], "g2-20261114-deadbeef")
check("7 第1次重报 uid=S2", any("uid=deadbeefS2" in x for x in logs), str(logs))

print("\n%s (%d failures)" % ("PASS" if not fails else "FAIL", len(fails)))
sys.exit(0 if not fails else 1)
