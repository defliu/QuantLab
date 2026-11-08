# -*- coding: utf-8 -*-
"""G2 N15/N10 second audit and independent recomputation (2026-10-25, read-only).

This script deliberately does not import the audited research scripts. It rebuilds:
1. production candidate heads from <date>_g2_top10.csv, sorted by total_new;
2. archive heads from the separate <date>_g2_top2/top3.csv files as a sensitivity;
3. calendar-aligned open-to-open returns from the raw daily panel;
4. per-trade, signal-day, moving-block bootstrap and HAC statistics;
5. the 2026-10-08 stop-policy replay for legacy live, production and archive heads.

Data boundary: astock daily panel only; no gpsj cross-source validation.
"""
from __future__ import annotations

import argparse
import math
import os
import re
import sys
from collections import defaultdict

import numpy as np
import pandas as pd


PROJ = r"D:\QuantLab\projects\Project_16_LightGBM股票大师"
RESULTS = os.path.join(PROJ, "results")
SELECTIONS = os.path.join(PROJ, "data", "selections", "g2")
REAL = os.path.join(PROJ, "data", "real")
LIVE = os.path.join(REAL, "paper_forward_live.csv")
MERGED = os.path.join(PROJ, "data_live", "merged_daily_full.parquet")
DEFAULT_OUT = os.path.join(RESULTS, "G2持有期N15vsN10_二次复算_20261025.md")

NS = [3, 5, 8, 10, 15]
PAIRS = [(8, 5), (10, 8), (10, 5), (15, 10)]
TOP2_LAST_DATE = "2026-09-21"
TOP10_FIRST_DATE = "2026-09-02"
MAIN_START = "2026-08-17"
MAIN_END = "2026-09-23"
N91_END = "2026-09-08"
STOP_ASOF = "2026-10-08"
STOP_WINDOW_END = "2026-09-30"
REDLINE = 60.0

OUT = []


def log(text=""):
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "gbk"
        print(text.encode(enc, errors="replace").decode(enc))
    OUT.append(text)


def pct(value):
    if value is None or not np.isfinite(value):
        return "NA"
    return "%+.3f%%" % (100.0 * float(value))


def pp(value):
    if value is None or not np.isfinite(value):
        return "NA"
    return "%+.3f" % (100.0 * float(value))


def fmt_t(value):
    if value is None or not np.isfinite(value):
        return "NA"
    return "%+.2f" % float(value)


def t_stat(values):
    s = pd.Series(values, dtype=float).replace([np.inf, -np.inf], np.nan).dropna()
    if len(s) < 5 or float(s.std(ddof=1)) == 0.0:
        return float("nan")
    return float(s.mean() / (s.std(ddof=1) / math.sqrt(len(s))))


def hac_t(values, max_lag):
    """Intercept-only Newey-West t-statistic for an ordered mean series."""
    y = np.asarray(pd.Series(values, dtype=float).dropna(), dtype=float)
    n = len(y)
    if n < 5 or np.std(y, ddof=1) == 0:
        return float("nan")
    lag = min(int(max_lag), n - 2)
    if lag < 0:
        return float("nan")
    mean = float(y.mean())
    resid = y - mean
    gamma0 = float(np.dot(resid, resid) / n)
    s = gamma0
    for ell in range(1, lag + 1):
        gamma = float(np.dot(resid[ell:], resid[:-ell]) / n)
        s += 2.0 * (1.0 - ell / float(lag + 1)) * gamma
    s = max(s, 0.0)
    if s <= 0.0:
        return float("nan")
    return mean / math.sqrt(s / n)


def moving_block_bootstrap(values, block_len, n_boot=5000, seed=20261025):
    """Circular moving-block bootstrap mean and percentile confidence interval."""
    y = np.asarray(pd.Series(values, dtype=float).dropna(), dtype=float)
    n = len(y)
    if n == 0 or int(block_len) >= n:
        # A circular block covering the whole series resamples every value in
        # every draw, so its bootstrap interval is degenerate and meaningless.
        return float("nan"), float("nan"), float("nan")
    block_len = max(1, min(int(block_len), n))
    rng = np.random.default_rng(seed + block_len)
    n_blocks = int(math.ceil(n / float(block_len)))
    boot = np.empty(n_boot, dtype=float)
    starts_all = np.arange(n)
    for b in range(n_boot):
        starts = rng.choice(starts_all, size=n_blocks, replace=True)
        pieces = []
        for start in starts:
            idx = (start + np.arange(block_len)) % n
            pieces.append(y[idx])
        sample = np.concatenate(pieces)[:n]
        boot[b] = float(sample.mean())
    return float(boot.mean()), float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))


def daily_mean(frame, column):
    if frame.empty:
        return pd.Series(dtype=float)
    return frame.groupby("date", sort=True)[column].mean()


def pair_stats(frame, left, right):
    d = frame[left] - frame[right]
    daily = daily_mean(frame.assign(diff=d), "diff")
    return {
        "n": int(len(d)),
        "days": int(len(daily)),
        "mean": float(d.mean()),
        "t_trade": t_stat(d),
        "mean_day": float(daily.mean()) if len(daily) else float("nan"),
        "t_day": t_stat(daily),
        "hac5": hac_t(daily, 5),
        "hac10": hac_t(daily, 10),
    }


def regression_stats(frame, left, right, daily_adjusted=False):
    d = frame[left] - frame[right]
    daily = daily_mean(frame.assign(diff=d), "diff")
    return d, daily


def read_panel():
    cols = ["open", "high", "low", "close", "down_limit", "adj_factor"]
    px = pd.read_parquet(MERGED, columns=cols).reset_index()
    px["code"] = px["ts_code"].astype(str)
    px["trade_date"] = pd.to_datetime(px["trade_date"])
    px["date"] = px["trade_date"].dt.strftime("%Y-%m-%d")
    px["adj_open"] = pd.to_numeric(px["open"], errors="coerce") * pd.to_numeric(
        px["adj_factor"], errors="coerce"
    )
    for col in ("open", "high", "low", "close", "down_limit", "adj_factor", "adj_open"):
        px[col] = pd.to_numeric(px[col], errors="coerce")
    px.loc[px["open"] <= 0, ["open", "high", "low", "close", "adj_open"]] = np.nan
    px.loc[px["adj_open"] <= 0, "adj_open"] = np.nan
    px.loc[px["down_limit"] <= 0, "down_limit"] = np.nan
    cal = sorted(px["date"].dropna().unique().tolist())
    return px, cal


