# coding=utf-8
"""固定基准的开/关仓回测与预注册判据评估。"""

from __future__ import annotations

from typing import Iterable

import numpy as np
import pandas as pd
import yaml

import config as cfg
import signals as sig


def run_backtest(
    bench_ret: pd.Series,
    signal_full: pd.Series,
    sample_dates: pd.DatetimeIndex,
    cost_bps: float = cfg.COST_BPS,
) -> pd.DataFrame:
    """T 日收盘确认、T+1 日收盘执行，因此持仓 = signal.shift(2)。

    signal_full 必须覆盖样本前的预热期，这样样本首日也能按 T-2 的
    已知信号决定是否已在场；买入持有由调用方传入全 True 序列。
    """
    sample_dates = pd.DatetimeIndex(sorted(pd.to_datetime(sample_dates).unique()))
    signal_full = signal_full.sort_index().fillna(False).astype(bool)
    position_full = signal_full.shift(2).astype(float)
    position = position_full.reindex(sample_dates).fillna(0.0)

    bench = bench_ret.reindex(sample_dates).astype(float)
    if bench.isna().any():
        missing = [str(d.date()) for d in bench.index[bench.isna()][:5]]
        raise ValueError(f"基准收益在样本日缺失: {missing}")
    trade = position.diff().abs()
    if len(trade):
        trade.iloc[0] = abs(position.iloc[0])
    cost = trade * (float(cost_bps) / 10000.0)
    strat_ret = position * bench - cost
    nav = (1.0 + strat_ret).cumprod()
    daily = pd.DataFrame(
        {
            "bench_ret": bench,
            "position": position,
            "trade": trade,
            "cost": cost,
            "strat_ret": strat_ret,
            "nav": nav,
        }
    )
    return daily


def compute_metrics(daily: pd.DataFrame) -> dict:
    ret = daily["strat_ret"].astype(float)
    pos = daily["position"].astype(float)
    nav = daily["nav"].astype(float)
    n_days = int(len(ret))
    if n_days == 0:
        raise ValueError("空回测序列")

    final_nav = float(nav.iloc[-1])
    cumulative = final_nav - 1.0
    annualized = final_nav ** (cfg.TRADING_DAYS / n_days) - 1.0
    drawdown = nav / nav.cummax() - 1.0
    max_drawdown = float(drawdown.min())
    std = float(ret.std(ddof=1)) if n_days > 1 else 0.0
    sharpe = (
        float(ret.mean()) / std * np.sqrt(cfg.TRADING_DAYS) if std > 0 else 0.0
    )

    nonzero = ret.loc[ret.ne(0.0)]
    daily_win_rate = (
        float((ret > 0).sum()) / n_days if n_days else 0.0
    )
    monthly = (1.0 + ret).resample("ME").prod() - 1.0
    monthly_win_rate = (
        float((monthly > 0).sum()) / len(monthly) if len(monthly) else 0.0
    )

    prev = pos.shift(1).fillna(0.0)
    buys = int(((pos > 0.5) & (prev < 0.5)).sum())
    sells = int(((pos < 0.5) & (prev > 0.5)).sum())
    hold_days = float(pos.sum())
    avg_hold = hold_days / buys if buys else 0.0

    return {
        "final_nav": final_nav,
        "cumulative_return": float(cumulative),
        "annualized_return": float(annualized),
        "max_drawdown": max_drawdown,
        "sharpe": float(sharpe),
        "daily_win_rate": daily_win_rate,
        "monthly_win_rate": monthly_win_rate,
        "exposure": float(pos.mean()),
        "buy_count": buys,
        "sell_count": sells,
        "avg_hold_days": float(avg_hold),
        "n_days": n_days,
        "n_months": int(len(monthly)),
        "n_positive_days": int((ret > 0).sum()),
        "n_negative_days": int((ret < 0).sum()),
        "n_zero_days": int((ret == 0).sum()),
        "n_nonzero_days": int(len(nonzero)),
    }


def _signal_for(
    panel: pd.DataFrame,
    variant: str,
    window: int,
) -> pd.Series:
    if variant == "buy_and_hold":
        return pd.Series(True, index=panel.index)
    if variant == "gate_only":
        return panel["gate_only"].astype(bool)
    column = (
        f"{variant}_{window}"
        if "_AND_gate" not in variant
        else f"{variant}_{window}"
    )
    if column not in panel.columns:
        raise KeyError(f"信号列不存在: {column}")
    return panel[column].astype(bool)


def build_summary(
    panel: pd.DataFrame,
    bench_ret: pd.Series,
    sample: str,
    benchmark: str,
    collect_daily: bool = False,
):
    """返回某样本 × 基准下所有变体的指标。"""
    sample_dates = pd.DatetimeIndex(bench_ret.index)
    rows: list[dict] = []
    daily_rows: list[pd.DataFrame] = []

    def _record(
        variant: str,
        family: str,
        window: int,
        signal: pd.Series,
    ) -> None:
        daily = run_backtest(bench_ret, signal, sample_dates)
        row = {
            "sample": sample,
            "benchmark": benchmark,
            "variant": variant,
            "family": family,
            "window": window,
        }
        row.update(compute_metrics(daily))
        rows.append(row)
        if collect_daily:
            frame = daily.reset_index().rename(
                columns={"index": "trade_date"}
            )
            frame["sample"] = sample
            frame["benchmark"] = benchmark
            frame["variant"] = variant
            frame["family"] = family
            frame["window"] = window
            daily_rows.append(frame)

    controls = [
        ("buy_and_hold", "buy_and_hold", 0),
        ("gate_only", "gate_only", 0),
    ]
    for variant, family, window in controls:
        signal = _signal_for(panel, variant, window)
        _record(variant, family, window, signal)

    for window in cfg.SECTOR_WINDOWS:
        for variant in sig.SIGNAL_VARIANTS:
            for family, suffix in (
                ("sector_only", ""),
                ("sector_and_gate", "_AND_gate"),
            ):
                full_variant = f"{variant}{suffix}"
                signal = _signal_for(panel, full_variant, window)
                _record(full_variant, family, window, signal)

    summary = pd.DataFrame(rows)
    if collect_daily:
        return summary, pd.concat(daily_rows, ignore_index=True)
    return summary


