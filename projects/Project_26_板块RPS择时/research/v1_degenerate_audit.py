# coding=utf-8
"""v1 信号退化审计：证明 v1 是「不可检验」而不是「策略被证伪」。"""

from __future__ import annotations

import pandas as pd

import backtest as bt
import benchmark as bm
import config as cfg
import sector_rps
import signals as sig


LONG_WARMUP_START = "2017-12-01"


def _index_close(code: str) -> pd.Series:
    df = cfg.load_index_daily(code, ["trade_date", "close"])
    df = df.sort_values("trade_date").set_index("trade_date")
    return df["close"].astype(float)


def _gate(calendar: pd.DatetimeIndex) -> pd.Series:
    gate_native = sig.gate_from_close(_index_close("000300.SH"))
    return gate_native.reindex(calendar).ffill().fillna(False).astype(bool)


def _metrics(daily: pd.DataFrame) -> dict:
    m = bt.compute_metrics(daily)
    keep = (
        "cumulative_return",
        "annualized_return",
        "max_drawdown",
        "sharpe",
        "exposure",
        "buy_count",
        "sell_count",
        "avg_hold_days",
        "n_days",
    )
    return {key: m[key] for key in keep}


def run() -> dict:
    cfg.ensure_dirs()
    start, end = cfg.SAMPLES["long"]
    warm_cal = cfg.read_stock_calendar(LONG_WARMUP_START, end)
    sample_cal = warm_cal[
        (warm_cal >= pd.Timestamp(start)) & (warm_cal <= pd.Timestamp(end))
    ]
    panel = sector_rps.official_sector_panel(LONG_WARMUP_START, end)
    panel.level = panel.level.reindex(warm_cal)
    rps20 = sector_rps.compute_rps(panel.level, [20])[20]
    gate = _gate(warm_cal)
    panel_v1 = sig.build_signal_panel_v1({20: rps20}, gate)

    sample_rps = rps20.reindex(sample_cal)
    n_valid = sample_rps.notna().sum(axis=1)
    median = sample_rps.median(axis=1)
    share = (sample_rps >= 80.0).sum(axis=1) / n_valid.replace(0, float("nan"))
    median_diff = median.diff(5)
    median_unique = sorted(float(x) for x in median.dropna().unique())
    share_unique = sorted(float(x) for x in share.dropna().unique())
    expected_share = 7.0 / 31.0

    triggers = {}
    for variant in ("S1", "S2", "S3"):
        triggers[f"{variant}_20"] = int(
            panel_v1[f"{variant}_20"].reindex(sample_cal).sum()
        )
        triggers[f"{variant}_AND_gate_20"] = int(
            panel_v1[f"{variant}_AND_gate_20"].reindex(sample_cal).sum()
        )

    bench = bm.official_benchmark_returns(
        cfg.BENCHMARKS["CSI300"], start, end
    )
    bench_ret = bench.returns.reindex(sample_cal)
    metrics = {}
    for variant in (
        "S1_20",
        "S2_20",
        "S3_20",
        "S1_AND_gate_20",
        "S2_AND_gate_20",
        "S3_AND_gate_20",
    ):
        daily = bt.run_backtest(bench_ret, panel_v1[variant], sample_cal)
        metrics[variant] = _metrics(daily)

    all_median_50 = bool(
        len(median.dropna()) > 0 and (median.dropna() == 50.0).all()
    )
    all_share_expected = bool(
        len(share.dropna()) > 0
        and ((share.dropna() - expected_share).abs() < 1e-12).all()
    )
    payload = {
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sample": {
            "start": str(sample_cal.min().date()),
            "end": str(sample_cal.max().date()),
            "n_days": int(len(sample_cal)),
        },
        "n_sectors": int(len(cfg.SW_L1_CODES)),
        "constancy": {
            "n_days_with_valid_rps": int(len(median.dropna())),
            "median_unique_values": median_unique,
            "median_all_equal_50": all_median_50,
            "share_unique_values": share_unique,
            "expected_share": expected_share,
            "share_all_equal_expected": all_share_expected,
            "median_5d_change_max_abs": float(median_diff.abs().max()),
        },
        "trigger_counts": triggers,
        "metrics_csi300": metrics,
        "conclusion": (
            "v1 的 S1/S2/S3 在 31 个行业的平均秩百分位下必然恒为 0 次触发；"
            "这是定义数学退化导致的不可检验，不是策略被证伪。"
        ),
    }
    cfg.save_json(cfg.RESULTS_DIR / "v1_degenerate_check.json", payload)
    return payload


def main() -> None:
    cfg.setup_stdout()
    payload = run()
    print(
        "[v1_audit] median unique:",
        payload["constancy"]["median_unique_values"],
    )
    print(
        "[v1_audit] share unique:",
        payload["constancy"]["share_unique_values"],
    )
    print("[v1_audit] triggers:", payload["trigger_counts"])


if __name__ == "__main__":
    main()
