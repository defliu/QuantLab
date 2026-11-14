# coding: utf-8
"""P16 止损档位联合网格 —— 零侵入执行脚本（2026-11-13，T-20261113-002）。

预注册：specs/P16止损档位联合网格预注册_20261113.md（v1.1）

零侵入边界：
  * 不修改 scan_rotate_cost_real.py（只 import 复用它只读的 build_per_day / 费用 / 可执行性）。
  * 不写 data/real/（纸面前向）、不写 D:/QMT_POOL、不写任何生产账本 / 计划 / QMT 目录。
  * 只写 results/stop_level_grid_20261113/ 下的新文件。

用法：
  python research/stop_level_grid_20261113.py --pool g2 --verify      # 只跑验收
  python research/stop_level_grid_20261113.py --pool g2              # 单池全网格
  python research/stop_level_grid_20261113.py --pool all             # 三池全网格
"""
import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from datetime import datetime

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(PROJ))
sys.path.insert(0, PROJ)
sys.path.insert(0, HERE)
os.chdir(PROJ)

OUT_DIR = os.path.join(PROJ, "results", "stop_level_grid_20261113")
os.makedirs(OUT_DIR, exist_ok=True)

TP = 0.15
TRAIL = 0.08
ACT = 0.08
DEPLOY = 0.98
DELIST_DAYS, DELIST_LOSS = 60, 0.5
PRE_POOL = 100
TOP10 = 10

SEGMENTS = [
    ("2021H2", "2021-07-01", "2021-12-31", "train"),
    ("2022H1", "2022-01-01", "2022-06-30", "train"),
    ("2022H2", "2022-07-01", "2022-12-31", "train"),
    ("2023H1", "2023-01-01", "2023-06-30", "train"),
    ("2023H2", "2023-07-01", "2023-12-31", "valid"),
    ("2024H1", "2024-01-01", "2024-06-30", "valid"),
    ("2024H2", "2024-07-01", "2024-12-31", "test"),
    ("2025H1", "2025-01-01", "2025-06-30", "test"),
    ("2025H2", "2025-07-01", "2025-12-31", "test"),
    ("2026H1", "2026-01-01", "2026-06-30", "test"),
    ("2026Q3+", "2026-07-01", "2026-08-14", "test"),
]

ARMS = [
    ("A0", None, "无止损"),
    ("A1", -0.10, "-10%"),
    ("A2", -0.07, "-7% 基准"),
    ("A3", -0.12, "-12%"),
    ("A4", "atr", "ATR 2x 探索"),
]
CALIBERS = [("O1", "open"), ("I1", "intraday")]

POOLS = {
    "g2": dict(panel="feature_panel_v3_enh2_n3_bt.parquet",
               model="lgb_model_v3_g2_strong_real_20260825_1964t.txt",
               meta="features_v3_g2_strong_real_20260825.json",
               model2=None, meta2=None, ens_w=None, thr=60.0, top=3, n=15,
               anchor_top=2, anchor_model="lgb_model_v3_g2_strong_real_20260825_1964t.txt"),
    "ens": dict(panel="feature_panel_v3_enh2_n3_bt.parquet",
                model="lgb_model_v3_g2_strong_real_20260825_1964t.txt",
                meta="features_v3_g2_strong_real_20260825.json",
                model2="lgb_model_v3_enh.txt", meta2="features_v3_enh.json",
                ens_w=0.5, thr=60.0, top=5, n=10,
                anchor_top=None, anchor_model=None),
    "v1x": dict(panel="feature_panel_v3_sc.parquet",
                model="lgb_model_v3_enh.txt", meta="features_v3_enh.json",
                model2=None, meta2=None, ens_w=None, thr=58.0, top=2, n=5,
                anchor_top=None, anchor_model=None),
}

