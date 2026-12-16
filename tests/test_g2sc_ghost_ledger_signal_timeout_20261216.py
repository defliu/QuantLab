# coding=utf-8
"""G2SC 幽灵账本与信号超时保护（T-20261216-060 / item 59，2026-12-16）。"""
import datetime
import io
import json
import types
import urllib.request
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SRC = (
    ROOT
    / "projects"
    / "Project_16_LightGBM股票大师"
    / "strategy"
    / "strategy_p16_g2_selfcontained_src.py"
)

CODE = "603458.SH"
HELD_A = "000863.SZ"
HELD_B = "300633.SZ"


class FakeTime(object):
    def __init__(self):
        self._t = 1000000.0

    def time(self):
        return self._t

    def sleep(self, seconds):
        self._t += float(seconds)

    def strftime(self, fmt, tt=None):
        now = datetime.datetime(2026, 12, 16, 9, 50, 5) + datetime.timedelta(
            seconds=self._t - 1000000.0
        )
        if tt is not None:
            return datetime.datetime(*tt[:6]).strftime(fmt)
        return now.strftime(fmt)

    def localtime(self, ts=None):
        ts = self._t if ts is None else float(ts)
        now = datetime.datetime(2026, 12, 16, 9, 50, 5) + datetime.timedelta(
            seconds=ts - 1000000.0
        )
        return now.timetuple()


class FakeC(object):
    def __init__(self, now="09:50:05", clock=None, md_delay=0.0):
        self.now = now
        self.clock = clock
        self.md_delay = float(md_delay)
        self.md_calls = []

    def get_current_time(self):
        return self.now

    def get_market_data_ex(self, **kwargs):
        self.md_calls.append(kwargs)
        if self.clock is not None and self.md_delay:
            self.clock.sleep(self.md_delay)
        return {}


class Pos(object):
    def __init__(self, code, vol=9000):
        self.m_strInstrumentID = code
        self.m_nVolume = vol


def load():
    with io.open(str(SRC), "r", encoding="utf-8") as handle:
        source = handle.read()
    module = types.ModuleType("g2sc_ghost_ledger_under_test")
    module.__file__ = str(SRC)
    exec(compile(source, str(SRC), "exec"), module.__dict__)
    module.clock = FakeTime()
    module.g = module.__dict__
    module.g["time"] = module.clock
    return module


@pytest.fixture()
def h():
    module = load()
    module._g_pending.clear()
    module._g_positions.clear()
    module._g_risk_sold.clear()
    module._g_hold_dates = {HELD_A: "20261126", HELD_B: "20261126", CODE: "20261126"}
    module._g_whitelist = {HELD_A, HELD_B, CODE}
    module._g_signal_done = False
    module._g_signal_stage = ""
    module._g_passive = False
    module._g_signal_bought = set()
    module._g_signal_seq = 0
    module._g_signal_bars = {}
    module.g["SNAPSHOT_DATE"] = "20261215"
    module.g["SNAP_N"] = 4682
    return module


def _risk_info(code=CODE, vol=3500):
    return {"is_risk": True, "code": code, "vol": vol, "risk_reason": "SELL_TRAILING"}


def test_signal_timeout_constants_are_bounded(h):
    assert h.SIGNAL_BATCH == 20
    assert h.SIGNAL_TOTAL_BUDGET_SEC == 420.0
    assert h.SIGNAL_ACK_TIMEOUT_SEC == 10.0
    assert h.SIGNAL_BATCH * h.SIGNAL_ACK_TIMEOUT_SEC == 200.0


def test_risk_settle_full_fill_removes_hold_dates(h):
    h._risk_settle(_risk_info(), "FILLED", 3500)
    assert CODE not in h._g_hold_dates
    assert CODE in h._g_risk_sold
    assert h._g_hold_dates == {HELD_A: "20261126", HELD_B: "20261126"}


def test_risk_settle_full_volume_removes_hold_dates(h):
    h._risk_settle(_risk_info(), "CLOSED", 3500)
    assert CODE not in h._g_hold_dates
    assert CODE in h._g_risk_sold


def test_risk_settle_unknown_keeps_hold_dates(h):
    h._risk_settle(_risk_info(), "UNKNOWN", 0)
    assert CODE in h._g_hold_dates
    assert CODE in h._g_risk_sold


def test_risk_settle_closed_zero_keeps_hold_dates(h):
    h._risk_settle(_risk_info(), "CLOSED", 0)
    assert CODE in h._g_hold_dates
    assert CODE not in h._g_risk_sold


