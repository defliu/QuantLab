# coding=utf-8
"""执行壳离线回归：直接 import 构建产物（GBK），只测纯逻辑，不需要 QMT。

覆盖：时段闸边界、卖腿按可卖量夹取、无信号/空订单/非交易时段/账号日期 schema 不符、
已执行去重、重复腿与非法股数整单放弃、买腿总额上限、position/order 字段兜底、
以及「vendor 是否真的注入了」。
"""
import importlib.util
import ast
import io
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
P16_DIR = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
PROD = os.path.join(P16_DIR, "build", "strategy_p16_g2_exec.py")

spec = importlib.util.spec_from_file_location("p16_exec_prod", PROD)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


def env(orders=None, **kw):
    e = {
        "schema": "p16.signal.v1",
        "signal_id": "g2-20261029-abcdef12",
        "trade_date": "20261029",
        "account_id": "67014907",
        "orders": orders if orders is not None else [
            {"action": "SELL", "code": "600000.SH", "vol": 300, "price": 9.78},
            {"action": "BUY", "code": "000001.SZ", "vol": 200, "price": 11.49},
        ],
    }
    e.update(kw)
    return e


TODAY = "20261029"
POS = {"600000.SH": {"vol": 500, "can_use": 300}, "000001.SZ": {"vol": 0, "can_use": 0}}

# --- 0) 产物基本形状 ---
check("P0 产物可 import（GBK + coding 声明）", mod is not None)
check("P0 vendor 已注入 fetch", callable(getattr(mod, "fetch", None)))
check("P0 vendor 已注入 already_applied", callable(getattr(mod, "already_applied", None)))
# 产物可能被 builder --live 覆盖成 False；「默认必须 True」这条应该钉在**源码**上
_src = io.open(os.path.join(P16_DIR, "strategy_p16_g2_exec.py"), encoding="utf-8").read()
check("P0 源码 DRY_RUN 默认为 True（--live 才覆盖）", "DRY_RUN = True" in _src)
check("P0 产物 dry_run 取值只可能是 True/False", mod.DRY_RUN in (True, False))
check("P0 BUILD_TAG 已替换成时间戳", mod.BUILD_TAG != "00000000-000000")
check("P0 ACCOUNT_ID 与资金池一致", mod.ACCOUNT_ID == "67014907")

# --- 1) 时段闸边界 ---
check("T1 09:29 不在时段", not mod.in_session(929))
check("T1 09:30 在时段", mod.in_session(930))
check("T1 11:30 在时段", mod.in_session(1130))
check("T1 11:31 不在时段（午休）", not mod.in_session(1131))
check("T1 13:00 在时段", mod.in_session(1300))
check("T1 14:57 在时段", mod.in_session(1457))
check("T1 14:58 不在时段", not mod.in_session(1458))
check("T1 15:00 收盘后不下单", not mod.in_session(1500))

# --- 1b) 执行窗口 09:50–09:58（与回测口径一致）---
check("T1b 09:49 不在窗口", not mod.in_exec_window(949))
check("T1b 09:50 在窗口", mod.in_exec_window(950))
check("T1b 09:52 在窗口", mod.in_exec_window(952))
check("T1b 09:58 在窗口（截止）", mod.in_exec_window(958))
check("T1b 09:59 已过窗口", not mod.in_exec_window(959))
check("T1b 14:00 在交易时段但不在窗口", mod.in_session(1400) and not mod.in_exec_window(1400))

# --- 2) 正常路径 ---
legs, info = mod.plan_legs(env(), TODAY, 952, POS, set(), True)
check("T2 正常信号出 2 条腿", len(legs) == 2 and info.startswith("ok"))
check("T2 remark 带 signal_id 与腿号",
      legs[0]["remark"] == "g2-20261029-abcdef12-1"
      and legs[1]["remark"] == "g2-20261029-abcdef12-2")
check("T2 卖腿按可卖量夹取（500→300）", legs[0]["vol"] == 300)
check("T2 买腿原样", legs[1]["action"] == "BUY" and legs[1]["vol"] == 200)

# --- 3) 夹取后为 0 的卖腿跳过（不报致命）---
legs, info = mod.plan_legs(env([{"action": "SELL", "code": "600000.SH", "vol": 300, "price": 9.78}]),
                          TODAY, 952, {"600000.SH": {"vol": 500, "can_use": 0}}, set(), True)
check("T3 无可卖量的卖腿被跳过且不致命", legs == [] and "无可执行腿" in info)

# --- 4) 拒绝路径 ---
cases = [
    ("空信号", None, 952, set(), "无信号"),
    ("schema 不符", env(schema="v0"), 952, set(), "schema"),
    ("日期不符", env(trade_date="20261028"), 952, set(), "日期不符"),
    ("账号不符", env(account_id="70180771"), 952, set(), "账号不符"),
    ("非执行窗口 12:00", env(), 1200, set(), "非执行窗口"),
    ("非执行窗口 10:30（同口径外时刻）", env(), 1030, set(), "非执行窗口"),
    ("已执行", env(), 1000, {"g2-20261029-abcdef12"}, "已执行"),
    ("空订单", env(orders=[]), 952, set(), "订单为空"),
]
for name, e, hm, applied, token in cases:
    legs, info = mod.plan_legs(e, TODAY, hm, POS, applied, True)
    check("T4 %s 被拒" % name, legs == [] and token in info)

# --- 5) 非法腿整单放弃 ---
bad_orders = [
    {"action": "BUY", "code": "000001.SZ", "vol": 150, "price": 11.49},   # 非整百
    {"action": "HOLD", "code": "600000.SH", "vol": 100, "price": 9.78},   # 动作非法
]
legs, info = mod.plan_legs(env(bad_orders), TODAY, 952, POS, set(), True)
check("T5 非法股数/动作 -> 整单放弃", legs == [] and "非法" in info)

dup = [
    {"action": "SELL", "code": "600000.SH", "vol": 100, "price": 9.78},
    {"action": "SELL", "code": "600000.SH", "vol": 100, "price": 9.78},
]
legs, info = mod.plan_legs(env(dup), TODAY, 952, POS, set(), True)
check("T5 重复腿 -> 整单放弃", legs == [] and "重复" in info)

# --- 6) 买腿总额上限 ---
big = [{"action": "BUY", "code": "000001.SZ", "vol": 20000, "price": 11.49}]
legs, info = mod.plan_legs(env(big), TODAY, 952, POS, set(), True)
check("T6 买腿超资金池 -> 拒", legs == [] and "超限" in info)

# --- 7) 字段兜底 ---
class P(object):
    def __init__(self, ins, ex, vol, can):
        self.m_strInstrumentID = ins
        self.m_strExchangeID = ex
        self.m_nVolume = vol
        self.m_nCanUseVolume = can


class O(object):
    def __init__(self, remark):
        self.m_strRemark = remark


pos = mod._extract_positions([P("600000", "SH", 500, 300), P("000001", "SZ", 0, 0)])
check("T7 position 对象解析", pos["600000.SH"]["can_use"] == 300 and pos["000001.SZ"]["vol"] == 0)
remarks = mod._extract_remarks([O("g2-20261029-abcdef12-1"), O("")])
check("T7 order remark 解析", remarks == ["g2-20261029-abcdef12-1"])

