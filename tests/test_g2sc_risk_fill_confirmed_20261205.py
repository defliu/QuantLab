# coding=utf-8
"""G2SC 风控成交确认 / 废单退避 / 柜台就绪探测（W30，2026-12-05）。

事故背景（12-04）：止盈卖单 passorder ret=0 后立即写 risk_sold，随后
status=57 废单（柜台 [120141] 证券交易未初始化），12 秒烧完 3 次重试后
ABANDON；risk_sold 未回收 → 当日该票再未评估，止盈机会整日丢失。

两条验收路径：
  a) ret=0 → 57 废单 → ABANDON：risk_sold 不得写入，下一轮风控可重新评估；
  b) ret=0 → FILLED：risk_sold 必须写入。
另覆盖 c) 柜台未就绪退避（next_try_ts 窗口内不重打）与 d) 柜台探测门控。
"""
import io
import types
import datetime

import pytest

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (
    ROOT
    / "projects"
    / "Project_16_LightGBM股票大师"
    / "strategy"
    / "strategy_p16_g2_selfcontained_src.py"
)

CODE = "000863.SZ"


class FakeTime(object):
    """可推进的假时钟：strftime 跟随 _t 变化（W34 窗口夹取用例需要真实时间串）。

    起点固定为 2026-12-05 09:33:53（12-04 事故同一时刻），_t 为相对起点的秒数。
    """

    def __init__(self):
        self._t = 1000000.0
        self.base = datetime.datetime(2026, 12, 5, 9, 33, 53)
        self.slept = []

    def sleep(self, s):
        self.slept.append(s)
        self._t += s

    def time(self):
        return self._t

    def strftime(self, fmt, tt=None):
        """支持 time.strftime(fmt) 与 time.strftime(fmt, struct_time) 两种调用。"""
        if tt is not None:
            return datetime.datetime(*tt[:6]).strftime(fmt)
        now = self.base + datetime.timedelta(seconds=self._t - 1000000.0)
        return now.strftime(fmt)

    def localtime(self, ts=None):
        """_hms() 走 time.localtime；缺这个方法会回退到当前时刻，日志里的 next= 就全是基准时间。"""
        ts = self._t if ts is None else float(ts)
        now = self.base + datetime.timedelta(seconds=ts - 1000000.0)
        return now.timetuple()


class Order(object):
    """QMT 委托对象桩（字段与 _lookup_order 过滤条件对齐）。"""

    def __init__(self, status=57, deal=0, oid="1001", msg="", code=CODE, vol=9000):
        self.m_nOrderID = oid
        self.m_strOrderID = oid
        self.m_nOrderStatus = status
        self.m_nDealVolume = deal
        self.m_nOrderVolume = vol
        self.m_strInstrumentID = code
        self.m_strOptName = "卖出"
        self.m_strInsertTime = "2026-12-05 09:33:53"
        self.m_strUserOrderId = ""
        self.m_strRemark = "P16G2I桥"
        self.m_strSysid = "SYS1"
        if msg:
            self.m_strStatusMsg = msg


class Position(object):
    def __init__(self, code=CODE, vol=9000, can_use=9000, cost=3.30):
        self.m_strInstrumentID = code
        self.m_nVolume = vol
        self.m_nCanUseVolume = can_use
        self.m_dOpenPrice = cost


class Account(object):
    """QMT 资金账户桩：W34 起探测要求资金字段可解析且 >0。"""

    def __init__(self, balance=100000.0, available=50000.0):
        self.m_dBalance = balance
        self.m_dAvailable = available


class Ctx(object):
    def __init__(self):
        self.orders = []
        self.positions = [Position()]
        self.account_rows = [Account()]
        self.passed = []
        self.ticks = {CODE: {"lastPrice": 3.80, "high": 3.80}}

    def get_trade_detail_data(self, acct, mkt, tp):
        if tp == "position":
            return self.positions
        if tp == "order":
            return self.orders
        if tp == "account":
            return self.account_rows
        return []

    def get_full_tick(self, codes):
        return dict((c, self.ticks.get(c, {})) for c in codes)

    def set_account(self, acct):
        pass


