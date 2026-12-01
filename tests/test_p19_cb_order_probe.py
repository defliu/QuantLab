# coding=utf-8
"""P19 QMT 转债委托验证单单测（无 QMT / 无网络 / 无文件 IO）。

用假 C 对象注入全局函数，覆盖：时间闸、下单参数、反查、撤单、终态、
重启幂等（接管已有活动单 / 已有终态不重复下单）、他人委托隔离。
"""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERIFY_DIR = ROOT / "projects" / "Project_19_可转债双低" / "verify"
SRC = VERIFY_DIR / "p19_cb_order_probe_src.py"
BUILDER = VERIFY_DIR / "build_p19_cb_order_probe.py"
COLLECTOR = VERIFY_DIR / "collect_probe_evidence.py"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


probe_mod = load_module("p19_cb_order_probe_src", SRC)
builder_mod = load_module("p19_build_cb_order_probe", BUILDER)
collector_mod = load_module("p19_collect_probe_evidence", COLLECTOR)


@pytest.fixture(autouse=True)
def _freeze_local_test_date(monkeypatch):
    """Pin the probe's local-date safety gate to TEST_DATE.

    Probe._in_window() intentionally requires both the market clock and the
    host's local date to equal TEST_DATE, so tests must not depend on the
    date of the machine running them.  CI runs in UTC, where 2026-12-01
    09:31 CST is still 2026-11-30, which used to short-circuit every case.
    Freeze only the no-argument localtime() call used by that gate; calls
    with an explicit timestamp stay real so epoch / millisecond clock
    parsing still round-trips through the host timezone.
    """
    real_localtime = time.localtime

    def _localtime(secs=None):
        if secs is None:
            return time.struct_time((2026, 12, 1, 9, 31, 0, 0, 0, -1))
        return real_localtime(secs)

    monkeypatch.setattr(probe_mod.time, "localtime", _localtime)


class FakeC(object):
    def __init__(self, clock=(2026, 12, 1, 9, 31, 0)):
        self.clock = clock

    def get_current_time(self):
        year, month, day, hour, minute, second = self.clock
        return time.struct_time((year, month, day, hour, minute, second, 0, 0, 0))

    def get_full_tick(self, codes):
        return {
            code: {"lastClose": probe_mod.STATIC_PRE_CLOSE.get(code, 0.0),
                   "lastPrice": 0.0}
            for code in codes
        }


class FakeNoCurrentTimeC(object):
    """沙箱 3.12 宿主：__PyContext 无 get_current_time，只有 tick timetag。"""

    def __init__(self, clock=(2026, 12, 1, 9, 31, 0)):
        self.clock = clock

    def get_tick_timetag(self):
        year, month, day, hour, minute, second = self.clock
        return time.mktime((year, month, day, hour, minute, second, 0, 0, -1))

    def get_full_tick(self, codes):
        return {
            code: {"lastClose": probe_mod.STATIC_PRE_CLOSE.get(code, 0.0),
                   "lastPrice": 0.0}
            for code in codes
        }


class FakeMsTickC(object):
    """沙箱 3.12 宿主 timetag 返回毫秒时间戳（2026-12-01 实测口径）。"""

    def __init__(self, clock=(2026, 12, 1, 9, 31, 0)):
        self.clock = clock

    def get_tick_timetag(self):
        year, month, day, hour, minute, second = self.clock
        return int(time.mktime((year, month, day, hour, minute, second, 0, 0, -1)) * 1000)

    def get_full_tick(self, codes):
        return {
            code: {"lastClose": probe_mod.STATIC_PRE_CLOSE.get(code, 0.0),
                   "lastPrice": 0.0}
            for code in codes
        }


class FakeFullTickClockC(object):
    """没有任何 timetag 接口，只能从 get_full_tick 的毫秒 time 取行情时间。"""

    def __init__(self, clock=(2026, 12, 1, 9, 31, 0)):
        self.clock = clock

    def get_full_tick(self, codes):
        year, month, day, hour, minute, second = self.clock
        stamp = int(time.mktime((year, month, day, hour, minute, second, 0, 0, -1)) * 1000)
        return {
            code: {"time": stamp,
                   "lastClose": probe_mod.STATIC_PRE_CLOSE.get(code, 0.0),
                   "lastPrice": 0.0}
            for code in codes
        }