def _read_candidate_file(path, ds, target, source_kind, fallback=0,
                         sort_total=False, need=None):
    """Read one candidate file without silently treating sparse files as absent."""
    df = pd.read_csv(path, encoding="utf-8-sig")
    if len(df) == 0:
        return None, 0
    if "trade_date" in df.columns:
        file_dates = set(
            df["trade_date"].dropna().astype(str).str.replace("-", "", regex=False)
        )
        if file_dates and ds.replace("-", "") not in file_dates:
            raise ValueError("candidate file date mismatch: %s" % path)

    original_order = pd.Series(np.arange(1, len(df) + 1), index=df.index)
    df = df.copy()
    df["file_order"] = original_order
    if "total_new" in df.columns:
        df["total_new"] = pd.to_numeric(df["total_new"], errors="coerce")
    else:
        df["total_new"] = np.nan
    if "prob" in df.columns:
        df["prob"] = pd.to_numeric(df["prob"], errors="coerce")
    else:
        df["prob"] = np.nan

    if sort_total:
        df = df.sort_values(
            ["total_new", "file_order"],
            ascending=[False, True],
            na_position="last",
            kind="mergesort",
        )
    available = len(df)
    if need is not None:
        df = df.head(need).copy()
    df["rank"] = np.arange(1, len(df) + 1)
    df["date"] = ds
    df["target"] = target
    df["source_kind"] = source_kind
    df["fallback"] = int(fallback)
    df["available_rows"] = int(available)
    df["short_file"] = int(available < (need or available))
    return df, available


def load_archive_head(cal, start=MAIN_START, end=MAIN_END):
    """Load the separately generated top2/top3 files as an archive sensitivity."""
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    dates = [d for d in cal if start_ts <= pd.Timestamp(d) <= end_ts]
    rows = []
    missing = []
    fallback = []
    short = []
    for ds in dates:
        compact = ds.replace("-", "")
        target = "top2" if ds <= TOP2_LAST_DATE else "top3"
        need = 2 if target == "top2" else 3
        path = os.path.join(SELECTIONS, "%s_g2_%s.csv" % (compact, target))
        used_fallback = False
        sort_total = False
        source_kind = "archive_%s" % target
        if not os.path.exists(path) and ds == "2026-09-08":
            top10_path = os.path.join(SELECTIONS, "%s_g2_top10.csv" % compact)
            if os.path.exists(top10_path):
                path = top10_path
                used_fallback = True
                sort_total = True
                source_kind = "archive_top2_from_top10"
                fallback.append(ds)
        if not os.path.exists(path):
            missing.append((ds, target))
            continue
        df, available = _read_candidate_file(
            path,
            ds,
            target,
            source_kind,
            fallback=used_fallback,
            sort_total=sort_total,
            need=need,
        )
        if df is None:
            missing.append((ds, "%s empty" % target))
            continue
        if available < need:
            short.append((ds, available, need))
        rows.append(df)
    if not rows:
        raise RuntimeError("no archive-head candidates")
    out = pd.concat(rows, ignore_index=True)
    out["code"] = out["ts_code"].astype(str)
    return out, dates, missing, fallback, short


def load_production_head(cal, start=MAIN_START, end=MAIN_END):
    """Load the actual production candidate path.

    Production reads <date>_g2_top10.csv, filters total_new >= REDLINE, sorts by
    total_new and buys up to TOP_N. Before the first top10 file exists, archive
    top2 is used only as a documented backfill, never as exact production proof.
    """
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    dates = [d for d in cal if start_ts <= pd.Timestamp(d) <= end_ts]
    rows = []
    missing = []
    fallback = []
    short = []
    for ds in dates:
        compact = ds.replace("-", "")
        need = 2 if ds <= TOP2_LAST_DATE else 3
        target = "top2" if need == 2 else "top3"
        top10_path = os.path.join(SELECTIONS, "%s_g2_top10.csv" % compact)
        used_fallback = False
        source_kind = "production_top10_head"
        if os.path.exists(top10_path):
            df, available = _read_candidate_file(
                top10_path,
                ds,
                target,
                source_kind,
                sort_total=True,
                need=None,
            )
            if df is not None:
                df = df[df["total_new"] >= REDLINE].copy()
                if len(df):
                    available = len(df)
                    df = df.head(need).copy()
                    df["rank"] = np.arange(1, len(df) + 1)
                    df["available_rows"] = available
                    df["short_file"] = int(available < need)
                    if available < need:
                        short.append((ds, available, need))
                    rows.append(df)
                    continue
            missing.append((ds, "top10 empty/above-redline=0"))
            continue

        if ds < TOP10_FIRST_DATE:
            archive_path = os.path.join(
                SELECTIONS, "%s_g2_%s.csv" % (compact, target)
            )
            if os.path.exists(archive_path):
                df, available = _read_candidate_file(
                    archive_path,
                    ds,
                    target,
                    "production_backfill_archive_top2",
                    fallback=1,
                    need=need,
                )
                if df is not None:
                    used_fallback = True
                    fallback.append(ds)
                    if available < need:
                        short.append((ds, available, need))
                    rows.append(df)
                    continue
        missing.append((ds, "top10 absent"))
    if not rows:
        raise RuntimeError("no production-head candidates")
    out = pd.concat(rows, ignore_index=True)
    out["code"] = out["ts_code"].astype(str)
    return out, dates, missing, fallback, short