def test_partial_fill_flow_keeps_hold_dates(h):
    class Order(object):
        def __init__(self):
            self.m_nOrderStatus = 55
            self.m_nDealVolume = 1200
            self.m_nOrderVolume = 3500
            self.m_strInstrumentID = CODE
            self.m_strOptName = "卖出"
            self.m_strInsertTime = "2026-12-16 09:50:05"
            self.m_nOrderID = self.m_strOrderID = "1001"
            self.m_strSysid = "SYS1"
            self.m_strUserOrderId = ""
            self.m_strRemark = "P16G2I桥"

    fake_c = FakeC("09:51:00")
    h._lookup_order = lambda *args, **kwargs: ("1001", Order())
    h._g_pending["s1"] = {
        "code": CODE,
        "bridge_code": CODE,
        "action": "SELL",
        "vol": 3500,
        "cur_vol": 3500,
        "filled_so_far": 0,
        "price": 8.22,
        "trigger_price": 8.22,
        "cost_price": 9.00,
        "last_price": 8.22,
        "retry": 0,
        "order_id": "1001",
        "order_ids": ["1001"],
        "sysid": "SYS1",
        "status": "PENDING",
        "is_risk": True,
        "next_try_ts": 0,
        "risk_reason": "SELL_TRAILING",
        "window_end": "14:57",
    }
    written = []
    h._add_or_update_fill = lambda date, rec: written.append(rec)
    h._check_pending_orders(fake_c, "20261216")

    assert "s1" in h._g_pending
    assert CODE in h._g_hold_dates
    assert CODE not in h._g_risk_sold
    assert any(rec.get("status") == "PARTIAL_FILLED" for rec in written)


def test_signal_overdue_uses_strict_seconds_boundary(h):
    fake_c = FakeC("09:58:00")
    assert h._signal_overdue(fake_c) is False
    fake_c.now = "09:58:01"
    assert h._signal_overdue(fake_c) is True
    fake_c.now = "09:57:59"
    assert h._signal_overdue(fake_c) is False
    fake_c.now = "11:43:54"
    assert h._signal_overdue(fake_c) is True


def test_signal_overdue_accepts_struct_time(h):
    def time_tuple(hms):
        hour, minute, second = (int(part) for part in hms.split(":"))
        return datetime.datetime(2026, 12, 16, hour, minute, second).timetuple()

    fake_c = FakeC()
    fake_c.get_current_time = lambda: time_tuple("09:58:30")
    assert h._signal_overdue(fake_c) is True
    fake_c.get_current_time = lambda: time_tuple("09:57:00")
    assert h._signal_overdue(fake_c) is False


def _stub_signal_stages(h, calls):
    def watermark(C, date):
        calls.append("watermark")

    def scores(C, date, t0=None):
        calls.append("scores")
        return [(HELD_A, 0.9), (HELD_B, 0.8)]

    def plan(C, date, pairs, t0=None):
        calls.append("plan")
        return [], {"buys": 0, "sells": 0}

    def execute(order, date):
        calls.append("execute:%s" % order.get("code", ""))

    def sync(date):
        calls.append("sync")

    h._rebuild_signal_watermark = watermark
    h._compute_scores = scores
    h._plan_signal = plan
    h._execute_order = execute
    h._sync_ledger_report = sync


def test_run_signal_aborts_before_any_stage_when_start_overdue(h, capsys):
    calls = []
    _stub_signal_stages(h, calls)
    h._run_signal(FakeC("09:58:20"), "20261216")
    out = capsys.readouterr().out

    assert "[P16G2I][SIG-ABORT]" in out
    assert "stage=start" in out
    assert calls == []
    assert h._g_signal_done is True
    assert h._g_signal_stage == "aborted"


def test_run_signal_aborts_before_plan_and_execute_when_scores_overrun(h, capsys):
    calls = []
    _stub_signal_stages(h, calls)
    fake_c = FakeC()

    def scores(C, date, t0=None):
        calls.append("scores")
        h.clock.sleep(421)
        return [(HELD_A, 0.9)]

    h._compute_scores = scores
    h._run_signal(fake_c, "20261216")
    out = capsys.readouterr().out

    assert "[P16G2I][SIG-ABORT]" in out
    assert "stage=scores" in out
    assert "超整轮总预算" in out
    assert calls == ["watermark", "scores"]
    assert not any(call.startswith("execute") for call in calls)
    assert "sync" not in calls