def load():
    with io.open(str(SRC), "r", encoding="utf-8") as f:
        src = f.read()
    mod = types.ModuleType("g2sc_risk_under_test")
    mod.__file__ = str(SRC)
    exec(compile(src, str(SRC), "exec"), mod.__dict__)
    mod.g = mod.__dict__
    mod.g["time"] = FakeTime()
    return mod


@pytest.fixture()
def h(tmp_path):
    m = load()
    m.g["BRIDGE_DIR"] = str(tmp_path)
    m.g["CMD_DIR"] = str(tmp_path / "cmd")
    m.g["STATE_DIR"] = str(tmp_path / "state")
    m.g["SIGNAL_ENABLED"] = False
    m._g_pending.clear()
    m._g_positions.clear()
    m._g_risk_sold.clear()
    m._g_risk_attempts.clear()
    m._g_whitelist = {CODE}
    m._g_today_risk_count = 0
    m._g_today_fill_count = 0
    m._g_day_fill_count = 0
    m._g_today_abandon_count = 0
    m._g_counter_ready = True
    m._g_counter_probe_ts = 0.0
    m._g_peak_posted_date = ""
    m.written = []
    m._add_or_update_fill = lambda date, rec: m.written.append(rec)
    m._post_fills = lambda fills: "test: hub disabled"
    m._sync_ledger_report = lambda *a, **k: None
    return m


def _fake_passorder(m, ret=0):
    calls = []
    def _p(C, action, code, vol, price, prtype=None):
        calls.append((action, code, vol, price))
        return ret
    m._do_passorder = _p
    return calls


def test_rejected_abandon_then_reevaluate(h):
    """a) ret=0 → 57 废单 → ABANDON：risk_sold 不写，下一轮风控能重新下单。"""
    C = Ctx()
    calls = _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", Order(status=57, deal=0))
    # W34：本用例验证「重试耗尽判死」这条老路径，必须先让现象判据不成立
    # （当日已有成交 → 柜台整体是可交易的，废单属本单参数问题）。
    h._g_day_fill_count = 1

    h._check_risk_signals(C, "20261205")
    assert len(calls) == 1, "首次止盈应触发一次卖出"
    assert len(h._g_pending) == 1
    sid = list(h._g_pending.keys())[0]
    assert h._g_pending[sid].get("is_risk") is True
    assert h._g_pending[sid]["window_end"] == "14:57", "风控单窗口终点必须是 14:57"
    assert CODE not in h._g_risk_sold, "受理成功不得写 risk_sold"

    # 同轮再评估：已有活跃风控 pending，不得重复下单
    h._check_risk_signals(C, "20261205")
    assert len(calls) == 1, "pending 未终态前不得同票重复下单"

    # 驱动 57 废单重试到 ABANDON（MAX_RETRY=3，首次调用 + 3 次重试后判死）
    for _ in range(4):
        h._check_pending_orders(C, "20261205")

    assert sid not in h._g_pending, "ABANDON 后 pending 应清空"
    assert CODE not in h._g_risk_sold, "全废单/ABANDON 不得写 risk_sold"
    assert any(r.get("status") == "ABANDONED" for r in h.written)

    # 下一轮风控重新评估：再次触发卖出
    n_before = len(calls)
    h._check_risk_signals(C, "20261205")
    assert len(calls) == n_before + 1, "ABANDON 后下一轮风控必须能重新评估并下单"
    assert len(h._g_pending) == 1


def test_filled_writes_risk_sold(h):
    """b) ret=0 → FILLED：risk_sold 必须写入。"""
    C = Ctx()
    _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", Order(status=56, deal=9000))

    h._check_risk_signals(C, "20261205")
    assert len(h._g_pending) == 1
    assert CODE not in h._g_risk_sold

    h._check_pending_orders(C, "20261205")
    assert CODE in h._g_risk_sold, "实际成交后必须写 risk_sold"
    assert not h._g_pending
    assert any(r.get("status") == "FILLED" for r in h.written)


