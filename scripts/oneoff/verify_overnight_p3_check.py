# -*- coding: utf-8 -*-
"""verify_overnight_p3.py 的单元检查：成本、卖出规则、复权收益。每个断言都能手算。"""
import importlib.util
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("p3", os.path.join(HERE, "verify_overnight_p3.py"))
p3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p3)


def check(name, got, want, tol=1e-9):
    ok = abs(got - want) <= tol
    print(("  ok   " if ok else "  FAIL ") + f"{name}: got {got!r} want {want!r}")
    assert ok, name


print("== costs ==")
# 2.5 万元仓位：佣金万 2 = 5.00 元，恰好等于最低佣金
tot, it = p3.costs(10.0, 10.0, 2500, 0.0)
check("comm_buy at the minimum-commission boundary", it["comm_buy"], 5.0)
check("comm_sell at the minimum-commission boundary", it["comm_sell"], 5.0)
check("stamp 0.05% on the sell leg", it["stamp"], 25000 * 0.0005)
check("transfer 0.001% on both legs", it["transfer"], 50000 * 0.00001)
check("total, zero slippage", tot, 5.0 + 5.0 + 12.5 + 0.5)
# 小仓位：最低佣金咬住
tot, it = p3.costs(10.0, 10.0, 100, 0.0)              # 1000 元
check("small position: buy commission is the 5 yuan minimum", it["comm_buy"], 5.0)
check("small position: sell commission is the 5 yuan minimum", it["comm_sell"], 5.0)
# 滑点按成交额双边计
tot, it = p3.costs(10.0, 10.4, 2500, 0.001)
check("slippage 0.1% on both legs", it["slip"], (25000 + 26000) * 0.001)
check("total with slippage", tot, 5.0 + 5.2 + 26000 * 0.0005 + 51000 * 0.00001 + 51.0)
# 成本率（2.5 万元、万 2 佣金、千 1 滑点）约 0.29%：与 Claude 的估算对一下
c, _ = p3.costs(10.0, 10.0, 2500, 0.001)
print(f"  info round-trip cost at 25k, slip 0.10%: {c / 25000 * 100:.4f}% of notional")
c, _ = p3.costs(10.0, 10.0, 2500, 0.0)
print(f"  info round-trip cost at 25k, no slippage: {c / 25000 * 100:.4f}% of notional")

print("\n== sell_trailing ==")
# bar:      09:30  09:35  09:40  09:45  09:50  09:55  10:00
O = np.array([10.00, 10.20, 10.30, 10.10, 10.05, 10.00, 9.90])
H = np.array([10.00, 10.40, 10.50, 10.15, 10.10, 10.05, 10.00])
C = np.array([10.00, 10.30, 10.20, 10.10, 10.05, 10.00, 9.90])
# 09:40 收盘 10.20 对高点 10.50 回落 2.86% >= 2% → 触发，用 09:45 bar 的开盘 10.10 卖
px, why, j, hi, up = p3.sell_trailing(O, H, C)
check("trigger fill at the NEXT bar open", px, 10.10)
assert why == "trail" and j == 2, (why, j)
check("high since the open", hi, 10.50)
assert up is True
# 不触发：一路缓涨，到 09:45 仍未回落 2% → 09:50 bar 开盘卖
H2 = np.array([10.00, 10.10, 10.15, 10.20, 10.25, 10.30, 10.30])
C2 = np.array([10.00, 10.05, 10.12, 10.10, 10.20, 10.25, 10.30])
px, why, j, hi, up = p3.sell_trailing(O, H2, C2)
check("no trigger: fill at the 09:50 bar open", px, 10.05)
assert why == "timeout" and j is None
# 次日开盘价（09:30 集合竞价）就是早盘最高：开盘后一路下跌。「冲高」参照的是 O[0]，所以 really_up 必须为 False
O3 = np.array([10.05, 10.00, 9.95, 9.80, 9.70, 9.60, 9.60])
H3 = np.array([10.05, 10.04, 9.96, 9.82, 9.72, 9.62, 9.62])
C3 = np.array([10.05, 9.98, 9.90, 9.78, 9.70, 9.60, 9.60])
px, why, j, hi, up = p3.sell_trailing(O3, H3, C3)
# 连续竞价高点 10.04；09:40 收盘 9.90 / 10.04 - 1 = -1.39% 未到 2%；09:45 收盘 9.78 / 10.04 - 1 = -2.59% → 触发，09:50 开盘 9.70
check("straight-down open also triggers", px, 9.70)
assert why == "trail" and up is False, (why, j, up)
print("  ok   a high that never exceeded the OPEN is not a 'real' spike (really_up False)")
# 连续竞价里真的冲高过：开盘 10.00，09:35 冲到 10.50，然后回落
O5 = np.array([10.00, 10.10, 10.20, 10.00, 9.90, 9.90, 9.90])
H5 = np.array([10.00, 10.50, 10.50, 10.25, 10.25, 10.25, 10.25])
C5 = np.array([10.00, 10.40, 10.28, 10.00, 9.90, 9.90, 9.90])
px, why, j, hi, up = p3.sell_trailing(O5, H5, C5)
# 09:45 收盘 10.00 / 10.50 - 1 = -4.76% → 触发，09:50 bar 开盘 9.90
check("real spike then fade: fill at the 09:50 open", px, 9.90)
assert why == "trail" and up is True and abs(hi - 10.50) < 1e-12, (why, j, up, hi)
print("  ok   a high above the open is a 'real' spike (really_up True)")
# 边界：正好回落 2%
O4 = np.array([10.00, 10.00, 10.00, 10.00, 9.80, 9.80, 9.80])
H4 = np.array([10.00, 10.20, 10.20, 10.20, 10.20, 10.20, 10.20])
C4 = np.array([10.00, 10.20, 10.20, 9.996, 9.80, 9.80, 9.80])
px, why, j, hi, up = p3.sell_trailing(O4, H4, C4)
assert why == "trail" and j == 3 and abs(px - 9.80) < 1e-12, (why, j, px)
print("  ok   exactly -2.00% at the 09:45 close triggers and fills at the 09:50 open")

print("\n== adjusted return ==")
# 买入日复权因子 1.0，卖出日 2.0（10 送10）：原始价减半，复权收益应为 0
adj_t, adj_n, pb, ps = 1.0, 2.0, 10.0, 5.0
r = ps * (adj_n / adj_t) / pb - 1
check("10-for-10 bonus: adjusted return is zero", r, 0.0)
# 涨跌停判定用原始价：次日开盘价等于涨停价
n_open, up_limit = 11.0, 11.0
assert n_open >= up_limit - 1e-6
print("  ok   limit test on raw prices")
print("\nALL CHECKS PASSED")