def test_run_signal_aborts_before_execute_when_plan_overruns(h, capsys):
    calls = []
    _stub_signal_stages(h, calls)

    def plan(C, date, pairs, t0=None):
        calls.append("plan")
        h.clock.sleep(421)
        return [
            {
                "action": "SELL",
                "code": HELD_A,
                "vol": 100,
                "price": 1.0,
                "strategy_order_id": "S1",
                "reason": "g2持有到期",
            }
        ], {"buys": 0, "sells": 1}

    h._plan_signal = plan
    h._run_signal(FakeC(), "20261216")
    out = capsys.readouterr().out

    assert "stage=plan" in out
    assert calls == ["watermark", "scores", "plan"]
    assert not any(call.startswith("execute") for call in calls)
    assert "sync" not in calls


def test_fetch_bars_overdue_makes_no_market_call(h):
    fake_c = FakeC("09:58:10")
    with pytest.raises(h._SignalTimeout):
        h._fetch_bars(fake_c, [HELD_A, HELD_B, CODE])
    assert fake_c.md_calls == []


def test_fetch_bars_budget_headroom_makes_no_market_call(h):
    fake_c = FakeC()
    with pytest.raises(h._SignalTimeout) as exc:
        h._fetch_bars(fake_c, [HELD_A], t0=h.clock.time() - 411.0)
    assert exc.value.reason == "headroom"
    assert exc.value.remaining == 1
    assert fake_c.md_calls == []


def test_fetch_bars_deadline_headroom_blocks_batch_before_0958(h):
    fake_c = FakeC("09:57:50")
    with pytest.raises(h._SignalTimeout) as exc:
        h._fetch_bars(fake_c, [HELD_A, HELD_B])
    assert exc.value.stage == "fetch"
    assert exc.value.reason == "headroom"
    assert exc.value.remaining == 2
    assert fake_c.md_calls == []


def test_fetch_bars_deadline_headroom_shrinks_batch_to_worst_case_fit(h):
    # 09:57:35 → 距 09:58 剩 25s，扣 1s 余量后只容得下 2 只 × 10s 的最坏调用。
    fake_c = FakeC("09:57:35", clock=h.clock, md_delay=10.0)
    codes = ["%06d.SZ" % index for index in range(45)]
    with pytest.raises(h._SignalTimeout) as exc:
        h._fetch_bars(fake_c, codes)
    assert len(fake_c.md_calls) == 1
    assert len(fake_c.md_calls[0]["stock_code"]) == 2
    assert exc.value.processed == 2
    assert exc.value.remaining == 43


def test_signal_safe_call_count_respects_both_budget_and_deadline(h):
    fake_c = FakeC("09:50:05")
    assert h._signal_safe_call_count(fake_c, 0.0) == 41  # 420s 预算扣 1s 余量 / 10s（调用方再按 SIGNAL_BATCH 截断）
    fake_c.now = "09:57:35"
    assert h._signal_safe_call_count(fake_c, 0.0) == 2
    fake_c.now = "09:57:50"
    assert h._signal_safe_call_count(fake_c, 0.0) == 0
    fake_c.now = "09:50:05"
    assert h._signal_safe_call_count(fake_c, 411.0) == 0


def test_fetch_bars_logs_every_batch(h, capsys):
    codes = ["%06d.SZ" % index for index in range(45)]
    fake_c = FakeC(clock=h.clock)
    h._fetch_bars(fake_c, codes)
    out = capsys.readouterr().out

    batch_lines = [line for line in out.splitlines() if "[P16G2I][SIG-MD] batch=" in line]
    assert len(fake_c.md_calls) == 3
    assert len(batch_lines) == 3
    assert all("耗时=" in line and "ok=" in line and "fail=" in line for line in batch_lines)
    assert all("剩余预算=" in line for line in batch_lines)
    assert "batch=1" in batch_lines[0]
    assert "batch=3" in batch_lines[2]


def test_fetch_bars_slow_batch_aborts_remaining_codes_with_partial_detail(h, capsys):
    codes = ["%06d.SZ" % index for index in range(45)]
    fake_c = FakeC(clock=h.clock, md_delay=200.0)
    with pytest.raises(h._SignalTimeout) as exc:
        h._fetch_bars(fake_c, codes)

    assert exc.value.stage == "fetch"
    assert exc.value.reason == "slow"
    assert exc.value.processed == 20
    assert exc.value.remaining == 25
    assert exc.value.total == 45
    assert exc.value.elapsed == pytest.approx(200.0)
    assert len(fake_c.md_calls) == 1


