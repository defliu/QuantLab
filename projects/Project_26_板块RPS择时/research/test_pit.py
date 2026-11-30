# coding=utf-8
"""PIT 自检：删除 T 日之后的所有数据，T 日指标与信号必须逐位不变。"""

from __future__ import annotations

import numpy as np
import pandas as pd

import config as cfg
import sector_rps
import signals as sig


LONG_WARMUP_START = "2017-12-01"
LONG_END = "2025-12-31"
SHORT_WARMUP_START = "2025-09-01"
SHORT_END = "2026-09-30"
HOLE_DATE = pd.Timestamp("2026-08-11")


def _compare_row(
    full: pd.Series,
    truncated: pd.Series,
) -> tuple[bool, float]:
    a = np.asarray(full.to_numpy(dtype=float))
    b = np.asarray(truncated.to_numpy(dtype=float))
    if a.shape != b.shape:
        return False, float("inf")
    if np.array_equal(a, b, equal_nan=True):
        return True, 0.0
    both_nan = np.isnan(a) & np.isnan(b)
    diff = np.abs(a - b)
    diff[both_nan] = 0.0
    if np.isnan(diff).any():
        return False, float("inf")
    return False, float(np.nanmax(diff))


def _compare_bool_row(
    full: pd.Series,
    truncated: pd.Series,
) -> tuple[bool, float]:
    a = full.astype(bool).to_numpy()
    b = truncated.astype(bool).to_numpy()
    if a.shape != b.shape:
        return False, float("inf")
    if a.size == 0:
        return True, 0.0
    diff = np.abs(a.astype(int) - b.astype(int)).max()
    return bool(np.array_equal(a, b)), float(diff)


def _record(
    checks: list[dict],
    source: str,
    date: pd.Timestamp,
    item: str,
    passed: bool,
    max_abs_diff: float,
) -> None:
    checks.append(
        {
            "source": source,
            "date": str(pd.Timestamp(date).date()),
            "item": item,
            "passed": bool(passed),
            "max_abs_diff": float(max_abs_diff),
        }
    )


def _official_rps_and_signal_checks() -> dict:
    panel = sector_rps.official_sector_panel(LONG_WARMUP_START, LONG_END)
    full_rps = sector_rps.compute_rps(panel.level, cfg.SECTOR_WINDOWS)
    full_raw = sector_rps.compute_raw_returns(
        panel.level, cfg.SECTOR_WINDOWS
    )
    full_signals = sig.build_sector_signals(full_rps, full_raw)
    calendar = panel.level.index

    picked_positions = [
        p
        for p in (140, 300, 700, 1100, 1500, len(calendar) - 1)
        if 0 <= p < len(calendar)
    ]
    dates = [calendar[p] for p in picked_positions]

    checks: list[dict] = []
    for date in dates:
        truncated_level = panel.level.loc[:date]
        trunc_rps = sector_rps.compute_rps(
            truncated_level, cfg.SECTOR_WINDOWS
        )
        trunc_raw = sector_rps.compute_raw_returns(
            truncated_level, cfg.SECTOR_WINDOWS
        )
        for window in cfg.SECTOR_WINDOWS:
            ok, diff = _compare_row(
                full_rps[window].loc[date], trunc_rps[window].loc[date]
            )
            _record(
                checks,
                "official_sw_l1_rps",
                date,
                f"RPS{window}",
                ok,
                diff,
            )
            ok, diff = _compare_row(
                full_raw[window].loc[date], trunc_raw[window].loc[date]
            )
            _record(
                checks,
                "official_sw_l1_raw_return",
                date,
                f"RET{window}",
                ok,
                diff,
            )

        trunc_signals = sig.build_sector_signals(trunc_rps, trunc_raw)
        for window in cfg.SECTOR_WINDOWS:
            for variant in sig.SIGNAL_VARIANTS:
                column = f"{variant}_{window}"
                ok, diff = _compare_bool_row(
                    full_signals[column].loc[[date]],
                    trunc_signals[column].loc[[date]],
                )
                _record(
                    checks,
                    "official_sw_l1_signal",
                    date,
                    column,
                    ok,
                    diff,
                )

    return {
        "n_checks": len(checks),
        "n_failed": int(sum(not c["passed"] for c in checks)),
        "dates": [str(pd.Timestamp(d).date()) for d in dates],
        "checks": checks,
        "definition": (
            "官方申万一级指数在 T 日截断后重算 N 日收益、RPS 与 v2 信号；"
            "T 日 31 个行业的数值与布尔值必须与全量计算逐位一致。"
        ),
    }


