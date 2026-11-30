# coding=utf-8
"""Project 26 全流水线（v2）：数据核查、板块 RPS、信号、回测、判据与报告。"""

from __future__ import annotations

import platform
import sys

import numpy as np
import pandas as pd

import backtest as bt
import benchmark as bm
import config as cfg
import data_audit
import overlap_check
import sector_rps
import signals as sig
import test_pit
import v1_degenerate_audit
from build_report import build_report


LONG_WARMUP_START = "2017-12-01"
SHORT_WARMUP_START = "2025-09-01"
SHORT_END = "2026-09-30"
SHORT_EXPECTED_MISSING = ("2026-08-11",)


def _sample_calendar(start: str, end: str) -> pd.DatetimeIndex:
    cal = cfg.read_stock_calendar(start, end)
    return cal[(cal >= pd.Timestamp(start)) & (cal <= pd.Timestamp(end))]


def _assert_covered(
    panel: sector_rps.SectorPanel,
    sample_cal: pd.DatetimeIndex,
    label: str,
    allowed_missing: tuple[str, ...] = (),
) -> None:
    allowed = pd.DatetimeIndex([pd.Timestamp(d) for d in allowed_missing])
    check_cal = sample_cal.difference(allowed)
    sample_ret = panel.returns.reindex(check_cal)
    missing = sample_ret.isna().sum()
    missing = missing[missing > 0]
    if len(missing):
        raise ValueError(
            f"{label} 在样本期存在板块缺失: {missing.to_dict()}"
        )


def _index_close(code: str) -> pd.Series:
    df = cfg.load_index_daily(code, ["trade_date", "close"])
    df = df.sort_values("trade_date").set_index("trade_date")
    return df["close"].astype(float)


def _gate_on_calendar(
    calendar: pd.DatetimeIndex, code: str = "000300.SH"
) -> pd.Series:
    """在官方指数自身交易日上算 MA60，再对齐到股票日历并前向填充。"""
    close = _index_close(code)
    gate_native = sig.gate_from_close(close)
    gate = gate_native.reindex(calendar).ffill().fillna(False).astype(bool)
    return gate


