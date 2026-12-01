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


_LIVE_TRADE_LOG = Path(r"D:\QuantLab\projects\Project_16_LightGBM股票大师\data\qmt_trade_log.csv")
_V13_REALIZED_BASELINE = -29359.54


def _readonly_ledger_rows(path):
    """只读版 load_trade_log_rows：不做 account_id 备份写盘（红线：不碰交易账本）。"""
    import csv as _csv
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(_csv.DictReader(f))


def test_realized_v13_against_live_main_repo_ledger(PM, monkeypatch):
    r"""对着**主仓实时账本**复算 V1.3 已实现，必须命中 -29,359.54（±1 元）。

    ★ 二轮评审：worktree 里的 `data/qmt_trade_log.csv` 是 git 跟踪的旧快照
      （144 数据行），主仓那份才是实时账本（194 数据行）。在 worktree 直接跑
      `_realized_v13()` 会得到 -16,295.08 而不是基准 -29,359.54，且不会报错——
      所以这里显式把账本指到主仓，并断言数值，**不许静默通过**。
    CI 无 `D:\QuantLab`，此时 skip；本机路径存在时必须真实断言。
    """
    if not _LIVE_TRADE_LOG.exists():
        pytest.skip("主仓实时账本不存在（非本机环境）：%s" % _LIVE_TRADE_LOG)
    import strategy_capital as SC
    monkeypatch.setattr(SC.C, "TRADE_LOG", str(_LIVE_TRADE_LOG))
    monkeypatch.setattr(SC.C, "load_trade_log_rows",
                        lambda: _readonly_ledger_rows(str(_LIVE_TRADE_LOG)))
    got, err = PM._realized_v13()
    assert err == "", "已实现不可得（%s），不得静默通过" % err
    assert got is not None, "已实现返回 None，不得静默通过"
    assert abs(got - _V13_REALIZED_BASELINE) <= 1.0, (
        "V1.3 已实现实测 %r，与基准 %r 偏差 > 1 元；"
        "账本=%s（worktree 旧账本会得到 -16295.08）" % (got, _V13_REALIZED_BASELINE, _LIVE_TRADE_LOG))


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


def test_tag_vs_build_same_day_later_build_is_not_stale(CL):
    """当天更晚部署（沙箱壳 SBX 09:40）不是 stale——二轮评审纠的误报。"""
    txt, stale = CL._tag_vs_build_line("20261201-094043", "20261201-073314")
    assert stale is False
    assert "[STALE]" not in txt
    assert "同日构建" in txt
    assert "20261201-094043" in txt and "20261201-073314" in txt


def test_tag_vs_build_same_day_earlier_time_is_not_stale(CL):
    """同日但更早时刻（如盘中重建）也只算同日构建，不标 STALE。"""
    txt, stale = CL._tag_vs_build_line("20261201-011500", "20261201-073314")
    assert stale is False and "[STALE]" not in txt and "同日构建" in txt


def test_tag_vs_build_running_date_earlier_is_stale(CL):
    """运行 TAG 日期早于当日构建日期才标 STALE（主号 20261117）。"""
    txt, stale = CL._tag_vs_build_line("20261117-162810", "20261201-073314")
    assert stale is True and "[STALE]" in txt
    assert "20261117-162810" in txt and "20261201-073314" in txt


def test_tag_vs_build_malformed_tag_does_not_raise(CL):
    """TAG 格式异常不抛错；解析不出日期时退回全等比较并提示 STALE。"""
    txt, stale = CL._tag_vs_build_line("weird", "20261201-073314")
    assert stale is True and "[STALE]" in txt
    txt, stale = CL._tag_vs_build_line("20261117-162810", "not-a-tag")
    assert stale is True and "[STALE]" in txt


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
