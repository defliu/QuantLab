# -*- coding: utf-8 -*-
"""只读复核：今天两台客户端的 FormulaOutput 是否在被写、有没有主号两模型的行。"""
import datetime
import glob
import os
import re

BASES = [r"D:\国金QMT交易端模拟", r"D:\QMT交易端模拟"]
TODAY = "20261103"

for base in BASES:
    tag = os.path.basename(base)
    logs = glob.glob(os.path.join(base, "userdata", "log", "XtClient_FormulaOutput_%s.log" % TODAY))
    if not logs:
        print("[%s] 今日 FormulaOutput 不存在" % tag)
        continue
    for f in logs:
        st = os.stat(f)
        txt = open(f, encoding="utf-8", errors="replace").read()
        print("[%s] %s bytes=%d mtime=%s lines=%d" % (
            tag, os.path.basename(f), st.st_size,
            datetime.datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S"),
            txt.count("\n")))
        for m in ("G2_EXEC", "V13_EXEC", "G2_SELFCONTAINED", "EXEC_SBX"):
            hits = [l for l in txt.split("\n") if m in l]
            print("   %-18s lines=%d  last=%s" % (m, len(hits), (hits[-1][:150] if hits else "-")))
        key = [l for l in txt.split("\n") if "INIT" in l and "BUILD_TAG" in l]
        print("   INIT rows=%d  tail=%s" % (len(key), (key[-3:] if key else [])))
    main_logs = glob.glob(os.path.join(base, "userdata", "log", "XtClient_%s.log" % TODAY))
    for f in main_logs:
        st = os.stat(f)
        print("[%s] 主日志 %s bytes=%d mtime=%s" % (
            tag, os.path.basename(f), st.st_size,
            datetime.datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S")))
