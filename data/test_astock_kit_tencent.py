# coding: utf-8
"""astock_kit 腾讯链路回归 — 2026-11-28 追平 a-stock-data V3.10.5 时补。

用法:
    python -X utf8 data/test_astock_kit_tencent.py            # 含联网用例
    python -X utf8 data/test_astock_kit_tencent.py --offline  # 只跑离线用例

覆盖:
  A 前缀路由（V3.7.1 修复点）: 000300.SH 曾被判成深市 → em_secid 0.000300（深康佳A）
  B tencent_kline 参数校验 + 真实取数（日线/分钟/北交所拒绝/负价口径）
  C tencent_ticks 真实取数 + 序号/时间/方向自洽 + 竞价笔存在
  D 接头算法（同一份明细、拆笔副本）离线构造
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data import astock_kit as K  # noqa: E402

PASS = [0]
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS[0] += 1
        print("PASS  " + name)
    else:
        FAIL.append(name)
        print("FAIL  " + name + ("  | " + str(detail) if detail else ""))


def check_raises(name, fn, exc_type):
    try:
        fn()
    except exc_type as e:
        check(name, True, "")
        return str(e)
    except Exception as e:  # noqa: BLE001
        check(name, False, "抛了 %s: %s" % (type(e).__name__, e))
        return ""
    check(name, False, "没有抛异常")
    return ""


def test_prefix():
    cases = {
        "000300.SH": "sh", "000016.SH": "sh", "000905.SH": "sh",
        "600160.SH": "sh", "000001.SZ": "sz", "300750.SZ": "sz",
        "920982.BJ": "bj", "920982": "bj", "600519": "sh",
        "000300": "sh",          # 沪指数白名单
        "sh000001": "sh", "sz399006": "sz", "bj920982": "bj",
        "688146.SH": "sh", "510300.SH": "sh",
    }
    for code, want in cases.items():
        got = K.get_prefix(code)
        check("get_prefix(%s) == %s" % (code, want), got == want, got)
    check("em_secid(000300.SH) == 1.000300", K.em_secid("000300.SH") == "1.000300", K.em_secid("000300.SH"))
    check("em_secid(000016.SH) == 1.000016", K.em_secid("000016.SH") == "1.000016", K.em_secid("000016.SH"))
    check("em_secid(000001.SZ) == 0.000001", K.em_secid("000001.SZ") == "0.000001", K.em_secid("000001.SZ"))


def test_kline_offline():
    check_raises("tencent_kline 北交所抛 ValueError", lambda: K.tencent_kline("920982"), ValueError)
    check_raises("tencent_kline 分钟线带 adjust 抛 ValueError",
                 lambda: K.tencent_kline("600160", period="m5", adjust="qfq"), ValueError)
    check_raises("tencent_kline 分钟线带 start 抛 ValueError",
                 lambda: K.tencent_kline("600160", period="m5", start="2026-01-01"), ValueError)
    check_raises("tencent_kline 分钟线 count 越界抛 ValueError",
                 lambda: K.tencent_kline("600160", period="m5", count=500), ValueError)
    check_raises("tencent_kline adjust 非法抛 ValueError",
                 lambda: K.tencent_kline("600160", adjust="none"), ValueError)
    check_raises("tencent_kline period 非法抛 ValueError",
                 lambda: K.tencent_kline("600160", period="m7"), ValueError)


def test_kline_live():
    rows = K.tencent_kline("600160", count=2)
    check("日线返回 2 根", len(rows) == 2, len(rows))
    if rows:
        r = rows[-1]
        check("日线字段齐全", set(("code", "adjust", "date", "open", "high", "low", "close", "volume")) <= set(r), sorted(r))
        check("日线 code 带前缀", r["code"] == "sh600160", r["code"])
        check("日线 adjust 默认 qfq", r["adjust"] == "qfq", r["adjust"])
        check("日线 high >= low", r["high"] >= r["low"], (r["high"], r["low"]))
        check("日线日期升序", rows[0]["date"] < rows[-1]["date"], (rows[0]["date"], rows[-1]["date"])) if len(rows) > 1 else None
    raw = K.tencent_kline("600160", adjust="", count=2)
    check("不复权 adjust 标记为 none", raw and raw[-1]["adjust"] == "none", raw[-1]["adjust"] if raw else None)
    m5 = K.tencent_kline("300750", period="m5", count=5)
    check("分钟线返回 5 根", len(m5) == 5, len(m5))
    if m5:
        check("分钟线有 datetime", "datetime" in m5[-1] and m5[-1]["datetime"][4] == "-", m5[-1].get("datetime"))
        check("分钟线时间升序", [x["datetime"] for x in m5] == sorted(x["datetime"] for x in m5))
        tr = m5[-1].get("turnover_rate_pct")
        check("分钟线换手率是百分数量级", tr is None or 0 <= tr < 100, tr)


def test_ticks_offline():
    # 构造：rows 有三秒，接头区从第 2 笔（整秒分界）起
    def rec(t, seq, price):
        return {"seq": seq, "time": t, "price": price, "change": 0.0, "volume": 1.0, "amount": 1.0, "side": "B"}
    rows = [rec("09:30:00", 10, 1.0), rec("09:30:03", 11, 1.1), rec("09:30:03", 12, 1.2),
            rec("09:30:06", 13, 1.3), rec("09:30:06", 14, 1.4), rec("09:30:09", 15, 1.5),
            rec("09:30:12", 16, 1.6)]
    k = K._tick_boundary(rows)
    check("_tick_boundary 找到第一个整秒分界", k == 1, k)
    e = K._tick_anchor_end(rows, k)
    check("_tick_anchor_end 至少 5 笔后截断", e is not None and e - k >= K._TICK_ANCHOR, e)
    batch = [rec("09:29:57", 6, 0.6), rec("09:30:00", 7, 1.0), rec("09:30:03", 8, 1.1),
             rec("09:30:03", 9, 1.2), rec("09:30:06", 10, 1.3), rec("09:30:06", 11, 1.4),
             rec("09:30:09", 12, 1.5), rec("09:30:12", 13, 1.6)]   # 接头区后必须还有更晚一秒的成交
    j = K._tick_junction(rows, batch)
    check("_tick_junction 同内容可接头", j is not None, j)
    bad = [dict(r) for r in batch]
    bad[3]["price"] = 9.9
    check("_tick_junction 内容不同不接头", K._tick_junction(rows, bad) is None)


def test_ticks_live():
    out = K.tencent_ticks("000001")
    check("逐笔返回结构完整", set(("date", "code", "records", "missing_seq", "complete")) <= set(out), sorted(out))
    recs = out["records"]
    check("逐笔非空", len(recs) > 0, len(recs))
    if recs:
        check("逐笔 seq 从 0 起且连续递增",
              recs[0]["seq"] == 0 and all(b["seq"] == a["seq"] + 1 for a, b in zip(recs, recs[1:])),
              (recs[0]["seq"], recs[-1]["seq"], len(recs)))
        check("逐笔 time 不倒退", all(b["time"] >= a["time"] for a, b in zip(recs, recs[1:])))
        check("逐笔 side 合法", all(r["side"] in ("B", "S", "M") for r in recs))
        check("逐笔 amount/volume 为正", all(r["amount"] >= 0 and r["volume"] >= 0 for r in recs))
        auction = [r for r in recs if r["time"] < "09:30:00"]
        check("存在开盘集合竞价笔（09:30 前）", len(auction) >= 1, len(auction))
        # 上游文档写「集合竞价多为 M」，但实测不保证：平安银行 2026-11-27 竞价那笔是 B。
        # 所以只校验价格为正并打印方向分布，不作为断言。
        check("竞价笔价格为正", all(r["price"] > 0 for r in auction),
              [(r["time"], r["price"], r["side"]) for r in auction][:3])
        print("      [info] 竞价笔: " + str([(r["time"], r["price"], r["volume"], r["side"]) for r in auction][:5]))
    check_raises("逐笔 北交所抛 ValueError", lambda: K.tencent_ticks("920982"), ValueError)
    check_raises("逐笔 指数抛 ValueError", lambda: K.tencent_ticks("sh000001"), ValueError)


def test_quote_live():
    q = K.tencent_quote(["600160.SH", "000300.SH", "600160"])
    check("后缀式代码能取到行情（旧版拼成 sh600160.SH 静默返回空）",
          "600160.SH" in q and q["600160.SH"]["price"] > 0, list(q))
    check("沪指数 000300.SH 取到指数报价", "000300.SH" in q and bool(q["000300.SH"]["name"]), list(q))
    if "600160.SH" in q:
        v = q["600160.SH"]
        check("总市值 >= 流通市值（下标 44/45 未写反）",
              v["mcap_yi"] + 1e-6 >= v["float_mcap_yi"], (v["mcap_yi"], v["float_mcap_yi"]))
        check("is_stale 字段存在且正常票为 False", v.get("is_stale") is False, v.get("is_stale"))


def main():
    offline = "--offline" in sys.argv
    test_prefix()
    test_kline_offline()
    test_ticks_offline()
    if not offline:
        test_kline_live()
        test_ticks_live()
        test_quote_live()
    print("\n%d passed, %d failed" % (PASS[0], len(FAIL)))
    if FAIL:
        print("失败项: " + "; ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())