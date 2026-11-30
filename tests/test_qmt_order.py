# coding=utf-8
"""broker/qmt_order.py 桩测试。

只覆盖该模块真实存在的行为：参数构造、买卖方向、SAFEMODE、反查乐观确认、
pending 确认/超时回滚。所有 QMT 交互都用本地桩；不 import xtquant、不连客户端、
不写任何账本或运行目录。

覆盖边界说明：qmt_order.py 本身没有撤单重挂与 order_id 反查实现（撤单/重挂/
order_id 状态机在 strategy_p16_* 自闭环源码里，已由
tests/test_p16_{g2,ens,v13}_state_machine.py 覆盖）。此处不硬造该层分支。
"""
import pytest

from broker import qmt_order


ACCOUNT = "67014907"
CODE = "000001.SZ"


class Ctx:
    def __init__(self, lookup=None):
        if lookup is not None:
            self.get_trade_detail_data = lookup


def _patch_passorder(monkeypatch, ret=0):
    calls = []

    def fake_passorder(*args):
        calls.append(args)
        return ret

    monkeypatch.setattr(qmt_order, "passorder", fake_passorder, raising=False)
    return calls


def test_limit_buy_uses_correct_signature(monkeypatch):
    calls = _patch_passorder(monkeypatch)
    ctx = Ctx()
    result = qmt_order.QmtOrderExecutor(ctx, ACCOUNT).send_limit_order(
        "BUY", CODE, "10.5", 200
    )
    assert result.status == "SUBMITTED"
    assert result.ok() is True
    assert calls == [
        (qmt_order.OP_BUY, qmt_order.ORDER_TYPE_VOL, ACCOUNT, CODE,
         qmt_order.PRTYPE_LIMIT, 10.5, 200, ctx)
    ]


def test_limit_sell_uses_sell_operator(monkeypatch):
    calls = _patch_passorder(monkeypatch)
    result = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).send_limit_order(
        "SELL", CODE, 9.25, 300
    )
    assert result.status == "SUBMITTED"
    assert calls[0][0] == qmt_order.OP_SELL
    assert calls[0][5] == 9.25
    assert calls[0][6] == 300


@pytest.mark.parametrize("volume", [0, -1, None])
def test_limit_rejects_non_positive_volume(monkeypatch, volume):
    calls = _patch_passorder(monkeypatch)
    result = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).send_limit_order(
        "BUY", CODE, 10.0, volume
    )
    assert result.status == "REJECT"
    assert result.ok() is False
    assert calls == []


@pytest.mark.parametrize("price", [0, -0.01, "bad"])
def test_limit_rejects_non_positive_price(monkeypatch, price):
    calls = _patch_passorder(monkeypatch)
    result = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).send_limit_order(
        "BUY", CODE, price, 100
    )
    assert result.status == "REJECT"
    assert calls == []


def test_limit_nonzero_return_is_error(monkeypatch):
    _patch_passorder(monkeypatch, ret=-7)
    result = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).send_limit_order(
        "BUY", CODE, 10.0, 100
    )
    assert result.status == "ERR"
    assert "-7" in result.note
    assert result.ok() is False


def test_limit_passorder_exception_is_wrapped(monkeypatch):
    def boom(*args):
        raise RuntimeError("qmt down")

    monkeypatch.setattr(qmt_order, "passorder", boom, raising=False)
    result = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).send_limit_order(
        "BUY", CODE, 10.0, 100
    )
    assert result.status == "EXC"
    assert "qmt down" in result.note


def test_safemode_skips_passorder_and_logs(monkeypatch):
    calls = _patch_passorder(monkeypatch)
    logs = []
    result = qmt_order.QmtOrderExecutor(
        Ctx(), ACCOUNT, safemode=True, log_fn=logs.append
    ).send_limit_order("SELL", CODE, 9.5, 100)
    assert result.status == "SAFEMODE"
    assert result.ok() is True
    assert calls == []
    assert logs and "SAFEMODE" in logs[0]


def test_market_buy_signature(monkeypatch):
    calls = _patch_passorder(monkeypatch)
    result = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).send_market_order(
        "BUY", CODE, 200
    )
    assert result.status == "SUBMITTED"
    assert calls == [
        (qmt_order.OP_BUY, qmt_order.ORDER_TYPE_VOL, ACCOUNT, CODE,
         qmt_order.PRTYPE_LATEST, 0, 200, calls[0][-1])
    ]


def test_market_sell_custom_price_type(monkeypatch):
    calls = _patch_passorder(monkeypatch)
    qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).send_market_order(
        "SELL", CODE, 300, price_type=5
    )
    assert calls[0][0] == qmt_order.OP_SELL
    assert calls[0][4] == 5
    assert calls[0][5] == 0
    assert calls[0][6] == 300


@pytest.mark.parametrize("volume", [0, -3, None])
def test_market_rejects_non_positive_volume(monkeypatch, volume):
    calls = _patch_passorder(monkeypatch)
    result = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).send_market_order(
        "BUY", CODE, volume
    )
    assert result.status == "REJECT"
    assert calls == []


def test_safemode_market_skips_passorder(monkeypatch):
    calls = _patch_passorder(monkeypatch)
    logs = []
    result = qmt_order.QmtOrderExecutor(
        Ctx(), ACCOUNT, safemode=True, log_fn=logs.append
    ).send_market_order("BUY", CODE, 100)
    assert result.status == "SAFEMODE"
    assert calls == []
    assert "SAFEMODE" in logs[0]


def test_lookup_optimistic_without_qmt_lookup():
    status, order_id = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT).lookup_order(
        CODE, "BUY"
    )
    assert (status, order_id) == ("OPTIMISTIC", None)