# --- 8) 去重函数（vendor）---
check("T8 remark 命中即视为已执行",
      mod.already_applied("g2-20261029-abcdef12", ["g2-20261029-abcdef12-2"]))
check("T8 无命中则未执行", not mod.already_applied("g2-xxx", ["other"]))

# --- T9 QMT 时间解析必须抗脏值（2026-10-29 实测 'product_...' 抛 ValueError）---
class _FakeC(object):
    def __init__(self, v):
        self.v = v

    def get_current_time(self):
        return self.v


import datetime as _dt
d9, hm9, _ = mod._qmt_now(_FakeC("20261029100845"))
check("T9 纯数字串 20261029100845 解析正确", d9 == "20261029" and hm9 == 1008)
d9, hm9, _ = mod._qmt_now(_FakeC(_dt.datetime(2026, 10, 29, 9, 52)))
check("T9 datetime 解析正确", d9 == "20261029" and hm9 == 952)
import time as _time
d9, hm9, _ = mod._qmt_now(_FakeC(_time.struct_time((2026, 10, 29, 9, 52, 0, 3, 302, 0))))
check("T9 struct_time（QMT 真实返回类型）解析正确", d9 == "20261029" and hm9 == 952)
d9, hm9, _ = mod._qmt_now(_FakeC("product_abc_xyz"))
check("T9 脏值不抛异常且退回本机时间", len(d9) == 8 and d9.isdigit() and hm9 >= 0)
d9, hm9, _ = mod._qmt_now(_FakeC(None))
check("T9 None 不抛异常", len(d9) == 8 and d9.isdigit())

# --- T10 成交归属：同账号多策略绝不能串账（2026-10-30 修）---
# G2 与 V1.3 共用 67014907，deal 接口返回整个账号的成交；只有 remark 能区分归属。
class D(object):
    def __init__(self, code, vol, px, remark, opt="证券买入"):
        self.m_strInstrumentID = code.split(".")[0]
        self.m_strExchangeID = code.split(".")[1]
        self.m_nVolume = vol
        self.m_dPrice = px
        self.m_strRemark = remark
        self.m_strOptName = opt


class _DealC(object):
    def __init__(self, deals):
        self.deals = deals

    def get_current_time(self):
        return "20261029100845"

    def get_trade_detail_data(self, acct, kind1, kind2):
        return self.deals if kind2 == "deal" else []


def _reset_fills():
    mod._g["fills_seen"] = set()
    mod._g["unattr_seen"] = set()
    mod._g["pending_reports"] = []
    mod._g["fill_no_remark_warned"] = False
    mod._g["legs_side"] = {}


reported = []
mod._report_fills_orig = getattr(mod, "_report_fills", None)
logs = []
mod._log_orig = getattr(mod, "_log", None)


def _spy(fills):
    reported.append(list(fills))


def _log_spy(msg):
    logs.append(str(msg))


mod._report_fills = _spy
mod._log = _log_spy

# 10a 本策略的成交必须上报，且方向取成交对象自带的操作名
_reset_fills()
mod._log_new_fills(_DealC([D("600000.SH", 300, 9.78, "g2-20261029-abcdef12-1")]), "g2-20261029-abcdef12")
check("T10a 本策略成交上报 1 笔", len(reported) == 1 and len(reported[0]) == 1)
check("T10a 方向取自 m_strOptName", reported[0][0]["side"] == "BUY")

# 10b 别的策略（V1.3）的成交绝不能被 G2 上报 —— 串账核心用例
reported[:] = []
_reset_fills()
mod._log_new_fills(
    _DealC([D("000906.SZ", 5200, 5.2, "v13-20261030-4ba709aa-1")]), "g2-20261030-23af1b58")
check("T10b 他人成交不上报（串账防线）", reported == [])
check("T10b 他人成交只打 FILL? 留痕", any("FILL?" in x for x in logs))

# 10c 同一批里既有本策略又有他人的，只上报本策略那条
reported[:] = []
_reset_fills()
mod._log_new_fills(_DealC([
    D("600000.SH", 300, 9.78, "g2-20261030-23af1b58-1"),
    D("000906.SZ", 5200, 5.2, "v13-20261030-4ba709aa-1"),
]), "g2-20261030-23af1b58")
check("T10c 混合批次只上报本策略 1 笔", len(reported) == 1 and len(reported[0]) == 1)
check("T10c 上报的是本策略标的", reported[0][0]["code"] == "600000.SH")

# 10d 全无 remark ⇒ 无法归属，一律不上报（宁可漏记不串账）
reported[:] = []
_reset_fills()
mod._log_new_fills(_DealC([D("600000.SH", 300, 9.78, "")]), "g2-20261030-23af1b58")
check("T10d 无 remark 不上报", reported == [])

# 10e 本轮无 sid（如重启后 last_sid 为空）⇒ 只留痕不上报
reported[:] = []
_reset_fills()
mod._log_new_fills(_DealC([D("600000.SH", 300, 9.78, "g2-20261030-23af1b58-1")]), None)
check("T10e 无 sid 不上报", reported == [])

# 10f 同一笔重复扫到只上报一次
reported[:] = []
_reset_fills()
d = D("600000.SH", 300, 9.78, "g2-20261030-23af1b58-1")
mod._log_new_fills(_DealC([d]), "g2-20261030-23af1b58")
mod._log_new_fills(_DealC([d]), "g2-20261030-23af1b58")
check("T10f 重复扫描只上报一次", len(reported) == 1)

if mod._report_fills_orig:
    mod._report_fills = mod._report_fills_orig
if mod._log_orig:
    mod._log = mod._log_orig

# ============================================================
# T15 持仓自报（2026-11-02 立）
# 背景：xtquant 在 QMT 2.1.33 已死（userdata_mini 不存在、rc=-1），外部 reconcile /
# sync_deals / 持仓对账全部失败 ⇒ 盘后报告只能写「以客户端为准」。执行壳跑在内置 Python 里，
# get_trade_detail_data(acct,'stock','position') 可用 ⇒ 每轮打 POS 明细，外部 grep 日志即可
# 还原账户真实持仓。本组测试钉住「打印格式」与「绝不冒泡」两条。
# ============================================================


class _Pos(object):
    """QMT position 对象的最小桩（字段名照真实 m_* 命名）。"""

    def __init__(self, ins, ex, vol, can, cost):
        self.m_strInstrumentID = ins
        self.m_strExchangeID = ex
        self.m_nVolume = vol
        self.m_nCanUseVolume = can
        self.m_dOpenPrice = cost


class _PosC(object):
    def __init__(self, positions):
        self.positions = positions

    def get_trade_detail_data(self, acct, kind1, kind2):
        return self.positions if kind2 == "position" else []


logs[:] = []
mod._log = _log_spy

# 15a 有持仓：一票一行，含 vol/can/cost
mod._dump_positions(_PosC([_Pos("603529", "SH", 800, 700, 19.2662),
                           _Pos("300223", "SZ", 100, 100, 113.83)]))
