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
    def __init__(self):
        self._t = 1000000.0
        self.slept = []

    def sleep(self, s):
        self.slept.append(s)
        self._t += s

    def time(self):
        return self._t

    def strftime(self, fmt):
        return "2026-12-05 09:33:53"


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


class Ctx(object):
    def __init__(self):
        self.orders = []
        self.positions = [Position()]
        self.account_rows = [object()]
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

    h._check_risk_signals(C, "20261205")
    assert len(calls) == 1, "首次止盈应触发一次卖出"
    assert len(h._g_pending) == 1
    sid = list(h._g_pending.keys())[0]
    assert h._g_pending[sid].get("is_risk") is True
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

    # 探测节流窗口内不重复探测
    h._g_counter_probe_ts = h.time.time()
    h._check_risk_signals(C, "20261205")
    assert len(calls) == 0

    # 探测通过 → 恢复评估并触发卖出
    H = 10 ** 9
    h._g_counter_probe_ts = h.time.time() - H
    C.account_rows = [object()]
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
