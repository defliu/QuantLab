# -*- coding: utf-8 -*-
"""风格轮动（上证50 vs 创业板指）独立复现
文章口径：N日动量、r%过滤、[-r,r]缓冲、单边3bp、逆回购1%、2013-01-01~2026-09-30
"""
import os
import numpy as np
import pandas as pd

IDX = r"D:/astock/index/index_daily"
OUT = os.path.dirname(os.path.abspath(__file__))


def load_index(code):
    df = pd.read_parquet(os.path.join(IDX, code + ".parquet"))
    df = df[["close", "open"]].sort_index()
    df.index = pd.to_datetime(df.index)
    return df


def build(sig, n, r, mode):
    """sig: DataFrame [close, open] for two indices, columns A/B
    mode: 'A' = 持仓直到动量 < -r 才卖（卖出后按排名买入）；'B' = 每日按排名切换，缓冲只挡清仓
    return: target weight DataFrame (0/1 per asset)
    """
    c = sig["close"]
    mom = c / c.shift(n) - 1.0
    A, B = mom.columns[0], mom.columns[1]
    mA, mB = mom[A].values, mom[B].values
    idx = mom.index
    w = pd.DataFrame(0.0, index=idx, columns=[A, B])
    hold = None
    for i in range(len(idx)):
        a, b = mA[i], mB[i]
        if np.isnan(a) or np.isnan(b):
            w.iloc[i] = [0.0, 0.0]
            continue
        top = A if a >= b else B
        mt = max(a, b)
        if hold is None:
            if mt > r:
                hold = top
        else:
            mh = a if hold == A else b
            if mode == "A":
                if mh < -r:
                    hold = top if mt > r else None
            else:  # B: 每日按排名切换；缓冲只决定"持有时不因跌破 r 而卖"
                if mh >= -r:
                    hold = top
                else:
                    hold = top if mt > r else None
        if hold == A:
            w.iloc[i, 0] = 1.0
        elif hold == B:
            w.iloc[i, 1] = 1.0
    return w


def backtest(sig, w, cost=0.0003, cash_yield=0.01):
    """信号在收盘产生，次日开盘调仓：隔夜旧仓 + 日内新仓"""
    c, o = sig["close"], sig["open"]
    cols = list(c.columns)
    cash_d = (1 + cash_yield) ** (1 / 252.0) - 1
    nav = [1.0]
    pos_prev = np.array([0.0, 0.0])
    trades = 0
    turnover = 0.0
    for t in range(1, len(c)):
        prev_w = np.array([0.0, 0.0]) if t == 1 else w.iloc[t - 1].values
        # 实际持仓是"上一日收盘定的目标"，今天开盘调过去
        new_w = w.iloc[t - 1].values
        gap = (o.iloc[t].values / c.iloc[t - 1].values - 1.0)
        intra = (c.iloc[t].values / o.iloc[t].values - 1.0)
        cash_w_prev = 1.0 - pos_prev.sum()
        cash_w_new = 1.0 - new_w.sum()
        r = (pos_prev * gap).sum() + (new_w * intra).sum() + (cash_w_prev + cash_w_new) / 2.0 * cash_d
        to = np.abs(new_w - pos_prev).sum()
        if to > 1e-9:
            trades += 1
            turnover += to
        r -= to * cost
        pos_prev = new_w
        nav.append(nav[-1] * (1 + r))
    nav = pd.Series(nav, index=c.index)
    ret = nav.pct_change().fillna(0)
    years = (c.index[-1] - c.index[0]).days / 365.25
    cagr = nav.iloc[-1] ** (1 / years) - 1
    dd = (nav / nav.cummax() - 1).min()
    vol = ret.std() * np.sqrt(252)
    sharpe = ret.mean() / ret.std() * np.sqrt(252) if ret.std() > 0 else np.nan
    expo = w.sum(axis=1).mean()
    return dict(nav=nav, cagr=cagr, mdd=dd, vol=vol, sharpe=sharpe, total=nav.iloc[-1] - 1,
                trades=trades, turnover=turnover, exposure=expo)


def run(start="2013-01-01", end="2026-09-30"):
    a = load_index("000016.SH")
    b = load_index("399006.SZ")
    sig = a.join(b, lsuffix="_50", rsuffix="_cyb", how="inner")
    sig = sig.loc[start:end]
    sig.columns = ["close_50", "open_50", "close_cyb", "open_cyb"]
    sig = sig[["close_50", "close_cyb", "open_50", "open_cyb"]]
    close = sig[["close_50", "close_cyb"]].copy()
    close.columns = ["SH50", "CYB"]
    op = sig[["open_50", "open_cyb"]].copy()
    op.columns = ["SH50", "CYB"]
    data = pd.concat({"close": close, "open": op}, axis=1)
    return data


if __name__ == "__main__":
    data = run()
    close = data["close"]
    print("区间:", close.index[0].date(), "->", close.index[-1].date(), "交易日:", len(close))
    # 基准
    for name in ["SH50", "CYB"]:
        nv = close[name] / close[name].iloc[0]
        yrs = (close.index[-1] - close.index[0]).days / 365.25
        print("B&H %-5s CAGR=%6.2f%%  MDD=%7.2f%%  Sharpe=%5.2f" % (
            name, (nv.iloc[-1] ** (1 / yrs) - 1) * 100,
            (nv / nv.cummax() - 1).min() * 100,
            nv.pct_change().mean() / nv.pct_change().std() * np.sqrt(252)))
    print()
    rows = []
    for mode in ["A", "B"]:
        for n in [10, 20, 40, 60]:
            for r in [0.0, 0.01, 0.02, 0.03, 0.05]:
                w = build(data, n, r, mode)
                res = backtest(data, w)
                rows.append(dict(mode=mode, N=n, r=r, CAGR=res["cagr"], MDD=res["mdd"],
                                 Vol=res["vol"], Sharpe=res["sharpe"], Total=res["total"],
                                 Trades=res["trades"], Expo=res["exposure"]))
    df = pd.DataFrame(rows)
    df.to_csv(os.path.join(OUT, "grid.csv"), index=False, encoding="utf-8-sig")
    print("文章目标: 总收益1043.3% 年化19.4% MDD38.8% 夏普0.91 标准差23.3%")
    print(df.sort_values("CAGR", ascending=False).head(15).to_string(
        index=False, float_format=lambda x: "%.3f" % x))
