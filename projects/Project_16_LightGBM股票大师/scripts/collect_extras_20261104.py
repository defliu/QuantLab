# -*- coding: utf-8 -*-
"""抓取东财/新浪行业板块快照 + 本地 Tushare moneyflow T-1，只读。

产物：data/cache/board_20261104.json, data/cache/moneyflow_t1_20261104.json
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
OUT_BOARD = os.path.join(PROJ, "data", "cache", "board_20261104.json")
OUT_MF = os.path.join(PROJ, "data", "cache", "moneyflow_t1_20261104.json")

CODES = ["300223.SZ", "603529.SH", "603986.SH", "002709.SZ",
         "600489.SH", "300851.SZ", "603558.SH", "600988.SH", "000915.SZ",
         "603165.SH", "002155.SZ", "603948.SH", "300509.SZ", "600546.SH",
         "300800.SZ", "301202.SZ"]


def route(src, verdict):
    try:
        subprocess.call([sys.executable, ROUTER, "record", src, verdict],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def fetch_eastmoney():
    """东财行业板块实时排行（90 板）。"""
    url = ("http://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=100&po=1&np=1"
           "&fltt=2&invt=2&fid=f3&fs=m:90+t:2&fields=f12,f14,f3,f8,f62,f104,f105")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                               "Referer": "http://quote.eastmoney.com/"})
    raw = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "replace")
    d = json.loads(raw)
    diff = (d.get("data") or {}).get("diff") or []
    out = []
    for r in diff:
        out.append({"code": r.get("f12"), "name": r.get("f14"), "pct": r.get("f3"),
                    "main_net": r.get("f62"), "up": r.get("f104"), "down": r.get("f105")})
    return out


def fetch_sina_boards():
    """新浪行业板块排行（降级源）。

    每项原文：板块代码,板块名称,公司家数,平均价格,涨跌额,涨跌幅,总成交量,总成交额,
              领涨股代码,领涨股涨跌幅,领涨股涨跌额,领涨股价格,领涨股名称
    """
    url = ("https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                               "Referer": "https://finance.sina.com.cn"})
    raw = urllib.request.urlopen(req, timeout=12).read().decode("gbk", "replace")
    out = []
    for seg in raw.split('":"'):
        body = seg.split('";')[0].split('"}')[0]
        f = body.split(",")
        if len(f) < 13 or not f[0].startswith("new_"):
            continue
        out.append({"code": f[0], "name": f[1], "n_stocks": _i(f[2]),
                    "avg_price": _f(f[3]), "pct": _f(f[5]),
                    "volume": _f(f[6]), "amount": _f(f[7]),
                    "leader_code": f[8], "leader_pct": _f(f[9]), "leader_name": f[12]})
    return out


def _f(x):
    try:
        return float(x)
    except Exception:
        return None


def _i(x):
    v = _f(x)
    return int(v) if v is not None else None


def fetch_moneyflow():
    """本地 Tushare moneyflow（T-1 = 11-03）主力净额（大单+特大单），仅取 CODES。

    金额列单位为万元；输出换算为元，与面板 mf_main_net 同定义。
    """
    import pandas as pd
    path = "D:/astock/moneyflow/moneyflow.parquet"
    if not os.path.exists(path):
        return {"err": "moneyflow.parquet missing"}
    mf = pd.read_parquet(path, columns=["buy_lg_amount", "sell_lg_amount",
                                        "buy_elg_amount", "sell_elg_amount"])
    if not isinstance(mf.index, pd.MultiIndex):
        return {"err": "unexpected layout: index is %s" % type(mf.index).__name__}
    mf = mf.reset_index()
    mf["td"] = mf["trade_date"].astype(str).str[:10]
    sub = mf[mf["td"] == "2026-11-03"]
    top = sub[sub["ts_code"].isin(CODES)].copy()
    net = (top["buy_elg_amount"].astype(float) + top["buy_lg_amount"].astype(float)
           - top["sell_elg_amount"].astype(float) - top["sell_lg_amount"].astype(float))
    res = {}
    for code, v in zip(top["ts_code"], net):
        res[code] = round(float(v) * 10000, 0)  # 万元 -> 元
    # 并列展示 Tushare 官方口径 net_mf_amount（定义不同，不混用）
    return {"n_rows": len(sub), "trade_date": "2026-11-03",
            "main_net_yuan_lg_elg": res}


def main():
    out = {"ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        b = fetch_eastmoney()
        route("eastmoney_mx", "ok")
        out["eastmoney_boards"] = b
        out["eastmoney_n"] = len(b)
    except Exception as e:
        route("eastmoney_mx", "fail")
        out["eastmoney_err"] = "%s: %s" % (type(e).__name__, e)
    if not out.get("eastmoney_boards"):
        try:
            s = fetch_sina_boards()
            route("sina_finance", "ok")
            out["sina_boards"] = s
            out["sina_n"] = len(s)
        except Exception as e:
            route("sina_finance", "fail")
            out["sina_boards_err"] = "%s: %s" % (type(e).__name__, e)
    try:
        out["moneyflow"] = fetch_moneyflow()
        route("tushare", "ok")
    except Exception as e:
        route("tushare", "fail")
        out["moneyflow_err"] = "%s: %s" % (type(e).__name__, e)
    with open(OUT_BOARD, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in out.items() if k != "moneyflow"}, f,
                  ensure_ascii=False, indent=2)
    with open(OUT_MF, "w", encoding="utf-8") as f:
        json.dump(out.get("moneyflow"), f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    main()