def test_signal_order_window_end_is_0958(h):
    """b2) 信号单窗口终点必须是 SIGNAL_DEADLINE_HM=09:58（不能吃风控的 14:57）。"""
    C = Ctx()
    _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("2001", Order(status=55, deal=0, oid="2001"))
    h._execute_order(C, {"action": "SELL", "code": CODE, "vol": 1000,
                         "price": 3.80, "strategy_order_id": "V13-1"}, "20261205")
    assert h._g_pending["V13-1"]["window_end"] == "09:58"


def test_rejected_counter_backoff_not_abandon(h):
    """c) 柜台未就绪（120141）：退避等待，不占 MAX_RETRY、不 ABANDON。"""
    C = Ctx()
    calls = _fake_passorder(h, ret=0)
    msg = "[COUNTER] [120141][证券交易未初始化][init_date=20261203,curr_date=20261205]"
    h._lookup_order = lambda *a, **k: ("1001", Order(status=57, deal=0, msg=msg))
    h._g_pending["s1"] = {
        "code": CODE, "bridge_code": CODE, "action": "SELL",
        "vol": 9000, "cur_vol": 9000, "filled_so_far": 0,
        "price": 3.80, "trigger_price": 3.80, "cost_price": 3.30,
        "last_price": 3.80, "retry": 0, "order_id": "1001",
        "order_ids": ["1001"], "sysid": "SYS1", "status": "PENDING",
        "is_risk": True, "next_try_ts": 0, "risk_reason": "SELL_TAKE_PROFIT",
    }
    now = h.time.time()
    h._handle_rejected_retry(C, "20261205", "s1", h._g_pending["s1"], now, 0)

    info = h._g_pending["s1"]
    assert info["retry"] == 0, "柜台未就绪不得消耗快速重试次数"
    assert info["next_try_ts"] == now + 60, "首次退避应为 60s"
    assert h._g_counter_ready is False, "120141 应置柜台未就绪"
    assert len(calls) == 0, "退避判定后本轮不得重报"

    # 退避窗口内再次轮询：直接跳过，不再触碰柜台
    h._check_pending_orders(C, "20261205")
    assert len(calls) == 0
    assert "s1" in h._g_pending


def test_counter_probe_gate(h):
    """d) 柜台未就绪时风控延后；account 探测通过后恢复评估。"""
    C = Ctx()
    calls = _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", Order(status=57, deal=0))
    h._g_counter_ready = False
    h._g_counter_probe_ts = 0.0
    C.account_rows = []

    h._check_risk_signals(C, "20261205")
    assert len(calls) == 0, "柜台未就绪且探测失败时不得评估下单"

    # W34：有 account 行但资金字段全 0（柜台尚未初始化）→ 仍视为未就绪
    C.account_rows = [Account(balance=0.0, available=0.0)]
    h._g_counter_probe_ts = 0.0
    h._check_risk_signals(C, "20261205")
    assert h._g_counter_ready is False, "资金字段无有效数值时不得判就绪"
    assert len(calls) == 0

    # 探测节流窗口内不重复探测
    h._g_counter_probe_ts = h.time.time()
    h._check_risk_signals(C, "20261205")
    assert len(calls) == 0

    # 探测通过 → 恢复评估并触发卖出
    H = 10 ** 9
    h._g_counter_probe_ts = h.time.time() - H
    C.account_rows = [Account()]
    h._check_risk_signals(C, "20261205")
    assert h._g_counter_ready is True
    assert len(calls) == 1


class FakeResp(object):
    def __init__(self, body):
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def close(self):
        pass


def _patch_urlopen(h, handler):
    """替换 urllib.request.urlopen（源码在函数内 import，故 patch 库函数而非模块名）。"""
    import urllib.request
    h._orig_urlopen = urllib.request.urlopen
    urllib.request.urlopen = handler
    return h._orig_urlopen


