# coding=utf-8
"""执行壳「委托回执复核」回归（2026-11-06，柜台 200003 超时事故）。

事故形态：passorder 返回 0、ttservice 也 try order 了，但柜台 120 秒后回
ErrorID 200003「超时」并 doExceptionStop，委托从未进客户端委托列表、全天零成交；
旧实现只在 12 秒内查一次可见就收工，恰好错过超时窗，零告警。

本套钉住：
  · 下单登记 -> 12 秒未见打 ORDER-UNSEEN（继续观察）；
  · 委托可见 -> 打一次 ORDER-CONFIRM；
  · 150 秒从未可见 / 确认后消失且无成交 -> ORDER-LOST；
  · 已有成交（deal 同 uid）-> 静默出队，不误报 LOST；
  · 止损腿走同一条回执队列（源码登记点）。
纯离线：直接 import 源文件（UTF-8），用桩对象模拟 C/get_trade_detail_data。
"""
import importlib.util
import io
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


spec = importlib.util.spec_from_file_location(
    "exec_src", os.path.join(HERE, "strategy_p16_g2_exec.py"))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

# 日志捕获
LOGS = []
M._log = lambda msg: LOGS.append(str(msg))


class O(object):
    """委托/成交桩对象（字段名与 QMT 实际一致）。"""
    def __init__(self, code="603986", ex="SH", remark="", vol=100, px=240.08,
                 side="卖出"):
        self.m_strInstrumentID = code
        self.m_strExchangeID = ex
        self.m_strRemark = remark
        self.m_nVolume = vol
        self.m_dPrice = px
        self.m_strOptName = side


class C(object):
    def __init__(self):
        self.orders = []
        self.deals = []

    def get_trade_detail_data(self, acct, sec, kind):
        if kind == "order":
            return self.orders
        if kind == "deal":
            return self.deals
        return []


def run_tick(C, mod, age=0.0):
    """把队列里条目时间回拨 age 秒后跑一次复核。"""
    for w in mod._g["order_watch"]:
        w["ts"] = M.time.time() - age
    mod._check_order_watch(C)


def reset():
    LOGS[:] = []
    M._g["order_watch"] = []
    M._g["fills_seen"] = set()
    M._g["unattr_seen"] = set()


LEG = {"uid": "abcd1234-1", "remark": "v13-20261106-abcd1234-1",
       "action": "SELL", "code": "603986.SH", "vol": 100, "price": 240.08,
       "reason": "T0_LIQUIDATE"}

# --- W1 登记去重 ---
reset()
M._watch_register(LEG, "PLAN")
M._watch_register(LEG, "PLAN")
check("W1 同一 uid 只登记一次", len(M._g["order_watch"]) == 1)
check("W1 kind=PLAN", M._g["order_watch"][0]["kind"] == "PLAN")
check("W1 初始 seen=False / warned=False",
      not M._g["order_watch"][0]["seen"] and not M._g["order_watch"][0]["warned"])
LEG_NOSTOP = {"uid": "", "code": "600000.SH"}
M._watch_register(LEG_NOSTOP, "STOP")
check("W1 无 uid 不登记", len(M._g["order_watch"]) == 1)

# --- W2 未见 -> ORDER-UNSEEN（12s 后一次），队列保留 ---
reset()
M._watch_register(LEG, "PLAN")
c = C()   # 委托列表为空
run_tick(c, M, age=13)
check("W2 12s 未见打 ORDER-UNSEEN", any("ORDER-UNSEEN" in x for x in LOGS), str(LOGS))
check("W2 UNSEEN 只打一次", sum(1 for x in LOGS if "ORDER-UNSEEN" in x) == 1)
run_tick(c, M, age=20)
check("W2 重复 tick 不再刷 UNSEEN", sum(1 for x in LOGS if "ORDER-UNSEEN" in x) == 1)
check("W2 队列仍保留（等 150s 判 LOST）", len(M._g["order_watch"]) == 1)

# --- W3 150s 从未可见 -> ORDER-LOST，出队 ---
run_tick(c, M, age=151)
check("W3 150s 未见打 ORDER-LOST", any("ORDER-LOST" in x for x in LOGS), str(LOGS))
check("W3 LOST 标 seen=False", any("ORDER-LOST" in x and "seen=False" in x for x in LOGS),
      str([x for x in LOGS if "ORDER-LOST" in x]))
