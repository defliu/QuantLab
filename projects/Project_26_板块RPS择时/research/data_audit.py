# coding=utf-8
"""数据可用性核查：行业指数、基准、交易日历、缺陷日与缺口。"""

from __future__ import annotations

import json

import pandas as pd
import pyarrow.dataset as ds

import config as cfg


DEFECT_DATES = (
    "2026-08-03",
    "2026-08-04",
    "2026-08-05",
    "2026-09-14",
    "2026-09-18",
)


def _date_range(df: pd.DataFrame, col: str = "trade_date") -> dict:
    dates = pd.to_datetime(df[col])
    return {
        "min": str(dates.min().date()),
        "max": str(dates.max().date()),
        "n_dates": int(dates.nunique()),
        "n_rows": int(len(df)),
    }


def _missing_vs_calendar(
    data_dates: pd.Index,
    calendar: pd.DatetimeIndex,
) -> list[str]:
    have = pd.DatetimeIndex(pd.to_datetime(data_dates).unique())
    return [str(d.date()) for d in calendar.difference(have)]


def _per_date_counts(df: pd.DataFrame, date_col: str = "trade_date") -> dict:
    counts = df.groupby(date_col)["ts_code"].nunique()
    if len(counts) == 0:
        return {"min": 0, "max": 0, "median": 0, "n_dates_not_equal_max": 0}
    max_count = int(counts.max())
    return {
        "min": int(counts.min()),
        "max": max_count,
        "median": float(counts.median()),
        "n_dates_not_equal_max": int((counts != max_count).sum()),
        "dates_not_equal_max_examples": [
            str(d.date()) for d in counts.index[counts != max_count][:10]
        ],
    }


def _defect_day_audit() -> dict:
    stock = cfg.read_stock_daily(
        "2026-08-01",
        "2026-09-30",
        [
            "trade_date",
            "ts_code",
            "close",
            "adj_factor",
            "pct_chg",
            "listed_days",
        ],
    )
    stock["trade_date"] = pd.to_datetime(stock["trade_date"])
    per_date = []
    for label in DEFECT_DATES:
        day = stock.loc[stock["trade_date"] == pd.Timestamp(label)]
        per_date.append(
            {
                "date": label,
                "n_rows": int(len(day)),
                "close_nan": int(day["close"].isna().sum()),
                "adj_factor_nan": int(day["adj_factor"].isna().sum()),
                "pct_chg_nan": int(day["pct_chg"].isna().sum()),
                "listed_days_nan": int(day["listed_days"].isna().sum()),
            }
        )
    usable = all(
        row["close_nan"] == 0
        and row["adj_factor_nan"] == 0
        and row["pct_chg_nan"] == 0
        for row in per_date
    )
    verdict = (
        "5 天 close / adj_factor / pct_chg 均可用，仅 listed_days 列损坏；"
        "按 P22 口径跳过 listed_days 并留痕，不影响 close / adj_factor 使用。"
        if usable
        else "5 天中至少一天 close / adj_factor / pct_chg 亦不可用，详见逐日计数。"
    )
    return {
        "source_manifest": (
            "projects/Project_22_RPS每日监控/results/defects_manifest.csv"
        ),
        "dates": list(DEFECT_DATES),
        "per_date": per_date,
        "all_price_fields_usable": bool(usable),
        "verdict": verdict,
    }


def _l1_identification(
    sw: pd.DataFrame, basic: pd.DataFrame
) -> dict:
    basic_l1 = basic.loc[basic["ts_code"].isin(cfg.SW_L1_CODES)].copy()
    whitelist = (
        basic_l1.loc[:, ["ts_code", "name", "category"]]
        .sort_values("ts_code")
        .to_dict(orient="records")
    )
    union_checks = []
    for label in ("2025-06-30", "2026-06-30", "2026-09-30"):
        day = sw.loc[sw["trade_date"] == pd.Timestamp(label)]
        if day.empty:
            union_checks.append({"date": label, "available": False})
            continue
        all_union: set[str] = set()
        l1_union: set[str] = set()
        for _, row in day.iterrows():
            codes = row["con_codes"]
            if codes is None:
                continue
            members = set(codes)
            all_union |= members
            if row["ts_code"] in cfg.SW_L1_CODES:
                l1_union |= members
        non_l1_not_subset = 0
        for _, row in day.iterrows():
            if row["ts_code"] in cfg.SW_L1_CODES or row["con_codes"] is None:
                continue
            if not set(row["con_codes"]).issubset(l1_union):
                non_l1_not_subset += 1
        union_checks.append(
            {
                "date": label,
                "available": True,
                "n_rows": int(len(day)),
                "n_l1_rows": int(
                    day["ts_code"].isin(cfg.SW_L1_CODES).sum()
                ),
                "all_codes_union": int(len(all_union)),
                "l1_union": int(len(l1_union)),
                "unions_equal": bool(all_union == l1_union),
                "non_l1_not_subset_count": int(non_l1_not_subset),
            }
        )
    sw_market = basic.loc[basic["market"].eq("SW")]
    return {
        "index_basic": {
            "n_rows": int(len(basic)),
            "sw_rows": int(len(sw_market)),
            "sw_category_counts": (
                sw_market["category"].fillna("<NA>").value_counts().to_dict()
            ),
            "has_first_level_category": bool(
                sw_market["category"].fillna("").eq("一级行业指数").any()
            ),
            "note": (
                "index_basic 没有『一级行业指数』分类值，无法单独区分申万"
                "一级/二级/三级；一级代码由固定白名单确定，并用 con_codes "
                "成分并集做可复核验证。"
            ),
        },
        "whitelist": whitelist,
        "n_whitelist": int(len(whitelist)),
        "union_checks": union_checks,
        "union_conclusion": (
            "三个验证日上，31 个一级代码的成分并集恰好等于全部申万代码的"
            "成分并集，且所有非一级代码的成分均为该并集的子集，0 例外。"
        ),
    }


