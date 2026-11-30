# coding=utf-8
"""卖出风控优先级回归（默认门禁包装）。

源用例：projects/Project_16_LightGBM股票大师/research/tests/test_rebalance_sell_priority.py
源文件含 18 个用例 / 58 条断言，且最后一个 T1 依赖前序用例产生飞书桩调用记录；
因此保留其原始顺序，在独立子进程里整体执行。子进程 cwd=项目根、TMP/TEMP/TMPDIR
全部指向 pytest tmp_path，不写生产账本、不连 QMT。
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "projects" / "Project_16_LightGBM股票大师"
SCRIPT = PROJECT / "research" / "tests" / "test_rebalance_sell_priority.py"


def test_rebalance_sell_priority_suite(tmp_path):
    env = os.environ.copy()
    env.update(
        {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": str(tmp_path),
            "TEMP": str(tmp_path),
            "TMP": str(tmp_path),
        }
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=str(PROJECT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    tail = "\n".join((proc.stdout or "").splitlines()[-60:])
    assert proc.returncode == 0, "卖出优先级套件失败 rc=%s\n%s\n%s" % (
        proc.returncode,
        tail,
        proc.stderr,
    )
    match = re.search(r"PASS=(\d+) FAIL=0", proc.stdout or "")
    assert match, "未找到 PASS=... FAIL=0 汇总\n%s" % tail
    assert int(match.group(1)) >= 18, "通过断言数异常：%s" % match.group(0)
