# coding=utf-8
"""`/report/g2sbx` 账本回写巡检回归（2026-12-06，W48-A）。

背景：自闭环壳把成交 POST 回 hub 后打
  `[P16G2I][REPORT] fills=1 -> {"ok": true, "appended": 1}`
hub 拒收时 body 是 `{"ok": false, "reason": ...}` 且 HTTP 仍是 200——壳只打一行日志
并下轮重试，此前没有任何脚本读它。账本没落盘 ⇒ 次日重启 hold_dates 退回构建期快照。

全部使用临时目录里的合成日志，不读生产日志、不连 hub、不发飞书。
真实样本（D:\\QMT交易端模拟\\userdata\\log\\XtClient_FormulaOutput_20261204.log:532）
只有 ok:true，故失败分支只能靠合成日志覆盖。
"""
import importlib.util
import os
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
MODEL = "STRATEGY_P16_G2_SELFCONTAINED"
TAG = "P16G2I"
NAME = "G2I-sbx"
ROUTE = "g2sbx"


def _load_mod():
    spec = importlib.util.spec_from_file_location(
        "check_bridge_heartbeat_rf", os.path.join(P16, "check_bridge_heartbeat.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_log(client_dir, date, lines):
    d = os.path.join(client_dir, "userdata", "log")
    os.makedirs(d)
    with open(os.path.join(d, "XtClient_FormulaOutput_%s.log" % date),
              "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def _report(ts, body):
    return ("2026-12-04 {0},014 [INFO] [0x1] reqid = 0D:\\QMT交易端模拟\\python\\{1}.py_00030011, "
            "output = [P16G2I][REPORT] fills=1 -> {2}").format(ts, MODEL, body)


def _check(client_dir, now):
    return _load_mod().check_report_fills(NAME, client_dir, MODEL, TAG, ROUTE, now)


NOW = datetime(2026, 12, 4, 14, 30, 0)


def test_no_log_is_skip(tmp_path):
    level, msg = _check(str(tmp_path), NOW)
    assert level == "SKIP" and "无该模型日志" in msg


def test_no_report_line_is_skip(tmp_path):
    _write_log(str(tmp_path), "20261204", [
        "2026-12-04 10:00:00,000 [INFO] [0x1] reqid = 0D:\\QMT交易端模拟\\python\\%s.py_1, "
        "output = [P16G2I][HEART] 2026-12-04 10:00:00 passive=False risk_sold=0" % MODEL])
    level, msg = _check(str(tmp_path), NOW)
    assert level == "SKIP" and "无 [P16G2I][REPORT] 回执" in msg


def test_ok_true_is_ok(tmp_path):
    _write_log(str(tmp_path), "20261204", [
        _report("09:55:54", '{"ok": true, "appended": 1, "hold_dates_added": 0}')])
    level, msg = _check(str(tmp_path), NOW)
    assert level == "OK" and "1 次全部 ok" in msg


def test_ok_false_alerts_with_consequence(tmp_path):
    _write_log(str(tmp_path), "20261204", [
        _report("09:55:54", '{"ok": false, "reason": "ledger_aborted"}')])
    level, msg = _check(str(tmp_path), NOW)
    assert level == "ALERT"
    assert "沙箱账本回写失败 1 次" in msg
    assert "下次重启 hold_dates 可能回退到快照值" in msg
    assert "hub 拒收 1 次" in msg


def test_mixed_counts_failures_and_successes(tmp_path):
    _write_log(str(tmp_path), "20261204", [
        _report("09:55:54", '{"ok": true, "appended": 1}'),
        _report("10:10:00", '{"ok": false, "reason": "account_mismatch"}'),
        _report("10:20:00", '{"ok": true, "appended": 1}'),
    ])
    level, msg = _check(str(tmp_path), NOW)
    assert level == "ALERT" and "失败 1 次" in msg and "成功 2 次" in msg


def test_report_fail_transport_counted(tmp_path):
    _write_log(str(tmp_path), "20261204", [
        "2026-12-04 10:05:00,000 [INFO] [0x1] reqid = 0D:\\QMT交易端模拟\\python\\%s.py_1, "
        "output = [P16G2I][REPORT-FAIL] pending=1 timed out（下轮重试）" % MODEL])
    level, msg = _check(str(tmp_path), NOW)
    assert level == "ALERT" and "连接失败 1 次" in msg
    assert "沙箱账本回写失败 1 次" in msg


def test_future_failure_ignored_in_replay(tmp_path):
    """干跑回放 14:30 时，收盘后的重试失败不能倒灌进盘中结论。"""
    _write_log(str(tmp_path), "20261204", [
        _report("09:55:54", '{"ok": true, "appended": 1}'),
        _report("15:40:00", '{"ok": false, "reason": "ledger_aborted"}')])
    level, msg = _check(str(tmp_path), NOW)
    assert level == "OK" and "1 次全部 ok" in msg