lines = [x for x in logs if x.startswith("POS ")]
check("T15a 两只票打两行", len(lines) == 2, "got %d: %s" % (len(lines), lines))
check("T15a 代码带交易所后缀", any("603529.SH" in x for x in lines), str(lines))
check("T15a vol/can/cost 齐全",
      any("603529.SH vol=800 can=700 cost=19.2662" in x for x in lines), str(lines))
check("T15a 成本价保留 4 位", any("cost=113.8300" in x for x in lines), str(lines))

# 15b 零持仓：打 n=0 一行（不能什么都不打，否则「没有输出」=「查不到」无法区分）
logs[:] = []
mod._dump_positions(_PosC([]))
check("T15b 零持仓打 n=0", any(x.strip() == "POS n=0 -" for x in logs), str(logs))

# 15c 查询抛异常：必须 POS-ERR 留痕且不冒泡（绝不把异常抛回 QMT 引擎）
logs[:] = []


class _BoomC(object):
    def get_trade_detail_data(self, acct, kind1, kind2):
        raise RuntimeError("qmt boom")


try:
    r = mod._dump_positions(_BoomC())
    ok = True
except Exception:
    ok = False
    r = None
check("T15c 查询异常不冒泡", ok)
check("T15c 异常留痕 POS-ERR", any("POS-ERR" in x for x in logs), str(logs))
check("T15c 异常返回 None（调用方可跳过）", r is None)

# 15d init 时 tag=INIT，便于在日志里定位「启动时快照」
logs[:] = []
mod._dump_positions(_PosC([_Pos("603529", "SH", 800, 800, 19.2662)]), "INIT")
check("T15d INIT 快照带标记", any(x.startswith("POS INIT 603529.SH") for x in logs), str(logs))

# 15e 持仓指纹：vol 变化必须导致指纹变化（否则「变化即自报」失效）
sig1 = mod._pos_sig({"603529.SH": {"vol": 800, "can_use": 800, "cost": 19.2}})
sig2 = mod._pos_sig({"603529.SH": {"vol": 700, "can_use": 700, "cost": 19.2}})
sig3 = mod._pos_sig({"603529.SH": {"vol": 800, "can_use": 800, "cost": 19.2}})
check("T15e 同持仓指纹稳定", sig1 == sig3, "%s vs %s" % (sig1, sig3))
check("T15e vol 变化指纹变化", sig1 != sig2, "%s vs %s" % (sig1, sig2))
check("T15e 空仓指纹为空串", mod._pos_sig({}) == "")

mod._log = mod._log_orig

# ============================================================
# T16 remark 归属修复（2026-11-02）
# 实证：passorder 第 8 参 strategyName **不落到** 委托/成交的 m_strRemark
#   （11-02 主号客户端日志 `[order][REQ] ... remark:  ` 为空；全历史 FILL 行零条带
#    我方 remark）⇒ 旧实现永远判「非本策略」，账本从来没被自动回写过（10-30 那 3 条
#    是人工 exec:g2-20261030-23af1b58 补的）。
# 修法：remark 同时放第 10 参 userOrderId，但压成短 uid（8 位哈希+腿号，10 字符）；
#   归属/去重/委托回查三处都要接受「完整 sid」与「短 uid」两种形态。
# ============================================================
SID = "g2-20261102-bfa7dfda"
TOK = "bfa7dfda"

# 前面的收尾块已把 _report_fills 还原成真实实现，这里重新装 spy（T16 要断言「上报了什么」）
mod._report_fills = _spy
mod._log = _log_spy
reported[:] = []
logs[:] = []

check("T16a _short_token 取最后一段哈希", mod._short_token(SID) == TOK, mod._short_token(SID))
check("T16b leg.uid = 短哈希-腿号（10 字符）",
      mod._short_token(SID) + "-1" == "bfa7dfda-1")

# 16c 成交 remark 只有短 uid 时，也必须归到本策略并回写
reported[:] = []
_reset_fills()
mod._log_new_fills(_DealC([D("603986.SH", 100, 258.95, TOK + "-1")]), SID)
check("T16c 短 uid 形态能归属本策略（旧实现会漏记）",
      len(reported) == 1 and reported[0][0]["code"] == "603986.SH", str(reported))

# 16d 完整 sid 形态仍然认（向后兼容）
reported[:] = []
_reset_fills()
mod._log_new_fills(_DealC([D("603986.SH", 100, 258.95, SID + "-1")]), SID)
check("T16d 完整 sid 形态仍可归属", len(reported) == 1, str(reported))

# 16e 别的策略的短哈希不能误认
reported[:] = []
_reset_fills()
mod._log_new_fills(_DealC([D("000906.SZ", 5200, 5.2, "deadbeef-1")]), SID)
check("T16e 他人短哈希不归属（串账防线仍有效）", reported == [], str(reported))

# 16f 跨重启去重：委托 remark 里只有短 uid 也要判「已执行」
check("T16f already_applied 认短 uid",
      mod.already_applied(TOK, ["exec:" + TOK + "-1"]))
check("T16f already_applied 认完整 sid",
      mod.already_applied(SID, ["x-" + SID + "-1"]))
check("T16f 无 sid 时恒 False", mod.already_applied("", ["anything"]) is False)

mod._log = mod._log_orig

# ============================================================
# T17 常备止损腿（2026-11-04 立，T-20261103-002）
# 信封 stop_watch（外部算好归属/成本/armed，hub 只透传）→ 壳侧 tick 评估触线卖出。
# 口径 = 回测 day-2 armed + 桥 _check_risk（T+1 卫生、ret==0 才记、失败下轮重试）。
# uid=<token>ST（10 字符）：含完整 token 供 /report 归属，ST 后缀避开换仓腿
# 「<token>-N」形态（防触发止损的当天换仓腿被误判「已执行」）。
# ============================================================
SID2 = "g2-20261104-1a2b3c4d"
TOK2 = "1a2b3c4d"

WATCH = [
    {"code": "600000.SH", "vol": 300, "cost": 10.0, "buy_date": "20261028",
     "held_days": 5, "armed": True},
    {"code": "000001.SZ", "vol": 200, "cost": 11.49, "buy_date": "20261103",
     "held_days": 1, "armed": False},
]
TICKS_HIT = {"600000.SH": {"lastPrice": 9.20}}      # 9.20 <= 10*0.93=9.30 触线
POSD2 = {"600000.SH": {"vol": 300, "can_use": 300, "cost": 10.0},
         "000001.SZ": {"vol": 0, "can_use": 0}}

check("T17 STOP_LOSS_PCT 固定 0.07（P16 例外口径，严于全局 8%）", mod.STOP_LOSS_PCT == 0.07)

# --- 17a 触线出 SELL 腿 ---
legs, notes = mod.stop_plan(WATCH, TICKS_HIT, POSD2, set(), SID2)
check("T17a 触线出 1 条 SELL 腿", len(legs) == 1 and legs[0]["action"] == "SELL")
check("T17a 数量 = min(信封,可卖) 整百", legs[0]["vol"] == 300)
check("T17a uid = <token>ST 恰 10 字符",
      legs[0]["uid"] == TOK2 + "ST" and len(legs[0]["uid"]) == 10)
