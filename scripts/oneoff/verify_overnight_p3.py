# -*- coding: utf-8 -*-
"""隔夜套利法（杨永兴）验证 —— 阶段三：收益、成本、卖法对比。

输入：阶段二的 bars.parquet（「股票-日 × 信号 bar」长表，由 verify_overnight_p12.py 产出）。
只读 D:/astock；输出写到 --out 目录（不放 D 盘）。

口径（owner 2026-12-02 拍板，item 45 e423 / e431）：
  选股    第 2～7 条；第 8 条只作分层标记，不作过滤器
  读法    四项各有两种读法，2^4 = 16 种组合全跑；再乘「强于大盘」两种读法 = 32 种，并排报
          主口径 = 尾盘 30 分钟不破 / 收盘封住涨停 / 总市值 / 流通股本 / 个股涨幅超过上证同期（owner 2026-12-02 定）
          对照读法 = 盘中触板 / 流通市值 / 自由流通股本 / 全天收盘不破 / 大盘跌的日子它还在涨
  成交    信号在已完成的 5 分钟 bar 上确认，成交用下一根 bar 的 open
          一个股票-日只做第一根通过的 bar
  卖出    open   次日开盘价（主口径，最保守）
          trail  冲高回落 2%：在已完成的 5 分钟 bar（09:35 / 09:40 / 09:45）收盘时，收盘价相对「开盘后截至该 bar
                 的最高 high」回落 >= 2% -> 下一根 bar 的 open 成交；都没触发 -> 09:50 bar 的 open
                 只在有成交的 bar 上判断；成交 bar 成交量为 0 时是占位价，不算可成交
          high30 开盘后 30 分钟（09:30～10:00，7 根 bar）的最高价（乐观上界，不可实现，只作参照），只取有成交的 bar
  成本    佣金 0.0002（最低 5 元）、印花税 0.0005 仅卖出、过户费 0.00001 双边；滑点 0.05% / 0.1% / 0.2% 三档
  可成交  买入：成交 bar 的 open 已在涨停价 -> 买不进，剔除并计数
          卖出：成交价在涨停价 -> 卖不掉（一字板），剔除并单列；在跌停价 -> 同样卖不掉
  收益    用 adj_factor 调整

收益率口径：收益率是价格之比减成本率，与仓位大小无关；只有「最低佣金 5 元」要按单笔仓位折成比率，
          所以对单笔仓位 2.5 万 / 5 万 / 10 万三档各算一遍（哪档算主口径待 owner 确认，item 45）。
参与率上限（成交 bar 成交额的 1%）只用来报「该档仓位能买满的比例」，不进收益率。
"""
import argparse
import itertools
import os
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

sys.stdout.reconfigure(errors="replace")

COMM_RATE, COMM_MIN, STAMP_RATE, TRANS_RATE = 0.0002, 5.0, 0.0005, 0.00001
SLIPPAGE = (0.0005, 0.001, 0.002)      # 单边滑点三档
# 单笔仓位（元）三档。仓位只影响「最低佣金 5 元」折成的比率。
# 哪一档算主口径是 owner 的决定（item 45，2026-12-02 已问，待答）；答复前汇总对三档各出一遍，不预设主档。
CAPITALS = (25000.0, 50000.0, 100000.0)
CAPITAL_MAIN = None        # owner 确认后填 25000.0 / 50000.0 / 100000.0
OOS_START = pd.Timestamp("2023-01-01")   # 样本外起点（owner 拍板：样本外 2023 年起，只跑一次）
PARTICIPATION = 0.01        # 成交额参与率上限
key = ["ts_code", "trade_date"]
MIN5 = r"D:/astock/min_5min"
BAR_ORDER = ["14:30", "14:35", "14:40", "14:45", "14:50"]
SELL_BARS = ["09:30", "09:35", "09:40", "09:45", "09:50", "09:55", "10:00"]   # 次日早盘的 5 分钟 bar（结束时间）
K_TIMEOUT = 4                     # 冲高回落没触发时，用 09:50 bar 的 open 成交
K_HI30 = 7                        # 上界 = 09:30～10:00 七根 bar 的最高价（开盘后 30 分钟）
TRAIL = 0.02                # 冲高回落阈值
SELLS = ("open", "trail", "high30")
KEEP = (key + ["bar", "open_next", "amt_next", "adj_factor", "n_adj_factor", "has_next", "up_limit",
               "n_up_limit", "n_down_limit", "n_trade_date", "px_open", "px_trail", "px_high30", "trail_trig", "trail_traded",
               "high30_from_open", "morning_suspended_bars", "n_open", "n_high", "cost_pct",
               "slip_cost", "capital", "cap_amt", "fill_frac", "buy_blocked",
               "close", "vwap", "pct_asof", "vr_asof", "stock_ret", "bench_ret", "total_mv", "r7_last30", "r8_pullback"]
        + ["gross_" + h for h in SELLS] + ["net_" + h for h in SELLS] + ["ok_" + h for h in SELLS]
        + ["reading", "is_main", "slip"])     # trades.parquet 只留这些列：同一读法要存 9 份（3 档仓位 x 3 档滑点）


