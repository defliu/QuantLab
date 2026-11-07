# coding=utf-8
"""T 档门控阈值有效性验证（2026-11-06，T-20261106-004 派生任务）。

**为什么做**：`TIER_STOP_PCT=-1.5` / `TIER_HALF_PCT=-1.0` 在仓库里找不到任何研究依据
（任务号 T-20260904-004 在 docs/results/specs 零命中，只在代码注释里出现）；
已有两份文献明写「回测引擎无 T 档门控，实盘 T 档是未验证叠加层」
（specs/V13盘中重排裁决…_20260929.md:134）与「tier on 比 off 差 -12.4pp 年化，是否保留待复评」
（results/B21信号内产版_策略级回测报告_20261017.md:78）。本脚本按诚哥要求重跑验证。

**做法**：复用 `backtest_b21_strategy.prep()`（一次加载面板，避免重复 IO），
仅替换 `ctx["tier_map"]` 后调 `simulate()`，得到不同阈值的 tier 分布与绩效。
**只读**：不改任何生产参数、不写账本、不落计划。结果只写 results/ 下报告。

用法：
  python research/tier_gate_threshold_validation.py            # 默认网格
  python research/tier_gate_threshold_validation.py --quick    # 少几组，快速看
"""
from __future__ import print_function

import argparse
import json
import os
import sys
import time

CALIBER = "t0_close"     # 由 main 覆盖；t0_close（默认）/ t1_open（旧口径对照）

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)          # research/ 的父目录 = 项目根（backtest_b21_strategy.py 在根）
sys.path.insert(0, PROJ)
sys.path.insert(0, HERE)
import numpy as np                                    # noqa: E402

import backtest_b21_strategy as BT                    # noqa: E402


def rebuild_tier_map(ctx, stop_pct, half_pct):
    """按给定阈值重算 tier_map（与 BT.prep 内同一逻辑：t0_close 口径）。

    pct_gate = close(T)/close(T-1)-1（T 日收盘即可知，T+1 开盘执行）。
    缺失 fail-safe T=1（与 bridge 同）。
    """
    # prep 只暴露 hs300_close(dict)，这里按口径重算 pct_gate
    import pandas as pd
    s = pd.Series(ctx["hs300_close"]).sort_index()
    if CALIBER == "t1_open":
        pct = (s.shift(-1) / s - 1.0) * 100.0     # 旧口径：T+1 开盘跳空（live 09:50 镜像）
    else:
        pct = (s / s.shift(1) - 1.0) * 100.0      # t0_close：T 日自身涨跌（审计 B3 默认）
    tm = {}
    for d, p in pct.items():
        if not np.isfinite(p):
            tm[d] = 1
        elif p <= stop_pct:
            tm[d] = 0
        elif p < half_pct:
            tm[d] = 1
        else:
            tm[d] = 2
    return tm


def tier_dist(tm, dates):
    c = {0: 0, 1: 0, 2: 0}
    for d in dates:
        c[tm.get(d, 1)] += 1
    return c


def run_one(base_ctx, stop_pct, half_pct, tier_on, thr, slip, tag):
    ctx = dict(base_ctx)
    ctx["tier_map"] = rebuild_tier_map(base_ctx, stop_pct, half_pct) if tier_on else {}
    r, _nav = BT.simulate(ctx, "b21", BT.TOP_G2, BT.HOLD_G2, slip, tier_on, thr, tag)
    dates = [d for d in ctx["dates"] if d in ctx["per_day"]]
    r["tier_dist"] = tier_dist(ctx["tier_map"], dates) if tier_on else {0: 0, 1: 0, 2: len(dates)}
    r["stop_pct"] = stop_pct if tier_on else None
    r["half_pct"] = half_pct if tier_on else None
    r["tier_on"] = tier_on
    r["tag"] = tag
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="少跑几组")
    ap.add_argument("--slip", type=float, default=0.001)
    ap.add_argument("--caliber", choices=["t0_close", "t1_open"], default="t0_close")
    args = ap.parse_args()

    global CALIBER
    CALIBER = args.caliber
    t0 = time.time()
    print("[prep] 加载面板（复用 B21 harness），tier 口径=%s ..." % CALIBER)
    ctx = BT.prep(CALIBER)
    dates = [d for d in ctx["dates"] if d in ctx["per_day"]]
    print("[prep] 完成，交易日 %d 个（%s ~ %s），耗时 %.0fs"
          % (len(dates), dates[0].date(), dates[-1].date(), time.time() - t0))

    # 阈值网格（停买线 / 半仓线）
    grid = [(None, None)]                                     # tier off 基线
    grid += [(-1.5, -1.0)]                                     # 现役
    if args.quick:
        grid += [(-2.0, -1.5), (-1.0, -0.5)]
    else:
        grid += [(-2.5, -2.0), (-2.0, -1.5), (-1.5, -1.0), (-1.2, -0.8),
                 (-1.0, -0.5), (-0.8, -0.4)]
    # 再加「只保留半仓线、不要停买」与「只保留停买、不要半仓」
    grid += [(-99.0, -1.0), (-1.5, -99.0)]

    out = []
    for stop_pct, half_pct in grid:
        tier_on = stop_pct is not None
        tag = ("tier=off" if not tier_on
               else "stop=%.1f half=%.1f" % (stop_pct, half_pct))
        print("\n=== %s ===" % tag)
        r = run_one(ctx, stop_pct if tier_on else 0.0,
                    half_pct if tier_on else 0.0,
                    tier_on, BT.REDLINE, args.slip, tag)
        out.append(r)
        print("  年化 %+.2f%% | 夏普 %.2f | 回撤 %.1f%% | 交易 %d | 胜率 %.0f%% | tier分布 %s"
              % (r["annual"] * 100, r["sharpe"], r["mdd"] * 100, r["n_trades"],
                 r["win_rate"] * 100, r.get("tier_dist")))

    # ---- 汇总对照（相对 tier=off 基线）----
    base = out[0]
    print("\n" + "=" * 96)
    print("%-26s %8s %7s %8s %8s %6s %7s" %
          ("配置", "年化", "夏普", "回撤", "Δ年化", "交易", "T0日数"))
    print("-" * 96)
    for r in out:
        print("%-26s %+7.2f%% %7.2f %7.1f%% %+7.2fpp %6d %7s"
              % (r["tag"], r["annual"] * 100, r["sharpe"], r["mdd"] * 100,
                 (r["annual"] - base["annual"]) * 100, r["n_trades"],
                 r.get("tier_dist", {}).get(0, 0)))

    # ---- 落报告（只读产物）----
    stamp = time.strftime("%Y%m%d-%H%M%S")
    outdir = os.path.join(PROJ, "results")
    if not os.path.isdir(outdir):
        os.makedirs(outdir)
    jp = os.path.join(outdir, "tier_gate_threshold_validation_%s.json" % stamp)
    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"generated_at": stamp, "slip": args.slip,
                   "window": [str(dates[0].date()), str(dates[-1].date())],
                   "n_days": len(dates), "results": out}, f,
                  ensure_ascii=False, indent=2, default=str)
    print("\n[OUT] %s" % jp)
    print("[OUT] 耗时 %.0fs" % (time.time() - t0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