# 10-25 报告 N15 锚点（G2 TOP2 / deploy0.98 / SC60 / live_trail / slip 0.1%）
ANCHOR = {
    "2024H2": dict(trades=23, total_return=0.3441, max_drawdown=-0.1283),
    "2025H1": dict(trades=18, total_return=0.3826, max_drawdown=-0.1315),
    "2025H2": dict(trades=19, total_return=0.4763, max_drawdown=-0.1141),
    "2026H1": dict(trades=17, total_return=0.6482, max_drawdown=-0.1234),
    "2026Q3+": dict(trades=5, total_return=0.2385, max_drawdown=-0.1095),
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _p(*parts):
    return os.path.join(PROJ, *parts)


def freeze(pool_keys):
    """冻结配置；模型 / 面板只读指纹，不复制大文件（复制面板会额外占盘且无必要）。"""
    meta = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "harness": {
            "path": "scan_rotate_cost_real.py",
            "sha256": sha256(_p("scan_rotate_cost_real.py")),
            "git_head": subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"],
                                       capture_output=True, text=True).stdout.strip(),
        },
        "script_sha256": sha256(os.path.abspath(__file__)),
        "pools": {},
        "arms": {k: v for k, v, _ in ARMS},
        "calibers": [c for c, _ in CALIBERS],
        "tp": TP, "trail": TRAIL, "activate": ACT, "deploy": DEPLOY,
        "slip": [0.001, 0.002, 0.003],
        "segments": SEGMENTS,
    }
    for k in pool_keys:
        c = POOLS[k]
        panel = _p("data", c["panel"])
        model = os.path.join(ROOT, "models", c["model"])
        metaf = _p("data", c["meta"])
        ent = dict(panel=c["panel"], panel_sha256=sha256(panel),
                   panel_max_date=str(pd.read_parquet(panel, columns=["trade_date"])["trade_date"].max().date()),
                   model=c["model"], model_sha256=sha256(model),
                   meta=c["meta"], meta_sha256=sha256(metaf),
                   threshold=c["thr"], top=c["top"], n=c["n"])
        if c["model2"]:
            ent["model2"] = c["model2"]
            ent["model2_sha256"] = sha256(os.path.join(ROOT, "models", c["model2"]))
            ent["meta2"] = c["meta2"]
            ent["meta2_sha256"] = sha256(_p("data", c["meta2"]))
            ent["ens_w"] = c["ens_w"]
        meta["pools"][k] = ent
    out = os.path.join(OUT_DIR, "freeze.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return meta


def set_env_and_build(pool_key, top_override=None):
    """配置环境变量后调用共享 build_per_day（只读）；结果按池缓存，避免代码迭代重复重建。"""
    import pickle
    import scan_rotate_cost_real as H
    c = POOLS[pool_key]
    top = top_override or c["top"]
    cache_dir = os.path.join(OUT_DIR, "cache")
    os.makedirs(cache_dir, exist_ok=True)
    cache_path = os.path.join(cache_dir, "%s_%s_%s.pkl" % (pool_key, os.environ.get("BT_START", "2021-07-01"),
                                                           os.environ.get("BT_END", "2026-08-14")))
    os.environ["BT_PANEL"] = _p("data", c["panel"])
    os.environ["BT_MODEL"] = os.path.join(ROOT, "models", c["model"])
    os.environ["BT_META"] = _p("data", c["meta"])
    os.environ["BT_ENSEMBLE"] = str(c["ens_w"]) if c["ens_w"] else ""
    os.environ["BT_MODEL2"] = os.path.join(ROOT, "models", c["model2"]) if c["model2"] else ""
    os.environ["BT_META2"] = _p("data", c["meta2"]) if c["meta2"] else ""
    os.environ["BT_THRESHOLD"] = str(c["thr"])
    os.environ["BT_TOP"] = str(top)
    os.environ["BT_TOP10"] = str(TOP10)
    os.environ["BT_START"] = os.environ.get("BT_START", "2021-07-01")
    os.environ["BT_END"] = os.environ.get("BT_END", "2026-08-14")
    # 模块级常量在 import 时读取环境变量，故先 import 再刷新属性
    H.PANEL = os.environ["BT_PANEL"]
    H.MODEL = os.environ["BT_MODEL"]
    H.META = os.environ["BT_META"]
    H.ENS_W = os.environ["BT_ENSEMBLE"].strip()
    H.MODEL2 = os.environ["BT_MODEL2"]
    H.META2 = os.environ["BT_META2"]
    H.THRESHOLD = float(os.environ["BT_THRESHOLD"])
    H.TOP = int(os.environ["BT_TOP"])
    H.START = os.environ["BT_START"]
    H.END = os.environ["BT_END"]
    H.STOP = -0.07
    H.TP = TP
    H.EXIT_MODE = "live_trail"
    H.TRAIL_FIRST = False
    if os.path.isfile(cache_path) and os.environ.get("BT_NO_CACHE") != "1":
        with open(cache_path, "rb") as f:
            dates, per_day, market_daily, maps = pickle.load(f)
        # 缓存命中时 build_per_day 未执行，必须回填 H 的模块级价格表，否则 H.simulate 会拿到空表（验收对比失真）
        H._HIGH_MAP = maps["high"]
        H._ATR_MAP = maps["atr"]
        H._DOWN_LIMIT_MAP = maps["down"]
        print("[cache] 命中 %s" % os.path.basename(cache_path))
        return H, dates, per_day, market_daily, maps
    dates, per_day, market_daily, open_map = H.build_per_day()
    # 价格地图（I1 需要 low/high；open/down_limit 复用 H 的全局）
    import data_config as DC
    daily = pd.read_parquet(DC.MAIN_DAILY,
                            columns=["trade_date", "ts_code", "open", "high", "low", "down_limit"]).reset_index()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    daily["ts_code"] = daily["ts_code"].astype(str)
    uni = set()
    for d in per_day.values():
        uni.update(d.index.astype(str))
    daily = daily[daily["ts_code"].isin(uni)]
    daily = daily[(daily["trade_date"] >= pd.Timestamp(H.START) - pd.Timedelta(days=45))
                  & (daily["trade_date"] <= pd.Timestamp(H.END))]
    daily = daily.set_index(["trade_date", "ts_code"])
    maps = {
        "open": daily["open"].to_dict(),
        "high": daily["high"].to_dict(),
        "low": daily["low"].to_dict(),
        "down": daily["down_limit"].to_dict(),
        "atr": H._ATR_MAP,
    }
    with open(cache_path, "wb") as f:
        pickle.dump((dates, per_day, market_daily, maps), f, protocol=5)
    print("[cache] 已写入 %s" % os.path.basename(cache_path))
    return H, dates, per_day, market_daily, maps


# ---------------------------------------------------------------- simulate
def simulate(dates, per_day, maps, *, stop, trigger, top, n, slip, threshold=60.0,
             deploy=DEPLOY, atr_k=None, exec_ok=True):
    """出场网格模拟器。

    stop: None=无止损；负数=固定百分比；"atr"=ATR 倍数（atr_k）。
    trigger: "open"=O1（复刻 harness live_trail 口径）；"intraday"=I1（预注册 §4.2）。
    返回 trades(list of dict)、daily_ret(Series)、entry_events(list)。
    """
    H = __import__("scan_rotate_cost_real")
    M = len(dates)
    cash = 100000.0
    hold = {}
    trades, daily_ret, entries = [], [], []
    prev_total = 100000.0
    n_skip = 0
    o = maps["open"]
    hi_map, lo_map, dn_map = maps["high"], maps["low"], maps["down"]
    atr_map = maps["atr"]
    for i, d in enumerate(dates):
        row = per_day[d]
        if i > 0:
            for c in list(hold):
                h = hold[c]
                if exec_ok:
                    o_buy = o.get((dates[h["buy_i"] + 1], c)) if h["buy_i"] + 1 < M else None
                    o_cur = o.get((d, c))
                    if o_buy and o_cur and o_buy > 0:
                        h["value"] = h["invest"] * o_cur / o_buy
        for c in list(hold):
            h = hold[c]
            o_buy = o.get((dates[h["buy_i"] + 1], c)) if h["buy_i"] + 1 < M else None
            o_cur = o.get((d, c))
            if not (o_buy and o_cur and o_buy > 0):
                h["missing_days"] = h.get("missing_days", 0) + 1
                if h["missing_days"] >= DELIST_DAYS:
                    amt = h["value"]
                    cash += amt * (1 - DELIST_LOSS) - H.sell_fee(amt, c, slip)
                    trades.append(dict(buy_i=h["buy_i"], exit_i=i, code=c, reason="DELIST",
                                       ret=(amt * (1 - DELIST_LOSS) - H.sell_fee(amt, c, slip)) / h["buy_val"] - 1))
                    del hold[c]
                continue
            h["missing_days"] = 0
            hi = hi_map.get((d, c))
            peak = h.get("peak") or o_buy
            if (i - h["buy_i"]) >= 2 and hi and hi == hi and hi > 0:
                h["peak"] = max(peak, hi)
            ret = o_cur / o_buy - 1
            down = dn_map.get((d, c))
            one_word_down = down is not None and down == down and o_cur <= down + 1e-9
            if one_word_down:
                continue
            sell, reason, fill = False, "", None
            if (i - h["buy_i"]) >= n + 1:
                sell, reason = True, "MATURE"
            elif (i - h["buy_i"]) < 2:
                sell = False
            else:
                S = None
                if stop is None:
                    S = None
                elif stop == "atr":
                    apct = atr_map.get((dates[h["buy_i"] + 1], c))
                    if apct is None or not np.isfinite(apct) or apct <= 0:
                        apct = 0.035
                    S = o_buy * (1 - (atr_k or 2.0) * apct)
                else:
                    S = o_buy * (1 + stop)
                P = o_buy * (1 + TP)
                trail_act = peak >= o_buy * (1 + ACT)
                L = max(o_buy, peak * (1 - TRAIL))
                if trigger == "open":
                    if S is not None and ret <= (S / o_buy - 1):
                        sell, reason = True, "STOP"
                    elif ret >= TP:
                        sell, reason = True, "TP"
                    elif trail_act and o_cur <= L:
                        sell, reason = True, "TRAIL"
                else:
                    lo = lo_map.get((d, c))
                    hh = hi_map.get((d, c))
                    if S is not None:
                        if o_cur <= S:
                            sell, reason, fill = True, "STOP", o_cur
                        elif lo is not None and lo == lo and lo <= S:
                            sell, reason, fill = True, "STOP", S
                    if not sell:
                        if o_cur >= P:
                            sell, reason, fill = True, "TP", o_cur
                        elif hh is not None and hh == hh and hh >= P:
                            sell, reason, fill = True, "TP", P
                    if not sell and trail_act:
                        if o_cur <= L:
                            sell, reason, fill = True, "TRAIL", o_cur
                        elif lo is not None and lo == lo and lo <= L:
                            sell, reason, fill = True, "TRAIL", L
            if sell:
                if trigger == "intraday" and fill is not None and fill > 0 and reason != "MATURE":
                    h["value"] = h["invest"] * fill / o_buy
                amt = h["value"]
                cash += amt - H.sell_fee(amt, c, slip)
                trades.append(dict(buy_i=h["buy_i"], exit_i=i, code=c, reason=reason,
                                   ret=(amt - H.sell_fee(amt, c, slip)) / h["buy_val"] - 1))
                del hold[c]
        while len(hold) < top:
            cand = row[~row.index.isin(hold)]
            cand = cand[cand["total_new"] >= threshold]
            if exec_ok:
                cand = cand[cand.apply(H._executable, axis=1)]
            if len(cand) == 0:
                break
            best = cand.nlargest(1, "total_new").index[0]
            nslot = top - len(hold)
            budget = cash * deploy / nslot
            fee = H.buy_fee(budget, best, slip)
            invest = budget - fee
            if invest <= 0:
                break
            cash -= budget
            hold[best] = {"value": invest, "buy_val": invest, "buy_i": i, "invest": invest}
            entries.append(dict(buy_i=i, code=best, buy_price=o.get((dates[i + 1], best)) if i + 1 < M else None,
                                invest=invest, buy_val=invest))
        total_now = cash + sum(h["value"] for h in hold.values())
        daily_ret.append(total_now / prev_total - 1 if prev_total > 0 else 0.0)
        prev_total = total_now
    for c, h in hold.items():
        amt = h["value"]
        trades.append(dict(buy_i=h["buy_i"], exit_i=M, code=c, reason="EOS",
                           ret=(amt - H.sell_fee(amt, c, slip)) / h["buy_val"] - 1))
    return trades, pd.Series(daily_ret, index=dates[:len(daily_ret)]), entries


def replay_entries(dates, maps, entries, *, stop, trigger, n, slip, atr_k=None):
    """同入场反事实：固定 entry 序列，只重放出场。忽略资金再投放。"""
    H = __import__("scan_rotate_cost_real")
    o = maps["open"]
    hi_map, lo_map, dn_map = maps["high"], maps["low"], maps["down"]
    atr_map = maps["atr"]
    M = len(dates)
    out = []
    for e in entries:
        bi, c = e["buy_i"], e["code"]
        o_buy = o.get((dates[bi + 1], c)) if bi + 1 < M else None
        if not o_buy or o_buy <= 0:
            continue
        peak = o_buy
        sell, ret, reason = False, None, "EOS"
        for j in range(bi + 1, min(bi + n + 2, M)):
            d = dates[j]
            o_cur = o.get((d, c))
            if not o_cur or o_cur <= 0:
                continue
            hi = hi_map.get((d, c))
            if (j - bi) >= 2 and hi and hi == hi and hi > 0:
                peak = max(peak, hi)
            r = o_cur / o_buy - 1
            down = dn_map.get((d, c))
            if down is not None and down == down and o_cur <= down + 1e-9:
                continue
            S = None
            if stop == "atr":
                apct = atr_map.get((dates[bi + 1], c))
                if apct is None or not np.isfinite(apct) or apct <= 0:
                    apct = 0.035
                S = o_buy * (1 - (atr_k or 2.0) * apct)
            elif stop is not None:
                S = o_buy * (1 + stop)
            P = o_buy * (1 + TP)
            trail_act = peak >= o_buy * (1 + ACT)
            L = max(o_buy, peak * (1 - TRAIL))
            if (j - bi) >= n + 1:
                reason = "MATURE"
                sell = True
            elif (j - bi) < 2:
                sell = False
            elif trigger == "open":
                if S is not None and r <= (S / o_buy - 1):
                    sell, reason = True, "STOP"
                elif r >= TP:
                    sell, reason = True, "TP"
                elif trail_act and o_cur <= L:
                    sell, reason = True, "TRAIL"
                else:
                    sell = False
            else:
                fill = None
                lo = lo_map.get((d, c))
                hh = hi_map.get((d, c))
                sell, reason = False, ""
                if S is not None:
                    if o_cur <= S:
                        sell, reason, fill = True, "STOP", o_cur
                    elif lo is not None and lo == lo and lo <= S:
                        sell, reason, fill = True, "STOP", S
                if not sell:
                    if o_cur >= P:
                        sell, reason, fill = True, "TP", o_cur
                    elif hh is not None and hh == hh and hh >= P:
                        sell, reason, fill = True, "TP", P
                if not sell and trail_act:
                    if o_cur <= L:
                        sell, reason, fill = True, "TRAIL", o_cur
                    elif lo is not None and lo == lo and lo <= L:
                        sell, reason, fill = True, "TRAIL", L
                if sell and fill:
                    r = fill / o_buy - 1
            if sell:
                amt = e["invest"] * (1 + r)
                ret = (amt - H.sell_fee(amt, c, slip)) / e["buy_val"] - 1
                break
        if ret is None:
            amt = e["invest"] * (o.get((dates[min(bi + n + 1, M - 1)], c), o_buy) / o_buy)
            ret = (amt - H.sell_fee(amt, c, slip)) / e["buy_val"] - 1
            reason = "EOS"
        out.append(dict(code=c, buy_i=bi, reason=reason, ret=ret))
    return out


def seg_stats(daily_ret, start, end):
    s = daily_ret[(daily_ret.index >= pd.Timestamp(start)) & (daily_ret.index <= pd.Timestamp(end))]
    if len(s) == 0:
        return dict(days=0, total_return=0.0, max_drawdown=0.0)
    nav = (1 + s).cumprod()
    dd = (nav / nav.cummax() - 1).min()
    return dict(days=len(s), total_return=float(nav.iloc[-1] - 1), max_drawdown=float(dd))


def block_bootstrap_ci(x, n_boot=2000, L=10, seed=7):
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < 5:
        return [float("nan"), float("nan")]
    rng = np.random.default_rng(seed)
    means = []
    for _ in range(n_boot):
        start = rng.integers(0, max(1, n - L + 1), size=int(math.ceil(n / L)))
        idx = np.concatenate([np.arange(s, min(s + L, n)) for s in start])[:n]
        means.append(x[idx].mean())
    return [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]


def holm(pvals):
    """Holm-Bonferroni，返回 (是否显著, 校正后阈值列表)。"""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    th = [0.05 / (m - k) for k in range(m)]
    ok = [False] * m
    for k, i in enumerate(order):
        if pvals[i] <= th[k]:
            ok[i] = True
        else:
            break
    return ok, th


def t_paired(d):
    d = np.asarray(d, dtype=float)
    d = d[np.isfinite(d)]
    if len(d) < 3 or d.std(ddof=1) == 0:
        return float("nan")
    return float(d.mean() / (d.std(ddof=1) / math.sqrt(len(d))))


def _seg_dates(dates, s, e):
    ss, ee = pd.Timestamp(s), pd.Timestamp(e)
    return [d for d in dates if ss <= d <= ee]


def run_pool(pool_key, verify_only=False, smoke=False):
    import scan_rotate_cost_real as H
    c = POOLS[pool_key]
    H, dates, per_day, market_daily, maps = set_env_and_build(pool_key)
    print("[%s] 构建完成 dates=%d 起=%s 止=%s" % (pool_key, len(dates), dates[0].date(), dates[-1].date()))

    # 注意：per_day 恒为 TOP10 候选行（harness 里 TOP10=10），绝不能按持仓数切片，
    # 否则首选标的一字涨停/停牌时无法回退到次优候选，会系统性改变成交（2026-11-13 锚点排障记录）。
    pd_all = per_day

    # ---- 验收 1：与共享 harness 的 A2/O1 在同一段内逐笔一致 ----
    H.EXIT_MODE = "live_trail"
    H.TRAIL_FIRST = False
    H.STOP = -0.07
    H.TP = TP
    seg0 = _seg_dates(dates, "2024-07-01", "2024-12-31")
    os.environ["BT_DEPLOY_PCT"] = str(DEPLOY)  # 与 live 0.98 对齐；H.simulate 默认 0.95
    ref_trades, ref_daily, _ = H.simulate(seg0, pd_all, c["n"], 0.001, maps["open"], exec_ok=True)
    my_trades, my_daily, _ = simulate(seg0, pd_all, maps, stop=-0.07, trigger="open",
                                      top=c["top"], n=c["n"], slip=0.001, threshold=c["thr"])
    same_n = len(ref_trades) == len(my_trades)
    max_diff = max((abs(a[2] - b["ret"]) for a, b in zip(ref_trades, my_trades)), default=0.0) if same_n else 9.9
    acc1 = same_n and max_diff < 1e-9
    print("[验收1] 与 H.simulate 笔数一致=%s 最大逐笔差=%.2e -> %s" % (same_n, max_diff, "PASS" if acc1 else "FAIL"))

    # ---- 验收 2：锚点（仅 g2，TOP2/N15，5 个 test 段，逐段独立 10 万本金） ----
    acc2 = None
    if pool_key == "g2" and not smoke:
        rows = []
        acc2 = True
        for name, s, e, kind in SEGMENTS:
            if kind != "test":
                continue
            dseg = _seg_dates(dates, s, e)
            tr_s, dr_s, _ = simulate(dseg, pd_all, maps, stop=-0.07, trigger="open",
                                     top=2, n=15, slip=0.001, threshold=c["thr"])
            st = seg_stats(dr_s, s, e)
            exp = ANCHOR[name]
            d_ret = abs(st["total_return"] - exp["total_return"])
            ok = (d_ret <= 0.0005) and (len(tr_s) == exp["trades"])
            acc2 = acc2 and ok
            rows.append(dict(seg=name, got_ret=round(st["total_return"], 4), exp_ret=exp["total_return"],
                             got_trades=len(tr_s), exp_trades=exp["trades"], pass_=ok))
        print("[验收2] 锚点复现:", json.dumps(rows, ensure_ascii=False))
        with open(os.path.join(OUT_DIR, "anchor_%s.json" % pool_key), "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)

    if verify_only:
        return dict(pool=pool_key, verify=dict(acc1=acc1, acc2=acc2))
    if pool_key == "g2" and acc2 is False:
        print("[ABORT] 锚点复现失败，按预注册 §7.2 中止（不调参凑结果）")
        raise SystemExit(3)

    # ---- 主网格：逐段独立（每段重置 10 万），与项目既有分段口径一致 ----
    cells = {}
    base_entries = {}
    for arm_name, stop, label in ARMS:
        for cal_name, trig in CALIBERS:
            segs, rets, reasons, ents = {}, [], {}, {}
            for name, s, e, kind in SEGMENTS:
                dseg = _seg_dates(dates, s, e)
                kw = dict(stop=stop, trigger=trig, top=c["top"], n=c["n"], slip=0.001, threshold=c["thr"])
                if stop == "atr":
                    kw["atr_k"] = 2.0
                tr, dr, ent = simulate(dseg, pd_all, maps, **kw)
                segs[name] = seg_stats(dr, s, e)
                rets += [t["ret"] for t in tr]
                for t in tr:
                    reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
                if arm_name == "A2" and cal_name == "I1":
                    ents[name] = ent
            cells["%s/%s" % (arm_name, cal_name)] = dict(arm=arm_name, label=label, caliber=cal_name,
                                                         segs=segs, rets=rets, reasons=reasons,
                                                         trades=len(rets))
            if arm_name == "A2" and cal_name == "I1":
                base_entries = ents
            print("[%s] %s/%s trades=%d reasons=%s" % (pool_key, arm_name, cal_name, len(rets), reasons))

    # ---- 同入场反事实（逐段，出场不跨段） ----
    cf = {}
    for arm_name, stop, _ in ARMS:
        for cal_name, trig in CALIBERS:
            kw = dict(stop=stop, trigger=trig, n=c["n"], slip=0.001)
            if stop == "atr":
                kw["atr_k"] = 2.0
            out = []
            for name, s, e, kind in SEGMENTS:
                if name not in base_entries:
                    continue
                out += replay_entries(_seg_dates(dates, s, e), maps, base_entries[name], **kw)
            cf["%s/%s" % (arm_name, cal_name)] = out

    # ---- 滑点敏感（仅候选臂 A0/A3，I1） ----
    sens = {}
    cf_base2 = []
    for name, s, e, kind in SEGMENTS:
        dseg = _seg_dates(dates, s, e)
        cf_base2 += replay_entries(dseg, maps, base_entries[name], stop=-0.07,
                                   trigger="intraday", n=c["n"], slip=0.002)
    for arm_name, stop, _ in ARMS:
        if arm_name not in ("A0", "A3"):
            continue
        for slip in (0.002, 0.003):
            out = []
            for name, s, e, kind in SEGMENTS:
                out += replay_entries(_seg_dates(dates, s, e), maps, base_entries[name],
                                      stop=stop, trigger="intraday", n=c["n"], slip=slip)
            sens["%s/I1/%.3f" % (arm_name, slip)] = [x["ret"] for x in out]

    summary = dict(pool=pool_key, config=dict(top=c["top"], n=c["n"], thr=c["thr"]),
                   grid=[dict(arm=v["arm"], label=v["label"], caliber=v["caliber"],
                              trades=v["trades"], rets=v["rets"], segs=v["segs"], reasons=v["reasons"])
                         for v in cells.values()],
                   counterfactual={k: [dict(reason=x["reason"], ret=x["ret"]) for x in v]
                                   for k, v in cf.items()},
                   counterfactual_base_slip002=[x["ret"] for x in cf_base2],
                   sensitivity=sens)
    with open(os.path.join(OUT_DIR, "grid_%s.json" % pool_key), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False)
    return summary


def _grid_row(d, arm, cal):
    for r in d["grid"]:
        if r["arm"] == arm and r["caliber"] == cal:
            return r
    return None


def analyze(keys):
    from scipy import stats as st
    rows = []
    pvals = {}
    for k in keys:
        path = os.path.join(OUT_DIR, "grid_%s.json" % k)
        if not os.path.isfile(path):
            continue
        d = json.load(open(path, encoding="utf-8"))
        cf = d["counterfactual"]
        base = np.array([x["ret"] for x in cf["A2/I1"]])
        base2 = np.array(d.get("counterfactual_base_slip002") or [])
        gbase = _grid_row(d, "A2", "I1")
        for arm in ("A0", "A1", "A3", "A4"):
            for cal in ("I1", "O1"):
                cur = np.array([x["ret"] for x in cf["%s/%s" % (arm, cal)]])
                if len(cur) != len(base):
                    continue
                diff = cur - base
                t = t_paired(diff)
                p = float(2 * st.t.sf(abs(t), len(diff) - 1)) if np.isfinite(t) else float("nan")
                ci = block_bootstrap_ci(diff)
                grow = _grid_row(d, arm, cal)
                tsegs = [s for s in SEGMENTS if s[3] == "test"]
                sd, dd = [], []
                for name, s, e, kind in tsegs:
                    a = grow["segs"][name]["total_return"]
                    b = gbase["segs"][name]["total_return"]
                    sd.append(a - b)
                    dd.append(grow["segs"][name]["max_drawdown"] - gbase["segs"][name]["max_drawdown"])
                _dir = np.sign(np.mean(sd)) if sd else 0
                cons = sum(1 for x in sd if np.sign(x) == _dir and _dir != 0)
                all_seg_diff = []
                for name, s, e, kind in SEGMENTS:
                    all_seg_diff.append(grow["segs"][name]["total_return"] - gbase["segs"][name]["total_return"])
                sens2 = None
                if cal == "I1" and arm in ("A0", "A3") and len(base2) == len(cur):
                    key = "%s/I1/0.002" % arm
                    if key in d.get("sensitivity", {}):
                        s2 = np.array(d["sensitivity"][key])
                        if len(s2) == len(base2):
                            sens2 = float(np.mean(s2 - base2))
                rows.append(dict(pool=k, arm=arm, cal=cal, n=int(len(diff)),
                                 mean_d=float(diff.mean()), t=float(t), p=float(p),
                                 ci=[float(ci[0]), float(ci[1])],
                                 seg_diff=float(np.mean(sd)), dd_worst=float(np.min(dd)),
                                 dd_mean=float(np.mean(dd)), cons=int(cons),
                                 all_dir=float(np.nansum(all_seg_diff)),
                                 scripts2=None if sens2 is None else float(sens2),
                                 stop_n=int(grow["reasons"].get("STOP", 0)),
                                 reasons=grow["reasons"]))
                if cal == "I1" and arm in ("A0", "A3"):
                    pvals["%s/%s" % (k, arm)] = p
    # Holm across 6 primary tests
    names = [x for x in pvals if pvals[x] == pvals[x]]
    ordered = sorted(names, key=lambda x: pvals[x])
    holm_ok = {x: False for x in names}
    m = len(names)
    for idx, x in enumerate(ordered):
        thr = 0.05 / (m - idx)
        if pvals[x] <= thr:
            holm_ok[x] = True
        else:
            break
    for r in rows:
        key = "%s/%s" % (r["pool"], r["arm"])
        r["holm"] = holm_ok.get(key) if r["cal"] == "I1" and r["arm"] in ("A0", "A3") else None

    # 判定（仅 I1 的 A0/A3）
    verdicts = []
    for r in rows:
        if r["cal"] != "I1" or r["arm"] not in ("A0", "A3"):
            continue
        checks = {
            "幅度": bool((r["mean_d"] >= 0.01) and (r["seg_diff"] >= 0.005)),
            "显著性": bool(np.isfinite(r["t"]) and (r["t"] >= 2.0) and (r["ci"][0] > 0)),
            "回撤守卫": bool((r["dd_mean"] >= -0.01) and (r["dd_worst"] >= -0.03)),
            "一致性": bool(r["cons"] >= 4),
            "成本稳健": bool((r["scripts2"] is not None) and (r["scripts2"] > 0)),
            "多重比较": bool(r["holm"]),
            "方向一致": bool(np.sign(r["all_dir"]) == np.sign(r["seg_diff"])),
        }
        if r["n"] < 200:
            v = "INSUFFICIENT"
        elif all(checks.values()):
            v = "PASS"
        elif np.isfinite(r["t"]) and r["t"] < -2.0:
            v = "REJECT"
        else:
            v = "INCONCLUSIVE"
        verdicts.append(dict(pool=r["pool"], arm=r["arm"], n=int(r["n"]), verdict=v,
                             mean_d=float(r["mean_d"]), t=float(r["t"]), p=float(r["p"]),
                             ci=[float(r["ci"][0]), float(r["ci"][1])],
                             seg_diff=float(r["seg_diff"]), dd_mean=float(r["dd_mean"]),
                             dd_worst=float(r["dd_worst"]), cons=int(r["cons"]),
                             checks=checks, holm=bool(r["holm"]) if r["holm"] is not None else None))
    out = dict(generated=datetime.now().isoformat(timespec="seconds"),
               rows=rows, verdicts=verdicts, holm=holm_ok)
    with open(os.path.join(OUT_DIR, "analysis.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    def md():
        L = ["# P16 止损档位联合网格 · 判定（自动生成）", "",
             "> 生成 %s ｜ 预注册 v1.1 ｜ 只读研究，未改任何生产参数" % out["generated"], "",
             "## 一、配对主证据（全 11 段，基准 = A2/I1）", "",
             "| 池 | 臂 | n | STOP笔 | mean_d | t | p | 95%CI | test段收益差 | 回撤均值差 | 最差段 | 一致段 | Holm |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            L.append("| %s | %s | %d | %d | %+.2f%% | %+.2f | %.4f | [%+.2f%%, %+.2f%%] | %+.2f%% | %+.2f%% | %+.2f%% | %d/5 | %s |" % (
                r["pool"], r["arm"] + "/" + r["cal"], r["n"], r["stop_n"], r["mean_d"] * 100, r["t"], r["p"],
                r["ci"][0] * 100, r["ci"][1] * 100, r["seg_diff"] * 100, r["dd_mean"] * 100,
                r["dd_worst"] * 100, r["cons"], "Y" if r["holm"] else ("-" if r["holm"] is None else "N")))
        L += ["", "## 二、判定", "", "| 池 | 臂 | 判定 | 未过项 |", "|---|---|---|---|"]
        for v in verdicts:
            fails = [k for k, ok in v["checks"].items() if not ok]
            L.append("| %s | %s | **%s** | %s |" % (v["pool"], v["arm"], v["verdict"], "、".join(fails) or "—"))
        L += ["", "## 三、口径与限制", "",
              "- 配对主证据：同入场反事实（固定 A2/I1 入场序列，只重放出场），忽略资金再投放路径，属收益上界。",
              "- 组合层与一致性只认 test 5 段；全段与 test 段方向相反一律 INCONCLUSIVE。",
              "- I1 为 O/H/L 三价重建的盘中近似，非 tick 序列；TRAIL 峰值只用截至前一日高点，比 live 略保守。",
              "- 单源 astock；test 段是选型依据用过的集合，不是干净 OOS。",
              "- 判定为 PASS 也不改生产，需拍板 + 重建部署 + 纸面 30 笔。"]
        return "\n".join(L) + "\n"

    with open(os.path.join(OUT_DIR, "verdict.md"), "w", encoding="utf-8") as f:
        f.write(md())
    print(md())
    return out


def acceptance(keys):
    """预注册 §7.2 第 2~5 项验收（缓存命中后只跑模拟，不重建）。"""
    out = {}
    for k in keys:
        H, dates, per_day, mkt, maps = set_env_and_build(k)
        c = POOLS[k]
        # 3) 无未来函数：所有出场 exit_i - buy_i >= 2
        min_gap, n_tr = 999, 0
        # 2) I1 触发数 >= O1；5) A0 无 STOP
        cnt, ntr = {}, {}
        for arm, stop, _ in ARMS:
            for cal, trig in CALIBERS:
                nstop, trade_n = 0, 0
                for name, s, e, kind in SEGMENTS:
                    kw = dict(stop=stop, trigger=trig, top=c["top"], n=c["n"], slip=0.001, threshold=c["thr"])
                    if stop == "atr":
                        kw["atr_k"] = 2.0
                    tr, dr, _ = simulate(_seg_dates(dates, s, e), per_day, maps, **kw)
                    nstop += sum(1 for t in tr if t["reason"] == "STOP")
                    trade_n += len(tr)
                    if arm == "A2" and cal == "I1":
                        for t in tr:
                            n_tr += 1
                            if t["reason"] != "EOS":  # EOS 是段末强制平仓记账，不属策略卖出
                                min_gap = min(min_gap, t["exit_i"] - t["buy_i"])
                cnt["%s/%s" % (arm, cal)] = nstop
                ntr["%s/%s" % (arm, cal)] = trade_n
        sens_ok = all(cnt["%s/I1" % a] >= cnt["%s/O1" % a] for a, _, _ in ARMS)
        # 3b) high/low 清空后 I1 必须与 O1 完全一致
        maps_nan = dict(maps)
        maps_nan["high"], maps_nan["low"] = {}, {}
        dseg = _seg_dates(dates, "2024-07-01", "2024-12-31")
        t_i, _, _ = simulate(dseg, per_day, maps_nan, stop=-0.07, trigger="intraday",
                             top=c["top"], n=c["n"], slip=0.001, threshold=c["thr"])
        t_o, _, _ = simulate(dseg, per_day, maps_nan, stop=-0.07, trigger="open",
                             top=c["top"], n=c["n"], slip=0.001, threshold=c["thr"])
        nan_ok = (len(t_i) == len(t_o) and all(
            a["exit_i"] == b["exit_i"] and abs(a["ret"] - b["ret"]) < 1e-15 for a, b in zip(t_i, t_o)))
        # 4) 成本单调
        tot = {}
        for slip in (0.001, 0.002, 0.003):
            nav = 1.0
            for name, s, e, kind in SEGMENTS:
                tr, dr, _ = simulate(_seg_dates(dates, s, e), per_day, maps, stop=-0.07,
                                     trigger="intraday", top=c["top"], n=c["n"], slip=slip, threshold=c["thr"])
                nav *= (1 + dr).prod()
            tot[slip] = float(nav - 1)
        cost_ok = tot[0.001] >= tot[0.002] >= tot[0.003]
        stop_rate = cnt["A2/I1"] / max(1, ntr["A2/I1"])
        out[k] = dict(
            i1_ge_o1=bool(sens_ok), stop_counts=cnt, a2_stop_rate=float(stop_rate),
            no_lookahead=bool(min_gap >= 2), min_exit_gap=int(min_gap), n_trades=int(n_tr),
            nan_equals_open=bool(nan_ok), cost_monotonic=bool(cost_ok), nav_by_slip=tot,
            a0_no_stop=bool(cnt["A0/I1"] == 0 and cnt["A0/O1"] == 0))
        print("[accept:%s] %s" % (k, json.dumps(out[k], ensure_ascii=False)))
    with open(os.path.join(OUT_DIR, "acceptance.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", default="all", choices=["g2", "ens", "v1x", "all"])
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--smoke", action="store_true", help="短窗口冒烟（仅验证代码路径，结果不作数）")
    ap.add_argument("--analyze", action="store_true", help="读取已产出的 grid_*.json 出判定")
    ap.add_argument("--accept", action="store_true", help="跑预注册 §7.2 第 2~5 项验收")
    args = ap.parse_args()
    keys = list(POOLS) if args.pool == "all" else [args.pool]
    if args.accept:
        acceptance(keys)
        return
    if args.analyze:
        analyze(keys)
        return
    if args.smoke:
        os.environ["BT_END"] = "2022-06-30"
    freeze(keys)
    out = {}
    for k in keys:
        out[k] = run_pool(k, verify_only=args.verify, smoke=args.smoke)
    if args.verify:
        print(json.dumps(out, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
