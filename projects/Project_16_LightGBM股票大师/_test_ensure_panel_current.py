# coding=utf-8
"""B4 ensure_panel_current.py 离线回归（纯临时 parquet，不碰真实主库/面板）。

钉住：面板已到当日 ⇒ SKIP 不重建；面板落后 ⇒ 需要重建；dry-run 不执行重建；
重建失败退 3；ps1 里守卫在 build_v13_final 之前且不阻断。
"""
import importlib.util
import os
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


spec = importlib.util.spec_from_file_location(
    "epc", os.path.join(HERE, "ensure_panel_current.py"))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

import pandas as pd


def mk(path, dates, as_index=False):
    """造一个 trade_date 列的 parquet（列形态或 MultiIndex 形态）。"""
    rows = []
    for d in dates:
        rows.append({"ts_code": "000001.SZ", "trade_date": pd.Timestamp(d)})
    df = pd.DataFrame(rows)
    if as_index:
        df = df.set_index(["ts_code", "trade_date"])
    df.to_parquet(path)
    return path


tmp = tempfile.mkdtemp()
# 主库用 MultiIndex（与真实 D:/astock 同形态），面板用列形态（与真实 v3 同形态）
main_ok = mk(os.path.join(tmp, "main.parquet"), ["2026-11-03", "2026-11-04"], as_index=True)
panel_ok = mk(os.path.join(tmp, "panel_ok.parquet"), ["2026-11-03", "2026-11-04"])
panel_old = mk(os.path.join(tmp, "panel_old.parquet"), ["2026-11-02", "2026-11-03"])

# --- B4a 已到当日 ⇒ SKIP ---
mm, pm, need, reason = M.current_state(main_ok, panel_ok)
check("B4a 主库最新日 11-04", str(mm.date()) == "2026-11-04", str(mm))
check("B4a 面板最新日 11-04", str(pm.date()) == "2026-11-04", str(pm))
check("B4a 已到当日 ⇒ need=False", need is False, reason)
check("B4a SKIP 原因含「无需重建」", "无需重建" in reason, reason)

# --- B4b 面板落后 ⇒ 需要重建 ---
mm2, pm2, need2, reason2 = M.current_state(main_ok, panel_old)
check("B4b 面板落后 11-03 ⇒ need=True", need2 is True, reason2)
check("B4b 原因含「增量链已死」", "增量链已死" in reason2, reason2)

# --- B4c 面板文件缺失 ⇒ 需要重建且不崩 ---
mm3, pm3, need3, reason3 = M.current_state(main_ok, os.path.join(tmp, "nope.parquet"))
check("B4c 面板缺失 ⇒ need=True", need3 is True)
check("B4c 缺失原因可读", "不存在" in reason3, reason3)

# --- B4d MultiIndex 与列形态都能读 ---
check("B4d max_date 支持 MultiIndex", str(M.max_date(main_ok).date()) == "2026-11-04")
check("B4d max_date 支持列形态", str(M.max_date(panel_ok).date()) == "2026-11-04")

# --- B4e dry-run 不真调 refresh ---
calls = []
orig = M.refresh
M.refresh = lambda dry_run=False, timeout=1800: (calls.append(dry_run) or (0, "stub"))
try:
    rc = M.main(["--dry-run", "--main", main_ok, "--panel", panel_old])
    check("B4e dry-run 主流程 rc=0", rc == 0)
    check("B4e dry-run 传给 refresh 的 dry_run=True", calls == [True], str(calls))
    rc2 = M.main(["--main", main_ok, "--panel", panel_ok])   # 已到当日本就不调
    check("B4e 已到当日时完全不调 refresh", calls == [True], str(calls))
finally:
    M.refresh = orig

# --- B4f 重建失败 ⇒ 退 3（不静默）---
M.refresh = lambda dry_run=False, timeout=1800: (2, "模拟重建失败\n最后一行")
try:
    rc3 = M.main(["--main", main_ok, "--panel", panel_old])
    check("B4f 重建失败退 3", rc3 == 3, str(rc3))
finally:
    M.refresh = orig

# --- B4g ps1 接入顺序与不阻断 ---
ps = os.path.join(HERE, "v13_final_list_night.ps1")
ps_src = open(ps, encoding="utf-8", errors="replace").read()
check("B4g ps1 调 ensure_panel_current.py", "ensure_panel_current.py" in ps_src)
check("B4g 守卫在 build_v13_final 之前",
      ps_src.index("ensure_panel_current.py") < ps_src.index('build_v13_final.py`" 1>>'))
check("B4g 明确标注不阻断", "不阻断 build_v13_final" in ps_src)
check("B4g $rc 仍取自 build_v13_final（守卫 rc 不覆盖）",
      "$rc = $LASTEXITCODE" in ps_src and "$panelRc = $LASTEXITCODE" in ps_src)
check("B4g ps1 仍以 build 的 $rc 退出", ps_src.rstrip().endswith("exit $rc"))

# --- B4h 源脚本边界：只读主库、不动交易/账本 ---
src = open(os.path.join(HERE, "ensure_panel_current.py"), encoding="utf-8").read()
_imports = [l for l in src.splitlines()
            if l.strip().startswith(("import ", "from ")) and not l.strip().startswith("from __future__")]
check("B4h 不 import xtquant/xtdata",
      all("xtquant" not in l and "xtdata" not in l for l in _imports), str(_imports))
check("B4h 主库只读（无 to_parquet 写主库）", 'MAIN_DAILY' not in src.replace("DC.MAIN_DAILY", ""))
check("B4h 有超时保护", "timeout=" in src and "TimeoutExpired" in src)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
