# coding: utf-8
"""strategy_capital.py 浮盈 FAIL-LOUD 标记回归（2026-11-15, T-20261115-004 P1）。

诚哥拍板「预算口径选 A：V1.3 资金池维持现状」→ 本改动**只加标记、不改数值**。
测试硬约束：
  * capital 公式与 float_pnl 数值必须与改动前完全一致（选 A 的红线）
  * 分支矩阵：无持仓 / connect 失败 / 持仓为空 / 取价失败兜底 / 主异常 / 成功，全部真跑
  * 「成功分支从未执行过」必须真跑一遍（AGENTS 硬规则）
  * 调 main() 的测试把全部模块级路径常量指到临时目录，跑完用生产目录前后快照复核零副作用
  * 外部服务（xtquant / QMT）用桩模块注入，绝不真连
  * 新增字段向后兼容：push_strategy_metrics_card / nightly_check 读的老字段不受影响
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

P16 = r"D:\QuantLab\projects\Project_16_LightGBM股票大师"
SCRIPT = os.path.join(P16, "strategy_capital.py")

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _load_module():
    """用桩 qmt_config 加载模块，避免依赖真实 QMT 路径/凭据。"""
    stub = types.ModuleType("qmt_config")
    stub.ACCOUNT_ID = "67014907"
    stub.START_CAPITAL = 100000
    stub.SIGNAL_FILE = os.path.join(P16, "data", "qmt_signal.json")
    stub.XTPACK = os.path.join(P16, "vendor", "xtpack")
    stub.USERDATA = os.path.join(P16, "userdata_mini")
    stub.COMM_MIN = 5.0
    stub.COMM_RATE = 0.00025
    stub.TRANS_RATE = 0.00001
    stub.STAMP_RATE = 0.0005
    stub.RESERVE_CASH_PCT = 0.02
    with mock.patch.dict(sys.modules, {"qmt_config": stub}):
        spec = importlib.util.spec_from_file_location("sc_under_test", SCRIPT)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    return m


class _FakePosition:
    def __init__(self, code, vol, market_value=0.0, open_price=0.0):
        self.stock_code = code
        self.volume = vol
        self.market_value = market_value
        self.open_price = open_price


class _FakeTrader:
    def __init__(self, connect_rc=0, positions=None, raise_on=None):
        self._rc = connect_rc
        self._positions = positions or []
        self._raise = raise_on
        self.stopped = False

    def start(self):
        if self._raise == "start":
            raise RuntimeError("boom-start")

    def connect(self):
        if self._raise == "connect":
            raise RuntimeError("boom-connect")
        return self._rc

    def subscribe(self, account):
        pass

    def stop(self):
        self.stopped = True


def _xtquant_stub(trader, ticks=None, tick_exc=None):
    """注入 xtquant / xtquant.xttrader / xtquant.xttype / xtquant.xtdata 桩。"""
    xt = types.ModuleType("xtquant")
    xtt = types.ModuleType("xtquant.xttrader")
    xtd = types.ModuleType("xtquant.xtdata")
    xty = types.ModuleType("xtquant.xttype")

    xtt.XtQuantTrader = lambda path, sid: trader
    xty.StockAccount = lambda acct: types.SimpleNamespace(account_id=acct)
    if tick_exc:
        def _sub(*a, **k):
            raise tick_exc
        xtd.subscribe_quote = _sub
    else:
        xtd.subscribe_quote = lambda *a, **k: None
    xtd.get_full_tick = lambda codes: ticks or {}
    xt.xttrader = xtt
    xt.xttype = xty
    xt.xtdata = xtd
    return {"xtquant": xt, "xtquant.xttrader": xtt, "xtquant.xttype": xty,
            "xtquant.xtdata": xtd}


class TestFloatPnlStatus(unittest.TestCase):
    def setUp(self):
        self.m = _load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.capfile = os.path.join(self.tmp.name, "strategy_capital.json")

    def tearDown(self):
        self.tmp.cleanup()

    # ---------- 分支矩阵：calc_position_float ----------
    def test_no_positions_is_available_true(self):
        """无策略持仓：浮盈 0 是真实值，不是降级。"""
        with mock.patch.object(self.m, "_fifo_positions_from_log", return_value={}):
            v = self.m.calc_position_float()
        self.assertEqual(v, 0.0)
        self.assertTrue(self.m.FLOAT_PNL_STATUS["available"])
        self.assertIn("无策略持仓", self.m.FLOAT_PNL_STATUS["reason"])

    def test_connect_fail_marks_unavailable(self):
        t = _FakeTrader(connect_rc=-1)
        with mock.patch.object(self.m, "_fifo_positions_from_log", return_value={"000001.SZ": (100, 10.0)}), \
             mock.patch.dict(sys.modules, _xtquant_stub(t)):
            v = self.m.calc_position_float()
        self.assertEqual(v, 0.0)
        self.assertFalse(self.m.FLOAT_PNL_STATUS["available"])
        self.assertIn("connect", self.m.FLOAT_PNL_STATUS["reason"])

    def test_empty_positions_marks_unavailable(self):
        t = _FakeTrader(connect_rc=0, positions=[])
        with mock.patch.object(self.m, "_fifo_positions_from_log", return_value={"000001.SZ": (100, 10.0)}), \
             mock.patch.object(self.m, "_query_positions_with_retry", return_value=[]), \
             mock.patch.dict(sys.modules, _xtquant_stub(t)):
            v = self.m.calc_position_float()
        self.assertEqual(v, 0.0)
        self.assertFalse(self.m.FLOAT_PNL_STATUS["available"])
        self.assertIn("持仓仍为空", self.m.FLOAT_PNL_STATUS["reason"])

    def test_exception_marks_unavailable(self):
        t = _FakeTrader(raise_on="start")
        with mock.patch.object(self.m, "_fifo_positions_from_log", return_value={"000001.SZ": (100, 10.0)}), \
             mock.patch.dict(sys.modules, _xtquant_stub(t)):
            v = self.m.calc_position_float()
        self.assertEqual(v, 0.0)
        self.assertFalse(self.m.FLOAT_PNL_STATUS["available"])
        self.assertIn("异常", self.m.FLOAT_PNL_STATUS["reason"])

    def test_tick_failure_falls_back_to_market_value(self):
        """取价失败不算完全降级：market_value 可用时仍算出真实浮盈。"""
        pos = [_FakePosition("000001.SZ", 100, market_value=1200.0, open_price=10.0)]
        t = _FakeTrader(connect_rc=0, positions=pos)
        buf = io.StringIO()
        with mock.patch.object(self.m, "_fifo_positions_from_log", return_value={"000001.SZ": (100, 10.0)}), \
             mock.patch.object(self.m, "_query_positions_with_retry", return_value=pos), \
             mock.patch.dict(sys.modules, _xtquant_stub(t, tick_exc=RuntimeError("tick-down"))), \
             contextlib.redirect_stdout(buf):
            v = self.m.calc_position_float()
        self.assertAlmostEqual(v, 200.0, places=2)   # 1200 - 10*100
        self.assertTrue(self.m.FLOAT_PNL_STATUS["available"])
        self.assertIn("实时行情取价失败", buf.getvalue(), "取价失败必须 FAIL-LOUD 可见")

    def test_success_branch_really_runs(self):
        """AGENTS 硬规则：成功分支必须真跑一遍。"""
        pos = [_FakePosition("000001.SZ", 100, market_value=1200.0, open_price=10.0)]
        t = _FakeTrader(connect_rc=0, positions=pos)
        with mock.patch.object(self.m, "_fifo_positions_from_log", return_value={"000001.SZ": (100, 10.0)}), \
             mock.patch.object(self.m, "_query_positions_with_retry", return_value=pos), \
             mock.patch.dict(sys.modules, _xtquant_stub(t, ticks={"000001.SZ": {"lastPrice": 12.0}})):
            v = self.m.calc_position_float()
        self.assertAlmostEqual(v, 200.0, places=2)
        self.assertTrue(t.stopped, "成功路径必须调用 trader.stop()")
        self.assertTrue(self.m.FLOAT_PNL_STATUS["available"])
        self.assertIn("真实值", self.m.FLOAT_PNL_STATUS["reason"])

    # ---------- main()：数值零改动 + 新字段 + FAIL-LOUD ----------
    def _run_main(self, realized, float_val, status):
        m = self.m
        with mock.patch.object(m, "CAP_FILE", self.capfile), \
             mock.patch.object(m, "calc_realized", return_value=realized), \
             mock.patch.object(m, "calc_position_float", return_value=float_val), \
             mock.patch.object(m, "FLOAT_PNL_STATUS",
                               {"available": status[0], "reason": status[1]}):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                m.main()
        with open(self.capfile, encoding="utf-8") as fh:
            return json.load(fh), buf.getvalue()

    def test_main_capital_formula_unchanged(self):
        """选 A 红线：capital = 100000 + realized + float_pnl，与改动前逐位一致。"""
        d, _ = self._run_main(-17096.03, 0.0, (False, "QMT 连不上"))
        self.assertEqual(d["capital"], 82903.97)
        self.assertEqual(d["realized"], -17096.03)
        self.assertEqual(d["float_pnl"], 0.0)
        self.assertEqual(d["start"], 100000)
        self.assertEqual(d["account_id"], "67014907")

    def test_main_writes_status_fields(self):
        d, out = self._run_main(-1000.0, 0.0, (False, "QMT 连不上"))
        self.assertIs(d["float_pnl_status"], False)
        self.assertIn("QMT", d["float_pnl_reason"])
        self.assertIn("[FAIL-LOUD][float_pnl]", out)
        self.assertIn("不含浮动盈亏", out)

    def test_main_available_no_failloud(self):
        d, out = self._run_main(-1000.0, 500.0, (True, "ok"))
        self.assertIs(d["float_pnl_status"], True)
        self.assertNotIn("[FAIL-LOUD][float_pnl]", out)
        self.assertEqual(d["capital"], 99500.0)   # 100000 - 1000 + 500

    def test_legacy_fields_preserved(self):
        """下游兼容：老字段一个不少、类型不变。"""
        d, _ = self._run_main(-17096.03, 0.0, (False, "x"))
        for k in ("account_id", "start", "realized", "float_pnl", "capital", "updated_at"):
            self.assertIn(k, d)
        self.assertIsInstance(d["capital"], float)

    def test_main_zero_side_effects_on_production(self):
        """AGENTS：跑完用生产目录前后快照复核零副作用。"""
        real = os.path.join(P16, "data", "strategy_capital.json")
        before = None
        if os.path.isfile(real):
            with open(real, "rb") as fh:
                before = (os.stat(real).st_size, os.stat(real).st_mtime_ns, fh.read())
        self._run_main(-1000.0, 0.0, (False, "x"))
        if before is not None:
            with open(real, "rb") as fh:
                after = (os.stat(real).st_size, os.stat(real).st_mtime_ns, fh.read())
            self.assertEqual(before, after, "测试不得写生产账本")

    def test_all_module_paths_redirected(self):
        """调 main() 时必须连 CAP_FILE 一起指到临时目录。"""
        self._run_main(-1000.0, 0.0, (True, "ok"))
        self.assertTrue(os.path.isfile(self.capfile))
        self.assertFalse(os.path.exists(os.path.join(P16, "data", "strategy_capital.json.tmp")))

    # ---------- 静态约束 ----------
    def test_source_has_no_order_calls(self):
        with open(SCRIPT, encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("passorder", src)
        self.assertNotIn("push_alert_card", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