def test_peak_fetch_parses_object_and_falls_back_to_prev_day(h):
    """e) GET 的 peaks 是 {peak, asof} 对象；当日 no_data 时回退上一交易日。"""
    import json
    seen = []

    def _urlopen(url, timeout=None):
        seen.append(url)
        if "date=20261205" in url:
            return FakeResp(json.dumps({"ok": False, "reason": "no_data"}))
        return FakeResp(json.dumps({
            "ok": True, "date": "20261204",
            "peaks": {CODE: {"peak": 3.86, "asof": h.datetime.now().strftime("%Y%m%d %H:%M:%S")}},
        }))

    _patch_urlopen(h, _urlopen)
    try:
        h._g_trade_dates = ["20261203", "20261204", "20261205"]
        got = h._peak_fetch("20261205")
    finally:
        import urllib.request
        urllib.request.urlopen = h._orig_urlopen

    assert got == {CODE: 3.86}, "必须吃 {peak, asof} 对象格式"
    assert any("date=20261204" in u for u in seen), "当日无数据必须回退上一交易日"
    assert all("account_id=67014907" in u for u in seen), "GET 必须带 account_id"


def test_peak_post_failure_keeps_original_date_for_t1(h):
    """f) 上报失败不置成功标志；T+1 重试仍用原交易日 date 上报（hub 按日分文件）。"""
    import json
    posted = []
    fail = {"on": True}

    def _urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        if fail["on"]:
            raise IOError("connection refused")
        posted.append(body)
        return FakeResp(json.dumps({"ok": True, "stored": len(body["peaks"]), "rejected": 0}))

    _patch_urlopen(h, _urlopen)
    try:
        h._g_positions[CODE] = {"code": CODE, "cost": 3.30, "peak": 3.86, "vol": 9000}
        h._peak_report("20261205")
        assert h._g_peak_posted_date == "", "失败不得置成功标志"
        assert "20261205" in h._g_peak_pending, "失败必须入 pending 等补报"
        assert h._g_peak_fail_noted == {"20261205"}, "失败告警同日只记一次"
        h._peak_report("20261205")
        assert len(h._g_peak_fail_noted) == 1, "同日重复失败不得再刷告警"

        fail["on"] = False
        h._peak_report("20261206")
    finally:
        import urllib.request
        urllib.request.urlopen = h._orig_urlopen

    assert any(p["date"] == "20261205" for p in posted), "T+1 必须按原交易日补报"
    assert "20261205" not in h._g_peak_pending, "补报成功后应清除 pending"
    assert h._g_peak_posted_date == "20261206"


# ============================================================
# W34：废单退避改「纯现象判据」（status57 + deal0 + 当日零成交）
# ============================================================
def _pending_info(h, **kw):
    info = {
        "code": CODE, "bridge_code": CODE, "action": "SELL",
        "vol": 9000, "cur_vol": 9000, "filled_so_far": 0,
        "price": 3.80, "trigger_price": 3.80, "cost_price": 3.30,
        "last_price": 3.80, "retry": 0, "order_id": "1001",
        "order_ids": ["1001"], "sysid": "SYS1", "status": "PENDING",
        "is_risk": True, "next_try_ts": 0, "risk_reason": "SELL_TAKE_PROFIT",
        "window_end": "09:58",
    }
    info.update(kw)
    return info


def _sentinel_order(status=57, deal=0, code=CODE, vol=9000):
    """12-04 真机形态：m_nErrorID=2147483647（正数哨兵），无任何 -61/120141 文本。"""
    o = Order(status=status, deal=deal, code=code, vol=vol)
    o.m_nErrorID = 2147483647
    return o


def _drive_backoff(h, C, sid, date="20261205", max_ticks=40):
    """驱动 pending 状态机自然走完退避循环（不手工调 _handle_rejected_retry）。

    每 tick 把时钟推进到 repost_at：重报后 next_try_ts=0，排期只认 repost_at，
    这样既能覆盖「到期必重报」，也能覆盖「重报后不会每 tick 重复重报」。
    返回 (每档实际退避秒数, 结束原因)。
    """
    delays = []
    last_ra = float(h._g_pending[sid].get("repost_at", 0) or 0)
    for _ in range(max_ticks):
        now = h.time.time()
        h._check_pending_orders(C, date)
        if sid not in h._g_pending:
            return delays, "cleared"
        ra = float(h._g_pending[sid].get("repost_at", 0) or 0)
        if ra > now:
            if ra > last_ra:
                delays.append(int(ra - now))
                last_ra = ra
            h.time._t = ra
        else:
            h.time._t = now + 1
    return delays, "timeout"


