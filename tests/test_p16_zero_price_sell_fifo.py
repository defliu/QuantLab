# coding=utf-8
"""零价 SELL FIFO 口径回归（默认门禁包装）。

源用例：projects/Project_16_LightGBM股票大师/research/tests/test_zero_price_sell_fifo.py
用例通过 _Patch 注入内存成交序列，不读生产账本、不连 QMT。
"""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT
    / "projects"
    / "Project_16_LightGBM股票大师"
    / "research"
    / "tests"
    / "test_zero_price_sell_fifo.py"
)
CASES = [
    "test_z1_fifo_cost_consistency",
    "test_z2_realized_pairs_correct_lot",
    "test_z3_position_remainder",
    "test_z4_all_zero_price",
    "test_z5_oversell",
    "test_z6_time_order_stable",
    "test_z7_anomaly_detail",
    "test_z8_source_assertions",
]


@pytest.fixture(scope="module")
def modulo():
    spec = importlib.util.spec_from_file_location("p16_zero_price_gate", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("case_name", CASES)
def test_zero_price_sell_fifo_case(modulo, case_name):
    before = modulo.FAIL
    getattr(modulo, case_name)()
    assert modulo.FAIL == before, "%s 产生 %d 条内部断言失败" % (
        case_name,
        modulo.FAIL - before,
    )
