# -*- coding: utf-8 -*-
"""P24 execution_rules.py 离线回归：卖出五分支 + 买卖两侧不可成交 + 口径修正 + 不变式。

运行：D:/Python311/python.exe research/_test_execution_rules.py
纪律：被测模块必须零 IO；生产 yaml 只读不改。
"""
import inspect
import math
import sys
from pathlib import Path

import yaml

sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import execution_rules as er

PROJECT = Path(__file__).resolve().parents[1]
PROD_CFG = PROJECT / "config" / "falsification_criteria.yaml"

with open(PROD_CFG, "r", encoding="utf-8") as _f:
    CFG = yaml.safe_load(_f)
TP = CFG["signal"]["take_profit_pct"]
TIERS = CFG["execution"]["low_open_tiers_pct"]
RATIO = CFG["execution"]["limit_up_ratio"]
EXIT_REASONS = set(CFG["execution"]["exit_reasons"])
ENTRY = 100.0
TP_PX = ENTRY * (1 + TP)


def t_day(**kw):
    d = dict(open=99.0, high=101.0, low=98.0, close=100.0,
             up_limit=110.0, down_limit=90.0, suspended=False)
    d.update(kw)
    return d


def t1_day(**kw):
    d = dict(present=True, open=100.0, high=103.0, low=99.0, close=101.0,
             up_limit=110.0, down_limit=90.0)
    d.update(kw)
    return d


def ev(t=None, t1=None, tp=TP, tiers=TIERS, ratio=RATIO):
    return er.evaluate_event(ENTRY, "tail_vwap_proxy", t or t_day(), t1,
                             take_profit_pct=tp, low_open_tiers_pct=tiers,
                             limit_up_ratio=ratio)


def check(name, cond, results):
    results.append((name, bool(cond)))
    print("[%s] %s" % ("PASS" if cond else "FAIL", name))


def approx(a, b, tol=1e-9):
    return a is not None and b is not None and abs(float(a) - float(b)) <= tol


