# coding=utf-8
"""gpsj reader 口径测试接入默认门禁（离线子集）。

源用例：data/test_gpsj_reader.py
  * SQL 反转断言：无需 duckdb / 外部数据，默认执行；
  * 内存 duckdb 行为测试：duckdb 缺失时由源用例显式 skip（不静默）；
  * astock 逐日对拍：依赖 D:/astock 与备用源，属 integration，不纳入默认门禁。
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "test_gpsj_reader.py"


def _load_source():
    spec = importlib.util.spec_from_file_location("data_gpsj_reader_gate", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MOD = _load_source()


def test_sql_cols_inverts_is_st():
    MOD.test_sql_cols_inverts_is_st()


def test_load_window_is_st_normalized(tmp_path):
    MOD.test_load_window_is_st_normalized(tmp_path)