def test_lookup_filled_when_qmt_returns_rows():
    calls = []

    def lookup(*args):
        calls.append(args)
        return [object()]

    status, order_id = qmt_order.QmtOrderExecutor(
        Ctx(lookup), ACCOUNT
    ).lookup_order(CODE, "SELL")
    assert (status, order_id) == ("FILLED", None)
    assert calls == [(ACCOUNT, "stock", CODE, "today")]


def test_lookup_unfilled_when_qmt_returns_empty():
    status, _ = qmt_order.QmtOrderExecutor(
        Ctx(lambda *a: []), ACCOUNT
    ).lookup_order(CODE, "BUY")
    assert status == "UNFILLED"


def test_lookup_exception_falls_back_to_optimistic():
    def boom(*args):
        raise RuntimeError("lookup failed")

    status, _ = qmt_order.QmtOrderExecutor(Ctx(boom), ACCOUNT).lookup_order(
        CODE, "BUY"
    )
    assert status == "OPTIMISTIC"


def test_register_pending_key_and_payload(monkeypatch):
    monkeypatch.setattr(qmt_order.time, "time", lambda: 1234.5)
    ex = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT)
    ex.register_pending(CODE, 100, "BUY")
    assert ex._pending == {
        "BUY_%s" % CODE: {
            "code": CODE,
            "volume": 100,
            "t": 1234.5,
            "side": "BUY",
        }
    }


def test_pending_optimistic_confirm(monkeypatch):
    monkeypatch.setattr(qmt_order.time, "time", lambda: 1000.0)
    ex = qmt_order.QmtOrderExecutor(Ctx(), ACCOUNT)
    ex.register_pending(CODE, 100, "BUY")
    confirmed, rolled_back = [], []
    ex.check_pending_orders(
        lambda code, vol: confirmed.append((code, vol)),
        lambda code, vol: rolled_back.append((code, vol)),
    )
    assert confirmed == [(CODE, 100)]
    assert rolled_back == []
    assert ex._pending == {}


def test_pending_filled_confirm(monkeypatch):
    monkeypatch.setattr(qmt_order.time, "time", lambda: 1000.0)
    ex = qmt_order.QmtOrderExecutor(Ctx(lambda *a: [object()]), ACCOUNT)
    ex.register_pending(CODE, 200, "SELL")
    confirmed, rolled_back = [], []
    ex.check_pending_orders(
        lambda code, vol: confirmed.append((code, vol)),
        lambda code, vol: rolled_back.append((code, vol)),
    )
    assert confirmed == [(CODE, 200)]
    assert rolled_back == []


def test_pending_timeout_buy_keeps_ledger(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(qmt_order.time, "time", lambda: now[0])
    ex = qmt_order.QmtOrderExecutor(Ctx(lambda *a: []), ACCOUNT, pending_timeout=30)
    ex.register_pending(CODE, 100, "BUY")
    ex._pending["BUY_%s" % CODE]["t"] = 900.0
    confirmed, rolled_back = [], []
    ex.check_pending_orders(
        lambda code, vol: confirmed.append((code, vol)),
        lambda code, vol: rolled_back.append((code, vol)),
    )
    assert confirmed == [(CODE, 100)]
    assert rolled_back == []
    assert ex._pending == {}


def test_pending_timeout_sell_rolls_back(monkeypatch):
    monkeypatch.setattr(qmt_order.time, "time", lambda: 1000.0)
    ex = qmt_order.QmtOrderExecutor(Ctx(lambda *a: []), ACCOUNT, pending_timeout=30)
    ex.register_pending(CODE, 300, "SELL")
    ex._pending["SELL_%s" % CODE]["t"] = 900.0
    confirmed, rolled_back = [], []
    ex.check_pending_orders(
        lambda code, vol: confirmed.append((code, vol)),
        lambda code, vol: rolled_back.append((code, vol)),
    )
    assert confirmed == []
    assert rolled_back == [(CODE, 300)]
    assert ex._pending == {}


def test_pending_unfilled_within_timeout_stays(monkeypatch):
    monkeypatch.setattr(qmt_order.time, "time", lambda: 1000.0)
    ex = qmt_order.QmtOrderExecutor(Ctx(lambda *a: []), ACCOUNT, pending_timeout=30)
    ex.register_pending(CODE, 100, "BUY")
    ex._pending["BUY_%s" % CODE]["t"] = 990.0
    confirmed, rolled_back = [], []
    ex.check_pending_orders(
        lambda code, vol: confirmed.append((code, vol)),
        lambda code, vol: rolled_back.append((code, vol)),
    )
    assert confirmed == []
    assert rolled_back == []
    assert "BUY_%s" % CODE in ex._pending


def test_convenience_buy_and_sell(monkeypatch):
    calls = _patch_passorder(monkeypatch)
    assert qmt_order.buy(Ctx(), ACCOUNT, CODE, 10.0, 100).status == "SUBMITTED"
    assert qmt_order.sell(Ctx(), ACCOUNT, CODE, 9.0, 100).status == "SUBMITTED"
    assert calls[0][0] == qmt_order.OP_BUY
    assert calls[1][0] == qmt_order.OP_SELL


@pytest.mark.parametrize(
    "status,expected",
    [
        ("SUBMITTED", True),
        ("SAFEMODE", True),
        ("REJECT", False),
        ("ERR", False),
        ("EXC", False),
    ],
)
def test_order_result_ok_matrix(status, expected):
    assert qmt_order.OrderResult(status).ok() is expected


def test_as_float_fallback():
    assert qmt_order._as_float("2.5") == 2.5
    assert qmt_order._as_float(None, default=9.9) == 9.9
    assert qmt_order._as_float("bad", default=-1.0) == -1.0
