# coding: utf-8
"""P16 出场腿 TP / TRAIL 5 年 OOS 联合复核（2026-12-15，T-20261215-001）。

预注册：specs/P16出场腿TP_TRAIL网格预注册_20261215.md（v1.0）

零侵入边界：
  * 不修改 scan_rotate_cost_real.py；只 import 复用它只读的 build_per_day / 费用 / 可执行性。
  * 不写 data/real/、不写 D:/QMT_POOL、不写任何生产账本 / 计划 / QMT 目录。
  * 只写 results/tp_trail_grid_20261215/ 下的新文件。

用法（同一时刻只允许一个回测 python 进程）：
  python research/tp_trail_grid_20261215.py --pool g2 --anchor-only
  python research/tp_trail_grid_20261215.py --pool g2
  python research/tp_trail_grid_20261215.py --pool all
  python research/tp_trail_grid_20261215.py --analyze
"""
import argparse
import hashlib
import json
import math
import os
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

OUT_DIR = os.path.join(PROJ, "results", "tp_trail_grid_20261215")
os.makedirs(OUT_DIR, exist_ok=True)
STOP = -0.07
LIVE_TP = 0.15
TP = 0.15
LIVE_TRAIL = 0.08
LIVE_ACT = 0.08
TRAIL = 0.08
ACT = 0.08
DEPLOY = 0.98
DELIST_DAYS, DELIST_LOSS = 60, 0.5
TOP10 = 10
DEFAULT_DATA_ROOT = "D:/QuantLab"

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

# 与 results/stop_level_grid_20261113/anchor_g2.json 同源（收益误差收紧到 1e-9）
ANCHOR = {
    "2024H2": dict(trades=23, total_return=0.3441002804682234, shown=0.3441),
    "2025H1": dict(trades=18, total_return=0.3826005623212092, shown=0.3826),
    "2025H2": dict(trades=19, total_return=0.47627546006359456, shown=0.4763),
    "2026H1": dict(trades=17, total_return=0.648163252047051, shown=0.6482),
    "2026Q3+": dict(trades=5, total_return=0.2385185729796908, shown=0.2385),
}


def arm(arm_id, tp, trail, activate, trail_first=False, half_tp=False, family="",
        descriptive=False, primary=False):
    return dict(id=arm_id, tp=tp, trail=trail, activate=activate,
                trail_first=bool(trail_first), half_tp=bool(half_tp),
                family=family, descriptive=bool(descriptive), primary=bool(primary))


# 预注册 §3.3 冻结臂定义；顺序即 freeze.json / verdict 表顺序
ARMS = [
    arm("B0", 0.15, 0.08, 0.08, family="LIVE"),
    arm("T0", None, 0.08, 0.08, family="Q1", primary=True),
    arm("T10", 0.10, 0.08, 0.08, family="Q1", descriptive=True),
    arm("T12", 0.12, 0.08, 0.08, family="Q1", descriptive=True),
    arm("T20", 0.20, 0.08, 0.08, family="Q1", primary=True),
    arm("T25", 0.25, 0.08, 0.08, family="Q1", primary=True),
    arm("X_OFF", 0.15, None, 0.08, family="Q2", primary=True),
    arm("X_a5d5", 0.15, 0.05, 0.05, family="Q2", primary=True),
    arm("X_a5d8", 0.15, 0.08, 0.05, family="Q2", primary=True),
    arm("X_a5d10", 0.15, 0.10, 0.05, family="Q2", primary=True),
    arm("X_a8d5", 0.15, 0.05, 0.08, family="Q2", descriptive=True),
    arm("X_a8d10", 0.15, 0.10, 0.08, family="Q2", descriptive=True),
    arm("X_a12d5", 0.15, 0.05, 0.12, family="Q2", primary=True),
    arm("X_a12d8", 0.15, 0.08, 0.12, family="Q2", primary=True),
    arm("X_a12d10", 0.15, 0.10, 0.12, family="Q2", primary=True),
    arm("F_LIVE", 0.15, 0.08, 0.08, trail_first=True, family="Q3", primary=True),
    arm("S_50", 0.15, 0.08, 0.08, half_tp=True, family="Q4", descriptive=True),
]
ARM_BY_ID = {a["id"]: a for a in ARMS}
PRIMARY_IDS = [a["id"] for a in ARMS if a.get("primary")]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def data_root():
    return os.environ.get("DATA_ROOT", DEFAULT_DATA_ROOT)


def project_file(*parts):
    return os.path.join(data_root(), "projects", "Project_16_LightGBM股票大师", *parts)


