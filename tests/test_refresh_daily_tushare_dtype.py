# coding=utf-8
"""`scripts/refresh_daily_tushare.py` concat dtype 升格回归（2026-12-01 P0）。

事故：`pd.concat([old, new])` 遇到同名列一边 float64 一边 object 时，会把 old 的整列
升格成 object。主库 1494 万行 × 15 个被升格列 × 8 字节指针 ≈ 1.67 GiB 临时分配，
11-25 / 11-27 / 12-01 三次 `numpy._core._exceptions._ArrayMemoryError` 同一根因。
本测试只用内存里的小 DataFrame，不读也不写真实主库。
"""
import importlib.util
import os

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "refresh_daily_tushare.py")


def _load_module():
    spec = importlib.util.spec_from_file_location("refresh_daily_tushare_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mod():
    return _load_module()


def _old_frame(mod, n=200_000):
    """模拟主库全 33 列：数值列 float64，suspend_* 是 str，trade_date 是 datetime。"""
    data = {}
    for c in mod.COLS:
        if c == "trade_date":
            data[c] = pd.to_datetime(["2026-11-28"] * n)
        elif c == "ts_code":
            data[c] = pd.Series(["000001.SZ"] * n, dtype=pd.StringDtype())
        elif c in ("suspend_timing", "suspend_type"):
            data[c] = pd.Series([""] * n, dtype=pd.StringDtype())
        elif c in ("close", "vol"):
            data[c] = np.arange(n, dtype="float64")
        else:
            data[c] = np.full(n, np.nan, dtype="float64")
    return pd.DataFrame(data)[list(mod.COLS)]


def _new_frame_with_none():
    """模拟 `_fetch_day` 旧写法：缺列被填 None → 整列 object。"""
    return pd.DataFrame({
        "trade_date": pd.Series([pd.Timestamp("2026-12-01"), pd.Timestamp("2026-12-01")], dtype=object),
        "ts_code": pd.Series(["000002.SZ", "600000.SH"], dtype=object),
        "close": pd.Series([10.5, 11.0], dtype=object),
        "vol": pd.Series([1000.0, 2000.0], dtype=object),
        "pe": pd.Series([None, None], dtype=object),
        "suspend_timing": pd.Series(["", None], dtype=object),
        "suspend_type": pd.Series([None, None], dtype=object),
    })


def test_align_restores_old_dtypes(mod):
    old = _old_frame(mod)
    new = _new_frame_with_none()
    assert new["pe"].dtype == object and new["suspend_type"].dtype == object

    aligned = mod._align_new_to_old_dtypes(old, new)

    assert aligned.dtypes.to_dict() == old.dtypes.to_dict()
    mod._assert_dtypes_match(old, aligned)
    merged = pd.concat([old, aligned], ignore_index=True)
    assert merged.dtypes.to_dict() == old.dtypes.to_dict()
    # 关键：数值列不能变 object，否则 1494 万行会多出 1.67 GiB 指针数组
    assert all(merged[c].dtype == np.float64 for c in ["close", "vol", "pe"])
    assert str(merged["suspend_type"].dtype) != "object"


def test_align_does_not_blow_up_memory(mod):
    """回归指标：对齐后 concat 的单行内存只应随行数线性增长，不出现 object 指针列。"""
    old = _old_frame(mod)
    new = _new_frame_with_none()
    before = old.memory_usage(deep=True).sum()
    merged = pd.concat([old, mod._align_new_to_old_dtypes(old, new)], ignore_index=True)
    after = merged.memory_usage(deep=True).sum()
    per_row_before = before / len(old)
    per_row_after = after / len(merged)
    assert per_row_after < per_row_before * 1.5, (
        "concat 后单行内存膨胀 %.1f%%（疑似 object 升格）"
        % ((per_row_after / per_row_before - 1) * 100)
    )
    assert after < 200 * 1024 * 1024


def test_align_fills_missing_columns(mod):
    old = _old_frame(mod, 10)
    new = _new_frame_with_none().drop(columns=["pe", "suspend_type"])

    aligned = mod._align_new_to_old_dtypes(old, new)

    assert aligned.dtypes.to_dict() == old.dtypes.to_dict()
    assert aligned["pe"].isna().all()
    assert (aligned["suspend_type"] == "").all()


def test_assert_dtypes_match_exits_3_on_mismatch(mod):
    old = _old_frame(mod, 10)
    bad = _new_frame_with_none()          # 未对齐：object 列
    with pytest.raises(SystemExit) as ei:
        mod._assert_dtypes_match(old, bad)
    assert ei.value.code == 3


def test_assert_dtypes_match_exits_3_on_missing_column(mod):
    old = _old_frame(mod, 10)
    bad = _new_frame_with_none().drop(columns=["pe"])
    with pytest.raises(SystemExit) as ei:
        mod._assert_dtypes_match(old, bad)
    assert ei.value.code == 3


def test_empty_value_is_never_none(mod):
    """旧写法 `dict((k, None) ...)` 让未赋值列全变 object；空值必须按 dtype 给。"""
    assert mod._empty_value(np.dtype("float64")) is np.nan or pd.isna(mod._empty_value(np.dtype("float64")))
    assert mod._empty_value(pd.StringDtype()) == ""
    assert mod._empty_value(np.dtype("bool")) is False
    assert mod._empty_value(np.dtype("datetime64[ns]")) is pd.NaT


class _StubPro(object):
    """最小 Tushare 桩：只覆盖 `_fetch_day` 走到的接口。"""

    def __init__(self, day):
        self.day = day

    def daily(self, trade_date):
        return pd.DataFrame({
            "ts_code": ["000002.SZ"], "trade_date": [trade_date],
            "open": [10.0], "high": [11.0], "low": [9.9], "close": [10.5],
            "pre_close": [10.0], "change": [0.5], "pct_chg": [5.0],
            "vol": [1000.0], "amount": [1.05e4],
        })

    def daily_basic(self, trade_date):
        return pd.DataFrame({
            "ts_code": ["000002.SZ"], "trade_date": [trade_date],
            "turnover_rate": [1.0], "turnover_rate_f": [1.2], "volume_ratio": [0.9],
            "pe": [None], "pe_ttm": [None], "pb": [1.1], "ps": [2.0], "ps_ttm": [2.1],
            "dv_ratio": [0.0], "dv_ttm": [0.0], "total_share": [1e6], "float_share": [8e5],
            "free_share": [6e5], "total_mv": [1e7], "circ_mv": [8e6],
        })

    def stk_limit(self, trade_date):
        return pd.DataFrame({"ts_code": ["000002.SZ"], "trade_date": [trade_date],
                             "up_limit": [11.0], "down_limit": [9.0]})

    def adj_factor(self, trade_date):
        return pd.DataFrame({"ts_code": ["000002.SZ"], "trade_date": [trade_date],
                             "adj_factor": [1.0]})

    def suspend_d(self, trade_date):
        return pd.DataFrame({"ts_code": [], "trade_date": [], "suspend_type": []})

    def stock_basic(self, **kw):
        return pd.DataFrame({"ts_code": ["000002.SZ"], "name": ["万科A"],
                             "list_date": ["19910129"]})

    def namechange(self, **kw):
        return pd.DataFrame({"ts_code": [], "name": [], "start_date": []})


def test_fetch_day_returns_old_dtypes(mod):
    old = _old_frame(mod, 10)
    df = mod._fetch_day(_StubPro("20261201"), "20261201", prev_close=None,
                        dtypes=old.dtypes.to_dict())
    assert list(df.columns) == mod.COLS
    for c in old.columns:
        assert df[c].dtype == old[c].dtype, "列 %s dtype=%s 应为 %s" % (c, df[c].dtype, old[c].dtype)
    merged = pd.concat([old, mod._align_new_to_old_dtypes(old, df)], ignore_index=True)
    assert merged.dtypes.to_dict() == old.dtypes.to_dict()
