# -*- coding: utf-8 -*-
"""抓取东财行业板块快照 + 本地 Tushare moneyflow T-1，只读。

产物：data/cache/board_em_20261103.json
源失败一律记 fail 并留空，不编造。
"""
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROUTER = os.path.join(PROJ, "scripts", "data_source_router.py")
OUT_BOARD = os.path.join(PROJ, "data", "cache", "board_em_20261103.json")
OUT_MF = os.path.join(PROJ, "data", "cache", "moneyflow_t1_20261103.json")

CODES = ["603986.SH", "001309.SZ", "603529.SH", "002460.SZ", "300223.SZ",
         "000915.SZ", "001205.SZ", "300910.SZ", "000975.SZ", "600489.SH",
         "000906.SZ", "002155.SZ", "603558.SH", "002469.SZ", "300851.SZ"]


def route(src, verdict):
    try:
        subprocess.call([sys.executable, ROUTER, "record", src, verdict],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def fetch_boards():
    url = "https://push2.eastmoney.com/api/qt/clist/get?" + urllib.parse.urlencode({
        "pn": 1, "pz": 200, "po": 1, "np": 1,
        "ut": "bd1d9ddb04089700cf9c27f6f7426281",
        "fltt": 2, "invt": 2, "fid": "f3",
        "fs": "m:90+t:2+f:!50",
        "fields": "f2,f3,f12,f14,f62,f104,f105,f128,f140,f141",
    })
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                               "Referer": "https://quote.eastmoney.com/"})
    raw = json.loads(urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace"))
    diff = (raw.get("data") or {}).get("diff") or []
    return diff


def fetch_moneyflow():
    import pandas as pd
    p = "D:/astock/moneyflow/moneyflow.parquet"
    d = pd.read_parquet(p).reset_index()
    d["trade_date"] = pd.to_datetime(d["trade_date"])
    last = d["trade_date"].max()
    day = d[d["trade_date"] == last]
    out = {"mf_last_date": last.strftime("%Y-%m-%d"), "rows": int(len(day)),
           "unit": "万元(Tushare net_mf_amount)", "items": {}}
    for c in CODES:
        s = day[day["ts_code"] == c]
        if len(s):
            r = s.iloc[0]
            out["items"][c] = {
                "net_mf_amount_wan": float(r["net_mf_amount"]),
                "buy_elg_amount_wan": float(r["buy_elg_amount"]),
                "sell_elg_amount_wan": float(r["sell_elg_amount"]),
            }
    return out


def main():
    res = {"ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        b = fetch_boards()
        route("eastmoney", "ok")
        res["board_count"] = len(b)
        res["boards"] = b
        with open(OUT_BOARD, "w", encoding="utf-8") as f:
            json.dump(b, f, ensure_ascii=False, indent=1)
    except Exception as e:
        route("eastmoney", "fail")
        res["board_err"] = "%s: %s" % (type(e).__name__, e)

    try:
        mf = fetch_moneyflow()
        route("tushare", "ok")
        res["moneyflow"] = mf
        with open(OUT_MF, "w", encoding="utf-8") as f:
            json.dump(mf, f, ensure_ascii=False, indent=1)
    except Exception as e:
        route("tushare", "fail")
        res["moneyflow_err"] = "%s: %s" % (type(e).__name__, e)

    print(json.dumps(res, ensure_ascii=False)[:1200])
    with open(os.path.join(PROJ, "data", "cache", "pre_extras_20261103.json"), "w",
              encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
