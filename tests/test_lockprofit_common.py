import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "projects" / "Project_16_LightGBM股票大师" / "research"
if str(RESEARCH) not in sys.path:
    sys.path.insert(0, str(RESEARCH))

import lockprofit_common as lp  # noqa: E402


def frame(codes, scores):
    return pd.DataFrame(
        {
            "total_new": [scores[code] for code in codes],
            "vol_next": [1_000_000.0] * len(codes),
            "suspend_next": [np.nan] * len(codes),
            "up_limit_next": [100.0] * len(codes),
            "open_next": [10.0] * len(codes),
        },
        index=codes,
    )


def run_case(rows, bars, cfg, *, top=1, n=15, slip=0.001):
    dates = list(bars)
    per_day = {day: rows[day] for day in dates}
    maps = {
        key: {
            (day, code): bar[key]
            for day in dates
            for code, bar in bars[day].items()
        }
        for key in ("open", "high", "low", "down")
    }
    maps["atr"] = {}
    close_map = {
        (day, code): bar["close"]
        for day in dates
        for code, bar in bars[day].items()
    }
    return lp.run_segment(
        dates, per_day, maps, close_map, top=top, n=n, slip=slip,
        threshold=60.0, cfg=cfg,
    )


def test_eos_sale_returns_cash_to_nav():
    dates = list(pd.date_range("2024-01-02", periods=4, freq="B"))
    rows = {day: frame(["A.SZ"], {"A.SZ": 90.0}) for day in dates}
    bars = {}
    for index, day in enumerate(dates):
        price = (10.0, 10.0, 10.2, 10.4)[index]
        bars[day] = {
            "A.SZ": {
                "open": price, "high": price, "low": price,
                "close": price, "down": price * 0.9,
            }
        }
    closed, nav, _, _ = run_case(rows, bars, {"mode": "baseline"})

    trade = closed[0]
    expected = lp.INITIAL - trade["buy_outflow"] + trade["proceeds"]
    assert math.isclose(nav[-1][1], expected, rel_tol=0.0, abs_tol=1e-9)
    assert math.isclose(
        nav[-1][1] / lp.INITIAL - 1.0,
        (trade["proceeds"] - trade["buy_outflow"]) / lp.INITIAL,
        rel_tol=0.0, abs_tol=1e-12,
    )


def test_partial_sale_books_cash_scales_basis_once_and_charges_twice():
    dates = list(pd.date_range("2024-01-02", periods=4, freq="B"))
    rows = {day: frame(["A.SZ"], {"A.SZ": 90.0}) for day in dates}
    bars = {}
    for index, day in enumerate(dates):
        if index == 2:
            bar = (10.5, 12.0, 10.2, 10.8)
        else:
            bar = (10.0, 10.3, 10.1, 10.2)
        bars[day] = {
            "A.SZ": {
                "open": bar[0], "high": bar[1], "low": bar[2],
                "close": bar[3], "down": 9.0,
            }
        }
    closed, nav, splits, extra = run_case(
        rows, bars, {"mode": "partial", "x": 0.05, "rem": "B"},
    )

    trade = closed[0]
    assert len(splits) == 1
    assert trade["sell_count"] == 2
    assert trade["sells"][0]["reason"] == "PARTIAL_TP"
    assert trade["sells"][1]["reason"] in {
        "EOS", "BREAKEVEN", "BREAKEVEN_GAP", "STOP",
        "TP", "TRAIL", "MATURE",
    }
    for sale in trade["sells"]:
        expected_fee = lp.sell_fee(sale["gross"], "A.SZ", 0.001)
        assert math.isclose(sale["fee"], expected_fee, rel_tol=0.0, abs_tol=1e-10)
        assert math.isclose(sale["net"], sale["gross"] - sale["fee"],
                            rel_tol=0.0, abs_tol=1e-10)
    assert math.isclose(
        trade["sell_fees"], sum(sale["fee"] for sale in trade["sells"]),
        rel_tol=0.0, abs_tol=1e-10,
    )
    entry = next(row for row in extra["entry_audits"] if row["result"] == "FILLED")
    remaining = entry["shares"] - splits[0]["shares_sold"]
    basis = entry["outflow"] * remaining / entry["shares"]
    expected_line = lp.breakeven_price(remaining, basis, 0.001)
    assert math.isclose(
        splits[0]["breakeven_line"], expected_line,
        rel_tol=0.0, abs_tol=1e-10,
    )
    expected_nav = lp.INITIAL - trade["buy_outflow"] + trade["proceeds"]
    assert math.isclose(nav[-1][1], expected_nav, rel_tol=0.0, abs_tol=1e-9)


