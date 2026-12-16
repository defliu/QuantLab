# -*- coding: utf-8 -*-
"""/peak/<key> 追盈峰值快照端点测试（T-20261205-001 / W31）。

覆盖契约（与实盘运维 W30 对齐，字段名不许改）：
  * 首次上报 → stored=n
  * 重复上报取大（峰值只升不降），asof 刷新
  * 非法值（非数字 / bool / NaN / inf / <=0）丢弃并计入 rejected
  * 按日查询命中
  * 无数据 → no_data
  * 坏参数 → 400
另加：按日分文件保留历史、目录穿越防护、原子写不留临时文件、/health 不受影响。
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

_spec = importlib.util.spec_from_file_location("qmt_signal_hub_peak_under_test", HUB_PATH)
HUB = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(HUB)

TODAY = datetime.datetime.now().strftime("%Y%m%d")
ACCT = "70180771"


def _mkdir(path):
    os.makedirs(path, exist_ok=True)


def _make_args(tmp_path, **overrides):
    g2_dir = os.path.join(str(tmp_path), "rebalance_g2")
    sbx_dir = os.path.join(g2_dir, "sbx")
    for d in (g2_dir, sbx_dir):
        _mkdir(d)
    args = {
        "plan": "",
        "plan_dir": g2_dir,
        "account": "67014907",
        "ledger": "",
        "ledger_style": "g2",
        "hold_dates": "",
        "sbx_plan_dir": sbx_dir,
        "sbx_account": ACCT,
        "sbx_ledger": "",
        "sbx_hold_dates": "",
        "v13_plan_dir": "",
        "v13_account": "67014907",
        "v13_ledger": "",
        "ens_plan_dir": "",
        "ens_account": "67014907",
        "ens_ledger": "",
        "ens_hold_dates": "",
        "strategy": None,
        "allow_stale_date": False,
        "peak_dir": os.path.join(str(tmp_path), "peaks"),
    }
    args.update(overrides)
    return argparse.Namespace(**args)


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
        raw = e.read().decode("utf-8")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"_raw": raw}


class _Hub(object):
    def __init__(self, ns):
        self.ns = ns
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


@pytest.fixture
def hub(tmp_path):
    srv = _Hub(_make_args(tmp_path))
    try:
        yield srv
    finally:
        srv.close()


def _body(date, peaks, account_id=ACCT, strategy="Project_16_g2"):
    return {"account_id": account_id, "strategy": strategy, "date": date, "peaks": peaks}


def _body_bd(date, peaks, buy_dates, account_id=ACCT, strategy="Project_16_g2"):
    body = _body(date, peaks, account_id=account_id, strategy=strategy)
    body["buy_dates"] = buy_dates
    return body


# ---------------------------------------------------------------- 上报 / 查询

def test_first_report_stores_all(hub):
    code, body = hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 3.86, "600000.SH": 10.5}))
    assert code == 200
    assert body["ok"] is True
    assert body["stored"] == 2
    assert body["rejected"] == 0


def test_repeat_report_keeps_larger(hub):
    hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 3.86}))
    code, body = hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 3.50}))
    assert code == 200
    assert body["stored"] == 0, "更小的值不应覆盖，stored 必须为 0"
    assert body["rejected"] == 0

    code, snap = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert code == 200
    assert snap["peaks"]["000863.SZ"]["peak"] == pytest.approx(3.86)


def test_repeat_report_raises_peak(hub):
    hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 3.50}))
    code, body = hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 4.20}))
    assert body["stored"] == 1
    code, snap = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert snap["peaks"]["000863.SZ"]["peak"] == pytest.approx(4.20)


def test_buy_dates_stored_and_returned(hub):
    hub.post("/peak/g2sbx", _body_bd(TODAY, {"000863.SZ": 3.86},
                                     {"000863.SZ": "20261203"}))
    code, snap = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert code == 200
    assert snap["buy_dates"] == {"000863.SZ": "20261203"}


def test_buy_dates_last_write_wins(hub):
    hub.post("/peak/g2sbx", _body_bd(TODAY, {"000863.SZ": 3.86},
                                     {"000863.SZ": "20261203"}))
    hub.post("/peak/g2sbx", _body_bd(TODAY, {"000863.SZ": 3.50},
                                     {"000863.SZ": "20261208"}))
    _, snap = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert snap["buy_dates"]["000863.SZ"] == "20261208"


def test_new_buy_date_resets_same_day_peak(hub):
    hub.post("/peak/g2sbx", _body_bd(TODAY, {"000863.SZ": 5.0},
                                     {"000863.SZ": "20261203"}))
    hub.post("/peak/g2sbx", _body_bd(TODAY, {"000863.SZ": 3.5},
                                     {"000863.SZ": "20261208"}))
    _, snap = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert snap["buy_dates"]["000863.SZ"] == "20261208"
    assert snap["peaks"]["000863.SZ"]["peak"] == pytest.approx(3.5)


def test_new_buy_date_without_new_peak_drops_old_peak(hub):
    hub.post("/peak/g2sbx", _body_bd(TODAY, {"000863.SZ": 5.0},
                                     {"000863.SZ": "20261203"}))
    hub.post("/peak/g2sbx", _body_bd(TODAY, {"600000.SH": 2.0},
                                     {"000863.SZ": "20261208"}))
    _, snap = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert "000863.SZ" not in snap["peaks"]


def test_invalid_buy_dates_rejected(hub):
    hub.post("/peak/g2sbx", _body_bd(TODAY, {"000863.SZ": 3.86},
                                     {"000863.SZ": "not-a-date", "600000.SH": 0,
                                      "600001.SH": "20261203"}))
    _, snap = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert snap["buy_dates"] == {"600001.SH": "20261203"}


def test_keys_isolated_for_same_account(hub):
    """G2_EXEC 与 V13_EXEC 同账号 67014907 并存，峰值必须按 key 隔离（T-20261215-00X）。"""
    hub.post("/peak/g2", _body(TODAY, {"600000.SH": 10.5}, account_id="67014907"))
    code, body = hub.get("/peak/v13?account_id=67014907&date=%s" % TODAY)
    assert code == 200
    assert body["reason"] == "no_data"
    code, body = hub.get("/peak/g2?account_id=67014907&date=%s" % TODAY)
    assert code == 200
    assert body["peaks"]["600000.SH"]["peak"] == pytest.approx(10.5)


def test_asof_refreshed_even_when_peak_not_raised(hub):
    hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 5.0}))
    _, s1 = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    asof1 = s1["peaks"]["000863.SZ"]["asof"]
    import time
    time.sleep(1.1)          # asof 精度到秒
    hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 1.0}))
    _, s2 = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert s2["peaks"]["000863.SZ"]["peak"] == pytest.approx(5.0)
    assert s2["peaks"]["000863.SZ"]["asof"] != asof1


def test_invalid_values_rejected(hub):
    peaks = {
        "000863.SZ": 3.86,          # 合法
        "600000.SH": 0,             # 非正
        "600001.SH": -1.5,          # 负数
        "600002.SH": "abc",         # 非数字
        "600003.SH": None,          # None
        "600004.SH": True,          # bool（int 子类，必须排除）
        "600005.SH": float("nan"),  # NaN
        "600006.SH": float("inf"),  # inf
        "": 5.0,                    # 空 code
    }
    code, body = hub.post("/peak/g2sbx", _body(TODAY, peaks))
    assert code == 200
    assert body["stored"] == 1
    assert body["rejected"] == 8

    _, snap = hub.get("/peak/g2sbx?account_id=%s&date=%s" % (ACCT, TODAY))
    assert set(snap["peaks"].keys()) == {"000863.SZ"}


def test_query_no_data(hub):
    code, body = hub.get("/peak/g2sbx?account_id=%s&date=20260101" % ACCT)
    assert code == 200
    assert body == {"ok": False, "reason": "no_data"}


def test_query_latest_returns_newest(hub):
    hub.post("/peak/g2sbx", _body("20261204", {"000863.SZ": 3.86}))
    hub.post("/peak/g2sbx", _body("20261205", {"000863.SZ": 4.10}))
    code, snap = hub.get("/peak/g2sbx?account_id=%s&date=latest" % ACCT)
    assert code == 200
    assert snap["ok"] is True
    assert snap["date"] == "20261205"
    assert snap["peaks"]["000863.SZ"]["peak"] == pytest.approx(4.10)


def test_query_latest_no_data(hub):
    code, body = hub.get("/peak/g2sbx?account_id=%s&date=latest" % ACCT)
    assert code == 200
    assert body["reason"] == "no_data"


def test_query_latest_ignores_corrupt_dir(hub, tmp_path):
    import pathlib
    bad = os.path.join(str(tmp_path), "peaks", "g2sbx", ACCT, "x20261205.json")
    pathlib.Path(bad).parent.mkdir(parents=True, exist_ok=True)
    with open(bad, "w", encoding="utf-8") as f:
        f.write("{corrupt")
    code, body = hub.get("/peak/g2sbx?account_id=%s&date=latest" % ACCT)
    assert code == 200
    assert body["reason"] == "no_data"


def test_query_missing_params_400(hub):
    for path in ("/peak/g2sbx",
                 "/peak/g2sbx?account_id=%s" % ACCT,
                 "/peak/g2sbx?date=%s" % TODAY):
        code, body = hub.get(path)
        assert code == 400, path
        assert body["ok"] is False
        assert body["reason"] == "bad_request"


def test_post_missing_fields_400(hub):
    for payload in ({}, {"account_id": ACCT}, {"account_id": ACCT, "date": TODAY},
                    {"account_id": ACCT, "date": TODAY, "peaks": []}):
        code, body = hub.post("/peak/g2sbx", payload)
        assert code == 400, payload
        assert body["reason"] == "bad_request"


def test_post_bad_json_400(hub):
    req = urllib.request.Request(hub.base + "/peak/g2sbx", data=b"{not json",
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        urllib.request.urlopen(req, timeout=5.0)
        raise AssertionError("应当抛 HTTPError")
    except urllib.error.HTTPError as e:
        assert e.code == 400
        body = json.loads(e.read().decode("utf-8"))
        assert body["reason"].startswith("bad_json")


# ---------------------------------------------------------------- 存储语义

def test_history_kept_per_date(hub, tmp_path):
    hub.post("/peak/g2sbx", _body("20261204", {"000863.SZ": 3.86}))
    hub.post("/peak/g2sbx", _body("20261205", {"000863.SZ": 4.10}))

    _, d4 = hub.get("/peak/g2sbx?account_id=%s&date=20261204" % ACCT)
    _, d5 = hub.get("/peak/g2sbx?account_id=%s&date=20261205" % ACCT)
    assert d4["peaks"]["000863.SZ"]["peak"] == pytest.approx(3.86)
    assert d5["peaks"]["000863.SZ"]["peak"] == pytest.approx(4.10)

    base = os.path.join(str(tmp_path), "peaks", "g2sbx", ACCT)
    assert sorted(os.listdir(base)) == ["20261204.json", "20261205.json"]


def test_accounts_isolated(hub):
    hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 3.86}, account_id="70180771"))
    code, body = hub.get("/peak/g2sbx?account_id=67014907&date=%s" % TODAY)
    assert code == 200
    assert body["reason"] == "no_data"


def test_path_traversal_rejected(hub):
    code, body = hub.get("/peak/g2sbx?account_id=../..&date=%s" % TODAY)
    assert code == 400
    assert body["reason"] == "bad_request"

    code, body = hub.post("/peak/g2sbx", _body("../../etc", {"000863.SZ": 1.0}))
    assert code == 400
    assert body["reason"] == "bad_request"


def test_atomic_write_leaves_no_temp_file(hub, tmp_path):
    hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 3.86}))
    base = os.path.join(str(tmp_path), "peaks", "g2sbx", ACCT)
    names = os.listdir(base)
    assert not [n for n in names if n.startswith(".peak-") or n.endswith(".tmp")], names


def test_snapshot_file_shape(hub, tmp_path):
    hub.post("/peak/g2sbx", _body(TODAY, {"000863.SZ": 3.86}))
    path = os.path.join(str(tmp_path), "peaks", "g2sbx", ACCT, TODAY + ".json")
    with open(path, "r", encoding="utf-8") as f:
        obj = json.load(f)
    assert obj["account_id"] == ACCT
    assert obj["date"] == TODAY
    assert obj["strategy"] == "Project_16_g2"
    assert obj["peaks"]["000863.SZ"]["peak"] == pytest.approx(3.86)
    assert obj["peaks"]["000863.SZ"]["asof"]


# ---------------------------------------------------------------- 不影响既有路由

def test_health_unaffected_by_peak_route(hub):
    code, body = hub.get("/health")
    assert code == 200
    assert "routes" in body
    assert body["schema"] == "p16.signal.v1"


def test_peak_route_unknown_key_still_serves(hub):
    """/peak/<任意 key> 不依赖路由注册：峰值按 key + account 隔离。"""
    code, body = hub.post("/peak/nosuchkey", _body(TODAY, {"000863.SZ": 1.0}))
    assert code == 200
    assert body["stored"] == 1


def test_signal_route_still_404_without_plan(hub):
    code, body = hub.get("/signal/g2sbx")
    assert code == 404
    assert body["ok"] is False
