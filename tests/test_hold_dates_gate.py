# coding=utf-8
"""HOLD_DATES 非空门禁回归（issue #13，2026-11-30）。

背景：BUILD_TAG=20261130-141303 的 G2 全内置产物 HOLD_DATES={}，部署后白名单 0 只、
risk_eval=off 空转约 57 分钟（沙箱，无下单），账户存量持仓变孤儿。修复要求：
构建与部署都必须在备份/写盘/重启之前拒绝空映射，其他模型不受影响。

全部使用合成源码 + tmp_path，不读运行态、不写 build/、不触 QMT。
"""
import os
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")

G2_MODEL = "STRATEGY_P16_G2_SELFCONTAINED"


def _load(name, filename):
    import importlib.util

    path = os.path.join(P16, filename)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def ad():
    return _load("qmt_autodeploy_hold_dates", "qmt_autodeploy.py")


@pytest.fixture(scope="module")
def builder():
    return _load("build_g2_hold_dates", "build_p16_g2_selfcontained.py")


@pytest.fixture(scope="module")
def entry():
    return _load("build_p16_entry_hold_dates", "build_p16.py")


def _product(hold_block):
    return (
        "# coding=gbk\n"
        'BUILD_TAG = "20261130-151142"\n'
        'ACCOUNT_ID = "70180771"\n'
        'ACCOUNT_STAMP = "70180771"\n'
        + hold_block
    )


EMPTY_MULTILINE = "HOLD_DATES = {\n}\n"
EMPTY_ONELINE = "HOLD_DATES = {}\n"
EMPTY_COMMENTS = "HOLD_DATES = {\n    # 空仓\n}\n"
NONEMPTY_THREE = (
    "HOLD_DATES = {\n"
    '    "000863.SZ": "20261126",\n'
    '    "300633.SZ": "20261126",\n'
    '    "603458.SH": "20261126",\n'
    "}\n"
)


# ---------------------------------------------------------------------------
# 部署器：qmt_autodeploy.check_hold_dates_nonempty
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("block", [EMPTY_MULTILINE, EMPTY_ONELINE, EMPTY_COMMENTS])
def test_deployer_rejects_empty_mapping(ad, block):
    with pytest.raises(SystemExit) as ei:
        ad.check_hold_dates_nonempty(_product(block), G2_MODEL)
    assert ei.value.code == 3


def test_deployer_accepts_nonempty_mapping(ad):
    assert ad.check_hold_dates_nonempty(_product(NONEMPTY_THREE), G2_MODEL) == 3


def test_deployer_rejects_missing_literal_for_g2(ad):
    with pytest.raises(SystemExit) as ei:
        ad.check_hold_dates_nonempty(_product(""), G2_MODEL)
    assert ei.value.code == 3


def test_deployer_rejects_malformed_mapping(ad):
    two = NONEMPTY_THREE + NONEMPTY_THREE
    with pytest.raises(SystemExit) as ei:
        ad.check_hold_dates_nonempty(_product(two), G2_MODEL)
    assert ei.value.code == 3


@pytest.mark.parametrize("model", ["STRATEGY_P16_ENS_SELFCONTAINED",
                                  "STRATEGY_P16_V13_RISK",
                                  "STRATEGY_P16_G2_EXEC_70180771"])
def test_deployer_other_models_unaffected(ad, model):
    assert ad.check_hold_dates_nonempty(_product(EMPTY_MULTILINE), model) is None
    assert ad.check_hold_dates_nonempty(_product(""), model) is None


def test_deployer_allow_empty_escape_hatch(ad):
    assert ad.check_hold_dates_nonempty(
        _product(EMPTY_MULTILINE), G2_MODEL, allow_empty=True) == 0
    assert ad.check_hold_dates_nonempty(
        _product(NONEMPTY_THREE), G2_MODEL, allow_empty=True) == 3


def test_deployer_gate_scope_is_only_g2(ad):
    assert ad.HOLD_DATES_REQUIRED_MODELS == (G2_MODEL,)


def test_deployer_gate_runs_before_backup_and_write():
    text = open(os.path.join(P16, "qmt_autodeploy.py"), encoding="utf-8").read()
    gate = text.index("check_hold_dates_nonempty(raw.decode")
    backup = text.index("backup_previous(args.qmt_dir")
    write = text.index('with open(dst, "wb")')
    assert gate < backup < write


