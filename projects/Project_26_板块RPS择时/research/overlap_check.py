# coding=utf-8
"""重叠期交叉校验：官方申万一级指数 vs 成分股聚合口径。"""

from __future__ import annotations

import numpy as np
import pandas as pd

import config as cfg
import sector_rps


def _summary(values: pd.Series) -> dict:
    values = values.dropna().astype(float)
    if values.empty:
        return {"n": 0, "min": None, "p10": None, "median": None, "mean": None}
    return {
        "n": int(len(values)),
        "min": float(values.min()),
        "p10": float(values.quantile(0.10)),
        "median": float(values.median()),
        "mean": float(values.mean()),
    }


def _rps_rank_corr(off_rps: pd.DataFrame, agg_rps: pd.DataFrame) -> dict:
    per_date: list[float] = []
    for date in off_rps.index.intersection(agg_rps.index):
        a = off_rps.loc[date]
        b = agg_rps.loc[date]
        mask = a.notna() & b.notna()
        if int(mask.sum()) < 5:
            continue
        per_date.append(float(a[mask].corr(b[mask], method="spearman")))
    flat_a = off_rps.stack()
    flat_b = agg_rps.stack()
    common = flat_a.index.intersection(flat_b.index)
    overall = (
        float(flat_a.loc[common].corr(flat_b.loc[common], method="spearman"))
        if len(common) > 2
        else None
    )
    stats = _summary(pd.Series(per_date))
    stats["overall_spearman"] = overall
    return stats


def compare(
    label: str,
    start: str,
    end: str,
    freeze_date: str | None = None,
) -> dict:
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    history_start = (start_ts - pd.Timedelta(days=220)).strftime("%Y-%m-%d")
    cal = cfg.read_stock_calendar(history_start, end)
    sample_cal = cal[(cal >= start_ts) & (cal <= end_ts)]

    off_panel = sector_rps.official_sector_panel(history_start, end)
    agg_panel = sector_rps.aggregated_sector_panel(
        cal,
        history_start,
        end,
        freeze_date=freeze_date,
    )
    off_ret = off_panel.returns.reindex(sample_cal)
    agg_ret = agg_panel.returns.reindex(sample_cal)

    daily_corr = pd.Series(
        {
            code: off_ret[code].corr(agg_ret[code])
            for code in cfg.SW_L1_CODES
        }
    )
    cum_off = (1.0 + off_ret).prod() - 1.0
    cum_agg = (1.0 + agg_ret).prod() - 1.0
    cum_diff_bps = (cum_agg - cum_off) * 1e4
    worst = cum_diff_bps.abs().sort_values(ascending=False)
    cum_diff_summary = _summary(cum_diff_bps.abs())
    cum_diff_summary["max_abs"] = float(cum_diff_bps.abs().max())

    off_rps = sector_rps.compute_rps(
        off_panel.level, [cfg.PRIMARY_WINDOW]
    )[cfg.PRIMARY_WINDOW].reindex(sample_cal)
    agg_rps = sector_rps.compute_rps(
        agg_panel.level, [cfg.PRIMARY_WINDOW]
    )[cfg.PRIMARY_WINDOW].reindex(sample_cal)
    diff = (agg_rps - off_rps).abs()
    diff_summary = _summary(diff.stack())
    diff_summary["max_abs"] = float(diff.stack().max())

    return {
        "label": label,
        "start": start,
        "end": end,
        "n_days": int(len(sample_cal)),
        "n_sectors": len(cfg.SW_L1_CODES),
        "daily_return_corr": _summary(daily_corr),
        "daily_return_corr_worst5": [
            {"sector": str(k), "corr": float(v)}
            for k, v in daily_corr.sort_values().head(5).items()
        ],
        "cumulative_diff_bps": cum_diff_summary,
        "cumulative_diff_bps_worst5": [
            {"sector": str(k), "diff_bps": float(cum_diff_bps.loc[k])}
            for k in worst.head(5).index
        ],
        "rps20_rank_corr": _rps_rank_corr(off_rps, agg_rps),
        "rps20_abs_diff": diff_summary,
        "aggregation_metadata": agg_panel.metadata,
        "official_metadata": {"source": off_panel.source},
    }


def run() -> dict:
    cfg.ensure_dirs()
    payload = {
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "overlap_2025": compare("2025_full_year", "2025-01-01", "2025-12-31"),
        "overlap_2026q3": compare(
            "2026q3", "2026-07-03", "2026-09-30", freeze_date=None
        ),
    }
    cfg.save_json(cfg.RESULTS_DIR / "overlap_check.json", payload)
    return payload


def main() -> None:
    cfg.setup_stdout()
    payload = run()
    print("[overlap_check] ok")
    for key in ("overlap_2025", "overlap_2026q3"):
        item = payload[key]
        print(
            key,
            "days", item["n_days"],
            "daily corr median", round(item["daily_return_corr"]["median"], 5),
            "min", round(item["daily_return_corr"]["min"], 5),
            "max cum diff bps", round(item["cumulative_diff_bps"]["max_abs"], 1),
            "rps rank corr", round(item["rps20_rank_corr"]["median"], 5),
        )


if __name__ == "__main__":
    main()
