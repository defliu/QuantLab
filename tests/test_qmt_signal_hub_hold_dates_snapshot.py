# coding=utf-8
"""qmt_signal_hub 自闭环信号版 hold_dates 整档覆盖回归（2026-11-30）。

钉住四件事：
  1. 不传 `--sbx-hold-dates` 时，`/report/g2sbx` 的响应体 / 账本落点 / 列序与改造前一致；
  2. 传参后 `hold_dates` 整档覆盖：有效条目保留、非法条目丢弃、旧持仓删除；
  3. 账号戳不符 / 结构非法 / 写入失败三种情况都不写、不崩，回执 `hold_dates_synced: 0`；
  4. g2 / g2sbx / v13 / ens 四路由同账号下互不写对方账本与 hold_dates。

纯离线：临时目录 + 随机回环端口，不起生产 hub、不碰生产账本 / QMT。
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request

import pytest

sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
HUB_PATH = os.path.join(P16, "qmt_signal_hub.py")
LAUNCHER_PATH = os.path.join(ROOT, "scripts", "qmt_signal_hub.ps1")

_spec = importlib.util.spec_from_file_location("qmt_signal_hub_hold_dates_under_test", HUB_PATH)
HUB = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(HUB)


def _mkdir(path):
    os.makedirs(path, exist_ok=True)


def _make_args(tmp_path, **overrides):
    g2_dir = os.path.join(str(tmp_path), "rebalance_g2")
    sbx_dir = os.path.join(g2_dir, "sbx")
    v13_dir = os.path.join(str(tmp_path), "rebalance_v13")
    ens_dir = os.path.join(str(tmp_path), "rebalance_g2_ens")
    for d in (g2_dir, sbx_dir, v13_dir, ens_dir):
        _mkdir(d)
    args = {
        "plan": "",
        "plan_dir": g2_dir,
        "account": "67014907",
        "ledger": os.path.join(str(tmp_path), "g2_trade_log.csv"),
        "ledger_style": "g2",
        "hold_dates": os.path.join(g2_dir, "g2_hold_dates.json"),
        "sbx_plan_dir": sbx_dir,
        "sbx_account": "70180771",
        "sbx_ledger": os.path.join(sbx_dir, "sbx_trade_log.csv"),
        "sbx_hold_dates": os.path.join(sbx_dir, "g2_hold_dates.json"),
        "v13_plan_dir": v13_dir,
        "v13_account": "67014907",
        "v13_ledger": os.path.join(str(tmp_path), "v13_trade_log.csv"),
        "ens_plan_dir": ens_dir,
        "ens_account": "67014907",
        "ens_ledger": os.path.join(str(tmp_path), "ens_trade_log.csv"),
        "ens_hold_dates": os.path.join(ens_dir, "g2_ens_hold_dates.json"),
        "strategy": None,
        "allow_stale_date": False,
    }
    args.update(overrides)
    return argparse.Namespace(**args)


class _Hub(object):
    def __init__(self, ns):
        self.state = HUB._State(ns)
        self.server = HUB._make_server(0, self.state)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5.0)

    def post(self, path, payload):
        return _request("POST", self.base + path, payload)


def _request(method, url, payload=None, timeout=5.0):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.getcode(), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


@pytest.fixture
def hub_factory():
    servers = []

    def start(ns):
        srv = _Hub(ns)
        servers.append(srv)
        return srv

    try:
        yield start
    finally:
        for srv in servers:
            srv.close()


def _fill(code="600000.SH", side="BUY", vol=100, price=10.5):
    return {"code": code, "side": side, "vol": vol, "price": price}


def _report_body(account_id, signal_id, strategy, fills=None, reason="exec_shell"):
    return {
        "schema": "p16.signal.v1",
        "signal_id": signal_id,
        "account_id": account_id,
        "strategy": strategy,
        "reason": reason,
        "fills": fills if fills is not None else [_fill()],
    }


def _read_ledger(path):
    with open(path, "r", encoding="utf-8") as f:
        lines = [ln.rstrip("\r\n") for ln in f if ln.strip()]
    return [ln.split(",") for ln in lines]


def _write_json(path, payload):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _files_under(root):
    out = set()
    for base, _dirs, names in os.walk(str(root)):
        for name in names:
            out.add(os.path.relpath(os.path.join(base, name), str(root)))
    return out


def test_g2sbx_without_hold_dates_arg_keeps_legacy_response_and_ledger(tmp_path, hub_factory):
    ns = _make_args(tmp_path, sbx_hold_dates="")
    hub = hub_factory(ns)

    body = _report_body("70180771", "sbx-%s-legacy" % HUB._today(), "Project_16_g2",
                        fills=[_fill("600010.SH", "BUY", 100, 9.99)])
    body["hold_dates"] = {"600010.SH": "20261125"}

    code, resp = hub.post("/report/g2sbx", body)

    assert code == 200
    assert resp == {"ok": True, "appended": 1, "hold_dates_added": 0}
    assert list(resp) == ["ok", "appended", "hold_dates_added"]

    rows = _read_ledger(ns.sbx_ledger)
    assert rows[0] == HUB.LEDGER_COLS["g2"]
    assert len(rows[0]) == 9
    assert rows[1][rows[0].index("account_id")] == "70180771"
    assert rows[1][rows[0].index("code")] == "600010.SH"
    assert rows[1][rows[0].index("side")] == "BUY"

    assert not os.path.exists(ns.sbx_hold_dates)
    assert not os.path.exists(ns.ledger)
    assert not os.path.exists(ns.v13_ledger)
    assert not os.path.exists(ns.ens_ledger)


def test_g2sbx_snapshot_replaces_stale_entries_and_filters_invalid(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    _write_json(ns.sbx_hold_dates, {
        "account_id": "70180771",
        "strategy": "old",
        "hold_dates": {"600009.SH": "20261101", "600000.SH": "20261102"},
        "updated_at": "2026-11-01 00:00:00",
        "note": "old",
    })
    hub = hub_factory(ns)

    body = _report_body("70180771", "sbx-%s-snapshot" % HUB._today(), "Project_16_g2",
                        fills=[_fill("600000.SH", "SELL", 100, 10.0)])
    body["hold_dates"] = {
        "600000.SH": "20261120",
        "600001.SZ": "20261121",
        "BAD": "20261121",
        "600002.SH": "2026-11-21",
        "600003.SH": "2026111",
        " 600004.SH ": " 20261122 ",
    }

    code, resp = hub.post("/report/g2sbx", body)

    assert code == 200
    assert resp == {"ok": True, "appended": 1, "hold_dates_added": 0, "hold_dates_synced": 3}
    assert list(resp) == ["ok", "appended", "hold_dates_added", "hold_dates_synced"]

    payload = _read_json(ns.sbx_hold_dates)
    assert payload["account_id"] == "70180771"
    assert payload["strategy"] == "Project_16_g2"
    assert payload["hold_dates"] == {
        "600000.SH": "20261120",
        "600001.SZ": "20261121",
        "600004.SH": "20261122",
    }
    assert payload["updated_at"]
    assert payload["note"] == "策略上报权威账本 3 只（整档覆盖）"
    assert not os.path.exists(ns.sbx_hold_dates + ".tmp_hub")

    rows = _read_ledger(ns.sbx_ledger)
    assert len(rows) == 2
    assert rows[1][rows[0].index("side")] == "SELL"


def test_g2sbx_snapshot_empty_dict_clears_stale_positions(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    _write_json(ns.sbx_hold_dates, {
        "account_id": "70180771",
        "hold_dates": {"600009.SH": "20261101", "600000.SH": "20261102"},
    })
    hub = hub_factory(ns)

    body = _report_body("70180771", "sbx-%s-clear" % HUB._today(), "Project_16_g2",
                        fills=[_fill("600009.SH", "SELL", 100, 11.0),
                               _fill("600000.SH", "SELL", 100, 12.0)])
    body["hold_dates"] = {}

    code, resp = hub.post("/report/g2sbx", body)

    assert code == 200
    assert resp["appended"] == 2
    assert resp["hold_dates_added"] == 0
    assert resp["hold_dates_synced"] == 0
    assert _read_json(ns.sbx_hold_dates)["hold_dates"] == {}


def test_g2sbx_snapshot_rejects_account_stamp_mismatch(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    _write_json(ns.sbx_hold_dates, {
        "account_id": "67014907",
        "strategy": "Project_16_g2",
        "hold_dates": {"600009.SH": "20261101"},
        "updated_at": "2026-11-01 00:00:00",
        "note": "other account",
    })
    before = open(ns.sbx_hold_dates, "rb").read()
    hub = hub_factory(ns)

    body = _report_body("70180771", "sbx-%s-mismatch" % HUB._today(), "Project_16_g2",
                        fills=[_fill("600000.SH", "BUY", 100, 10.0)])
    body["hold_dates"] = {"600000.SH": "20261120"}

    code, resp = hub.post("/report/g2sbx", body)

    assert code == 200
    assert resp["appended"] == 1
    assert resp["hold_dates_added"] == 0
    assert resp["hold_dates_synced"] == 0
    assert open(ns.sbx_hold_dates, "rb").read() == before


def test_g2sbx_snapshot_ignores_non_dict_hold_dates(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    _write_json(ns.sbx_hold_dates, {
        "account_id": "70180771",
        "hold_dates": {"600009.SH": "20261101"},
    })
    before = open(ns.sbx_hold_dates, "rb").read()
    hub = hub_factory(ns)

    body = _report_body("70180771", "sbx-%s-badshape" % HUB._today(), "Project_16_g2",
                        fills=[])
    body["hold_dates"] = ["600000.SH"]

    code, resp = hub.post("/report/g2sbx", body)

    assert code == 200
    assert resp["appended"] == 0
    assert resp["hold_dates_synced"] == 0
    assert open(ns.sbx_hold_dates, "rb").read() == before


def test_g2sbx_snapshot_write_failure_keeps_original(tmp_path, hub_factory, monkeypatch):
    ns = _make_args(tmp_path)
    _write_json(ns.sbx_hold_dates, {
        "account_id": "70180771",
        "hold_dates": {"600009.SH": "20261101"},
    })
    before = open(ns.sbx_hold_dates, "rb").read()
    hub = hub_factory(ns)

    real_replace = HUB.os.replace
    target = os.path.normcase(os.path.abspath(ns.sbx_hold_dates))

    def fail_snapshot_replace(src, dst):
        if os.path.normcase(os.path.abspath(dst)) == target:
            raise OSError("simulated snapshot write failure")
        return real_replace(src, dst)

    monkeypatch.setattr(HUB.os, "replace", fail_snapshot_replace)

    body = _report_body("70180771", "sbx-%s-writefail" % HUB._today(), "Project_16_g2",
                        fills=[])
    body["hold_dates"] = {"600000.SH": "20261120"}

    code, resp = hub.post("/report/g2sbx", body)

    assert code == 200
    assert resp["appended"] == 0
    assert resp["hold_dates_synced"] == 0
    assert open(ns.sbx_hold_dates, "rb").read() == before


def test_report_runs_snapshot_before_append_and_backfill(tmp_path, hub_factory, monkeypatch):
    ns = _make_args(tmp_path)
    hub = hub_factory(ns)
    calls = []

    real_snapshot = HUB.sync_hold_dates_snapshot
    real_append = HUB.append_ledger
    real_backfill = HUB._sync_hold_dates

    def snapshot_spy(*args, **kwargs):
        calls.append("snapshot")
        return real_snapshot(*args, **kwargs)

    def append_spy(*args, **kwargs):
        calls.append("append")
        return real_append(*args, **kwargs)

    def backfill_spy(*args, **kwargs):
        calls.append("backfill")
        return real_backfill(*args, **kwargs)

    monkeypatch.setattr(HUB, "sync_hold_dates_snapshot", snapshot_spy)
    monkeypatch.setattr(HUB, "append_ledger", append_spy)
    monkeypatch.setattr(HUB, "_sync_hold_dates", backfill_spy)

    body = _report_body("70180771", "sbx-%s-order" % HUB._today(), "Project_16_g2",
                        fills=[_fill("600000.SH", "BUY", 100, 10.0)])
    body["hold_dates"] = {"600000.SH": "20261120"}

    code, resp = hub.post("/report/g2sbx", body)

    assert code == 200
    assert resp["appended"] == 1
    assert resp["hold_dates_synced"] == 1
    assert calls == ["snapshot", "append", "backfill"]


def test_four_routes_same_account_do_not_cross_write(tmp_path, hub_factory):
    ns = _make_args(tmp_path, account="70180771", v13_account="70180771",
                    ens_account="70180771")
    hub = hub_factory(ns)
    before = _files_under(tmp_path)

    cases = [
        ("g2", ns.ledger, "600000.SH", ns.hold_dates),
        ("g2sbx", ns.sbx_ledger, "600001.SH", ns.sbx_hold_dates),
        ("v13", ns.v13_ledger, "600002.SH", None),
        ("ens", ns.ens_ledger, "600003.SH", ns.ens_hold_dates),
    ]
    for idx, (key, ledger, stock, hold_path) in enumerate(cases):
        body = _report_body("70180771", "%s-%s-iso%d" % (key, HUB._today(), idx),
                            "Project_16_g2", fills=[_fill(stock, "BUY", 100, 10.0 + idx)])
        if hold_path:
            body["hold_dates"] = {stock: "2026112%d" % (idx + 1)}
        code, resp = hub.post("/report/" + key, body)
        assert code == 200, key
        assert resp["appended"] == 1, key
        if hold_path:
            assert resp["hold_dates_synced"] == 1, key
        else:
            assert "hold_dates_synced" not in resp, key

        rows = _read_ledger(ledger)
        assert len(rows) == 2, key
        assert rows[1][rows[0].index("code")] == stock, key
        assert rows[1][rows[0].index("account_id")] == "70180771", key

    for key, hold_path, stock in (
        ("g2", ns.hold_dates, "600000.SH"),
        ("g2sbx", ns.sbx_hold_dates, "600001.SH"),
        ("ens", ns.ens_hold_dates, "600003.SH"),
    ):
        payload = _read_json(hold_path)
        assert payload["account_id"] == "70180771", key
        assert set(payload["hold_dates"]) == {stock}, key
    assert not os.path.exists(os.path.join(ns.v13_plan_dir, "v13_hold_dates.json"))

    after = _files_under(tmp_path)
    expected_new = {
        os.path.relpath(ns.ledger, str(tmp_path)),
        os.path.relpath(ns.sbx_ledger, str(tmp_path)),
        os.path.relpath(ns.v13_ledger, str(tmp_path)),
        os.path.relpath(ns.ens_ledger, str(tmp_path)),
        os.path.relpath(ns.hold_dates, str(tmp_path)),
        os.path.relpath(ns.sbx_hold_dates, str(tmp_path)),
        os.path.relpath(ns.ens_hold_dates, str(tmp_path)),
    }
    assert after - before == expected_new


def test_launcher_wires_sbx_hold_dates_and_keeps_single_bom():
    raw = open(LAUNCHER_PATH, "rb").read()
    n = 0
    while raw[n:n + 3] == b"\xef\xbb\xbf":
        n += 3
    assert n == 3
    assert raw.count(b"\xef\xbb\xbf") == 1

    text = raw.decode("utf-8-sig")
    assert 'SbxHoldDates = (Join-Path (Join-Path $G2DIR "sbx") "g2_hold_dates.json");' in text
    assert '--sbx-hold-dates "{0}"' in text


def test_cli_exposes_sbx_hold_dates_argument():
    proc = subprocess.run(
        [sys.executable, HUB_PATH, "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0
    assert "--sbx-hold-dates" in proc.stdout