check("T17a remark = STOP-<token> 且不含完整 sid",
      legs[0]["remark"] == "STOP-" + TOK2 and SID2 not in legs[0]["remark"])
check("T17a reason 含 -7%", "-7%" in legs[0]["reason"])
check("T17a notes 带 HIT 留痕", any(n.startswith("HIT 600000.SH") for n in notes))

# --- 17b 未触线不动 ---
legs, _ = mod.stop_plan(WATCH, {"600000.SH": {"lastPrice": 9.40}}, POSD2, set(), SID2)
check("T17b 未触线不出腿", legs == [])

# --- 17c day-1（armed=False）不触发（回测 day-2 起判） ---
legs, _ = mod.stop_plan([WATCH[1]], {"000001.SZ": {"lastPrice": 5.0}},
                        {"000001.SZ": {"vol": 200, "can_use": 200}}, set(), SID2)
check("T17c armed=False 不触发", legs == [])

# --- 17d T+1 可卖 0 → 跳过留痕 ---
legs, notes = mod.stop_plan(WATCH, TICKS_HIT,
                            {"600000.SH": {"vol": 300, "can_use": 0}}, set(), SID2)
check("T17d 可卖0 跳过留痕", legs == [] and any("可卖0" in n for n in notes))

# --- 17e 当日已止损不重复 ---
legs, _ = mod.stop_plan(WATCH, TICKS_HIT, POSD2, {"600000.SH"}, SID2)
check("T17e 已止损 code 不重复触发", legs == [])

# --- 17f 整百夹取为 0 → 留痕跳过 ---
legs, notes = mod.stop_plan(
    [{"code": "600000.SH", "vol": 300, "cost": 10.0, "armed": True}],
    TICKS_HIT, {"600000.SH": {"vol": 300, "can_use": 50}}, set(), SID2)
check("T17f 夹取为0 留痕跳过", legs == [] and any("整百" in n for n in notes))

# --- 17g 非整百向下取整 ---
legs, _ = mod.stop_plan(
    [{"code": "600000.SH", "vol": 150, "cost": 10.0, "armed": True}],
    TICKS_HIT, POSD2, set(), SID2)
check("T17g 非整百向下取整（150→100）", bool(legs) and legs[0]["vol"] == 100)

# --- 17h 脏条目不抛异常 ---
try:
    legs, _ = mod.stop_plan([{"code": "X", "vol": "abc"}], {}, {}, set(), SID2)
    ok = legs == []
except Exception:
    ok = False
check("T17h 脏条目不抛异常", ok)

# --- 17i 去重语义：止损 uid 绝不能拦换仓腿 ---
check("T17i already_applied(<token>-, [止损uid]) 为 False",
      not mod.already_applied(TOK2 + "-", [TOK2 + "ST"]))
check("T17i already_applied(<token>-, [<token>-1]) 为 True",
      mod.already_applied(TOK2 + "-", [TOK2 + "-1"]))


# --- 17j~o _check_stop 主循环（桩 C + spy _place，强制 live 分支） ---
class _TickC(object):
    def __init__(self, ticks, boom=False):
        self.ticks = ticks
        self.boom = boom

    def get_full_tick(self, codes):
        if self.boom:
            raise RuntimeError("tick boom")
        return self.ticks


class _Ord(object):
    def __init__(self, code, remark):
        self.m_strInstrumentID = code.split(".")[0]
        self.m_strExchangeID = code.split(".")[1]
        self.m_strRemark = remark


def _env_stop(**kw):
    e = env()
    e["stop_watch"] = WATCH
    e.update(kw)
    return e


def _reset_stop():
    mod._g["stop_sold"] = set()
    mod._g["stop_sold_day"] = ""
    mod._g["last_stop_info"] = ""


place_calls = []
_dry_orig = mod.DRY_RUN
_place_orig = mod._place


def _place_ok(C, leg):
    place_calls.append(dict(leg))
    return (0, leg["price"], 11)


mod.DRY_RUN = False          # 与产物构建方式解耦，钉住 live 分支
mod._place = _place_ok
mod._log = _log_spy

_reset_stop()
check("T17j 非时段止损不跑",
      mod._check_stop(_TickC(TICKS_HIT), _env_stop(), TODAY, 1200, POSD2, [], SID2) == 0)
check("T17j stop_watch 空不跑",
      mod._check_stop(_TickC(TICKS_HIT), _env_stop(stop_watch=[]), TODAY, 1000,
                      POSD2, [], SID2) == 0)

_reset_stop()
place_calls[:] = []
logs[:] = []
n = mod._check_stop(_TickC(TICKS_HIT), _env_stop(), TODAY, 1000, POSD2, [], SID2)
check("T17k live 下单 1 腿", n == 1 and len(place_calls) == 1)
check("T17k 成功记 stop_sold", "600000.SH" in mod._g["stop_sold"])
check("T17k STOP-ORDER 留痕", any("STOP-ORDER" in x for x in logs))

_reset_stop()
place_calls[:] = []
logs[:] = []
mod._place = lambda C, leg: (-1, 0.0, 11)
n = mod._check_stop(_TickC(TICKS_HIT), _env_stop(), TODAY, 1000, POSD2, [], SID2)
check("T17l ret!=0 不记 stop_sold（下轮重试）", n == 1 and "600000.SH" not in mod._g["stop_sold"])
check("T17l STOP-RETRY 留痕", any("STOP-RETRY" in x for x in logs))

_reset_stop()
place_calls[:] = []
mod._place = _place_ok
n = mod._check_stop(_TickC(TICKS_HIT), _env_stop(), TODAY, 1000, POSD2,
                    [_Ord("600000.SH", TOK2 + "ST")], SID2)
check("T17m 跨重启止损去重（当日委托含 <token>ST）", n == 0 and place_calls == [])

_reset_stop()
place_calls[:] = []
mod._g["stop_sold_day"] = "20261028"
mod._g["stop_sold"] = {"600000.SH"}
n = mod._check_stop(_TickC(TICKS_HIT), _env_stop(), TODAY, 1000, POSD2, [], SID2)
check("T17n 跨日清零后可再触发", n == 1 and len(place_calls) == 1)

_reset_stop()
try:
    n = mod._check_stop(_TickC(None, boom=True), _env_stop(), TODAY, 1000, POSD2, [], SID2)
    ok = n == 0
except Exception:
    ok = False
check("T17o tick 异常不冒泡返回 0", ok)

# --- 17p 信封带 stop_watch 不影响换仓腿（plan_legs 与止损互不串） ---
legs, info = mod.plan_legs(_env_stop(), TODAY, 952, POSD2, set(), True)
check("T17p 信封带 stop_watch 换仓腿照常", len(legs) == 2 and info.startswith("ok"))

mod.DRY_RUN = _dry_orig
mod._place = _place_orig
mod._log = mod._log_orig