def main():
    r = []

    # G1 买入价单位换算与 hfq
    check("G1 vwap 单位换算", approx(er.tail_vwap_proxy(10000.0, 1000.0, 1.0), 100.0), r)
    check("G1 vwap 乘 adj_factor", approx(er.tail_vwap_proxy(10000.0, 1000.0, 1.2), 120.0), r)
    check("G1 vol<=0 返回 None", er.tail_vwap_proxy(10000.0, 0, 1.0) is None, r)
    check("G1 to_hfq", approx(er.to_hfq(50.0, 2.0), 100.0), r)

    # G2 卖出五分支
    e = ev(t1=t1_day(open=103.0, high=104.0))
    check("G2 开盘已达目标 TAKE_PROFIT_OPEN", e["exit_reason"] == "TAKE_PROFIT_OPEN" and approx(e["exit_px"], 103.0), r)
    e = ev(t1=t1_day(open=100.0, high=103.0, close=101.0))
    check("G2 盘中触及 TAKE_PROFIT", e["exit_reason"] == "TAKE_PROFIT" and approx(e["exit_px"], TP_PX), r)
    e = ev(t1=t1_day(open=98.0, high=101.0, low=97.0, close=99.0))
    check("G2 低开 STOP_LOSS_GAP 按 open 认亏", e["exit_reason"] == "STOP_LOSS_GAP" and approx(e["exit_px"], 98.0), r)
    e = ev(t1=t1_day(open=100.0, high=102.0, low=99.0, close=101.0))
    check("G2 平开未触及 CLOSE_DEADLINE", e["exit_reason"] == "CLOSE_DEADLINE" and approx(e["exit_px"], 101.0), r)
    e = ev(t1=t1_day(open=98.0, high=103.0, low=97.0, close=101.0))
    check("G2 低开后拉回仍 TAKE_PROFIT（顺序3先于4）", e["exit_reason"] == "TAKE_PROFIT" and approx(e["exit_px"], TP_PX), r)

    # G3 低开分档仅描述
    check("G3 -2% 落 TIER_-1_-3", er.low_open_tier(-2.0, TIERS) == "TIER_-1_-3", r)
    check("G3 -4% 落 TIER_-3_-5", er.low_open_tier(-4.0, TIERS) == "TIER_-3_-5", r)
    check("G3 -6% 落 TIER_LT_-5", er.low_open_tier(-6.0, TIERS) == "TIER_LT_-5", r)
    check("G3 -1% 边界 NORMAL", er.low_open_tier(-1.0, TIERS) == "NORMAL", r)
    check("G3 正 gap NORMAL", er.low_open_tier(1.5, TIERS) == "NORMAL", r)
    check("G3 空 tiers NORMAL", er.low_open_tier(-8.0, []) == "NORMAL", r)
    e = ev(t1=t1_day(open=94.0, high=96.0, low=93.0, close=95.0))
    check("G3 分档不改变处置", e["exit_reason"] == "STOP_LOSS_GAP" and approx(e["exit_px"], 94.0), r)

    # G4 T 日买入侧不可成交
    e = ev(t=t_day(suspended=True))
    check("G4 T 日停牌", not e["buyable"] and e["buyable_reason"] == "T_SUSPENDED", r)
    e = ev(t=t_day(open=110.0, high=110.0, low=110.0, close=110.0))
    check("G4 T 日一字涨停", not e["buyable"] and e["buyable_reason"] == "T_ONE_WORD_LIMIT_UP", r)
    e = ev(t=t_day(close=109.95))
    check("G4 T 日收盘封涨停", not e["buyable"] and e["buyable_reason"] == "T_CLOSE_AT_LIMIT_UP", r)
    e = ev()
    check("G4 正常 T 日 buyable", e["buyable"] and e["buyable_reason"] == "", r)

    # G5 T+1 卖出侧不可成交
    e = ev(t1=t1_day(open=90.0, high=90.0, low=90.0, close=90.0, down_limit=90.0))
    check("G5 T+1 一字跌停不可卖", not e["sellable"] and e["exit_reason"] == "UNSELLABLE_LIMIT_DOWN" and approx(e["exit_px"], 90.0), r)
    e = ev(t1=None)
    check("G5 T+1 停牌 exit_px=None", not e["sellable"] and e["exit_reason"] == "T1_SUSPENDED" and e["exit_px"] is None, r)
    check("G5 T+1 停牌收益不静默记 0", e["total_ret"] is None and e["c2c"] is None, r)

    # G6 口径修正关键回归：T+1 涨停开盘不剔除
    e = ev(t1=t1_day(open=110.0, high=110.0, low=110.0, close=110.0, up_limit=110.0))
    check("G6 T+1 涨停开盘 buyable=True", e["buyable"], r)
    check("G6 T+1 涨停开盘 sellable=True", e["sellable"], r)
    check("G6 T+1 涨停开盘按 open 止盈 +10%", e["exit_reason"] == "TAKE_PROFIT_OPEN"
          and approx(e["exit_px"], 110.0) and approx(e["total_ret"], 0.10), r)

    # G7 三段收益不变式
    cases = [
        t1_day(open=103.0, high=104.0),
        t1_day(open=100.0, high=103.0, close=101.0),
        t1_day(open=98.0, high=101.0, low=97.0, close=99.0),
        t1_day(open=100.0, high=102.0, low=99.0, close=101.0),
        t1_day(open=110.0, high=110.0, low=110.0, close=110.0),
        t1_day(open=90.0, high=90.0, low=90.0, close=90.0, down_limit=90.0),
    ]
    ok = True
    for c in cases:
        x = ev(t1=c)
        if x["total_ret"] is None:
            continue
        lhs = (1 + x["gap_ret"]) * (1 + x["intraday_ret"])
        ok = ok and approx(lhs, 1 + x["total_ret"], 1e-9)
    check("G7 (1+gap)(1+intraday)==1+total 全分支", ok, r)

    # G8 参数来自调用方（零硬编码）
    e_default = ev(t1=t1_day(open=103.0, high=103.5, close=102.0))
    e_tp5 = ev(t1=t1_day(open=103.0, high=103.5, close=102.0), tp=0.05)
    check("G8 改 take_profit_pct 改变成交分支", e_default["exit_reason"] == "TAKE_PROFIT_OPEN"
          and e_tp5["exit_reason"] == "CLOSE_DEADLINE", r)
    e_r = ev(t=t_day(close=105.0), ratio=0.999)
    e_r2 = ev(t=t_day(close=105.0), ratio=0.90)
    check("G8 改 limit_up_ratio 改变 buyable", e_r["buyable"] and not e_r2["buyable"], r)

    # G9 hfq 连续性：除权日 c2c 不受影响
    t_hfq = t_day(close=100.0)
    t1_hfq = t1_day(close=100.0)  # raw 50 * adj 2.0
    e = er.evaluate_event(100.0, "tail_vwap_proxy", t_hfq, t1_hfq,
                          take_profit_pct=TP, low_open_tiers_pct=TIERS, limit_up_ratio=RATIO)
    check("G9 除权后 hfq c2c=0", approx(e["c2c"], 0.0), r)

    # G10 exit_reason 全部登记在 yaml
    seen = set()
    for c in cases + [None]:
        x = ev(t1=c)
        seen.add(x["exit_reason"])
    check("G10 exit_reason subset of yaml registered set", seen <= EXIT_REASONS, r)

    # G11 返回字段齐全
    x = ev()
    need_keys = {"buyable", "buyable_reason", "sellable", "sellable_reason", "entry_px",
                 "entry_variant", "low_open_tier", "exit_px", "exit_reason",
                 "gap_ret", "intraday_ret", "total_ret", "c2c"}
    check("G11 事件字段齐全", need_keys <= set(x.keys()), r)

    # G12 被测模块零 IO
    src = inspect.getsource(er)
    forbidden = ["import os", "import yaml", "import pandas", "read_text", "write_text", "Path("]
    check("G12 被测模块零 IO", not any(s in src for s in forbidden), r)

    # G13 生产 yaml 未被测试改写
    with open(PROD_CFG, "r", encoding="utf-8") as f:
        prod = yaml.safe_load(f)
    check("G13 生产 yaml 未被改", prod["signal"]["take_profit_pct"] == 0.025
          and prod["execution"]["limit_up_ratio"] == 0.999, r)

    n_fail = sum(1 for _, ok in r if not ok)
    print("\n==== P24 execution_rules regression: %d checks, %d failed ====" % (len(r), n_fail))
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