class FakeStaleTickC(object):
    """沙箱盘前实测：timetag 停在上一交易日 15:00:06（字符串口径）。"""

    def __init__(self, stamp="20261130 15:00:06"):
        self.stamp = stamp

    def get_tick_timetag(self):
        return self.stamp

    def get_full_tick(self, codes):
        return {
            code: {"lastClose": probe_mod.STATIC_PRE_CLOSE.get(code, 0.0),
                   "lastPrice": 0.0}
            for code in codes
        }


class FakeOrder(object):
    def __init__(self, code="127082.SZ", status=50, oid="12", sysid="345",
                 volume=10, traded=0, remark=None, user_id=None):
        self.m_strInstrumentID = code
        self.m_nOrderStatus = status
        self.m_nOrderID = oid
        self.m_strOrderSysID = sysid
        self.m_nVolume = volume
        self.m_nVolumeTraded = traded
        self.m_strRemark = probe_mod.REMARK if remark is None else remark
        self.m_strUserOrderId = (
            probe_mod.USER_ORDER_ID if user_id is None else user_id)


class Desk(object):
    """假柜台：记录调用，按脚本返回委托/成交。"""

    def __init__(self):
        self.orders = []
        self.deals = []
        self.passorder_calls = []
        self.cancel_calls = []
        self.can_cancel_calls = []

    def install(self, monkeypatch):
        # These names are injected by the QMT formula host at runtime, so they
        # do not exist as module attributes when the source is imported by pytest.
        monkeypatch.setattr(probe_mod, "passorder", self.passorder, raising=False)
        monkeypatch.setattr(probe_mod, "get_trade_detail_data", self.query, raising=False)
        monkeypatch.setattr(probe_mod, "can_cancel_order", self.can_cancel, raising=False)
        monkeypatch.setattr(probe_mod, "cancel", self.cancel, raising=False)

    def passorder(self, *args):
        self.passorder_calls.append(args)
        return 0

    def query(self, account, account_type, kind):
        if kind == "order":
            return list(self.orders)
        if kind == "deal":
            return list(self.deals)
        raise AssertionError("unexpected query kind %s" % kind)

    def can_cancel(self, oid, account, account_type):
        self.can_cancel_calls.append((oid, account, account_type))
        return True

    def cancel(self, oid, account, account_type, C):
        self.cancel_calls.append((oid, account, account_type, C))
        return 0


def make_probe(clock_ref):
    return probe_mod.Probe(now_fn=lambda: clock_ref["t"])


