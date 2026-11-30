# coding=utf-8
"""基准行情：直接使用官方指数收盘价，不做成分股复现。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

import config as cfg


@dataclass
class BenchmarkPanel:
    returns: pd.Series
    source: str
    metadata: dict


def returns_from_close(close: pd.Series) -> pd.Series:
    """收盘价日收益；必须在完整历史上计算后再切样本。"""
    close = close.astype(float).sort_index()
    return close.pct_change()


def official_benchmark_returns(
    code: str,
    start: str | pd.Timestamp,
    end: str | pd.Timestamp,
) -> BenchmarkPanel:
    """官方指数收盘价日收益：先全历史 pct_change，再切样本。"""
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    df = cfg.load_index_daily(code, ["trade_date", "close"])
    df = df.sort_values("trade_date").set_index("trade_date")
    close = df["close"].astype(float)
    ret_full = returns_from_close(close)
    ret = ret_full.loc[
        (ret_full.index >= start_ts) & (ret_full.index <= end_ts)
    ].dropna()
    prev_date = ret_full.index[ret_full.index < ret.index.min()]
    return BenchmarkPanel(
        returns=ret,
        source=f"official_index_close:{code}",
        metadata={
            "code": code,
            "start": str(start_ts.date()),
            "end": str(end_ts.date()),
            "n_days": int(len(ret)),
            "first_day": str(ret.index.min().date()) if len(ret) else None,
            "last_day": str(ret.index.max().date()) if len(ret) else None,
            "first_return_uses_close_date": (
                str(prev_date.max().date()) if len(prev_date) else None
            ),
            "close_nan_rows": int(close.isna().sum()),
        },
    )


def compare_returns(
    candidate: pd.Series, official: pd.Series
) -> dict:
    """重叠期一致性：相关性、跟踪误差、累计差。"""
    idx = candidate.index.intersection(official.index)
    a = candidate.reindex(idx).astype(float)
    b = official.reindex(idx).astype(float)
    mask = a.notna() & b.notna()
    a, b = a[mask], b[mask]
    if len(a) < 3:
        return {"n": int(len(a)), "usable": False}
    diff = a - b
    cum_a = float((1.0 + a).prod() - 1.0)
    cum_b = float((1.0 + b).prod() - 1.0)
    return {
        "n": int(len(a)),
        "usable": True,
        "corr": float(a.corr(b)),
        "tracking_error_ann": float(diff.std(ddof=1) * np.sqrt(cfg.TRADING_DAYS)),
        "mean_daily_diff_bps": float(diff.mean() * 1e4),
        "max_abs_daily_diff_bps": float(diff.abs().max() * 1e4),
        "candidate_cumulative_return": cum_a,
        "official_cumulative_return": cum_b,
        "cumulative_diff_bps": float((cum_a - cum_b) * 1e4),
    }
