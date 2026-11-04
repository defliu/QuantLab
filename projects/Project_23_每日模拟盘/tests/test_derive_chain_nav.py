# coding: utf-8
"""derive_chain_nav 纯函数分支矩阵回归（2026-11-05，op 亲写）。

只读/临时目录，绝不碰生产账本或 results/*.csv。
覆盖：来源戳解析（g2 reason / v13 order_id src= / unknown / backfill）、
账本日期过滤与非法行、rebuild 的现金/持仓/盯市/缺行情留空/多日结转、
write_nav 的列与日期格式、以及「绝不写生产 live_nav」静态契约。

复现：D:/Python311/python.exe tests/test_derive_chain_nav.py
"""
from __future__ import print_function

import csv
import io
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
P23 = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(P23, "tools"))
import derive_chain_nav as D  # noqa: E402

PASS = 0
FAIL = 0


def ck(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("  [FAIL] " + msg)


def main():
    global PASS, FAIL
    tmp = tempfile.mkdtemp(prefix="p23_derive_nav_")
    try:
        # ---- A. parse_source ----
        ck(D.parse_source({"reason": "exec_shell"}, "g2") == ("exec_shell", False),
           "A1 g2 自动回写")
        ck(D.parse_source({"reason": "exec_shell_backfill"}, "g2") ==
           ("exec_shell_backfill", True), "A2 g2 人工补记可判定")
        ck(D.parse_source({"reason": "stop_backfill"}, "g2")[1] is True,
           "A2 g2 止损补记也判定人工")
        ck(D.parse_source({"order_id": "src=exec_shell|sid=v13-abc"}, "v13") ==
           ("exec_shell", False), "A3 v13 order_id 来源戳")
        ck(D.parse_source({"order_id": "src=backfill|sid=x"}, "v13")[1] is True,
           "A3 v13 backfill 可判定")
        ck(D.parse_source({"order_id": "4456932500287512249"}, "v13") ==
           ("unknown", False), "A4 旧链真实委托号不误判")
        ck(D.parse_source({}, "g2") == ("unknown", False), "A4 空行 unknown")

        # ---- B. parse_ledger ----
        p = os.path.join(tmp, "v13.csv")
        hdr = "time,code,side,vol,price,score,order_id,account_id\n"
        body = (
            "2026-10-20 09:33:09,001378.SZ,BUY,1000,19.9,80.0,1,67014907\n"   # 旧链，应被过滤
            "2026-11-04 09:46:11,603165.SH,BUY,3400,11.79,,src=exec_shell|sid=v13-a,67014907\n"
            "2026-11-04 09:46:11,603558.SH,BUY,3500,11.52,,src=exec_shell|sid=v13-a,67014907\n"
            "2026-11-04 14:30:50,300223.SZ,SELL,0,0.0,,,67014907\n"           # vol=0 残留
            "2026-11-05 09:40:00,600000.SH,BUY,100,0.0,,,67014907\n"          # price=0 缺口
        )
        with io.open(p, "w", encoding="utf-8", newline="") as f:
            f.write(hdr + body)
        rows = D.parse_ledger(p, "v13", start="20261029", end="20261105")
        ck(len(rows) == 4, "B1 旧链历史被起点过滤（4 行现链）")
        valid = [r for r in rows if r["valid"]]
        ck(len(valid) == 2, "B2 vol=0 / price=0 两行判 invalid")
        ck(set(r["why"] for r in rows if not r["valid"]) ==
           set(["vol_le_0", "price_le_0"]), "B2 缺口原因如实标注")
        ck(all(r["source"] == "exec_shell" for r in valid), "B3 v13 来源戳解析")
        ck(all(not r["manual"] for r in valid), "B3 自动回写非人工")
        ck(D.parse_ledger(os.path.join(tmp, "nope.csv"), "v13") == [],
           "B4 账本缺失返回空（不抛异常）")

        g2p = os.path.join(tmp, "g2.csv")
        with io.open(g2p, "w", encoding="utf-8", newline="") as f:
            f.write("time,account_id,code,side,vol,price,order_id,remark,reason\n")
            f.write("2026-11-04 09:58:41,67014907,300223.SZ,SELL,100,102.91,,x,stop_backfill\n")
        grows = D.parse_ledger(g2p, "g2", start="20261029")
        ck(len(grows) == 1 and grows[0]["manual"] is True, "B5 g2 backfill 判定")

        # ---- C. rebuild 纯函数 ----
        dates = ["20261103", "20261104", "20261105"]
        prices = {("20261103", "603165.SH"): 11.70,
                  ("20261104", "603165.SH"): 11.90,
                  ("20261105", "603165.SH"): 12.00,
                  ("20261103", "603558.SH"): 11.50,
                  ("20261104", "603558.SH"): 11.60,
                  ("20261105", "603558.SH"): 11.55}
        pf = lambda d, c: prices.get((d, c))
        nav0 = D.rebuild([], dates, pf)
        ck(all(x["trusted"] for x in nav0), "C1 空账本全现金、可信")
        ck(all(x["total_asset"] == 100000.0 for x in nav0), "C1 起始现金 10 万")

        buy = [{"date": "20261104", "code": "603165.SH", "side": "BUY", "vol": 1000,
                "price": 11.80, "source": "exec_shell", "manual": False,
                "valid": True, "why": ""}]
        nav1 = D.rebuild(buy, dates, pf)
        ck(nav1[0]["total_asset"] == 100000.0, "C2 成交前一日不受影响")
        ck(abs(nav1[1]["cash"] - (100000.0 - 11800.0)) < 1e-6, "C2 BUY 扣现金")
        ck(abs(nav1[1]["total_asset"] - (88200.0 + 1000 * 11.90)) < 1e-6,
           "C2 按当日 close 盯市")
        ck(nav1[2]["n_positions"] == 1, "C2 持仓跨日结转")

        sell = [{"date": "20261105", "code": "603165.SH", "side": "SELL", "vol": 1000,
                 "price": 12.10, "source": "exec_shell", "manual": False,
                 "valid": True, "why": ""}]
        nav2 = D.rebuild(buy + sell, dates, pf)
        ck(nav2[2]["n_positions"] == 0, "C3 SELL 后持仓归零")
        ck(abs(nav2[2]["total_asset"] - (88200.0 + 12100.0)) < 1e-6,
           "C3 SELL 回补现金且不再盯市")

        pf_missing = lambda d, c: None if (d == "20261105" and c == "603165.SH") else prices.get((d, c))
        nav3 = D.rebuild(buy, dates, pf_missing)
        ck(nav3[2]["trusted"] is False, "C4 缺行情当日 trusted=False")
        ck(nav3[2]["total_asset"] == "", "C4 缺行情 total_asset 留空（不插值）")
        ck("missing_close" in nav3[2]["note"], "C4 缺口原因留痕")

        bad = [{"date": "20261104", "code": "600000.SH", "side": "BUY", "vol": 100,
                "price": 0.0, "source": "unknown", "manual": False,
                "valid": False, "why": "price_le_0"}]
        nav4 = D.rebuild(bad, dates, pf)
        ck(nav4[1]["n_fills"] == 0 and nav4[1]["trusted"] is False,
           "C5 price=0 不计成交且当日不可信")
        ck("price_le_0" in nav4[1]["note"], "C5 缺口原因留痕")
        ck(D.rebuild(buy, dates, pf, start_capital=50000.0)[0]["total_asset"] == 50000.0,
           "C6 起始现金参数生效")

        # ---- D. write_nav ----
        out = os.path.join(tmp, "out", "derived_g2_nav.csv")
        D.write_nav(out, nav1)
        ck(os.path.exists(out), "D1 输出文件生成")
        with io.open(out, "r", encoding="utf-8", newline="") as f:
            got = list(csv.DictReader(f))
        ck(len(got) == 3 and got[0]["date"] == "2026-11-03", "D1 日期格式对齐 P23")
        ck(list(got[0].keys()) == D.FIELDS, "D1 列结构与 FIELDS 一致")
        ck(not os.path.exists(out + ".tmp_nav"), "D1 tmp 已清理")

        # ---- E. 静态契约 ----
        with io.open(os.path.join(P23, "tools", "derive_chain_nav.py"), "r",
                     encoding="utf-8") as f:
            src = f.read()
        ck("derived" in src and "derived_" in src, "E1 输出落 derived 子目录")
        ck("os.replace" in src, "E1 原子写")
        ck("DEFAULT_OUT" in src, "E1 默认输出目录常量")
        ck("G2_LEDGER" in src and "V13_LEDGER" in src, "E2 读现链两账本")
        ck("CHAIN_START" in src, "E2 口径断代起点显式")

        print("\n=== derive_chain_nav 分支矩阵：%d PASS / %d FAIL ===" % (PASS, FAIL))
        return 1 if FAIL else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
