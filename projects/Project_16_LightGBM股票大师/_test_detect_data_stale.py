# -*- coding: utf-8 -*-
"""detect_data_stale.py 死口径触发回归（T-20261110-004）。

背景：增量库 data_live/incremental_daily.parquet 自 2026-10-23 冻结是**已知状态**
（主库 D:/astock 由 17:40 Tushare 每日保鲜），旧实现把它每天判成 issues ⇒
de_guard_runner -Mode data 每天必然触发一次 DE 诊断，白耗 LLM 调用。

测试策略：按行正则改写路径常量到临时目录，构造 4 种场景，真实跑脚本。
不碰生产目录、不写生产文件。
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "detect_data_stale.py")
PY = r"D:\Python311\python.exe"

PASS = 0
FAIL = 0


def _check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s  %s" % (name, detail))


def _sub1(text, pattern, repl, label):
    new, n = re.subn(pattern, lambda m: repl, text, count=1, flags=re.M)
    if n != 1:
        raise AssertionError("替换未命中(%s): %r hits=%d" % (label, pattern, n))
    return new


def build(tmp, main_daily_ok=True, moneyflow_ok=True, panels_ok=True, incr_stale=True):
    """把 PROJ/ASTOCK/TODAY 常量改写进临时目录；用真实 parquet 太重，
    改为把 _latest_parquet_date 桩化（按路径关键字返回预设日期）。"""
    src = io.open(SRC, encoding="utf-8-sig").read()
    astock = os.path.join(tmp, "astock")
    proj = os.path.join(tmp, "proj")
    for d in (os.path.join(astock, "moneyflow"), os.path.join(astock, "daily"),
              os.path.join(proj, "data_live"), os.path.join(proj, "data"),
              os.path.join(proj, "data", "selections"),
              os.path.join(proj, "data", "selections", "g2")):
        os.makedirs(d, exist_ok=True)
    # 造占位文件让 Test-Path 通过
    for p in (os.path.join(astock, "moneyflow", "moneyflow.parquet"),
              os.path.join(astock, "daily", "stock_daily.parquet"),
              os.path.join(proj, "data_live", "incremental_daily.parquet"),
              os.path.join(proj, "data", "feature_panel_v3.parquet"),
              os.path.join(proj, "data", "feature_panel_v2.parquet")):
        io.open(p, "wb").write(b"PARQUET_STUB")
    # 候选回退文件
    io.open(os.path.join(proj, "data", "selections", "D_model_top10.csv"), "w",
            encoding="utf-8").write("ts_code\n")
    io.open(os.path.join(proj, "data", "selections", "g2", "x_g2_top10.csv"), "w",
            encoding="utf-8").write("ts_code\n")

    today = time.strftime("%Y-%m-%d")
    stale = "2026-10-23"
    fresh = today

    def _date_for(path):
        if "incremental_daily" in path:
            return stale if incr_stale else fresh
        if "moneyflow" in path:
            return fresh if moneyflow_ok else stale
        if "daily" in path and "stock_daily" in path:
            return fresh if main_daily_ok else stale
        if "feature_panel" in path:
            return fresh if panels_ok else stale
        return fresh

    # 桩化 _latest_parquet_date：按路径关键字返回日期，避免读 1.3GB 真 parquet
    stub_fn = ("def _latest_parquet_date(path):\n"
               "    import os as _os\n"
               "    p = str(path).replace('\\\\', '/')\n"
               "    m = _DATE_MAP or {}\n"
               "    for k, v in m.items():\n"
               "        if k in p:\n"
               "            return v\n"
               "    return %r\n" % fresh)
    src = _sub1(src, r'^def _latest_parquet_date\(path\):', stub_fn + "\n" +
                "def _unused_original_latest(path):", "stub-latest")
    # 在 TODAY 定义后注入 _DATE_MAP
    date_map = {
        "incremental_daily": stale if incr_stale else fresh,
        "moneyflow": fresh if moneyflow_ok else stale,
        "daily/stock_daily": fresh if main_daily_ok else stale,
        "feature_panel_v3": fresh if panels_ok else stale,
        "feature_panel_v2": fresh if panels_ok else stale,
    }
    src = _sub1(src, r'^TODAY = date\.today\(\)\.isoformat\(\)$',
                "TODAY = %r\n_DATE_MAP = %r" % (today, date_map), "today")

    src = _sub1(src, r'^PROJ = r"[^"]*"$', 'PROJ = r"%s"' % proj.replace("\\", "/"), "proj")
    src = _sub1(src, r'^ASTOCK = r"[^"]*"$', 'ASTOCK = r"%s"' % astock.replace("\\", "/"), "astock")
    out = os.path.join(tmp, "stub_detect.py")
    io.open(out, "w", encoding="utf-8").write(src)
    return out


def run(script):
    r = subprocess.run([PY, script], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def main():
    # D1 只有增量库滞后（已知冻结），其余新鲜 -> rc 0（旧实现会 rc 2）
    tmp = tempfile.mkdtemp(prefix="dds_d1_")
    try:
        rc, out = run(build(tmp, incr_stale=True))
        _check("D1 增量库冻结不再触发 DE（rc=0）", rc == 0, (rc, out[-300:]))
        _check("D1 明细仍展示增量库（可观测）", "增量库(已知冻结)" in out)
        _check("D1 主库判据在明细里", "主库daily" in out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # D2 主库真断更 -> rc 2（不能把真实故障也吞掉）
    tmp = tempfile.mkdtemp(prefix="dds_d2_")
    try:
        rc, out = run(build(tmp, incr_stale=True, main_daily_ok=False))
        _check("D2 主库滞后触发告警（rc=2）", rc == 2, (rc, out[-300:]))
        _check("D2 告警文案指向主库", "主库 daily" in out, out[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # D3 moneyflow 断更 -> rc 2
    tmp = tempfile.mkdtemp(prefix="dds_d3_")
    try:
        rc, out = run(build(tmp, incr_stale=True, moneyflow_ok=False))
        _check("D3 moneyflow 断更触发告警（rc=2）", rc == 2, (rc, out[-300:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # D4 面板断更 -> rc 2
    tmp = tempfile.mkdtemp(prefix="dds_d4_")
    try:
        rc, out = run(build(tmp, incr_stale=False, panels_ok=False))
        _check("D4 面板断更触发告警（rc=2）", rc == 2, (rc, out[-300:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # D5 源码护栏
    src = io.open(SRC, encoding="utf-8-sig").read()
    _check("D5 源码不再把增量库写进 issues",
           "增量库最新 %s" not in src and "incremental_daily.parquet 不存在" not in src)
    _check("D5 源码含主库判据", "主库 daily 最新" in src)
    _check("D5 源码标注已知冻结依据", "2026-10-23" in src and "17:40" in src)


if __name__ == "__main__":
    print("== detect_data_stale 死口径回归（T-20261110-004）==")
    main()
    print("\nPASS=%d FAIL=%d" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)
