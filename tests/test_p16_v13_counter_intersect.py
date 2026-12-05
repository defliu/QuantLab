# coding=utf-8
"""V1.3 账本持仓 ∩ 柜台持仓 求交集回归（T-20261204-001 / W28）。

背景（2026-12-04 实况）：`data/rebalance_v13/rebalance_v13_20261204.plan.json` 里 4 条
`SELL reason=MATURE`（603165.SH 3400 / 603558.SH 2300 / 600546.SH 2400 / 600489.SH 1300）
在 QMT 主号柜台一股都没有，`stop_watch` 也照样下发 `armed=true`。根因：本脚本只认
`data/qmt_trade_log.csv` 一份账本、从不与柜台对账，而该账本 2026-12-02 18:07:59 被
一次 `git reset` 回滚到 11-08 版，11-09~11-30 的 49 笔真实成交（含这 4 只的 SELL）丢失。

本用例只测纯函数口径，**不读生产账本、不连 QMT、不写任何文件**：
  - `C.load_trade_log_rows` 用 monkeypatch 注入内存成交序列；
  - 柜台持仓通过 `counter=` 参数直接注入（跳过 `_counter_positions` 读盘）。

覆盖 5 类场景（任务书要求）：
  1. 幽灵腿被剔除（账本有、柜台无）
  2. 真实腿保留（两边都有）
  3. 账本为空
  4. 柜台为空
  5. 两者都有但不一致（含「柜台有账本无」的反方向漏记）
另加：开关一键退回纯账本口径、柜台读不到时 fail-safe 保留原样（查不到 ≠ 空仓）。

2026-12-05（T-20261205-003 / W35）补：柜台侧**口径**修正。原实现读 `accounts`（账号级，
G2 + V1.3 之和），把 G2 的 301120.SZ / 603045.SH / 603681.SH 误报成「V13 漏记」。
现按优先级取：① `accounts − 其他策略账本(as-of)`（柜台真值且策略级）→ ② `strategies`
（账本回放，兜底）→ ③ `accounts` 原样（旧口径）。新增 7 例覆盖相减/截断/降级。
"""
import importlib.util
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
P16 = ROOT / "projects" / "Project_16_LightGBM股票大师"
SOURCE = P16 / "rebalance_daily.py"

TODAY = date(2026, 12, 4)
ACCOUNT = "67014907"