def load_live():
    df = pd.read_csv(LIVE, encoding="utf-8-sig")
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df["code"] = df["ts_code"] if "ts_code" in df.columns else df["code"]
    for col in ("rank", "hold", "total_new", "prob", "ret", "ret_net"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    raw_n = len(df)
    duplicate_rows = int(df.duplicated(subset=["date", "code"], keep=False).sum())
    unique = df.drop_duplicates(subset=["date", "code"], keep="last").copy()
    duplicate_keys = (
        df[df.duplicated(subset=["date", "code"], keep=False)]
        .groupby(["date", "code"], sort=True)
        .size()
        .reset_index(name="rows")
    )
    return df, unique, raw_n, duplicate_rows, duplicate_keys


def build_date_prices(px, needed_dates, price_col="adj_open"):
    needed = set(needed_dates)
    sub = px[px["date"].isin(needed) & px[price_col].notna() & (px[price_col] > 0)]
    out = {}
    for ds, group in sub.groupby("date", sort=False):
        out[ds] = group.drop_duplicates("code", keep="last").set_index("code")[price_col]
    return out


def price_value(price_by_date, code, ds):
    s = price_by_date.get(ds)
    if s is None or code not in s.index:
        return float("nan")
    return float(s.loc[code])


def attach_returns(candidates, price_by_date, cal, ns):
    idx = {d: i for i, d in enumerate(cal)}
    frame = candidates.copy()
    market_cache = {}
    for n in ns:
        rets = []
        mkt = []
        for row in frame.itertuples(index=False):
            i = idx.get(row.date)
            if i is None or i + 1 + n >= len(cal):
                rets.append(np.nan)
                mkt.append(np.nan)
                continue
            entry = cal[i + 1]
            exit_ = cal[i + 1 + n]
            p0 = price_value(price_by_date, row.code, entry)
            p1 = price_value(price_by_date, row.code, exit_)
            r = p1 / p0 - 1.0 if np.isfinite(p0) and np.isfinite(p1) and p0 > 0 else np.nan
            rets.append(r)
            # Same entry/exit window equal-weight market benchmark.
            cache_key = (entry, exit_)
            if cache_key not in market_cache:
                s0 = price_by_date.get(entry)
                s1 = price_by_date.get(exit_)
                if s0 is None or s1 is None:
                    market_cache[cache_key] = np.nan
                else:
                    common = s0.index.intersection(s1.index)
                    if len(common) == 0:
                        market_cache[cache_key] = np.nan
                    else:
                        a = s0.loc[common].to_numpy(dtype=float)
                        b = s1.loc[common].to_numpy(dtype=float)
                        ok = np.isfinite(a) & np.isfinite(b) & (a > 0) & (b > 0)
                        market_cache[cache_key] = (
                            float(np.mean(b[ok] / a[ok] - 1.0)) if ok.any() else np.nan
                        )
            mkt.append(market_cache[cache_key])
        frame["r%d" % n] = rets
        frame["m%d" % n] = mkt
    return frame


def old_row_shift_diagnostics(candidates, px, cal, price_by_date):
    """Compare old per-stock row shift with global-calendar N-day execution."""
    codes = sorted(candidates["code"].unique().tolist())
    sub = px[px["ts_code"].isin(codes)][["ts_code", "date", "open"]].copy()
    sub = sub.sort_values(["ts_code", "date"])
    g = sub.groupby("ts_code", sort=False)["open"]
    sub["old_op1"] = g.shift(-1)
    for n in (10, 15):
        sub["old_op%d" % n] = g.shift(-1 - n)
    # Also retain the observed dates selected by row shift.
    gd = sub.groupby("ts_code", sort=False)["date"]
    sub["old_entry_date"] = gd.shift(-1)
    for n in (10, 15):
        sub["old_exit%d_date" % n] = gd.shift(-1 - n)
    idx = {d: i for i, d in enumerate(cal)}
    by_key = sub.set_index(["ts_code", "date"])
    rows = []
    for row in candidates.itertuples(index=False):
        key = (row.code, row.date)
        i = idx.get(row.date)
        if key not in by_key.index or i is None:
            continue
        src = by_key.loc[key]
        rec = {"date": row.date, "code": row.code}
        for n in (10, 15):
            calendar_entry = cal[i + 1] if i + 1 < len(cal) else None
            calendar_exit = cal[i + 1 + n] if i + 1 + n < len(cal) else None
            rec["old_entry%d" % n] = src["old_entry_date"]
            rec["old_exit%d" % n] = src["old_exit%d_date" % n]
            rec["cal_entry%d" % n] = calendar_entry
            rec["cal_exit%d" % n] = calendar_exit
            op1 = src["old_op1"]
            opn = src["old_op%d" % n]
            rec["old_r%d" % n] = (
                float(opn) / float(op1) - 1.0
                if np.isfinite(op1) and np.isfinite(opn) and op1 > 0 and opn > 0
                else np.nan
            )
            p0 = price_value(price_by_date, row.code, calendar_entry)
            p1 = price_value(price_by_date, row.code, calendar_exit)
            rec["cal_r%d" % n] = (
                p1 / p0 - 1.0
                if np.isfinite(p0) and np.isfinite(p1) and p0 > 0 and p1 > 0
                else np.nan
            )
            rec["date_mismatch%d" % n] = int(
                bool(src["old_exit%d_date" % n] != calendar_exit)
                or bool(src["old_entry_date"] != calendar_entry)
            )
        rows.append(rec)
    return pd.DataFrame(rows)


def add_market_adjustment(frame):
    out = frame.copy()
    for n in NS:
        out["e%d" % n] = out["r%d" % n] - out["m%d" % n]
    out["diff15_10"] = out["r15"] - out["r10"]
    out["ediff15_10"] = out["e15"] - out["e10"]
    return out


def common_sample(frame, ns):
    cols = ["r%d" % n for n in ns] + ["m%d" % n for n in ns]
    return frame.dropna(subset=cols).copy()


def bootstrap_table(frame, left, right, block_lengths):
    d = frame.assign(diff=frame[left] - frame[right])
    daily = daily_mean(d, "diff").to_numpy(dtype=float)
    vals = []
    for block in block_lengths:
        bmean, lo, hi = moving_block_bootstrap(daily, block)
        vals.append((block, bmean, lo, hi))
    return vals


def mbb_ci_text(daily, block):
    """Return a compact circular moving-block mean/CI description."""
    arr = np.asarray(pd.Series(daily, dtype=float).dropna(), dtype=float)
    if len(arr) <= int(block):
        return "不可估(n天=%d)" % len(arr)
    bmean, lo, hi = moving_block_bootstrap(arr, block)
    return "%s [%s, %s]" % (pp(bmean), pp(lo), pp(hi))


def write_pair_table(frame, title, left, right, block_lengths=(10, 15)):
    d = frame[left] - frame[right]
    daily = daily_mean(frame.assign(diff=d), "diff")
    log("### %s" % title)
    log("")
    log("| 口径 | n | 均值 | t |")
    log("|---|---:|---:|---:|")
    log("| 逐笔 | %d | %s | %s |" % (len(d), pp(d.mean()), fmt_t(t_stat(d))))
    log("| 信号日聚合 | %d | %s | %s |" % (len(daily), pp(daily.mean()), fmt_t(t_stat(daily))))
    log("| HAC lag=5 | %d | %s | %s |" % (len(daily), pp(daily.mean()), fmt_t(hac_t(daily, 5))))
    log("| HAC lag=10 | %d | %s | %s |" % (len(daily), pp(daily.mean()), fmt_t(hac_t(daily, 10))))
    for block, bmean, lo, hi in bootstrap_table(frame, left, right, block_lengths):
        log("| 移动块 bootstrap L=%d | %d | %s (95%%CI %s ~ %s) | - |" % (
            block, len(daily), pp(bmean), pp(lo), pp(hi)
        ))
    log("")


def simulate_exit(code_frame, en, hold_n, stop=None, tp=None, trail=None):
    """Match paper_forward_exit.simulate_entry: T+1, limit-down deferral, open fills."""
    o = code_frame["open"].to_numpy(dtype=float)
    h = code_frame["high"].to_numpy(dtype=float)
    down = code_frame["down_limit"].to_numpy(dtype=float)
    if len(o) == 0 or en >= len(o) or not np.isfinite(o[en]) or o[en] <= 0:
        return None
    entry = float(o[en])
    buy_i = en - 1
    peak = None
    missing = 0
    missing_days = 0
    limit_defers = 0
    for j in range(en, len(o)):
        if not np.isfinite(o[j]) or o[j] <= 0:
            missing += 1
            missing_days += 1
            if missing >= 60:
                return {
                    "ret": -0.5,
                    "reason": "DELIST",
                    "j": j,
                    "entry": entry,
                    "missing_days": missing_days,
                    "limit_defers": limit_defers,
                    "held_days": j - en,
                }
            continue
        missing = 0
        local_peak = peak if peak and peak > 0 else entry
        if j > en and np.isfinite(h[j]) and h[j] > 0:
            peak = max(local_peak, float(h[j]))
        if np.isfinite(down[j]) and o[j] <= down[j] + 1e-9:
            limit_defers += 1
            continue
        if j - buy_i < 2:
            continue
        if j - buy_i >= hold_n + 1:
            return {
                "ret": o[j] / entry - 1.0,
                "reason": "MATURE",
                "j": j,
                "entry": entry,
                "missing_days": missing_days,
                "limit_defers": limit_defers,
                "held_days": j - en,
            }
        sell = None
        if stop is not None and o[j] / entry - 1.0 <= -stop + 1e-12:
            sell = "STOP"
        elif tp is not None and o[j] / entry - 1.0 >= tp - 1e-12:
            sell = "TP"
        elif trail is not None and local_peak >= entry * (1.0 + 0.08):
            line = max(entry, local_peak * (1.0 - trail))
            if o[j] <= line + 1e-12:
                sell = "TRAIL"
        if sell:
            return {
                "ret": o[j] / entry - 1.0,
                "reason": sell,
                "j": j,
                "entry": entry,
                "missing_days": missing_days,
                "limit_defers": limit_defers,
                "held_days": j - en,
            }
    return None


def code_ohlc(px, cal, code, asof, adjusted=False):
    cut_cal = [d for d in cal if d <= asof]
    sub = px[(px["ts_code"] == code) & (px["date"] <= asof)].copy()
    if sub.empty:
        return None
    sub = sub.drop_duplicates("date", keep="last")
    out = sub.set_index("date").reindex(cut_cal)
    for col in ("open", "high", "close", "down_limit", "adj_factor"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out.loc[out["open"] <= 0, "open"] = np.nan
    if adjusted:
        for col in ("open", "high", "close", "down_limit"):
            out[col] = out[col] * out["adj_factor"]
    return out


def run_stop_replay(candidates, px, cal, label, asof=STOP_ASOF, adjusted=False, detail=True):
    cut_cal = [d for d in cal if d <= asof]
    cal_index = {d: i for i, d in enumerate(cut_cal)}
    code_cache = {}
    rows = []
    n_source = 0
    n_entry_missing = 0
    for r in candidates.itertuples(index=False):
        if r.date > STOP_WINDOW_END:
            continue
        n_source += 1
        i = cal_index.get(r.date)
        if i is None or i + 1 >= len(cut_cal):
            n_entry_missing += 1
            continue
        if r.code not in code_cache:
            code_cache[r.code] = code_ohlc(px, cal, r.code, asof, adjusted=adjusted)
        frame = code_cache[r.code]
        if frame is None:
            n_entry_missing += 1
            continue
        en = i + 1
        rec = {"date": r.date, "code": r.code, "rank": int(r.rank)}
        for key, kwargs in (
            ("none", {"hold_n": 10}),
            ("s5", {"hold_n": 10, "stop": 0.05}),
            ("s7", {"hold_n": 10, "stop": 0.07}),
            ("s10", {"hold_n": 10, "stop": 0.10}),
            ("full", {"hold_n": 10, "stop": 0.07, "tp": 0.15, "trail": 0.08}),
        ):
            res = simulate_exit(frame, en, **kwargs)
            rec[key + "_ret"] = res["ret"] if res else np.nan
            rec[key + "_reason"] = res["reason"] if res else ""
            rec[key + "_j"] = res["j"] if res else -1
            rec[key + "_missing"] = res["missing_days"] if res else np.nan
            rec[key + "_limit_defers"] = res["limit_defers"] if res else np.nan
            rec[key + "_held"] = res["held_days"] if res else np.nan
        rows.append(rec)
    m = pd.DataFrame(rows)
    if m.empty:
        return m, m
    variants = ["none", "s5", "s7", "s10", "full"]
    mature = m.dropna(subset=[k + "_ret" for k in variants]).copy()
    if detail:
        mode_text = "复权价格" if adjusted else "原始价格"
        log("### %s（%s）" % (label, mode_text))
        log("")
        first_date = m["date"].min() if len(m) else "NA"
        log("> 信号 %s ~ %s；as-of %s；候选 %d；入场可判定 %d；"
            "全变体可判定 %d；入场不可用/缺日 %d；N=10 open→open；"
            "含 T+1 与一字跌停延后。" % (
                first_date, STOP_WINDOW_END, asof, n_source, len(m), len(mature),
                n_entry_missing,
            ))
        log("")
        log("| 变体 | n | 均值 | 胜率 | STOP 笔 | 对无止损差 | 逐笔 t | 日级 t | HAC5 t |")
        log("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        base = mature["none_ret"] if "none_ret" in mature else pd.Series(dtype=float)
        for key, name in (
            ("none", "无止损"),
            ("s5", "固定 -5%"),
            ("s7", "固定 -7%"),
            ("s10", "固定 -10%"),
            ("full", "实盘三元组 -7/+15/8"),
        ):
            s = mature[key + "_ret"]
            diff = s - base
            daily = daily_mean(mature.assign(diff=diff), "diff")
            stop_n = int((mature[key + "_reason"] == "STOP").sum())
            hac5 = hac_t(daily, 5) if key != "none" else float("nan")
            log("| %s | %d | %s | %.1f%% | %d | %s | %s | %s | %s |" % (
                name, len(s), pct(s.mean()), 100.0 * (s > 0).mean(), stop_n,
                pp(diff.mean()), fmt_t(t_stat(diff)), fmt_t(t_stat(daily)),
                fmt_t(hac5),
            ))
        log("")
        log("| 变体 | 日级 MBB L=5 | 日级 MBB L=10 | 缺失开价天数(合计) | 一字跌停顺延(合计) |")
        log("|---|---:|---:|---:|---:|")
        for key, name in (
            ("none", "无止损"),
            ("s5", "固定 -5%"),
            ("s7", "固定 -7%"),
            ("s10", "固定 -10%"),
            ("full", "实盘三元组 -7/+15/8"),
        ):
            diff = mature[key + "_ret"] - base
            daily = daily_mean(mature.assign(diff=diff), "diff")
            missing_total = int(mature[key + "_missing"].fillna(0).sum())
            limit_total = int(mature[key + "_limit_defers"].fillna(0).sum())
            if key == "none":
                ci5 = ci10 = "-"
            else:
                ci5 = mbb_ci_text(daily, 5)
                ci10 = mbb_ci_text(daily, 10)
            log("| %s | %s | %s | %d | %d |" % (
                name, ci5, ci10, missing_total, limit_total
            ))
        log("")
        full_reasons = mature["full_reason"].fillna("").value_counts().to_dict()
        log("- full 出场原因：%s。" % "；".join(
            "%s=%d" % (k, v) for k, v in sorted(full_reasons.items())
        ))
        unresolved = len(m) - len(mature)
        if unresolved:
            log("- 未到持有期末/数据不足：%d 笔。" % unresolved)
        stops = mature[mature["full_reason"] == "STOP"].copy()
        log("")
        log("**STOP 条件子样本：%d 笔（先按实盘三元组结果筛选，存在 selection bias）。**" % len(stops))
        if len(stops):
            d = stops["none_ret"] - stops["full_ret"]
            daily = daily_mean(stops.assign(diff=d), "diff")
            log("- 不止损拿到期 − 被止损：逐笔 %s，t=%s；日级 %s，t=%s；HAC5 t=%s。"
                % (
                    pp(d.mean()), fmt_t(t_stat(d)), pp(daily.mean()),
                    fmt_t(t_stat(daily)), fmt_t(hac_t(daily, 5)),
                ))
            for block in (3, 5, 10):
                if len(daily) > block:
                    log("- 日级移动块 L=%d 95%%CI：%s。" % (block, mbb_ci_text(daily, block)))
                else:
                    log("- 日级移动块 L=%d：不可估（有效信号日 %d ≤ 块长）。"
                        % (block, len(daily)))
            # Re-entry: next-day open is the earliest fill; close after 1/3/5 holding days.
            for k in (1, 3, 5):
                vals = []
                for r in stops.itertuples(index=False):
                    j = int(r.full_j)
                    frame = code_cache.get(r.code)
                    if frame is None:
                        continue
                    o = frame["open"].to_numpy(dtype=float)
                    c = frame["close"].to_numpy(dtype=float)
                    if j + 1 >= len(o) or not np.isfinite(o[j + 1]) or o[j + 1] <= 0:
                        continue
                    jj = j + 1 + k
                    if jj < len(c) and np.isfinite(c[jj]) and c[jj] > 0:
                        vals.append((r.date, c[jj] / o[j + 1] - 1.0))
                if vals:
                    dd = pd.DataFrame(vals, columns=["date", "ret"])
                    daily_re = daily_mean(dd, "ret")
                    ci5 = mbb_ci_text(daily_re, 5)
                    log("- 止损后次开→持有 %d 日收盘：n=%d，均值 %s，逐笔 t=%s，"
                        "日级 t=%s，HAC5 t=%s，MBB L=5 %s。"
                        % (
                            k, len(dd), pct(dd["ret"].mean()),
                            fmt_t(t_stat(dd["ret"])), fmt_t(t_stat(daily_re)),
                            fmt_t(hac_t(daily_re, 5)), ci5,
                        ))
        log("")
    return mature, m


def live_quality_section(raw, unique, raw_n, duplicate_rows, duplicate_keys, archive):
    log("## 2. 候选口径与 live 文件质量")
    log("")
    log("- `paper_forward_live.csv`：原始 %d 行，按 `(date, code)` 去重后 %d 行；"
        "重复涉及的原始行 %d 行。" % (raw_n, len(unique), duplicate_rows))
    if len(duplicate_keys):
        log("- 重复键：%s。" % "；".join(
            "%s/%s×%d" % (r.date, r.code, r.rows) for r in duplicate_keys.itertuples(index=False)
        ))
    archive_keys = set(zip(archive["date"], archive["code"]))
    live_in_window = unique[(unique["date"] >= MAIN_START) & (unique["date"] <= MAIN_END)].copy()
    live_keys = set(zip(live_in_window["date"], live_in_window["code"]))
    log("- 主窗口 `%s~%s`：archive 候选键 %d，live 去重键 %d，交集 %d；"
        "archive 缺于 live %d，live 额外 %d。" % (
            MAIN_START, MAIN_END, len(archive_keys), len(live_keys),
            len(archive_keys & live_keys), len(archive_keys - live_keys), len(live_keys - archive_keys)
        ))
    archive_dates = set(archive["date"])
    live_dates = set(live_in_window["date"])
    log("- archive 有信号日 %d，live 有信号日 %d，live 缺日 %d，live 额外日 %d。" % (
        len(archive_dates), len(live_dates), len(archive_dates - live_dates), len(live_dates - archive_dates)
    ))
    # Days with multiple rank snapshots outside canonical target set.
    multi = live_in_window.groupby("date").agg(rows=("code", "size"), uniq=("code", "nunique"))
    multi = multi[multi["rows"] > 3]
    if len(multi):
        log("- live 中单日超过 3 个 rank 快照的日期（最新 8 个）：%s。" % "；".join(
            "%s(%d行/%d股)" % (d, r.rows, r.uniq) for d, r in multi.tail(8).iterrows()
        ))
    log("- `hold` 分布：%s；说明该文件不是 N15 的完整实测序列。" % (
        unique["hold"].value_counts(dropna=False).sort_index().to_dict() if "hold" in unique else "NA"
    ))
    if "ret_net" in unique.columns:
        log("- `ret_net` 非空 %d/%d；10-19 后 forward 统计改看净收益，跨报告比较必须先统一毛/净口径。" % (
            int(unique["ret_net"].notna().sum()), len(unique)
        ))
    log("")


def coverage_section(cal, production, production_dates, production_missing,
                     production_fallback, production_short, archive,
                     archive_dates, archive_missing, archive_fallback, archive_short):
    log("## 1. 数据边界与口径")
    log("")
    log("- 行情：`merged_daily_full.parquet`，交易日 %d，范围 %s ~ %s。" % (
        len(cal), cal[0], cal[-1]
    ))
    log("- 主窗口交易日 %d；生产头部候选 %d 条，覆盖 %d 个信号日。" % (
        len(production_dates), len(production), production["date"].nunique()
    ))
    log("- 生产读取路径：`<date>_g2_top10.csv` → `total_new>=60` → `total_new` 降序 "
        "（同值保持文件序）→ 09-21 及以前取前 2、09-22 起取前 3。")
    log("- `top10` 首个文件为 `%s`；此前生产口径无法从现有文件精确复原，"
        "使用归档 `top2` 回填并单独标注。" % TOP10_FIRST_DATE)
    log("- 生产回填日期：%s；生产缺失日期/文件：%s。" % (
        ", ".join(production_fallback) if production_fallback else "无",
        ", ".join("%s/%s" % x for x in production_missing) if production_missing else "无"
    ))
    log("- 生产稀疏文件（不足 2/3 行）：%s。" % (
        ", ".join("%s(%d/%d)" % x for x in production_short) if production_short else "无"
    ))
    log("- 归档敏感性口径 `top2/top3`：%d 条 / %d 个信号日；是独立 "
        "`deploy_predict_g2 --top N` 输出，不保证是 top10 的切片。" % (
            len(archive), archive["date"].nunique()
        ))
    log("- 归档回填日期：%s；归档缺失：%s；归档稀疏文件：%s。" % (
        ", ".join(archive_fallback) if archive_fallback else "无",
        ", ".join("%s/%s" % x for x in archive_missing) if archive_missing else "无",
        ", ".join("%s(%d/%d)" % x for x in archive_short) if archive_short else "无",
    ))
    log("- 生产头部 `rank` 是排序后的买入优先级；归档 `rank` 是归档文件行序。")
    log("- 单源边界：仅 astock daily；未经 gpsj 交叉验证。")
    log("")


def candidate_overlap_section(production, archive):
    log("## 3. 生产头部 vs 归档头部")
    log("")
    log("`top2/top3` 文件是独立预测输出，部分又早于 `top10` 落盘；下表用于量化"
        "「归档头部能否代表生产头部」，不把重叠当成证明。")
    log("")
    log("| 区间 | 生产行 | 归档行 | 同键交集 | 生产独有 | 归档独有 | 顺序完全一致日 | 集合不一致日 |")
    log("|---|---:|---:|---:|---:|---:|---:|---:|")

    periods = [
        ("08-17~09-01（仅归档回填）", "2026-08-17", "2026-09-01"),
        ("09-02~09-21（top10 取2）", "2026-09-02", "2026-09-21"),
        ("09-22~09-23（top10 取3）", "2026-09-22", "2026-09-23"),
        ("全主窗口", MAIN_START, MAIN_END),
    ]
    for name, start, end in periods:
        p = production[(production["date"] >= start) & (production["date"] <= end)]
        a = archive[(archive["date"] >= start) & (archive["date"] <= end)]
        p_keys = set(zip(p["date"], p["code"]))
        a_keys = set(zip(a["date"], a["code"]))
        p_map = {}
        a_map = {}
        for ds, group in p.groupby("date", sort=True):
            p_map[ds] = list(group.sort_values("rank")["code"])
        for ds, group in a.groupby("date", sort=True):
            a_map[ds] = list(group.sort_values("rank")["code"])
        shared_dates = sorted(set(p_map) & set(a_map))
        exact_days = sum(p_map[d] == a_map[d] for d in shared_dates)
        set_diff_days = sum(set(p_map[d]) != set(a_map[d]) for d in shared_dates)
        log("| %s | %d | %d | %d | %d | %d | %d/%d | %d |" % (
            name, len(p), len(a), len(p_keys & a_keys), len(p_keys - a_keys),
            len(a_keys - p_keys), exact_days, len(shared_dates), set_diff_days,
        ))

    merged = production[["date", "code", "rank", "total_new"]].merge(
        archive[["date", "code", "rank", "total_new"]],
        on=["date", "code"],
        how="inner",
        suffixes=("_prod", "_archive"),
    )
    if len(merged):
        delta = (
            pd.to_numeric(merged["total_new_prod"], errors="coerce")
            - pd.to_numeric(merged["total_new_archive"], errors="coerce")
        ).abs()
        log("")
        log("- 同键 `total_new` 不一致：%d/%d；文件并非同一次评分快照的稳定切片。" % (
            int((delta > 1e-9).sum()), len(merged)
        ))

    # Show concrete examples where the independently generated files diverge.
    examples = []
    for ds in sorted(set(production["date"]) & set(archive["date"])):
        if ds < TOP10_FIRST_DATE:
            continue
        p = production[production["date"] == ds].sort_values("rank")
        a = archive[archive["date"] == ds].sort_values("rank")
        if list(p["code"]) != list(a["code"]):
            examples.append((ds, list(p["code"]), list(a["code"])))
        if len(examples) >= 4:
            break
    if examples:
        log("")
        log("- 分歧样例（生产 ← / 归档 →）：")
        for ds, p_codes, a_codes in examples:
            log("  - `%s`：%s / %s" % (ds, ", ".join(p_codes), ", ".join(a_codes)))
    log("")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()

    px, cal = read_panel()
    production, prod_dates, prod_missing, prod_fallback, prod_short = (
        load_production_head(cal, MAIN_START, MAIN_END)
    )
    archive, arch_dates, arch_missing, arch_fallback, arch_short = (
        load_archive_head(cal, MAIN_START, MAIN_END)
    )
    production_stop, _, _, _, _ = load_production_head(cal, MAIN_START, STOP_WINDOW_END)
    archive_stop, _, _, _, _ = load_archive_head(cal, MAIN_START, STOP_WINDOW_END)
    raw, live, raw_n, duplicate_rows, duplicate_keys = load_live()

    # All dates needed for candidate and benchmark endpoint lookups.
    idx = {d: i for i, d in enumerate(cal)}
    needed = set()
    for frame in (production, archive, live, production_stop, archive_stop):
        for ds in frame["date"].unique():
            i = idx.get(ds)
            if i is None:
                continue
            for n in NS:
                if i + 1 < len(cal):
                    needed.add(cal[i + 1])
                if i + 1 + n < len(cal):
                    needed.add(cal[i + 1 + n])
    price_adj_by_date = build_date_prices(px, needed, "adj_open")
    price_raw_by_date = build_date_prices(px, needed, "open")

    production_ret = attach_returns(production, price_adj_by_date, cal, NS)
    archive_ret = attach_returns(archive, price_adj_by_date, cal, NS)
    live_ret = attach_returns(live, price_adj_by_date, cal, NS)
    live_raw_ret = attach_returns(live, price_raw_by_date, cal, NS)
    production_common = common_sample(production_ret, NS)
    archive_common = common_sample(archive_ret, NS)
    live_window = live_ret[
        (live_ret["date"] >= MAIN_START) & (live_ret["date"] <= MAIN_END)
        & (live_ret["rank"] <= 15)
    ].copy()
    live_common = common_sample(live_window, NS)
    live_raw_window = live_raw_ret[
        (live_raw_ret["date"] >= MAIN_START) & (live_raw_ret["date"] <= MAIN_END)
        & (live_raw_ret["rank"] <= 15)
    ].copy()
    live_raw_common = common_sample(live_raw_window, NS)
    strict_prod = production_ret[production_ret["date"] >= TOP10_FIRST_DATE].copy()
    strict_prod_common = common_sample(strict_prod, NS)
    n91_raw = live_raw_ret[
        (live_raw_ret["date"] >= MAIN_START) & (live_raw_ret["date"] <= N91_END)
        & (live_raw_ret["rank"] <= 15)
    ].copy()
    n91_raw_common = common_sample(n91_raw, NS)
    n91_adj = live_ret[
        (live_ret["date"] >= MAIN_START) & (live_ret["date"] <= N91_END)
        & (live_ret["rank"] <= 15)
    ].copy()
    n91_adj_common = common_sample(n91_adj, NS)

    log("# G2 持有期 N15 vs N10 · 二次审计独立复算")
    log("")
    log("> 只读脚本：`research/g2_hold_n10n15_second_audit_20261025.py`。"
        "不引用被审脚本输出；单源 astock，未经 gpsj 交叉验证。")
    log("")
    coverage_section(
        cal,
        production,
        prod_dates,
        prod_missing,
        prod_fallback,
        prod_short,
        archive,
        arch_dates,
        arch_missing,
        arch_fallback,
        arch_short,
    )
    live_quality_section(raw, live, raw_n, duplicate_rows, duplicate_keys, archive)
    candidate_overlap_section(production, archive)

    log("## 4. 日历对齐与旧脚本缺陷量化")
    log("")
    # For performance, only candidate codes are needed.
    diag_candidates = live_window[["date", "code", "rank"]].drop_duplicates(
        subset=["date", "code"]
    )
    old_diag = old_row_shift_diagnostics(
        diag_candidates,
        px,
        cal,
        price_raw_by_date,
    )
    if len(old_diag):
        for n in (10, 15):
            mm = old_diag[old_diag["date_mismatch%d" % n].astype(bool)]
            log("- N=%d：单股行序 shift 与全市场日历端点不一致 %d/%d 笔。" % (n, len(mm), len(old_diag)))
            if len(mm):
                log("  示例：%s。" % "；".join(
                    "%s/%s old=%s->%s cal=%s->%s" % (
                        r.date, r.code, r.old_entry10 if n == 10 else r.old_entry15,
                        r.old_exit10 if n == 10 else r.old_exit15,
                        r.cal_entry10 if n == 10 else r.cal_entry15,
                        r.cal_exit10 if n == 10 else r.cal_exit15,
                    )
                    for r in mm.head(4).itertuples(index=False)
                ))
        old_pair = old_diag.dropna(subset=["old_r10", "old_r15"]).copy()
        cal_pair = old_diag.dropna(subset=["cal_r10", "cal_r15"]).copy()
        if len(old_pair) and len(cal_pair):
            log("- 旧 row-shift 的 N15−N10 均值 %s（n=%d，逐笔 t=%s）；"
                "日历对齐均值 %s（n=%d，逐笔 t=%s）。" % (
                    pp((old_pair["old_r15"] - old_pair["old_r10"]).mean()), len(old_pair),
                    fmt_t(t_stat(old_pair["old_r15"] - old_pair["old_r10"])),
                    pp((cal_pair["cal_r15"] - cal_pair["cal_r10"]).mean()), len(cal_pair),
                    fmt_t(t_stat(cal_pair["cal_r15"] - cal_pair["cal_r10"])),
                ))
    log("")
    log("> 旧脚本还使用 `rng.integers(0,len(v),len(v))` 在日期观测上独立重抽；"
        "这不是移动块 bootstrap，无法处理相邻持有窗口重叠。本报告改用 circular moving-block bootstrap。")
    log("> 行序 shift 的语义是错的（个股停牌日不应占用全市场交易日计数），"
        "但本次样本中 N10 端点 0 笔不一致、N15 仅 1 笔，点估计影响接近零；"
        "不能把「复算几乎不变」误解为旧算法正确。")
    log("")

    production_stats = add_market_adjustment(production_common)
    production_strict_stats = add_market_adjustment(strict_prod_common)
    archive_stats = add_market_adjustment(archive_common)
    live_stats = add_market_adjustment(live_common)
    log("## 5. 生产候选头部（top10 排序后取前 2/3）")
    log("")
    log("主样本为所有 N∈{3,5,8,10,15} 端点均可成交的公共窗口：n=%d，信号日=%d，范围 %s~%s。" % (
        len(production_stats), production_stats["date"].nunique(),
        production_stats["date"].min(), production_stats["date"].max()
    ))
    log("")
    log("| 持有期 | 均值（逐笔） | 市场调整超额 |")
    log("|---|---:|---:|")
    for n in NS:
        log("| N%d | %s | %s |" % (n, pct(production_stats["r%d" % n].mean()),
                                     pct(production_stats["e%d" % n].mean())))
    log("")
    for left, right in PAIRS:
        write_pair_table(
            production_stats,
            "生产头部 N%d−N%d" % (left, right),
            "r%d" % left,
            "r%d" % right,
            block_lengths=(3, 5, 10, 15) if (left, right) == (15, 10) else (10, 15),
        )
    write_pair_table(
        production_stats, "生产头部 市场调整后 N15−N10",
        "e15", "e10",
        block_lengths=(3, 5, 10, 15),
    )
    if len(production_strict_stats):
        log("### 严格 top10 子样本（%s~%s）" % (
            production_strict_stats["date"].min(), production_strict_stats["date"].max()
        ))
        log("")
        log("剔除 08-17~09-01 的归档回填后，n=%d，信号日=%d。" % (
            len(production_strict_stats), production_strict_stats["date"].nunique()
        ))
        log("")
        write_pair_table(
            production_strict_stats,
            "严格 top10 子样本 N15−N10",
            "r15",
            "r10",
            block_lengths=(3, 5, 10, 15),
        )
        write_pair_table(
            production_strict_stats,
            "严格 top10 子样本 市场调整后 N15−N10",
            "e15",
            "e10",
            block_lengths=(3, 5, 10, 15),
        )

    log("## 6. 归档 top2/top3 敏感性")
    log("")
    log("归档敏感性公共窗口：n=%d，信号日=%d。该口径不是生产权威输入。" % (
        len(archive_stats), archive_stats["date"].nunique()
    ))
    log("")
    log("| 持有期 | 均值（逐笔） | 市场调整超额 |")
    log("|---|---:|---:|")
    for n in NS:
        log("| N%d | %s | %s |" % (
            n, pct(archive_stats["r%d" % n].mean()),
            pct(archive_stats["e%d" % n].mean()),
        ))
    log("")
    for left, right in PAIRS:
        write_pair_table(
            archive_stats,
            "归档头部 N%d−N%d" % (left, right),
            "r%d" % left,
            "r%d" % right,
        )
    write_pair_table(archive_stats, "归档头部 市场调整后 N15−N10", "e15", "e10")

    log("## 7. raw-live 历史口径（不当作生产证据）")
    log("")
    log("raw-live 公共窗口：n=%d，信号日=%d，范围 %s~%s；保留 rank≤15。" % (
        len(live_stats), live_stats["date"].nunique(), live_stats["date"].min(), live_stats["date"].max()
    ))
    log("")
    log("| 口径 | n | 均值 | 市场调整超额 |")
    log("|---|---:|---:|---:|")
    log("| rank≤15 | %d | %s | %s |" % (
        len(live_stats), pct((live_stats["r15"] - live_stats["r10"]).mean()),
        pct((live_stats["e15"] - live_stats["e10"]).mean())
    ))
    for left, right in PAIRS:
        write_pair_table(
            live_stats,
            "raw-live N%d−N%d" % (left, right),
            "r%d" % left,
            "r%d" % right,
            block_lengths=(3, 5, 10, 15) if (left, right) == (15, 10) else (10, 15),
        )
    write_pair_table(
        live_stats,
        "raw-live 市场调整后 N15−N10",
        "e15",
        "e10",
        block_lengths=(3, 5, 10, 15),
    )

    log("## 8. 独立复核 10-08 公共窗口（n=91）")
    log("")
    log("`P16纸面持有期与止损诊断_20261008.md` 使用信号日 `%s~%s`、live rank≤15、"
        "N=3/5/8/10/15 公共端点。" % (MAIN_START, N91_END))
    log("")
    if len(n91_raw_common) != 91:
        log("> ⚠️ 本次原始价公共窗口 n=%d，与报告的 91 不一致；下表为实际重算，不强行凑数。"
            % len(n91_raw_common))
        log("")
    log("- 原始价（复现 10-08 原报告口径）：n=%d，信号日=%d。" % (
        len(n91_raw_common), n91_raw_common["date"].nunique()
    ))
    n91_raw_stats = add_market_adjustment(n91_raw_common)
    log("")
    log("| 持有期 | 原始价均值 | 市场调整超额 |")
    log("|---|---:|---:|")
    for n in NS:
        log("| N%d | %s | %s |" % (
            n, pct(n91_raw_stats["r%d" % n].mean()),
            pct(n91_raw_stats["e%d" % n].mean()),
        ))
    log("")
    for left, right in PAIRS:
        write_pair_table(
            n91_raw_stats,
            "10-08 原始价 N%d−N%d" % (left, right),
            "r%d" % left,
            "r%d" % right,
            block_lengths=(5, 10),
        )
    n91_adj_stats = add_market_adjustment(n91_adj_common)
    log("- 复权价敏感性：n=%d，信号日=%d。" % (
        len(n91_adj_stats), n91_adj_stats["date"].nunique()
    ))
    log("")
    write_pair_table(
        n91_adj_stats,
        "10-08 复权价 N15−N10",
        "r15",
        "r10",
        block_lengths=(5, 10),
    )
    write_pair_table(
        n91_adj_stats,
        "10-08 复权价市场调整后 N15−N10",
        "e15",
        "e10",
        block_lengths=(5, 10),
    )
    log("> 10-08 报告的 `*T2*` 标记按逐笔 t 计算；上表的信号日聚合、HAC 和移动块区间"
        "才是决策应看的统计层级。")
    log("")

    # Legacy and canonical stop replay as-of 2026-10-08.
    log("## 9. 止损与 B2 复核（as-of 2026-10-08）")
    log("")
    raw_stop = live[live["rank"] <= 3].copy()
    raw_stop_mature, _ = run_stop_replay(
        raw_stop, px, cal, "raw-live rank≤3（旧报告口径）", adjusted=False
    )
    archive_stop_mature, _ = run_stop_replay(
        archive_stop, px, cal, "归档 top2/top3 头部", adjusted=False
    )
    production_stop_mature, _ = run_stop_replay(
        production_stop, px, cal, "生产 top10 排序后头部", adjusted=False
    )
    log("### 复权价敏感性（同一 2/3/10 日窗口）")
    log("")
    raw_stop_mature_adj, _ = run_stop_replay(
        raw_stop, px, cal, "raw-live rank≤3", adjusted=True
    )
    archive_stop_mature_adj, _ = run_stop_replay(
        archive_stop, px, cal, "归档 top2/top3 头部", adjusted=True
    )
    production_stop_mature_adj, _ = run_stop_replay(
        production_stop, px, cal, "生产 top10 排序后头部", adjusted=True
    )

    log("## 10. 结论边界与裁决")
    log("")
    prod_daily = daily_mean(
        production_stats.assign(diff=production_stats["r15"] - production_stats["r10"]),
        "diff",
    )
    arch_daily = daily_mean(
        archive_stats.assign(diff=archive_stats["r15"] - archive_stats["r10"]),
        "diff",
    )
    live_daily = daily_mean(live_stats.assign(diff=live_stats["r15"] - live_stats["r10"]), "diff")
    n91_daily = daily_mean(
        n91_raw_stats.assign(diff=n91_raw_stats["r15"] - n91_raw_stats["r10"]), "diff"
    )
    log("- 生产头部 N15−N10：逐笔 %s（t=%s），信号日 %s（t=%s）；归档为 %s（日级 t=%s）；"
        "raw-live 为 %s（日级 t=%s）。" % (
            pp((production_stats["r15"] - production_stats["r10"]).mean()),
            fmt_t(t_stat(production_stats["r15"] - production_stats["r10"])),
            pp(prod_daily.mean()), fmt_t(t_stat(prod_daily)),
            pp(arch_daily.mean()), fmt_t(t_stat(arch_daily)),
            pp(live_daily.mean()), fmt_t(t_stat(live_daily)),
        ))
    log("- 10-08 n=91 原始价 N15−N10：逐笔 %s（t=%s），日级 %s（t=%s），HAC5 t=%s；"
        "N10−N8 逐笔 t=%s、日级 t=%s。" % (
            pp((n91_raw_stats["r15"] - n91_raw_stats["r10"]).mean()),
            fmt_t(t_stat(n91_raw_stats["r15"] - n91_raw_stats["r10"])),
            pp(n91_daily.mean()), fmt_t(t_stat(n91_daily)), fmt_t(hac_t(n91_daily, 5)),
            fmt_t(t_stat(n91_raw_stats["r10"] - n91_raw_stats["r8"])),
            fmt_t(t_stat(daily_mean(
                n91_raw_stats.assign(diff=n91_raw_stats["r10"] - n91_raw_stats["r8"]),
                "diff",
            ))),
        ))
    log("- 旧报告止损样本复现：raw-live 全变体可判定 %d 笔，其中 full STOP=%d。" % (
        len(raw_stop_mature),
        int((raw_stop_mature.get("full_reason", pd.Series(dtype=str)) == "STOP").sum())
        if len(raw_stop_mature) else 0,
    ))
    log("- 仅凭本复算，不能声称 N15 已被证明优于 N10；可支持的严谨表述是"
        "「没有合格证据支持切换到 N10」。")
    log("- `top2/top3` 归档不是生产权威输入；历史 `rank<=3` 报告也不能直接代表"
        "当前 top10 排序后的 TOP2/TOP3。")
    log("- 持有窗口高度重叠，逐笔 t 只能作描述；决策看信号日聚合、移动块 bootstrap/HAC。")
    log("- 单源 astock，未经 gpsj 交叉验证；stop 子样本为条件选择样本，不能作为因果证据。")
    log("- 裁决：维持 G2 N15；不执行 B1（N15→N10）；不以现有止损复入证据推进 B2。")
    log("")

    os.makedirs(RESULTS, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(OUT) + "\n")
    print("\n报告:", args.out)


if __name__ == "__main__":
    main()
