# coding=utf-8
"""把 P16 既有 `_test_*.py` 脚本统一收进 pytest，并显式标记 integration + slow。

默认不执行；需要时：
    $env:P16_LEGACY_TESTS=1
    python -m pytest -m integration
"""
import glob
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
SCRIPTS = sorted(glob.glob(os.path.join(P16, "_test_*.py")))

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.lightgbm]


@pytest.mark.skipif(os.environ.get("P16_LEGACY_TESTS") != "1",
                    reason="设置 P16_LEGACY_TESTS=1 才运行既有脚本")
@pytest.mark.parametrize("script", SCRIPTS, ids=[os.path.basename(p) for p in SCRIPTS])
def test_legacy_script(script):
    p = subprocess.run([sys.executable, script], cwd=P16,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=900)
    out = p.stdout.decode("utf-8", "replace")
    assert p.returncode == 0, "%s rc=%d\n%s" % (
        os.path.basename(script), p.returncode, out[-4000:])
