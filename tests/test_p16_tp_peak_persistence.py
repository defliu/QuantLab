# coding=utf-8
"""追盈峰值跨日恢复、换仓清零与失败重试的离线回归。"""
import importlib.util
import io
import json
import os
import time
from types import SimpleNamespace


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16_DIR = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")


def _load_source(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _exec_snapshot():
    return {
        "tp_peak": {},
        "tp_peak_meta": {},
        "peak_loaded": False,
        "peak_load_ts": 0.0,
        "peak_load_err": "",
        "peak_save_ts": 0.0,
    }


def test_exec_restart_restores_peak_and_buy_date(monkeypatch):
    module = _load_source(
        os.path.join(P16_DIR, "strategy_p16_g2_exec.py"),
        "peak_exec_restart",
    )
    snapshot = {
        "date": "20261215",
        "peaks": {"600000.SH": {"peak": 12.5}},
        "buy_dates": {"600000.SH": "20261210"},
    }
    monkeypatch.setattr(
        module,
        "peak_load",
        lambda url, account, today: (snapshot, None),
        raising=False,
    )
    monkeypatch.setattr(module, "_log", lambda message: None)
    monkeypatch.setattr(module, "PEAK_LOAD_RETRY_SEC", 0.0)
    module._g = _exec_snapshot()

    module._peak_load_once("20261216", 100.0)

    assert module._g["tp_peak"]["600000.SH"] == 12.5
    assert module._g["tp_peak_meta"]["600000.SH"] == "20261210"
    assert module._g["peak_loaded"] is True

    module._g = _exec_snapshot()
    module._peak_load_once("20261216", 200.0)
    assert module._g["tp_peak"]["600000.SH"] == 12.5
    assert module._g["tp_peak_meta"]["600000.SH"] == "20261210"


def test_buy_date_change_resets_restored_peak():
    module = _load_source(
        os.path.join(P16_DIR, "strategy_p16_g2_exec.py"),
        "peak_exec_reset",
    )
    peaks = {"600000.SH": 12.5}
    meta = {"600000.SH": "20261210"}
    watch = [{
        "code": "600000.SH",
        "vol": 100,
        "cost": 10.0,
        "buy_date": "20261216",
        "armed": True,
    }]
    positions = {"600000.SH": {"vol": 100, "can_use": 100, "cost": 10.0}}
    ticks = {"600000.SH": {"lastPrice": 11.0, "high": 11.1}}

    legs, _ = module.tp_plan(
        watch,
        ticks,
        positions,
        set(),
        "g2-20261216-12345678",
        peaks=peaks,
        peak_meta=meta,
    )

    assert legs == []
    assert peaks["600000.SH"] == 11.1
    assert meta["600000.SH"] == "20261216"


def test_late_restore_cannot_lower_current_peak_or_replace_buy_date(monkeypatch):
    module = _load_source(
        os.path.join(P16_DIR, "strategy_p16_g2_exec.py"),
        "peak_exec_late",
    )
    snapshot = {
        "date": "20261215",
        "peaks": {"600000.SH": {"peak": 12.0}},
        "buy_dates": {"600000.SH": "20261210"},
    }
    monkeypatch.setattr(
        module,
        "peak_load",
        lambda url, account, today: (snapshot, None),
        raising=False,
    )
    monkeypatch.setattr(module, "_log", lambda message: None)
    monkeypatch.setattr(module, "PEAK_LOAD_RETRY_SEC", 0.0)
    module._g = _exec_snapshot()
    module._g["tp_peak"]["600000.SH"] = 13.0
    module._g["tp_peak_meta"]["600000.SH"] = "20261216"

    module._peak_load_once("20261216", 100.0)

    assert module._g["tp_peak"]["600000.SH"] == 13.0
    assert module._g["tp_peak_meta"]["600000.SH"] == "20261216"


def test_exec_load_failure_retries_without_blocking(monkeypatch):
    module = _load_source(
        os.path.join(P16_DIR, "strategy_p16_g2_exec.py"),
        "peak_exec_retry",
    )
    calls = []

    def fake_load(url, account, today):
        calls.append(today)
        if len(calls) == 1:
            return None, "connection_refused"
        return {
            "date": "20261215",
            "peaks": {"600000.SH": {"peak": 12.5}},
            "buy_dates": {"600000.SH": "20261210"},
        }, None

    monkeypatch.setattr(module, "peak_load", fake_load, raising=False)
    monkeypatch.setattr(module, "_log", lambda message: None)
    monkeypatch.setattr(module, "PEAK_LOAD_RETRY_SEC", 60.0)
    module._g = _exec_snapshot()

    module._peak_load_once("20261216", 100.0)
    assert module._g["peak_loaded"] is False
    assert module._g["peak_load_err"] == "connection_refused"

    module._peak_load_once("20261216", 110.0)
    assert len(calls) == 1

    module._peak_load_once("20261216", 161.0)
    assert len(calls) == 2
    assert module._g["peak_loaded"] is True
    assert module._g["tp_peak"]["600000.SH"] == 12.5


def test_saved_peak_contains_only_observed_ticks(monkeypatch):
    module = _load_source(
        os.path.join(P16_DIR, "strategy_p16_g2_exec.py"),
        "peak_exec_save",
    )
    module.PEAK_URL = "http://127.0.0.1:58610/peak/g2"
    module._g = _exec_snapshot()
    module._g["tp_peak"] = {"600000.SH": 12.5}
    module._g["tp_peak_meta"] = {"600000.SH": "20261210"}
    watch = [{
        "code": "600000.SH",
        "vol": 100,
        "cost": 10.0,
        "buy_date": "20261210",
        "armed": True,
    }]
    ticks = {"600000.SH": {"lastPrice": 11.0, "high": 11.1}}
    module.tp_plan(
        watch,
        ticks,
        {"600000.SH": {"vol": 100, "can_use": 100, "cost": 10.0}},
        set(),
        "g2-20261216-12345678",
        peaks=module._g["tp_peak"],
        peak_meta=module._g["tp_peak_meta"],
    )
    captured = {}

    def fake_save(url, account, strategy, today, peaks, buy_dates=None):
        captured["url"] = url
        captured["today"] = today
        captured["peaks"] = dict(peaks)
        captured["buy_dates"] = dict(buy_dates or {})
        return None

    monkeypatch.setattr(module, "peak_save", fake_save, raising=False)
    monkeypatch.setattr(module, "PEAK_SAVE_SEC", 0.0)
    module._peak_save_once("20261216", 100.0)

    assert captured["today"] == "20261216"
    assert captured["peaks"] == {"600000.SH": 12.5}
    assert captured["buy_dates"] == {"600000.SH": "20261210"}
    assert captured["url"].endswith("/peak/g2")


def test_signal_client_network_and_corrupt_json_fail_safe(monkeypatch):
    import urllib.request

    client = _load_source(
        os.path.join(P16_DIR, "g2_signal_client.py"),
        "peak_signal_client",
    )

    def raise_network(*args, **kwargs):
        raise OSError("hub not ready")

    monkeypatch.setattr(urllib.request, "urlopen", raise_network)
    snapshot, error = client.peak_load(
        "http://127.0.0.1:58610/peak/g2",
        "67014907",
        "20261216",
    )
    assert snapshot is None
    assert "hub not ready" in error

    class BadResponse:
        def read(self):
            return b"{not-json"

        def getcode(self):
            return 200

        def close(self):
            pass

    def corrupt(*args, **kwargs):
        return BadResponse()

    monkeypatch.setattr(urllib.request, "urlopen", corrupt)
    snapshot, error = client.peak_load(
        "http://127.0.0.1:58610/peak/g2",
        "67014907",
        "20261216",
    )
    assert snapshot is None
    assert error


def test_built_exec_routes_use_isolated_peak_paths():
    builder = _load_source(
        os.path.join(P16_DIR, "build_p16_g2_exec.py"),
        "peak_exec_builder",
    )
    source = io.open(
        os.path.join(P16_DIR, "strategy_p16_g2_exec.py"),
        encoding="utf-8",
    ).read()

    def constants_for(route):
        text = builder._apply_overrides(source, route=route)
        namespace = {"__name__": "built_%s" % route}
        exec(compile(text, "<built-%s>" % route, "exec"), namespace)
        return namespace["SIGNAL_URL"], namespace["PEAK_URL"]

    signal_g2, peak_g2 = constants_for("g2")
    signal_v13, peak_v13 = constants_for("v13")

    assert signal_g2.endswith("/signal/g2")
    assert peak_g2.endswith("/peak/g2")
    assert signal_v13.endswith("/signal/v13")
    assert peak_v13.endswith("/peak/v13")
    assert peak_g2 != peak_v13


def test_g2i_hub_late_start_retries_and_restores(monkeypatch):
    module = _load_source(
        os.path.join(
            P16_DIR,
            "strategy",
            "strategy_p16_g2_selfcontained_src.py",
        ),
        "peak_g2i_retry",
    )
    clock = {"now": 100.0}
    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: clock["now"]))
    calls = []

    def fake_fetch(today):
        calls.append(today)
        if len(calls) == 1:
            return None, "connection_refused"
        return {
            "date": "20261215",
            "peaks": {"600000.SH": {"peak": 12.5}},
            "buy_dates": {"600000.SH": "20261210"},
        }, None

    module._peak_fetch_snap = fake_fetch
    module._g_peak_loaded = False
    module._g_peak_load_ts = 0.0
    module._g_peak_load_err = ""
    module._g_peak_snap = {}
    module._g_peak_buy_dates = {}
    module._g_hold_dates = {"600000.SH": "20261210"}
    module._g_positions = {"600000.SH": {"cost": 10.0, "peak": 10.0}}

    module._peak_load_once("20261216")
    assert module._g_peak_loaded is False
    assert module._g_peak_load_err == "connection_refused"

    clock["now"] = 110.0
    module._peak_load_once("20261216")
    assert len(calls) == 1

    clock["now"] = 161.0
    module._peak_load_once("20261216")
    assert len(calls) == 2
    assert module._g_peak_loaded is True
    assert module._g_positions["600000.SH"]["peak"] == 12.5


def test_g2i_old_buy_date_never_restores_into_new_position():
    module = _load_source(
        os.path.join(
            P16_DIR,
            "strategy",
            "strategy_p16_g2_selfcontained_src.py",
        ),
        "peak_g2i_buy_date",
    )
    module._g_hold_dates = {"600000.SH": "20261216"}
    module._g_peak_buy_dates = {"600000.SH": "20261210"}
    module._g_peak_snap = {"600000.SH": 15.0}

    assert module._peak_restore_for("600000.SH", 10.0) == 10.0

    module._g_peak_buy_dates["600000.SH"] = "20261216"
    assert module._peak_restore_for("600000.SH", 10.0) == 15.0
