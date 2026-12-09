# -*- coding: utf-8 -*-
"""隔夜套利法（杨永兴）验证 —— 阶段一、二：日线预筛 + 分钟线 as-of 指标。

只读 D:/astock；中间产物写到 --out 目录（不要放 D 盘，D 盘余量不足）。
本脚本只产出「股票-日 × 信号 bar」的长表，含逐 bar 的 as-of 指标与八条标准的
通过标记，不算收益。收益、成本、walk-forward 在 verify_overnight_p3.py。

时间戳语义（已核）：5 分钟线 trade_time 是 bar 结束时间；09:30 是集合竞价，
15:00 是 14:56～15:00 的收盘 bar。信号在已完成的 bar t 上确认，成交用 bar t+1 的 open。

口径（owner 2026-12-02 拍板）：
  第 3 条  收盘封住涨停，不含当天，往前 20 个交易日（主）/ 盘中触板就算（对照）
  第 5 条  流通股本换手 5%～10%（主）/ 自由流通股本（对照）
  第 6 条  总市值 50～200 亿（主）/ 流通市值（对照）
  第 7 条  尾盘 30 分钟不破均价线且强于大盘（主）/ 全天收盘价不破均价线（对照）
  第 8 条  前一根 bar 创日内新高，当前 bar 回踩到均价线附近（0.3% 内）且不破

实现纪律：所有掩码在同一张排序后的表上算；表间只按显式键 (ts_code, trade_date) 合并。
"""
import argparse
import os
import sys
import time

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

sys.stdout.reconfigure(errors="replace")

DAILY = r"D:/astock/daily/stock_daily.parquet"
MIN5 = r"D:/astock/min_5min"
IDX1 = r"D:/astock/index/index_1min"
MAIN = ("000", "001", "002", "003", "600", "601", "603", "605")

# 宽松日线预筛。已验证（2025 年 15670 个股票日）：14:30 值落在策略区间内的，收盘值不出此界。
WIDE_PCT = (1.0, 7.5)
WIDE_TO = (3.0, 14.0)
WIDE_MV = (35e4, 280e4)        # 万元
WIDE_VR_MIN = 0.7

PCT_BAND = (3.0, 5.0)
TO_BAND = (5.0, 10.0)
MV_BAND = (50e4, 200e4)        # 万元
MIN_LISTED_DAYS = 60
NEAR_VWAP = 0.003              # 第 8 条「回踩到均价线附近」的距离
VR_LOOKBACK = 5                # 量比分母：前 5 个交易日同一时刻

SIGNAL_BARS = ["14:30", "14:35", "14:40", "14:45", "14:50"]   # 14:50 的信号用 15:00 bar 的 open 成交
BENCH = "000001.SH"            # 上证指数，第 7 条「强于大盘」的参照


def load_daily(start, end):
    pf = pq.ParquetFile(DAILY)
    cols = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "pct_chg", "up_limit", "down_limit",
            "turnover_rate", "turnover_rate_f", "volume_ratio", "total_mv", "circ_mv", "float_share", "free_share",
            "is_st", "listed_days", "adj_factor", "vol"]
    parts = []
    for k in range(pf.metadata.num_row_groups):
        t = pf.read_row_group(k, columns=cols).to_pandas().reset_index()
        parts.append(t[(t["trade_date"] >= start) & (t["trade_date"] <= end)])
    df = pd.concat(parts, ignore_index=True)
    df = df[df["ts_code"].str[:3].isin(MAIN)]
    return df.sort_values(["ts_code", "trade_date"], kind="mergesort").reset_index(drop=True)


def add_daily_fields(df):
    """同一张有序表上：20 日涨停窗口（两种读法）+ 次日字段。groupby(ts_code)+shift，不按行号对齐。"""
    g = df.groupby("ts_code", sort=False)
    lu_close = (df["close"] >= df["up_limit"] - 1e-6).astype(float)
    lu_touch = (df["high"] >= df["up_limit"] - 1e-6).astype(float)
    for name, s in (("lu20_close", lu_close), ("lu20_touch", lu_touch)):
        df[name] = (s.groupby(df["ts_code"].values, sort=False)
                    .transform(lambda x: x.rolling(20, min_periods=1).max().shift(1)).fillna(0).values > 0)
    for c in ("open", "high", "low", "close", "up_limit", "down_limit", "trade_date", "adj_factor"):
        df["n_" + c] = g[c].shift(-1).values
    df["has_next"] = df["n_open"].notna()
    return df


