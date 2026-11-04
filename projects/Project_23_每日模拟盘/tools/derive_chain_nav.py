# coding: utf-8
"""现链逐日 NAV 派生（只读，2026-11-05）。

背景：10-22 的 `results/*_live_nav.csv` 是旧链（70180771/文件桥/xtquant）产物，
末行停在 10-20/10-21；现链（执行壳 + hub /report）**没有逐日实盘 NAV 生产者**。
本脚本从「现链账本 + D:/astock 行情」重建逐日 NAV，供 P23 对照读取。

硬约束：
  * 只读账本 / 资金池 / 行情；输出只落 `results/derived/`，**绝不覆盖**
    `results/*_live_nav.csv`、绝不写 `D:/QMT_POOL` 或资金池 JSON。
  * 「历史缺口如实留空、不插值」：price<=0 / vol<=0 / 当日缺行情 →
    该日 total_asset 留空 + trusted=False，不用昨收或成本价猜。
  * 口径断代：默认起点 20261029（执行壳上主号首日）；此前旧链历史**不纳入**，
    起始现金按 10 万/策略重建，因此绝对收益与资金池快照不可直接比较，
    本序列只用于「逐日形状 / 跟踪差 / 相关性」对照。

来源戳：
  G2  账本 `reason` 列：exec_shell（自动）/ *_backfill（人工补记）
  V13 账本无 reason 列（12+ 消费方按固定 8 列解析，不能加列）；hub 自 2026-11-05
      起把来源写进本就为空的 `order_id` 列：`src=exec_shell|sid=...`。

用法：D:/Python311/python.exe tools/derive_chain_nav.py [--out-dir <dir>]
"""
from __future__ import print_function

import argparse
import csv
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
P23 = os.path.dirname(HERE)
P16 = os.path.join(os.path.dirname(P23), "Project_16_LightGBM股票大师")
sys.path.insert(0, P23)

G2_LEDGER = r"D:\QMT_POOL\g2_bridge\g2_trade_log.csv"
V13_LEDGER = os.path.join(P16, "data", "qmt_trade_log.csv")
DEFAULT_OUT = os.path.join(P23, "results", "derived")

CHAIN_START = "20261029"          # 执行壳上主号首日
START_CAPITAL = 100000.0
FIELDS = ["date", "cash", "market_value", "total_asset", "n_positions",
          "trusted", "n_fills", "source_mix", "note"]


def parse_source(row, style):
    """返回 (source, is_manual)。旧链历史无法判定时返回 unknown。"""
    if style == "g2":
        v = (row.get("reason") or "").strip().lower()
        if not v:
            return "unknown", False
        return v, ("backfill" in v)
    oid = (row.get("order_id") or "").strip()
    if oid.startswith("src="):
        v = oid.split("|", 1)[0][4:]
        return v or "unknown", ("backfill" in v.lower())
    return "unknown", False


def parse_ledger(path, style, start=CHAIN_START, end=None):
    """读账本 → [{date, code, side, vol, price, source, manual, valid, why}]。"""
    if not os.path.exists(path):
        return []
    rows = []
    with io.open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            t = (r.get("time") or "").strip()
            d = t[:10].replace("-", "")
            if not d or d < start or (end and d > end):
                continue
            code = (r.get("code") or "").strip()
            side = (r.get("side") or "").strip().upper()
            src, manual = parse_source(r, style)
            try:
                vol = int(float(r.get("vol") or 0))
                px = float(r.get("price") or 0)
            except (TypeError, ValueError):
                vol, px = 0, 0.0
            why = ""
            if not code or side not in ("BUY", "SELL"):
                why = "bad_code_or_side"
            elif vol <= 0:
                why = "vol_le_0"          # QMT position vol=0 清仓残留，不算成交
            elif px <= 0:
                why = "price_le_0"        # 历史 price=0 缺口，禁止猜测回填
            rows.append({"date": d, "code": code, "side": side, "vol": vol,
                         "price": px, "source": src, "manual": manual,
                         "valid": (why == ""), "why": why})
    return rows