def _run_benchmarks(
    sample: str,
    sample_cal: pd.DatetimeIndex,
    signal_panel: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    summaries: list[pd.DataFrame] = []
    dailies: list[pd.DataFrame] = []
    meta: dict[str, dict] = {}
    for name, code in cfg.BENCHMARKS.items():
        bench = bm.official_benchmark_returns(
            code, cfg.SAMPLES[sample][0], cfg.SAMPLES[sample][1]
        )
        bench_ret = bench.returns.reindex(sample_cal)
        if bench_ret.isna().any():
            missing = [
                str(d.date()) for d in bench_ret.index[bench_ret.isna()][:5]
            ]
            raise ValueError(f"{sample}/{name} 官方基准收益缺失: {missing}")
        summary, daily = bt.build_summary(
            signal_panel, bench_ret, sample, name, collect_daily=True
        )
        summaries.append(summary)
        dailies.append(daily)
        meta[name] = bench.metadata
    return (
        pd.concat(summaries, ignore_index=True),
        pd.concat(dailies, ignore_index=True),
        meta,
    )


def build_long_sample() -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    start, end = cfg.SAMPLES["long"]
    warm_cal = cfg.read_stock_calendar(LONG_WARMUP_START, end)
    sample_cal = warm_cal[
        (warm_cal >= pd.Timestamp(start)) & (warm_cal <= pd.Timestamp(end))
    ]

    panel = sector_rps.official_sector_panel(LONG_WARMUP_START, end)
    panel.returns = panel.returns.reindex(warm_cal)
    panel.level = panel.level.reindex(warm_cal)
    _assert_covered(panel, sample_cal, "long/official_sw_l1")
    rps = sector_rps.compute_rps(panel.level)
    raw = sector_rps.compute_raw_returns(panel.level)

    gate = _gate_on_calendar(warm_cal)
    signal_panel = sig.build_signal_panel(rps, raw, gate)

    summary, daily, bench_meta = _run_benchmarks(
        "long", sample_cal, signal_panel
    )
    meta = {
        "warmup_start": LONG_WARMUP_START,
        "sample_start": str(sample_cal.min().date()),
        "sample_end": str(sample_cal.max().date()),
        "n_sample_days": int(len(sample_cal)),
        "sector_source": panel.source,
        "sector_data_range": [
            str(panel.level.index.min().date()),
            str(panel.level.index.max().date()),
        ],
        "gate_source": "official 000300.SH close > MA60",
        "n_signal_days": int(len(signal_panel)),
        "gate_on_days_sample": int(gate.reindex(sample_cal).sum()),
        "benchmark_metadata": bench_meta,
    }
    return summary, daily, meta


def build_short_sample() -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    start, end = cfg.SAMPLES["short"]
    warm_cal = cfg.read_stock_calendar(SHORT_WARMUP_START, end)
    sample_cal = warm_cal[
        (warm_cal >= pd.Timestamp(start)) & (warm_cal <= pd.Timestamp(end))
    ]

    panel = sector_rps.official_sector_panel(SHORT_WARMUP_START, SHORT_END)
    _assert_covered(
        panel,
        sample_cal,
        "short/official_sw_l1",
        allowed_missing=SHORT_EXPECTED_MISSING,
    )
    rps = sector_rps.compute_rps(panel.level)
    raw = sector_rps.compute_raw_returns(panel.level)
    sector_signals = sig.build_sector_signals(rps, raw)

    missing_in_sample = sample_cal.difference(panel.level.index)
    missing_labels = tuple(str(d.date()) for d in missing_in_sample)
    if missing_labels != SHORT_EXPECTED_MISSING:
        raise ValueError(
            f"短段官方行业指数缺日与预期不符: {missing_labels}"
        )
    aligned = sig.align_sector_signals(sector_signals, warm_cal)
    gate = _gate_on_calendar(warm_cal)
    signal_panel = sig.attach_gate(aligned, gate)

    summary, daily, bench_meta = _run_benchmarks(
        "short", sample_cal, signal_panel
    )
    meta = {
        "warmup_start": SHORT_WARMUP_START,
        "sample_start": str(sample_cal.min().date()),
        "sample_end": str(sample_cal.max().date()),
        "n_sample_days": int(len(sample_cal)),
        "sector_source": panel.source,
        "sector_data_range": [
            str(panel.level.index.min().date()),
            str(panel.level.index.max().date()),
        ],
        "n_official_sector_days_in_sample": int(
            len(panel.level.index.intersection(sample_cal))
        ),
        "missing_sector_days_in_sample": list(missing_labels),
        "signal_carry_forward_days_in_sample": [
            str(d.date())
            for d in sample_cal
            if d in missing_in_sample
        ],
        "signal_carry_forward_rule": (
            "2026-08-11 无官方申万指数行情，S1/S2/S3 沿用 2026-08-10 "
            "已知布尔信号；门控仍用 2026-08-11 官方 000300 收盘价。"
        ),
        "gate_source": "official 000300.SH close > MA60",
        "n_signal_days": int(len(signal_panel)),
        "gate_on_days_sample": int(gate.reindex(sample_cal).sum()),
        "benchmark_metadata": bench_meta,
    }
    return summary, daily, meta


def benchmark_check() -> dict:
    """官方基准覆盖与对齐核查（不再做成分股复现）。"""
    out: dict = {"samples": {}}
    for sample, (start, end) in cfg.SAMPLES.items():
        cal = _sample_calendar(start, end)
        for name, code in cfg.BENCHMARKS.items():
            panel = bm.official_benchmark_returns(code, start, end)
            ret = panel.returns.reindex(cal)
            missing = [
                str(d.date()) for d in cal[ret.isna()]
            ]
            out["samples"][f"{sample}_{name}"] = {
                "metadata": panel.metadata,
                "n_sample_days": int(len(cal)),
                "n_return_days": int(ret.notna().sum()),
                "missing_days": missing,
                "cumulative_return": float((1.0 + ret.dropna()).prod() - 1.0),
            }
    return out


def preregistration_payload() -> dict:
    sha = cfg.sha256_file(cfg.PREREG_PATH)
    commit = cfg.git_commit_for(cfg.PREREG_PATH)
    v1_sha = cfg.sha256_file(cfg.PREREG_V1_PATH)
    v1_commit = cfg.git_commit_for(cfg.PREREG_V1_PATH)
    payload = {
        "path": str(cfg.PREREG_PATH.relative_to(cfg.REPO_ROOT)),
        "version": 2,
        "frozen_date": "2026-11-30",
        "sha256": sha,
        "expected_sha256": cfg.EXPECTED_PREREG_SHA256,
        "sha256_match": bool(sha == cfg.EXPECTED_PREREG_SHA256),
        "commit": commit,
        "v1": {
            "path": str(cfg.PREREG_V1_PATH.relative_to(cfg.REPO_ROOT)),
            "version": 1,
            "sha256": v1_sha,
            "commit": v1_commit,
            "disposition": "原文件保留不改；v1 因定义数学退化不可检验。",
        },
        "note": (
            "v2 判据在本轮任何 v2 回测运行之前提交；sha256 不符即中止。"
        ),
    }
    if not payload["sha256_match"]:
        raise SystemExit(
            "[FATAL] v2 预注册判据 sha256 与冻结值不一致，拒绝继续回测"
        )
    return payload


def main() -> None:
    cfg.setup_stdout()
    cfg.ensure_dirs()
    print("[1/8] v2 预注册指纹校验")
    prereg = preregistration_payload()

    print("[2/8] 数据可用性核查")
    audit = data_audit.run()

    print("[3/8] v1 退化审计")
    v1_audit = v1_degenerate_audit.run()

    print("[4/8] 长段回测（2019-2025，官方申万一级 + 官方基准）")
    long_summary, long_daily, long_meta = build_long_sample()
    print(
        "      long:",
        long_meta["n_sample_days"],
        "days,",
        len(long_summary),
        "variant rows",
    )

    print("[5/8] 短段回测（2026-07-03~09-30，官方申万一级 + 官方基准）")
    short_summary, short_daily, short_meta = build_short_sample()
    print(
        "      short:",
        short_meta["n_sample_days"],
        "days,",
        len(short_summary),
        "variant rows",
    )

    summary = pd.concat([long_summary, short_summary], ignore_index=True)
    daily_all = pd.concat([long_daily, short_daily], ignore_index=True)
    summary["is_primary"] = (
        (summary["variant"] == cfg.PRIMARY_VARIANT)
        & (summary["window"] == cfg.PRIMARY_WINDOW)
        & (summary["sample"] == cfg.PRIMARY_SAMPLE)
        & (summary["benchmark"] == cfg.PRIMARY_BENCHMARK)
    )
    summary = summary.sort_values(
        ["sample", "benchmark", "family", "window", "variant"]
    ).reset_index(drop=True)
    summary.to_csv(
        cfg.RESULTS_DIR / "summary.csv", index=False, encoding="utf-8-sig"
    )
    daily_all.to_csv(
        cfg.RESULTS_DIR / "backtest_daily.csv.gz",
        index=False,
        encoding="utf-8",
        compression="gzip",
    )

    print("[6/8] 官方基准覆盖核查与重叠期交叉校验")
    bench_check = benchmark_check()
    cfg.save_json(cfg.RESULTS_DIR / "benchmark_check.json", bench_check)
    overlap = overlap_check.run()

    print("[7/8] PIT 自检与预注册判据")
    pit = test_pit.run()
    criteria = bt.evaluate_criteria(summary)
    cfg.save_json(cfg.RESULTS_DIR / "criteria_eval.json", criteria)
    cfg.save_json(cfg.RESULTS_DIR / "preregistration.json", prereg)

    print("[8/8] 生成中文报告")
    pipeline_meta = {
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "pandas": pd.__version__,
        "numpy": np.__version__,
        "long": long_meta,
        "short": short_meta,
        "preregistration": prereg,
        "n_summary_rows": int(len(summary)),
        "n_daily_rows": int(len(daily_all)),
        "outputs": [
            "results/data_audit.json",
            "results/v1_degenerate_check.json",
            "results/summary.csv",
            "results/backtest_daily.csv.gz",
            "results/overlap_check.json",
            "results/benchmark_check.json",
            "results/pit_check.json",
            "results/criteria_eval.json",
            "results/preregistration.json",
            "results/pipeline_meta.json",
        ],
        "audit_generated_at": audit.get("generated_at"),
        "v1_audit_generated_at": v1_audit.get("generated_at"),
        "overlap_generated_at": overlap.get("generated_at"),
        "pit_passed": bool(pit.get("passed")),
    }
    cfg.save_json(cfg.RESULTS_DIR / "pipeline_meta.json", pipeline_meta)
    report_path = cfg.DOCS_REPORTS_DIR / "板块RPS择时回测_20261130.md"
    build_report(cfg.RESULTS_DIR, report_path)

    print("[done] 判据结论:", criteria["verdict"])
    print("[done] 主检验格通过:", criteria["primary_cell_passed"])
    print("[done] 报告:", report_path)


if __name__ == "__main__":
    main()
