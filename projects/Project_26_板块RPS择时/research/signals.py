# coding=utf-8
"""板块 RPS 择时信号（v2：原始收益口径）与大盘门控。"""

from __future__ import annotations

import numpy as np
import pandas as pd

import config as cfg


SIGNAL_VARIANTS: tuple[str, ...] = ("S1", "S2", "S3")


def gate_from_close(close: pd.Series, window: int = 60) -> pd.Series:
    """收盘价 > N 日移动平均；数据不足时视为关。"""
    close = close.astype(float).sort_index()
    ma = close.rolling(window, min_periods=window).mean()
    return ((close > ma) & ma.notna()).fillna(False)


def topk_mean(
    rank_frame: pd.DataFrame,
    value_frame: pd.DataFrame,
    k: int,
) -> pd.Series:
    """按 rank_frame 每行取前 k 名，返回对应 value_frame 的等权均值。"""
    rank_frame = rank_frame.reindex_like(value_frame)
    ranks = rank_frame.to_numpy(dtype=float)
    values = value_frame.to_numpy(dtype=float)
    if ranks.shape != values.shape:
        raise ValueError("rank_frame 与 value_frame 形状不一致")
    k = int(k)
    if k <= 0 or k > ranks.shape[1]:
        raise ValueError(f"topk_mean 的 k={k} 越界")
    fill = np.where(np.isnan(ranks), -np.inf, ranks)
    order = np.argsort(-fill, axis=1, kind="stable")[:, :k]
    picked = np.take_along_axis(values, order, axis=1)
    has_any = np.isfinite(picked).any(axis=1)
    out = np.full(ranks.shape[0], np.nan)
    if has_any.any():
        out[has_any] = np.nanmean(picked[has_any], axis=1)
    return pd.Series(out, index=value_frame.index)


def build_sector_signals(
    rps: dict[int, pd.DataFrame],
    raw_returns: dict[int, pd.DataFrame],
) -> pd.DataFrame:
    """生成 v2 的 S1/S2/S3（不含大盘门控）。

    - S1 强度：按 RPS_N 排序取前 K 个行业，其原始 N 日收益等权均值 > 0；
    - S2 广度：原始 N 日收益 > 0 的行业数 / 有效行业数 > 0.5；
    - S3 动量：S1 强度指标的 5 个交易日变化 > 0。
    """
    if not rps:
        raise ValueError("rps 不能为空")
    index = next(iter(rps.values())).index
    out = pd.DataFrame(index=index)
    for window in sorted(rps):
        if int(window) not in raw_returns:
            raise KeyError(f"缺少 {window} 日原始收益")
        value = raw_returns[int(window)].reindex(index)
        rank = rps[int(window)].reindex(index)

        strength = topk_mean(rank, value, cfg.TOP_K)
        valid = value.notna().sum(axis=1)
        breadth = (value > 0.0).sum(axis=1) / valid.replace(0, np.nan)

        out[f"S1_{window}"] = (strength > 0.0).fillna(False)
        out[f"S2_{window}"] = (breadth > cfg.BREADTH_THRESHOLD).fillna(False)
        out[f"S3_{window}"] = (
            strength.diff(cfg.MOMENTUM_LOOKBACK) > 0.0
        ).fillna(False)
        out[f"strength_{window}"] = strength
        out[f"breadth_{window}"] = breadth
    return out


def attach_gate(sector_signals: pd.DataFrame, gate: pd.Series) -> pd.DataFrame:
    """把大盘门控并入信号面板，生成 *_AND_gate 列。"""
    index = sector_signals.index
    gate = gate.reindex(index).fillna(False).astype(bool)
    out = sector_signals.copy()
    out["gate_only"] = gate
    out["buy_and_hold"] = True
    for window in cfg.SECTOR_WINDOWS:
        for variant in SIGNAL_VARIANTS:
            column = f"{variant}_{window}"
            if column not in out.columns:
                continue
            out[f"{variant}_AND_gate_{window}"] = (
                out[column].astype(bool) & gate
            )
    return out


def align_sector_signals(
    sector_signals: pd.DataFrame,
    target_index: pd.DatetimeIndex,
) -> pd.DataFrame:
    """把官方行业日期上的布尔信号对齐到股票日历。

    仅用于补齐 2026-08-11 这类官方行业指数缺日：该日信号沿用上一
    交易日已知值。只对布尔信号列 ffill，不对原始收益/强度做插值。
    """
    target_index = pd.DatetimeIndex(sorted(pd.to_datetime(target_index).unique()))
    bool_cols = [
        c
        for c in sector_signals.columns
        if not c.startswith(("strength_", "breadth_"))
    ]
    numeric_cols = [c for c in sector_signals.columns if c not in bool_cols]
    aligned = pd.DataFrame(index=target_index)
    for column in bool_cols:
        aligned[column] = (
            sector_signals[column]
            .reindex(target_index)
            .ffill()
            .fillna(False)
            .astype(bool)
        )
    for column in numeric_cols:
        aligned[column] = sector_signals[column].reindex(target_index)
    return aligned


def build_signal_panel(
    rps: dict[int, pd.DataFrame],
    raw_returns: dict[int, pd.DataFrame],
    gate: pd.Series,
) -> pd.DataFrame:
    """同索引场景：生成 v2 信号并直接 AND 大盘门控。"""
    sector = build_sector_signals(rps, raw_returns)
    return attach_gate(sector, gate)


def build_signal_panel_v1(
    rps: dict[int, pd.DataFrame],
    gate: pd.Series,
) -> pd.DataFrame:
    """v1 定义（仅用于退化审计与单测，不参与 v2 主结果）。"""
    if not rps:
        raise ValueError("rps 不能为空")
    index = next(iter(rps.values())).index
    gate = gate.reindex(index).fillna(False).astype(bool)
    out = pd.DataFrame(index=index)
    out["gate_only"] = gate
    out["buy_and_hold"] = True
    for window, frame in sorted(rps.items()):
        frame = frame.reindex(index=index)
        n_valid = frame.notna().sum(axis=1)
        median = frame.median(axis=1)
        share_strong = (frame >= 80.0).sum(axis=1) / n_valid.replace(0, np.nan)
        s1 = (median > 60.0).fillna(False)
        s2 = (share_strong > 0.25).fillna(False)
        s3 = (median.diff(5) > 0.0).fillna(False)
        out[f"S1_{window}"] = s1
        out[f"S2_{window}"] = s2
        out[f"S3_{window}"] = s3
        out[f"S1_AND_gate_{window}"] = s1 & gate
        out[f"S2_AND_gate_{window}"] = s2 & gate
        out[f"S3_AND_gate_{window}"] = s3 & gate
    return out
