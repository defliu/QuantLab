# coding=utf-8
"""对账口径回归（默认门禁包装）。

源用例：
  projects/Project_16_LightGBM股票大师/_test_reconcile_g2_live.py
  projects/Project_16_LightGBM股票大师/_test_reconcile_render.py
两者是导入即执行的 standalone 脚本（末尾 sys.exit），因此在独立子进程里原样执行，
并断言 ALL PASS。临时目录环境变量指向 pytest tmp_path，脚本内部 tempfile 不会落仓库。
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "projects" / "Project_16_LightGBM股票大师"
SCRIPTS = [
    "_test_reconcile_g2_live.py",
    "_test_reconcile_render.py",
]


@pytest.mark.parametrize("script_name", SCRIPTS)
def test_reconcile_script(script_name, tmp_path):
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
        [sys.executable, str(PROJECT / script_name)],
        cwd=str(PROJECT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    tail = "\n".join((proc.stdout or "").splitlines()[-50:])
    assert proc.returncode == 0, "%s 失败 rc=%s\n%s\n%s" % (
        script_name,
        proc.returncode,
        tail,
        proc.stderr,
    )
    assert "ALL PASS" in (proc.stdout or ""), "%s 未输出 ALL PASS\n%s" % (
        script_name,
        tail,
    )