# --- 17q~t 外部侧生成器（G2 watch / V13 FIFO watch / hub 透传 / mirror 缩放） ---


def _load17(name, path):
    sp = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


_rg2 = _load17("p16_rg2_t17", os.path.join(P16_DIR, "rebalance_g2.py"))
w = _rg2._build_stop_watch({"600000.SH": {"vol": 300, "cost": 10.0, "src": "trade_log"}},
                           {"600000.SH": "20261029"}, "20261103")
check("T17q G2 watch armed（10-29 买入至 11-03 已满 2 交易日）",
      len(w) == 1 and w[0]["armed"] is True and w[0]["held_days"] >= 2
      and w[0]["vol"] == 300 and w[0]["cost"] == 10.0, str(w))
w = _rg2._build_stop_watch({"600000.SH": {"vol": 300, "cost": 10.0}}, {}, "20261103")
check("T17q G2 建仓日缺失 fail-safe 不 armed",
      len(w) == 1 and w[0]["armed"] is False and w[0]["buy_date"] == "", str(w))
w = _rg2._build_stop_watch({"600000.SH": {"vol": 300, "cost": 10.0}},
                           {"600000.SH": "20261102"}, "20261103")
check("T17q G2 day-1 不 armed", len(w) == 1 and w[0]["armed"] is False, str(w))

import datetime as _dt17
_rd = _load17("p16_rd_t17", os.path.join(P16_DIR, "rebalance_daily.py"))
_rows17 = [
    {"code": "600000.SH", "side": "BUY", "vol": "300", "price": "10.0",
     "time": "2026-10-29 09:52:00"},
    {"code": "600000.SH", "side": "SELL", "vol": "100", "price": "10.5",
     "time": "2026-10-30 09:52:00"},
]
_orig_rows17 = _rd.C.load_trade_log_rows
_rd.C.load_trade_log_rows = lambda: list(_rows17)
try:
    w = _rd._build_stop_watch_v13(_dt17.date(2026, 11, 3))
finally:
    _rd.C.load_trade_log_rows = _orig_rows17
check("T17r V13 FIFO 净仓（300-100=200）且成本 10.0",
      len(w) == 1 and w[0]["vol"] == 200 and abs(w[0]["cost"] - 10.0) < 1e-9
      and w[0]["buy_date"] == "20261029", str(w))
check("T17r V13 armed（买入起满 2 交易日）", w[0]["armed"] is True and w[0]["held_days"] >= 2, str(w))

_hub = _load17("p16_hub_t17", os.path.join(P16_DIR, "qmt_signal_hub.py"))
_plan17 = {
    "date": "20261103", "account_id": "67014907", "capital": 100000.0, "orders": [],
    "stop_watch": [
        {"code": "600000.SH", "vol": 300, "cost": 10.0, "buy_date": "20261029",
         "held_days": 3, "armed": True},
        {"code": "X", "vol": "abc"},
    ],
}
_env17 = _hub.build_envelope(_plan17, "raw", "67014907", "p.json", strategy="g2")
check("T17s hub 透传 stop_watch 且丢脏条目",
      len(_env17["stop_watch"]) == 1 and _env17["meta"]["n_stop_watch"] == 1
      and _env17["stop_watch"][0]["code"] == "600000.SH", str(_env17.get("stop_watch")))
check("T17s hub 信封 schema/sid 不回归",
      _env17["schema"] == "p16.signal.v1" and _env17["signal_id"].startswith("g2-20261103-"))

_mir = _load17("p16_mirror_t17", os.path.join(P16_DIR, "qmt_signal_mirror.py"))
w2, drop2 = _mir._scale_watch(_plan17["stop_watch"], 0.2)   # 300*0.2=60 → 0 整百丢弃
check("T17t mirror 缩放为 0 丢腿留因", w2 == [] and drop2 and drop2[0]["code"] == "600000.SH",
      str((w2, drop2)))
w3, _ = _mir._scale_watch(_plan17["stop_watch"], 0.5)       # 300*0.5=150 → 100
check("T17t mirror 缩放整百（300→100）且 cost 不缩",
      bool(w3) and w3[0]["vol"] == 100 and w3[0]["cost"] == 10.0, str(w3))
wd, dd = _mir._scale_watch([{"code": "X", "vol": "abc"}], 1.0)
check("T17t mirror 脏条目 fail-safe 丢弃", wd == [] and dd == [])

# ============================================================
# T18 last_sid 归属（2026-11-04 修）：0 腿计划不得断掉止损成交回写
# 事故回放（当日实盘）：G2 计划 0 腿（候选池 1 只<红线 60）→ `if not legs: return`
#   提前退出 → last_sid 永不更新 → 止损成交 remark=<token>ST 被 _log_new_fills
#   判「FILL? 非本策略，不回写」→ 账本漏记当日止损卖出（300223.SZ 100@102.910）。
# 修法：拿到信封即落 last_sid（不等换仓腿下完）。本组测试跑 handlebar 全流程。
# ============================================================

import copy as _copy18

_SID18 = "g2-20261104-12d3356e"
_ENV18 = {
    "schema": "p16.signal.v1",
    "signal_id": _SID18,
    "trade_date": "20261104",
    "account_id": "67014907",
    "orders": [],          # ← 事故形态：0 腿
    "stop_watch": [],
}


class _HBC(object):
    """handlebar 级桩 C：时间 09:55（执行窗口内、连续竞价内），deal/order/position/tick 可控。"""

    def __init__(self, deals=(), orders=(), ticks=None, positions=()):
        self.deals = list(deals)
        self.orders = list(orders)
        self.ticks = ticks
        self.positions = list(positions)

    def get_current_time(self):
        return "20261104095500"

    def get_full_tick(self, codes):
        return self.ticks if self.ticks is not None else {}

    def get_trade_detail_data(self, acct, k1, k2):
        if k2 == "deal":
            return self.deals
        if k2 == "order":
            return self.orders
        if k2 == "position":
            return self.positions
        return []