@pytest.fixture(scope="module")
def rd():
    """加载 rebalance_daily 模块（不执行 main）。

    该模块用裸 `import qmt_config as C` 等同目录模块，加载前必须把 P16 目录放进
    sys.path（与生产 `cd <P16>` 后执行同效）。
    """
    p16 = str(P16)
    if p16 not in sys.path:
        sys.path.insert(0, p16)
    spec = importlib.util.spec_from_file_location("p16_rd_counter_gate", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _row(time_s, code, side, vol, price):
    """构造一行账本记录（字段与 qmt_config.TRADE_LOG_FIELDS 对齐）。"""
    return {
        "time": time_s, "code": code, "side": side, "vol": str(vol),
        "price": str(price), "score": "", "order_id": "src=test|sid=00000000",
        "account_id": ACCOUNT,
    }


def _counter(**kw):
    """构造柜台持仓 {code: {"vol","can","cost"}}。"""
    return {c: {"vol": int(v[0]), "can": int(v[1]), "cost": float(v[2])}
            for c, v in kw.items()}


@pytest.fixture
def patch_ledger(rd, monkeypatch):
    """把账本读入口替换成内存序列。"""
    def _apply(rows):
        monkeypatch.setattr(rd.C, "load_trade_log_rows", lambda: list(rows))
        rd._COUNTER_CACHE.clear()
        return rows
    return _apply


@pytest.fixture
def patch_counter(rd, monkeypatch):
    """把柜台持仓读入口替换成内存快照（避免测试依赖磁盘存档与当日日期）。"""
    def _apply(pos, found=True, ts="2026-12-04 14:30:00", err="", date_s="20261204"):
        payload = dict(pos)
        meta = {"found": found, "source": "positions_qmt_archive",
                "ts": ts, "err": err, "date": date_s}

        def _fake(today_d):
            return ({k: dict(v) for k, v in payload.items()}, dict(meta))

        monkeypatch.setattr(rd, "_counter_positions_read", _fake)
        rd._COUNTER_CACHE.clear()
        return payload
    return _apply


# 2026-11-04/05 买入、11-10~11-12 卖光的 4 只幽灵 + 2026-12-03 买入的 1 只真实腿
# 卖出量与 bak_hub_20261113 一致：603165 2100+1000+300=3400、603558 1200+900+1000+400=3500、
# 600546 1000+1400=2400、600489 600+700=1300 —— 四只全部清零。
LEDGER_WITH_GHOSTS = [
    _row("2026-11-04 09:46:11", "603165.SH", "BUY", 3400, 11.79),
    _row("2026-11-04 09:46:11", "603558.SH", "BUY", 3500, 11.52),
    _row("2026-11-05 09:46:08", "600546.SH", "BUY", 2400, 11.2),
    _row("2026-11-05 09:46:08", "603558.SH", "SELL", 1200, 11.61),
    _row("2026-11-05 09:56:26", "600489.SH", "BUY", 1300, 20.97),
    _row("2026-11-10 09:46:06", "600489.SH", "SELL", 600, 21.65),
    _row("2026-11-10 09:46:06", "600546.SH", "SELL", 1000, 11.18),
    _row("2026-11-10 09:46:06", "603165.SH", "SELL", 2100, 11.8),
    _row("2026-11-10 09:46:06", "603558.SH", "SELL", 900, 11.43),
    _row("2026-11-11 09:46:06", "603165.SH", "SELL", 1000, 11.82),
    _row("2026-11-11 09:46:06", "603165.SH", "SELL", 300, 11.81),
    _row("2026-11-11 09:46:06", "603558.SH", "SELL", 1000, 11.35),
    _row("2026-11-11 09:46:06", "603558.SH", "SELL", 400, 11.35),
    _row("2026-11-12 09:46:09", "600489.SH", "SELL", 700, 20.23),
    _row("2026-11-12 09:46:09", "600546.SH", "SELL", 1400, 11.0),
    _row("2026-12-03 09:46:11", "600487.SH", "BUY", 300, 43.19),
]

COUNTER_REAL = _counter(**{
    "600487.SH": (300, 300, 43.1891),
    "000657.SZ": (400, 400, 39.3372),
    "603045.SH": (1000, 1000, 30.4643),
})


# ---------------------------------------------------------------- 1. 幽灵腿剔除
def test_ghost_legs_dropped_from_stop_watch(rd, patch_ledger, capsys):
    """账本净持仓 4 只、柜台一只都没有 → stop_watch 必须为空并 FAIL-LOUD 逐条留痕。"""
    patch_ledger([
        _row("2026-11-04 09:46:11", "603165.SH", "BUY", 3400, 11.79),
        _row("2026-11-05 09:46:08", "600546.SH", "BUY", 2400, 11.2),
    ])
    out = rd._build_stop_watch_v13(
        TODAY, counter={"600487.SH": {"vol": 300, "can": 300, "cost": 43.19}},
        counter_meta={"found": True, "ts": "2026-12-03 14:31:14", "source": "test"})
    assert out == [], "柜台无持仓的票不得进入 stop_watch"
    text = capsys.readouterr().out
    assert "FAIL-LOUD][幽灵持仓] stop_watch 剔除 603165.SH" in text
    assert "FAIL-LOUD][幽灵持仓] stop_watch 剔除 600546.SH" in text
    assert "保留 0 只 / 剔除 2 只" in text


# ---------------------------------------------------------------- 2. 真实腿保留
def test_real_leg_kept(rd, patch_ledger):
    """两边都有的票必须保留，且 vol 取两者较小值（防止账本超配）。"""
    patch_ledger(LEDGER_WITH_GHOSTS)
    out = rd._build_stop_watch_v13(
        TODAY, counter=COUNTER_REAL, counter_meta={"found": True, "ts": "t"})
    codes = [w["code"] for w in out]
    assert codes == ["600487.SH"], "只有 600487.SH 两边都有（幽灵 4 只已卖光）"
    assert out[0]["vol"] == 300
    assert out[0]["buy_date"] == "20261203"
    assert out[0]["armed"] is False, "持有 1 日未满 2 日，不得 armed"


def test_real_leg_vol_clamped_to_counter(rd, patch_ledger):
    """账本净持仓 > 柜台持仓时按柜台缩量（账本被污染时不得下发超额止损腿）。"""
    patch_ledger([_row("2026-11-20 09:46:11", "600487.SH", "BUY", 5000, 43.19)])
    out = rd._build_stop_watch_v13(
        TODAY, counter={"600487.SH": {"vol": 300, "can": 300, "cost": 43.19}},
        counter_meta={"found": True, "ts": "t"})
    assert len(out) == 1 and out[0]["vol"] == 300


# ---------------------------------------------------------------- 3. 账本为空
def test_empty_ledger_returns_empty(rd, patch_ledger):
    """账本空 → 空列表（原口径不变；柜台有票也不生成腿，因为没有成本/买入日）。"""
    patch_ledger([])
    assert rd._build_stop_watch_v13(TODAY, counter=COUNTER_REAL,
                                    counter_meta={"found": True}) == []


def test_empty_ledger_reconcile_no_ghost(rd, patch_ledger, patch_counter):
    """账本推算无持仓时，main 侧对账不得把柜台票当成「幽灵」或「卖出腿」。"""
    patch_ledger([])
    patch_counter(COUNTER_REAL)
    pos, vol, sell, src, meta = rd._reconcile_positions_with_counter(
        {}, {}, {}, TODAY, "成交记录(估算)")
    assert (pos, vol, sell) == ({}, {}, {})
    assert "∩ 柜台(" in src, "src 必须留痕（可追溯本次是否做了交集）"
    assert meta["found"] is True


# ---------------------------------------------------------------- 4. 柜台为空
def test_empty_counter_keeps_ledger_failsafe(rd, patch_ledger, capsys):
    """柜台查不到（found=False）→ 原样保留账本口径，绝不因为读不到就清掉止损腿。"""
    patch_ledger(LEDGER_WITH_GHOSTS)
    out = rd._build_stop_watch_v13(
        TODAY, counter={}, counter_meta={"found": False, "err": "存档过旧"})
    assert [w["code"] for w in out] == ["600487.SH"], "账本里唯一净持仓仍要保留"
    text = capsys.readouterr().out
    assert "FAIL-LOUD][柜台] 读不到柜台持仓" in text
    assert "存档过旧" in text


def test_empty_counter_reconcile_keeps_all(rd, patch_ledger, patch_counter, capsys):
    """柜台读不到时 main 侧不得剔除任何腿（fail-safe）。"""
    patch_ledger(LEDGER_WITH_GHOSTS)
    patch_counter({}, found=False, err="存档过旧")
    pos = {"600487.SH": 0.0, "000657.SZ": 0.0}
    vol = {"600487.SH": 300, "000657.SZ": 400}
    sell = {"600487.SH": 300, "000657.SZ": 400}
    p2, v2, s2, src2, meta = rd._reconcile_positions_with_counter(
        dict(pos), dict(vol), dict(sell), TODAY, "成交记录(估算)")
    assert v2 == vol and s2 == sell, "柜台读不到时不得改动持仓"
    assert src2 == "成交记录(估算)"
    assert "FAIL-LOUD][柜台] 读不到柜台持仓" in capsys.readouterr().out


# ---------------------------------------------------------------- 5. 两者不一致
def test_inconsistent_both_sides(rd, patch_ledger, patch_counter, capsys):
    """账本 6 只 vs 柜台 12 只：4 只幽灵剔除、2 只真实保留、柜台漏记点名告警。"""
    # 用「账本被回滚」的真实形态：4 只幽灵（净持仓 >0）+ 2 只真实
    patch_ledger([
        _row("2026-11-04 09:46:11", "603165.SH", "BUY", 3400, 11.79),
        _row("2026-11-04 09:46:11", "603558.SH", "BUY", 2300, 11.52),
        _row("2026-11-05 09:46:08", "600546.SH", "BUY", 2400, 11.2),
        _row("2026-11-05 09:56:26", "600489.SH", "BUY", 1300, 20.97),
        _row("2026-12-03 09:46:11", "600487.SH", "BUY", 300, 43.19),
        _row("2026-12-03 09:46:11", "000657.SZ", "BUY", 400, 39.33),
    ])
    patch_counter(COUNTER_REAL)
    pos = {c: 0.0 for c in ("603165.SH", "603558.SH", "600546.SH",
                            "600489.SH", "600487.SH", "000657.SZ")}
    vol = {"603165.SH": 3400, "603558.SH": 2300, "600546.SH": 2400,
           "600489.SH": 1300, "600487.SH": 300, "000657.SZ": 400}
    p2, v2, s2, src2, meta = rd._reconcile_positions_with_counter(
        dict(pos), dict(vol), dict(vol), TODAY, "成交记录(估算)")
    assert sorted(v2) == ["000657.SZ", "600487.SH"], "只保留柜台也有的 2 只"
    assert "∩ 柜台(" in src2, "src 必须标明已与柜台求交（可追溯）"
    text = capsys.readouterr().out
    for code in ("600489.SH", "600546.SH", "603165.SH", "603558.SH"):
        assert "FAIL-LOUD][幽灵持仓] %s 账本净持仓" % code in text
    assert "FAIL-LOUD][账本漏记]" in text
    assert "603045.SH" in text, "柜台有账本无的票必须点名告警"
    assert "保留 2 只，剔除 4 只，柜台漏记" in text


def test_counter_smaller_vol_wins(rd, patch_ledger, patch_counter):
    """账本 5000 股 vs 柜台 300 股 → 按柜台 300 股（含 WARN 留痕）。"""
    patch_ledger([_row("2026-11-20 09:46:11", "600487.SH", "BUY", 5000, 43.19)])
    patch_counter({"600487.SH": {"vol": 300, "can": 300, "cost": 43.19}})
    p2, v2, s2, _src, _meta = rd._reconcile_positions_with_counter(
        {"600487.SH": 0.0}, {"600487.SH": 5000}, {"600487.SH": 5000},
        TODAY, "成交记录(估算)")
    assert v2 == {"600487.SH": 300}
    assert s2 == {"600487.SH": 300}


# ---------------------------------------------------------------- 开关与缓存
def test_switch_off_falls_back_to_pure_ledger(rd, patch_ledger, monkeypatch, capsys):
    """`V13_COUNTER_POS=ledger` → 一键退回旧行为（纯账本，幽灵腿照旧下发）。"""
    patch_ledger([_row("2026-11-04 09:46:11", "603165.SH", "BUY", 3400, 11.79)])
    monkeypatch.setenv(rd.COUNTER_POS_ENV, "ledger")
    assert rd._counter_pos_enabled() is False
    out = rd._build_stop_watch_v13(TODAY)
    assert [w["code"] for w in out] == ["603165.SH"], "退回后幽灵腿照旧（原口径）"
    assert "止损腿未做柜台交集" in capsys.readouterr().out


def test_switch_off_file(rd, patch_ledger, monkeypatch, tmp_path):
    """停机文件存在 → 同样退回纯账本口径（与 W16/W17 的 schedules 开关同构）。"""
    off = tmp_path / "v13_counter_pos_off"
    off.write_text("off\n", encoding="utf-8")
    monkeypatch.setattr(rd, "COUNTER_POS_OFF", str(off))
    monkeypatch.delenv(rd.COUNTER_POS_ENV, raising=False)
    assert rd._counter_pos_enabled() is False


def test_switch_default_on(rd, monkeypatch, tmp_path):
    """默认开启；环境变量 off/0/false/no 都算关闭。"""
    monkeypatch.setattr(rd, "COUNTER_POS_OFF", str(tmp_path / "nope"))
    monkeypatch.delenv(rd.COUNTER_POS_ENV, raising=False)
    assert rd._counter_pos_enabled() is True
    for v in ("off", "0", "false", "no", "LEDGER"):
        monkeypatch.setenv(rd.COUNTER_POS_ENV, v)
        assert rd._counter_pos_enabled() is False, v


def test_counter_positions_cached_per_day(rd, monkeypatch):
    """同一天内 `_counter_positions` 只读盘一次（main 对账 + stop_watch 各调一次）。"""
    calls = []

    def _fake(today_d):
        calls.append(today_d)
        return {"600487.SH": {"vol": 1, "can": 1, "cost": 1.0}}, {"found": True, "ts": "t"}

    monkeypatch.setattr(rd, "_counter_positions_read", _fake)
    rd._COUNTER_CACHE.clear()
    rd._counter_positions(TODAY)
    rd._counter_positions(TODAY)
    assert len(calls) == 1, "同日应命中缓存"
    rd._counter_positions(date(2026, 12, 5))
    assert len(calls) == 2, "跨日必须重新读"


# ---------------------------------------------------------------- 存档读取口径
def test_counter_stale_archive_treated_as_missing(rd, monkeypatch, tmp_path):
    """存档比 today 早超过 COUNTER_MAX_STALE_DAYS 天 → found=False（不当今日柜台）。"""
    real = tmp_path / "real"
    real.mkdir()
    (real / "positions_qmt_20261106.json").write_text(
        '{"accounts": {"D:\\\\国金QMT交易端模拟": {"positions": {'
        '"603165.SH": {"vol": 3400, "can": 3400, "cost": 11.79}}, "ts": "x"}}}',
        encoding="utf-8")
    monkeypatch.setattr(rd.C, "TRADE_LOG", str(tmp_path / "qmt_trade_log.csv"))
    monkeypatch.setattr(rd, "COUNTER_CLIENT", r"D:\国金QMT交易端模拟")
    rd._COUNTER_CACHE.clear()
    pos, meta = rd._counter_positions(TODAY)
    assert pos == {} and meta["found"] is False
    assert "存档过旧" in meta["err"]


def test_counter_fresh_archive_read_ok(rd, monkeypatch, tmp_path):
    """新鲜存档（当日）→ 正常读出，且 can 原样保留；source 必须标出取的是哪一档。"""
    real = tmp_path / "real"
    real.mkdir()
    (real / "positions_qmt_20261204.json").write_text(
        '{"accounts": {"D:\\\\国金QMT交易端模拟": {"positions": {'
        '"600487.SH": {"vol": 300, "can": 0, "cost": 43.19}}, "ts": "2026-12-04 14:30:00"}}}',
        encoding="utf-8")
    monkeypatch.setattr(rd.C, "TRADE_LOG", str(tmp_path / "qmt_trade_log.csv"))
    monkeypatch.setattr(rd, "COUNTER_CLIENT", r"D:\国金QMT交易端模拟")
    monkeypatch.setattr(rd, "COUNTER_OTHER_LEDGERS", [("G2", _write_g2(tmp_path, []))])
    rd._COUNTER_CACHE.clear()
    pos, meta = rd._counter_positions(TODAY)
    assert meta["found"] is True
    assert meta["source"] == "positions_qmt_archive:accounts-minus-other"
    assert pos["600487.SH"]["vol"] == 300
    assert pos["600487.SH"]["can"] == 0, "当日快照的 T+1 锁定必须保留"


# ================================================================ W35 柜台口径（三态）
def _write_g2(tmp_path, rows, name="g2_trade_log.csv"):
    """写一份 G2 账本（列序与 D:/QMT_POOL/g2_bridge/g2_trade_log.csv 一致）。

    rows: [(time, code, side, vol, price), ...]
    """
    p = tmp_path / name
    lines = ["time,account_id,code,side,vol,price,order_id,remark,reason"]
    for t, c, s, v, px in rows:
        lines.append("%s,%s,%s,%s,%s,%s,,exec:test,exec_shell" % (t, ACCOUNT, c, s, v, px))
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(p)


def _archive(tmp_path, positions, ts="2026-12-04 14:30:00",
             strategies=None, date_s="20261204"):
    """写一份持仓存档（accounts 恒为对象形态；strategies 可选，值为裸数字）。"""
    import json
    real = tmp_path / "real"
    real.mkdir(exist_ok=True)
    payload = {
        "date": date_s,
        "generated_at": ts,
        "source": "exec_shell POS self-report（FormulaOutput）",
        "found": True,
        "models": {},
        "accounts": {r"D:\国金QMT交易端模拟": {
            "account": ACCOUNT, "label": "主号", "ts": ts, "n": len(positions),
            "positions": {c: {"vol": int(v[0]), "can": int(v[1]), "cost": float(v[2])}
                          for c, v in positions.items()}}},
    }
    if strategies is not None:
        payload["strategies"] = strategies
    p = real / ("positions_qmt_%s.json" % date_s)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


@pytest.fixture
def sandbox(rd, monkeypatch, tmp_path):
    """把存档目录 / 客户端路径 / G2 账本全部指到临时目录（不碰生产）。"""
    monkeypatch.setattr(rd.C, "TRADE_LOG", str(tmp_path / "qmt_trade_log.csv"))
    monkeypatch.setattr(rd, "COUNTER_CLIENT", r"D:\国金QMT交易端模拟")
    rd._COUNTER_CACHE.clear()

    def _apply(positions, g2_rows=None, strategies=None, ts="2026-12-04 14:30:00",
               g2_path=None, date_s="20261204"):
        _archive(tmp_path, positions, ts=ts, strategies=strategies, date_s=date_s)
        if g2_path is None:
            g2_path = _write_g2(tmp_path, g2_rows or [])
        monkeypatch.setattr(rd, "COUNTER_OTHER_LEDGERS", [("G2", g2_path)])
        rd._COUNTER_CACHE.clear()
        return rd._counter_positions(TODAY)
    return _apply


def test_shared_code_subtracted_by_volume(rd, sandbox):
    """两策略同持一只票 → **按代码减量**，不是按票整只剔除。

    账号级 000657.SZ 800 = V13 400 + G2 400；减掉 G2 后本策略应为 400。
    """
    pos, meta = sandbox(
        {"000657.SZ": (800, 800, 39.33)},
        g2_rows=[("2026-12-03 09:50:10", "000657.SZ", "BUY", 400, 39.5)])
    assert meta["source"] == "positions_qmt_archive:accounts-minus-other"
    assert pos["000657.SZ"]["vol"] == 400, "同票必须减量而不是整只剔除"
    assert pos["000657.SZ"]["can"] == 400


def test_g2_fully_sold_same_day_leaves_v13_leg(rd, sandbox):
    """G2 当日先买后卖（净 0）→ 不得把 V13 同票的腿减掉。

    反例：按票剔除会把 603045.SH 误删；按净持仓减量才是对的。
    """
    pos, meta = sandbox(
        {"603045.SH": (1000, 1000, 30.46)},
        g2_rows=[("2026-12-04 09:50:11", "603045.SH", "BUY", 1000, 30.41),
                 ("2026-12-04 13:40:35", "603045.SH", "SELL", 1000, 28.33)])
    assert meta["source"] == "positions_qmt_archive:accounts-minus-other"
    assert pos["603045.SH"]["vol"] == 1000, "G2 净持仓为 0，不该减掉本策略的腿"


def test_g2_overweight_removes_code(rd, sandbox):
    """G2 持仓 ≥ 账号级 → 减到 0 或负，该票不出现在本策略口径里。"""
    pos, meta = sandbox(
        {"603681.SH": (2400, 2400, 13.24)},
        g2_rows=[("2026-12-01 09:50:11", "603681.SH", "BUY", 2400, 13.24)])
    assert meta["source"] == "positions_qmt_archive:accounts-minus-other"
    assert "603681.SH" not in pos


def test_asof_cutoff_excludes_trades_after_snapshot(rd, sandbox):
    """as-of 截断严格按快照时刻：14:30 快照不得把 15:30 的 G2 成交算进来。

    若按「当日 23:59:59」截断，G2 那笔 400 会被减掉，V13 的 400 凭空消失。
    """
    pos, meta = sandbox(
        {"600487.SH": (700, 700, 43.19)},
        g2_rows=[("2026-12-04 15:30:00", "600487.SH", "BUY", 400, 43.5)],
        ts="2026-12-04 14:30:00")
    assert pos["600487.SH"]["vol"] == 700, "快照之后的成交不得参与相减"


def test_asof_cutoff_includes_trades_before_snapshot(rd, sandbox):
    """快照时刻之前的 G2 成交必须参与相减（对照组，防止把截断写成永不过滤）。"""
    pos, meta = sandbox(
        {"600487.SH": (700, 700, 43.19)},
        g2_rows=[("2026-12-04 10:00:00", "600487.SH", "BUY", 400, 43.5)],
        ts="2026-12-04 14:30:00")
    assert pos["600487.SH"]["vol"] == 300


def test_g2_ledger_missing_falls_back_to_strategies(rd, sandbox, capsys):
    """G2 账本不可读 → 走第 2 档 strategies（账本回放）并打 WARN，不静默降级。"""
    pos, meta = sandbox(
        {"000657.SZ": (800, 800, 39.33)},
        strategies={"V1.3": {"ledger": "x", "ok": True,
                             "positions": {"000657.SZ": 400}},
                    "G2": {"ledger": "y", "ok": True, "positions": {}}},
        g2_path=str(rd.__dict__.get("_NOPE", "") or "Z:/definitely/not/here.csv"))
    assert meta["source"] == "positions_qmt_archive:strategies"
    assert pos["000657.SZ"]["vol"] == 400
    text = capsys.readouterr().out
    assert "WARN][柜台] 账号级不可用 → 退回账本级 strategies.V1.3" in text
    assert "账本残缺/被回滚时会引入幽灵腿" in text


def test_strategies_bare_numbers_parsed(rd, sandbox):
    """`strategies` 下是**裸数字**（`{"603045.SH": 1000}`），不是 {vol,can,cost} 对象。"""
    pos, meta = sandbox(
        {"999999.SZ": (1, 1, 1.0)},
        strategies={"V1.3": {"positions": {"603045.SH": 1000, "301120.SZ": "2900"}}},
        g2_path="Z:/definitely/not/here.csv")
    assert meta["source"] == "positions_qmt_archive:strategies"
    assert pos["603045.SH"] == {"vol": 1000, "can": 1000, "cost": 0.0}
    assert pos["301120.SZ"]["vol"] == 2900, "字符串形态也要能解析"


def test_no_accounts_falls_through_to_pos_log(rd, sandbox, monkeypatch):
    """存档连 accounts 都没有 → 返回空 source，交给 FormulaOutput 兜底。"""
    pos, meta = sandbox({"600487.SH": (300, 300, 43.19)})
    # 直接验证：accounts 缺失时 _counter_pos_from_payload 返回空 source
    p2, src2, _note = rd._counter_pos_from_payload({"accounts": {}}, TODAY, TODAY, "")
    assert (p2, src2) == ({}, "")


def test_ledger_net_holdings_none_when_missing(rd, tmp_path):
    """账本读不到必须返回 None（不是 {}）—— 「不可用」与「空仓」不能混淆。"""
    assert rd._ledger_net_holdings(str(tmp_path / "nope.csv"), TODAY) is None


def test_ledger_net_holdings_truncates_by_ts(rd, tmp_path):
    """`_ledger_net_holdings` 按时刻截断：cut 之后的成交不计入。"""
    p = _write_g2(tmp_path, [("2026-12-04 10:00:00", "600487.SH", "BUY", 400, 43.5),
                             ("2026-12-04 15:00:00", "600487.SH", "SELL", 400, 44.0)])
    assert rd._ledger_net_holdings(p, TODAY, "2026-12-04 14:30:00") == {"600487.SH": 400}
    assert rd._ledger_net_holdings(p, TODAY, "2026-12-04 15:30:00") == {}
