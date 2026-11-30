# coding=utf-8
"""资金池基数一致性回归（默认门禁包装）。

源用例：scripts/_test_capital_base_consistency.py（unittest 风格，18 例）。
逐例实例化并调用 setUp/tearDown，确保每例都在 pytest tmp_path 下造隔离工作区。
真实仓库四路一致性用例依赖本机 D:/QuantLab + D:/QMT_POOL，不属于离线默认门禁，
保留在源文件、不在此收集。
"""
import importlib.util
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "scripts" / "_test_capital_base_consistency.py"


def _load_source():
    spec = importlib.util.spec_from_file_location("capital_base_gate", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MOD = _load_source()
CASES = sorted(
    name
    for name in dir(MOD.TestCapitalBaseConsistency)
    if name.startswith("test_") and name != "test_real_workspace_integration"
)


@pytest.mark.parametrize("case_name", CASES)
def test_capital_base_case(case_name, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    case = MOD.TestCapitalBaseConsistency(case_name)
    case.setUp()
    try:
        getattr(case, case_name)()
    finally:
        case.tearDown()
