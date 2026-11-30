# coding=utf-8
"""G2 自闭环订单状态机回归（默认门禁包装）。

源用例：projects/Project_16_LightGBM股票大师/research/tests/test_g2_state_machine.py
该文件是 standalone check() 风格，不依赖 pytest fixture；这里按用例逐个包装，
保留源文件作为可追溯单一事实源。策略源码只在内存中 exec，桥目录常量改指 pytest
临时目录，确保不读写 D:/QMT_POOL。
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
    / "test_g2_state_machine.py"
)


def _load_source():
    spec = importlib.util.spec_from_file_location("p16_g2_sm_gate", SOURCE)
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
def harness(tmp_path_factory):
    mod = _load_source()
    m = mod.load()
    bridge = tmp_path_factory.mktemp("g2_bridge")
    m.g["BRIDGE_DIR"] = str(bridge)
    m.g["CMD_DIR"] = str(bridge / "cmd")
    m.g["STATE_DIR"] = str(bridge / "state")
    # 成交回报默认会 POST 127.0.0.1:58610；默认门禁必须零网络，
    # 否则本机 hub 在线时会把桩成交写进生产沙箱账本。
    m.g["SIGNAL_ENABLED"] = False
    m.g["_post_fills"] = lambda fills: "test: signal hub disabled"
    m.g["_sync_ledger_report"] = lambda *args, **kwargs: None
    return mod, m


@pytest.mark.parametrize("case_name", CASES)
def test_g2_state_machine_case(harness, case_name):
    mod, m = harness
    before = len(mod.FAIL)
    getattr(mod, case_name)(m)
    failures = mod.FAIL[before:]
    assert not failures, "%s: %s" % (case_name, " | ".join(failures))