def wide_prescreen(df, start, end):
    m = ((df["trade_date"] >= start) & (df["trade_date"] <= end)
         & (df["pct_chg"] >= WIDE_PCT[0]) & (df["pct_chg"] <= WIDE_PCT[1])
         & (df["total_mv"] >= WIDE_MV[0]) & (df["total_mv"] <= WIDE_MV[1])
         & (df["turnover_rate"] >= WIDE_TO[0]) & (df["turnover_rate"] <= WIDE_TO[1])
         & (df["volume_ratio"] >= WIDE_VR_MIN)
         & (df["is_st"].fillna(0) == 0)
         & (df["listed_days"].fillna(0) >= MIN_LISTED_DAYS)
         & (df["lu20_close"] | df["lu20_touch"]))
    return df[m]


def load_bench():
    """上证指数 1 分钟线：取各信号 bar 结束时刻与 09:35 的收盘。返回两个映射。"""
    b = (pq.read_table(os.path.join(IDX1, BENCH + ".parquet"), columns=["trade_date", "trade_time", "close"])
         .to_pandas().reset_index())
    b["hm"] = b["trade_time"].dt.strftime("%H:%M")
    b = b[b["hm"].isin(SIGNAL_BARS + ["09:35"])]
    at = {(d, h): c for d, h, c in zip(b["trade_date"], b["hm"], b["close"])}
    opn = {d: c for d, h, c in zip(b["trade_date"], b["hm"], b["close"]) if h == "09:35"}
    return opn, at


# 主板一天的 5 分钟网格，直接列出来（已对真实数据核实），不靠算术生成
_GRID_HM = [
    "09:30",                                                              # 集合竞价
    "09:35", "09:40", "09:45", "09:50", "09:55", "10:00", "10:05", "10:10", "10:15",
    "10:20", "10:25", "10:30", "10:35", "10:40", "10:45", "10:50", "10:55", "11:00",
    "11:05", "11:10", "11:15", "11:20", "11:25", "11:30",                # 上午 24 根连续竞价
    "13:05", "13:10", "13:15", "13:20", "13:25", "13:30", "13:35", "13:40", "13:45",
    "13:50", "13:55", "14:00", "14:05", "14:10", "14:15", "14:20", "14:25", "14:30",
    "14:35", "14:40", "14:45", "14:50", "14:55", "15:00",                # 下午 24 根
]
GRID_MIN = np.array([int(h[:2]) * 60 + int(h[3:]) for h in _GRID_HM])
NBARS = len(_GRID_HM)          # 49
assert NBARS == 49 and len(set(_GRID_HM)) == 49, NBARS
assert _GRID_HM[0] == "09:30" and _GRID_HM[25] == "13:05" and _GRID_HM[-1] == "15:00"
assert _GRID_HM[42:47] == SIGNAL_BARS and _GRID_HM[47:49] == ["14:55", "15:00"]   # K_OF 的依据
K_OF = {"14:30": 42, "14:35": 43, "14:40": 44, "14:45": 45, "14:50": 46}
COLS = ("open", "high", "low", "close", "vol", "amount")


