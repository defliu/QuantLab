# -*- coding: utf-8 -*-
"""风格轮动：样本外 / 滚动 / 收益归因 / 相关性"""
import numpy as np
import pandas as pd
from replicate import build, backtest, run
from analyze import backtest_exec, metrics

data = run()
close = data["close"]


def m(nav):
    return metrics(nav, nav.index)


w = build(data, 20, 0.01, "A")
nav = backtest_exec(data, w)

print("=" * 70)
print("[A] 剔除 2013-2015 创业板泡沫后")
for start in ["2015-07-01", "2016-01-01", "2019-01-01", "2021-01-01"]:
    sub = nav.loc[start:]
    sub = sub / sub.iloc[0]
    mm = m(sub)
    print("  %s 起: CAGR=%5.1f%%  MDD=%6.1f%%  Sharpe=%.2f" % (
        start, mm["CAGR"] * 100, mm["MDD"] * 100, mm["Sharpe"]))
    for nm, s in [("SH50", close["SH50"]), ("CYB", close["CYB"])]:
        ss = s.loc[start:]; ss = ss / ss.iloc[0]
        yrs = (ss.index[-1] - ss.index[0]).days / 365.25
        print("      %-5s CAGR=%5.1f%%  MDD=%6.1f%%" % (
            nm, (ss.iloc[-1] ** (1 / yrs) - 1) * 100, (ss / ss.cummax() - 1).min() * 100))

print("=" * 70)
print("[B] 滚动 3 年（756交易日）收益分布")
r3 = nav.pct_change(756).dropna()
print("  样本 %d 个日度起点" % len(r3))
print("  正收益占比 %.1f%%   中位 %+.1f%%   最差 %+.1f%%   最好 %+.1f%%" % (
    (r3 > 0).mean() * 100, r3.median() * 100, r3.min() * 100, r3.max() * 100))

print("=" * 70)
print("[C] 走查式参数选择（每年用过去3年最优N，应用到下一年，r=1%）")
all_nav = {}
for n in [10, 15, 20, 25, 30, 40, 60]:
    all_nav[n] = backtest_exec(data, build(data, n, 0.01, "A"))
years = range(2016, 2026)
chain = [1.0]
labels = []
for y in years:
    tr_start = "%d-01-01" % (y - 3)
    tr_end = "%d-12-31" % (y - 1)
    best_n, best = None, -9
    for n in all_nav:
        s = all_nav[n].loc[tr_start:tr_end]
        if len(s) < 200:
            continue
        c = (s.iloc[-1] / s.iloc[0]) ** (365.25 / max((s.index[-1] - s.index[0]).days, 1)) - 1
        if c > best:
            best, best_n = c, n
    seg = all_nav[best_n].loc["%d-01-01" % y:"%d-12-31" % y]
    if len(seg) < 50:
        continue
    ret = seg.iloc[-1] / seg.iloc[0] - 1
    chain.append(chain[-1] * (1 + ret))
    labels.append((y, best_n, ret))
    print("  %d 选中 N=%-3d 当年 %+6.1f%%" % (y, best_n, ret * 100))
wf_total = chain[-1]
yrs = len(labels)
print("  走查累计 %+.1f%%  折合年化 %+.1f%%" % ((wf_total - 1) * 100, ((wf_total ** (1 / yrs)) - 1) * 100))

print("=" * 70)
print("[D] 相关性（日收益，全区间）")
sr = nav.pct_change().dropna()
for nm, s in [("SH50", close["SH50"]), ("CYB", close["CYB"])]:
    rr = s.pct_change().reindex(sr.index).dropna()
    print("  %-5s corr=%.2f  beta=%.2f" % (
        nm, sr.corr(rr), np.cov(sr, rr)[0, 1] / np.var(rr)))
print("  持仓分布：上证50 %.0f%% 天 / 创业板 %.0f%% 天 / 空仓 %.0f%% 天" % (
    (w["SH50"] > 0).mean() * 100, (w["CYB"] > 0).mean() * 100, (w.sum(axis=1) == 0).mean() * 100))

print("=" * 70)
print("[E] 若组合中只给 x% 权重（其余按 2% 现金），对总组合的贡献")
for x in [0.05, 0.10, 0.20, 0.30]:
    port = x * sr + (1 - x) * (0.02 / 252)
    nv = (1 + port).cumprod()
    mm = m(nv)
    print("  权重%2.0f%%: CAGR=%4.1f%%  MDD=%5.1f%%  Sharpe=%.2f" % (
        x * 100, mm["CAGR"] * 100, mm["MDD"] * 100, mm["Sharpe"]))

print("=" * 70)
print("[F] 每年交易次数/换手")
yr_trades = {}
pos = w.sum(axis=1)
switch = (pos.diff().abs() > 0)
sw = switch.groupby(switch.index.year).sum()
print("  ", "  ".join("%d:%d" % (y, c) for y, c in sw.items()))
print("  平均 %.1f 次/年，单边成本 3bp → 年成本约 %.1f bp" % (sw.mean(), sw.mean() * 3))
