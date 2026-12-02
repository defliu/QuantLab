# coding: utf-8
"""`is_trade_day.py` 2027 休市表 + `_gen_calendar()` 未来段保留（T-20261203-002）。

覆盖：
  A. 2027 春节 / 国庆 / 元旦 / 清明 / 劳动节 / 端午 / 中秋 全部判为非交易日
  B. 2027 节后首日、调休上班日（周末）判定正确
  C. `_gen_calendar()` 幂等：连跑两次结果完全一致
  D. `_gen_calendar()` 保留既有未来段（真实日期 ∪ 未来段），不会被整文件重写抹掉
  E. 未来段的脏数据过滤：周末 / 法定节假日 / 历史段注入 一律丢弃
  F. 年份未登记 HOLIDAYS 时 fail-loud 且保留（不静默丢未来段）
"""
import datetime as dt
import importlib.util
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
ITD_PATH = os.path.join(P16, "is_trade_day.py")

_spec = importlib.util.spec_from_file_location("itd_under_test", ITD_PATH)
ITD = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ITD)


def D(s):
    return dt.date.fromisoformat(s)


# ---------------------------------------------------------------- A. 2027 休市
@pytest.mark.parametrize("ds", [
    "2027-01-01", "2027-01-02", "2027-01-03",           # 元旦
    "2027-02-05", "2027-02-08", "2027-02-10", "2027-02-12", "2027-02-13",  # 春节
    "2027-04-05",                                        # 清明（周一）
    "2027-05-03", "2027-05-04", "2027-05-05",            # 劳动节（周一~周三）
    "2027-06-09",                                        # 端午（周三）
    "2027-09-15",                                        # 中秋（周三）
    "2027-10-01", "2027-10-04", "2027-10-05", "2027-10-07",  # 国庆
])
def test_2027_holidays_are_not_trade_days(ds):
    """2027 法定休市日必须判非交易日，reason 明确指出是节假日（不是兜底）。

    注意 2027-01-02/01-03/02-13 落在周末，is_trade_day 第 1 步先判周末休市，
    reason 是「周末休市」而非「法定节假日休市」——两者都算正确，故都接受。
    """
    res = ITD.is_trade_day(D(ds), set())
    assert res["is_trade_day"] is False, "%s 应休市，实际 %s" % (ds, res)
    assert res["reason"] in ("法定节假日休市", "周末休市")


@pytest.mark.parametrize("ds", [
    "2027-01-04",   # 元旦后首个工作日
    "2027-02-15",   # 春节后首个工作日（正月初九，周一）
    "2027-04-06",   # 清明后
    "2027-05-06",   # 劳动节后
    "2027-06-10",   # 端午后
    "2027-09-16",   # 中秋后
    "2027-10-08",   # 国庆后
])
def test_2027_first_day_after_holiday_is_trade_day(ds):
    res = ITD.is_trade_day(D(ds), set())
    assert res["is_trade_day"] is True, "%s 应开市，实际 %s" % (ds, res)
    assert "休市表未登记" not in res["reason"]


def test_2027_makeup_workdays_still_closed():
    """调休上班日 1/31、2/14、5/8、9/26、10/9 都是周末，A股照旧休市。"""
    for ds in ("2027-01-31", "2027-02-14", "2027-05-08", "2027-09-26", "2027-10-09"):
        res = ITD.is_trade_day(D(ds), set())
        assert res["is_trade_day"] is False, "%s 周末应休市" % ds
        assert res["reason"] == "周末休市"


def test_holidays_cover_2026_and_2027():
    assert sorted(ITD.HOLIDAYS) == ["2026", "2027"]
    assert len(ITD.HOLIDAYS["2027"]) == 29   # 3+9+3+5+1+1+7


# ---------------------------------------------------------------- C/D/E/F. _gen_calendar
class _FakeIndex:
    def __init__(self, values):
        self._v = values

    def get_level_values(self, name):
        assert name == "trade_date"
        return self._v


class _FakeFrame:
    def __init__(self, values):
        self.index = _FakeIndex(values)

    def __getitem__(self, col):
        return self.index._v


class _FakePandas:
    """替身 pandas：只实现 _gen_calendar 用到的 read_parquet。"""

    def __init__(self, main_values):
        self._main = main_values

    def read_parquet(self, path, columns=None):
        if columns == []:
            return _FakeFrame(self._main)
        return _FakeFrame(self._main)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """把 CAL_FILE / data_config / pandas 全部指到临时环境。"""
    cal = tmp_path / "ashare_trade_dates.txt"
    monkeypatch.setattr(ITD, "CAL_FILE", str(cal))
    monkeypatch.setitem(sys.modules, "data_config", type(
        "DC", (), {"MAIN_DAILY": str(tmp_path / "main.parquet"), "LIVE_DIR": str(tmp_path)})())
    real_main = ["2026-11-30", "2026-12-01", "2026-12-02"]
    monkeypatch.setitem(sys.modules, "pandas", _FakePandas(real_main))
    return cal


