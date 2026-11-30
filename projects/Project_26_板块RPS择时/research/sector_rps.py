# coding=utf-8
"""板块 RPS：官方申万一级指数为主口径，个股聚合仅作重叠期校验。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np
import pandas as pd

import config as cfg


@dataclass
class SectorPanel:
    """日频板块收益/净值面板。"""

    returns: pd.DataFrame
    level: pd.DataFrame
    source: str
    coverage: pd.DataFrame | None = None
    metadata: dict | None = None


def build_sector_membership(
    calendar: Iterable[pd.Timestamp],
    sw: pd.DataFrame,
    freeze_date: str | pd.Timestamp | None = None,
) -> pd.DataFrame:
    """把申万一级每日成分展开成 (trade_date, sector, stock)。

    - 每个交易日使用「截至该日最新已知」的成分名单；
    - freeze_date 之后冻结该日名单（短段 2026-09-30 之后没有行业数据）；
    - con_codes 偶发缺失（2026-09-14）先按行业 ffill。
    """
    cal = pd.DataFrame(
        {"trade_date": pd.to_datetime(sorted(pd.Index(calendar).unique()))}
    )
    if cal.empty:
        return pd.DataFrame(columns=["trade_date", "sector", "stock"])

    sw = sw.loc[sw["ts_code"].isin(cfg.SW_L1_CODES)].copy()
    sw = sw.sort_values(["ts_code", "trade_date"])
    sw["con_codes"] = sw.groupby("ts_code", sort=False)["con_codes"].ffill()
    sw = sw.dropna(subset=["con_codes"])
    if sw.empty:
        return pd.DataFrame(columns=["trade_date", "sector", "stock"])

    freeze_ts = (
        pd.Timestamp(freeze_date)
        if freeze_date is not None
        else pd.Timestamp.max
    )
    cal["join_date"] = cal["trade_date"].where(
        cal["trade_date"] <= freeze_ts, freeze_ts
    )

    sw_dates = pd.DataFrame(
        {"sw_date": pd.to_datetime(sorted(sw["trade_date"].unique()))}
    )
    cal = pd.merge_asof(
        cal.sort_values("join_date"),
        sw_dates,
        left_on="join_date",
        right_on="sw_date",
        direction="backward",
    )

    right = sw.loc[:, ["trade_date", "ts_code", "con_codes"]].rename(
        columns={"trade_date": "sw_date", "ts_code": "sector"}
    )
    merged = cal.merge(right, on="sw_date", how="left")
    merged = merged.loc[:, ["trade_date", "sector", "con_codes"]]
    merged = merged.explode("con_codes")
    merged = merged.rename(columns={"con_codes": "stock"})
    merged = merged.dropna(subset=["stock"])
    merged["trade_date"] = pd.to_datetime(merged["trade_date"])
    return merged.reset_index(drop=True)


def _wide_from_long(
    long_df: pd.DataFrame,
    calendar: pd.DatetimeIndex,
    value_col: str,
) -> pd.DataFrame:
    wide = long_df.pivot(
        index="trade_date", columns="sector", values=value_col
    ).sort_index()
    return wide.reindex(index=calendar, columns=list(cfg.SW_L1_CODES))


def official_sector_panel(
    start: str | pd.Timestamp,
    end: str | pd.Timestamp,
) -> SectorPanel:
    """官方申万一级指数：直接使用收盘价，天然 PIT。"""
    sw = cfg.load_sw_l1_daily(
        ["trade_date", "ts_code", "close", "pct_change"]
    )
    sw = sw.loc[sw["ts_code"].isin(cfg.SW_L1_CODES)].copy()
    sw = sw.loc[
        (sw["trade_date"] >= pd.Timestamp(start))
        & (sw["trade_date"] <= pd.Timestamp(end))
    ]
    close = sw.pivot(
        index="trade_date", columns="ts_code", values="close"
    ).sort_index()
    close = close.reindex(columns=list(cfg.SW_L1_CODES))
    ret = sw.pivot(
        index="trade_date", columns="ts_code", values="pct_change"
    ).sort_index() / 100.0
    ret = ret.reindex(index=close.index, columns=list(cfg.SW_L1_CODES))
    return SectorPanel(returns=ret, level=close, source="official_sw_l1")


def aggregated_sector_panel(
    calendar: pd.DatetimeIndex,
    start: str | pd.Timestamp,
    end: str | pd.Timestamp,
    freeze_date: str | pd.Timestamp | None = None,
    stock_data_end: str | pd.Timestamp | None = None,
    weight_lookback_days: int = 20,
) -> SectorPanel:
    """短段：用申万一级每日成分股聚合行业日收益。

    权重：T-1 日自由流通市值（free_share × close）；free_share 偶发
    整日 NaN 时先按股票 ffill，再退回 T-1 日 circ_mv，避免权重只剩
    少数股票导致行业收益爆炸。
    个股缺失收益按 0 处理并记录覆盖率；缺失权重不参与归一。
    """
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    calendar = pd.DatetimeIndex(sorted(pd.to_datetime(calendar).unique()))
    calendar = calendar[(calendar >= start_ts) & (calendar <= end_ts)]
    if len(calendar) == 0:
        raise ValueError("aggregated_sector_panel 的日历为空")

    load_start = start_ts - pd.Timedelta(days=int(weight_lookback_days))
    data_end = (
        pd.Timestamp(stock_data_end) if stock_data_end is not None else end_ts
    )
    stock = cfg.read_stock_daily(
        load_start,
        data_end,
        ["trade_date", "ts_code", "pct_chg", "close", "free_share", "circ_mv"],
    )
    stock["trade_date"] = pd.to_datetime(stock["trade_date"])
    stock = stock.sort_values(["ts_code", "trade_date"])
    stock["free_share"] = stock.groupby("ts_code", sort=False)[
        "free_share"
    ].ffill()
    stock["circ_mv"] = stock.groupby("ts_code", sort=False)["circ_mv"].ffill()
    stock["free_mv"] = stock["free_share"] * stock["close"]
    grouped_stock = stock.groupby("ts_code", sort=False)
    stock["free_mv_prev"] = grouped_stock["free_mv"].shift(1)
    stock["circ_mv_prev"] = grouped_stock["circ_mv"].shift(1)
    stock["weight_prev"] = stock["free_mv_prev"].where(
        stock["free_mv_prev"] > 0.0
    )
    stock["weight_prev"] = stock["weight_prev"].fillna(
        stock["circ_mv_prev"].where(stock["circ_mv_prev"] > 0.0)
    )

    sw = cfg.load_sw_l1_daily(["trade_date", "ts_code", "con_codes"])
    sw = sw.loc[sw["trade_date"] <= data_end].copy()
    membership = build_sector_membership(
        calendar, sw, freeze_date=freeze_date
    )

    merged = membership.merge(
        stock.loc[:, ["trade_date", "ts_code", "pct_chg", "weight_prev"]],
        left_on=["trade_date", "stock"],
        right_on=["trade_date", "ts_code"],
        how="left",
    )
    merged["ret"] = merged["pct_chg"] / 100.0
    extreme = merged["ret"].abs() > float(cfg.EXTREME_RETURN_CLIP)
    n_extreme = int(extreme.sum())
    extreme_examples = (
        merged.loc[extreme, ["trade_date", "sector", "stock", "ret"]]
        .assign(
            trade_date=lambda x: x["trade_date"].dt.strftime("%Y-%m-%d"),
            ret=lambda x: (x["ret"] * 100.0).round(2),
        )
        .sort_values("ret", key=lambda s: s.abs(), ascending=False)
        .head(10)
        .to_dict(orient="records")
    )
    # 极端单日收益（|ret| > 30%）不参与聚合：分子分母同时剔除，
    # 避免新股/复牌等异常值把行业收益放大两个数量级。
    merged["ret_clean"] = merged["ret"].mask(extreme)
    merged["ret0"] = merged["ret_clean"].fillna(0.0)
    merged["w"] = merged["weight_prev"].where(
        (merged["weight_prev"] > 0.0) & (~extreme)
    )
    merged["wr"] = merged["w"] * merged["ret0"]
    merged["w_valid_ret"] = merged["w"].where(merged["ret"].notna())

    grouped = merged.groupby(["trade_date", "sector"], sort=False)
    agg = pd.DataFrame(
        {
            "ret_weighted": grouped["wr"].sum() / grouped["w"].sum(),
            "ret_equal": grouped["ret_clean"].mean(),
            "n_stocks": grouped["stock"].size(),
            "n_priced": grouped["ret"].count(),
            "weight_coverage": grouped["w_valid_ret"].sum()
            / grouped["w"].sum(),
        }
    ).reset_index()
    agg["ret"] = agg["ret_weighted"].fillna(agg["ret_equal"])
    agg["sector"] = agg["sector"].astype(str)

    returns = _wide_from_long(agg, calendar, "ret")
    coverage = _wide_from_long(agg, calendar, "weight_coverage")
    returns = returns.fillna(0.0)
    level = (1.0 + returns).cumprod()

    coverage_stack = coverage.stack()
    metadata = {
        "source": "stock_aggregation_free_float_with_circ_mv_fallback",
        "freeze_date": (
            str(pd.Timestamp(freeze_date).date())
            if freeze_date is not None
            else None
        ),
        "stock_data_end": str(data_end.date()),
        "weight": "T-1 free_share * close, ffill free_share, fallback T-1 circ_mv",
        "n_membership_rows": int(len(membership)),
        "n_merged_rows": int(len(merged)),
        "n_sector_days": int(len(agg)),
        "extreme_return_clip": float(cfg.EXTREME_RETURN_CLIP),
        "n_extreme_return_rows": n_extreme,
        "extreme_return_share": (
            float(n_extreme / len(merged)) if len(merged) else None
        ),
        "extreme_return_examples": extreme_examples,
        "mean_weight_coverage": (
            float(coverage_stack.mean()) if len(coverage_stack) else None
        ),
        "min_weight_coverage": (
            float(coverage_stack.min()) if len(coverage_stack) else None
        ),
        "n_sector_days_below_90pct_coverage": int(
            (coverage < 0.90).sum().sum()
        ),
    }
    return SectorPanel(
        returns=returns,
        level=level,
        source="stock_aggregation_free_float",
        coverage=coverage,
        metadata=metadata,
    )


def compute_rps(
    level: pd.DataFrame, windows: Iterable[int] = cfg.SECTOR_WINDOWS
) -> dict[int, pd.DataFrame]:
    """N 日收益的横截面百分位（0=最弱，100=最强）。"""
    out: dict[int, pd.DataFrame] = {}
    for window in windows:
        ret_n = level / level.shift(int(window)) - 1.0
        out[int(window)] = cfg.percentile_rank_cs(ret_n)
    return out


def compute_raw_returns(
    level: pd.DataFrame, windows: Iterable[int] = cfg.SECTOR_WINDOWS
) -> dict[int, pd.DataFrame]:
    """N 日原始收益（用于 v2 的强度/广度/动量信号）。"""
    return {
        int(window): level / level.shift(int(window)) - 1.0
        for window in windows
    }