def test_phenomenon_backoff_with_sentinel_errorid(h, capsys):
    """E-1) 12-04 真实形态：正数哨兵 + 57 + deal0 + 当日零成交 → 退避，不 ABANDON。"""
    C = Ctx()
    _fake_passorder(h, ret=0)
    o = _sentinel_order()
    h._lookup_order = lambda *a, **k: ("1001", o)
    info = _pending_info(h)
    h._g_pending["s1"] = info
    now = h.time.time()
    h._handle_rejected_retry(C, "20261205", "s1", info, now, 0)
    out = capsys.readouterr().out

    assert "s1" in h._g_pending, "退避期 pending 必须保留"
    assert info["retry"] == 0, "退避不得消耗 MAX_RETRY"
    assert info["backoff_n"] == 1
    assert info["next_try_ts"] == now + 60
    assert "[P16G2I][COUNTER-WAIT]" in out
    assert "[P16G2I][ABANDON]" not in out
    assert not any(r.get("status") == "ABANDONED" for r in h.written)


def test_phenomenon_not_applied_when_day_has_fill(h, capsys):
    """E-2) 当日已有成交 → 现象判据不成立，走原 MAX_RETRY 重报路径（防无限放行）。"""
    C = Ctx()
    calls = _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", _sentinel_order())
    h._g_day_fill_count = 1
    info = _pending_info(h)
    h._g_pending["s1"] = info
    h._handle_rejected_retry(C, "20261205", "s1", info, h.time.time(), 0)
    out = capsys.readouterr().out

    assert "backoff_n" not in info, "当日有成交时不得进现象退避"
    assert info["retry"] == 1, "必须走原快速重试（重报剩余量）"
    assert len(calls) == 1
    assert "[COUNTER-WAIT]" not in out


def test_backoff_loops_at_300s_beyond_three_tries(h, capsys):
    """E-3) 退避序列用完后恒定 300s，一直试到窗口结束才停，全程不 ABANDON。

    起点 09:33:53、窗口 09:58：60/120/180/300/300/300 之后剩余 187s 被夹到 09:58:00，
    下一轮到点即打 COUNTER-WAIT-END，累计 try=7（远超 MAX_RETRY=3）。
    """
    C = Ctx()
    calls = _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", _sentinel_order())
    info = _pending_info(h)
    h._g_pending["s1"] = info

    delays, why = _drive_backoff(h, C, "s1")
    out = capsys.readouterr().out
    assert why == "cleared", "窗口结束应自然收尾"
    assert delays[:6] == [60, 120, 180, 300, 300, 300], delays
    assert all(d == 300 for d in delays[3:6]), "第 4 次起恒定 300s"
    assert delays[-1] <= 300, "最后一档必须夹到窗口终点"
    assert info["backoff_n"] >= 6, "退避次数必须远超 MAX_RETRY=3"
    assert info["retry"] == 0, "退避重报不得占用 MAX_RETRY"
    assert info["try_n"] >= 6, "累计尝试次数必须远超 MAX_RETRY=3"
    assert len(calls) >= 6, "每档退避到期都要真正重报"
    assert "s1" not in h._g_pending, "窗口结束必须收尾"
    assert "[P16G2I][COUNTER-WAIT-END]" in out
    assert "try=%d" % info["try_n"] in out
    assert "[ABANDON]" not in out
    assert not any(r.get("status") == "ABANDONED" for r in h.written)
    assert out.count("[P16G2I][COUNTER-WAIT]") == len(delays)