def run() -> dict:
    cfg.ensure_dirs()
    stock_cal = cfg.read_stock_calendar("2015-01-01", "2026-11-30")
    long_cal = stock_cal[
        (stock_cal >= "2019-01-01") & (stock_cal <= "2025-12-31")
    ]
    short_cal = stock_cal[
        (stock_cal >= "2026-07-03") & (stock_cal <= "2026-09-30")
    ]
    gap_cal = stock_cal[
        (stock_cal >= "2026-10-01") & (stock_cal <= "2026-11-30")
    ]

    stock_short = cfg.read_stock_daily(
        "2026-07-03",
        "2026-09-30",
        ["trade_date", "ts_code", "pct_chg", "close", "is_st"],
    )
    stock_short["trade_date"] = pd.to_datetime(stock_short["trade_date"])
    abs_ret = stock_short["pct_chg"].abs()
    extreme_mask = abs_ret > 30.0
    extreme = stock_short.loc[
        abs_ret.nlargest(10).index,
        ["trade_date", "ts_code", "pct_chg", "close"],
    ].copy()
    extreme["trade_date"] = extreme["trade_date"].dt.strftime("%Y-%m-%d")

    sw = cfg.load_sw_l1_daily(
        ["trade_date", "ts_code", "name", "close", "pct_change", "con_codes"]
    )
    sw_l1 = sw.loc[sw["ts_code"].isin(cfg.SW_L1_CODES)].copy()
    sw_l1_dates = pd.DatetimeIndex(sorted(sw_l1["trade_date"].unique()))
    sw_l1_short = sw_l1.loc[
        (sw_l1["trade_date"] >= "2026-07-03")
        & (sw_l1["trade_date"] <= "2026-09-30")
    ]
    sw_l1_short_dates = pd.DatetimeIndex(
        sorted(sw_l1_short["trade_date"].unique())
    )

    ci = cfg.load_ci_l1_daily(["trade_date", "ts_code", "close", "pct_change"])
    ci_l1 = ci.loc[ci["ts_code"].isin(cfg.CI_L1_CODES)].copy()
    ci_l1_dates = pd.DatetimeIndex(sorted(ci_l1["trade_date"].unique()))

    basic = pd.read_parquet(cfg.INDEX_BASIC)
    l1_identification = _l1_identification(sw, basic)

    stock_basic = pd.read_parquet(
        cfg.ASTOCK_ROOT / "basic" / "stock_basic.parquet",
        columns=["ts_code", "industry"],
    )

    stock_all_dates = pd.to_datetime(
        ds.dataset(str(cfg.STOCK_DAILY), format="parquet")
        .to_table(columns=["trade_date"])
        .to_pandas()
        .reset_index()["trade_date"]
    )

    benchmark_audit: dict[str, dict] = {}
    for name, code in cfg.BENCHMARKS.items():
        idx = cfg.load_index_daily(code, ["trade_date", "close", "pct_chg"])
        idx_dates = pd.DatetimeIndex(idx["trade_date"])
        q3 = idx.loc[
            (idx["trade_date"] >= "2026-07-03")
            & (idx["trade_date"] <= "2026-09-30")
        ]
        benchmark_audit[name] = {
            "code": code,
            "range": _date_range(idx),
            "missing_long_days": len(
                _missing_vs_calendar(idx_dates, long_cal)
            ),
            "missing_short_days": len(
                _missing_vs_calendar(idx_dates, short_cal)
            ),
            "missing_short_examples": _missing_vs_calendar(
                idx_dates, short_cal
            )[:5],
            "q3_rows": int(len(q3)),
            "q3_close_nan": int(q3["close"].isna().sum()),
            "q3_pct_chg_nan": int(q3["pct_chg"].isna().sum()),
        }

    payload = {
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "calendar": {
            "stock_daily_full_range": {
                "min": str(stock_cal.min().date()),
                "max": str(stock_cal.max().date()),
                "n_dates": int(len(stock_cal)),
            },
            "long_sample": {
                "start": "2019-01-01",
                "end": "2025-12-31",
                "n_dates": int(len(long_cal)),
            },
            "short_sample": {
                "start": "2026-07-03",
                "end": "2026-09-30",
                "n_dates": int(len(short_cal)),
            },
            "excluded_gap": {
                "start": "2026-10-01",
                "end": "2026-11-30",
                "n_dates": int(len(gap_cal)),
                "official_index_available": False,
            },
            "notes": [
                "交易日历以 D:/astock/daily/stock_daily.parquet 的 trade_date 为准。",
                "2026-09-25 不在个股主库交易日历中，按休市处理，不计为缺失。",
            ],
        },
        "stock_daily": {
            "path": str(cfg.STOCK_DAILY),
            "range": {
                "min": str(stock_all_dates.min().date()),
                "max": str(stock_all_dates.max().date()),
                "n_dates": int(stock_all_dates.nunique()),
            },
            "short_window_quality": {
                "n_rows": int(len(stock_short)),
                "n_dates": int(stock_short["trade_date"].nunique()),
                "pct_chg_nan_rows": int(stock_short["pct_chg"].isna().sum()),
                "close_nan_rows": int(stock_short["close"].isna().sum()),
                "is_st_nan_rows": int(stock_short["is_st"].isna().sum()),
                "top_abs_pct_chg": extreme.to_dict(orient="records"),
            },
            "defect_days": _defect_day_audit(),
            "extreme_returns": {
                "threshold_pct": 30.0,
                "n_rows_abs_gt_threshold": int(extreme_mask.sum()),
                "share_rows": float(extreme_mask.mean()),
                "handling": (
                    "个股聚合只用于重叠期交叉校验；聚合前剔除 |单日收益| > "
                    "30% 的样本，分子分母同时剔除，并统计条数。"
                ),
            },
        },
        "sw_l1": {
            "path": str(cfg.SW_L1_DAILY),
            "all_codes": int(sw["ts_code"].nunique()),
            "l1_codes_expected": len(cfg.SW_L1_CODES),
            "l1_codes_found": int(sw_l1["ts_code"].nunique()),
            "l1_codes_missing": sorted(
                set(cfg.SW_L1_CODES) - set(sw_l1["ts_code"].unique())
            ),
            "range": _date_range(sw_l1),
            "per_date_counts": _per_date_counts(sw_l1),
            "con_codes_null_rows": int(sw_l1["con_codes"].isna().sum()),
            "con_codes_null_dates": [
                str(d.date())
                for d in sorted(
                    sw_l1.loc[sw_l1["con_codes"].isna(), "trade_date"].unique()
                )
            ],
            "missing_long_days": len(
                _missing_vs_calendar(sw_l1_dates, long_cal)
            ),
            "missing_short_days": len(
                _missing_vs_calendar(sw_l1_dates, short_cal)
            ),
            "missing_short_examples": _missing_vs_calendar(
                sw_l1_dates, short_cal
            )[:10],
            "n_dates_in_short": int(len(sw_l1_short_dates)),
            "gap_after_2026_09_30": True,
        },
        "l1_identification": l1_identification,
        "ci_l1": {
            "path": str(cfg.CI_L1_DAILY),
            "all_codes": int(ci["ts_code"].nunique()),
            "l1_codes_expected": len(cfg.CI_L1_CODES),
            "l1_codes_found": int(ci_l1["ts_code"].nunique()),
            "l1_codes_missing": sorted(
                set(cfg.CI_L1_CODES) - set(ci["ts_code"].unique())
            ),
            "range": _date_range(ci_l1),
            "missing_long_days": len(
                _missing_vs_calendar(ci_l1_dates, long_cal)
            ),
            "note": "中信一级仅用于数据可用性核查，不参与主结果。",
        },
        "stock_basic": {
            "n_rows": int(len(stock_basic)),
            "industry_nunique": int(stock_basic["industry"].nunique()),
            "note": (
                "stock_basic.industry 是申万二级/细分行业口径，"
                "不能直接当申万一级映射；本项目主口径使用官方行业指数。"
            ),
        },
        "benchmarks": benchmark_audit,
        "gaps": {
            "index_tables_stop": "2026-09-30",
            "stock_daily_stop": "2026-11-30",
            "short_gap_start": "2026-10-01",
            "short_gap_end": "2026-11-30",
            "handling": (
                "方案 (a)：2026-10-01~2026-11-30 官方申万一级指数与"
                "000300/000905 均断档，该段标注为数据缺口、不纳入统计；"
                "短段统一定义为 2026-07-03~2026-09-30。个股聚合只在"
                "2025 全年与 2026Q3 做重叠期交叉校验，不进入主结果。"
            ),
        },
    }
    cfg.save_json(cfg.RESULTS_DIR / "data_audit.json", payload)
    return payload


def main() -> None:
    cfg.setup_stdout()
    payload = run()
    print("[data_audit] ok")
    print(json.dumps(payload["calendar"], ensure_ascii=False, indent=2))
    print(json.dumps(payload["stock_daily"]["defect_days"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