def rebuild(rows, dates, price_fn, start_capital=START_CAPITAL):
    """纯函数：按交易日历重建逐日 NAV。price_fn(date, code) -> close 或 None。

    每天：先应用当日成交（BUY 减现金加仓 / SELL 加现金减仓，不含费），
    再按当日 close 盯市。任一持仓缺当日行情 → total_asset 留空、trusted=False。
    """
    by_date = {}
    for r in rows:
        by_date.setdefault(r["date"], []).append(r)
    cash = float(start_capital)
    net = {}
    out = []
    for d in dates:
        note = []
        n_fills = 0
        srcs = []
        for r in by_date.get(d, []):
            srcs.append(r["source"])
            if not r["valid"]:
                note.append("%s:%s" % (r["code"], r["why"]))
                continue
            amt = r["vol"] * r["price"]
            if r["side"] == "BUY":
                cash -= amt
                net[r["code"]] = net.get(r["code"], 0) + r["vol"]
            else:
                cash += amt
                net[r["code"]] = net.get(r["code"], 0) - r["vol"]
                if net[r["code"]] <= 0:
                    net.pop(r["code"], None)
            n_fills += 1
        held = dict((c, v) for c, v in net.items() if v > 0)
        mv, missing = 0.0, []
        for c, v in held.items():
            px = price_fn(d, c)
            if px is None or px <= 0:
                missing.append(c)
            else:
                mv += v * px
        trusted = (not missing) and (not note)
        if missing:
            note.append("missing_close:%s" % ",".join(sorted(missing)))
        out.append({
            "date": d, "cash": round(cash, 2),
            "market_value": round(mv, 2) if trusted else "",
            "total_asset": round(cash + mv, 2) if trusted else "",
            "n_positions": len(held), "trusted": trusted,
            "n_fills": n_fills,
            "source_mix": ",".join(sorted(set(srcs))) if srcs else "",
            "note": ";".join(note),
        })
    return out


def _csv_date(d):
    """20261029 -> 2026-10-29（P23 现有 nav.csv 的日期格式）。"""
    return "%s-%s-%s" % (d[:4], d[4:6], d[6:8])


def write_nav(path, rows):
    if not os.path.isdir(os.path.dirname(path)):
        os.makedirs(os.path.dirname(path))
    tmp = path + ".tmp_nav"
    with io.open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            rr = dict(r)
            rr["date"] = _csv_date(rr["date"])
            w.writerow(rr)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=DEFAULT_OUT)
    ap.add_argument("--start", default=CHAIN_START)
    ap.add_argument("--end", default="", help="YYYYMMDD，缺省用行情最新交易日")
    args = ap.parse_args()
    try:
        from paper.data import QuotePanel
    except Exception as e:
        print("[FAIL] 无法导入 paper.data.QuotePanel: %r" % (e,))
        return 2

    # 行情面板区间：start 往前 10 天（供 pre_close），end 用今天
    import datetime
    end_dt = args.end or datetime.datetime.now().strftime("%Y%m%d")
    try:
        qp = QuotePanel("%s-%s-%s" % (args.start[:4], args.start[4:6], args.start[6:8]),
                        "%s-%s-%s" % (end_dt[:4], end_dt[4:6], end_dt[6:8]))
    except Exception as e:
        print("[FAIL] 行情面板构造失败: %r" % (e,))
        return 2
    import pandas as pd
    dates = sorted(set(pd.Timestamp(d).strftime("%Y%m%d") for d in qp.trading_dates()))
    dates = [d for d in dates if args.start <= d <= end_dt]
    if not dates:
        print("[WARN] 行情面板在 %s~%s 无交易日，不产生产物" % (args.start, end_dt))
        return 0

    def price_fn(d, c):
        bar = qp.bar(_csv_date(d), c)
        if not bar:
            return None
        try:
            return float(bar.get("close"))
        except (TypeError, ValueError):
            return None

    summary = []
    for style, path, name in (("g2", G2_LEDGER, "g2"), ("v13", V13_LEDGER, "v13")):
        rows = parse_ledger(path, style, start=args.start, end=end_dt)
        nav = rebuild(rows, dates, price_fn)
        out = os.path.join(args.out_dir, "derived_%s_nav.csv" % name)
        write_nav(out, nav)
        n_manual = sum(1 for r in rows if r["manual"])
        n_bad = sum(1 for r in rows if not r["valid"])
        n_untrusted = sum(1 for x in nav if not x["trusted"])
        summary.append("%s: %d 日 / %d 笔现链成交（人工 %d / 无效 %d）/ 不可信日 %d -> %s"
                       % (name, len(nav), len(rows), n_manual, n_bad, n_untrusted, out))
    for s in summary:
        print(s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