def _gate_checks() -> dict:
    close = cfg.load_index_daily("000300.SH", ["trade_date", "close"])
    close = close.set_index("trade_date")["close"].astype(float).sort_index()
    full_gate = sig.gate_from_close(close)

    long_cal = cfg.read_stock_calendar(LONG_WARMUP_START, LONG_END)
    short_cal = cfg.read_stock_calendar(SHORT_WARMUP_START, SHORT_END)
    sample_long = long_cal[
        (long_cal >= pd.Timestamp("2019-01-01"))
        & (long_cal <= pd.Timestamp(LONG_END))
    ]
    sample_short = short_cal[
        (short_cal >= pd.Timestamp("2026-07-03"))
        & (short_cal <= pd.Timestamp(SHORT_END))
    ]
    dates = [
        sample_long[0],
        sample_long[len(sample_long) // 2],
        sample_long[-1],
        sample_short[0],
        sample_short[len(sample_short) // 2],
        sample_short[-1],
    ]

    checks: list[dict] = []
    for date in dates:
        trunc_gate = sig.gate_from_close(close.loc[:date])
        ok, diff = _compare_bool_row(
            full_gate.loc[[date]], trunc_gate.loc[[date]]
        )
        _record(
            checks,
            "official_000300_gate",
            date,
            "close>MA60",
            ok,
            diff,
        )
    return {
        "n_checks": len(checks),
        "n_failed": int(sum(not c["passed"] for c in checks)),
        "dates": [str(pd.Timestamp(d).date()) for d in dates],
        "checks": checks,
        "definition": (
            "官方 000300 收盘价在 T 日截断后重算 MA60 与门控；"
            "T 日门控布尔值必须与全量计算一致。"
        ),
    }


def _alignment_checks() -> dict:
    """2026-08-11 官方申万缺行：布尔信号只能沿用 08-10，数值不得插值。"""
    panel = sector_rps.official_sector_panel(
        SHORT_WARMUP_START, SHORT_END
    )
    rps = sector_rps.compute_rps(panel.level, cfg.SECTOR_WINDOWS)
    raw = sector_rps.compute_raw_returns(panel.level, cfg.SECTOR_WINDOWS)
    sector_signals = sig.build_sector_signals(rps, raw)
    target = cfg.read_stock_calendar(SHORT_WARMUP_START, SHORT_END)
    aligned = sig.align_sector_signals(sector_signals, target)

    prev_date = panel.level.index[panel.level.index < HOLE_DATE].max()
    checks: list[dict] = []
    for window in cfg.SECTOR_WINDOWS:
        for variant in sig.SIGNAL_VARIANTS:
            column = f"{variant}_{window}"
            expected = bool(sector_signals.loc[prev_date, column])
            observed = bool(aligned.loc[HOLE_DATE, column])
            _record(
                checks,
                "short_gap_boolean_ffill",
                HOLE_DATE,
                column,
                expected == observed,
                0.0 if expected == observed else 1.0,
            )
        for column in (f"strength_{window}", f"breadth_{window}"):
            observed_nan = bool(pd.isna(aligned.loc[HOLE_DATE, column]))
            _record(
                checks,
                "short_gap_numeric_no_interpolation",
                HOLE_DATE,
                column,
                observed_nan,
                0.0 if observed_nan else 1.0,
            )
    return {
        "n_checks": len(checks),
        "n_failed": int(sum(not c["passed"] for c in checks)),
        "hole_date": str(HOLE_DATE.date()),
        "previous_sector_date": str(prev_date.date()),
        "checks": checks,
        "definition": (
            "2026-08-11 官方申万指数无行情。对齐到个股日历后，"
            "S1/S2/S3 布尔信号必须等于 2026-08-10 的已知值；"
            "strength/breadth 数值必须保持缺省，不得插值。"
        ),
    }


def _aggregated_checks() -> dict:
    """个股聚合只作交叉校验，但同样必须通过截断重算。"""
    calendar = cfg.read_stock_calendar(SHORT_WARMUP_START, SHORT_END)
    full_panel = sector_rps.aggregated_sector_panel(
        calendar,
        SHORT_WARMUP_START,
        SHORT_END,
        freeze_date=cfg.SHORT_SECTOR_FREEZE_DATE,
        stock_data_end=SHORT_END,
    )
    full_rps = sector_rps.compute_rps(full_panel.level, cfg.SECTOR_WINDOWS)

    target_dates = [
        pd.Timestamp("2026-08-11"),
        pd.Timestamp("2026-09-30"),
    ]
    checks: list[dict] = []
    used: list[pd.Timestamp] = []
    for target in target_dates:
        eligible = calendar[calendar <= target]
        if len(eligible) == 0:
            continue
        date = eligible[-1]
        used.append(date)
        trunc_cal = calendar[calendar <= date]
        trunc_panel = sector_rps.aggregated_sector_panel(
            trunc_cal,
            SHORT_WARMUP_START,
            date,
            freeze_date=cfg.SHORT_SECTOR_FREEZE_DATE,
            stock_data_end=date,
        )
        trunc_rps = sector_rps.compute_rps(
            trunc_panel.level, cfg.SECTOR_WINDOWS
        )
        for window in cfg.SECTOR_WINDOWS:
            ok, diff = _compare_row(
                full_rps[window].loc[date],
                trunc_rps[window].loc[date],
            )
            _record(
                checks,
                "stock_aggregation_rps",
                date,
                f"RPS{window}",
                ok,
                diff,
            )
        ok, diff = _compare_row(
            full_panel.returns.loc[date],
            trunc_panel.returns.loc[date],
        )
        _record(
            checks,
            "stock_aggregation_daily_return",
            date,
            "daily_return",
            ok,
            diff,
        )

    return {
        "n_checks": len(checks),
        "n_failed": int(sum(not c["passed"] for c in checks)),
        "dates": [str(pd.Timestamp(d).date()) for d in used],
        "checks": checks,
        "definition": (
            "个股聚合口径（仅交叉校验）在 T 日截断个股行情、成分与权重后"
            "重算行业日收益与 RPS；T 日数值必须与全量计算逐位一致。"
        ),
    }


def run() -> dict:
    cfg.ensure_dirs()
    official = _official_rps_and_signal_checks()
    gate = _gate_checks()
    alignment = _alignment_checks()
    aggregated = _aggregated_checks()

    sections = {
        "official": official,
        "gate": gate,
        "alignment": alignment,
        "aggregated": aggregated,
    }
    n_checks = sum(s["n_checks"] for s in sections.values())
    n_failed = sum(s["n_failed"] for s in sections.values())
    payload = {
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "passed": bool(n_failed == 0),
        "tolerance": 0,
        "definition": (
            "对每个 T，删除 trade_date > T 的全部输入后重算；T 日的 RPS、"
            "v2 信号、门控与聚合校验值必须与全量计算逐位相等"
            "（缺失值位置也一致）。"
        ),
        "n_checks": int(n_checks),
        "n_failed": int(n_failed),
        **sections,
        "notes": [
            "主结果只用官方申万一级指数，天然 PIT；个股聚合只用于重叠期交叉校验。",
            "2026-08-11 官方申万缺行，短段布尔信号沿用 08-10；数值列不插值。",
            "门控使用官方 000300 收盘价；T 日截断后 MA60 与门控不变。",
        ],
    }
    cfg.save_json(cfg.RESULTS_DIR / "pit_check.json", payload)
    return payload


def main() -> None:
    cfg.setup_stdout()
    payload = run()
    print("[test_pit] passed:", payload["passed"])
    for name in ("official", "gate", "alignment", "aggregated"):
        section = payload[name]
        print(
            f"[test_pit] {name} checks:",
            section["n_checks"],
            "failed:",
            section["n_failed"],
        )
    if not payload["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