# ---------------------------------------------------------------- 选股

def build_trades(B, mv_col, to_col, lu_col, r7_col, stronger="A"):
    """16 种读法之一的逐笔交易：每个股票-日只取第一根通过第 2～7 条的 bar。

    stronger：「强于大盘」的读法。A = 个股 09:30 到信号 bar 的涨幅 > 上证同期（主口径，阶段二的 stronger 列）；
              B = 上证同期为跌时个股涨幅 > 0，上证为涨时不设限（对照，owner 2026-12-02 定）。
    """
    r2 = (B["pct_asof"] >= 3) & (B["pct_asof"] <= 5)
    r4 = B["vr_asof"] > 1
    r5 = (B[to_col] >= 5) & (B[to_col] <= 10)
    r6 = (B[mv_col] >= 50e4) & (B[mv_col] <= 200e4)
    if stronger == "A":
        s7 = B["stronger"]
    elif stronger == "B":
        s7 = ~(B["bench_ret"] < 0) | (B["stock_ret"] > 0)
    else:
        raise ValueError(stronger)
    p = r2 & B[lu_col] & r4 & r5 & r6 & B[r7_col] & s7 & B["bench_ret"].notna() & B["vr_asof"].notna()
    return B[p].sort_values(key + ["bar_i"]).drop_duplicates(key).copy()


READINGS = dict(
    lu=(("close", "lu20_close"), ("touch", "lu20_touch")),
    mv=(("total", "total_mv"), ("circ", "circ_mv")),
    to=(("float", "to_asof"), ("free", "tof_asof")),
    r7=(("last30", "r7_last30"), ("allday", "r7_allday_close")),
)
MAIN_KEYS = dict(lu="close", mv="total", to="float", r7="last30")


def reading_iter():
    """产出 (名称, 是否主口径, 列名参数)。

    四项读法各两种 = 16 种组合；再乘「强于大盘」两种读法 = 32 种。主口径只有一个。
    """
    for lu, mv, to, r7 in itertools.product(READINGS["lu"], READINGS["mv"], READINGS["to"], READINGS["r7"]):
        for sg in ("A", "B"):
            kw = dict(mv_col=mv[1], to_col=to[1], lu_col=lu[1], r7_col=r7[1], stronger=sg)
            tags = dict(lu=lu[0], mv=mv[0], to=to[0], r7=r7[0])
            nm = "|".join(k + "=" + v for k, v in tags.items()) + "|sg=" + sg
            is_main = tags == MAIN_KEYS and sg == "A"
            yield nm, is_main, kw


# ---------------------------------------------------------------- 次日分钟 bar

