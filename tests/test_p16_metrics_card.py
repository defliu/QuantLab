# coding: utf-8
"""各策略经营指标独立卡回归（T-20261201-003，纯离线合成日志）。

钉住三件事：
  1) qmt_account_metrics 能解析沙箱全内置壳（G2I）的 [POOL]/[HOLD]/[FILL] 行，
     且 POS 快照按 code 去重（旧实现逐行累加，G2X/V13X 报 11 只、真值 5 只）。
  2) push_strategy_metrics_card._load_selfcontained 从日志归集 G2I 资金池/持仓/
     成交，缺口径（已实现）如实留 None，绝不臆造 0。
  3) 卡片把 G2I 计入现役合计，停更条目单列「未计入合计」；盘后复盘 main() 不再
     调用 _metrics_section_lines（两张卡字段不重复）。

不读真实 QMT 日志、不推卡、不写生产档。
"""
import importlib.util
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(PROJECT, filename))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


QAM = _load("qam_metrics_card_test", "qmt_account_metrics.py")
PM = _load("pm_metrics_card_test", "push_strategy_metrics_card.py")

DATE = "20261201"


def _info(ts, output, model="STRATEGY_P16_G2_SELFCONTAINED"):
    return ("%s,123 [INFO] [0x00000001] reqid = "
            "0D:/QMT交易端模拟/python/%s.py_0003007, "
            "output = %s" % (ts, model, output))


def _write_log(tmp_path, lines):
    p = tmp_path / ("XtClient_FormulaOutput_%s.log" % DATE)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(tmp_path)


def test_hold_regex_accepts_n_mmss_fragment():
    for frag in ("n=32:45", "n:59:08"):
        txt = ("[P16G2I][HOLD] 2026-12-01 14:59:08 %s n=3 "
               "000863.SZ=9500@3.308 300633.SZ=1800@17.472 "
               "603458.SH=3600@8.254" % frag)
        m = QAM._RE_HOLD.search(txt)
        assert m is not None, frag
        assert m.group(1) == "3"


def test_parse_formula_log_collects_g2i_pool_hold_fill(tmp_path):
    log_dir = _write_log(tmp_path, [
        _info("2026-12-01 14:59:08",
              "[P16G2I][POOL] key=p16_g2_selfcontained_sbx capital=100000 "
              "snap=100000 account=70180771"),
        _info("2026-12-01 14:59:08",
              "[P16G2I][HOLD] 2026-12-01 14:59:08 n:59:08 n=3 "
              "000863.SZ=9500@3.308 300633.SZ=1800@17.472 603458.SH=3600@8.254"),
        _info("2026-12-01 10:01:00",
              "[P16G2I][FILL] 20261201 P16_20261201_0001 000863.SZ SELL "
              "vol=200 px=3.4100 remark=P16_20261201_0001 status=FILLED"),
        _info("2026-12-01 10:02:00",
              "[P16G2I][FILL] 20261201 P16_20261201_0002 603458.SH SELL "
              "vol=200 px=8.8700 remark=P16_20261201_0002 status=FILLED"),
    ])
    one = QAM.parse_formula_log(DATE, log_dir)
    assert one["pools"]["G2I"]["capital"] == 100000.0
    assert one["pools"]["G2I"]["account"] == "70180771"
    assert one["holds"]["G2I"]["n"] == 3
    assert len(one["holds"]["G2I"]["items"]) == 3
    fills = one["fills"]["G2I"]
    assert [(f["action"], f["code"], f["vol"]) for f in fills] == [
        ("SELL", "000863.SZ", 200), ("SELL", "603458.SH", 200)]
    assert fills[0]["price"] == pytest.approx(3.41)


def test_pos_snapshot_dedup_and_zero_vol(tmp_path):
    log_dir = _write_log(tmp_path, [
        _info("2026-12-01 09:40:00",
              "[P16SIG][EXEC] POS 000001.SZ vol=1000 can=1000 cost=10.00\n"
              "[P16SIG][EXEC] POS 000002.SZ vol=2000 can=2000 cost=20.00",
              model="STRATEGY_P16_G2_EXEC"),
        _info("2026-12-01 09:45:00",
              "[P16SIG][EXEC] POS 000001.SZ vol=1000 can=1000 cost=10.00\n"
              "[P16SIG][EXEC] POS 000002.SZ vol=2000 can=2000 cost=20.00",
              model="STRATEGY_P16_G2_EXEC"),
        _info("2026-12-01 14:50:00",
              "[P16SIG][EXEC] POS 000001.SZ vol=1000 can=1000 cost=10.00\n"
              "[P16SIG][EXEC] POS 000002.SZ vol=0 can=0 cost=20.00",
              model="STRATEGY_P16_G2_EXEC"),
    ])
    one = QAM.parse_formula_log(DATE, log_dir)
    hold = one["holds"]["G2X"]
    assert hold["n"] == 1
    assert [i["code"] for i in hold["items"]] == ["000001.SZ"]
    assert "_by_code" not in hold

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    log_dir2 = _write_log(empty_dir, [
        _info("2026-12-01 09:40:00",
              "[P16SIG][EXEC] POS 000001.SZ vol=1000 can=1000 cost=10.00",
              model="STRATEGY_P16_G2_EXEC"),
        _info("2026-12-01 15:00:00", "[P16SIG][EXEC] POS n=0 -",
              model="STRATEGY_P16_G2_EXEC"),
    ])
    one2 = QAM.parse_formula_log(DATE, log_dir2)
    assert one2["holds"]["G2X"]["n"] == 0
    assert one2["holds"]["G2X"]["items"] == []


