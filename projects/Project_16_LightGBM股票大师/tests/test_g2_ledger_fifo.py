# coding: utf-8
"""g2_ledger_fifo 单测：T-20261115-002 第二批（2026-12-03）。

覆盖：单笔买入卖出 / 多次加仓后部分卖出 / 全部清仓 / 跨标的并行 / 零持仓边界
外加：同秒多笔行序、零价卖单消耗成本层、legacy 隔离、fee_mode=net/gross。

运行：python -m pytest tests/test_g2_ledger_fifo.py -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import g2_ledger_fifo as F  # noqa: E402

FEE0 = {"comm_rate": 0.0, "comm_min": 0.0, "stamp_rate": 0.0, "trans_rate": 0.0}


def row(t, code, side, vol, price, **kw):
    d = {"time": t, "code": code, "side": side, "vol": vol, "price": price}
    d.update(kw)
    return d


# ---------------------------------------------------------------- 1. 单笔买入卖出
def test_single_buy_sell_net_fee():
    rows = [row("2026-01-01 09:30:00", "000001.SZ", "BUY", 1000, 10.0),
            row("2026-01-02 09:30:00", "000001.SZ", "SELL", 1000, 11.0)]
    r = F.compute_fifo(rows, fees=F.DEFAULT_FEES)
    # 买入含费成本 10000 + max(5,2)=5 ; 卖出净回笼 11000 - max(5,2.2)=5 - 5.5(印花) = 10989.5
    assert r["realized"] == pytest.approx(10989.5 - 10005.0, abs=1e-6)
    assert r["positions"] == {}
    assert r["float_pnl_status"] == "unavailable"
    assert r["float_pnl"] is None
    assert r["buys"] == 1 and r["sells"] == 1


def test_single_buy_sell_zero_fee_gross_net_equal():
    rows = [row("2026-01-01 09:30:00", "000001.SZ", "BUY", 100, 10.0),
            row("2026-01-02 09:30:00", "000001.SZ", "SELL", 100, 12.0)]
    r = F.compute_fifo(rows, fees=FEE0)
    assert r["realized"] == pytest.approx(200.0)
    assert r["realized_gross"] == pytest.approx(200.0)
    assert r["equity"] == pytest.approx(100200.0)


# ---------------------------------------------------------------- 2. 多次加仓后部分卖出（FIFO 顺序）
def test_partial_sell_consumes_oldest_lot_first():
    rows = [row("2026-01-01 09:30:00", "600000.SH", "BUY", 100, 10.0),   # 老批 10
            row("2026-01-02 09:30:00", "600000.SH", "BUY", 100, 20.0),   # 新批 20
            row("2026-01-03 09:30:00", "600000.SH", "SELL", 100, 30.0)]  # 卖 100 → 结转老批
    r = F.compute_fifo(rows, fees=FEE0)
    assert r["realized"] == pytest.approx(2000.0)       # (30-10)*100，不是 (30-20)*100
    assert r["positions"]["600000.SH"]["vol"] == 100
    assert r["positions"]["600000.SH"]["cost_gross"] == pytest.approx(2000.0)  # 剩新批


def test_partial_sell_spans_two_lots():
    rows = [row("2026-01-01", "600000.SH", "BUY", 50, 10.0),
            row("2026-01-02", "600000.SH", "BUY", 50, 20.0),
            row("2026-01-03", "600000.SH", "SELL", 80, 30.0)]
    r = F.compute_fifo(rows, fees=FEE0)
    # 老批 50@10 → +1000；新批 30@20 → +300
    assert r["realized"] == pytest.approx(1300.0)
    assert r["positions"]["600000.SH"]["vol"] == 20


# ---------------------------------------------------------------- 3. 全部清仓
def test_full_liquidation_leaves_no_position():
    rows = [row("2026-01-01", "000001.SZ", "BUY", 300, 10.0),
            row("2026-01-02", "000001.SZ", "SELL", 100, 11.0),
            row("2026-01-03", "000001.SZ", "SELL", 200, 9.0)]
    r = F.compute_fifo(rows, fees=FEE0)
    assert r["positions"] == {}
    assert r["realized"] == pytest.approx(100 * 1 + 200 * (-1))
    assert r["equity"] == pytest.approx(99900.0)  # 100000 + (-100)


def test_sell_more_than_hold_clamps_to_zero():
    rows = [row("2026-01-01", "000001.SZ", "BUY", 100, 10.0),
            row("2026-01-02", "000001.SZ", "SELL", 500, 12.0)]  # 超卖 400 无成本层
    r = F.compute_fifo(rows, fees=FEE0)
    assert r["realized"] == pytest.approx(200.0)  # 只结转有成本的 100
    assert r["positions"] == {}


# ---------------------------------------------------------------- 4. 跨标的并行
def test_multi_code_independent_queues():
    rows = [row("2026-01-01", "000001.SZ", "BUY", 100, 10.0),
            row("2026-01-01", "600000.SH", "BUY", 100, 50.0),
            row("2026-01-02", "000001.SZ", "SELL", 100, 12.0),
            row("2026-01-02", "600000.SH", "SELL", 100, 45.0)]
    r = F.compute_fifo(rows, fees=FEE0)
    assert r["realized"] == pytest.approx(200.0 + (-500.0))
    assert r["positions"] == {}
    assert r["era_breakdown"]["new_ledger"] == pytest.approx(-300.0)


# ---------------------------------------------------------------- 5. 零持仓边界
def test_empty_rows_zero_position():
    r = F.compute_fifo([], fees=FEE0)
    assert r["realized"] == 0.0
    assert r["equity"] == 100000.0
    assert r["positions"] == {}
    assert r["float_pnl_status"] == "unavailable"
    assert r["buys"] == 0 and r["sells"] == 0


def test_buy_only_no_realized():
    rows = [row("2026-01-01", "000001.SZ", "BUY", 100, 10.0)]
    r = F.compute_fifo(rows, fees=FEE0)
    assert r["realized"] == 0.0
    assert r["equity"] == 100000.0
    assert r["positions"]["000001.SZ"]["vol"] == 100


# ---------------------------------------------------------------- 补充边界
def test_same_second_sorted_by_input_order():
    rows = [row("2026-01-01 09:30:00", "000001.SZ", "BUY", 100, 10.0),  # 行 0
            row("2026-01-01 09:30:00", "000001.SZ", "BUY", 100, 20.0),  # 行 1
            row("2026-01-02 09:30:00", "000001.SZ", "SELL", 100, 30.0)]
    # 输入乱序：把新批放前面、老批放后面，同秒仍应按【账本行序】老批先结转
    rows_reordered = [rows[1], rows[0], rows[2]]
    r = F.compute_fifo(rows_reordered, fees=FEE0)
    assert r["realized"] == pytest.approx(1000.0)  # 若按 reordered 顺序会得 2000，故验证行序键生效


def test_zero_price_sell_consumes_cost_no_realized():
    rows = [row("2026-01-01", "000001.SZ", "BUY", 100, 10.0),
            row("2026-01-02", "000001.SZ", "SELL", 100, 0.0),   # 零价：扣成本不计盈亏
            row("2026-01-03", "000001.SZ", "BUY", 100, 20.0),
            row("2026-01-04", "000001.SZ", "SELL", 100, 30.0)]
    r = F.compute_fifo(rows, fees=FEE0)
    assert r["zero_price_sells"] == 1
    assert r["realized"] == pytest.approx(1000.0)  # 仅第二笔 (30-20)*100
    assert r["positions"] == {}


def test_legacy_entries_isolated_from_new_ledger():
    rows = [row("2026-01-01", "000001.SZ", "BUY", 100, 10.0),
            row("2026-01-02", "000001.SZ", "SELL", 100, 12.0)]
    legacy = [{"era": "file_bridge_legacy", "source": "g2_strategy_capital.json.bak",
               "realized": -6499.0}]
    r = F.compute_fifo(rows, fees=FEE0, legacy_entries=legacy)
    assert r["realized"] == pytest.approx(200.0)          # 不含 legacy
    assert r["equity"] == pytest.approx(100200.0)         # 不含 legacy
    assert r["legacy_breakdown"]["file_bridge_legacy|g2_strategy_capital.json.bak"] == pytest.approx(-6499.0)


def test_era_breakdown_tracks_new_ledger():
    rows = [row("2026-01-01", "000001.SZ", "BUY", 100, 10.0, era="new_ledger"),
            row("2026-01-02", "000001.SZ", "SELL", 100, 12.0, era="new_ledger")]
    r = F.compute_fifo(rows, fees=FEE0)
    assert r["era_breakdown"]["new_ledger"] == pytest.approx(200.0)


def test_invalid_fee_mode_raises():
    with pytest.raises(ValueError):
        F.compute_fifo([], fee_mode="bad")


def test_estimate_float_report_only(monkeypatch):
    pos = {"000001.SZ": {"vol": 100, "cost_net": 1000.0}}
    out = F.estimate_float_for_report_only(pos, {"000001.SZ": 12.0}, fees=FEE0)
    assert out["float_pnl_est"] == pytest.approx(200.0)
    assert out["status"] == "unavailable"