def next_day_bars(codes_dates):
    """对每个 (ts_code, 次日)，取次日 09:30～09:50 五根 5 分钟 bar。

    返回 (表, 缺文件的股票日数, 文件里缺该日的股票日数, 当天 bar 不全的股票日数)。
    """
    out, missing_file, missing_day, partial = [], 0, 0, 0
    want = codes_dates.groupby("ts_code")["n_trade_date"].apply(lambda s: set(pd.Timestamp(x) for x in s)).to_dict()
    for code, days in want.items():
        f = os.path.join(MIN5, code + ".parquet")
        if not os.path.exists(f):
            missing_file += len(days)
            continue
        m = (pq.read_table(f, columns=["trade_date", "trade_time", "open", "high", "close", "vol"])
             .to_pandas().reset_index())
        mins = (m["trade_time"].dt.hour * 60 + m["trade_time"].dt.minute).to_numpy()
        dd = m["trade_date"].to_numpy()
        o, h, c, v = (m[x].to_numpy() for x in ("open", "high", "close", "vol"))
        starts = np.append(0, np.flatnonzero(dd[1:] != dd[:-1]) + 1)   # 按日期切天，不依赖 09:30 那根 bar 存在
        ends = np.append(starts[1:], len(m))
        for s, e in zip(starts, ends):
            d = pd.Timestamp(dd[s])
            if d not in days:
                continue
            days.discard(d)
            hm = mins[s:e]
            idx = {b: s + int(np.flatnonzero(hm == v)[0]) for b, v in HM_OF.items() if (hm == v).any()}
            if not all(b in idx for b in SELL_BARS):
                partial += 1
                continue
            r = dict(ts_code=code, n_trade_date=d)
            for b in SELL_BARS:
                r["s_open_" + b] = o[idx[b]]
                r["s_high_" + b] = h[idx[b]]
                r["s_close_" + b] = c[idx[b]]
                r["s_vol_" + b] = v[idx[b]]
            out.append(r)
        missing_day += len(days)
    return pd.DataFrame(out), missing_file, missing_day, partial


HM_OF = {"09:30": 570, "09:35": 575, "09:40": 580, "09:45": 585, "09:50": 590, "09:55": 595, "10:00": 600}


# ---------------------------------------------------------------- 卖法

def sell_prices(T, D):
    """三种卖法的成交价（原始价，未复权）及可成交性。返回带新列的副本。

    trail   冲高回落 2%：在已完成的 bar（09:35 / 09:40 / 09:45）收盘时，close 相对「开盘后截至该 bar 的最高 high」
            回落 >= 2% -> 下一根 bar 的 open 成交；都没触发 -> 09:50 bar 的 open。
            只在有成交的 bar 上判断；成交 bar 成交量为 0 时那个 open 是占位价，不算可成交（trail_traded = False）。
    high30  开盘后 30 分钟（09:30～10:00，7 根 bar）的最高 high，只取有成交的 bar，不可实现的乐观上界。
            早年有「开盘那一笔只记在 1 分钟线、5 分钟 bar 的最高价漏掉它」的日子：上界不应低于开盘价，取两者较大者并标记。
    """
    T = T.merge(D, on=["ts_code", "n_trade_date"], how="left", validate="one_to_one")
    C = T[["s_close_" + b for b in SELL_BARS]].to_numpy(dtype=float)
    O = T[["s_open_" + b for b in SELL_BARS]].to_numpy(dtype=float)
    Hh = T[["s_high_" + b for b in SELL_BARS]].to_numpy(dtype=float)
    V = T[["s_vol_" + b for b in SELL_BARS]].to_numpy(dtype=float)
    opn = T["n_open"].to_numpy(dtype=float)
    n = len(T)
    px = np.full(n, np.nan)
    trig = np.full(n, -1, dtype=int)          # -1 无次日数据；99 = 没触发；否则 = 触发的那根 bar 序号
    traded = np.zeros(n, dtype=bool)
    hi30 = np.full(n, np.nan)
    hi30_from_open = np.zeros(n, dtype=bool)
    n_susp = np.full(n, 0, dtype=int)
    for i in range(n):
        if np.isnan(C[i]).any():
            continue
        has_vol = V[i] > 0
        n_susp[i] = int((~has_vol[1:K_HI30]).sum())
        run = -np.inf
        for j in range(1, K_TIMEOUT):               # 09:35 / 09:40 / 09:45
            if has_vol[j]:
                run = max(run, Hh[i, j])
                if run > 0 and C[i, j] / run - 1 <= -TRAIL:
                    px[i] = O[i, j + 1]               # 下一根 bar 的 open 成交
                    trig[i] = j
                    traded[i] = bool(has_vol[j + 1])
                    break
        if trig[i] < 0:
            px[i] = O[i, K_TIMEOUT]                  # 09:45 收完没触发 -> 09:50 bar 的 open
            trig[i] = 99
            traded[i] = bool(has_vol[K_TIMEOUT])
        win = np.flatnonzero(has_vol[:K_HI30])
        if len(win):
            hi30[i] = float(Hh[i, win].max())
            if hi30[i] < opn[i] - 1e-9:               # 5 分钟 bar 漏记了开盘那一笔
                assert opn[i] <= T["n_high"].to_numpy(dtype=float)[i] + 1e-9, (T["ts_code"].iloc[i], T["n_trade_date"].iloc[i], opn[i], T["n_high"].iloc[i])
                hi30[i] = opn[i]
                hi30_from_open[i] = True
    T["px_trail"] = px
    T["trail_trig"] = trig
    T["trail_traded"] = traded
    T["px_open"] = T["n_open"]                # 日线 open；与 5 分钟线 09:30 bar 的 open 核对过
    T["px_high30"] = hi30
    T["high30_from_open"] = hi30_from_open
    T["morning_suspended_bars"] = n_susp
    return T


