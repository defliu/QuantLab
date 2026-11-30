# coding=utf-8
"""V1.3 内置风控订单状态机回归（默认门禁包装）。

源用例：projects/Project_16_LightGBM股票大师/research/tests/test_v13_state_machine.py
策略源码只在内存中 exec，不连 QMT、不读写生产目录。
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
    / "test_v13_state_machine.py"
)


def _load_source():
    spec = importlib.util.spec_from_file_location("p16_v13_sm_gate", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MOD = _load_source()
CASES = sorted(
    name
    for name, value in vars(MOD).items()
    if name.startswith("test_") and callable(value)
)


@pytest.fixture(scope="module")
def harness():
    mod = _load_source()
    return mod, mod.load()


@pytest.mark.parametrize("case_name", CASES)
def test_v13_state_machine_case(harness, case_name):
    mod, m = harness
    before = len(mod.FAIL)
    getattr(mod, case_name)(m)
    failures = mod.FAIL[before:]
    assert not failures, "%s: %s" % (case_name, " | ".join(failures))
