# -*- coding: utf-8 -*-
"""补充实验：加市场趋势闸（沪深300 MA200）后的效果，用于落地形态建议。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import pandas as pd
from replicate import run, build, backtest

OUT = os.path.dirname(os.path.abspath(__file__))

def load_hs300():
    p = "D:/astock/index/index_daily/000300.SH.parquet"
    df = pd.read_parquet(p)
    for c in ("trade_date", "date"):
        if c in df.columns:
            df[c] = pd.to_datetime(df[c].astype(str))
            df = df.set_index(c)
            break
    df = df.sort_index()
    return df

def stats(res):
    nav = (res["nav"] if isinstance(res, dict) else res).dropna()
    yrs = (nav.index[-1] - nav.index[0]).days / 365.25
    total = nav.iloc[-1] / nav.iloc[0] - 1
    cagr = (1 + total) ** (1 / yrs) - 1
    ret = nav.pct_change().dropna()
    dd = nav / nav.cummax() - 1
    mdd = dd.min()
    sharpe = ret.mean() / ret.std() * np.sqrt(252) if ret.std() > 0 else 0
    # 最长水下期
    peak = nav.cummax()
    under = (nav < peak)
    longest = 0
    cur = 0
    for v in under.values:
        cur = cur + 1 if v else 0
        longest = max(longest, cur)
    return dict(cagr=cagr, mdd=mdd, sharpe=sharpe, vol=ret.std() * np.sqrt(252),
                total=total, max_under_years=longest / 252.0)

def main():
    sig = run()
    hs = load_hs300()
    hs_close = hs["close"] if "close" in hs.columns else hs["收盘价"]
    ma200 = hs_close.rolling(200).mean()
    gate = (hs_close > ma200)  # True = 允许持仓

    rows = []
    for n, r in [(20, 0.01), (20, 0.0), (20, 0.02)]:
        w = build(sig, n, r, "A")
        for use_gate in (False, True):
            ww = w.copy()
            if use_gate:
                g = gate.reindex(ww.index).ffill().fillna(False)
                cond = pd.DataFrame(
                    np.repeat(g.values[:, None], ww.shape[1], axis=1),
                    index=ww.index, columns=ww.columns)
                # 闸关闭时清空持仓（信号层执行，次开成交由 backtest 处理）
                ww = ww.where(cond, 0.0)
            nav = backtest(sig, ww)
            s = stats(nav)
            s.update(dict(N=n, r=r, gate=use_gate))
            rows.append(s)

    df = pd.DataFrame(rows)[["N", "r", "gate", "cagr", "mdd", "sharpe", "vol", "max_under_years"]]
    df.to_csv(os.path.join(OUT, "gate.csv"), index=False, encoding="utf-8-sig")

    def pct(x):
        return "{:+.1f}%".format(x * 100)

    print("N   r     MA200闸 | CAGR     MDD      Sharpe  最长水下(年)")
    for _, x in df.iterrows():
        print("{:<3} {:<5} {:<7} | {:>7} {:>8} {:>7} {:>10.2f}".format(
            int(x["N"]), "{:.0f}%".format(x["r"] * 100), "ON" if x["gate"] else "OFF",
            pct(x["cagr"]), pct(x["mdd"]), "{:.2f}".format(x["sharpe"]), x["max_under_years"]))

if __name__ == "__main__":
    main()
