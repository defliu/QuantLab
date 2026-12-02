# coding=utf-8
"""check_bridge_heartbeat 自闭环 HEART 巡检回归（2026-12-03，T-20261017-001）。

覆盖 passive / HEART 停更 / risk_sold 增量三条告警判据与「无日志 SKIP」；
全部使用临时目录里的合成日志，不读生产日志、不发飞书、不写生产状态文件。
"""
import importlib.util
import os
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
MODEL = "STRATEGY_P16_G2_SELFCONTAINED"
TAG = "P16G2I"
NAME = "G2I-sbx"


def _load_mod():
    spec = importlib.util.spec_from_file_location(
        "check_bridge_heartbeat_ut", os.path.join(P16, "check_bridge_heartbeat.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_log(client_dir, date, lines):
    d = os.path.join(client_dir, "userdata", "log")
    os.makedirs(d)
    with open(os.path.join(d, "XtClient_FormulaOutput_%s.log" % date),
              "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def _heart(ts, risk_sold=0, passive=False):
    return ("2026-12-02 {0},000 [INFO] [0x1] reqid = 0C:\\QMT\\python\\{1}.py_0001, "
            "output = [P16G2I][HEART] 2026-12-02 {0} date=20261202 pending=0 positions=3 "
            "risk_sold={2} risk_count=0 fills=0 slippage=0 passive={3}").format(
                ts, MODEL, risk_sold, passive)


def _check(mod, client_dir, now, state=None, persist=False):
    return mod.check_heartbeat(NAME, client_dir, MODEL, TAG, now,
                               state or {"version": 1, "models": {}}, persist=persist)


def test_no_log_is_skip(tmp_path):
    level, msg = _check(_load_mod(), str(tmp_path), datetime(2026, 12, 2, 10, 0, 0))
    assert level == "SKIP" and "无该模型日志" in msg


def test_passive_alerts(tmp_path):
    _write_log(str(tmp_path), "20261202", [_heart("10:00:00", passive=True)])
    level, msg = _check(_load_mod(), str(tmp_path), datetime(2026, 12, 2, 10, 0, 30))
    assert level == "ALERT" and "passive=True" in msg


def test_stale_heart_alerts(tmp_path):
    _write_log(str(tmp_path), "20261202", [_heart("09:50:00")])
    level, msg = _check(_load_mod(), str(tmp_path), datetime(2026, 12, 2, 10, 0, 0))
    assert level == "ALERT" and "停更" in msg


def test_risk_sold_delta_alerts_and_persists(tmp_path):
    _write_log(str(tmp_path), "20261202", [_heart("10:00:00", risk_sold=2)])
    state = {"version": 1, "models": {
        NAME: {"date": "20261202", "risk_sold": 0, "ts": "2026-12-02 09:40:00"}}}
    level, msg = _check(_load_mod(), str(tmp_path), datetime(2026, 12, 2, 10, 0, 5),
                        state=state, persist=True)
    assert level == "ALERT" and "risk_sold" in msg and "+2" in msg
    assert state["models"][NAME]["risk_sold"] == 2


def test_healthy_heart_is_ok(tmp_path):
    _write_log(str(tmp_path), "20261202", [_heart("09:59:30")])
    level, msg = _check(_load_mod(), str(tmp_path), datetime(2026, 12, 2, 10, 0, 0))
    assert level == "OK" and "passive=False" in msg