# ---------------------------------------------------------------- 收益与可成交

def cost_rate(g, capital):
    """显性成本率（买卖合计）。最低佣金 5 元按单笔仓位 capital 折成比率，所以与仓位有关。"""
    return (np.maximum(capital * COMM_RATE, COMM_MIN) / capital
            + np.maximum(capital * (1 + g) * COMM_RATE, COMM_MIN) / capital
            + TRANS_RATE * (2 + g) + (1 + g) * STAMP_RATE)


def add_returns_inplace(T, slip, capital):
    """在 T 上就地加 gross_/cost_pct/net_/ok_/cap_amt/fill_frac/buy_blocked 各列。"""
    a, na = T["adj_factor"], T["n_adj_factor"]
    buy = T["open_next"]
    up, dn = T["n_up_limit"], T["n_down_limit"]
    g = T["px_open"] * na / (buy * a) - 1
    cost = cost_rate(g, capital)
    T["cost_pct"] = cost
    T["capital"] = capital
    T["slip_cost"] = 2 * slip
    for how in SELLS:
        sell = T["px_" + how]
        T["gross_" + how] = sell * na / (buy * a) - 1
        T["net_" + how] = T["gross_" + how] - cost - 2 * slip
        T["ok_" + how] = (T["has_next"] & sell.notna()
                          & ~(sell >= up - 1e-6) & ~(sell <= dn + 1e-6))
    T.loc[~T["trail_traded"], "ok_trail"] = False      # 成交 bar 没有成交：那个 open 是占位价
    T["cap_amt"] = T["amt_next"] * PARTICIPATION
    T["fill_frac"] = np.minimum(1.0, T["cap_amt"] / capital)
    T["buy_blocked"] = buy >= T["up_limit"] - 1e-6