def freeze(pool_keys):
    meta = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "data_root": data_root(),
        "harness": {
            "path": "scan_rotate_cost_real.py",
            "sha256": sha256(project_file("scan_rotate_cost_real.py")),
            "git_head": subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"],
                                       capture_output=True, text=True).stdout.strip(),
        },
        "script_sha256": sha256(os.path.abspath(__file__)),
        "prereg_sha256": sha256(os.path.join(PROJ, "specs", "P16出场腿TP_TRAIL网格预注册_20261215.md")),
        "pools": {}, "arms": ARMS, "primary_arms": PRIMARY_IDS,
        "stop": STOP, "deploy": DEPLOY,
        "calibers": ["O1", "I1"], "slip": [0.001, 0.002, 0.003],
        "segments": SEGMENTS,
    }
    for key in pool_keys:
        cfg = POOLS[key]
        panel = project_file("data", cfg["panel"])
        model = os.path.join(data_root(), "models", cfg["model"])
        meta_file = project_file("data", cfg["meta"])
        entry = dict(panel=cfg["panel"], panel_path=panel, panel_sha256=sha256(panel),
                     panel_max_date=str(pd.read_parquet(panel, columns=["trade_date"])["trade_date"].max().date()),
                     model=cfg["model"], model_path=model, model_sha256=sha256(model),
                     meta=cfg["meta"], meta_sha256=sha256(meta_file),
                     threshold=cfg["thr"], top=cfg["top"], n=cfg["n"])
        if cfg["model2"]:
            entry["model2"] = cfg["model2"]
            entry["model2_sha256"] = sha256(os.path.join(data_root(), "models", cfg["model2"]))
            entry["meta2"] = cfg["meta2"]
            entry["meta2_sha256"] = sha256(project_file("data", cfg["meta2"]))
            entry["ens_w"] = cfg["ens_w"]
        meta["pools"][key] = entry
    with open(os.path.join(OUT_DIR, "freeze.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return meta


def set_env_and_build(pool_key, *, top_override=None, model_override=None):
    import pickle
    import scan_rotate_cost_real as H
    cfg = POOLS[pool_key]
    top = top_override or cfg["top"]
    model = model_override or cfg["model"]
    cache_dir = os.path.join(OUT_DIR, "cache")
    os.makedirs(cache_dir, exist_ok=True)
    cache_suffix = "-anchor" if os.environ.get("BT_ANCHOR_CACHE") == "1" else ""
    cache_path = os.path.join(cache_dir, "%s_t%s_%s_%s%s.pkl" % (
        pool_key, top, os.environ.get("BT_START", "2021-07-01"),
        os.environ.get("BT_END", "2026-08-14"), cache_suffix))
    os.environ["BT_PANEL"] = project_file("data", cfg["panel"])
    os.environ["BT_MODEL"] = os.path.join(data_root(), "models", model)
    os.environ["BT_META"] = project_file("data", cfg["meta"])
    os.environ["BT_ENSEMBLE"] = str(cfg["ens_w"]) if cfg["ens_w"] else ""
    os.environ["BT_MODEL2"] = os.path.join(data_root(), "models", cfg["model2"]) if cfg["model2"] else ""
    os.environ["BT_META2"] = project_file("data", cfg["meta2"]) if cfg["meta2"] else ""
    os.environ["BT_THRESHOLD"] = str(cfg["thr"])
    os.environ["BT_TOP"] = str(top)
    os.environ["BT_TOP10"] = str(TOP10)
    os.environ["BT_TRAIL"] = "0.08"
    os.environ["BT_TRAIL_ACTIVATE"] = "0.08"
    os.environ["BT_TRAIL_FIRST"] = "0"
    os.environ["BT_PKOUT"] = "0"
    os.environ["BT_START"] = os.environ.get("BT_START", "2021-07-01")
    os.environ["BT_END"] = os.environ.get("BT_END", "2026-08-14")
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
    H.STOP = STOP
    H.TP = LIVE_TP
    H.EXIT_MODE = "live_trail"
    H.TRAIL_PCT = LIVE_TRAIL
    H.TRAIL_ACTIVATE_PCT = LIVE_ACT
    H.TRAIL_FIRST = False
    H.PK_OUT = False
    if os.path.isfile(cache_path) and os.environ.get("BT_NO_CACHE") != "1":
        with open(cache_path, "rb") as f:
            dates, per_day, market_daily, maps = pickle.load(f)
        H._HIGH_MAP = maps["high"]
        H._ATR_MAP = maps["atr"]
        H._DOWN_LIMIT_MAP = maps["down"]
        print("[cache] 命中 %s" % os.path.basename(cache_path))
        return H, dates, per_day, market_daily, maps
    dates, per_day, market_daily, _ = H.build_per_day()
    import data_config as DC
    daily = pd.read_parquet(DC.MAIN_DAILY,
                            columns=["trade_date", "ts_code", "open", "high", "low", "down_limit"]).reset_index()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    daily["ts_code"] = daily["ts_code"].astype(str)
    universe = set()
    for row in per_day.values():
        universe.update(row.index.astype(str))
    daily = daily[daily["ts_code"].isin(universe)]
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


def _build_price_maps(dates, per_day):
    import data_config as DC
    H = __import__("scan_rotate_cost_real")
    daily = pd.read_parquet(DC.MAIN_DAILY,
                            columns=["trade_date", "ts_code", "open", "high", "low", "down_limit"]).reset_index()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    daily["ts_code"] = daily["ts_code"].astype(str)
    universe = set()
    for row in per_day.values():
        universe.update(row.index.astype(str))
    daily = daily[daily["ts_code"].isin(universe)]
    daily = daily[(daily["trade_date"] >= pd.Timestamp(dates[0]) - pd.Timedelta(days=45))
                  & (daily["trade_date"] <= pd.Timestamp(dates[-1]))]
    daily = daily.set_index(["trade_date", "ts_code"])
    maps = {
        "open": daily["open"].to_dict(),
        "high": daily["high"].to_dict(),
        "low": daily["low"].to_dict(),
        "down": daily["down_limit"].to_dict(),
        "atr": H._ATR_MAP,
    }
    return H, dates, per_day, None, maps


def _exit_decision(*, o_cur, high, low, cost, peak, cfg, age, mature, slip, allow_partial=True):
    """返回 (sell_ratio, reason, fill)。ratio=0.5 仅用于 S_50 的 TP 半仓。"""
    stop_line = cost * (1 + STOP)
    tp_line = cost * (1 + cfg["tp"]) if cfg["tp"] is not None else None
    activated = cfg["trail"] is not None and peak >= cost * (1 + cfg["activate"])
    trail_line = max(cost, peak * (1 - cfg["trail"])) if activated else None
    has_tp = tp_line is not None and ((o_cur >= tp_line) or
                                      (high is not None and high == high and high >= tp_line))
    has_trail = trail_line is not None and ((o_cur <= trail_line) or
                                            (low is not None and low == low and low <= trail_line))
    if mature:
        return 1.0, "MATURE", None
    if age < 2:
        return 0.0, "", None
    if cfg.get("trigger") == "open":
        ret = o_cur / cost - 1
        stop_line = cost * (1 + STOP)
        tp_line = cost * (1 + cfg["tp"]) if cfg["tp"] is not None else None
        trail_line = max(cost, peak * (1 - cfg["trail"])) if activated else None
        if ret <= STOP:
            return 1.0, "STOP", None
        if cfg["trail_first"] and activated and trail_line is not None and o_cur <= trail_line:
            return 1.0, "TRAIL", None
        if tp_line is not None and ret >= cfg["tp"]:
            return 1.0, "TP", None
        if trail_line is not None and o_cur <= trail_line:
            return 1.0, "TRAIL", None
        return 0.0, "", None
    if o_cur <= stop_line:
        return 1.0, "STOP", o_cur
    if low is not None and low == low and low <= stop_line:
        return 1.0, "STOP", stop_line
    if cfg["trail_first"] and has_trail:
        fill = o_cur if o_cur <= trail_line else trail_line
        return 1.0, "TRAIL", fill
    if has_tp:
        fill = o_cur if o_cur >= tp_line else tp_line
        ratio = 0.5 if (cfg["half_tp"] and allow_partial) else 1.0
        return ratio, "TP", fill
    if has_trail:
        fill = o_cur if o_cur <= trail_line else trail_line
        return 1.0, "TRAIL", fill
    return 0.0, "", None


def simulate(dates, per_day, maps, *, top, n, slip, threshold, cfg, exec_ok=True):
    """组合层完整重放（含资金路径分叉）；cfg 为预注册臂定义。"""
    H = __import__("scan_rotate_cost_real")
    if top != H.TOP:
        raise AssertionError("simulate top=%r 与 H.TOP=%r 不一致，拒绝口径漂移" % (top, H.TOP))
    M = len(dates)
    cash = 100000.0
    hold = {}
    trades, daily_ret, entries = [], [], []
    prev_total = 100000.0
    open_map = maps["open"]
    high_map, low_map, down_map = maps["high"], maps["low"], maps["down"]
    for i, day in enumerate(dates):
        row = per_day[day]
        if i > 0:
            for code in list(hold):
                item = hold[code]
                buy_price = open_map.get((dates[item["buy_i"] + 1], code)) if item["buy_i"] + 1 < M else None
                cur_price = open_map.get((day, code))
                if buy_price and cur_price and buy_price > 0:
                    item["value"] = item["invest"] * cur_price / buy_price
        for code in list(hold):
            item = hold[code]
            buy_price = open_map.get((dates[item["buy_i"] + 1], code)) if item["buy_i"] + 1 < M else None
            cur_price = open_map.get((day, code))
            if not (buy_price and cur_price and buy_price > 0):
                item["missing_days"] = item.get("missing_days", 0) + 1
                if item["missing_days"] >= DELIST_DAYS:
                    amount = item["value"]
                    cash += amount * (1 - DELIST_LOSS) - H.sell_fee(amount, code, slip)
                    trades.append(dict(buy_i=item["buy_i"], exit_i=i, code=code, reason="DELIST",
                                       ret=(amount * (1 - DELIST_LOSS) - H.sell_fee(amount, code, slip)) / item["buy_val"] - 1))
                    del hold[code]
                continue
            item["missing_days"] = 0
            high = high_map.get((day, code))
            peak = item.get("peak") or buy_price
            if (i - item["buy_i"]) >= 2 and high and high == high and high > 0:
                item["peak"] = max(peak, high)
            if not peak or peak <= 0:
                peak = buy_price
            down = down_map.get((day, code))
            one_word_down = down is not None and down == down and cur_price <= down + 1e-9
            if one_word_down:
                continue
            ratio, reason, fill = _exit_decision(
                o_cur=cur_price, high=high, low=low_map.get((day, code)), cost=buy_price,
                peak=peak, cfg=cfg, age=i - item["buy_i"], mature=(i - item["buy_i"]) >= n + 1,
                slip=slip)
            if ratio <= 0:
                continue
            if fill is not None and fill > 0 and reason != "MATURE":
                item["value"] = item["invest"] * fill / buy_price
            sold_value = item["value"] * ratio
            cash += sold_value - H.sell_fee(sold_value, code, slip)
            trades.append(dict(buy_i=item["buy_i"], exit_i=i, code=code, reason=reason,
                               ratio=ratio,
                               ret=(sold_value - H.sell_fee(sold_value, code, slip)) / item["buy_val"] - 1))
            if ratio >= 1:
                del hold[code]
            else:
                item["value"] -= sold_value
                item["invest"] -= sold_value
                item["buy_val"] -= sold_value
        while len(hold) < top:
            candidates = row[~row.index.isin(hold)]
            candidates = candidates[candidates["total_new"] >= threshold]
            if exec_ok:
                candidates = candidates[candidates.apply(H._executable, axis=1)]
            if len(candidates) == 0:
                break
            best = candidates.nlargest(1, "total_new").index[0]
            budget = cash * float(os.environ.get("BT_DEPLOY_PCT", DEPLOY)) / (top - len(hold))
            fee = H.buy_fee(budget, best, slip)
            invest = budget - fee
            if invest <= 0:
                break
            cash -= budget
            hold[best] = {"value": invest, "buy_val": invest, "buy_i": i, "invest": invest}
            entries.append(dict(buy_i=i, code=best,
                                buy_price=open_map.get((dates[i + 1], best)) if i + 1 < M else None,
                                invest=invest, buy_val=invest))
        total_now = cash + sum(item["value"] for item in hold.values())
        daily_ret.append(total_now / prev_total - 1 if prev_total > 0 else 0.0)
        prev_total = total_now
    for code, item in hold.items():
        amount = item["value"]
        trades.append(dict(buy_i=item["buy_i"], exit_i=M, code=code, reason="EOS", ratio=1.0,
                           ret=(amount - H.sell_fee(amount, code, slip)) / item["buy_val"] - 1))
    return trades, pd.Series(daily_ret, index=dates[:len(daily_ret)]), entries


def replay_entries(dates, maps, entries, *, n, slip, cfg, count_conflict=False):
    """同入场反事实：固定入场序列，只重放出场；忽略资金再投放路径。"""
    H = __import__("scan_rotate_cost_real")
    open_map = maps["open"]
    high_map, low_map, down_map = maps["high"], maps["low"], maps["down"]
    M = len(dates)
    out = []
    for entry in entries:
        buy_i, code = entry["buy_i"], entry["code"]
        cost = open_map.get((dates[buy_i + 1], code)) if buy_i + 1 < M else None
        if not cost or cost <= 0:
            continue
        peak = cost
        result = None
        for j in range(buy_i + 1, min(buy_i + n + 2, M)):
            day = dates[j]
            cur = open_map.get((day, code))
            if not cur or cur <= 0:
                continue
            high = high_map.get((day, code))
            if (j - buy_i) >= 2 and high and high == high and high > 0:
                peak = max(peak, high)
            down = down_map.get((day, code))
            if down is not None and down == down and cur <= down + 1e-9:
                continue
            if count_conflict and (j - buy_i) >= 2:
                tp_line = cost * (1 + cfg["tp"]) if cfg["tp"] is not None else None
                activated = cfg["trail"] is not None and peak >= cost * (1 + cfg["activate"])
                trail_line = max(cost, peak * (1 - cfg["trail"])) if activated else None
                has_tp = tp_line is not None and ((cur >= tp_line) or (high is not None and high == high and high >= tp_line))
                has_trail = trail_line is not None and ((cur <= trail_line) or
                                                        (low_map.get((day, code)) is not None and
                                                         low_map[(day, code)] == low_map[(day, code)] and
                                                         low_map[(day, code)] <= trail_line))
                if has_tp and has_trail:
                    entry["conflict_count"] = entry.get("conflict_count", 0) + 1
            ratio, reason, fill = _exit_decision(
                o_cur=cur, high=high, low=low_map.get((day, code)), cost=cost, peak=peak,
                cfg=cfg, age=j - buy_i, mature=(j - buy_i) >= n + 1, slip=slip)
            if ratio > 0:
                ret = fill / cost - 1 if fill and fill > 0 else cur / cost - 1
                result = dict(reason=reason, ret=ret, ratio=ratio)
                break
        if result is None:
            eos_price = open_map.get((dates[min(buy_i + n + 1, M - 1)], code), cost)
            result = dict(reason="EOS", ret=eos_price / cost - 1, ratio=1.0)
        amount = entry["invest"] * (1 + result["ret"])
        result["ret"] = (amount - H.sell_fee(amount, code, slip)) / entry["buy_val"] - 1
        result["code"] = code
        result["buy_i"] = buy_i
        out.append(result)
    return out


def seg_stats(daily_ret, start, end):
    series = daily_ret[(daily_ret.index >= pd.Timestamp(start)) & (daily_ret.index <= pd.Timestamp(end))]
    if len(series) == 0:
        return dict(days=0, total_return=0.0, max_drawdown=0.0)
    nav = (1 + series).cumprod()
    return dict(days=len(series), total_return=float(nav.iloc[-1] - 1),
                max_drawdown=float((nav / nav.cummax() - 1).min()))


def block_bootstrap_ci(values, n_boot=2000, block=10, seed=7):
    values = np.asarray(values, dtype=float)
    n = len(values)
    if n < 5:
        return [float("nan"), float("nan")]
    rng = np.random.default_rng(seed)
    means = []
    for _ in range(n_boot):
        starts = rng.integers(0, max(1, n - block + 1), size=int(math.ceil(n / block)))
        idx = np.concatenate([np.arange(s, min(s + block, n)) for s in starts])[:n]
        means.append(values[idx].mean())
    return [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]


def t_paired(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if len(values) < 3 or values.std(ddof=1) == 0:
        return float("nan")
    return float(values.mean() / (values.std(ddof=1) / math.sqrt(len(values))))


def segment_dates(dates, start, end):
    start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
    return [day for day in dates if start_ts <= day <= end_ts]


def run_anchor(pool_key):
    cfg = POOLS[pool_key]
    os.environ["BT_START"] = "2021-07-01"
    os.environ["BT_END"] = "2026-08-14"
    os.environ["BT_DEPLOY_PCT"] = str(DEPLOY)
    os.environ["BT_ANCHOR_CACHE"] = "1"
    _, dates, per_day, _, maps = set_env_and_build(
        pool_key, top_override=cfg["anchor_top"], model_override=cfg["anchor_model"])
    os.environ.pop("BT_ANCHOR_CACHE", None)
    o1_cfg = dict(ARM_BY_ID["B0"], trigger="open")
    rows, ok = [], True
    for name, start, end, kind in SEGMENTS:
        if kind != "test":
            continue
        dseg = segment_dates(dates, start, end)
        trades, daily, _ = simulate(dseg, per_day, maps, top=cfg["anchor_top"], n=cfg["n"],
                                    slip=0.001, threshold=cfg["thr"], cfg=o1_cfg)
        stats = seg_stats(daily, start, end)
        expected = ANCHOR[name]
        ret_diff = abs(stats["total_return"] - expected["total_return"])
        passed = ret_diff <= 1e-9 and len(trades) == expected["trades"]
        ok = ok and passed
        rows.append(dict(seg=name, got_ret=stats["total_return"], exp_ret=expected["total_return"],
                         ret_diff=ret_diff, got_trades=len(trades), exp_trades=expected["trades"], pass_=passed))
    set_env_and_build(pool_key)
    with open(os.path.join(OUT_DIR, "anchor_%s.json" % pool_key), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print("[anchor:%s] %s" % (pool_key, json.dumps(rows, ensure_ascii=False)))
    return ok


def run_trade_anchor(pool_key, entries_by_seg=None):
    """B0/A2-I1 逐笔闸门：用 grid 口径重建入场，按段内 dseg 逐段重放。"""
    cfg = POOLS[pool_key]
    if entries_by_seg is None:
        os.environ["BT_START"] = "2021-07-01"
        os.environ["BT_END"] = "2026-08-14"
        os.environ["BT_DEPLOY_PCT"] = str(DEPLOY)
        _, dates, per_day, _, maps = set_env_and_build(pool_key)
        entries_by_seg = {}
        for name, start, end, _ in SEGMENTS:
            dseg = segment_dates(dates, start, end)
            _, _, seg_entries = simulate(dseg, per_day, maps, top=cfg["top"], n=cfg["n"],
                                         slip=0.001, threshold=cfg["thr"], cfg=ARM_BY_ID["B0"])
            entries_by_seg[name] = [dict(entry) for entry in seg_entries]
    else:
        _, dates, _, _, maps = set_env_and_build(pool_key)
    base_cf, _ = run_base_ledger(pool_key)
    regenerated = []
    for name, start, end, _ in SEGMENTS:
        if name not in entries_by_seg:
            continue
        regenerated.extend(replay_entries(segment_dates(dates, start, end), maps,
                                          entries_by_seg[name], n=cfg["n"], slip=0.001,
                                          cfg=ARM_BY_ID["B0"]))
    got = np.array([entry["ret"] for entry in regenerated], dtype=float)
    expected = np.array([entry["ret"] for entry in base_cf], dtype=float)
    same_count = len(got) == len(expected)
    max_diff = float(np.max(np.abs(got - expected))) if same_count else float("inf")
    passed = same_count and max_diff <= 1e-9
    first5 = []
    for index in range(5):
        first5.append(dict(i=index,
                           got=float(got[index]) if index < len(got) else None,
                           expected=float(expected[index]) if index < len(expected) else None))
    result = dict(pool=pool_key, status="PASS" if passed else "FAIL",
                  expected_count=int(len(expected)), regenerated_count=int(len(got)),
                  max_abs_diff=max_diff, atol=1e-9, first5=first5,
                  entry_counts={name: len(entries) for name, entries in entries_by_seg.items()})
    with open(os.path.join(OUT_DIR, "anchor_trade_%s.json" % pool_key), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print("[trade-anchor:%s] %s" % (pool_key, json.dumps(result, ensure_ascii=False)))
    return passed, result


def run_base_ledger(pool_key):
    """从既有 stop-grid 结果读取基准逐笔（A2/I1），保证同入场锚点完全一致。"""
    path = os.path.join(PROJ, "results", "stop_level_grid_20261113", "grid_%s.json" % pool_key)
    with open(path, encoding="utf-8") as f:
        old = json.load(f)
    return old["counterfactual"]["A2/I1"], old


def run_pool(pool_key):
    cfg = POOLS[pool_key]
    os.environ["BT_DEPLOY_PCT"] = str(DEPLOY)
    _, dates, per_day, _, maps = set_env_and_build(pool_key)
    print("[%s] 构建完成 dates=%d 起=%s 止=%s" % (pool_key, len(dates), dates[0].date(), dates[-1].date()))
    base_cf, old = run_base_ledger(pool_key)
    base_returns = [entry["ret"] for entry in base_cf]
    old_base_row = next(row for row in old["grid"] if row["arm"] == "A2" and row["caliber"] == "I1")
    trade_anchor_passed, trade_anchor = run_trade_anchor(pool_key)
    if not trade_anchor_passed:
        raise RuntimeError("B0 逐笔闸门未通过：%s" % json.dumps(trade_anchor, ensure_ascii=False))
    grid = []
    for arm_cfg in ARMS:
        arm_id = arm_cfg["id"]
        entries_by_seg = {}
        for name, start, end, _ in SEGMENTS:
            dseg = segment_dates(dates, start, end)
            _, _, seg_entries = simulate(dseg, per_day, maps, top=cfg["top"], n=cfg["n"],
                                         slip=0.001, threshold=cfg["thr"], cfg=ARM_BY_ID["B0"])
            entries_by_seg[name] = [dict(entry) for entry in seg_entries]
        conflict_entries = [entry for seg_entries in entries_by_seg.values() for entry in seg_entries]
        cf, conflicts = [], 0
        for name, start, end, _ in SEGMENTS:
            if name not in entries_by_seg:
                continue
            cf.extend(replay_entries(segment_dates(dates, start, end), maps, entries_by_seg[name],
                                     n=cfg["n"], slip=0.001, cfg=arm_cfg, count_conflict=True))
        conflicts = sum(entry.get("conflict_count", 0) for entry in conflict_entries)
        if arm_id == "B0":
            cf = base_cf
        seg_cells, reasons = {}, {}
        for name, start, end, _ in SEGMENTS:
            dseg = segment_dates(dates, start, end)
            trades, daily, _ = simulate(dseg, per_day, maps, top=cfg["top"], n=cfg["n"],
                                        slip=0.001, threshold=cfg["thr"], cfg=arm_cfg)
            seg_cells[name] = seg_stats(daily, start, end)
            for trade in trades:
                reasons[trade["reason"]] = reasons.get(trade["reason"], 0) + 1
        sensitivity = {}
        if not arm_cfg["descriptive"] or arm_id == "S_50":
            for slip in (0.002, 0.003):
                sens = []
                for name, start, end, _ in SEGMENTS:
                    dseg = segment_dates(dates, start, end)
                    _, _, seg_entries = simulate(dseg, per_day, maps, top=cfg["top"], n=cfg["n"],
                                                 slip=slip, threshold=cfg["thr"], cfg=ARM_BY_ID["B0"])
                    sens.extend(replay_entries(dseg, maps, [dict(entry) for entry in seg_entries],
                                               n=cfg["n"], slip=slip, cfg=arm_cfg))
                sensitivity["%.3f" % slip] = [entry["ret"] for entry in sens]
        row = dict(arm=arm_id, family=arm_cfg["family"], descriptive=arm_cfg["descriptive"],
                   pair=[dict(reason=entry["reason"], ret=entry["ret"]) for entry in cf],
                   segs=seg_cells, reasons=reasons, conflict_n=conflicts,
                   sensitivity=sensitivity)
        grid.append(row)
        print("[%s] %s n=%d reasons=%s" % (pool_key, arm_id, len(cf), reasons))
    o1_trades, o1_daily, _ = simulate(segment_dates(dates, "2024-07-01", "2024-12-31"), per_day, maps,
                                      top=cfg["top"], n=cfg["n"], slip=0.001,
                                      threshold=cfg["thr"], cfg=ARM_BY_ID["B0"])
    result = dict(pool=pool_key, config=dict(top=cfg["top"], n=cfg["n"], thr=cfg["thr"]),
                  base_source="stop_level_grid_20261113/grid_%s.json:A2/I1" % pool_key,
                  base_rets=base_returns, base_grid_segs=old_base_row["segs"],
                  o1_baseline_2024h2=seg_stats(o1_daily, "2024-07-01", "2024-12-31"),
                  grid=grid)
    with open(os.path.join(OUT_DIR, "grid_%s.json" % pool_key), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
    return result


def _holm(pvalues):
    names = [key for key, value in pvalues.items() if np.isfinite(value)]
    thresholds = {name: 0.05 / (len(names) - rank) for rank, name in
                  enumerate(sorted(names, key=lambda key: pvalues[key]))}
    ok = {name: False for name in names}
    for rank, name in enumerate(sorted(names, key=lambda key: pvalues[key])):
        threshold = 0.05 / (len(names) - rank)
        if pvalues[name] <= threshold:
            ok[name] = True
        else:
            break
    return ok, thresholds


def analyze(pool_keys):
    from scipy import stats as scipystats
    rows, pvalues = [], {}
    for pool_key in pool_keys:
        path = os.path.join(OUT_DIR, "grid_%s.json" % pool_key)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        base = np.array(data["base_rets"], dtype=float)
        base_segs = data["base_grid_segs"]
        for row in data["grid"]:
            arm_cfg = ARM_BY_ID[row["arm"]]
            current = np.array([entry["ret"] for entry in row["pair"]], dtype=float)
            diff = current - base
            t_value = t_paired(diff)
            p_value = float(2 * scipystats.t.sf(abs(t_value), len(diff) - 1)) if np.isfinite(t_value) else float("nan")
            ci = block_bootstrap_ci(diff)
            test_diffs, dd_diffs = [], []
            for name, start, end, kind in SEGMENTS:
                if kind != "test":
                    continue
                test_diffs.append(row["segs"][name]["total_return"] - base_segs[name]["total_return"])
                dd_diffs.append(row["segs"][name]["max_drawdown"] - base_segs[name]["max_drawdown"])
            direction = float(np.mean(test_diffs))
            consistency = sum(1 for value in test_diffs
                              if np.sign(value) == np.sign(direction) and direction != 0)
            all_diffs = [row["segs"][name]["total_return"] - base_segs[name]["total_return"]
                         for name, _, _, _ in SEGMENTS]
            sensitivity2 = None
            sens2 = row.get("sensitivity", {}).get("0.002")
            if sens2 is not None and len(sens2) == len(base):
                sensitivity2 = float(np.mean(np.array(sens2) - base))
            key = "%s/%s" % (pool_key, row["arm"])
            if arm_cfg.get("primary"):
                pvalues[key] = p_value
            rows.append(dict(pool=pool_key, arm=row["arm"], family=arm_cfg["family"],
                             descriptive=bool(arm_cfg["descriptive"]), primary=bool(arm_cfg.get("primary")),
                             n=int(len(diff)), mean_d=float(np.mean(diff)), t=float(t_value), p=p_value,
                             ci=[float(ci[0]), float(ci[1])], seg_diff=float(direction),
                             dd_mean=float(np.mean(dd_diffs)), dd_worst=float(np.min(dd_diffs)),
                             consistency=int(consistency), all_direction=float(np.nansum(all_diffs)),
                             cost_slip002=None if sensitivity2 is None else sensitivity2,
                             reasons=row["reasons"], conflict_n=row["conflict_n"]))
    holm_ok, holm_threshold = _holm(pvalues)
    verdicts = []
    for row in rows:
        if row["descriptive"]:
            verdict = "DESCRIPTIVE"
            checks = {}
        elif row["n"] < 200:
            verdict = "INSUFFICIENT"
            checks = {}
        else:
            checks = {
                "幅度": bool(row["mean_d"] >= 0.01 and row["seg_diff"] >= 0.005),
                "显著性": bool(np.isfinite(row["t"]) and row["t"] >= 2.0 and row["ci"][0] > 0),
                "回撤守卫": bool(row["dd_mean"] >= -0.01 and row["dd_worst"] >= -0.03),
                "一致性": bool(row["consistency"] >= 4),
                "成本稳健": bool(row["cost_slip002"] is not None and row["cost_slip002"] > 0),
                "Holm多重比较": bool(holm_ok.get("%s/%s" % (row["pool"], row["arm"]), False)),
                "方向一致": bool(np.sign(row["all_direction"]) == np.sign(row["seg_diff"])),
            }
            if all(checks.values()):
                verdict = "PASS"
            elif np.isfinite(row["t"]) and row["t"] <= -2.0:
                verdict = "REJECT"
            else:
                verdict = "INCONCLUSIVE"
        verdicts.append(dict(pool=row["pool"], arm=row["arm"], family=row["family"], verdict=verdict,
                             primary=row["primary"], descriptive=row["descriptive"],
                             n=row["n"], mean_d=row["mean_d"], t=row["t"], p=row["p"],
                             ci=row["ci"], seg_diff=row["seg_diff"], dd_mean=row["dd_mean"],
                             dd_worst=row["dd_worst"], consistency=row["consistency"],
                             cost_slip002=row["cost_slip002"], conflict_n=row["conflict_n"],
                             checks=checks,
                             holm=holm_ok.get("%s/%s" % (row["pool"], row["arm"])) if row["primary"] else None))
    analysis = dict(generated=datetime.now().isoformat(timespec="seconds"), rows=rows,
                    verdicts=verdicts, holm=holm_ok, holm_thresholds=holm_threshold)
    with open(os.path.join(OUT_DIR, "analysis.json"), "w", encoding="utf-8") as f:
        json.dump(analysis, f, ensure_ascii=False, indent=2)
    _write_verdict(analysis, pool_keys)
    return analysis


def _write_verdict(analysis, pool_keys):
    lines = ["# P16 出场腿 TP / TRAIL 网格 · 判定（自动生成）", "",
             "> 生成 %s ｜ 预注册 v1.0 ｜ PASS 仅代表值得进落地评估，不得据此改生产" % analysis["generated"], "",
             "## 一、配对主证据（全 11 段，基准 = B0 / A2-I1 入场序列）", "",
             "| 池 | 臂 | 家族 | n | mean_d | t | p | 95%CI | test段收益差 | 回撤均值差 | 最差段 | 一致段 | Holm | 冲突tick |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in analysis["rows"]:
        holm = "—" if not row["primary"] else ("Y" if analysis["holm"].get(
            "%s/%s" % (row["pool"], row["arm"])) else "N")
        lines.append("| %s | %s | %s | %d | %+.2f%% | %+.2f | %.4f | [%+.2f%%, %+.2f%%] | %+.2f%% | %+.2f%% | %+.2f%% | %d/5 | %s | %d |" % (
            row["pool"], row["arm"], row["family"], row["n"], row["mean_d"] * 100,
            row["t"], row["p"], row["ci"][0] * 100, row["ci"][1] * 100,
            row["seg_diff"] * 100, row["dd_mean"] * 100, row["dd_worst"] * 100,
            row["consistency"], holm, row["conflict_n"]))
    lines += ["", "## 二、判定", "", "| 池 | 臂 | 判定 | 未过项 |", "|---|---|---|---|"]
    for verdict in analysis["verdicts"]:
        failed = [key for key, passed in verdict["checks"].items() if not passed]
        lines.append("| %s | %s | **%s** | %s |" % (verdict["pool"], verdict["arm"],
                                                    verdict["verdict"], "、".join(failed) or "—"))
    lines += ["", "## 三、口径与限制", "",
              "- 主证据：固定 B0 入场序列的同入场反事实，忽略资金再投放路径，属收益上界。",
              "- 第二证据与一致性只认 test 5 段；全段与 test 方向相反一律 INCONCLUSIVE。",
              "- I1 为 O/H/L 三价近似；TRAIL 峰值只用 T-1 high，比 live tick 口径保守。",
              "- 单源 astock；test 段是选型已使用过的集合，不是干净 OOS。",
              "- PASS 也不改生产；任何参数变更须另行拍板 + 重建部署 + 纸面前向。"]
    with open(os.path.join(OUT_DIR, "verdict.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", default=DEFAULT_DATA_ROOT)
    parser.add_argument("--pool", default="all", choices=["g2", "ens", "v1x", "all"])
    parser.add_argument("--anchor-only", action="store_true")
    parser.add_argument("--analyze", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()
    os.environ["DATA_ROOT"] = args.data_root
    if args.no_cache:
        os.environ["BT_NO_CACHE"] = "1"
    keys = list(POOLS) if args.pool == "all" else [args.pool]
    if args.analyze:
        analyze(keys)
        return
    freeze(keys)
    if not run_anchor("g2"):
        with open(os.path.join(OUT_DIR, "defect_report.md"), "w", encoding="utf-8") as f:
            f.write("# P16 出场腿网格锚点复现失败（2026-12-15）\n\n"
                    "锚点误差 > 1e-9 或笔数不一致，按预注册 §七.3 停手；未产出任何判定结果。详见 anchor_g2.json。\n")
        raise SystemExit(3)
    if args.anchor_only:
        return
    for key in keys:
        try:
            run_pool(key)
        except RuntimeError as exc:
            with open(os.path.join(OUT_DIR, "defect_report.md"), "w", encoding="utf-8") as f:
                f.write("# P16 出场腿网格逐笔闸门失败（2026-12-15）\n\n%s\n" % exc)
            raise SystemExit(3)
    analyze(keys)


if __name__ == "__main__":
    main()
