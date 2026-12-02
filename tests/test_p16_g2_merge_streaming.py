# coding=utf-8
"""build_g2_daily 合并行情流式路径回归（T-20261020-001，2026-12-03）。

锁定三件事：
1. 流式读取（多批、跨批缓冲）与全量读取在同一输入上逐值一致；
2. target 回填（target < 主库最大日）时同样一致；
3. 主库日期顺序被破坏时抛 _MainDailyUnsorted，由调用方回退全量路径。

全部使用合成 parquet + tmp_path，不读真实行情、不写运行目录。
"""
import importlib.util
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")

pytest.importorskip("pyarrow")


def _load(name, path):
    d = os.path.dirname(path)
    if d not in sys.path:
        sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def B():
    return _load("build_g2_daily_stream", os.path.join(P16, "build_g2_daily.py"))


def _make_panel(B, path, n_stocks=3, n_days=320, sorted_=True):
    dates = pd.bdate_range("2020-01-01", periods=n_days)
    rows = []
    for d in dates:
        for k in range(n_stocks):
            row = {"trade_date": d, "ts_code": "00%d.SZ" % (k + 1)}
            for c in B.RAW_COLS:
                row[c] = float(k + 1)
            row["is_st"] = 0.0
            row["float_share"] = 100.0 + k
            row["pre_close"] = 10.0 + k
            rows.append(row)
    df = pd.DataFrame(rows)
    if not sorted_:
        df = df.sample(frac=1.0, random_state=1).reset_index(drop=True)
    # 与真实主库一致：把 trade_date/ts_code 写成 parquet 索引（pandas metadata）
    df.set_index(["trade_date", "ts_code"]).to_parquet(path)
    return path


def _assert_same(a, b):
    a = a.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    b = b.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    assert list(a.columns) == list(b.columns)
    assert [str(d) for d in a.dtypes] == [str(d) for d in b.dtypes]
    pd.testing.assert_frame_equal(a, b, check_like=False)


def test_streaming_matches_full_read(B, tmp_path, monkeypatch):
    p = _make_panel(B, str(tmp_path / "main.parquet"))
    monkeypatch.setattr(B.DC, "MAIN_DAILY", p)
    uni = {"001.SZ", "002.SZ", "003.SZ"}
    s, smax, _ = B._read_main_streaming(uni, target=None, batch_rows=37)
    f, fmax, _ = B._read_main_full(uni, target=None)
    assert smax == fmax
    assert len(s) == len(f) == 3 * B.FEATURE_WINDOW
    _assert_same(s, f)


def test_streaming_backfill_target_matches_full(B, tmp_path, monkeypatch):
    p = _make_panel(B, str(tmp_path / "main.parquet"))
    monkeypatch.setattr(B.DC, "MAIN_DAILY", p)
    uni = {"001.SZ", "002.SZ", "003.SZ"}
    target = pd.Timestamp("2020-06-01")
    s, smax, _ = B._read_main_streaming(uni, target=target, batch_rows=37)
    f, fmax, _ = B._read_main_full(uni, target=target)
    assert smax == fmax
    _assert_same(s, f)


def test_streaming_detects_unsorted(B, tmp_path, monkeypatch):
    p = _make_panel(B, str(tmp_path / "main.parquet"), sorted_=False)
    monkeypatch.setattr(B.DC, "MAIN_DAILY", p)
    with pytest.raises(B._MainDailyUnsorted):
        B._read_main_streaming({"001.SZ"}, target=None, batch_rows=50)