_g18_snap = _copy18.deepcopy(mod._g)
_fetch18 = mod.fetch
_log18o = mod._log
_rep18o = mod._report_fills
_place18o = mod._place
_dry18o = mod.DRY_RUN
_log18 = []
_rep18 = []
_place18 = []
mod.fetch = lambda url, timeout: (_ENV18, None)
mod._log = lambda m: _log18.append(str(m))
mod._report_fills = lambda fills: _rep18.append(list(fills))
mod._place = lambda C, leg: (_place18.append(dict(leg)), (0, leg["price"], 11))[1]
mod.DRY_RUN = False
try:
    # tick 1：0 腿信封 —— 修前 last_sid 在这一轮不会更新
    mod._g["last_poll"] = 0
    mod.handlebar(_HBC())
    check("T18a 0 腿计划也落 last_sid", mod._g.get("last_sid") == _SID18,
          "last_sid=%r" % mod._g.get("last_sid"))
    check("T18a 0 腿计划不下单", _place18 == [])

    # tick 2：止损成交回来（remark=<token>ST，卖出）——上一 tick 的 last_sid 必须已就位
    d18 = D("300223.SZ", 100, 102.910, "12d3356eST", opt="证券卖出")
    mod._g["last_poll"] = 0
    mod.handlebar(_HBC(deals=[d18], orders=[_Ord("300223.SZ", "12d3356eST")]))
    check("T18b 止损成交归属上报 1 笔",
          len(_rep18) == 1 and len(_rep18[0]) == 1
          and _rep18[0][0]["code"] == "300223.SZ"
          and _rep18[0][0]["side"] == "SELL", str(_rep18))
    check("T18b FILL 留痕", any(x.startswith("FILL 300223.SZ") for x in _log18))
    check("T18b 不再误判「非本策略」",
          not any("非本策略" in x and "300223" in x for x in _log18))

    # ---- T18c 壳重启窗口的止损成交不再永久漏记（审计漏测#1，钉住修复①）----
    # 形态：壳重启（归属状态空、last_sid=None）首 tick 已有本策略止损成交。
    # 修前：key 无差别进 fills_seen → 次 tick last_sid 就位也被去重跳过（永久漏记）。
    # 修后：sid 未就位只进 unattr_seen 留痕一次；last_sid 就位后清空重扫，补报 SELL。
    _SID18C = "g2-20261104-5e6f7a8b"
    mod.fetch = lambda url, timeout: (dict(_ENV18, signal_id=_SID18C), None)
    mod._g["last_sid"] = None
    mod._g["fills_seen"] = set()
    mod._g["unattr_seen"] = set()
    mod._g["pending_reports"] = []
    mod._g["placed_sids"] = set()
    mod._g["last_poll"] = 0
    _rep18[:] = []
    _log18[:] = []
    d18c_mine = D("300223.SZ", 100, 102.910, "5e6f7a8bST", opt="证券卖出")
    d18c_fore = D("000906.SZ", 5200, 5.2, "deadbeef-1", opt="证券买入")
    # tick 1：重启首 tick，成交已在、last_sid 未就位
    mod.handlebar(_HBC(deals=[d18c_mine, d18c_fore]))
    check("T18c 重启首 tick 本策略成交不回写", _rep18 == [], str(_rep18))
    check("T18c 首 tick 留痕 FILL?（sid未就位）",
          any("FILL? 300223.SZ" in x and "sid未就位" in x for x in _log18), str(_log18))
    check("T18c 首 tick 成交 key 不进 fills_seen（可重扫）",
          not mod._g["fills_seen"], str(mod._g["fills_seen"]))
    # tick 2：last_sid 已就位（上一 tick 拿到信封即落），暂存清空、deal 重扫补报
    mod._g["last_poll"] = 0
    mod.handlebar(_HBC(deals=[d18c_mine, d18c_fore]))
    check("T18c 次 tick 止损成交补报 1 笔 SELL",
          len(_rep18) == 1 and _rep18[0][0]["code"] == "300223.SZ"
          and _rep18[0][0]["side"] == "SELL", str(_rep18))
    check("T18c 补报后 FILL 留痕", any(x.startswith("FILL 300223.SZ") for x in _log18))
    check("T18c 外策略成交绝不被当本策略重报",
          not any(f["code"] == "000906.SZ" for r in _rep18 for f in r), str(_rep18))
    check("T18c 外策略成交（非本策略）留痕恰好一次",
          len([x for x in _log18 if "FILL? 000906.SZ" in x and "非本策略" in x]) == 1,
          str(_log18))
    # tick 3：补报后不重复（fills_seen 占位生效）；外策略不刷屏
    mod._g["last_poll"] = 0
    mod.handlebar(_HBC(deals=[d18c_mine, d18c_fore]))
    check("T18c 补报后不重复上报", len(_rep18) == 1, str(_rep18))
    check("T18c 外策略成交两 tick 间不刷屏",
          len([x for x in _log18 if "FILL? 000906.SZ" in x]) == 2, str(_log18))
    # 注：外策略全程恰 2 条 FILL?（tick1 sid未就位 1 条 + tick2 非本策略 1 条，跨 sid 状态
    #     各留一次；tick3 零新增）——这是设计内行为，非刷屏。

    # ---- T18d 0 腿信封 + 非空 stop_watch 并存（审计漏测#3）----
    # 交叉形态：T18a 的 stop_watch 空、T17p 的 orders 非空，交叉未钉；生产 11-04 09:40
    # 实弹走过该路径，此处离线钉住：止损照常触发、0 腿不出换仓单。
    _SID18D = "g2-20261104-9a8b7c6d"
    _ENV18D = {
        "schema": "p16.signal.v1",
        "signal_id": _SID18D,
        "trade_date": "20261104",
        "account_id": "67014907",
        "orders": [],
        "stop_watch": [
            {"code": "600000.SH", "vol": 300, "cost": 10.0, "buy_date": "20261028",
             "held_days": 5, "armed": True},
        ],
    }
    mod.fetch = lambda url, timeout: (_ENV18D, None)
    mod._g["last_sid"] = None
    mod._g["fills_seen"] = set()
    mod._g["unattr_seen"] = set()
    mod._g["pending_reports"] = []
    mod._g["stop_sold"] = set()
    mod._g["stop_sold_day"] = ""
    mod._g["last_poll"] = 0
    _rep18[:] = []
    _log18[:] = []
    _place18[:] = []
    mod.handlebar(_HBC(ticks={"600000.SH": {"lastPrice": 9.20}},   # 9.20 <= 10*0.93 触线
                       positions=[_Pos("600000", "SH", 300, 300, 10.0)]))
    check("T18d 0 腿信封下止损照常触发下单",
          len(_place18) == 1 and _place18[0]["code"] == "600000.SH"
          and _place18[0]["action"] == "SELL", str(_place18))
    check("T18d 止损腿 uid 带 ST 后缀",
          bool(_place18) and _place18[0]["uid"] == "9a8b7c6dST", str(_place18))
    check("T18d 仅 1 笔止损单、无换仓单",
          len(_place18) == 1 and _place18[0]["uid"].endswith("ST"), str(_place18))
    check("T18d 止损记 stop_sold", "600000.SH" in mod._g["stop_sold"])
    check("T18d 0 腿也落 last_sid", mod._g.get("last_sid") == _SID18D)
    check("T18d STOP-ORDER 留痕", any("STOP-ORDER" in x for x in _log18), str(_log18))
finally:
    mod.fetch = _fetch18
    mod._log = _log18o
    mod._report_fills = _rep18o
    mod._place = _place18o
    mod.DRY_RUN = _dry18o
    mod._g.clear()
    mod._g.update(_g18_snap)

# ============================================================
# T19 止盈/追盈腿（2026-11-17 立）：补 T-20261103-002「只补了止损」的缺口
# 口径 = 桥 _check_risk_signals（+15% / 回撤 8% / 激活 8%，阈值不改）；
# uid=<token>TP（10 字符），与 "<token>-N" / "<token>ST" / "<token>S<n>" 互不误伤。
# ============================================================

check("T19 止盈阈值与桥同口径（15%/8%/8%）",
      (mod.TAKE_PROFIT_PCT, mod.TRAILING_PCT, mod.TRAIL_ACTIVATE_PCT) == (0.15, 0.08, 0.08))