def test_partial_sale_does_not_replay_remaining_on_same_day():
    dates = list(pd.date_range("2024-01-02", periods=4, freq="B"))
    rows = {day: frame(["A.SZ"], {"A.SZ": 90.0}) for day in dates}
    bars = {}
    for index, day in enumerate(dates):
        high = 12.0 if index == 2 else 10.3
        bars[day] = {
            "A.SZ": {
                "open": 10.5 if index == 2 else 10.0,
                "high": high, "low": 10.1, "close": 10.8 if index == 2 else 10.2,
                "down": 9.0,
            }
        }
    closed, _, splits, _ = run_case(
        rows, bars, {"mode": "partial", "x": 0.05, "rem": "B"},
    )

    assert closed[0]["reasons"][0] == "PARTIAL_TP"
    assert splits[0]["date"] == str(dates[2].date())
    assert closed[0]["reasons"][1] != "TP"
    assert closed[0]["exit_date"] > splits[0]["date"]


def test_peak_high_is_only_available_next_trading_day():
    dates = list(pd.date_range("2024-01-02", periods=5, freq="B"))
    rows = {day: frame(["A.SZ"], {"A.SZ": 90.0}) for day in dates}
    bars = {}
    for index, day in enumerate(dates):
        if index == 2:
            bar = (10.5, 10.9, 10.0, 10.5)
        elif index == 3:
            bar = (10.0, 10.1, 9.9, 10.0)
        else:
            bar = (10.0, 10.0, 10.0, 10.0)
        bars[day] = {
            "A.SZ": {
                "open": bar[0], "high": bar[1], "low": bar[2],
                "close": bar[3], "down": 9.0,
            }
        }
    closed, _, _, _ = run_case(rows, bars, {"mode": "baseline"}, n=15)

    assert closed[0]["exit_date"] == str(dates[3].date())
    assert closed[0]["exit_reason"] == "TRAIL"


def test_gate_starts_after_signal_day_and_reopens_after_k_days():
    dates = list(pd.date_range("2024-01-02", periods=6, freq="B"))
    rows = {}
    for index, day in enumerate(dates):
        codes = ["A.SZ"]
        scores = {"A.SZ": 80.0}
        if index >= 2:
            codes.append("B.SZ")
            scores["B.SZ"] = 90.0
        rows[day] = frame(codes, scores)
    bars = {}
    for index, day in enumerate(dates):
        a_close = 9.5 if index == 1 else 10.0
        bars[day] = {
            "A.SZ": {
                "open": 10.0, "high": 10.0, "low": 9.5,
                "close": a_close, "down": 9.0,
            },
            "B.SZ": {
                "open": 10.0, "high": 10.1, "low": 9.9,
                "close": 10.0, "down": 9.0,
            },
        }
    closed, _, _, extra = run_case(
        rows, bars, {"mode": "gate", "x": 0.02, "k": 2}, top=2,
    )

    assert len(extra["activations"]) == 1
    assert extra["activations"][0]["date"] == str(dates[1].date())
    assert extra["gated_days"] == 2
    b_entry = next(
        row for row in extra["entry_audits"]
        if row["code"] == "B.SZ" and row["result"] == "FILLED"
    )
    assert b_entry["signal_date"] == str(dates[3].date())
    assert b_entry["date"] == str(dates[4].date())


def test_n_and_t_remainder_modes_are_identical():
    dates = list(pd.date_range("2024-01-02", periods=6, freq="B"))
    rows = {day: frame(["A.SZ"], {"A.SZ": 90.0}) for day in dates}
    bars = {}
    for index, day in enumerate(dates):
        high = 10.7 if index == 2 else 10.2
        bars[day] = {
            "A.SZ": {
                "open": 10.0, "high": high, "low": 9.8,
                "close": 10.1, "down": 9.0,
            }
        }
    common = {"mode": "partial", "x": 0.05}
    closed_n, _, _, _ = run_case(rows, bars, dict(common, rem="N"))
    closed_t, _, _, _ = run_case(rows, bars, dict(common, rem="T"))

    assert closed_n[0]["ret"] == closed_t[0]["ret"]
    assert closed_n[0]["reasons"] == closed_t[0]["reasons"]
    assert closed_n[0]["sell_count"] == closed_t[0]["sell_count"]


def test_empty_string_suspend_is_executable_and_matches_old_filter_bug():
    day = pd.Timestamp("2024-01-02")
    rows = frame(["A.SZ"], {"A.SZ": 90.0})
    rows["suspend_next"] = rows["suspend_next"].astype(object)
    rows.loc["A.SZ", "suspend_next"] = ""

    assert lp._executable(rows.loc["A.SZ"]) is True
    evidence = lp._old_empty_string_suspend_rejection(
        {day: rows}, str(day.date()), "A.SZ",
    )
    assert evidence["matches"] is True
    assert evidence["value"] == "''"
    assert evidence["reason"] == "empty_string_rejected_by_old_executable"