def test_time_gate_blocks_before_open_and_other_dates(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    probe.step(FakeC((2026, 12, 1, 9, 29, 59)))
    probe.step(FakeC((2026, 12, 2, 10, 0, 0)))
    probe.step(FakeC((2026, 12, 1, 12, 0, 0)))
    assert desk.passorder_calls == []
    assert probe.stage == "WAIT"


def test_clock_falls_back_to_tick_timetag(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    probe.step(FakeNoCurrentTimeC((2026, 12, 1, 9, 31, 0)))
    assert len(desk.passorder_calls) == 1
    assert probe.stage == "ORDERED"


def test_clock_normalizes_millisecond_timetag(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    probe.step(FakeMsTickC((2026, 12, 1, 9, 31, 0)))
    assert len(desk.passorder_calls) == 1
    assert probe.stage == "ORDERED"


def test_clock_falls_back_to_full_tick_time(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    probe.step(FakeFullTickClockC((2026, 12, 1, 9, 31, 0)))
    assert len(desk.passorder_calls) == 1
    assert probe.stage == "ORDERED"


def test_clock_local_fallback_is_labelled():
    class FakeNoClockC(object):
        def get_full_tick(self, codes):
            return {}

    probe = probe_mod.Probe()
    clock, source = probe._clock(FakeNoClockC())
    assert clock is not None
    assert source == "local"


def test_parse_clock_accepts_ms_and_14_digit_text():
    ms = int(time.mktime((2026, 12, 1, 9, 31, 0, 0, 0, -1)) * 1000)
    assert probe_mod._parse_clock(ms) == (2026, 12, 1, 9, 31, 0)
    assert probe_mod._parse_clock("20261201 09:31:00") == (2026, 12, 1, 9, 31, 0)
    assert probe_mod._parse_clock(20261201093100) == (2026, 12, 1, 9, 31, 0)
    assert probe_mod._parse_clock(0) is None
    assert probe_mod._parse_clock(None) is None


def test_stale_market_clock_falls_back_to_local_on_test_date(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    monkeypatch.setattr(
        probe_mod.time, "localtime",
        lambda *args: time.struct_time((2026, 12, 1, 9, 31, 0, 0, 0, 0)))
    probe = make_probe({"t": 1000.0})
    probe.step(FakeStaleTickC())
    assert len(desk.passorder_calls) == 1
    assert probe._src.startswith("local(stale:get_tick_timetag@20261130-150006")
    assert probe.stage == "ORDERED"


def test_stale_market_clock_does_not_trade_after_test_date(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    monkeypatch.setattr(
        probe_mod.time, "localtime",
        lambda *args: time.struct_time((2026, 12, 2, 9, 31, 0, 0, 0, 0)))
    probe = make_probe({"t": 1000.0})
    probe.step(FakeStaleTickC())
    assert desk.passorder_calls == []
    assert probe.stage == "WAIT"


def test_frozen_intraday_clock_falls_back_to_local(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    monkeypatch.setattr(
        probe_mod.time, "localtime",
        lambda *args: time.struct_time((2026, 12, 1, 9, 31, 0, 0, 0, 0)))
    probe = make_probe({"t": 1000.0})
    probe.step(FakeStaleTickC("20261201 09:20:00"))
    assert len(desk.passorder_calls) == 1
    assert probe._src.startswith("local(stale:get_tick_timetag@20261201-092000")


def test_happy_path_order_query_cancel_terminal(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    C = FakeC()

    probe.step(C)
    assert len(desk.passorder_calls) == 1
    args = desk.passorder_calls[0]
    assert args[0] == 23 and args[1] == 1101
    assert args[2] == "70180771" and args[3] == "127082.SZ"
    assert args[4] == 11
    pre = probe_mod.STATIC_PRE_CLOSE["127082.SZ"]
    assert pre * 0.8 < args[5] < pre * 0.9
    assert args[6] == 10 and args[7] == probe_mod.REMARK
    assert args[9] == probe_mod.USER_ORDER_ID
    assert probe.stage == "ORDERED"

    desk.orders = [FakeOrder(status=50)]
    clock["t"] += 10
    probe.step(C)
    assert (probe.oid, probe.sysid) == ("12", "345")

    clock["t"] += 15
    probe.step(C)
    assert len(desk.cancel_calls) == 1
    assert desk.cancel_calls[0][0] == "345"
    assert probe.stage == "CANCEL_SENT"

    desk.orders = [FakeOrder(status=53, traded=0)]
    clock["t"] += 10
    probe.step(C)
    assert probe.done is True
    assert probe.last_status == 53
    assert probe.stage == "DONE"


def test_partial_fill_is_not_terminal(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    C = FakeC()
    desk.orders = [FakeOrder(status=55, traded=10)]
    probe.step(C)
    assert desk.passorder_calls == []
    assert probe.stage == "ORDERED"
    clock["t"] += 25
    probe.step(C)
    assert len(desk.cancel_calls) == 1
    clock["t"] += 10
    probe.step(C)
    assert probe.done is False


def test_rejected_order_finishes_without_cancel(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    C = FakeC()
    probe.step(C)
    desk.orders = [FakeOrder(status=57, traded=0)]
    clock["t"] += 10
    probe.step(C)
    assert probe.done is True
    assert desk.cancel_calls == []
    assert probe.last_status == 57


def test_preexisting_terminal_does_not_reorder(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    desk.orders = [FakeOrder(status=56, traded=10)]
    probe.step(FakeC())
    assert desk.passorder_calls == []
    assert probe.done is True


def test_other_strategy_order_is_not_adopted(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    desk.orders = [FakeOrder(status=50, remark="P16_OTHER", user_id="P16X")]
    probe.step(FakeC())
    assert len(desk.passorder_calls) == 1


def test_code_without_suffix_matches(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    C = FakeC()
    probe._choose(C)
    desk.orders = [FakeOrder(code="127082", status=50)]
    probe.step(C)
    assert probe.oid == "12"
    assert desk.passorder_calls == []


def test_remark_with_host_decoration_matches(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    desk.orders = [FakeOrder(status=50, remark="P19CB_20261201 1/1")]
    probe.step(FakeC())
    assert probe.oid == "12"
    assert desk.passorder_calls == []


def test_remark_is_bare_user_order_id_matches(monkeypatch):
    """2026-12-01 沙箱实测：m_strRemark 只含 userOrderId，m_strUserOrderId 为空。"""
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    desk.orders = [FakeOrder(status=50, remark=probe_mod.USER_ORDER_ID,
                             user_id="")]
    probe.step(FakeC())
    assert probe.oid == "12"
    assert desk.passorder_calls == []


def test_volume_falls_back_to_total_original():
    class OrderTotalOriginal(object):
        m_nVolumeTotalOriginal = 10

    assert probe_mod._volume_of(OrderTotalOriginal()) == 10


def test_order_ref_only_order_can_still_be_cancelled(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    clock = {"t": 1000.0}
    probe = make_probe(clock)

    class RefOnlyOrder(object):
        m_strInstrumentID = "127082.SZ"
        m_nOrderStatus = 50
        m_strOrderRef = "REF7788"
        m_nVolume = 10
        m_nVolumeTraded = 0
        m_strRemark = "P19CB_20261201"

    desk.orders = [RefOnlyOrder()]
    probe.step(FakeC())
    assert (probe.oid, probe.sysid) == ("REF7788", "")
    clock["t"] += 25
    probe.step(FakeC())
    assert len(desk.cancel_calls) == 1
    assert desk.cancel_calls[0][0] == "REF7788"


def test_account_guard_blocks_real_account(monkeypatch):
    desk = Desk()
    desk.install(monkeypatch)
    monkeypatch.setattr(probe_mod, "ACCOUNT_ID", "67014907")
    clock = {"t": 1000.0}
    probe = make_probe(clock)
    probe.step(FakeC())
    assert desk.passorder_calls == []
    assert probe.done is True


def test_price_is_above_limit_down_and_far_below_market():
    for pre in probe_mod.STATIC_PRE_CLOSE.values():
        price = round(pre * probe_mod.PRICE_RATIO, 2)
        assert price > pre * 0.8
        assert price < pre * 0.85


def test_builder_emits_gbk_no_bom_py312(tmp_path):
    out = tmp_path / "strategy_p19_cb_order_probe.py"
    result = builder_mod.build(str(SRC), str(out), "20261201-030000")
    raw = out.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw[:13] == b"# coding=gbk\n"
    text = raw.decode("gbk")
    assert "BUILD_TAG = \"20261201-030000\"" in text
    assert text.count("BUILD_TAG = ") == 1
    assert "pandas" not in text.lower()
    assert "numpy" not in text.lower()
    assert result["build_tag"] == "20261201-030000"


def test_collect_evidence_skips_old_build_and_decodes_mixed_log(tmp_path):
    model = "STRATEGY_P16_G2_EXEC_SBX.py"
    old = (
        "2026-12-01 02:00:00,000 [INFO] [0x1] reqid = 0D:\\QMT交易端模拟\\python\\%s_1, "
        "output = [P19CB] INIT BUILD_TAG=20261201-010000 old\n[P19CB] OLDBUILD\n" % model
    )
    new = (
        "2026-12-01 02:57:14,371 [INFO] [0x2] reqid = 0D:\\QMT交易端模拟\\python\\%s_2, "
        "output = [P19CB] INIT BUILD_TAG=20261201-025629 new\n"
        "[P19CB] ORDER code=127082.SZ price=99.23 vol=10 ret=None\n"
        "[P19CB] FINAL reason=cancel_confirmed\n" % model
    )
    noise = (
        "2026-12-01 02:58:00,000 [INFO] [0x3] reqid = 0D:\\QMT交易端模拟\\python\\"
        "STRATEGY_P16_G2_SELFCONTAINED.py_4, output = [P16G2I] other model\n"
    )
    raw = (
        old.encode("utf-8")
        + new.encode("utf-8")
        + "[P19CB] GBK中文行\n".encode("gbk")
        + noise.encode("utf-8")
    )
    log = tmp_path / "FormulaOutput.log"
    log.write_bytes(raw)
    _, picked = collector_mod.collect(str(log), "20261201-025629", model)
    body = "\n".join("\n".join(batch["body"]) for batch in picked)
    assert "[P19CB] ORDER" in body
    assert "[P19CB] FINAL reason=cancel_confirmed" in body
    assert "GBK中文行" in body
    assert "OLDBUILD" not in body
    assert len(picked) == 1
