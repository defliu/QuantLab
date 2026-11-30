# coding=utf-8
"""qmt_signal_hub ENS 路由回归（2026-11-30）。

钉住三件事：
  1. `/report/ens` 在注册后写 ENS 自己的账本与 hold_dates，不再 404；
  2. ENS 与 G2 沙箱同账号时，两条路由各写各的账本，绝不互相抢认；
  3. g2 / g2sbx / v13 三条既有路由的响应形状、账本列序与落点不变。

纯离线：临时目录 + 随机回环端口，不起生产 hub、不碰生产账本 / QMT。
"""
import argparse
import datetime
import importlib.util
import json
import os
import sys
import threading
import urllib.error
import urllib.request

import pytest

sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
HUB_PATH = os.path.join(P16, "qmt_signal_hub.py")
ENS_SRC_PATH = os.path.join(P16, "strategy", "strategy_p16_ens_selfcontained_src.py")
G2_SRC_PATH = os.path.join(P16, "strategy", "strategy_p16_g2_selfcontained_src.py")
LAUNCHER_PATH = os.path.join(ROOT, "scripts", "qmt_signal_hub.ps1")

_spec = importlib.util.spec_from_file_location("qmt_signal_hub_under_test", HUB_PATH)
HUB = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(HUB)

TODAY = datetime.datetime.now().strftime("%Y%m%d")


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
        "sbx_hold_dates": os.path.join(sbx_dir, "sbx_hold_dates.json"),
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

    def get(self, path):
        return _request("GET", self.base + path)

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


def _write_plan(plan_dir, name, account_id, code):
    plan = {
        "date": TODAY,
        "account_id": account_id,
        "capital": 100000.0,
        "written": True,
        "sells": [],
        "buys": [],
        "orders": [{
            "action": "BUY", "code": code, "vol": 100,
            "price": 10.0, "strategy_order_id": "s-1", "reason": "test",
        }],
    }
    path = os.path.join(plan_dir, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False)
    return path


def test_ens_report_is_404_when_route_not_registered(tmp_path, hub_factory):
    ns = _make_args(tmp_path, ens_plan_dir="", ens_ledger="", ens_hold_dates="")
    hub = hub_factory(ns)

    code, body = hub.post("/report/ens", _report_body(
        "67014907", "ens-20261130-deadbeef", "Project_16_ens"))

    assert code == 404
    assert body["ok"] is False
    assert body["reason"] == "unknown_route:ens"
    assert not os.path.exists(ns.ens_ledger)