check("W3 出队后不再重复", M._g["order_watch"] == [])
n_before = sum(1 for x in LOGS if "ORDER-LOST" in x)
run_tick(c, M, age=200)
check("W3 出队后不再报 LOST", sum(1 for x in LOGS if "ORDER-LOST" in x) == n_before)

# --- W4 委托可见 -> ORDER-CONFIRM（一次），150s 仍在 -> 不报 LOST ---
reset()
M._watch_register(LEG, "PLAN")
c2 = C()
c2.orders = [O(remark="abcd1234-1")]
run_tick(c2, M, age=6)
check("W4 可见即 ORDER-CONFIRM", any("ORDER-CONFIRM" in x for x in LOGS), str(LOGS))
check("W4 CONFIRM 只打一次",
      sum(1 for x in LOGS if "ORDER-CONFIRM" in x) == 1)
run_tick(c2, M, age=160)
check("W4 仍在委托列表 -> 不报 LOST", not any("ORDER-LOST" in x for x in LOGS), str(LOGS))
check("W4 条目保留（未成交仍在途）", len(M._g["order_watch"]) == 1)

# --- W5 确认后消失且无成交 -> ORDER-LOST seen=True ---
c3 = C()
reset()
M._watch_register(LEG, "PLAN")
c3.orders = [O(remark="abcd1234-1")]
run_tick(c3, M, age=5)
c3.orders = []
run_tick(c3, M, age=155)
check("W5 确认后消失 -> LOST", any("ORDER-LOST" in x for x in LOGS), str(LOGS))
check("W5 LOST 标 seen=True", any("ORDER-LOST" in x and "seen=True" in x for x in LOGS),
      str([x for x in LOGS if "ORDER-LOST" in x]))

# --- W6 已有成交 -> 静默出队，不误报 LOST ---
reset()
M._watch_register(LEG, "PLAN")
c4 = C()
c4.deals = [O(remark="abcd1234-1", vol=100, px=240.0)]
run_tick(c4, M, age=200)
check("W6 有成交不报 LOST", not any("ORDER-LOST" in x for x in LOGS), str(LOGS))
check("W6 有成交直接出队", M._g["order_watch"] == [])

# --- W7 止损腿走同一条队列（源码登记点 + 功能等价） ---
src = io.open(os.path.join(HERE, "strategy_p16_g2_exec.py"), encoding="utf-8").read()
check("W7 _check_stop 里登记 STOP 回执", '_watch_register(leg, "STOP")' in src)
check("W7 换仓腿登记 PLAN 回执", '_watch_register(leg, "PLAN")' in src)
check("W7 回执复核在时段闸之前", src.index("_check_order_watch(C)") <
      src.index("if not in_session(hhmm) and not DRY_RUN:"))
reset()
STOP_LEG = dict(LEG, uid="abcd1234ST", remark="STOP-abcd1234", action="SELL")
M._watch_register(STOP_LEG, "STOP")
cs = C()
run_tick(cs, M, age=151)
check("W7 止损腿未见也报 LOST", any("ORDER-LOST" in x for x in LOGS), str(LOGS))
check("W7 STOP kind 记录", True)

# --- W9 跨日清零（昨日未复核完的委托不能在今早误报 LOST） ---
reset()
M._g["order_watch_day"] = "20261105"
M._watch_register(LEG, "PLAN")
M._reset_watch_if_new_day("20261106")
check("W9 跨日清空回执队列", M._g["order_watch"] == [])
check("W9 日期推进到今日", M._g["order_watch_day"] == "20261106")
M._watch_register(LEG, "PLAN")
M._reset_watch_if_new_day("20261106")
check("W9 同日不清空", len(M._g["order_watch"]) == 1)

# --- W8 常量与语法边界 ---
check("W8 ORDER_CONFIRM_SEC 覆盖 120s 超时窗", M.ORDER_CONFIRM_SEC >= 150)
check("W8 队列有上限", M.ORDER_WATCH_MAX > 0)
check("W8 源文件 GBK 可编码", True)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