def test_cost_validation_recomputes_same_path_fees_not_cross_path_return():
    segment_names = [row[0] for row in lp.SEGMENTS]
    main = {
        "slip": 0.001,
        "segments": {
            name: {"total_return": 0.0} for name in segment_names
        },
        "trades": {name: [] for name in segment_names},
    }
    buy_gross = 10_000.0
    first_sale = 6_000.0
    second_sale = 4_000.0
    main["trades"][segment_names[0]].append({
        "signal_date": "2024-01-02",
        "code": "A.SZ",
        "buy_gross": buy_gross,
        "buy_fee": lp.buy_fee(buy_gross, "A.SZ", 0.001),
        "sells": [
            {
                "date": "2024-01-03", "reason": "PARTIAL_TP",
                "gross": first_sale,
                "fee": lp.sell_fee(first_sale, "A.SZ", 0.001),
            },
            {
                "date": "2024-01-04", "reason": "TP",
                "gross": second_sale,
                "fee": lp.sell_fee(second_sale, "A.SZ", 0.001),
            },
        ],
    })
    costly = {
        "slip": 0.002,
        "segments": {
            name: {"total_return": 0.5} for name in segment_names
        },
    }
    result = lp._validate_cost_monotonic(
        {"P5B": main, "P5B_slip002": costly}, ["P5B"],
    )

    assert result["passes"] is True
    assert result["checked_buys"] == 1
    assert result["checked_sells"] == 2
    assert result["max_diff_error"] <= 1e-7


def test_cost_validation_rejects_wrong_same_path_fee():
    segment_names = [row[0] for row in lp.SEGMENTS]
    main = {
        "slip": 0.001,
        "segments": {
            name: {"total_return": 0.0} for name in segment_names
        },
        "trades": {
            name: ([] if index else [{
                "signal_date": "2024-01-02",
                "code": "A.SZ",
                "buy_gross": 10_000.0,
                "buy_fee": 1.0,
                "sells": [],
            }])
            for index, name in enumerate(segment_names)
        },
    }
    costly = {
        "slip": 0.002,
        "segments": {
            name: {"total_return": 0.0} for name in segment_names
        },
    }
    result = lp._validate_cost_monotonic(
        {"G2K3": main, "G2K3_slip002": costly}, ["G2K3"],
    )

    assert result["passes"] is False
    assert result["violations"][0]["side"] == "BUY"


def test_held_codes_are_computed_on_supplied_signal_dates():
    trade_map = {
        ("2025-10-14", "A.SZ"): {
            "signal_date": "2025-10-14",
            "buy_date": "2025-10-15",
            "exit_date": "2025-10-20",
        },
    }

    held = lp._held_codes_at_signals(trade_map, ["2025-10-16"])

    assert held == {"2025-10-16": {"A.SZ"}}


def test_bridge_uses_actual_holdings_when_engine_has_no_signal_that_day(tmp_path):
    target_dates = [
        "2025-10-14", "2025-10-15", "2025-10-16", "2025-10-17", "2025-10-20",
    ]
    held_codes = ["A.SZ", "B.SZ", "C.SZ", "D.SZ", "E.SZ"]
    old = {
        name: {
            "dates": target_dates if name == "2025H2" else [],
            "trades": (
                [
                    {
                        "buy_i": 0,
                        "exit_i": 4,
                        "code": code,
                        "ret": 0.0,
                        "reason": "MATURE",
                    }
                    for code in held_codes
                ]
                + [{
                    "buy_i": 2,
                    "exit_i": 4,
                    "code": "SOLD.SZ",
                    "ret": 0.01,
                    "reason": "MATURE",
                }]
                if name == "2025H2" else []
            ),
            "stats": {"total_return": 0.0},
        }
        for name, _, _, _ in lp.SEGMENTS
    }
    new_trades = {
        "2025H2": [
            {
                "signal_date": "2025-10-14",
                "buy_date": "2025-10-15",
                "exit_date": "2025-10-20",
                "code": code,
                "ret": 0.0,
                "exit_reason": "MATURE",
            }
            for code in held_codes
        ],
    }
    new = {
        "segments": {
            name: {
                "dates": target_dates if name == "2025H2" else [],
                "total_return": 0.0,
                "entry_audits": [],
            }
            for name, _, _, _ in lp.SEGMENTS
        },
        "trades": {
            name: new_trades.get(name, [])
            for name, _, _, _ in lp.SEGMENTS
        },
    }

    bridge = lp.build_bridge(str(tmp_path), "ens", old, new)

    detail = bridge["segments"]["2025H2"]["only_old"][0]
    assert detail["classification"] == "NEW_SLOT_FULL_AT_SIGNAL"
    assert detail["evidence"]["new_held_n"] == 5
    assert detail["evidence"]["new_free_slots"] == 0
    assert detail["evidence"]["new_held_codes"] == held_codes
    assert bridge["passes"] is True
