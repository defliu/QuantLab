# coding=utf-8
"""夜间检修 F2 交易数据安全回归。"""
import importlib.util
import os
from collections import namedtuple


CHECK_PY = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "projects",
    "Project_16_LightGBM股票大师",
    "scripts",
    "nightly_check.py",
)


def load_nightly_check():
    spec = importlib.util.spec_from_file_location("nightly_check_safety", CHECK_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_f2_fix_mode_does_not_delete_stale_qmt_pool_file(tmp_path, monkeypatch):
    """--fix 下 F2 只盘点，不删除 QMT_POOL 顶层旧文件。"""
    module = load_nightly_check()
    old_file = tmp_path / "trade_evidence.json"
    old_file.write_text("append-only evidence", encoding="utf-8")
    old_time = os.path.getmtime(old_file) - 15 * 86400
    os.utime(old_file, (old_time, old_time))

    usage = namedtuple("DiskUsage", ["total", "used", "free"])
    monkeypatch.setattr(module, "QMT_POOL", str(tmp_path))
    monkeypatch.setattr(module, "PROJ", str(tmp_path))
    monkeypatch.setattr(module, "RESULT", [])
    monkeypatch.setattr(module.shutil, "disk_usage", lambda _path: usage(100, 20, 80))
    monkeypatch.setattr(module, "run", lambda _cmd, timeout=None: (True, ""))

    module.check_f(True)

    assert old_file.exists()
    assert old_file.read_text(encoding="utf-8") == "append-only evidence"
    result = next(item for item in module.RESULT if item[1] == "F2 QMT_POOL旧文件")
    assert result[2] == "WARN"
    assert "未删除，红线只增不删" in result[3]
    assert "trade_evidence.json" in result[3]