def _write(cal, days):
    cal.write_text("\n".join(days), encoding="utf-8")


def _read(cal):
    return [x for x in cal.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_gen_calendar_preserves_future_segment(env):
    """核心回归：既有未来段 2027-03-31 必须在重建后仍然存在（不被抹掉）。"""
    _write(env, ["2026-11-30", "2026-12-01", "2026-12-02",
                 "2026-12-03", "2026-12-04", "2027-02-15", "2027-03-31"])
    out = ITD._gen_calendar()
    lines = _read(env)
    assert lines[-1] == "2027-03-31", "未来段被抹掉了：%s" % lines[-3:]
    assert "2027-03-31" in out
    assert "2026-12-03" in lines and "2027-02-15" in lines
    assert lines == sorted(lines)
    assert len(set(lines)) == len(lines)


def test_gen_calendar_idempotent(env):
    """连跑两次结果完全一致（幂等）。"""
    _write(env, ["2026-12-01", "2026-12-02", "2026-12-03", "2027-03-31"])
    ITD._gen_calendar()
    first = _read(env)
    ITD._gen_calendar()
    second = _read(env)
    assert first == second
    assert first[-1] == "2027-03-31"


def test_gen_calendar_drops_dirty_future_entries(env):
    """未来段里的周末 / 法定节假日 / 历史段注入都必须被丢弃。"""
    _write(env, [
        "2026-11-30", "2026-12-01", "2026-12-02",   # 真实段
        "2026-12-05",                                # 周六（未来段里的周末）
        "2027-02-06",                                # 春节（周六）
        "2027-02-09",                                # 春节（周二，节假日）
        "2027-02-15",                                # 合法未来交易日
        "2026-10-01",                                # 早于真实末日 → 历史段注入，不继承
    ])
    out = ITD._gen_calendar()
    lines = _read(env)
    assert "2027-02-15" in lines
    assert "2027-02-09" not in lines, "节假日不应被继承为交易日"
    assert "2026-12-05" not in lines, "周末不应被继承"
    assert "2026-10-01" not in out, "历史段注入不应被继承"
    assert "2026-10-01" not in lines


def test_read_existing_future_days_filters(env):
    """直接测过滤函数：返回 (kept, dropped) 且 dropped 带原因。"""
    _write(env, ["2026-12-02", "2026-12-05", "2027-02-09", "2027-02-15", "bad-line"])
    kept, dropped = ITD.read_existing_future_days(D("2026-12-02"))
    assert kept == {"2027-02-15"}
    reasons = dict(dropped)
    assert reasons["2026-12-05"] == "周末休市"
    assert reasons["2027-02-09"] == "法定节假日"
    assert reasons["bad-line"] == "长度非法"


def test_read_existing_future_days_missing_file(tmp_path):
    kept, dropped = ITD.read_existing_future_days(D("2026-12-02"), cal_file=str(tmp_path / "nope.txt"))
    assert kept == set() and dropped == []


def test_unregistered_year_warns_but_keeps(env, capsys, monkeypatch):
    """2029 未登记：保留未来段 + stderr 提示补表（不静默丢弃）。"""
    monkeypatch.setattr(ITD, "_WARNED_YEARS", set())
    _write(env, ["2026-12-01", "2026-12-02", "2029-03-01"])
    ITD._gen_calendar()
    lines = _read(env)
    assert "2029-03-01" in lines
    err = capsys.readouterr().err
    assert "HOLIDAYS 未登记 2029 年" in err


def test_gen_calendar_creates_missing_file(env):
    """文件不存在时直接生成（不抛异常），内容=真实日期。"""
    assert not env.exists()
    out = ITD._gen_calendar()
    assert env.exists()
    assert sorted(out) == ["2026-11-30", "2026-12-01", "2026-12-02"]


def test_gen_calendar_writes_single_trailing_newline_lf(env):
    """写入口径必须与 scripts/gen_trade_dates.py::append_days 一致：

    末尾恰好一个 \\n、行尾只有 LF（无 CR）。否则两个 writer 会互相翻转尾换行，
    git 每天 16:30 都产生无意义 diff（2026-12-03 实测踩过）。
    """
    _write(env, ["2026-12-01", "2026-12-02", "2026-12-03"])
    ITD._gen_calendar()
    raw = env.read_bytes()
    assert raw.endswith(b"\n") and not raw.endswith(b"\n\n")
    assert b"\r" not in raw
    assert raw == b"2026-11-30\n2026-12-01\n2026-12-02\n2026-12-03\n"