# coding=utf-8
"""Project_19 10 万模拟盘引擎单测。

全部使用内存合成快照（PaperData(frames=...)），不读 D:/astock、不依赖 pyarrow，
可在 CI 直接运行。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

PAPER_DIR = (
    Path(__file__).resolve().parents[1]
    / "projects"
    / "Project_19_可转债双低"
    / "paper"
)
if str(PAPER_DIR) not in sys.path:
    sys.path.insert(0, str(PAPER_DIR))

import p19_paper as paper  # noqa: E402

PROJECT_DIR = PAPER_DIR.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import paper.data_refresh as refresh  # noqa: E402


STOCK_CODE = "600000.SH"
DEFAULT_BASIC = {
    "bond_short_name": "测试转债",
    "cb_type": "CB",
    "stk_code": STOCK_CODE,
    "list_date": "20200101",
    "delist_date": "",
    "maturity_date": "20301231",
    "issue_rating": "AA",
}


def make_data(dates, prices, *, notices=None, missing=(), basic_overrides=None,
              stock_st=None, premiums=None):
    """构造 PaperData 所需的最小内存快照。"""
    basic_overrides = basic_overrides or {}
    premiums = premiums or {}
    stock_st = set(stock_st or ())
    basic_rows = []
    for code in prices:
        row = dict(DEFAULT_BASIC)
        row["ts_code"] = code
        row.update(basic_overrides.get(code, {}))
        basic_rows.append(row)

    daily_rows = []
    for day in dates:
        for code, price in prices.items():
            if (code, day) in missing:
                continue
            daily_rows.append(
                {
                    "trade_date": day,
                    "ts_code": code,
                    "open": float(price),
                    "high": float(price),
                    "low": float(price),
                    "close": float(price),
                    "pre_close": float(price),
                    "vol": 1000.0,
                    "amount": float(price) * 1000.0,
                    "cb_over_rate": float(premiums.get(code, 0.0)),
                    "bond_value": float(price) * 0.8,
                    "cb_value": float(price) * 1.01,
                }
            )

    stock_codes = sorted({row["stk_code"] for row in basic_rows})
    stock_rows = []
    for day in dates:
        for code in stock_codes:
            stock_rows.append(
                {
                    "trade_date": day,
                    "ts_code": code,
                    "open": 10.0,
                    "close": 10.0,
                    "pre_close": 10.0,
                    "vol": 1e6,
                    "amount": 1e7,
                    "is_st": 1.0 if code in stock_st else 0.0,
                }
            )

    event_rows = [
        {
            "ts_code": code,
            "notice_date": notice,
            "event_type": "early_call",
            "source": "test",
        }
        for code, notice in (notices or {}).items()
    ]

    return paper.PaperData(
        frames={
            "daily": pd.DataFrame(daily_rows),
            "basic": pd.DataFrame(basic_rows),
            "stock": pd.DataFrame(stock_rows),
            "events": pd.DataFrame(
                event_rows,
                columns=["ts_code", "notice_date", "event_type", "source"],
            ),
            "calendar": pd.DataFrame({"cal_date": list(dates)}),
        }
    )


def make_engine(tmp_path, data, nav=100000.0, topn=20):
    return paper.PaperEngine(
        data,
        state_path=str(tmp_path / "state" / "paper_state.json"),
        ledger_dir=str(tmp_path / "ledger"),
        signals_dir=str(tmp_path / "signals"),
        initial_nav=nav,
        topn=topn,
        verbose=False,
    )


def read_trades(tmp_path):
    path = tmp_path / "ledger" / "trades.csv"
    if not path.exists():
        return pd.DataFrame(columns=paper.TRADE_FIELDS.split(","))
    return pd.read_csv(path)


def flat_codes(n=20, prefix="1100"):
    return ["%s%02d.SZ" % (prefix, i) for i in range(1, n + 1)]


def test_initial_state_is_100k_cash():
    data = make_data(["20240131"], {"110001.SZ": 90.0})
    engine = paper.PaperEngine(
        data, state_path="", ledger_dir="", signals_dir="", verbose=False
    )
    assert engine.state["cash"] == 100000.0
    assert engine.state["initial_nav"] == 100000.0
    assert engine.state["last_date"] == ""
    assert engine.state["positions"] == {}
    assert engine.state["history"] == []


def test_universe_applies_pit_hard_filters():
    dates = ["20240131", "20240201"]
    prices = {
        "111001.SZ": 90.0,
        "111002.SZ": 89.0,
        "111003.SZ": 88.0,
        "111004.SZ": 87.0,
        "111005.SZ": 86.0,
        "111006.SZ": 85.0,
        "111007.SZ": 84.0,
        "111008.SZ": 83.0,
    }
    overrides = {
        "111002.SZ": {"issue_rating": "A+"},
        "111003.SZ": {"maturity_date": "20240301"},
        "111004.SZ": {"list_date": "20240601"},
        "111005.SZ": {"delist_date": "20240101"},
        "111006.SZ": {"stk_code": "600006.SH"},
    }
    data = make_data(
        dates,
        prices,
        notices={"111008.SZ": "20240131"},
        basic_overrides=overrides,
        stock_st={"600006.SH"},
        premiums={"111007.SZ": 600.0},
    )
    selected = paper.build_universe("20240131", data)
    assert list(selected.index) == ["111001.SZ"]


def test_seed_signal_and_equal_weight_lot(tmp_path):
    dates = ["20240131", "20240201"]
    prices = {code: 90.0 for code in flat_codes()}
    data = make_data(dates, prices)
    engine = make_engine(tmp_path, data)

    result = engine.run_day("20240131")
    assert result["status"] == "ok"
    assert result["nav"] == pytest.approx(100000.0)
    pending = engine.state["pending"]
    assert pending["signal_date"] == "20240131"
    assert pending["exec_date"] == "20240201"
    assert len(pending["targets"]) == 20

    signals = pd.read_csv(tmp_path / "signals" / "20240131_signals.csv")
    assert len(signals) == 20
    assert signals["target_weight"].sum() == pytest.approx(1.0)
    # 参考数量：100000/20=5000；5000/(90*10)=5.55 -> 50 张（整手）
    assert set(signals["target_qty"]) == {50}

    engine.run_day("20240201")
    trades = read_trades(tmp_path)
    assert len(trades) == 20
    assert set(trades["side"]) == {"BUY"}
    assert set(trades["qty"]) == {50}
    assert engine.state["cash"] == pytest.approx(9982.0, abs=0.01)

    entry = engine.state["history"][-1]
    assert entry["nav"] == pytest.approx(99982.0, abs=0.01)
    manual = engine.state["cash"] + sum(
        int(pos["qty"]) * 90.0 for pos in engine.state["positions"].values()
    )
    assert entry["nav"] == pytest.approx(round(manual, 2))
    nav_csv = pd.read_csv(tmp_path / "ledger" / "nav.csv")
    assert len(nav_csv) == 2
    assert nav_csv["nav"].iloc[-1] == pytest.approx(99982.0, abs=0.01)


def test_insufficient_lot_is_not_bought(tmp_path):
    dates = ["20240131", "20240201"]
    prices = {code: 600.0 for code in flat_codes()}
    data = make_data(dates, prices)
    engine = make_engine(tmp_path, data)

    engine.run_day("20240131")
    assert len(engine.state["pending"]["targets"]) == 20
    engine.run_day("20240201")

    # 5000 / (600*10) = 0.83 手 -> 不足一手不买
    assert read_trades(tmp_path).empty
    assert engine.state["positions"] == {}
    assert engine.state["cash"] == pytest.approx(100000.0)
    assert engine.state["history"][-1]["nav"] == pytest.approx(100000.0)


def test_event_sell_next_open_and_skip_buy_on_exec_day(tmp_path):
    dates = ["20240131", "20240201", "20240228", "20240229", "20240301"]
    prices = {"111099.SZ": 80.0, "111098.SZ": 85.0}
    prices.update({code: 90.0 for code in flat_codes(18)})
    data = make_data(
        dates,
        prices,
        notices={"111099.SZ": "20240228", "111098.SZ": "20240201"},
    )
    engine = make_engine(tmp_path, data)

    engine.run_day("20240131")
    targets = engine.state["pending"]["targets"]
    assert "111099.SZ" in targets and "111098.SZ" in targets

    engine.run_day("20240201")
    # 公告日 == 执行日：当日不买（ok_notice 口径）
    assert "111098.SZ" not in engine.state["positions"]
    assert "event_skip_buy=111098.SZ" in engine.state["history"][-1]["note"]
    assert "111099.SZ" in engine.state["positions"]

    engine.run_day("20240228")
    # 公告当天不卖，等次一交易日开盘
    assert "111099.SZ" in engine.state["positions"]
    assert read_trades(tmp_path)["side"].eq("SELL").sum() == 0

    engine.run_day("20240229")
    assert "111099.SZ" not in engine.state["positions"]
    trades = read_trades(tmp_path)
    sells = trades[trades["side"] == "SELL"]
    assert len(sells) == 1
    row = sells.iloc[0]
    assert row["ts_code"] == "111099.SZ"
    assert int(row["date"]) == 20240229
    assert row["reason"] == "event_sell"
    assert float(row["price"]) == pytest.approx(80.0)
    assert trades[(trades["ts_code"] == "111098.SZ") & (trades["side"] == "BUY")].empty

    pending = engine.state["pending"]
    assert pending["signal_date"] == "20240229"
    assert "111099.SZ" not in pending["targets"]
    assert "111098.SZ" not in pending["targets"]
    assert len(pending["targets"]) == 18


def test_suspended_bond_buy_deferred_to_next_day(tmp_path):
    dates = ["20240131", "20240201", "20240202"]
    prices = {code: 90.0 for code in flat_codes()}
    data = make_data(dates, prices, missing={("110001.SZ", "20240201")})
    engine = make_engine(tmp_path, data)

    engine.run_day("20240131")
    engine.run_day("20240201")
    deferred = engine.state["deferred_buys"]
    assert len(deferred) == 1
    assert deferred[0]["code"] == "110001.SZ"
    assert deferred[0]["qty"] == 50
    assert "110001.SZ" not in engine.state["positions"]
    assert engine.state["cash"] == pytest.approx(14482.9, abs=0.01)

    engine.run_day("20240202")
    assert engine.state["deferred_buys"] == []
    assert engine.state["positions"]["110001.SZ"]["qty"] == 50
    leg = read_trades(tmp_path)
    leg = leg[leg["ts_code"] == "110001.SZ"]
    assert len(leg) == 1
    assert leg.iloc[0]["reason"] == "deferred_buy"
    assert int(leg.iloc[0]["date"]) == 20240202
    assert engine.state["cash"] == pytest.approx(9982.0, abs=0.01)
    assert engine.state["history"][-1]["nav"] == pytest.approx(99982.0, abs=0.01)


def test_empty_signal_keeps_positions(tmp_path):
    dates = ["20240131", "20240201", "20240229", "20240301"]
    prices = {code: 90.0 for code in flat_codes()}
    missing = {(code, "20240229") for code in prices}
    data = make_data(dates, prices, missing=missing)
    engine = make_engine(tmp_path, data)

    engine.run_day("20240131")
    engine.run_day("20240201")
    assert len(engine.state["positions"]) == 20

    engine.run_day("20240229")
    assert "signal_empty_keep_previous" in engine.state["history"][-1]["note"]
    assert len(engine.state["positions"]) == 20
    assert read_trades(tmp_path)["side"].eq("SELL").sum() == 0
    assert engine.state["pending"] is None


def test_same_day_rerun_is_idempotent(tmp_path):
    dates = ["20240131", "20240201"]
    prices = {code: 90.0 for code in flat_codes()}
    data = make_data(dates, prices)
    engine = make_engine(tmp_path, data)

    engine.run_day("20240131")
    engine.run_day("20240201")
    trades_before = read_trades(tmp_path)
    nav_before = pd.read_csv(tmp_path / "ledger" / "nav.csv")
    history_before = len(engine.state["history"])

    result = engine.run_day("20240201")
    assert result["status"] == "skipped"
    assert len(read_trades(tmp_path)) == len(trades_before)
    assert len(pd.read_csv(tmp_path / "ledger" / "nav.csv")) == len(nav_before)
    assert len(engine.state["history"]) == history_before
    assert engine.state["last_date"] == "20240201"
    assert engine.run_day("20240131")["status"] == "skipped"


def test_delisted_position_settles_to_cash(tmp_path):
    dates = ["20240131", "20240201", "20240202"]
    prices = {code: 90.0 for code in flat_codes()}
    data = make_data(
        dates,
        prices,
        basic_overrides={"110001.SZ": {"delist_date": "20240201"}},
        missing={("110001.SZ", "20240202")},
    )
    engine = make_engine(tmp_path, data)

    engine.run_day("20240131")
    engine.run_day("20240201")
    assert engine.state["positions"]["110001.SZ"]["qty"] == 50
    cash_before = engine.state["cash"]

    engine.run_day("20240202")
    assert "110001.SZ" not in engine.state["positions"]
    assert engine.state["cash"] == pytest.approx(cash_before + 50 * 90.0, abs=0.01)
    trades = read_trades(tmp_path)
    row = trades[(trades["ts_code"] == "110001.SZ") & (trades["side"] == "SELL")]
    assert len(row) == 1
    assert row.iloc[0]["reason"] == "delist_settle"
    assert float(row.iloc[0]["fee"]) == 0.0


def test_calendar_end_leaves_room_for_year_end_signal():
    # 2026-12-01 实测缺陷：日历写死 20261231 时，20261231 信号拿不到 exec_date，
    # 引擎只记 signal_no_next_day 就静默跳过整个换仓周期。
    assert refresh.calendar_end_for("20261201") == "20271231"
    assert refresh.calendar_end_for("20261231") == "20271231"
    assert refresh.calendar_end_for("20270315") == "20281231"


def test_refresh_fails_fast_when_calendar_stops_at_end():
    # 复现 2026-12-01 的写死缺陷：日历恰好停在数据日必须直接报错，不能静默放行。
    with pytest.raises(RuntimeError, match="exec_date"):
        refresh.check_calendar_covers_next_day(["20261230", "20261231"], "20261231")

    # 数据日不在日历里也要报错
    with pytest.raises(RuntimeError, match="not an SSE trading day"):
        refresh.check_calendar_covers_next_day(["20261230", "20261231"], "20270104")

    # 正常日历（含次年首个交易日）放行
    refresh.check_calendar_covers_next_day(["20261231", "20270104"], "20261231")


def test_skip_em_keeps_versioned_event_cache(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cache_path = data_dir / "em_cb_list_20261201.parquet"
    cache_path.write_bytes(b"parquet fixture")
    cache = pd.DataFrame(
        {
            "SECUCODE": ["123092.SZ"],
            "SECURITY_CODE": ["123092"],
            "NOTICE_DATE_SH": ["2026-11-19 00:00:00"],
            "EXECUTE_REASON_SH": [5],
        }
    )
    monkeypatch.setattr(refresh, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(refresh.pd, "read_parquet", lambda path: cache)

    loaded = refresh._load_em_cache()

    assert loaded is not None
    assert loaded.iloc[0]["SECUCODE"] == "123092.SZ"
    assert refresh._latest_em_file() == str(cache_path)


def test_year_end_signal_gets_next_year_exec_date(tmp_path):
    # 年末最后一个交易日必须是月末信号日；exec_date 落在次年首个交易日。
    dates = ["20261230", "20261231", "20270104", "20270105"]
    prices = {code: 90.0 for code in flat_codes()}
    data = make_data(dates, prices)
    engine = make_engine(tmp_path, data)

    result = engine.run_day("20261231")
    assert result["status"] == "ok"
    pending = engine.state["pending"]
    assert pending is not None, "年末信号日必须生成 pending，不能静默跳过"
    assert pending["signal_date"] == "20261231"
    assert pending["exec_date"] == "20270104"
    assert len(pending["targets"]) == 20
    assert "signal n=20 exec=20270104" in result["entry"]["note"]

    engine.run_day("20270104")
    assert len(read_trades(tmp_path)) == 20
