# coding=utf-8
"""P16 盘后复盘卡片口径回归（2026-12-01）。

覆盖三处口径缺陷：
  1. 资金池 = 本金 + 已实现 + 浮动（此前漏算已实现，V1.3 虚高 2.9 万）；
     已实现取不到时必须留空并注明原因，**不得回退 0.0**。
  2. 计划落盘前的 `REJECT fetch ... 404` 属设计内等待，不算「取信号失败」。
  3. 运行态 TAG 需与「当日构建」对照，不一致标 `[STALE]` 但只提示不部署。

不读生产账本、不连 QMT：账本/构建记录全部用 tmp_path 构造或 monkeypatch。
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
P16 = ROOT / "projects" / "Project_16_LightGBM股票大师"


def _load(name):
    if str(P16) not in sys.path:
        sys.path.insert(0, str(P16))
    spec = importlib.util.spec_from_file_location(name, P16 / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules[name] = mod
    return mod


@pytest.fixture(scope="module")
def PM():
    return _load("push_strategy_metrics_card")


@pytest.fixture(scope="module")
def CL():
    return _load("p16_close_report")


def _rows(*recs):
    cols = ("time", "account_id", "code", "side", "vol", "price", "order_id", "remark", "reason")
    return [dict(zip(cols, r)) for r in recs]


# ---------------------------------------------------------------- 缺陷一：已实现

def test_fifo_realized_uses_fees_and_net_proceeds(PM):
    buy_fee = lambda amt, code: 5.0
    sell_fee = lambda amt, code: 5.0 + amt * 0.0005
    rows = _rows(("2026-11-01 09:31:00", "67014907", "000001.SZ", "BUY", "100", "20", "1", "", ""),
                 ("2026-11-02 09:31:00", "67014907", "000001.SZ", "SELL", "100", "22", "2", "", ""))
    assert PM._fifo_realized(rows, set(), buy_fee, sell_fee) == pytest.approx(188.9)


def test_fifo_realized_without_fees(PM):
    rows = _rows(("2026-11-01 09:31:00", "", "000001.SZ", "BUY", "100", "20", "", "", ""),
                 ("2026-11-02 09:31:00", "", "000001.SZ", "SELL", "100", "22", "", "", ""))
    assert PM._fifo_realized(rows, set(), lambda a, c: 0.0, lambda a, c: 0.0) == pytest.approx(200.0)


def test_fifo_realized_skips_excluded_codes(PM):
    rows = _rows(("2026-11-01 09:31:00", "", "300684.SZ", "BUY", "100", "20", "", "", ""),
                 ("2026-11-02 09:31:00", "", "300684.SZ", "SELL", "100", "40", "", "", ""))
    assert PM._fifo_realized(rows, {"300684.SZ"}, lambda a, c: 0.0, lambda a, c: 0.0) == 0.0


def test_fifo_realized_zero_price_sell_consumes_lot(PM):
    """price=0 的 SELL 不算盈亏，但必须消耗最早成本层（否则后续配对错层）。"""
    rows = _rows(("2026-11-01 09:31:00", "", "000001.SZ", "BUY", "100", "20", "", "", ""),
                 ("2026-11-02 09:31:00", "", "000001.SZ", "SELL", "100", "0", "", "", ""),
                 ("2026-11-03 09:31:00", "", "000001.SZ", "BUY", "100", "20", "", "", ""),
                 ("2026-11-04 09:31:00", "", "000001.SZ", "SELL", "100", "25", "", "", ""))
    assert PM._fifo_realized(rows, set(), lambda a, c: 0.0, lambda a, c: 0.0) == pytest.approx(500.0)


def test_read_ledger_rows_parses_g2_column_order(PM, tmp_path):
    p = tmp_path / "g2_trade_log.csv"
    p.write_text(
        "time,account_id,code,side,vol,price,order_id,remark,reason\n"
        "2026-11-01 09:31:00,67014907,600160.SH,BUY,1000,10,1,,\n"
        "2026-11-02 09:31:00,67014907,600160.SH,SELL,1000,11,2,,\n",
        encoding="utf-8")
    rows, err = PM._read_ledger_rows(str(p))
    assert err == "" and len(rows) == 2
    assert rows[0]["code"] == "600160.SH" and rows[0]["side"] == "BUY"
    assert PM._fifo_realized(rows, set(), lambda a, c: 0.0, lambda a, c: 0.0) == pytest.approx(1000.0)


def test_read_ledger_rows_missing_reports_reason(PM, tmp_path):
    rows, err = PM._read_ledger_rows(str(tmp_path / "nope.csv"))
    assert rows is None and "不存在" in err


def test_realized_v13_delegates_to_strategy_capital(PM, monkeypatch):
    """V1.3 必须调项目唯一权威口径，不许另写 FIFO。"""
    import strategy_capital as SC
    monkeypatch.setattr(SC, "calc_realized", lambda: -29359.54)
    assert PM._realized_for("V13X") == (-29359.54, "")
    assert "SC.calc_realized()" in (P16 / "push_strategy_metrics_card.py").read_text(encoding="utf-8")


def test_load_exec_shell_capital_includes_realized(PM, monkeypatch):
    monkeypatch.setattr(PM, "_ledger_positions",
                        lambda path: {"600160.SH": {"vol": 500, "cost": 20.0}})
    monkeypatch.setattr(PM, "_latest_close", lambda codes: {"600160.SH": (22.0, "2026-11-30")})
    monkeypatch.setattr(PM, "_ledger_fills", lambda path, date: [])
    s = PM._load_exec_shell("20261201", {"log": {}}, "V13X", "V1.3 执行壳", "V13X", "ledger.csv",
                            realized_loader=lambda short: (-29359.54, ""))
    assert s["realized"] == -29359.54
    assert s["float"] == pytest.approx(1000.0)
    assert s["capital"] == pytest.approx(71640.46)


def test_load_exec_shell_missing_realized_never_falls_back_to_zero(PM, monkeypatch):
    monkeypatch.setattr(PM, "_ledger_positions",
                        lambda path: {"600160.SH": {"vol": 500, "cost": 20.0}})
    monkeypatch.setattr(PM, "_latest_close", lambda codes: {"600160.SH": (22.0, "2026-11-30")})
    monkeypatch.setattr(PM, "_ledger_fills", lambda path, date: [])
    s = PM._load_exec_shell("20261201", {"log": {}}, "G2X", "G2 执行壳", "G2X", "ledger.csv",
                            realized_loader=lambda short: (None, "G2 账本不存在"))
    assert s["realized"] is None
    assert s["capital"] is None
    assert s["realized_note"] == "G2 账本不存在"


def test_load_exec_shell_loader_exception_is_reported(PM, monkeypatch):
    monkeypatch.setattr(PM, "_ledger_positions", lambda path: {})
    monkeypatch.setattr(PM, "_latest_close", lambda codes: {})
    monkeypatch.setattr(PM, "_ledger_fills", lambda path, date: [])

    def boom(short):
        raise RuntimeError("账本被锁")

    s = PM._load_exec_shell("20261201", {"log": {}}, "G2X", "G2 执行壳", "G2X", None,
                            realized_loader=boom)
    assert s["capital"] is None and s["realized"] is None
    assert "账本被锁" in s["realized_note"]


def test_metrics_text_renders_reason_not_zero(PM):
    s = {"name": "G2 执行壳", "short": "G2X", "capital": None, "realized": None,
         "realized_note": "G2 账本不存在", "float": 0.0, "hold": 0, "buy": 0, "sell": 0}
    txt = "\n".join(PM.metrics_text_lines([s]))
    assert "已实现 —（G2 账本不存在）" in txt
    assert "已实现 +0.00" not in txt and "已实现 0.00" not in txt


def test_card_source_has_no_hardcoded_zero_realized():
    src = (P16 / "push_strategy_metrics_card.py").read_text(encoding="utf-8")
    assert '"realized": 0.0' not in src


# ------------------------------------------------------- 缺陷二：计划前等待 vs 失败

_PRE = ("REJECT", "fetch: fetch_error:HTTP Error 404: Not Found", "2026-12-01 09:35:00")
_POST = ("REJECT", "fetch: fetch_error:HTTP Error 404: Not Found", "2026-12-01 09:45:00")
_OTHER = ("REJECT", "fetch: schema invalid", "2026-12-01 09:35:00")


def test_split_reject_before_plan_counts_as_wait(CL):
    wait, fail, kept = CL._split_reject([_PRE, _PRE], "2026-12-01 09:40:08")
    assert (wait, fail) == (2, 0)
    assert kept == []


def test_split_reject_after_plan_counts_as_failure(CL):
    wait, fail, kept = CL._split_reject([_POST, _POST], "2026-12-01 09:40:08")
    assert (wait, fail) == (0, 2)
    assert kept == []


def test_split_reject_non_404_is_failure_even_before_plan(CL):
    wait, fail, _ = CL._split_reject([_OTHER], "2026-12-01 09:40:08")
    assert (wait, fail) == (0, 1)


def test_split_reject_without_plan_mtime_is_failure(CL):
    """计划文件缺失时无法区分，全部按失败计并留痕。"""
    wait, fail, _ = CL._split_reject([_PRE], "")
    assert (wait, fail) == (0, 1)


def test_split_reject_keeps_non_reject_events(CL):
    fill = ("FILL", "600160.SH 500@22.00", "2026-12-01 09:55:00")
    wait, fail, kept = CL._split_reject([_PRE, fill], "2026-12-01 09:40:08")
    assert (wait, fail) == (1, 0)
    assert kept == [fill]


def test_plan_mtime_missing_returns_empty(CL, tmp_path):
    assert CL._plan_mtime(str(tmp_path / "nope.json")) == ""
    p = tmp_path / "p.plan.json"
    p.write_text("{}", encoding="utf-8")
    assert len(CL._plan_mtime(str(p))) == 19


# --------------------------------------------------- 缺陷三：运行态 TAG vs 当日构建

def test_today_build_tag_pass(CL, tmp_path, monkeypatch):
    p = tmp_path / "latest.json"
    p.write_text(json.dumps({"deploy": {"result": "PASS", "tag": "20261201-073314",
                                        "model": "STRATEGY_P16_G2_SELFCONTAINED",
                                        "dry_run": False}}), encoding="utf-8")
    monkeypatch.setattr(CL, "NIGHTLY_LATEST", str(p))
    assert CL._today_build_tag() == ("20261201-073314", "STRATEGY_P16_G2_SELFCONTAINED", "")


def test_today_build_tag_failed_or_dry_run(CL, tmp_path, monkeypatch):
    p = tmp_path / "latest.json"
    p.write_text(json.dumps({"deploy": {"result": "FAIL", "tag": "20261201-073314"}}),
                 encoding="utf-8")
    monkeypatch.setattr(CL, "NIGHTLY_LATEST", str(p))
    tag, _, err = CL._today_build_tag()
    assert tag is None and "非 PASS" in err

    p.write_text(json.dumps({"deploy": {"result": "PASS", "tag": "20261201-073314",
                                        "dry_run": True}}), encoding="utf-8")
    tag, _, err = CL._today_build_tag()
    assert tag is None and "演练" in err


def test_today_build_tag_missing_file(CL, tmp_path, monkeypatch):
    monkeypatch.setattr(CL, "NIGHTLY_LATEST", str(tmp_path / "nope.json"))
    tag, _, err = CL._today_build_tag()
    assert tag is None and "缺失" in err


def test_tag_vs_build_marks_stale(CL):
    txt, stale = CL._tag_vs_build_line("20261117-162810", "20261201-073314")
    assert stale is True
    assert "[STALE]" in txt
    assert "20261117-162810" in txt and "20261201-073314" in txt


def test_tag_vs_build_same_tag(CL):
    txt, stale = CL._tag_vs_build_line("20261201-073314", "20261201-073314")
    assert stale is False and "[STALE]" not in txt


def test_tag_vs_build_unknown_build(CL):
    txt, stale = CL._tag_vs_build_line("20261117-162810", None)
    assert stale is False and "未知" in txt


def test_stale_tag_is_hint_only_not_problem():
    """运行 ≠ 当日构建只提示，不得写进 problems（不触发重启/部署）。"""
    src = (P16 / "p16_close_report.py").read_text(encoding="utf-8")
    start = src.index("_vs_txt, _vs_stale = _tag_vs_build_line")
    end = src.index('if r["status"] == "STALE":', start)
    assert "problems.append" not in src[start:end]
    assert "_vs_stale" in src[start:end]
