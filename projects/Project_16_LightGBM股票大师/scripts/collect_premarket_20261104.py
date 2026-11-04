# -*- coding: utf-8 -*-
"""盘前集合竞价采集 2026-11-04（只读，不下单、不写账本）。

源路由：tencent 主源 -> sina 第二源对拍；缺失字段一律留 None，不编造。
产物：data/cache/premarket_20261104.json
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(PROJ, "data", "cache", "premarket_20261104.json")
ROUTER = os.path.join(PROJ, "scripts", "data_source_router.py")

INDEX = {
    "sh000001": "上证指数", "sz399001": "深证成指", "sz399006": "创业板指",
    "sh000300": "沪深300", "sh000905": "中证500",
}
# 主号 67014907 持仓（positions_qmt_20261103.json，G2/V13 同账号）
HOLD = ["sz300223", "sh603529", "sh603986"]
# G2 今日候选（20261104_g2_top10.csv，数据日 11-03，11-03 20:07 产出）
G2 = ["sz002709"]
# V13 Top10（20261103_model_top10.csv，数据日 11-03，今日 09:16 产出）
V13 = ["sh600489", "sz300851", "sh603558", "sh600988", "sz000915",
       "sh603165", "sz002155", "sh603948", "sz300509", "sh600546"]
# 沙箱 70180771 持仓（灰度，仅参照）
SBX = ["sz300800", "sz301202"]
STOCKS = list(dict.fromkeys(HOLD + G2 + V13 + SBX))


def route(src, verdict):
    try:
        subprocess.call([sys.executable, ROUTER, "record", src, verdict],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _f(x):
    try:
        return float(x)
    except Exception:
        return None


def _pct(price, prev):
    if price and prev:
        return round((price / prev - 1) * 100, 2)
    return None


def tc_fetch(codes):
    url = "http://qt.gtimg.cn/q=" + ",".join(codes)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    t0 = time.time()
    raw = urllib.request.urlopen(req, timeout=10).read().decode("gbk", "replace")
    ms = int((time.time() - t0) * 1000)
    out = {}
    for line in raw.strip().split("\n"):
        if "=" not in line:
            continue
        key = line.split("=")[0].replace("v_", "").strip()
        f = line.split("=")[1].strip(';"\n').split("~")
        if len(f) < 40:
            continue
        out[key] = {
            "name": f[1], "code": f[2], "price": _f(f[3]), "prev_close": _f(f[4]),
            "open": _f(f[5]), "high": _f(f[6]), "low": _f(f[7]),
            "open_pct": _pct(_f(f[5]), _f(f[4])),
            "pct": _pct(_f(f[3]), _f(f[4])),
            "volume_hand": _f(f[36]),
            "turnover_pct": _f(f[38]) if len(f) > 38 else None,
            "amount_wan": _f(f[37]) if len(f) > 37 else None,
            "bid1": _f(f[9]), "bid1_vol": _f(f[10]),
            "ask1": _f(f[19]), "ask1_vol": _f(f[20]),
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    return out, ms


def sina_fetch(codes):
    url = "http://hq.sinajs.cn/list=" + ",".join(codes)
    req = urllib.request.Request(url, headers={"Referer": "https://finance.sina.com.cn",
                                               "User-Agent": "Mozilla/5.0"})
    t0 = time.time()
    raw = urllib.request.urlopen(req, timeout=10).read().decode("gbk", "replace")
    ms = int((time.time() - t0) * 1000)
    out = {}
    for line in raw.strip().split("\n"):
        if "=" not in line:
            continue
        key = (line.split("=")[0].replace("hq_str_", "").replace("var ", "").strip())
        f = line.split("=")[1].strip('";\n').split(",")
        if len(f) < 32:
            continue
        price = _f(f[3]) or 0.0
        prev = _f(f[2]) or 0.0
        out[key] = {"name": f[0], "open": _f(f[1]), "prev_close": prev,
                    "price": price, "open_pct": _pct(_f(f[1]), prev),
                    "pct": _pct(price, prev),
                    "volume": _f(f[8]), "amount": _f(f[9])}
    return out, ms


def main():
    res = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
           "groups": {"hold_main": HOLD, "g2_cand": G2, "v13_top10": V13, "hold_sbx": SBX}}
    try:
        tc, ms = tc_fetch(list(INDEX.keys()) + STOCKS)
        route("tencent", "ok")
        res["tencent_ms"] = ms
        res["index"] = {k: tc.get(k) for k in INDEX}
        res["stocks"] = {k: tc.get(k) for k in STOCKS}
    except Exception as e:
        route("tencent", "fail")
        res["tencent_err"] = "%s: %s" % (type(e).__name__, e)
        tc = {}

    try:
        sn, ms2 = sina_fetch(STOCKS)
        route("sina_finance", "ok")
        res["sina_ms"] = ms2
        res["sina_stocks"] = sn
        cmp = []
        for c in STOCKS:
            a = (res.get("stocks") or {}).get(c)
            b = sn.get(c)
            if a and b and a.get("price") and b.get("price"):
                d = abs(a["price"] - b["price"]) / b["price"] * 100
                cmp.append({"code": c, "tc": a["price"], "sina": b["price"],
                            "diff_pct": round(d, 3), "consistent": d < 1.0})
            else:
                cmp.append({"code": c, "consistent": None})
        res["crosscheck_price"] = cmp
    except Exception as e:
        route("sina_finance", "fail")
        res["sina_err"] = "%s: %s" % (type(e).__name__, e)

    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=2)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