# --- 19a 固定止盈触线 ---
legs, notes = mod.tp_plan(WATCH, {"600000.SH": {"lastPrice": 11.60, "high": 11.70}},
                          POSD2, set(), SID2, peaks={}, peak_meta={})
check("T19a +15% 触线出 1 条 SELL", len(legs) == 1 and legs[0]["action"] == "SELL")
check("T19a 数量 = min(信封,可卖) 整百", bool(legs) and legs[0]["vol"] == 300)
check("T19a uid = <token>TP 恰 10 字符",
      bool(legs) and legs[0]["uid"] == TOK2 + "TP" and len(legs[0]["uid"]) == 10)
check("T19a remark = TP-<token> 且不含完整 sid",
      bool(legs) and legs[0]["remark"] == "TP-" + TOK2 and SID2 not in legs[0]["remark"])
check("T19a reason 含 +15%", bool(legs) and "+15%" in legs[0]["reason"])
check("T19a notes 带 HIT 留痕",
      any(n.startswith("HIT SELL_TAKE_PROFIT 600000.SH") for n in notes), str(notes))

# --- 19b 未触线不动 ---
legs, _ = mod.tp_plan(WATCH, {"600000.SH": {"lastPrice": 11.40, "high": 11.45}},
                      POSD2, set(), SID2, peaks={}, peak_meta={})
check("T19b 未触线不出腿", legs == [])

# --- 19c day-1（armed=False）不触发 ---
legs, _ = mod.tp_plan([WATCH[1]], {"000001.SZ": {"lastPrice": 99.0}},
                      {"000001.SZ": {"vol": 200, "can_use": 200}}, set(), SID2)
check("T19c armed=False 不触发", legs == [])

# --- 19d T+1 可卖 0 → 跳过留痕 ---
legs, notes = mod.tp_plan(WATCH, {"600000.SH": {"lastPrice": 11.60, "high": 11.7}},
                          {"600000.SH": {"vol": 300, "can_use": 0}}, set(), SID2)
check("T19d 可卖0 跳过留痕", legs == [] and any("可卖0" in n for n in notes))

# --- 19e 当日已止盈不重复 ---
legs, _ = mod.tp_plan(WATCH, {"600000.SH": {"lastPrice": 11.60, "high": 11.7}},
                      POSD2, {"600000.SH"}, SID2)
check("T19e 已止盈 code 不重复触发", legs == [])

# --- 19f 整百夹取为 0 → 留痕跳过 ---
legs, notes = mod.tp_plan(
    [{"code": "600000.SH", "vol": 300, "cost": 10.0, "armed": True}],
    {"600000.SH": {"lastPrice": 11.60, "high": 11.7}},
    {"600000.SH": {"vol": 300, "can_use": 50}}, set(), SID2)
check("T19f 夹取为0 留痕跳过", legs == [] and any("整百" in n for n in notes))

# --- 19g 追盈触发（峰值≥成本×1.08 后回撤 8%）---
pk = {"600000.SH": 12.0}
legs, notes = mod.tp_plan(WATCH, {"600000.SH": {"lastPrice": 11.00, "high": 11.00}},
                          POSD2, set(), SID2, peaks=pk, peak_meta={"600000.SH": "20261028"})
check("T19g 回撤 8% 出追盈腿",
      len(legs) == 1 and "TRAIL" in legs[0]["reason"], str(legs))
check("T19g 追盈线 = max(成本,峰值×0.92)=11.04 且未走固定止盈",
      "11.04" in legs[0]["reason"], legs[0]["reason"] if legs else "")
check("T19g 峰值保留不降", pk["600000.SH"] == 12.0, str(pk))

# --- 19h 未达激活阈值（成本×1.08）不追盈 ---
legs, _ = mod.tp_plan(WATCH, {"600000.SH": {"lastPrice": 10.00, "high": 10.00}},
                      POSD2, set(), SID2, peaks={"600000.SH": 10.5},
                      peak_meta={"600000.SH": "20261028"})
check("T19h 峰值未达激活阈值不出腿（防追盈=追跌）", legs == [])

# --- 19i 峰值为 tick high 与 last 的最大值且只升不降 ---
pk = {"600000.SH": 12.0}
mod.tp_plan(WATCH, {"600000.SH": {"lastPrice": 11.10, "high": 11.20}},
            POSD2, set(), SID2, peaks=pk, peak_meta={"600000.SH": "20261028"})
check("T19i 峰值不被较低 tick 覆盖", pk["600000.SH"] == 12.0, str(pk))

# --- 19j buy_date 变化 = 换仓重建 => 峰值归零（防隔代高点误触发）---
pk = {"600000.SH": 15.0}
meta = {"600000.SH": "20261001"}
legs, _ = mod.tp_plan(WATCH, {"600000.SH": {"lastPrice": 10.10, "high": 10.20}},
                      POSD2, set(), SID2, peaks=pk, peak_meta=meta)
check("T19j 换仓重建后峰值归零重锚",
      pk["600000.SH"] == 10.20 and meta["600000.SH"] == "20261028", str((pk, meta)))
check("T19j 隔代高点不得触发追盈", legs == [])

# --- 19k 脏条目不抛异常 ---
try:
    legs, _ = mod.tp_plan([{"code": "X", "vol": "abc"}, {"code": "", "vol": 100, "cost": 1}],
                          {}, {}, set(), SID2)
    ok = legs == []
except Exception:
    ok = False
check("T19k 脏条目不抛异常", ok)

# --- 19l 去重语义：止盈 uid 绝不能拦换仓腿，也不能被当成止损 ---
check("T19l already_applied(<token>-, [止盈uid]) 为 False",
      not mod.already_applied(TOK2 + "-", [TOK2 + "TP"]))
check("T19l already_applied(<token>-, [<token>-1]) 仍为 True",
      mod.already_applied(TOK2 + "-", [TOK2 + "-1"]))

# --- 19m~r _check_tp 主循环（桩 C + spy _place，强制 live 分支）---
TICKS_TP = {"600000.SH": {"lastPrice": 11.60, "high": 11.70}}


def _env_tp(**kw):
    e = env()
    e["stop_watch"] = WATCH
    e.update(kw)
    return e


def _reset_tp():
    mod._g["tp_sold"] = set()
    mod._g["tp_sold_day"] = ""
    mod._g["tp_retry"] = {}
    mod._g["tp_peak"] = {}
    mod._g["tp_peak_meta"] = {}
    mod._g["last_tp_info"] = ""
    mod._g["stop_sold"] = set()


_reset_tp()
check("T19m 非时段止盈不跑",
      mod._check_tp(_TickC(TICKS_TP), _env_tp(), TODAY, 1201, POSD2, [], SID2) == 0)
check("T19m stop_watch 空不跑",
      mod._check_tp(_TickC(TICKS_TP), _env_tp(stop_watch=[]), TODAY, 1000,
                    POSD2, [], SID2) == 0)

