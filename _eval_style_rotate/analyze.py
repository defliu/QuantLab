# -*- coding: utf-8 -*-
"""风格轮动：参数平台 / 分段 / 成本 / 执行方式 / ETF 实盘口径"""
import os
import numpy as np
import pandas as pd
from replicate import load_index, build, backtest, run

OUT = os.path.dirname(os.path.abspath(__file__))


def metrics(nav, idx):
    ret = nav.pct_change().fillna(0)
    yrs = (idx[-1] - idx[0]).days / 365.25
    return dict(
        CAGR=nav.iloc[-1] ** (1 / yrs) - 1,
        MDD=(nav / nav.cummax() - 1).min(),
        Vol=ret.std() * np.sqrt(252),
        Sharpe=ret.mean() / ret.std() * np.sqrt(252) if ret.std() > 0 else np.nan,
        Total=nav.iloc[-1] - 1,
    )


def backtest_exec(data, w, cost=0.0003, cash_yield=0.01, exec_mode="next_open"):
    """exec_mode: next_open(次日开盘) / same_close(当日收盘，Excel 常见做法)"""
    c, o = data["close"], data["open"]
    cash_d = (1 + cash_yield) ** (1 / 252.0) - 1
    nav = [1.0]
    pos_prev = np.zeros(2)
    for t in range(1, len(c)):
        tgt = w.iloc[t - 1].values if exec_mode == "next_open" else w.iloc[t].values
        gap = (o.iloc[t].values / c.iloc[t - 1].values - 1.0)
        intra = (c.iloc[t].values / o.iloc[t].values - 1.0)
        cash_w = 1.0 - tgt.sum()
        r = (pos_prev * gap).sum() + (tgt * intra).sum() + cash_w * cash_d
        to = np.abs(tgt - pos_prev).sum()
        r -= to * cost
        pos_prev = tgt
        nav.append(nav[-1] * (1 + r))
    return pd.Series(nav, index=c.index)


def yearly(nav):
    y = nav.resample("YE").last()
    prev = nav.resample("YE").last().shift(1)
    prev.iloc[0] = nav.iloc[0]
    return (y / prev - 1)


