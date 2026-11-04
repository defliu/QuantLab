# coding: utf-8
"""hub append_ledger 原子写 分支矩阵回归（2026-11-05，op 亲写）。

只读/临时目录，绝不碰生产账本。覆盖：首次写、去重、追加时历史字节级保留、
BOM+CRLF 保留、V13 8 列不变 + order_id 来源戳、表头不一致 ABORT、
备份失败 ABORT、写失败 ABORT 且 tmp 清理、同日只备份一次、非法成交跳过、
以及 /report 的 503 重试契约静态检查。

复现：D:/Python311/python.exe _test_hub_atomic.py
"""
from __future__ import print_function

import io
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import qmt_signal_hub as H  # noqa: E402

PASS = 0
FAIL = 0


def ck(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("  [FAIL] " + msg)


def _b(p):
    with open(p, "rb") as f:
        return f.read()


def _fills(n=1, prefix="603558.SH"):
    return [{"code": prefix, "side": "BUY", "vol": 3500 + i, "price": 11.53 + i}
            for i in range(n)]


def main():
    global PASS, FAIL
    tmp = tempfile.mkdtemp(prefix="p16_hub_atomic_")
    try:
        # ---- A. G2 基本写入 / 去重 / 历史字节保留 ----
        g2 = os.path.join(tmp, "g2_trade_log.csv")
        n = H.append_ledger(g2, "g2", "67014907", _fills(), "g2-20261105-abc")
        ck(n == 1, "A1 首次写入返回 1")
        raw1 = _b(g2)
        ck(raw1.startswith(",".join(H.LEDGER_COLS["g2"]).encode("utf-8")),
           "A1 header = LEDGER_COLS[g2]")
        ck(raw1.count(b"\n") == 2, "A1 header + 1 行")
        ck(b"exec:g2-20261105-abc" in raw1, "A1 remark 保留 sid（归属红线不削弱）")
        ck(b"exec_shell" in raw1, "A1 reason 列写入")

        n2 = H.append_ledger(g2, "g2", "67014907", _fills(), "g2-20261105-abc")
        ck(n2 == 0, "A2 重复回报返回 0（去重键不变）")
        ck(_b(g2) == raw1, "A2 文件字节零变更")

        n3 = H.append_ledger(g2, "g2", "67014907", _fills(1, "300223.SZ"),
                             "g2-20261105-def")
        ck(n3 == 1, "A3 新成交追加返回 1")
        raw3 = _b(g2)
        ck(raw3.startswith(raw1), "A3 历史行字节级保留（不重新格式化）")
        ck(len(raw3) > len(raw1), "A3 新行已追加")

        # ---- B. V13 列结构零变更 + order_id 来源戳 ----
        v13 = os.path.join(tmp, "qmt_trade_log.csv")
        n4 = H.append_ledger(v13, "v13", "67014907", _fills(), "v13-20261105-xyz",
                             reason="exec_shell")
        ck(n4 == 1, "B1 V13 首次写入返回 1")
        with io.open(v13, "r", encoding="utf-8", newline="") as f:
            lines = f.read().splitlines()
        ck(len(lines[0].split(",")) == 8, "B2 V13 表头仍 8 列（旧链解析器零破坏）")
        ck(lines[0].split(",") == H.LEDGER_COLS["v13"], "B2 V13 列名不变")
        ck(len(lines[1].split(",")) == 8, "B2 V13 新行仍 8 列")
        ck("src=exec_shell" in lines[1], "B3 V13 order_id 承载来源戳")
        ck("sid=v13-20261105" in lines[1], "B3 来源戳含 sid 前缀")

        n5 = H.append_ledger(v13, "v13", "67014907", _fills(), "v13-20261105-xyz",
                             reason="backfill")
        ck(n5 == 0, "B4 重复回报仍被去重（不因 reason 变化而重复记账）")

        # ---- C. BOM + CRLF 字节级保留 ----
        crlf = os.path.join(tmp, "crlf_trade_log.csv")
        hdr = ",".join(H.LEDGER_COLS["g2"])
        seed = (b"\xef\xbb\xbf" + hdr.encode("utf-8") + b"\r\n" +
                b"2026-11-04 09:46:11,67014907,603165.SH,BUY,3400,11.79,,,,\r\n")
        with open(crlf, "wb") as f:
            f.write(seed)
        n6 = H.append_ledger(crlf, "g2", "67014907", _fills(), "g2-20261105-crlf")
        ck(n6 == 1, "C1 CRLF 账本追加成功")
        after = _b(crlf)
        ck(after.startswith(seed), "C2 原始 BOM+CRLF 字节前缀完全保留")
        ck(b"\r\n" in after[len(seed):], "C2 新行沿用 CRLF（不混用换行符）")

        # ---- D. ABORT 分支：任何失败都不写任何字节 ----
        bad = os.path.join(tmp, "bad_header.csv")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("time,code,WrongCol\n2026-11-05,x,y\n")
        before = _b(bad)
        ck(H.append_ledger(bad, "g2", "67014907", _fills(), "s") < 0,
           "D1 表头不一致返回 ABORT")
        ck(_b(bad) == before, "D1 表头不一致时文件零变更")

        orig_copy = H.shutil.copy2

        def boom(*a, **k):
            raise IOError("stub backup failure")

        H.shutil.copy2 = boom
        p_bak = os.path.join(tmp, "backup_fail.csv")
        with open(p_bak, "w", encoding="utf-8") as f:
            f.write(hdr + "\n")
        b_before = _b(p_bak)
        ck(H.append_ledger(p_bak, "g2", "67014907", _fills(), "s") < 0,
           "D2 备份失败返回 ABORT")
        ck(_b(p_bak) == b_before, "D2 备份失败时账本零变更")
        H.shutil.copy2 = orig_copy

        orig_replace = H.os.replace

        def boom2(*a, **k):
            raise IOError("stub replace failure")

        H.os.replace = boom2
        p_w = os.path.join(tmp, "write_fail.csv")
        with open(p_w, "w", encoding="utf-8") as f:
            f.write(hdr + "\n")
        w_before = _b(p_w)
        ck(H.append_ledger(p_w, "g2", "67014907", _fills(), "s") < 0,
           "D3 写失败返回 ABORT")
        H.os.replace = orig_replace
        ck(_b(p_w) == w_before, "D3 写失败时账本零变更")
        ck(not os.path.exists(p_w + ".tmp_hub"), "D3 tmp 已清理")

        # ---- E. 同日只备份一次 / 非法成交 ----
        p_day = os.path.join(tmp, "same_day.csv")
        H.append_ledger(p_day, "g2", "67014907", _fills(1, "A.SZ"), "s1")
        H.append_ledger(p_day, "g2", "67014907", _fills(1, "B.SZ"), "s2")
        baks = [x for x in os.listdir(tmp) if ".bak_hub_" in x and x.startswith("same_day")]
        ck(len(baks) == 1, "E1 同日只留一份 .bak_hub 备份")
        n_bad = H.append_ledger(p_day, "g2", "67014907",
                                [{"code": "", "side": "BUY", "vol": 100, "price": 1.0},
                                 {"code": "A.SZ", "side": "BUY", "vol": 0, "price": 1.0},
                                 {"code": "A.SZ", "side": "BUY", "vol": 100, "price": 0.0}], "s3")
        ck(n_bad == 0, "E2 非法成交全部跳过，不写行")
        ck(H.append_ledger(p_day, "g2", "67014907", [], "s4") == 0,
           "E3 fills 空返回 0（正常，非 ABORT）")

        # ---- F. /report 503 契约静态检查 ----
        with io.open(os.path.join(HERE, "qmt_signal_hub.py"), "r", encoding="utf-8") as f:
            src = f.read()
        ck("if n < 0:" in src, "F1 /report 有 ABORT 分支")
        ck("503" in src and "ledger_aborted" in src, "F1 ABORT 返回 503 触发执行壳重试")
        ck("import shutil" in src, "F2 hub 已导入 shutil")
        ck("账本原子写失败" in src, "F2 原子写失败有日志")

        print("\n=== hub 原子写分支矩阵：%d PASS / %d FAIL ===" % (PASS, FAIL))
        return 1 if FAIL else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