def test_backoff_clamped_to_window_end(h, capsys):
    """E-8) 退避不得越过窗口终点：14:56 起 300s 必须夹到 14:57，而非 15:01。

    否则 next_try_ts 落在收盘后，handlebar 15:00 后不再触发，
    COUNTER-WAIT-END 永远打不出来，pending 被次日 NEW-DAY 静默清掉。
    """
    C = Ctx()
    _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", _sentinel_order())
    h.time._t = 1000000.0 + (14 * 3600 + 50 * 60) - (9 * 3600 + 33 * 60 + 53)
    info = _pending_info(h, window_end="14:57")
    h._g_pending["s1"] = info

    delays, why = _drive_backoff(h, C, "s1")
    out = capsys.readouterr().out
    assert why == "cleared"
    assert delays[:3] == [60, 120, 180], delays
    # 第 4 档 300s 会落到 15:01 → 必须夹到 14:57:00（此刻 14:56:00，剩 60s）
    assert info["backoff_n"] == 4
    assert 57 <= delays[3] <= 60, delays
    assert h.time.strftime("%H:%M:%S") == "14:57:00", "末档必须精确夹到窗口终点"
    assert "s1" not in h._g_pending
    assert "[P16G2I][COUNTER-WAIT-END]" in out
    assert "window_end=14:57" in out


def test_backoff_never_exceeds_window_even_with_300s_step(h, capsys):
    """E-9) 窗口只剩 57s 时 300s 档必须夹到终点，保证终态日志一定打得出。"""
    C = Ctx()
    calls = _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", _sentinel_order())
    h.time._t = 1000000.0 + (14 * 3600 + 56 * 60 + 3) - (9 * 3600 + 33 * 60 + 53)
    # 已累计 4 次尝试（首单 1 + 重报 3）、已排 3 档退避
    info = _pending_info(h, window_end="14:57", backoff_n=3, try_n=4)
    h._g_pending["s1"] = info

    delays, why = _drive_backoff(h, C, "s1")
    out = capsys.readouterr().out
    assert why == "cleared"
    assert info["backoff_n"] == 4
    assert delays == [57], "300s 档必须夹到 14:57:00（剩 57s）"
    assert len(calls) == 0, "窗口只剩 57s 时只排期，不在本 tick 立即重报"
    assert "s1" not in h._g_pending
    assert "[P16G2I][COUNTER-WAIT-END]" in out
    assert "try=4" in out


def test_window_end_stops_with_terminal_record(h, capsys):
    """E-4) 窗口结束后停止，终态日志含累计尝试次数，写 REJECTED 而非 ABANDONED。"""
    C = Ctx()
    _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", _sentinel_order())
    info = _pending_info(h, backoff_n=6)
    h._g_pending["s1"] = info
    h.time.strftime = lambda fmt: "2026-12-05 14:58:00"

    h._handle_rejected_retry(C, "20261205", "s1", info, h.time.time(), 0)
    out = capsys.readouterr().out

    assert "[P16G2I][COUNTER-WAIT-END]" in out
    assert "try=7" in out, "终态日志必须带累计尝试次数"
    assert "window_end=09:58" in out
    assert "s1" not in h._g_pending
    recs = [r for r in h.written if r.get("strategy_order_id") == "s1"]
    assert recs and recs[-1]["status"] == "REJECTED", recs
    assert "counter_not_ready_until_window_end" in recs[-1]["reason"]
    assert not any(r.get("status") == "ABANDONED" for r in h.written)


def test_backoff_keeps_risk_sold_clear(h):
    """E-5) 退避重试期间 risk_sold 不得写入，窗口内仍可继续尝试。"""
    C = Ctx()
    calls = _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", _sentinel_order())
    h._g_positions[CODE] = {"code": CODE, "cost": 3.30, "peak": 3.80,
                            "vol": 9000, "can_use": 9000}
    h._check_risk_signals(C, "20261205")
    sid = list(h._g_pending.keys())[0]
    assert len(calls) == 1

    delays, why = _drive_backoff(h, C, sid, max_ticks=6)
    assert why == "timeout", "只驱动 6 tick，此时应仍在退避中"
    assert delays[:3] == [60, 120, 180], delays
    assert len(calls) >= 4, "退避到期必须真正重报，不能被 pending 栅栏挡死"
    assert CODE not in h._g_risk_sold, "退避期间不得写 risk_sold"
    assert sid in h._g_pending
    info = h._g_pending[sid]
    assert info["retry"] == 0, "退避重报不占用 MAX_RETRY"
    assert info["filled_so_far"] == 0

    n_before = len(calls)
    h._check_risk_signals(C, "20261205")
    assert len(calls) == n_before, "pending 栅栏仍在，不得同票重复下单"