def test_ens_report_writes_only_ens_ledger_and_hold_dates(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    hub = hub_factory(ns)
    assert set(hub.state.routes) == {"g2", "g2sbx", "v13", "ens"}

    route = hub.state._route("ens")
    assert route[:7] == (ns.ens_plan_dir, "67014907", "ens", ns.ens_ledger,
                         "g2", ns.ens_hold_dates, "g2_ens")

    sid = "ens-%s-abc12345" % TODAY
    code, body = hub.post("/report/ens", _report_body(
        "67014907", sid, "Project_16_ens", fills=[_fill("600000.SH", "BUY", 100, 10.5)]))

    assert code == 200
    assert body == {"ok": True, "appended": 1, "hold_dates_added": 1}

    rows = _read_ledger(ns.ens_ledger)
    assert rows[0] == HUB.LEDGER_COLS["g2"]
    assert len(rows[0]) == 9
    row = dict(zip(rows[0], rows[1]))
    assert row["account_id"] == "67014907"
    assert row["code"] == "600000.SH"
    assert row["remark"] == "exec:" + sid
    assert row["reason"] == "exec_shell"

    with open(ns.ens_hold_dates, "r", encoding="utf-8") as f:
        hd = json.load(f)
    assert hd["account_id"] == "67014907"
    assert hd["strategy"] == "Project_16_ens"
    assert hd["hold_dates"]["600000.SH"] == TODAY

    for other in (ns.ledger, ns.sbx_ledger, ns.v13_ledger):
        assert not os.path.exists(other), other


def test_ens_signal_route_serves_ens_plan_not_g2(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    g2_plan = _write_plan(ns.plan_dir, "rebalance_g2_%s.json" % TODAY, "67014907", "600000.SH")
    ens_plan = _write_plan(ns.ens_plan_dir, "rebalance_g2_ens_%s.json" % TODAY,
                           "67014907", "000001.SZ")
    hub = hub_factory(ns)

    assert hub.state.resolve_plan_path("ens") == ens_plan
    assert hub.state.resolve_plan_path("g2") == g2_plan

    code, env = hub.get("/signal/ens")
    assert code == 200
    assert env["strategy"] == "ens"
    assert env["signal_id"].startswith("ens-%s-" % TODAY)
    assert env["source"] == os.path.basename(ens_plan)
    assert [o["code"] for o in env["orders"]] == ["000001.SZ"]

    code, env_g2 = hub.get("/signal/g2")
    assert code == 200
    assert env_g2["strategy"] == "g2"
    assert env_g2["source"] == os.path.basename(g2_plan)


def test_legacy_report_routes_keep_response_shape_and_ledgers(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    hub = hub_factory(ns)

    cases = [
        ("g2", "67014907", ns.ledger, "g2", "600000.SH"),
        ("g2sbx", "70180771", ns.sbx_ledger, "g2", "600001.SH"),
        ("v13", "67014907", ns.v13_ledger, "v13", "600002.SH"),
    ]
    for idx, (key, account, ledger, style, stock) in enumerate(cases):
        code, body = hub.post("/report/" + key, _report_body(
            account, "%s-%s-legacy%d" % (key, TODAY, idx), "Project_16_g2",
            fills=[_fill(stock, "BUY", 100, 10.0 + idx)]))
        assert code == 200, key
        assert set(body) == {"ok", "appended", "hold_dates_added"}, key
        assert body["ok"] is True and body["appended"] == 1, key
        assert body["hold_dates_added"] == (1 if style == "g2" else 0), key

        rows = _read_ledger(ledger)
        assert rows[0] == HUB.LEDGER_COLS[style], key
        assert len(rows) == 2, key
        assert rows[1][rows[0].index("code")] == stock, key

    assert len(_read_ledger(ns.ledger)) == 2
    assert len(_read_ledger(ns.sbx_ledger)) == 2
    assert len(_read_ledger(ns.v13_ledger)) == 2
    assert not os.path.exists(ns.ens_ledger)
    v13_row = dict(zip(_read_ledger(ns.v13_ledger)[0], _read_ledger(ns.v13_ledger)[1]))
    assert v13_row["order_id"].startswith("src=exec_shell|sid=v13-")


def test_unknown_report_route_is_still_404(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    hub = hub_factory(ns)

    code, body = hub.post("/report/nope", _report_body(
        "67014907", "nope-1", "Project_16_ens"))

    assert code == 404
    assert body["reason"] == "unknown_route:nope"
    assert hub.state._route("nope")[3] == ""


def test_ens_account_mismatch_rejects_without_writing(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    hub = hub_factory(ns)

    code, body = hub.post("/report/ens", _report_body(
        "70180771", "ens-%s-mismatch" % TODAY, "Project_16_ens"))

    assert code == 403
    assert body == {"ok": False, "reason": "account_mismatch",
                    "expect": "67014907", "got": "70180771"}
    assert not os.path.exists(ns.ens_ledger)
    assert not os.path.exists(ns.ens_hold_dates)


def test_same_account_ens_and_g2sbx_do_not_cross_write(tmp_path, hub_factory):
    ns = _make_args(tmp_path, ens_account="70180771")
    hub = hub_factory(ns)
    assert hub.state._route("ens")[1] == hub.state._route("g2sbx")[1] == "70180771"
    assert hub.state._route("ens")[3] != hub.state._route("g2sbx")[3]

    shared = _report_body("70180771", "shared-%s-001" % TODAY, "Project_16_g2",
                          fills=[_fill("600000.SH", "BUY", 100, 10.0)])

    code, body = hub.post("/report/ens", shared)
    assert code == 200 and body["appended"] == 1
    ens_after_first = open(ns.ens_ledger, "rb").read()
    assert not os.path.exists(ns.sbx_ledger)

    code, body = hub.post("/report/g2sbx", shared)
    assert code == 200 and body["appended"] == 1
    assert open(ns.ens_ledger, "rb").read() == ens_after_first
    sbx_after_first = open(ns.sbx_ledger, "rb").read()

    code, body = hub.post("/report/ens", _report_body(
        "70180771", "ens-only-%s-002" % TODAY, "Project_16_ens",
        fills=[_fill("600001.SH", "BUY", 200, 11.0)]))
    assert code == 200 and body["appended"] == 1
    assert open(ns.sbx_ledger, "rb").read() == sbx_after_first

    ens_rows = _read_ledger(ns.ens_ledger)
    sbx_rows = _read_ledger(ns.sbx_ledger)
    assert len(ens_rows) == 3 and len(sbx_rows) == 2
    assert {r[ens_rows[0].index("code")] for r in ens_rows[1:]} == {"600000.SH", "600001.SH"}
    assert {r[sbx_rows[0].index("code")] for r in sbx_rows[1:]} == {"600000.SH"}

    assert os.path.exists(ns.ens_hold_dates)
    assert os.path.exists(ns.sbx_hold_dates)
    with open(ns.ens_hold_dates, "r", encoding="utf-8") as f:
        ens_hd = json.load(f)
    with open(ns.sbx_hold_dates, "r", encoding="utf-8") as f:
        sbx_hd = json.load(f)
    assert set(ens_hd["hold_dates"]) == {"600000.SH", "600001.SH"}
    assert set(sbx_hd["hold_dates"]) == {"600000.SH"}
    assert ens_hd["account_id"] == sbx_hd["account_id"] == "70180771"


def test_ens_report_replay_is_idempotent(tmp_path, hub_factory):
    ns = _make_args(tmp_path)
    hub = hub_factory(ns)
    payload = _report_body("67014907", "ens-%s-replay" % TODAY, "Project_16_ens",
                           fills=[_fill("600000.SH", "BUY", 100, 10.5)])

    code, first = hub.post("/report/ens", payload)
    assert code == 200 and first["appended"] == 1
    raw = open(ns.ens_ledger, "rb").read()

    code, second = hub.post("/report/ens", payload)
    assert code == 200
    assert second == {"ok": True, "appended": 0, "hold_dates_added": 0}
    assert open(ns.ens_ledger, "rb").read() == raw


def test_legacy_namespace_without_ens_fields_still_builds_state():
    ns = argparse.Namespace(
        plan="", plan_dir="X", account="67014907", ledger="L", ledger_style="g2",
        hold_dates="HD", sbx_plan_dir="S", sbx_account="70180771", sbx_ledger="SL",
        sbx_hold_dates="", v13_plan_dir="V", v13_account="67014907", v13_ledger="VL",
        allow_stale_date=False,
    )
    state = HUB._State(ns)
    assert set(state.routes) == {"g2", "g2sbx", "v13"}
    assert state._route("g2")[5] == "HD"
    assert state._route("v13")[5] == ""


def test_launcher_wires_ens_route_and_keeps_single_bom():
    raw = open(LAUNCHER_PATH, "rb").read()
    assert raw.startswith(b"\xef\xbb\xbf")
    n = 0
    while raw[n:n + 3] == b"\xef\xbb\xbf":
        n += 3
    assert n == 3
    assert raw.count(b"\xef\xbb\xbf") == 1

    text = raw.decode("utf-8-sig")
    for token in ("--ens-plan-dir", "--ens-account", "--ens-ledger", "--ens-hold-dates",
                  "ens_trade_log.csv", "g2_ens_hold_dates.json", 'EnsAccount   = "67014907"'):
        assert token in text, token


def test_ens_source_keeps_own_remarks_and_signal_disabled():
    src = open(ENS_SRC_PATH, "r", encoding="utf-8").read()
    assert 'ACCOUNT_ID = "67014907"' in src
    assert 'EXTERNAL_REMARK_BUY = "p16_ens_new"' in src
    assert 'EXTERNAL_REMARK_SELL = "p16_ens_risk"' in src
    # 只禁 G2 的下单备注，不禁构建脚本名（build_p16_g2_selfcontained.py 是共用构建器）
    assert "p16_g2_new" not in src
    assert "p16_g2_risk" not in src
    assert "SIGNAL_ENABLED = False" in src


def test_g2_source_does_not_claim_ens_remarks():
    """同账号兜底：G2 内置的白名单反推 / risk_sold 重建不得命中 ENS 备注。"""
    src = open(G2_SRC_PATH, "r", encoding="utf-8").read()
    assert 'EXTERNAL_REMARK_BUY = "p16_g2_new"' in src
    assert 'EXTERNAL_REMARK_SELL = "p16_g2_risk"' in src
    assert "p16_ens_new" not in src
    assert "p16_ens_risk" not in src