if __name__ == "__main__":
    data = run()
    close = data["close"]
    print("=" * 78)
    print("[1] 参数平台：r=1%，N 细分（mode A，次日开盘执行）")
    rows = []
    for n in [5, 10, 15, 20, 25, 30, 40, 50, 60, 90, 120]:
        for r in [0.0, 0.01, 0.02]:
            res = backtest(data, build(data, n, r, "A"))
            rows.append(dict(N=n, r=r, CAGR=res["cagr"] * 100, MDD=res["mdd"] * 100,
                             Sharpe=res["sharpe"], Expo=res["exposure"] * 100, Trades=res["trades"]))
    df = pd.DataFrame(rows)
    print(df.pivot(index="N", columns="r", values="CAGR").round(1).to_string())
    print("\nMDD%:")
    print(df.pivot(index="N", columns="r", values="MDD").round(1).to_string())
    print("\nSharpe:")
    print(df.pivot(index="N", columns="r", values="Sharpe").round(2).to_string())

    print("=" * 78)
    print("[2] 执行方式与成本敏感性（N=20, r=1%）")
    w = build(data, 20, 0.01, "A")
    for em in ["next_open", "same_close"]:
        for cst in [0.0, 0.0003, 0.0005, 0.001]:
            nav = backtest_exec(data, w, cost=cst, exec_mode=em)
            m = metrics(nav, close.index)
            print("exec=%-10s cost=%.1fbp  CAGR=%5.1f%%  MDD=%6.1f%%  Sharpe=%.2f  Total=%7.1f%%" % (
                em, cst * 10000, m["CAGR"] * 100, m["MDD"] * 100, m["Sharpe"], m["Total"] * 100))

    print("=" * 78)
    print("[3] 分段表现（N=20, r=1%，次日开盘）")
    nav = backtest_exec(data, w)
    segs = [("2013-01", "2015-06", "创业板大牛"), ("2015-06", "2016-06", "股灾"),
            ("2016-06", "2018-12", "价值/大盘"), ("2019-01", "2021-12", "成长回归"),
            ("2022-01", "2024-08", "价值红利"), ("2024-09", "2026-09", "近两年")]
    for s, e, tag in segs:
        sub = nav.loc[s:e]
        if len(sub) < 20:
            continue
        m = metrics(sub / sub.iloc[0], sub.index)
        b50 = close["SH50"].loc[s:e]; bcy = close["CYB"].loc[s:e]
        r50 = b50.iloc[-1] / b50.iloc[0] - 1
        rcy = bcy.iloc[-1] / bcy.iloc[0] - 1
        print("%-20s %s~%s  策略%+7.1f%%  上证50 %+7.1f%%  创业板 %+7.1f%%  MDD %5.1f%%" % (
            tag, s, e, (sub.iloc[-1] / sub.iloc[0] - 1) * 100, r50 * 100, rcy * 100, m["MDD"] * 100))

    print("=" * 78)
    print("[4] 年度收益")
    yn = yearly(nav)
    print("策略:", "  ".join("%d:%+.1f%%" % (d.year, v * 100) for d, v in yn.items() if not np.isnan(v)))

    print("=" * 78)
    print("[5] 基准与简单对比（同区间 2013-01~2026-09）")
    yrs = (close.index[-1] - close.index[0]).days / 365.25
    for nm, series in [("上证50 B&H", close["SH50"]), ("创业板 B&H", close["CYB"]),
                       ("50/50 月再平衡", None)]:
        if nm == "50/50 月再平衡":
            r = close.pct_change().fillna(0)
            # 月末再平衡近似：每日等权漂移，月首重置
            wts = pd.DataFrame(0.5, index=close.index, columns=close.columns)
            port = (wts * r).sum(axis=1)
            port = port.loc[close.index]
            nv2 = (1 + port).cumprod()
        else:
            nv2 = series / series.iloc[0]
        m = metrics(nv2, close.index)
        print("%-16s CAGR=%5.1f%%  MDD=%6.1f%%  Vol=%5.1f%%  Sharpe=%.2f" % (
            nm, m["CAGR"] * 100, m["MDD"] * 100, m["Vol"] * 100, m["Sharpe"]))

    print("=" * 78)
    print("[6] 回撤持续期（N=20, r=1%）")
    running = nav.cummax()
    dd = nav / running - 1
    in_dd = dd < -1e-9
    groups = (in_dd != in_dd.shift()).cumsum()
    worst = []
    for g, s in dd.groupby(groups):
        if in_dd.loc[s.index].iloc[0]:
            worst.append((s.index[0], s.index[-1], s.min(), len(s)))
    worst.sort(key=lambda x: x[2])
    for st, en, mn, days in worst[:3]:
        print("  %s -> %s  最低%.1f%%  持续%d个交易日(%.1f年)" % (
            st.date(), en.date(), mn * 100, days, days / 242))

    print("=" * 78)
    print("[7] ETF 实盘口径（510050 / 159915，含分红前复权 vs 指数）")
    etf = pd.read_parquet(r"D:/astock/etf/etf_daily.parquet")
    etf = etf[etf["ts_code"].isin(["510050.SH", "159915.SZ"])].copy()
    etf["trade_date"] = pd.to_datetime(etf["trade_date"])
    piv = etf.pivot(index="trade_date", columns="ts_code", values="close")
    piv = piv.loc["2013-01-01":"2026-09-30"]
    # 前复权（用 adj_factor 归一到最新）
    adj = etf.pivot(index="trade_date", columns="ts_code", values="adj_factor")
    adj = adj.loc[piv.index]
    adj = adj / adj.iloc[-1]
    tr = piv * adj
    for code in ["510050.SH", "159915.SZ"]:
        s = tr[code].dropna()
        nv = s / s.iloc[0]
        yrs2 = (s.index[-1] - s.index[0]).days / 365.25
        print("  %s 前复权 B&H: CAGR=%5.2f%%  MDD=%6.1f%%  (从 %s)" % (
            code, (nv.iloc[-1] ** (1 / yrs2) - 1) * 100,
            (nv / nv.cummax() - 1).min() * 100, s.index[0].date()))