def test_counter_recovered_first_try_fills(h, capsys):
    """E-6) 柜台恢复后第一次尝试即成交，_g_day_fill_count 正确 +1。"""
    C = Ctx()
    _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", _sentinel_order())
    info = _pending_info(h)
    h._g_pending["s1"] = info
    for _ in range(2):
        h._handle_rejected_retry(C, "20261205", "s1", info, h.time.time(), 0)
        h.time._t = info["next_try_ts"] + 1
    assert h._g_day_fill_count == 0

    h._lookup_order = lambda *a, **k: ("1001", Order(status=56, deal=9000))
    h._check_pending_orders(C, "20261205")

    assert "s1" not in h._g_pending
    assert h._g_day_fill_count == 1, "成交确认后当日成交计数必须 +1"
    assert CODE in h._g_risk_sold, "实际成交后必须写 risk_sold"
    assert any(r.get("status") == "FILLED" for r in h.written)


def test_phenomenon_without_any_error_text(h, capsys):
    """E-7) 核心断言：订单对象无任何 -61/120141 字样时判据依然生效。"""
    C = Ctx()
    _fake_passorder(h, ret=0)
    o = Order(status=57, deal=0)   # 不设 msg，也不设任何 ErrorID 字段
    assert h._order_error_text(o) == ""
    assert h._is_counter_down_order(o) is False, "文本判据必须落空（这正是 12-04 真机情况）"
    assert h._is_counter_not_ready_phenomenon(_pending_info(h), o) is True

    h._lookup_order = lambda *a, **k: ("1001", o)
    info = _pending_info(h)
    h._g_pending["s1"] = info
    h._handle_rejected_retry(C, "20261205", "s1", info, h.time.time(), 0)
    out = capsys.readouterr().out

    assert info["backoff_n"] == 1
    assert "[P16G2I][COUNTER-WAIT]" in out
    assert "[P16G2I][ABANDON]" not in out


def test_lookup_order_prefers_active_over_stale_dead(h):
    """E-10) 重报后旧 57 死单与新活跃单并存时，必须匹配到新单（活跃态优先）。

    退避重报的 remark/量与原单一致，仅靠「插入时间倒序」会盯死旧废单：
    认不出新单成交（超卖风险），且每 tick 重复重报。
    """
    C = Ctx()
    dead = _sentinel_order(status=57, deal=0, vol=9000)
    dead.m_nOrderID = dead.m_strOrderID = "1001"
    dead.m_strInsertTime = "2026-12-05 09:33:53"
    live = Order(status=56, deal=9000, oid="1002")
    live.m_strInsertTime = "2026-12-05 09:34:53"

    for orders in ([dead, live], [live, dead]):
        h.g["get_trade_detail_data"] = (
            lambda acct, mkt, tp, _o=orders: _o if tp == "order" else [])
        oid, matched = h._lookup_order(C, CODE, 9000, "SELL", sid="s1", active_only=False)
        assert matched is live, "必须优先匹配活跃/已成交单，而不是旧废单"
        assert oid == "1002"
    h.g.pop("get_trade_detail_data", None)


def test_repost_not_repeated_within_same_backoff_slot(h, capsys):
    """E-11) 重报后未到下一档 repost_at 前，不得每 tick 重复重报（防刷单）。"""
    C = Ctx()
    calls = _fake_passorder(h, ret=0)
    h._lookup_order = lambda *a, **k: ("1001", _sentinel_order())
    info = _pending_info(h)
    h._g_pending["s1"] = info

    t0 = h.time.time()
    h._check_pending_orders(C, "20261205")
    assert len(calls) == 0, "首轮只排期不重报"
    assert info["repost_at"] == t0 + 60, "排期以本轮 tick 起点计时"

    h.time._t = info["repost_at"]          # 到点 → 重报一次
    h._check_pending_orders(C, "20261205")
    assert len(calls) == 1
    assert info["try_n"] == 2

    # 重报后的下一个 tick（未到新 repost_at）不得再重报
    for _ in range(5):
        h.time._t += 1
        h._check_pending_orders(C, "20261205")
    assert len(calls) == 1, "同一档退避内不得重复重报"
    assert info["retry"] == 0