def build_one_stock(code, days, bench_open, bench_at, lookback=VR_LOOKBACK, stats=None):
    """一只股票：对 `days` 里的每一天，在每个信号 bar 上算 as-of 指标。

    按天检查网格：某天不是完整的 49 根（按 trade_time 判，不按行数判）就只跳过那一天。
    已知缺口：2026-07-31 起有约 20 个交易日缺 09:30 集合竞价 bar（量并入了 09:35 那根）。
      那些天无法算「相对集合竞价价的涨幅」和完整的 as-of 均价线，所以不产出信号，并在 stats 里计数。
    量比 = 截至该 bar 的累计量 ÷ 前 lookback 个交易日同一 bar 的累计量均值（分钟数相消）。
      分母只取网格完整的日子。
    """
    f = os.path.join(MIN5, code + ".parquet")
    if not os.path.exists(f):
        return []
    m = (pq.read_table(f, columns=["trade_date", "trade_time"] + list(COLS)).to_pandas().reset_index())
    # 「当天第几分钟」的整数：比 strftime 快两个数量级；09:30 = 570
    tt = m["trade_time"].dt
    mins_all = (tt.hour * 60 + tt.minute).to_numpy()
    n = len(m)
    if n == 0:
        return []
    d_all = m["trade_date"].to_numpy()
    # 一天从 09:30 那根开始；用「时间等于 09:30」切天，而不是假设每 49 行一天
    starts = np.flatnonzero(mins_all == GRID_MIN[0])
    ends = np.append(starts[1:], n)
    good_day_date, good_day_idx = [], []
    pos = {}
    for di, (s0, s1) in enumerate(zip(starts, ends)):
        if s1 - s0 != NBARS or not (mins_all[s0:s1] == GRID_MIN).all():
            if stats is not None:
                stats["partial_days"] += 1
                dd = pd.Timestamp(d_all[s0])
                stats.setdefault("partial_from", dd)
                stats["partial_to"] = dd
                stats["partial_dates"].add(dd)
            continue
        pos[pd.Timestamp(d_all[s0])] = len(good_day_idx)
        good_day_idx.append((s0, s1))
        good_day_date.append(d_all[s0])
    if not good_day_idx:
        return []
    ix = np.concatenate([np.arange(s0, s1) for s0, s1 in good_day_idx])
    A = {c: m[c].to_numpy()[ix].reshape(-1, NBARS) for c in COLS}
    D = d_all[ix].reshape(-1, NBARS)[:, 0]

    cv = np.cumsum(A["vol"], axis=1)
    ca = np.cumsum(A["amount"], axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        vwap = np.where(cv > 0, ca / np.where(cv > 0, cv, 1), np.nan)
    high, low, close, opn = A["high"], A["low"], A["close"], A["open"]
    run_high = np.maximum.accumulate(high, axis=1)
    prior_max = np.concatenate((np.full((len(high), 1), -np.inf), run_high[:, :-1]), axis=1)   # 截至前一根 bar 的日内最高
    below_low = low < vwap - 1e-9
    below_close = close < vwap - 1e-9
    prev = np.full_like(cv, np.nan)
    if len(cv) > lookback:
        prev[lookback:] = np.mean(np.stack([cv[i - lookback:i] for i in range(lookback, len(cv))]), axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        vr = np.where(prev > 0, cv / np.where(prev > 0, prev, 1), np.nan)

    out = []
    for dte in days:
        i = pos.get(pd.Timestamp(dte))
        if i is None:
            continue
        b_open = bench_open.get(pd.Timestamp(D[i]))
        for sb, k in K_OF.items():
            c, v, cvk = close[i, k], vwap[i, k], cv[i, k]
            b_now = bench_at.get((pd.Timestamp(D[i]), sb))
            made_new_high = high[i, k - 1] > prior_max[i, k - 1] + 1e-9      # 前一根 bar 严格创出日内新高
            stock_ret = c / close[i, 0] - 1 if close[i, 0] > 0 else np.nan
            out.append(dict(
                ts_code=code, trade_date=pd.Timestamp(D[i]), bar=sb,
                close=c, vwap=v, cv=cvk,
                open_next=opn[i, k + 1], high_next=high[i, k + 1], low_next=low[i, k + 1], amt_next=A["amount"][i, k + 1],
                vr_asof=vr[i, k],
                r7_last30=bool(not below_low[i, k - 5:k].any()) and bool(c >= v - 1e-9),
                r7_allday_close=bool(not below_close[i, 1:k + 1].any()),
                r8_newhigh_prev=bool(made_new_high),
                r8_pullback=bool(made_new_high and abs(c / v - 1) <= NEAR_VWAP and c >= v - 1e-9 and c < high[i, k - 1] - 1e-9),
                stock_ret=stock_ret,
                bench_ret=(b_now / b_open - 1) if (b_now is not None and b_open) else np.nan,
            ))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2025-01-01")
    ap.add_argument("--end", default="2025-12-31")
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit-stocks", type=int, default=0)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    t0 = time.time()

    daily = add_daily_fields(load_daily(pd.Timestamp(a.start) - pd.Timedelta(days=120), a.end))
    print(f"[daily] rows {len(daily)} | stocks {daily['ts_code'].nunique()} | {time.time() - t0:.0f}s", flush=True)
    W = wide_prescreen(daily, a.start, a.end).copy()
    if a.limit_stocks:
        W = W[W["ts_code"].isin(sorted(W["ts_code"].unique())[:a.limit_stocks])]
    print(f"[prescreen] rows {len(W)} | stocks {W['ts_code'].nunique()} | days {W['trade_date'].nunique()}", flush=True)

    bench_open, bench_at = load_bench()
    print(f"[bench] {BENCH} points {len(bench_at)} | last {max(d for d, _ in bench_at).date()}", flush=True)

    rows = []
    gstats = {"partial_days": 0, "partial_dates": set()}
    groups = list(W.groupby("ts_code", sort=True))
    for n, (code, g) in enumerate(groups, 1):
        rows.extend(build_one_stock(code, sorted(g["trade_date"].unique()), bench_open, bench_at, stats=gstats))
        if n % 200 == 0:
            print(f"  [min5] {n}/{len(groups)} stocks | rows {len(rows)} | {time.time() - t0:.0f}s", flush=True)
    B = pd.DataFrame(rows)
    print(f"[min5] rows {len(B)} | stock-days {B.groupby(['ts_code', 'trade_date']).ngroups} | {time.time() - t0:.0f}s", flush=True)
    pd_days = sorted(gstats["partial_dates"])
    print(f"[min5] days skipped for an incomplete 49-bar grid: {gstats['partial_days']} stock-days"
          + (f" | distinct dates {len(pd_days)} | {pd_days[0].date()} .. {pd_days[-1].date()}" if pd_days else ""), flush=True)

    keep = ["ts_code", "trade_date", "pre_close", "float_share", "free_share", "total_mv", "circ_mv", "up_limit",
            "turnover_rate", "turnover_rate_f", "volume_ratio", "pct_chg",
            "lu20_close", "lu20_touch",
            "n_open", "n_high", "n_low", "n_close", "n_up_limit", "n_down_limit", "n_trade_date", "n_adj_factor",
            "adj_factor", "has_next"]
    B = B.merge(W[keep], on=["ts_code", "trade_date"], how="left", validate="many_to_one")
    assert B["pre_close"].notna().all(), "merge on (ts_code, trade_date) lost rows"

    B["pct_asof"] = (B["close"] / B["pre_close"] - 1) * 100
    B["to_asof"] = B["cv"] / (B["float_share"] * 1e4) * 100
    B["tof_asof"] = B["cv"] / (B["free_share"] * 1e4) * 100
    B["at_up_limit"] = B["close"] >= B["up_limit"] - 1e-6            # 信号 bar 收盘已封板：买不进
    B["next_at_up"] = B["open_next"] >= B["up_limit"] - 1e-6         # 成交 bar 开盘即涨停：买不进
    B["stronger"] = B["bench_ret"].notna() & (B["stock_ret"] > B["bench_ret"])

    # 不变量
    assert (B["bar"].isin(SIGNAL_BARS)).all()
    assert B["open_next"].notna().all(), "missing fill-bar open"
    assert len(B) == 5 * B.groupby(["ts_code", "trade_date"]).ngroups, "not exactly 5 signal bars per stock-day"

    s = B[B["bar"] == "14:30"]
    print("\n== as-of vs close-of-day, at the 14:30 bar ==")
    print(f"  pct      as-of in band {((s['pct_asof'] >= 3) & (s['pct_asof'] <= 5)).mean():.1%} | close-of-day in band {((s['pct_chg'] >= 3) & (s['pct_chg'] <= 5)).mean():.1%}")
    print(f"  turnover as-of in band {((s['to_asof'] >= 5) & (s['to_asof'] <= 10)).mean():.1%} | close-of-day in band {((s['turnover_rate'] >= 5) & (s['turnover_rate'] <= 10)).mean():.1%}")
    print(f"  as-of turnover / close-of-day turnover: median {(s['to_asof'] / s['turnover_rate']).median():.3f}")
    print(f"  volume ratio: as-of median {s['vr_asof'].median():.2f} | close-of-day median {s['volume_ratio'].median():.2f} | as-of > 1: {(s['vr_asof'] > 1).mean():.1%}")
    print(f"  bench coverage (stock_ret and bench_ret both known): {s['bench_ret'].notna().mean():.1%}")
    print("\n== each rule on its own, at 14:30 ==")
    for nm, m in (("2 pct 3-5", (s["pct_asof"] >= 3) & (s["pct_asof"] <= 5)),
                  ("3 lu20 close / touch", s["lu20_close"]),
                  ("4 vr>1 (as-of)", s["vr_asof"] > 1),
                  ("5 turnover 5-10", (s["to_asof"] >= 5) & (s["to_asof"] <= 10)),
                  ("6 total mv", (s["total_mv"] >= 50e4) & (s["total_mv"] <= 200e4)),
                  ("7 last-30 strict", s["r7_last30"]),
                  ("7 all-day close", s["r7_allday_close"]),
                  ("7 stronger than bench", s["stronger"]),
                  ("8 new high prev bar", s["r8_newhigh_prev"]),
                  ("8 pullback to vwap", s["r8_pullback"])):
        print(f"  {nm:<24} {m.mean() * 100:6.1f}%")

    B.to_parquet(os.path.join(a.out, "bars.parquet"), index=False)
    print(f"\n[done] wrote {os.path.join(a.out, 'bars.parquet')} | {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