def load_criteria() -> dict:
    with cfg.PREREG_PATH.open("r", encoding="utf-8") as fh:
        payload = yaml.safe_load(fh)
    return payload


def _lookup(
    summary: pd.DataFrame,
    sample: str,
    benchmark: str,
    variant: str,
    window: int,
) -> pd.Series:
    hit = summary.loc[
        (summary["sample"] == sample)
        & (summary["benchmark"] == benchmark)
        & (summary["variant"] == variant)
        & (summary["window"] == window)
    ]
    if len(hit) != 1:
        raise KeyError(
            f"汇总行不唯一/缺失: {sample}/{benchmark}/{variant}/{window} -> {len(hit)}"
        )
    return hit.iloc[0]


def evaluate_criteria(
    summary: pd.DataFrame,
    criteria_payload: dict | None = None,
) -> dict:
    """按冻结 YAML 的四格 A+B 判据给出成立/不成立/证据不足。"""
    payload = criteria_payload or load_criteria()
    criteria = payload["criteria"]
    vs_bh = criteria["vs_buy_and_hold"]
    vs_gate = criteria["vs_gate_only"]
    min_sharpe_bh = float(vs_bh["min_sharpe_improvement"])
    min_mdd_reduction = float(vs_bh["min_max_drawdown_reduction_pct"])
    min_ann_ratio_bh = float(vs_bh["min_annual_return_ratio"])
    min_sharpe_gate = float(vs_gate["min_sharpe_improvement"])
    min_ann_ratio_gate = float(vs_gate["min_annual_return_ratio"])

    cells = [
        ("long", "CSI300"),
        ("long", "CSI500"),
        ("short", "CSI300"),
        ("short", "CSI500"),
    ]
    results: list[dict] = []
    for sample, benchmark in cells:
        primary = _lookup(
            summary, sample, benchmark, cfg.PRIMARY_VARIANT, cfg.PRIMARY_WINDOW
        )
        bh = _lookup(summary, sample, benchmark, "buy_and_hold", 0)
        gate = _lookup(summary, sample, benchmark, "gate_only", 0)

        bh_mdd_abs = abs(float(bh["max_drawdown"]))
        gate_mdd_abs = abs(float(gate["max_drawdown"]))
        primary_mdd_abs = abs(float(primary["max_drawdown"]))
        mdd_reduction_pct = (
            (1.0 - primary_mdd_abs / bh_mdd_abs) * 100.0
            if bh_mdd_abs > 0
            else 0.0
        )

        checks = {
            "vs_buy_and_hold_sharpe": float(primary["sharpe"])
            >= float(bh["sharpe"]) + min_sharpe_bh,
            "vs_buy_and_hold_mdd": mdd_reduction_pct >= min_mdd_reduction,
            "vs_buy_and_hold_annual_return": float(
                primary["annualized_return"]
            )
            >= min_ann_ratio_bh * float(bh["annualized_return"]),
            "vs_gate_only_sharpe": float(primary["sharpe"])
            >= float(gate["sharpe"]) + min_sharpe_gate,
            "vs_gate_only_mdd": primary_mdd_abs <= gate_mdd_abs + 1e-12,
            "vs_gate_only_annual_return": float(
                primary["annualized_return"]
            )
            >= min_ann_ratio_gate * float(gate["annualized_return"]),
        }
        bh_ann = float(bh["annualized_return"])
        gate_ann = float(gate["annualized_return"])
        primary_ann = float(primary["annualized_return"])
        results.append(
            {
                "sample": sample,
                "benchmark": benchmark,
                "variant": cfg.PRIMARY_VARIANT,
                "window": cfg.PRIMARY_WINDOW,
                "primary": primary.to_dict(),
                "buy_and_hold": bh.to_dict(),
                "gate_only": gate.to_dict(),
                "mdd_reduction_vs_bh_pct": float(mdd_reduction_pct),
                "sharpe_improvement_vs_bh": float(
                    primary["sharpe"]
                )
                - float(bh["sharpe"]),
                "sharpe_improvement_vs_gate": float(
                    primary["sharpe"]
                )
                - float(gate["sharpe"]),
                "annual_return_ratio_vs_bh": (
                    primary_ann / bh_ann if bh_ann != 0.0 else None
                ),
                "annual_return_ratio_vs_gate": (
                    primary_ann / gate_ann if gate_ann != 0.0 else None
                ),
                "checks": {k: bool(v) for k, v in checks.items()},
                "passed": bool(all(checks.values())),
                "failed_checks": [k for k, v in checks.items() if not v],
            }
        )

    primary_cell = results[0]
    all_pass = all(cell["passed"] for cell in results)
    if not primary_cell["passed"]:
        verdict = "不成立"
    elif all_pass:
        verdict = "成立"
    else:
        verdict = "证据不足"

    return {
        "verdict": verdict,
        "all_cells_passed": bool(all_pass),
        "primary_cell_passed": bool(primary_cell["passed"]),
        "criteria": {
            "vs_buy_and_hold": vs_bh,
            "vs_gate_only": vs_gate,
        },
        "cells": results,
    }
