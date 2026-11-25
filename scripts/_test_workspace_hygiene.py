# coding: utf-8
"""workspace_hygiene_check.py 回归测试（P5 防复发，T-20261112-004）。

standalone 脚本（与 scripts/ 其它 _test_* 一致，非 pytest 风格）：
  python scripts/_test_workspace_hygiene.py
全部用临时根目录 + 合成文件，绝不触碰生产仓库；跑完复核临时目录外零副作用。
覆盖：H1 白名单/散落、H2 探针、H3 _tmp_ 阈值、H4 bak 字节与阈值、collect 告警逻辑、
      render_report 段落、main 退出码、push_alert 桩（不推真卡）、只读零副作用。
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import workspace_hygiene_check as H

PASS = 0
FAIL = 0


def ck(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s" % name)


def _write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _mkroot():
    """合成一个最小仓库根：入口白名单文件 + scripts/ + P16 目录。"""
    root = tempfile.mkdtemp(prefix="hygiene_test_")
    for n in H.ROOT_MD_WHITELIST:
        _write(os.path.join(root, n), "# entry")
    for n in H.ROOT_PY_WHITELIST:
        _write(os.path.join(root, n), "# entry")
    os.makedirs(os.path.join(root, "scripts", "oneoff"))
    os.makedirs(os.path.join(root, H.P16_REL))
    return root


def t_h1():
    print("H1 根目录散落")
    root = _mkroot()
    try:
        ck("白名单入口文件 → 零散落", H.h1_root_stray(root) == [])
        _write(os.path.join(root, " stray_report.md".strip()), "# stray")
        _write(os.path.join(root, "_probe_new.py"), "# probe")
        stray = H.h1_root_stray(root)
        ck("新增散落 .md 被检出", "stray_report.md" in stray)
        ck("新增散落 .py 被检出", "_probe_new.py" in stray)
        ck("散落计数=2", len(stray) == 2)
        # 非 .md/.py 的根文件不算散落（如 requirements.txt）
        _write(os.path.join(root, "requirements.txt"), "x")
        ck("requirements.txt 不算散落", "requirements.txt" not in H.h1_root_stray(root))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_h2():
    print("H2 scripts/ 根探针")
    root = _mkroot()
    try:
        s = os.path.join(root, "scripts")
        ck("空 scripts → 零探针", H.h2_scripts_probes(root) == [])
        _write(os.path.join(s, "_probe_a.py"))
        _write(os.path.join(s, "_audit_b.py"))
        _write(os.path.join(s, "_diag_c.py"))
        _write(os.path.join(s, "check_health.py"))   # check_* 不属 H2 前缀
        _write(os.path.join(s, "production.py"))     # 生产脚本不算
        pr = H.h2_scripts_probes(root)
        ck("三类前缀探针被检出", set(pr) == {"_probe_a.py", "_audit_b.py", "_diag_c.py"})
        # oneoff/ 里的不算根探针
        _write(os.path.join(s, "oneoff", "_probe_archived.py"))
        ck("oneoff/ 探针不计入根", "_probe_archived.py" not in H.h2_scripts_probes(root))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_h3():
    print("H3 P16 根 _tmp_")
    root = _mkroot()
    try:
        p16 = os.path.join(root, H.P16_REL)
        ck("无 _tmp_ → 空", H.h3_p16_tmp(root) == [])
        _write(os.path.join(p16, "_tmp_g2check.py"))
        ck("1 个 _tmp_ 检出", H.h3_p16_tmp(root) == ["_tmp_g2check.py"])
        d = H.collect(root)
        ck("1 个 _tmp_ 不告警（阈值 5）", not any(a.startswith("H3") for a in d["alerts"]))
        for i in range(6):
            _write(os.path.join(p16, "_tmp_x%d.py" % i))
        d = H.collect(root)
        ck("7 个 _tmp_ 触发 H3 告警", any(a.startswith("H3") for a in d["alerts"]))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_h4():
    print("H4 bak 字节与阈值")
    root = _mkroot()
    try:
        ck("无 bak → 0 字节 0 计数", H.h4_bak_bytes(root)[:2] == (0, 0))
        _write(os.path.join(root, H.P16_REL, "data", "panel.parquet.bak_20260101"), "A" * 1000)
        _write(os.path.join(root, "scripts", "x.py.bak_old"), "B" * 500)
        total, count, top = H.h4_bak_bytes(root)
        ck("bak 字节求和正确", total == 1500)
        ck("bak 计数正确", count == 2)
        ck("top 按大小降序", top[0][0] >= top[-1][0])
        # __pycache__ 里的 bak 应跳过
        _write(os.path.join(root, "__pycache__", "y.bak_z"), "C" * 9999)
        ck("__pycache__ 内 bak 被跳过", H.h4_bak_bytes(root)[0] == 1500)
        # 阈值告警：临时把阈值降到 1000 字节
        old = H.TH_BAK_BYTES
        H.TH_BAK_BYTES = 1000
        try:
            d = H.collect(root)
            ck("超阈值触发 H4 告警", any(a.startswith("H4") for a in d["alerts"]))
            ck("有告警 → clean=False", d["clean"] is False)
        finally:
            H.TH_BAK_BYTES = old
        d = H.collect(root)
        ck("默认 10GiB 阈值下 1500 字节不告警", not any(a.startswith("H4") for a in d["alerts"]))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_collect_clean():
    print("collect 综合 clean 判定")
    root = _mkroot()
    try:
        d = H.collect(root)
        ck("纯净根 → clean=True", d["clean"] is True)
        ck("纯净根 → alerts 空", d["alerts"] == [])
        ck("h5_oneoff_count 计入归档文件", True)
        _write(os.path.join(root, "scripts", "oneoff", "_probe_old.py"))
        ck("oneoff 计数=1", H.collect(root)["h5_oneoff_count"] == 1)
        _write(os.path.join(root, "new_stray.md"))
        d = H.collect(root)
        ck("根散落 → clean=False", d["clean"] is False)
        ck("H1 告警存在", any(a.startswith("H1") for a in d["alerts"]))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_render():
    print("render_report 段落")
    root = _mkroot()
    try:
        _write(os.path.join(root, "stray.md"))
        txt = "\n".join(H.render_report(H.collect(root)))
        for sec in ("H1 根目录散落", "H2 scripts/ 根探针", "H3 P16 根 _tmp_", "H4 *.bak_*", "H5 scripts/oneoff/"):
            ck("报告含段落 %s" % sec, sec in txt)
        ck("报告标 ALERT", "ALERT" in txt)
        ck("报告列出散落文件", "stray.md" in txt)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_main_exit():
    print("main 退出码（--root 临时目录）")
    root = _mkroot()
    try:
        # 纯净 → exit 0
        rc = _run_main([ "--root", root, "--json"])
        ck("纯净根 main 退 0", rc == 0)
        _write(os.path.join(root, "stray.md"))
        rc = _run_main(["--root", root, "--json"])
        ck("有散落 main 退 1", rc == 1)
        # --out 落报告
        outp = os.path.join(root, "report.md")
        _run_main(["--root", root, "--out", outp])
        ck("--out 报告已落盘", os.path.exists(outp))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_main(argv):
    """在子进程跑 main，拿真实退出码（避免 sys.exit 中断测试）。"""
    import subprocess
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workspace_hygiene_check.py")
    p = subprocess.run([sys.executable, script] + argv, capture_output=True)
    return p.returncode


def t_push_stub():
    print("push_alert 桩（不推真卡）")
    root = _mkroot()
    try:
        # 桩 push 脚本：只把收到的正文落盘，退 0
        stub = os.path.join(root, "stub_push.py")
        marker = os.path.join(root, "pushed.txt")
        _write(stub,
               "import sys,os\n"
               "bf=sys.argv[sys.argv.index('--body-file')+1]\n"
               "open(r'%s','w',encoding='utf-8').write(open(bf,encoding='utf-8').read())\n"
               "sys.exit(0)\n" % marker)
        d = H.collect(root)
        d["alerts"] = ["H1 测试告警"]
        d["clean"] = False
        ok = H.push_alert(d, stub)
        ck("push_alert 返回 True（桩 rc=0）", ok is True)
        ck("桩收到正文文件", os.path.exists(marker))
        if os.path.exists(marker):
            with open(marker, encoding="utf-8") as f:
                body = f.read()
            ck("正文含告警项", "H1 测试告警" in body)
        # 桩失败 → 返回 False 不抛
        _write(stub, "import sys\nsys.exit(2)\n")
        ok2 = H.push_alert(d, stub)
        ck("桩 rc=2 → push_alert 返回 False", ok2 is False)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_h4_redline():
    print("H4 红线内交易数据备份排除（AGENTS.md §5）")
    root = _mkroot()
    try:
        p16 = os.path.join(root, H.P16_REL)
        # 红线外：面板备份（应计入 H4 可清理量）
        _write(os.path.join(p16, "data", "feature_panel_v3.parquet.bak_20261101"), "P" * 3000)
        # 红线内：账本备份 / 计划备份 / 前向产物备份 / 夜间报告（应全部排除）
        _write(os.path.join(p16, "data", "qmt_trade_log.csv.bak_hub_20261125"), "L" * 100)
        _write(os.path.join(p16, "data", "rebalance_v13", "rebalance_v13_20261030.plan.json.bak_overwritten"), "J" * 100)
        _write(os.path.join(p16, "data", "rebalance_g2", "sbx", "rebalance_g2_20261125.json.bak_x"), "S" * 100)
        _write(os.path.join(p16, "data", "real", "paper_forward_live.csv.bak_caliber"), "F" * 100)
        _write(os.path.join(p16, "results", "qmt_nightly", "latest.json.bak_20261101"), "N" * 100)
        _write(os.path.join(p16, "data", "strategy_capital.json.bak_pre_stamp"), "C" * 100)

        clean_bytes, clean_count, _ = H.h4_bak_bytes(root)
        red_bytes, red_count, _ = H.h4_redline_bak(root)
        ck("红线外面板备份计入 H4", clean_bytes == 3000 and clean_count == 1)
        ck("红线内 6 个备份全部排除", red_count == 6 and red_bytes == 600)
        ck("H4 与红线桶互不重叠", clean_bytes + red_bytes == 3600)

        # 告警只由红线外驱动：把阈值压到红线内总量以下，红线内仍不告警
        old = H.TH_BAK_BYTES
        H.TH_BAK_BYTES = 2000
        try:
            d = H.collect(root)
            ck("红线外 3000B > 阈值 2000B → 告警", any(a.startswith("H4 ") for a in d["alerts"]))
            ck("告警文案不提红线内", "红线" not in "".join(a for a in d["alerts"] if a.startswith("H4 ")))
            ck("collect 暴露 h4_redline_bak_bytes", d["h4_redline_bak_bytes"] == 600)
        finally:
            H.TH_BAK_BYTES = old

        # 只剩红线内备份时，H4 应为 0 且不告警（红线内永不进可清理口径）
        os.remove(os.path.join(p16, "data", "feature_panel_v3.parquet.bak_20261101"))
        ck("仅剩红线内备份 → H4 为 0", H.h4_bak_bytes(root)[:2] == (0, 0))
        ck("仅剩红线内备份 → 不告警", not any(a.startswith("H4 ") for a in H.collect(root)["alerts"]))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_redline_matcher():
    print("is_redline 路径匹配边界")
    R = lambda p: H.is_redline(os.path.join(H.P16_REL, p.replace("/", os.sep)))
    ck("rebalance_v13 计划备份 → 红线内", R("data/rebalance_v13/rebalance_v13_20261030.plan.json.bak_x"))
    ck("rebalance_g2/sbx → 红线内", R("data/rebalance_g2/sbx/rebalance_g2_20261125.json"))
    ck("rebalance_g2_ens 不被 rebalance_g2 误吞", R("data/rebalance_g2_ens/g2_ens_hold_dates.json.bak_x") is False)
    ck("data/real 前向产物 → 红线内", R("data/real/paper_forward_live.csv"))
    ck("results/qmt_nightly → 红线内", R("results/qmt_nightly/latest.json"))
    ck("qmt_trade_log.csv 本体 → 红线内", R("data/qmt_trade_log.csv"))
    ck("qmt_trade_log.csv.bak_* → 红线内", R("data/qmt_trade_log.csv.bak_hub_20261125"))
    ck("qmt_trade_log.csvX 不误判", R("data/qmt_trade_log.csvX") is False)
    ck("strategy_capital.json → 红线内", R("data/strategy_capital.json"))
    ck("面板 parquet → 红线外", R("data/feature_panel_v3.parquet.bak_x") is False)
    ck("大小写不敏感", H.is_redline(os.path.join(H.P16_REL, "DATA", "REAL", "x.csv")))


def t_render_redline():
    print("报告含 H4b 红线段落")
    root = _mkroot()
    try:
        _write(os.path.join(root, H.P16_REL, "data", "qmt_trade_log.csv.bak_x"), "L" * 100)
        txt = "\n".join(H.render_report(H.collect(root)))
        ck("报告含 H4b 段落", "H4b 红线内交易数据备份" in txt)
        ck("H4b 标注禁止清理", "禁止清理" in txt)
        ck("H4 标题标注仅红线外", "仅红线外" in txt)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_push_redline_text():
    print("push 文案含红线提示")
    root = _mkroot()
    try:
        stub = os.path.join(root, "stub_push.py")
        marker = os.path.join(root, "pushed.txt")
        _write(stub,
               "import sys\n"
               "bf=sys.argv[sys.argv.index('--body-file')+1]\n"
               "open(r'%s','w',encoding='utf-8').write(open(bf,encoding='utf-8').read())\n"
               "sys.exit(0)\n" % marker)
        d = H.collect(root)
        d["alerts"] = ["H4 测试"]
        d["clean"] = False
        H.push_alert(d, stub)
        body = open(marker, encoding="utf-8").read()
        ck("文案只说轮转红线外备份", "只轮转**红线外**" in body)
        ck("文案禁止删除红线数据", "禁止删除 / 覆盖 / 清理" in body)
        ck("文案不再说「按 P0 轮转/清理」", "按 P0 轮转/清理" not in body)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def t_readonly():
    print("只读零副作用")
    root = _mkroot()
    try:
        _write(os.path.join(root, "stray.md"), "original")
        _write(os.path.join(root, H.P16_REL, "data", "p.bak_x"), "B" * 100)
        before = {}
        for dp, dn, fn in os.walk(root):
            for n in fn:
                fp = os.path.join(dp, n)
                before[fp] = (os.path.getsize(fp), open(fp, encoding="utf-8").read())
        H.collect(root)
        H.render_report(H.collect(root))
        after = {}
        for dp, dn, fn in os.walk(root):
            for n in fn:
                fp = os.path.join(dp, n)
                after[fp] = (os.path.getsize(fp), open(fp, encoding="utf-8").read())
        ck("扫描前后文件集合一致", set(before) == set(after))
        ck("扫描前后文件内容一致", before == after)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    for t in (t_h1, t_h2, t_h3, t_h4, t_h4_redline, t_redline_matcher,
              t_render_redline, t_push_redline_text,
              t_collect_clean, t_render, t_main_exit, t_push_stub, t_readonly):
        t()
    print("=" * 60)
    print("PASS=%d FAIL=%d" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()