def test_run_signal_fetch_abort_is_fail_safe_and_explicit(h, capsys):
    calls = []
    _stub_signal_stages(h, calls)
    codes = ["%06d.SZ" % index for index in range(45)]
    fake_c = FakeC(clock=h.clock, md_delay=200.0)

    def scores(C, date, t0=None):
        calls.append("scores")
        h._fetch_bars(C, codes, t0)
        return []

    h._compute_scores = scores
    h._run_signal(fake_c, "20261216")
    out = capsys.readouterr().out

    assert "[P16G2I][SIG-ABORT] stage=fetch" in out
    assert "已用 200.0s 剩余 25只未算" in out
    assert "本轮只处理了前 20/45 只（降级放弃剩余票）" in out
    assert calls == ["watermark", "scores"]
    assert not any(call.startswith("execute") for call in calls)
    assert "sync" not in calls
    assert h._g_signal_done is True
    assert h._g_signal_stage == "aborted"


def test_plan_call_guard_blocks_new_market_call_when_budget_too_low(h):
    fake_c = FakeC()
    with pytest.raises(h._SignalTimeout) as exc:
        h._g2_tier(fake_c, t0=h.clock.time() - 411.0)
    assert exc.value.stage == "plan"
    assert exc.value.reason == "headroom"
    assert fake_c.md_calls == []


def test_plan_call_guard_blocks_new_market_call_near_deadline(h):
    fake_c = FakeC("09:57:55")
    with pytest.raises(h._SignalTimeout) as exc:
        h._g2_tier(fake_c, t0=h.clock.time())
    assert exc.value.stage == "plan"
    assert exc.value.reason == "headroom"
    assert fake_c.md_calls == []


class FakeResp(object):
    def __init__(self, body):
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def close(self):
        pass


def test_sync_ledger_report_only_reports_actual_positions(h, monkeypatch, capsys):
    h.g["get_trade_detail_data"] = (
        lambda account, market, kind: [Pos(HELD_A), Pos(HELD_B)] if kind == "position" else []
    )
    posted = []

    def fake_urlopen(req, timeout=None):
        posted.append(json.loads(req.data.decode("utf-8")))
        return FakeResp(json.dumps({"ok": True, "stored": 2, "rejected": 0}))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    h._sync_ledger_report("20261216")
    out = capsys.readouterr().out

    assert posted
    body = posted[0]
    assert body["account_id"] == "67014907"
    assert body["reason"] == "ledger_sync"
    assert body["hold_dates"] == {HELD_A: "20261126", HELD_B: "20261126"}
    assert CODE not in body["hold_dates"]
    assert "[P16G2I][LEDGER-SYNC-DROP]" in out
    assert CODE in out


def test_sync_ledger_report_skips_when_position_query_fails(h, monkeypatch, capsys):
    h.g.pop("get_trade_detail_data", None)
    posted = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=None: posted.append(req),
    )
    h._sync_ledger_report("20261216")
    out = capsys.readouterr().out

    assert posted == []
    assert "[P16G2I][LEDGER-SYNC-SKIP]" in out


def test_sync_ledger_report_skips_when_position_query_returns_none(
    h, monkeypatch, capsys
):
    h.g["get_trade_detail_data"] = (
        lambda account, market, kind: None if kind == "position" else []
    )
    posted = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=None: posted.append(req),
    )
    h._sync_ledger_report("20261216")
    out = capsys.readouterr().out

    assert posted == []
    assert "[P16G2I][LEDGER-SYNC-SKIP]" in out


def test_sync_ledger_report_skips_empty_positions_with_nonempty_ledger(
    h, monkeypatch, capsys
):
    h.g["get_trade_detail_data"] = (
        lambda account, market, kind: [] if kind == "position" else []
    )
    posted = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=None: posted.append(req),
    )
    h._sync_ledger_report("20261216")
    out = capsys.readouterr().out

    assert posted == []
    assert "[P16G2I][LEDGER-SYNC-EMPTY]" in out


def test_handlebar_runs_risk_before_signal_and_preserves_peak_order(h):
    calls = []
    fake_c = FakeC("09:50:05")

    def stub(name):
        return lambda *args, **kwargs: calls.append(name)

    h._peak_load_once = stub("peak_load")
    h._check_pending_orders = stub("pending")
    h._retry_reports = stub("reports")
    h._check_risk_signals = stub("risk")
    h._peak_save_once = stub("peak_save")
    h._peak_report = stub("peak_report")
    h._write_heartbeat = stub("heartbeat")

    def run_signal(C, date):
        calls.append("signal")
        h._g_signal_done = True

    h._run_signal = run_signal
    h.handlebar(fake_c)

    first_risk = calls.index("risk")
    first_signal = calls.index("signal")
    assert first_risk < first_signal
    assert calls.index("peak_save") < calls.index("heartbeat")

    fake_c.now = "14:58:00"
    h.handlebar(fake_c)
    assert calls.index("peak_save") < calls.index("peak_report")