def _m_from_log(tmp_path):
    log_dir = _write_log(tmp_path, [
        _info("2026-12-01 14:59:08",
              "[P16G2I][POOL] key=p16_g2_selfcontained_sbx capital=100000 "
              "snap=100000 account=70180771"),
        _info("2026-12-01 14:59:08",
              "[P16G2I][HOLD] 2026-12-01 14:59:08 n:59:08 n=3 "
              "000863.SZ=9500@3.308 300633.SZ=1800@17.472 603458.SH=3600@8.254"),
        _info("2026-12-01 10:01:00",
              "[P16G2I][FILL] 20261201 P16_20261201_0001 000863.SZ SELL "
              "vol=200 px=3.4100 status=FILLED"),
        _info("2026-12-01 10:02:00",
              "[P16G2I][FILL] 20261201 P16_20261201_0002 603458.SH SELL "
              "vol=200 px=8.8700 status=FILLED"),
    ])
    log = QAM.parse_formula_log(DATE, log_dir)
    return {"log": log, "strategies": {}}


def test_load_selfcontained_from_log(tmp_path, monkeypatch):
    m = _m_from_log(tmp_path)
    monkeypatch.setattr(PM, "_latest_close", lambda codes: {
        "000863.SZ": (3.50, "2026-12-01"),
        "300633.SZ": (18.00, "2026-12-01"),
        "603458.SH": (9.00, "2026-12-01"),
    })
    s = PM._load_selfcontained(DATE, m)
    assert s["short"] == "G2I"
    assert s["capital"] == 100000.0
    assert s["capital_basis"] == "fixed"
    assert s["hold"] == 3
    assert (s["buy"], s["sell"]) == (0, 2)
    assert len(s["fills"]) == 2
    assert s["realized"] is None
    assert s["data_gap"] is None
    # 浮动 = Σ vol×收盘 − Σ vol×成本，缺价不臆造 0
    expect = (9500 * 3.50 + 1800 * 18.00 + 3600 * 9.00) - (
        9500 * 3.308 + 1800 * 17.472 + 3600 * 8.254)
    assert s["float"] == pytest.approx(round(expect, 2))
    assert "固定" in s["version_slice"] or "全内置" in s["version_slice"]


def test_load_selfcontained_reports_gap_without_pool():
    m = {"log": {"holds": {}, "fills": {}, "pools": {}}, "strategies": {}}
    s = PM._load_selfcontained(DATE, m)
    assert s["capital"] is None
    assert s["data_gap"]
    assert s["realized"] is None


def _strat(short, name, capital, hold=0, sell=0, stale=False, basis=None):
    return {
        "name": name, "short": short, "channel": "测试",
        "capital": capital, "capital_basis": basis, "realized": None,
        "float": None, "mv": None, "hold": hold, "buy": 0, "sell": sell,
        "fills": [], "heartbeat": "", "build": "", "version_slice": "测试口径",
        "stale": stale, "data_src": "测试", "asof": "2026-12-01 14:59:08",
    }


def _card_text(card):
    """递归取卡片所有 content（策略块是 interactive_container，content 在内层）。"""
    out = []

    def walk(node):
        if isinstance(node, dict):
            c = node.get("content")
            if isinstance(c, str):
                out.append(c)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(card)
    return "\n".join(out)