# ---------------------------------------------------------------------------
# 构建器：build_p16_g2_selfcontained.build(require_hold_dates=...)
# ---------------------------------------------------------------------------
def _synthetic_src(hold_block=None):
    parts = [
        "# coding=utf-8",
        '"""synthetic source for hold-dates gate test."""',
        'ACCOUNT_ID = "67014907"',
        'ACCOUNT_STAMP = "67014907"',
        'SIGNAL_REPORT_URL = "http://127.0.0.1:58610/report/g2"',
        'BUILD_TAG = "20260101-000000"',
    ]
    if hold_block is not None:
        parts.append(hold_block)
    parts.append("X = 1")
    return "\n".join(parts) + "\n"


def _setup_builder(builder, monkeypatch, tmp_path, hold_block=None):
    snap = tmp_path / "snap.py"
    snap.write_text('ACCOUNT_STAMP = "67014907"\nSNAPSHOT_DATE = "20261128"\n', encoding="utf-8")
    src = tmp_path / "src.py"
    src.write_text(_synthetic_src(hold_block), encoding="utf-8")
    out = tmp_path / "out.py"

    monkeypatch.setattr(builder, "SRC", str(src))
    monkeypatch.setattr(builder, "OUT", str(out))
    monkeypatch.setattr(builder, "snapshot_path_for", lambda account: str(snap))

    class _Result(object):
        returncode = 0
        stdout = b""
        stderr = b""

    # py_compile / scan_deadcode 都是外部进程；本测试只验证门禁与写出链路。
    monkeypatch.setattr(builder, "subprocess",
                        SimpleNamespace(PIPE=-1,
                                        run=lambda *a, **k: _Result(),
                                        call=lambda *a, **k: 0))
    return out


def test_builder_rejects_empty_mapping_before_writing(builder, monkeypatch, tmp_path):
    out = _setup_builder(builder, monkeypatch, tmp_path, EMPTY_MULTILINE)
    with pytest.raises(SystemExit) as ei:
        builder.build(refresh_snapshot=False)
    assert "HOLD-DATES-REJECT" in str(ei.value)
    assert not out.exists()
    assert not (tmp_path / "out.py.syntax_check.tmp").exists()


def test_builder_rejects_missing_literal(builder, monkeypatch, tmp_path):
    out = _setup_builder(builder, monkeypatch, tmp_path, None)
    with pytest.raises(SystemExit) as ei:
        builder.build(refresh_snapshot=False)
    assert "HOLD-DATES-REJECT" in str(ei.value)
    assert not out.exists()


def test_builder_accepts_nonempty_mapping(builder, monkeypatch, tmp_path):
    out = _setup_builder(builder, monkeypatch, tmp_path, NONEMPTY_THREE)
    tag = builder.build(refresh_snapshot=False)
    assert tag
    assert out.exists()
    text = out.read_text(encoding="gbk")
    assert text.count('"000863.SZ": "20261126"') == 1
    assert text.startswith("# coding=gbk")


def test_builder_escape_hatch_allows_empty(builder, monkeypatch, tmp_path):
    out = _setup_builder(builder, monkeypatch, tmp_path, EMPTY_MULTILINE)
    tag = builder.build(refresh_snapshot=False, require_hold_dates=False)
    assert tag
    assert out.exists()


# ---------------------------------------------------------------------------
# 统一入口：build_p16._invoke 必须给 g2-selfcontained 传 require_hold_dates=True
# ---------------------------------------------------------------------------
class _RecordingMod(object):
    def __init__(self):
        self.kwargs = None

    def build(self, **kwargs):
        self.kwargs = kwargs
        return "20261130-095000"


def _entry_args(allow_empty=False):
    return SimpleNamespace(account=None, refresh_snapshot=False, pool=None,
                           allow_empty_hold_dates=allow_empty)


def test_entry_requires_hold_dates_for_selfcontained(entry):
    mod = _RecordingMod()
    entry._invoke(entry.TARGETS["g2-selfcontained"], mod, _entry_args(),
                  "20261130-095000", "x.py", False)
    assert mod.kwargs["require_hold_dates"] is True


def test_entry_forwards_escape_hatch(entry):
    mod = _RecordingMod()
    entry._invoke(entry.TARGETS["g2-selfcontained"], mod, _entry_args(allow_empty=True),
                  "20261130-095000", "x.py", False)
    assert mod.kwargs["require_hold_dates"] is False
