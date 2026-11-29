# coding=utf-8
"""夜间检修链回归：解释器探测口径 + 交易数据红线（T-20261129-001）。

背景（2026-11-29 01:00 断链）：nightly_check_task.ps1 用 `import numpy, lightgbm`
探测解释器，首选候选随 WorkBuddy 于 11-28 上午被整体移除，其余候选（WindowsApps
商店 stub / TRAE 内置缺 encodings）全部测不过 → 每轮 `!! 未找到带 numpy/lightgbm 的
Python` 并 exit 1。实际 nightly_check.py 从不 import lightgbm，真正需要的是
pandas + pyarrow（+ --fix 腿的 numpy），故探测口径必须与之对齐。

同时钉住 AGENTS §5：检修脚本不得对 D:/QMT_POOL 交易数据做任何删除/覆盖。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
PS1 = os.path.join(P16, "nightly_check_task.ps1")
CHECK_PY = os.path.join(P16, "scripts", "nightly_check.py")


def _read_ps1_text():
    with open(PS1, "rb") as f:
        return f.read().decode("utf-8-sig")


def _ps1_code_lines(text):
    """去掉整行注释，只看真正会被执行的语句（注释里允许提到旧口径做溯源）。"""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        out.append(line)
    return "\n".join(out)


def _read_check_py():
    with open(CHECK_PY, "rb") as f:
        return f.read().decode("utf-8")


def _py_code(src):
    """去掉 # 注释，避免把「原实现会 os.remove」这类溯源注释误判成破坏性调用。"""
    return "\n".join(line.split("#", 1)[0] for line in src.splitlines())


def test_ps1_has_exactly_one_utf8_bom():
    """含中文的 .ps1 必须恰好 1 个 UTF-8 BOM（AGENTS §9）。"""
    with open(PS1, "rb") as f:
        data = f.read()
    n = 0
    while data[n:n + 3] == b"\xef\xbb\xbf":
        n += 3
    assert n // 3 == 1, "nightly_check_task.ps1 BOM 数量应为 1，实际 %d" % (n // 3)


def test_probe_does_not_require_lightgbm():
    """探测口径不得再要求 lightgbm（nightly_check.py 不 import 它，且本机无此库）。"""
    code = _ps1_code_lines(_read_ps1_text())
    assert "lightgbm" not in code
    assert "numpy, pandas, pyarrow" in code


def test_primary_interpreter_is_research_python311():
    """首选解释器固定为常驻研究环境，且必须先于旧 miniqmt 候选。"""
    text = _ps1_code_lines(_read_ps1_text())
    assert re.search(r'\$PRIMARY_PY\s*=\s*"D:\\Python311\\python\.exe"', text)
    assert text.index("$PRIMARY_PY = ") < text.index("$MINIQMT_PY = ")


def test_chosen_interpreter_is_logged():
    """失败可诊断：选中解释器与候选清单都要进日志。"""
    text = _ps1_code_lines(_read_ps1_text())
    assert "Python = $py" in text
    assert "$cands -join" in text


def test_nightly_check_has_no_destructive_calls():
    """AGENTS §5：检修脚本只读交易数据，禁止删除/改名/截断。"""
    src = _py_code(_read_check_py())
    forbidden = [
        r"os\.remove\(",
        r"os\.unlink\(",
        r"os\.rmdir\(",
        r"\.unlink\(",
        r"shutil\.rmtree\(",
        r"os\.truncate\(",
        r"os\.rename\(",
    ]
    hits = []
    for pat in forbidden:
        for m in re.finditer(pat, src):
            line_no = src.count("\n", 0, m.start()) + 1
            hits.append("nightly_check.py:%d %s" % (line_no, m.group(0)))
    assert not hits, "nightly_check.py 出现破坏性调用（AGENTS §5 红线）：%s" % hits


def test_f2_is_report_only():
    """F2 只盘点不删除：必须保留盘点口径，且不得再出现 remove。"""
    src = _read_check_py()
    assert "F2 QMT_POOL" in src
    assert "14 * 86400" in src
    assert "os.remove" not in _py_code(src)