_reset_tp()
place_calls[:] = []
_log_tp_o = mod._log
_log_tp = []
mod._log = lambda m: _log_tp.append(str(m))
mod._place = _place_ok
try:
    n = mod._check_tp(_TickC(TICKS_TP), _env_tp(), TODAY, 1000, POSD2, [], SID2)
finally:
    mod._log = _log_tp_o
check("T19n live 下单 1 腿", n == 1 and len(place_calls) == 1, str(place_calls))
check("T19n 成功记 tp_sold", "600000.SH" in mod._g["tp_sold"])
check("T19n TP-ORDER 留痕", any("TP-ORDER" in x for x in _log_tp), str(_log_tp))

_reset_tp()
place_calls[:] = []
_log_tp = []
mod._log = lambda m: _log_tp.append(str(m))
mod._place = lambda C, leg: (-1, 0.0, 11)
try:
    n = mod._check_tp(_TickC(TICKS_TP), _env_tp(), TODAY, 1000, POSD2, [], SID2)
finally:
    mod._log = _log_tp_o
check("T19o ret!=0 不记 tp_sold（下轮重试）",
      n == 1 and "600000.SH" not in mod._g["tp_sold"])
check("T19o TP-RETRY 留痕", any("TP-RETRY" in x for x in _log_tp), str(_log_tp))

_reset_tp()
place_calls[:] = []
mod._place = _place_ok
n = mod._check_tp(_TickC(TICKS_TP), _env_tp(), TODAY, 1000, POSD2,
                  [_Ord("600000.SH", TOK2 + "TP")], SID2)
check("T19p 跨重启止盈去重（当日委托含 <token>T）", n == 0 and place_calls == [])

_reset_tp()
place_calls[:] = []
mod._g["tp_sold_day"] = "20261028"
n = mod._check_tp(_TickC(TICKS_TP), _env_tp(), TODAY, 1000, POSD2, [], SID2)
check("T19q 跨日清零后可再触发", n == 1 and len(place_calls) == 1)

_reset_tp()
try:
    r = mod._check_tp(_TickC(TICKS_TP, boom=True), _env_tp(), TODAY, 1000, POSD2, [], SID2)
    ok = (r == 0)
except Exception:
    ok = False
check("T19r tick 异常不冒泡返回 0", ok)

# --- 19s/t handlebar 全流程：0 腿信封 + 止盈触发 / 止损优先 ---
_SID19 = "g2-20261104-a1b2c3d4"
_ENV19 = {
    "schema": "p16.signal.v1",
    "signal_id": _SID19,
    "trade_date": "20261104",
    "account_id": "67014907",
    "orders": [],
    "stop_watch": [
        {"code": "600000.SH", "vol": 300, "cost": 10.0, "buy_date": "20261028",
         "held_days": 5, "armed": True},
    ],
}
_g19_snap = _copy18.deepcopy(mod._g)
_fetch19o = mod.fetch
_log19o = mod._log
_place19o = mod._place
_rep19o = mod._report_fills
_dry19o = mod.DRY_RUN
_log19 = []
_place19 = []
mod.fetch = lambda url, timeout: (_ENV19, None)
mod._log = lambda m: _log19.append(str(m))
mod._report_fills = lambda fills: None
mod._place = lambda C, leg: (_place19.append(dict(leg)), (0, leg["price"], 11))[1]
mod.DRY_RUN = False
try:
    mod._g["last_sid"] = None
    mod._g["fills_seen"] = set()
    mod._g["unattr_seen"] = set()
    mod._g["pending_reports"] = []
    mod._g["placed_sids"] = set()
    mod._g["tp_sold"] = set()
    mod._g["tp_sold_day"] = ""
    mod._g["tp_retry"] = {}
    mod._g["tp_peak"] = {}
    mod._g["tp_peak_meta"] = {}
    mod._g["stop_sold"] = set()
    mod._g["stop_sold_day"] = ""
    mod._g["last_poll"] = 0
    mod.handlebar(_HBC(ticks={"600000.SH": {"lastPrice": 11.60, "high": 11.70}},
                       positions=[_Pos("600000", "SH", 300, 300, 10.0)]))
    check("T19s 0 腿信封下止盈照常触发",
          len(_place19) == 1 and _place19[0]["action"] == "SELL"
          and _place19[0]["uid"] == "a1b2c3d4TP", str(_place19))
    check("T19s 不混入换仓腿", len(_place19) == 1)
    check("T19s 止盈记 tp_sold", "600000.SH" in mod._g["tp_sold"])
    check("T19s 0 腿也落 last_sid", mod._g.get("last_sid") == _SID19)
    check("T19s TP-ORDER 留痕", any("TP-ORDER" in x for x in _log19), str(_log19))

    # 同 tick 止损优先：价格 9.00 同时低于止损线，止盈线不成立 —— 只应出 ST 腿
    _place19[:] = []
    _log19[:] = []
    mod._g["stop_sold"] = set()
    mod._g["tp_sold"] = set()
    mod._g["last_poll"] = 0
    mod.handlebar(_HBC(ticks={"600000.SH": {"lastPrice": 9.00, "high": 9.10}},
                       positions=[_Pos("600000", "SH", 300, 300, 10.0)]))
    check("T19t 同 tick 只出止损腿",
          len(_place19) == 1 and _place19[0]["uid"] == "a1b2c3d4ST", str(_place19))
    check("T19t 止盈线不成立时不出 TP 腿",
          not any(str(x.get("uid", "")).endswith("TP") for x in _place19), str(_place19))
finally:
    mod.fetch = _fetch19o
    mod._log = _log19o
    mod._place = _place19o
    mod._report_fills = _rep19o
    mod.DRY_RUN = _dry19o
    mod._g.clear()
    mod._g.update(_g19_snap)

def test_p16_exec_shell():
    assert not fails, " | ".join(fails)


def test_p16_exec_products_match_source_risk_controls():
    risk_names = (
        "TAKE_PROFIT_PCT",
        "TRAILING_PCT",
        "TRAIL_ACTIVATE_PCT",
        "STOP_LOSS_PCT",
    )
    source_path = os.path.join(P16_DIR, "strategy_p16_g2_exec.py")
    product_paths = (
        os.path.join(P16_DIR, "build", "strategy_p16_g2_exec.py"),
        os.path.join(P16_DIR, "build", "strategy_p16_v13_exec.py"),
    )

    def parse(path, encoding):
        with io.open(path, encoding=encoding) as handle:
            return ast.parse(handle.read(), filename=path)

    def module_values(tree):
        values = {}
        functions = set()
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in risk_names:
                        values[target.id] = ast.literal_eval(node.value)
            if isinstance(node, ast.FunctionDef) and node.name in ("tp_plan", "stop_plan"):
                functions.add(node.name)
        return values, functions

    source_values, _ = module_values(parse(source_path, "utf-8"))
    assert set(source_values) == set(risk_names)
    for product_path in product_paths:
        product_values, product_functions = module_values(parse(product_path, "gbk"))
        assert product_values == source_values
        assert product_functions == {"tp_plan", "stop_plan"}


if __name__ == "__main__":
    print("")
    if fails:
        print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
        raise SystemExit(1)
    print("ALL PASS")