def test_build_card_counts_g2i_and_lists_excluded():
    strategies = [
        _strat("V13X", "Project_16 V1.3", 100000.0, hold=2, sell=1),
        _strat("G2X", "G2 执行壳", 100000.0, hold=3, sell=1),
        _strat("G2I", "G2 全内置(沙箱)", 100000.0, hold=3, sell=2,
               basis="fixed"),
        _strat("ENSI", "融合内产版", 93501.0, stale=True),
    ]
    card = PM._build_card(strategies, DATE)
    text = _card_text(card)
    assert card["header"]["title"]["content"] == "各策略经营指标 · 2026-12-01"
    assert "已部署 **3** 个策略" in text
    assert "¥300,000" in text
    assert "G2 全内置(沙箱)" in text
    assert "—（固定基数）" in text
    assert "未计入合计（停更/未部署）" in text
    assert "融合内产版" in text
    # 现役条目块按顺序出现，停更条目只在「未计入合计」分区
    dep_text = text.split("未计入合计（停更/未部署）")[0]
    assert "融合内产版" not in dep_text


def test_close_report_no_longer_renders_metrics_section():
    src = open(os.path.join(PROJECT, "p16_close_report.py"),
               encoding="utf-8").read()
    assert "lines.extend(_metrics_section_lines())" not in src
    assert "已迁出至独立卡 16:55" in src


def test_metrics_text_lines_marks_fixed_pool():
    strategies = [
        _strat("V13X", "Project_16 V1.3", 100000.0, hold=2),
        _strat("G2X", "G2 执行壳", 100000.0, hold=3),
        _strat("G2I", "G2 全内置(沙箱)", 100000.0, hold=3, basis="fixed"),
    ]
    lines = PM.metrics_text_lines(strategies)
    text = "\n".join(lines)
    assert "现役三壳 G2X/V13X/G2I" in text
    assert "—（固定基数）" in text
    assert "¥300,000" in text


def test_fixed_pool_float_enters_aggregate():
    """G2I 固定池的浮动必须计入综合累计，不能被当成 0 收益吞掉。"""
    strategies = [
        _strat("V13X", "Project_16 V1.3", 99500.0),
        _strat("G2X", "G2 执行壳", 99800.0),
        dict(_strat("G2I", "G2 全内置(沙箱)", 100000.0, basis="fixed"),
             float=3433.0),
    ]
    assert PM._equity(strategies[0]) == 99500.0
    assert PM._equity(strategies[2]) == 103433.0
    card = PM._build_card(strategies, DATE)
    text = _card_text(card)
    # (99,500 + 99,800 + 103,433) / 300,000 - 1 = +0.91%
    assert "+0.91%" in text
    # 固定池按 0 计才会得到 -0.23%，必须是前者
    assert "-0.23%" not in text


def test_collect_strategies_has_single_v13_active_entry(monkeypatch):
    """V1.3 只允许以 V13X 现役身份出现一次（2026-12-02 重复条目修复）。

    卡片曾同时出现「V1.3 执行壳」（V13X 账本口径）与「Project_16 V1.3」
    （_load_v13 读旧 strategy_capital.json），同一策略两个数字。现在
    collect_strategies 不再装配 _load_v13；这里用桩证明它确实没被调用，
    且 V13X 条目仍是现役、不被标 stale。
    """
    def _boom(*a, **k):
        raise AssertionError("collect_strategies 不得再调用 _load_v13（V1.3 只由 V13X 代表）")

    monkeypatch.setattr(PM, "_load_v13", _boom)
    monkeypatch.setattr(PM, "_load_exec_shell", lambda date, m, tag, name, short,
                        ledger, note="": _strat(short, name, 100000.0, hold=2))
    monkeypatch.setattr(PM, "_load_v2", lambda date, mets=None: _strat(
        "价值小盘V2", "价值小盘V2", None))
    monkeypatch.setattr(PM, "_load_selfcontained", lambda date, m, **k: _strat(
        "G2I", "G2 全内置(沙箱)", 100000.0, basis="fixed"))
    monkeypatch.setattr(PM, "_load_bridge", lambda *a, **k: _strat(
        "ENSI", "融合内产版", 93501.0))

    out = PM.collect_strategies(DATE, m={})
    shorts = [s.get("short") for s in out]
    assert "V1.3" not in shorts
    assert shorts.count("V13X") == 1
    assert "V1.3" not in PM._build_card(out, DATE)["header"]["subtitle"]["content"]

    v13x = [s for s in out if s.get("short") == "V13X"]
    assert len(v13x) == 1 and not v13x[0].get("stale")

    # 明细里 V1.3 相关现役条目有且仅有一条，且进现役合计
    text = _card_text(PM._build_card(out, DATE))
    dep_text = text.split("未计入合计（停更/未部署）")[0]
    assert dep_text.count("V1.3 执行壳") == 1
    assert "Project_16 V1.3" not in text
    assert "已部署 **3** 个策略" in text

    lines = "\n".join(PM.metrics_text_lines(out))
    assert "Project_16 V1.3" not in lines
    assert "已部署 3 个策略" in lines
