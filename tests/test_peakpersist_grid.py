import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "projects" / "Project_16_LightGBM股票大师" / "research"
if str(RESEARCH) not in sys.path:
    sys.path.insert(0, str(RESEARCH))

import tp_trail_grid_peakpersist_20261216 as rp  # noqa: E402


B0 = rp.ARM_BY_ID["B0"]


def make_frame(codes, scores, suspends=None):
    suspends = suspends or {}
    return pd.DataFrame(
        {
            "total_new": [scores[code] for code in codes],
            "vol_next": [1_000_000.0] * len(codes),
            "suspend_next": pd.Series(
                [suspends.get(code, np.nan) for code in codes],
                index=codes,
                dtype=object,
            ),
            "up_limit_next": [100.0] * len(codes),
            "open_next": [10.0] * len(codes),
        },
        index=codes,
    )


def run_case(dates, rows, bars, *, top=1, n=15, threshold=60.0):
    per_day = {day: rows[day] for day in dates}
    maps = {
        key: {
            (day, code): bar[key]
            for day in dates
            for code, bar in bars[day].items()
        }
        for key in ("open", "high", "low", "down")
    }
    return rp.simulate(
        dates, per_day, maps, top=top, n=n, slip=0.001,
        threshold=threshold, cfg=B0,
    )


def flat_bar(price):
    return dict(open=price, high=price, low=price, down=price * 0.9)


def test_executable_accepts_empty_string_nan_none_and_blocks_numeric_suspend():
    day = pd.Timestamp("2024-01-02")
    row = make_frame(
        ["EMPTY.SZ", "NAN.SZ", "NONE.SZ", "SUSP.SZ"],
        {code: 80.0 for code in ["EMPTY.SZ", "NAN.SZ", "NONE.SZ", "SUSP.SZ"]},
        {
            "EMPTY.SZ": "",
            "NAN.SZ": np.nan,
            "NONE.SZ": None,
            "SUSP.SZ": 1.0,
        },
    )

    assert rp._executable(row.loc["EMPTY.SZ"]) is True
    assert rp._executable(row.loc["NAN.SZ"]) is True
    assert rp._executable(row.loc["NONE.SZ"]) is True
    assert rp._executable(row.loc["SUSP.SZ"]) is False


def test_numeric_suspend_blocks_higher_score_candidate_in_simulate():
    dates = list(pd.date_range("2024-01-02", periods=5, freq="B"))
    scores = {"A.SZ": 95.0, "B.SZ": 90.0, "C.SZ": 80.0}
    rows = {
        day: make_frame(
            list(scores), scores,
            {"A.SZ": 1.0, "B.SZ": "", "C.SZ": np.nan},
        )
        for day in dates
    }
    bars = {
        day: {
            code: flat_bar(10.0 + index * 0.05)
            for code in scores
        }
        for index, day in enumerate(dates)
    }

    trades, _, entries = run_case(dates, rows, bars, top=2)
    entered = {entry["code"] for entry in entries}
    assert "A.SZ" not in entered
    assert entered == {"B.SZ", "C.SZ"}
    assert all(trade["code"] in entered for trade in trades)


def test_peak_does_not_merge_high_before_age_two():
    dates = list(pd.date_range("2024-01-02", periods=5, freq="B"))
    rows = {
        day: make_frame(["S.SZ"], {"S.SZ": 90.0})
        for day in dates
    }
    bars = {}
    for index, day in enumerate(dates):
        if index == 1:
            bars[day] = {
                "S.SZ": dict(open=10.0, high=12.0, low=10.0, down=9.0),
            }
        else:
            bars[day] = {"S.SZ": flat_bar(10.0)}

    trades, _, entries = run_case(dates, rows, bars)
    assert len(entries) == 1
    assert len(trades) == 1
    assert trades[0]["reason"] == "EOS"


def test_peak_merge_helper_requires_age_two():
    item = dict(peak=10.0)
    rp._merge_peak(item, 1, 12.0)
    assert item["peak"] == 10.0
    rp._merge_peak(item, 2, 12.0)
    assert item["peak"] == 12.0
    rp._merge_peak(item, 2, float("nan"))
    assert item["peak"] == 12.0


def test_same_day_high_is_only_used_on_next_trading_day():
    dates = list(pd.date_range("2024-01-02", periods=6, freq="B"))
    rows = {
        day: make_frame(["S.SZ"], {"S.SZ": 90.0})
        for day in dates
    }
    bars = {}
    for index, day in enumerate(dates):
        if index == 2:
            bars[day] = {
                "S.SZ": dict(open=10.0, high=10.9, low=10.0, down=9.0),
            }
        else:
            bars[day] = {"S.SZ": flat_bar(10.0)}

    trades, _, _ = run_case(dates, rows, bars)
    assert len(trades) >= 1
    assert trades[0]["exit_i"] == 3
    assert trades[0]["reason"] == "TRAIL"


def test_one_word_limit_down_day_does_not_merge_high():
    dates = list(pd.date_range("2024-01-02", periods=5, freq="B"))
    rows = {
        day: make_frame(["S.SZ"], {"S.SZ": 90.0})
        for day in dates
    }
    bars = {}
    for index, day in enumerate(dates):
        if index == 2:
            bars[day] = {
                "S.SZ": dict(open=10.0, high=11.0, low=9.5, down=10.0),
            }
        else:
            bars[day] = {"S.SZ": flat_bar(10.0)}

    trades, _, _ = run_case(dates, rows, bars)
    assert len(trades) == 1
    assert trades[0]["reason"] == "EOS"


def test_fixed_entry_replay_matches_portfolio_b0_for_executable_entries():
    dates = list(pd.date_range("2024-01-02", periods=8, freq="B"))
    scores = {"A.SZ": 95.0, "B.SZ": 90.0, "C.SZ": 80.0}
    rows = {
        day: make_frame(
            list(scores), scores,
            {"A.SZ": 1.0, "B.SZ": "", "C.SZ": np.nan},
        )
        for day in dates
    }
    bars = {}
    for index, day in enumerate(dates):
        bars[day] = {}
        for offset, code in enumerate(("A.SZ", "B.SZ", "C.SZ")):
            price = 10.0 + 0.2 * offset + 0.05 * index
            if index == 2 and code == "B.SZ":
                bars[day][code] = dict(
                    open=10.5, high=11.5, low=10.2, down=9.4,
                )
            else:
                bars[day][code] = flat_bar(price)

    trades, _, entries = run_case(dates, rows, bars, top=2)
    per_day = {day: rows[day] for day in dates}
    maps = {
        key: {
            (day, code): bar[key]
            for day in dates
            for code, bar in bars[day].items()
        }
        for key in ("open", "high", "low", "down")
    }
    replayed = rp.replay_entries(
        dates, maps, [dict(entry) for entry in entries],
        n=15, slip=0.001, cfg=B0,
    )
    direct_map = {
        (trade["buy_i"], trade["code"]): trade for trade in trades
    }
    replay_map = {
        (trade["buy_i"], trade["code"]): trade for trade in replayed
    }
    assert set(direct_map) == set(replay_map)
    for key, direct in direct_map.items():
        assert direct["reason"] == replay_map[key]["reason"]
        assert math.isclose(
            direct["ret"], replay_map[key]["ret"],
            rel_tol=0.0, abs_tol=1e-9,
        )