def stats(x):
    """一组收益（小数）的摘要，百分比。"""
    x = pd.Series(x).dropna()
    if len(x) == 0:
        return dict(n=0)
    w, l = x[x > 0], x[x < 0]
    return dict(n=len(x), mean=x.mean() * 100, median=x.median() * 100, win=(x > 0).mean() * 100,
                avg_win=(w.mean() * 100 if len(w) else np.nan),
                avg_loss=(l.mean() * 100 if len(l) else np.nan),
                pl=(w.mean() / -l.mean() if len(w) and len(l) and l.mean() < 0 else np.nan),
                p5=x.quantile(.05) * 100, p95=x.quantile(.95) * 100, std=x.std() * 100)


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars", required=True, nargs="+")   # 可给多张表（样本内 + 样本外），按行拼接
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 60)
    pd.set_option("display.max_rows", 200)

    B = pd.concat([pd.read_parquet(p) for p in a.bars], ignore_index=True)
    assert not B.duplicated(key + ["bar"]).any(), "duplicate (ts_code, trade_date, bar) across input tables"
    B["bar_i"] = B["bar"].map({b: i for i, b in enumerate(BAR_ORDER)})
    B = B.sort_values(key + ["bar_i"]).reset_index(drop=True)
    print("[bars] rows %d | stock-days %d | dates %d | %s .. %s" % (
        len(B), B.groupby(key).ngroups, B["trade_date"].nunique(),
        B["trade_date"].min().date(), B["trade_date"].max().date()), flush=True)

    sets = {nm: build_trades(B, **kw) for nm, _, kw in reading_iter()}
    U = pd.concat(sets.values()).drop_duplicates(key)
    nd = U[U["has_next"]][["ts_code", "n_trade_date"]].drop_duplicates()
    D, mf, md, part = next_day_bars(nd)
    print("[union] trades %d | needing next-day minute bars %d | got %d | no file %d | date absent %d | partial day %d" % (
        len(U), len(nd), len(D), mf, md, part), flush=True)

    print("[progress] one line per reading, at capital {:,.0f} and slippage 0.1%".format(CAPITALS[0]), flush=True)
    all_T, S = [], []
    for nm, is_main, kw in reading_iter():
        T = sell_prices(sets[nm], D)
        for cap in CAPITALS:
            for slip in SLIPPAGE:
                X = T.copy()
                add_returns_inplace(X, slip, cap)
                X["reading"] = nm
                X["is_main"] = is_main
                X["slip"] = slip
                X["sample"] = np.where(X["trade_date"] >= OOS_START, "OOS", "IS")
                if slip == 0.001 and cap == CAPITALS[0]:
                    all_T.append(X[KEEP])          # 逐笔表只存「第一档仓位 + 中间档滑点」这一版，每笔交易一行；其余档在 summary.csv
                for how in SELLS:
                    for smp, sel in (("ALL", np.ones(len(X), bool)), ("IS", X["sample"] == "IS"), ("OOS", X["sample"] == "OOS")):
                        sub = X.loc[sel]
                        s = stats(sub.loc[sub["ok_" + how], "net_" + how])
                        s.update(reading=nm, sell=how, slip=slip, capital=cap, main=is_main, sample=smp)
                        S.append(s)
        mid = T.copy()                         # 逐行进度：第一档仓位、滑点 0.1%
        add_returns_inplace(mid, 0.001, CAPITALS[0])
        print("  %-58s n=%5d | open: net %+.3f%% win %4.1f%% | trail: net %+.3f%% win %4.1f%% | high30(upper bound): %+.3f%%" % (
            nm, len(mid),
            mid.loc[mid["ok_open"], "net_open"].mean() * 100, (mid.loc[mid["ok_open"], "net_open"] > 0).mean() * 100,
            mid.loc[mid["ok_trail"], "net_trail"].mean() * 100, (mid.loc[mid["ok_trail"], "net_trail"] > 0).mean() * 100,
            mid.loc[mid["ok_trail"], "net_high30"].mean() * 100), flush=True)

    S = pd.DataFrame(S)
    T = pd.concat(all_T, ignore_index=True)
    T.to_parquet(os.path.join(a.out, "trades.parquet"), index=False)
    S.to_csv(os.path.join(a.out, "summary.csv"), index=False, encoding="utf-8-sig")

    # ---- 样本覆盖：哪些日子因为没有指数分钟线而不在样本里 ----
    all_days = np.sort(B["trade_date"].unique())
    covered = B.loc[B["bench_ret"].notna(), "trade_date"].unique()
    dropped = np.setdiff1d(all_days, covered)
    print("\n[coverage] days in the phase-2 table %d | with index minute data %d | dropped for lack of it %d" % (
        len(all_days), len(covered), len(dropped)))
    if len(dropped):
        n_cand_dropped = int(B.loc[B["bench_ret"].isna(), key].drop_duplicates().shape[0])
        print("           dropped days run %s .. %s ; pre-screened stock-days on them %d" % (
            pd.Timestamp(dropped.min()).date(), pd.Timestamp(dropped.max()).date(), n_cand_dropped))
    cover = pd.DataFrame({"trade_date": all_days})
    cover["has_index_minute"] = cover["trade_date"].isin(covered)
    cover.to_csv(os.path.join(a.out, "day_coverage.csv"), index=False, encoding="utf-8-sig")

    # ---- 以下汇总只用主口径选股，滑点 0.1%，仓位 = 逐笔表存的那一档 ----
    # 仓位只改变成本率里「最低佣金」那一项，三档之间的差在 summary.csv 里（逐笔表只存一档）。
    bench = bench_states()
    Y, ST, WF, DL = [], [], [], []
    cap = CAPITALS[0]

    def win_rate(x):
        return (x > 0).mean()

    for cap in CAPITALS[:1]:                    # 只跑第一档（逐笔表里唯一存了的那档）
        assert (T["slip"] == 0.001).all() and (T["capital"] == cap).all()
        M = T[T["is_main"]].copy()
        M["year"] = M["trade_date"].dt.year
        M["sample"] = np.where(M["trade_date"] >= OOS_START, "OOS", "IS")
        M = M.merge(bench, on="trade_date", how="left", validate="many_to_one")
        for how in ("open", "trail"):
            for (yr, oos), g in M.groupby(["year", M["trade_date"] >= OOS_START]):
                s = stats(g.loc[g["ok_" + how], "net_" + how])
                s.update(capital=cap, sell=how, year=int(yr), sample=("OOS" if oos else "IS"), days=g["trade_date"].nunique())
                Y.append(s)
        M["idx_dir"] = np.where(M["idx_pct"].isna(), "na", np.where(M["idx_pct"] >= 0, "idx up", "idx down"))
        M["idx_trend"] = np.where(M["idx_ma20"].isna(), "na", np.where(M["idx_close"] >= M["idx_ma20"], "above MA20", "below MA20"))
        for col in ("idx_dir", "idx_trend"):
            for how in ("open", "trail"):
                for v, g in M.groupby(col):
                    s = stats(g.loc[g["ok_" + how], "net_" + how])
                    s.update(capital=cap, split=col, state=v, sell=how)
                    ST.append(s)
        for how in ("open", "trail"):
            net = M.loc[M["ok_" + how], ["year", "sample", "net_" + how]]
            y = net.groupby(["year", "sample"])["net_" + how].agg(["mean", "count", win_rate])
            y.columns = ["mean", "n", "win"]
            ys = y.reset_index()
            for i in range(1, len(ys)):        # walk-forward：用上一年的扣费均值决定下一年做不做
                prev, cur = ys.iloc[i - 1], ys.iloc[i]
                trade_next = prev["mean"] > 0
                WF.append(dict(capital=cap, sell=how, fit_window=int(prev["year"]), test_window=int(cur["year"]),
                               test_sample=cur["sample"], decision=("trade" if trade_next else "skip"),
                               test_mean=cur["mean"] * 100, test_n=int(cur["n"]),
                               correct=bool((cur["mean"] > 0) == trade_next)))
            d = M[M["ok_" + how]].groupby("trade_date")["net_" + how].mean().sort_index()
            eq = (1 + d).cumprod()
            dd = eq / eq.cummax() - 1
            DL.append(dict(capital=cap, sell=how, trading_days_with_trades=len(d), mean_per_day=d.mean() * 100,
                           win_days=(d > 0).mean() * 100, cum=(eq.iloc[-1] - 1) * 100, max_drawdown=dd.min() * 100,
                           worst_day=d.min() * 100, best_day=d.max() * 100))
    Y, ST, WF, DL = map(pd.DataFrame, (Y, ST, WF, DL))
    for nm, df in (("by_year", Y), ("by_state", ST), ("walk_forward", WF), ("daily_series_summary", DL)):
        df.to_csv(os.path.join(a.out, nm + ".csv"), index=False, encoding="utf-8-sig")

    show = S[(S["slip"] == 0.001) & (S["sell"] != "high30")]
    print("\n== all readings, net after costs, sellable only, slippage 0.1%: mean by reading and capital ==")
    print(show.pivot_table(index="reading", columns=["capital", "sell"], values="mean").round(3).to_string())
    print("\n== count of (reading, capital, sell) cells with a positive mean, slippage 0.1%, realisable sells only ==")
    print("  %d of %d" % (int((show["mean"] > 0).sum()), len(show)))
    print("\n== main reading, by year and sample, capital {:,.0f}, slippage 0.1%, open sell ==".format(cap))
    print(Y[Y["sell"] == "open"][["year", "sample", "n", "days", "mean", "median", "win", "pl"]].round(2).to_string(index=False))
    print("\n[done] wrote " + a.out)


def bench_states():
    """上证指数日线：当日涨跌、收盘、20 日均线（截至当日）。"""
    b = (pq.read_table(r"D:/astock/index/index_daily/000001.SH.parquet",
                       columns=["trade_date", "close", "pct_chg"]).to_pandas().reset_index())
    b["trade_date"] = pd.to_datetime(b["trade_date"])
    b = b.sort_values("trade_date").reset_index(drop=True)
    b["idx_pct"] = b["pct_chg"]
    b["idx_close"] = b["close"]
    b["idx_ma20"] = b["close"].rolling(20, min_periods=20).mean()
    return b[["trade_date", "idx_pct", "idx_close", "idx_ma20"]]


if __name__ == "__main__":
    main()
