# coding=utf-8
"""Project 26 合成单测：不依赖 D:/astock / pyarrow，可在 CI 运行。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


RESEARCH_DIR = (
    Path(__file__).resolve().parents[1]
    / "projects"
    / "Project_26_板块RPS择时"
    / "research"
)
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import backtest as p26_bt  # noqa: E402
import benchmark as p26_bm  # noqa: E402
import config as p26_cfg  # noqa: E402
import sector_rps as p26_sector  # noqa: E402
import signals as p26_sig  # noqa: E402


def _dates(n: int) -> pd.DatetimeIndex:
    return pd.date_range("2020-01-01", periods=n, freq="B")


def test_percentile_rank_cs_handles_nan():
    idx = pd.to_datetime(["2020-01-01", "2020-01-02"])
    frame = pd.DataFrame(
        {"a": [1.0, np.nan], "b": [2.0, 2.0], "c": [3.0, 3.0]},
        index=idx,
    )
    out = p26_cfg.percentile_rank_cs(frame)
    assert out.loc[idx[0], "a"] == 0.0
    assert out.loc[idx[0], "b"] == 50.0
    assert out.loc[idx[0], "c"] == 100.0
    assert np.isnan(out.loc[idx[1], "a"])
    assert out.loc[idx[1], "b"] == 0.0
    assert out.loc[idx[1], "c"] == 100.0


def test_gate_from_close_requires_full_window():
    idx = _dates(70)
    close = pd.Series(np.arange(1.0, 71.0), index=idx)
    gate = p26_sig.gate_from_close(close, window=60)
    assert not gate.iloc[:59].any()
    assert bool(gate.iloc[59])

    close2 = close.copy()
    close2.iloc[65:] = 10.0
    gate2 = p26_sig.gate_from_close(close2, window=60)
    assert not bool(gate2.iloc[65])


def test_topk_mean_selects_top_ranked_sectors():
    idx = _dates(2)
    rank = pd.DataFrame(
        [[10.0, 20.0, 30.0, 40.0, 50.0, 60.0], [60.0, 50.0, 40.0, 30.0, 20.0, 10.0]],
        index=idx,
        columns=list("abcdef"),
    )
    value = pd.DataFrame(
        [[0.01, 0.02, 0.03, 0.04, 0.05, 0.06], [0.06, 0.05, 0.04, 0.03, 0.02, 0.01]],
        index=idx,
        columns=list("abcdef"),
    )

    out = p26_sig.topk_mean(rank, value, k=5)

    assert out.iloc[0] == pytest.approx(np.mean([0.02, 0.03, 0.04, 0.05, 0.06]))
    assert out.iloc[1] == pytest.approx(np.mean([0.06, 0.05, 0.04, 0.03, 0.02]))


def test_build_signal_panel_v2_definitions_and_gate():
    """v2：S1=top-5 原始收益 > 0；S2=上涨行业占比 > 0.5；S3=S1 强度 5 日变化 > 0。"""
    idx = _dates(12)
    columns = list("abcdef")
    raw_rows = [
        [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01],
        [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01],
        [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01],
        [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01],
        [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01],
        [0.01, 0.02, 0.03, 0.04, 0.05, 0.06],
        [-0.01, -0.02, -0.03, -0.04, 0.05, 0.06],
        [-0.06, -0.05, -0.04, 0.01, 0.02, 0.03],
        [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01],
        [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01],
        [-0.06, -0.05, -0.04, -0.03, -0.02, -0.01],
        [0.01, 0.02, 0.03, 0.04, 0.05, 0.06],
    ]
    raw = {
        20: pd.DataFrame(raw_rows, index=idx, columns=columns)
    }
    rps = {20: p26_cfg.percentile_rank_cs(raw[20])}
    gate = pd.Series(False, index=idx)
    gate.iloc[[5, 6, 11]] = True

    panel = p26_sig.build_signal_panel(rps, raw, gate)

    expected_s1 = [False] * 12
    expected_s2 = [False] * 12
    expected_s3 = [False] * 12
    expected_s1[5] = expected_s1[6] = expected_s1[11] = True
    expected_s2[5] = expected_s2[11] = True
    expected_s3[5] = expected_s3[6] = expected_s3[7] = expected_s3[11] = True

    assert panel["buy_and_hold"].all()
    np.testing.assert_array_equal(panel["gate_only"], gate.to_numpy())
    np.testing.assert_array_equal(panel["S1_20"], expected_s1)
    np.testing.assert_array_equal(panel["S2_20"], expected_s2)
    np.testing.assert_array_equal(panel["S3_20"], expected_s3)
    np.testing.assert_array_equal(
        panel["S1_AND_gate_20"], np.logical_and(expected_s1, gate.to_numpy())
    )
    np.testing.assert_array_equal(
        panel["S2_AND_gate_20"], np.logical_and(expected_s2, gate.to_numpy())
    )
    np.testing.assert_array_equal(
        panel["S3_AND_gate_20"], np.logical_and(expected_s3, gate.to_numpy())
    )
    assert panel.loc[idx[5], "strength_20"] == pytest.approx(
        np.mean([0.02, 0.03, 0.04, 0.05, 0.06])
    )
    assert panel.loc[idx[5], "breadth_20"] == pytest.approx(1.0)
    assert panel.loc[idx[7], "breadth_20"] == pytest.approx(0.5)


def test_v1_signal_definitions_are_degenerate():
    """v1 直接对横截面百分位再统计：中位数恒 50、RPS>=80 恒 7/31、动量恒 0。"""
    rng = np.random.default_rng(26)
    idx = _dates(30)
    columns = [f"S{i:02d}" for i in range(31)]
    raw = pd.DataFrame(
        rng.normal(0.0, 0.05, size=(30, 31)), index=idx, columns=columns
    )
    rps = p26_cfg.percentile_rank_cs(raw)

    median = rps.median(axis=1)
    n_strong = (rps >= 80.0).sum(axis=1)
    momentum = median.diff(5)

    np.testing.assert_allclose(median.to_numpy(), 50.0)
    np.testing.assert_array_equal(n_strong.to_numpy(), np.full(30, 7))
    np.testing.assert_allclose(momentum.dropna().to_numpy(), 0.0, atol=1e-12)

    gate = pd.Series(True, index=idx)
    panel = p26_sig.build_signal_panel_v1({20: rps}, gate)
    for suffix in ("S1", "S2", "S3"):
        assert not panel[f"{suffix}_20"].any()
        assert not panel[f"{suffix}_AND_gate_20"].any()


def test_compute_raw_returns_matches_level_change():
    idx = _dates(30)
    level = pd.DataFrame(
        {"a": np.cumprod(np.full(30, 1.01)), "b": np.cumprod(np.full(30, 0.99))},
        index=idx,
    )

    raw = p26_sector.compute_raw_returns(level, [20])[20]

    assert raw.loc[idx[20], "a"] == pytest.approx(1.01**20 - 1.0)
    assert raw.loc[idx[20], "b"] == pytest.approx(0.99**20 - 1.0)
    assert raw.iloc[:20].isna().all().all()


def test_align_sector_signals_carries_bool_without_interpolating_strength():
    full = _dates(10)
    official = full.delete(5)
    idx = pd.DatetimeIndex(official)
    signals = pd.DataFrame(
        {
            "S1_20": [True, False, False, False, True, False, False, False, False],
            "strength_20": [0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09],
        },
        index=idx,
    )

    aligned = p26_sig.align_sector_signals(signals, full)

    assert aligned.index.equals(full)
    assert bool(aligned.loc[full[5], "S1_20"]) is True
    assert bool(aligned.loc[full[4], "S1_20"]) is True
    assert bool(aligned.loc[full[6], "S1_20"]) is False
    assert np.isnan(aligned.loc[full[5], "strength_20"])


def test_returns_from_close_first_row_is_nan_and_dropped():
    idx = _dates(4)
    close = pd.Series([100.0, 101.0, 100.0, 102.0], index=idx)

    ret = p26_bm.returns_from_close(close)

    assert np.isnan(ret.iloc[0])
    assert ret.iloc[1] == pytest.approx(0.01)


def test_run_backtest_executes_t_plus_two_and_charges_both_trades():
    idx = _dates(10)
    bench = pd.Series(0.01, index=idx)
    signal = pd.Series(False, index=idx)
    signal.iloc[1] = True
    sample = idx[2:]

    daily = p26_bt.run_backtest(bench, signal, sample, cost_bps=5)

    assert daily.index.equals(sample)
    assert daily["position"].tolist() == [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    assert daily.loc[sample[1], "cost"] == pytest.approx(0.0005)
    assert daily.loc[sample[2], "cost"] == pytest.approx(0.0005)
    assert daily.loc[sample[1], "strat_ret"] == pytest.approx(0.0095)
    assert daily.loc[sample[2], "strat_ret"] == pytest.approx(-0.0005)
    assert daily["cost"].sum() == pytest.approx(0.001)


def test_run_backtest_buy_and_hold_invests_on_first_sample_day():
    idx = _dates(6)
    bench = pd.Series(0.001, index=idx)
    signal = pd.Series(True, index=idx)
    sample = idx[2:]

    daily = p26_bt.run_backtest(bench, signal, sample)

    assert daily["position"].iloc[0] == 1.0
    assert daily["trade"].iloc[0] == 1.0
    assert daily["cost"].iloc[0] == pytest.approx(0.0005)
    assert daily["position"].diff().abs().iloc[1:].sum() == 0.0


def test_run_backtest_rejects_missing_benchmark_returns():
    idx = _dates(5)
    bench = pd.Series(0.0, index=idx)
    bench.iloc[2] = np.nan
    signal = pd.Series(True, index=idx)
    with pytest.raises(ValueError, match="基准收益在样本日缺失"):
        p26_bt.run_backtest(bench, signal, idx)


def test_compute_metrics_known_values():
    idx = _dates(4)
    ret = pd.Series([0.10, -0.20, 0.05, 0.0], index=idx)
    nav = (1.0 + ret).cumprod()
    daily = pd.DataFrame(
        {
            "strat_ret": ret,
            "position": [1.0, 1.0, 0.0, 0.0],
            "nav": nav,
        }
    )

    metrics = p26_bt.compute_metrics(daily)

    expected_nav = 1.10 * 0.80 * 1.05
    assert metrics["cumulative_return"] == pytest.approx(expected_nav - 1.0)
    assert metrics["max_drawdown"] == pytest.approx(0.88 / 1.10 - 1.0)
    expected_sharpe = ret.mean() / ret.std(ddof=1) * np.sqrt(252)
    assert metrics["sharpe"] == pytest.approx(expected_sharpe)
    assert metrics["daily_win_rate"] == pytest.approx(0.5)
    assert metrics["exposure"] == pytest.approx(0.5)
    assert metrics["buy_count"] == 1
    assert metrics["sell_count"] == 1
    assert metrics["avg_hold_days"] == pytest.approx(2.0)
    assert metrics["n_zero_days"] == 1
    assert metrics["n_nonzero_days"] == 3


def test_compute_rps_is_truncation_invariant():
    rng = np.random.default_rng(26)
    idx = _dates(80)
    level = pd.DataFrame(
        np.cumprod(1.0 + rng.normal(0.0, 0.01, size=(80, 5)), axis=0),
        index=idx,
        columns=[f"S{i}" for i in range(5)],
    )
    full = p26_sector.compute_rps(level, [20])[20]

    for position in (25, 40, 79):
        truncated = p26_sector.compute_rps(
            level.iloc[: position + 1], [20]
        )[20]
        np.testing.assert_array_equal(
            full.iloc[position].to_numpy(dtype=float),
            truncated.iloc[position].to_numpy(dtype=float),
        )


def _criteria_payload() -> dict:
    return {
        "criteria": {
            "vs_buy_and_hold": {
                "min_sharpe_improvement": 0.10,
                "min_max_drawdown_reduction_pct": 30,
                "min_annual_return_ratio": 0.80,
            },
            "vs_gate_only": {
                "min_sharpe_improvement": 0.10,
                "max_drawdown_must_not_be_worse": True,
                "min_annual_return_ratio": 0.90,
            },
        }
    }


def _make_summary(
    overrides: dict[tuple[str, str], dict[str, float]] | None = None,
) -> pd.DataFrame:
    overrides = overrides or {}
    cells = [
        ("long", "CSI300"),
        ("long", "CSI500"),
        ("short", "CSI300"),
        ("short", "CSI500"),
    ]
    rows: list[dict] = []
    for sample, benchmark in cells:
        values = {
            "buy_and_hold": {
                "sharpe": 1.00,
                "max_drawdown": -0.20,
                "annualized_return": 0.10,
            },
            "gate_only": {
                "sharpe": 1.05,
                "max_drawdown": -0.12,
                "annualized_return": 0.09,
            },
            "S1_AND_gate": {
                "sharpe": 1.20,
                "max_drawdown": -0.10,
                "annualized_return": 0.09,
            },
        }
        for variant, patch in overrides.get((sample, benchmark), {}).items():
            values[variant].update(patch)
        for variant, metrics in values.items():
            rows.append(
                {
                    "sample": sample,
                    "benchmark": benchmark,
                    "variant": variant,
                    "family": variant,
                    "window": 20 if variant == "S1_AND_gate" else 0,
                    **metrics,
                }
            )
    return pd.DataFrame(rows)


def test_evaluate_criteria_all_cells_pass_is_established():
    result = p26_bt.evaluate_criteria(_make_summary(), _criteria_payload())
    assert result["verdict"] == "成立"
    assert result["all_cells_passed"] is True
    assert all(cell["passed"] for cell in result["cells"])


def test_evaluate_criteria_primary_cell_failure_is_not_established():
    summary = _make_summary(
        {("long", "CSI300"): {"S1_AND_gate": {"sharpe": 1.00}}}
    )
    result = p26_bt.evaluate_criteria(summary, _criteria_payload())
    assert result["verdict"] == "不成立"
    assert result["primary_cell_passed"] is False
    assert "vs_buy_and_hold_sharpe" in result["cells"][0]["failed_checks"]


def test_evaluate_criteria_non_primary_cell_failure_is_insufficient():
    summary = _make_summary(
        {("short", "CSI500"): {"S1_AND_gate": {"annualized_return": 0.07}}}
    )
    result = p26_bt.evaluate_criteria(summary, _criteria_payload())
    assert result["verdict"] == "证据不足"
    assert result["primary_cell_passed"] is True
    assert result["all_cells_passed"] is False
