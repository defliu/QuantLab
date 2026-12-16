# coding: utf-8
"""item 57 锁利机制回测公共内核。

两个引擎严格分离：
  * 锚点门禁原样调用 tp_trail_grid_20261215.py，证明旧实现和输入未变。
  * 机制臂使用本文件的整手、收盘 NAV、实际费用引擎；所有 d_seg/dd_seg/d_i
    都相对同一机制引擎的 B0，绝不跨引擎相减。
"""
import gc
import hashlib
import json
import math
import os
import pickle
import subprocess
import sys
from datetime import datetime

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(PROJ))
if PROJ not in sys.path:
    sys.path.insert(0, PROJ)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
os.chdir(PROJ)

DATA_ROOT = "D:/QuantLab"
LEGACY_CACHE = (
    "D:/Workspace/orca/QuantLab/tp-trail-grid/projects/"
    "Project_16_LightGBM股票大师/results/tp_trail_grid_20261215/cache"
)
STOP = -0.07
TP = 0.15
TRAIL = 0.08
ACTIVATE = 0.08
DEPLOY = 0.98
INITIAL = 100000.0
DELIST_DAYS = 60
DELIST_LOSS = 0.5
COMM_RATE, COMM_MIN = 0.0002, 5.0
STAMP_RATE, TRANS_RATE = 0.0005, 0.00001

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
TEST_SEGS = [row[0] for row in SEGMENTS if row[3] == "test"]

POOLS = {
    "g2": dict(panel="feature_panel_v3_enh2_n3_bt.parquet",
               model="lgb_model_v3_g2_strong_real_20260825_1964t.txt",
               meta="features_v3_g2_strong_real_20260825.json",
               model2=None, meta2=None, ens_w=None, thr=60.0, top=3, n=15),
    "ens": dict(panel="feature_panel_v3_enh2_n3_bt.parquet",
                model="lgb_model_v3_g2_strong_real_20260825_1964t.txt",
                meta="features_v3_g2_strong_real_20260825.json",
                model2="lgb_model_v3_enh.txt", meta2="features_v3_enh.json",
                ens_w=0.5, thr=60.0, top=5, n=10),
    "v1x": dict(panel="feature_panel_v3_sc.parquet",
                model="lgb_model_v3_enh.txt", meta="features_v3_enh.json",
                model2=None, meta2=None, ens_w=None, thr=58.0, top=2, n=5),
}

ANCHOR = {
    "2024H2": dict(trades=23, total_return=0.3441002804682234),
    "2025H1": dict(trades=18, total_return=0.3826005623212092),
    "2025H2": dict(trades=19, total_return=0.47627546006359456),
    "2026H1": dict(trades=17, total_return=0.648163252047051),
    "2026Q3+": dict(trades=5, total_return=0.2385185729796908),
}


def project_file(*parts):
    return os.path.join(DATA_ROOT, "projects", "Project_16_LightGBM股票大师", *parts)


def worktree_file(*parts):
    return os.path.join(PROJ, *parts)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def json_safe(value):
    """把 numpy 标量与非有限浮点转成严格 JSON 可接受的值。"""
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(json_safe(payload), handle, ensure_ascii=False,
                  indent=2, allow_nan=False)
    os.replace(tmp, path)


def buy_fee(amount, code, slip):
    del code
    return max(COMM_MIN, amount * COMM_RATE) + amount * TRANS_RATE + amount * slip


def sell_fee(amount, code, slip):
    del code
    return (max(COMM_MIN, amount * COMM_RATE) + amount * STAMP_RATE
            + amount * TRANS_RATE + amount * slip)


def cache_path(pool_key, *, anchor=False):
    cfg = POOLS[pool_key]
    top = 2 if anchor else cfg["top"]
    suffix = "-anchor" if anchor else ""
    name = "%s_t%s_2021-07-01_2026-08-14%s.pkl" % (pool_key, top, suffix)
    return os.path.join(LEGACY_CACHE, name)


def _set_legacy_harness(top, threshold, maps):
    import scan_rotate_cost_real as harness

    harness.TOP = top
    harness.THRESHOLD = threshold
    harness.STOP = STOP
    harness.TP = TP
    harness.EXIT_MODE = "live_trail"
    harness.TRAIL_PCT = TRAIL
    harness.TRAIL_ACTIVATE_PCT = ACTIVATE
    harness.TRAIL_FIRST = False
    harness.PK_OUT = False
    harness._HIGH_MAP = maps["high"]
    harness._ATR_MAP = maps["atr"]
    harness._DOWN_LIMIT_MAP = maps["down"]
    return harness


def load_cache(pool_key, *, anchor=False):
    cfg = POOLS[pool_key]
    top = 2 if anchor else cfg["top"]
    with open(cache_path(pool_key, anchor=anchor), "rb") as handle:
        dates, per_day, market_daily, maps = pickle.load(handle)
    harness = _set_legacy_harness(top, cfg["thr"], maps)
    return harness, list(dates), per_day, market_daily, maps


def load_close_map(dates, per_day):
    import data_config as data_config

    universe = set()
    for row in per_day.values():
        universe.update(str(code) for code in row.index)
    daily = pd.read_parquet(data_config.MAIN_DAILY, columns=["close"]).reset_index()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    daily["ts_code"] = daily["ts_code"].astype(str)
    start, end = pd.Timestamp(dates[0]), pd.Timestamp(dates[-1])
    daily = daily[
        daily["ts_code"].isin(universe)
        & (daily["trade_date"] >= start)
        & (daily["trade_date"] <= end)
    ]
    result = {
        (timestamp, code): float(close)
        for timestamp, code, close in zip(
            daily["trade_date"], daily["ts_code"], daily["close"]
        )
        if pd.notna(close)
    }
    del daily
    return result


def segment_dates(dates, start, end):
    start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
    return [day for day in dates if start_ts <= day <= end_ts]


def _finite(value):
    try:
        return value is not None and bool(np.isfinite(value))
    except (TypeError, ValueError):
        return False


def _executable(row):
    if not _finite(row.get("vol_next")) or row.get("vol_next") <= 0:
        return False
    if _finite(row.get("suspend_next")):
        return False
    up_limit = row.get("up_limit_next")
    open_next = row.get("open_next")
    if _finite(up_limit) and _finite(open_next) and open_next >= up_limit:
        return False
    return True


def _candidate_codes(row, held, threshold, slots):
    if row is None or len(row) == 0 or slots <= 0:
        return []
    held_codes = set(str(code) for code in held)
    records = []
    for ordinal, (raw_code, values) in enumerate(row.iterrows()):
        code = str(raw_code)
        if code in held_codes:
            continue
        score = values.get("total_new")
        if not _finite(score) or score < threshold or not _executable(values):
            continue
        records.append((-float(score), ordinal, code))
    records.sort()
    return [record[2] for record in records[:slots]]


def _row_value(row, code, column, default=None):
    if row is None or len(row) == 0 or column not in row.columns:
        return default
    matches = row[row.index.astype(str) == str(code)]
    if matches.empty:
        return default
    return matches.iloc[0].get(column, default)


def _max_lot_shares(budget, price, slip):
    if not (_finite(price) and price > 0 and budget > 0):
        return 0
    shares = int(budget / (price * (1 + COMM_RATE + TRANS_RATE + slip)) / 100) * 100
    while shares > 0:
        gross = shares * price
        if gross + buy_fee(gross, "", slip) <= budget + 1e-9:
            break
        shares -= 100
    return max(0, shares)


def breakeven_price(shares, basis, slip):
    if shares <= 0 or basis <= 0:
        return float("inf")
    low = 0.01
    high = max(1.0, basis / shares * 2.0)

    def net(price):
        gross = shares * price
        return gross - sell_fee(gross, "", slip)

    while net(high) < basis:
        high *= 2.0
    for _ in range(90):
        mid = (low + high) / 2.0
        if net(mid) >= basis:
            high = mid
        else:
            low = mid
    return high


def _sell(position, shares, price, slip, day_str, reason, extra=None):
    if shares <= 0 or position["shares"] <= 0:
        return None
    shares = min(int(shares), int(position["shares"]))
    old_shares = position["shares"]
    gross = shares * float(price)
    fee = sell_fee(gross, position["code"], slip)
    net = gross - fee
    position["shares"] -= shares
    if position["shares"] > 0:
        position["basis"] *= position["shares"] / old_shares
    else:
        position["basis"] = 0.0
    sale = dict(
        date=day_str, shares=shares, price=float(price), gross=float(gross),
        fee=float(fee), net=float(net), reason=reason,
    )
    if extra:
        sale.update(extra)
    position["sells"].append(sale)
    return net


def _force_close(position, day, close_map, slip, reason_prefix="EOS"):
    if position["shares"] <= 0:
        return 0.0
    price = close_map.get((day, position["code"]))
    if not _finite(price) or price <= 0:
        price = position.get("last_price", position["cost"])
    price = float(price)
    if reason_prefix == "DELIST":
        price *= (1.0 - DELIST_LOSS)
    return _sell(position, position["shares"], price, slip,
                 str(pd.Timestamp(day).date()), reason_prefix)


def _finish_position(position, exit_reason=None):
    proceeds = sum(sale["net"] for sale in position["sells"])
    fees = sum(sale["fee"] for sale in position["sells"])
    split = position.get("split")
    split_out = None
    if split:
        split_out = dict(split)
        followup = split_out.get("max_high_after_split")
        if _finite(followup) and followup > 0:
            split_out["followup_max_gain"] = float(followup / split_out["sale_price"] - 1.0)
        else:
            split_out["followup_max_gain"] = None
    return dict(
        signal_date=position["signal_date"],
        buy_date=position["buy_date"],
        exit_date=position["sells"][-1]["date"] if position["sells"] else None,
        code=position["code"],
        ret=(float(proceeds / position["buy_outflow"] - 1.0)
             if position["buy_outflow"] > 0 else float("nan")),
        buy_gross=float(position["buy_gross"]),
        buy_fee=float(position["buy_fee"]),
        proceeds=float(proceeds), buy_outflow=float(position["buy_outflow"]),
        sell_fees=float(fees), sell_count=len(position["sells"]),
        split=split_out, split_count=1 if split else 0,
        be_gaps=list(position.get("be_gaps", [])),
        exit_reason=(position["sells"][-1]["reason"] if position["sells"] else exit_reason),
        reasons=[sale["reason"] for sale in position["sells"]],
        sells=list(position["sells"]),
    )


def _baseline_exit(o_cur, high, low, cost, peak, age, n):
    if age >= n + 1:
        return 1.0, o_cur, "MATURE"
    stop_line = cost * (1 + STOP)
    if o_cur <= stop_line:
        return 1.0, o_cur, "STOP"
    if _finite(low) and low <= stop_line:
        return 1.0, stop_line, "STOP"
    tp_line = cost * (1 + TP)
    if o_cur >= tp_line:
        return 1.0, o_cur, "TP"
    if _finite(high) and high >= tp_line:
        return 1.0, tp_line, "TP"
    if peak >= cost * (1 + ACTIVATE):
        trail_line = max(cost, peak * (1 - TRAIL))
        if o_cur <= trail_line:
            return 1.0, o_cur, "TRAIL"
        if _finite(low) and low <= trail_line:
            return 1.0, trail_line, "TRAIL"
    return 0.0, None, ""


def _post_split_exit(o_cur, high, low, cost, peak, rem_mode, age, n):
    if age >= n + 1:
        return 1.0, o_cur, "MATURE"
    if rem_mode == "T20":
        stop_line = cost * (1 + STOP)
        tp_line = cost * 1.20
        use_trail = False
    else:
        stop_line = cost * (1 + STOP)
        tp_line = cost * (1 + TP)
        use_trail = True
    if o_cur <= stop_line:
        return 1.0, o_cur, "STOP"
    if _finite(low) and low <= stop_line:
        return 1.0, stop_line, "STOP"
    if o_cur >= tp_line:
        return 1.0, o_cur, "T20" if rem_mode == "T20" else "TP"
    if _finite(high) and high >= tp_line:
        return 1.0, tp_line, "T20" if rem_mode == "T20" else "TP"
    if use_trail and peak >= cost * (1 + ACTIVATE):
        trail_line = max(cost, peak * (1 - TRAIL))
        if o_cur <= trail_line:
            return 1.0, o_cur, "TRAIL"
        if _finite(low) and low <= trail_line:
            return 1.0, trail_line, "TRAIL"
    return 0.0, None, ""


def _post_split_breakeven_exit(o_cur, high, low, cost, peak, be_line, age, n):
    if age >= n + 1:
        return 1.0, o_cur, "MATURE", False
    if o_cur <= be_line:
        return 1.0, o_cur, "BREAKEVEN_GAP" if o_cur < be_line - 1e-9 else "BREAKEVEN", o_cur < be_line - 1e-9
    if _finite(low) and low <= be_line:
        return 1.0, be_line, "BREAKEVEN", False
    tp_line = cost * (1 + TP)
    if o_cur >= tp_line:
        return 1.0, o_cur, "TP", False
    if _finite(high) and high >= tp_line:
        return 1.0, tp_line, "TP", False
    if peak >= cost * (1 + ACTIVATE):
        trail_line = max(cost, peak * (1 - TRAIL))
        if o_cur <= trail_line:
            return 1.0, o_cur, "TRAIL", False
        if _finite(low) and low <= trail_line:
            return 1.0, trail_line, "TRAIL", False
    return 0.0, None, "", False


def _single_entry_return(dates, maps, close_map, signal_i, code, budget, n, slip):
    if signal_i + 1 >= len(dates):
        return None
    buy_day = dates[signal_i + 1]
    buy_price = maps["open"].get((buy_day, code))
    if not _finite(buy_price) or buy_price <= 0:
        return dict(ret=None, reason="NO_OPEN")
    shares = _max_lot_shares(budget, buy_price, slip)
    if shares <= 0:
        return dict(ret=None, reason="BELOW_BOARD_LOT")
    gross = shares * buy_price
    outflow = gross + buy_fee(gross, code, slip)
    peak = float(buy_price)
    last_price = float(buy_price)
    for index in range(signal_i + 1, len(dates)):
        day = dates[index]
        o_cur = maps["open"].get((day, code))
        close = close_map.get((day, code))
        if _finite(close) and close > 0:
            last_price = float(close)
        if not (_finite(o_cur) and o_cur > 0):
            continue
        if _finite(close) and close > 0:
            last_price = float(close)
        else:
            last_price = float(o_cur)
        down = maps["down"].get((day, code))
        one_word_down = _finite(down) and o_cur <= down + 1e-9
        age = index - signal_i
        high = maps["high"].get((day, code))
        if not one_word_down and age >= 2:
            ratio, fill, reason = _baseline_exit(
                float(o_cur), high, maps["low"].get((day, code)),
                float(buy_price), peak, age, n,
            )
            if ratio > 0:
                amount = shares * float(fill)
                net = amount - sell_fee(amount, code, slip)
                return dict(
                    ret=float(net / outflow - 1.0), reason=reason,
                    buy_date=str(pd.Timestamp(buy_day).date()),
                    exit_date=str(pd.Timestamp(day).date()),
                )
        if _finite(high) and high > 0 and age >= 2:
            peak = max(peak, float(high))
    amount = shares * last_price
    net = amount - sell_fee(amount, code, slip)
    return dict(
        ret=float(net / outflow - 1.0), reason="EOS",
        buy_date=str(pd.Timestamp(buy_day).date()),
        exit_date=str(pd.Timestamp(dates[-1]).date()),
    )


def run_segment(dates, per_day, maps, close_map, *, top, n, slip, threshold, cfg):
    """整手组合引擎：T 日收盘选股、T+1 开盘买，持仓按收盘价计 NAV。"""
    if not dates:
        return [], [], [], dict(entry_audits=[], activations=[], gated_days=0)
    open_map, high_map = maps["open"], maps["high"]
    low_map, down_map = maps["low"], maps["down"]
    mode = cfg.get("mode", "baseline")
    gate_x = cfg.get("x")
    gate_k = int(cfg.get("k") or 0)
    gating_enabled = (mode == "gate" and gate_k > 0
                      and gate_x is not None and gate_x < 1.0)
    split_enabled = (mode == "partial" and cfg.get("x") is not None
                     and cfg.get("x") < 1.0)
    rem_mode = cfg.get("rem", "T")

    cash = INITIAL
    hold = {}
    pending = []
    closed = []
    split_events, skipped, activations, be_gaps = [], [], [], []
    entry_audits = []
    nav_rows = []
    peak_nav = INITIAL
    gate_left = 0
    gated_days = 0
    last_i = len(dates) - 1

    for index, day in enumerate(dates):
        day_str = str(pd.Timestamp(day).date())

        for order in pending:
            code = order["code"]
            price = open_map.get((day, code))
            audit = dict(
                signal_date=order["signal_date"], date=day_str, code=code,
                budget=0.0, attempted=True,
            )
            if code in hold:
                audit["result"] = "ALREADY_HELD"
            elif top - len(hold) <= 0:
                audit["result"] = "NO_SLOT"
            elif not (_finite(price) and price > 0):
                audit["result"] = "NO_OPEN"
            else:
                slots = top - len(hold)
                budget = max(0.0, cash) * DEPLOY / slots
                audit["budget"] = float(budget)
                shares = _max_lot_shares(budget, price, slip)
                if shares <= 0:
                    audit.update(result="BELOW_BOARD_LOT", price=float(price),
                                 min_lot_cost=float(100 * price + buy_fee(100 * price, code, slip)))
                else:
                    gross = shares * price
                    fee = buy_fee(gross, code, slip)
                    outflow = gross + fee
                    if outflow > cash + 1e-9:
                        audit.update(result="INSUFFICIENT_CASH", outflow=float(outflow),
                                     cash=float(cash))
                    else:
                        cash -= outflow
                        hold[code] = dict(
                            code=code, shares=shares, cost=float(price),
                            basis=float(outflow), buy_outflow=float(outflow),
                            buy_gross=float(gross), buy_fee=float(fee),
                            signal_date=order["signal_date"], buy_date=day_str,
                            signal_i=order["signal_i"], peak=float(price),
                            last_price=float(price), missing_days=0, split=None,
                            be_line=None, max_high_after_split=None,
                            be_gaps=[], sells=[],
                        )
                        audit.update(result="FILLED", shares=shares,
                                     price=float(price), outflow=float(outflow))
            entry_audits.append(audit)
        pending = []

        for code in list(hold):
            position = hold[code]
            o_cur = open_map.get((day, code))
            high = high_map.get((day, code))
            low = low_map.get((day, code))
            close = close_map.get((day, code))
            down = down_map.get((day, code))

            if _finite(close) and close > 0:
                position["last_price"] = float(close)
            elif _finite(o_cur) and o_cur > 0:
                position["last_price"] = float(o_cur)

            if not (_finite(o_cur) and o_cur > 0):
                position["missing_days"] += 1
                if position["missing_days"] >= DELIST_DAYS:
                    net = _force_close(position, day, close_map, slip, "DELIST")
                    cash += float(net or 0.0)
                    closed.append(_finish_position(position, "DELIST"))
                    del hold[code]
                continue
            position["missing_days"] = 0
            o_cur, high, low, close = (
                float(o_cur),
                float(high) if _finite(high) else None,
                float(low) if _finite(low) else None,
                float(close) if _finite(close) and close > 0 else None,
            )
            if close is None:
                close = o_cur
                position["last_price"] = o_cur
            one_word_down = _finite(down) and o_cur <= float(down) + 1e-9
            age = index - position["signal_i"]
            if one_word_down or age < 2:
                continue

            def sell_all(fill, reason):
                net = _sell(position, position["shares"], fill, slip, day_str, reason)
                nonlocal cash
                cash += float(net or 0.0)
                closed.append(_finish_position(position, reason))
                del hold[code]

            if age >= n + 1:
                sell_all(o_cur, "MATURE")
                continue

            if position.get("split") is None:
                stop_line = position["cost"] * (1 + STOP)
                if o_cur <= stop_line:
                    sell_all(o_cur, "STOP")
                    continue
                if low is not None and low <= stop_line:
                    sell_all(stop_line, "STOP")
                    continue
                if (split_enabled and high is not None
                        and high >= position["cost"] * (1 + float(cfg["x"]))):
                    sell_shares = int(position["shares"] * 0.5 / 100) * 100
                    if sell_shares > 0 and close is not None:
                        net = _sell(
                            position, sell_shares, close, slip, day_str, "PARTIAL_TP",
                        )
                        cash += float(net or 0.0)
                        line = None
                        if rem_mode == "B":
                            line = breakeven_price(position["shares"], position["basis"], slip)
                            if position.get("be_line") is not None:
                                line = max(position["be_line"], line)
                            position["be_line"] = line
                        split = dict(
                            date=day_str, x=float(cfg["x"]), shares_sold=sell_shares,
                            shares_left=position["shares"], sale_price=close,
                            fee=float(position["sells"][-1]["fee"]),
                            breakeven_line=line, max_high_after_split=None,
                        )
                        position["split"] = split
                        split_events.append(split)
                        continue
                ratio, fill, reason = _baseline_exit(
                    o_cur, high, low, position["cost"], position["peak"], age, n,
                )
                if ratio > 0:
                    sell_all(fill, reason)
                    continue
            else:
                if rem_mode == "B":
                    line = position.get("be_line")
                    if line is None:
                        line = breakeven_price(position["shares"], position["basis"], slip)
                        position["be_line"] = line
                    ratio, fill, reason, gap = _post_split_breakeven_exit(
                        o_cur, high, low, position["cost"], position["peak"], line, age, n,
                    )
                    if ratio > 0:
                        if gap:
                            event = dict(
                                signal_date=position["signal_date"], code=code,
                                buy_date=position["buy_date"], date=day_str,
                                open=o_cur, line=float(line),
                                shortfall=float(o_cur / line - 1.0),
                                loss=float((line - o_cur) * position["shares"]),
                                shares=position["shares"],
                            )
                            position["be_gaps"].append(event)
                            be_gaps.append(event)
                        sell_all(fill, reason)
                        continue
                else:
                    ratio, fill, reason = _post_split_exit(
                        o_cur, high, low, position["cost"], position["peak"],
                        rem_mode, age, n,
                    )
                    if ratio > 0:
                        sell_all(fill, reason)
                        continue

        if index == last_i:
            for code, position in list(hold.items()):
                net = _force_close(position, day, close_map, slip, "EOS")
                cash += float(net or 0.0)
                closed.append(_finish_position(position, "EOS"))
                del hold[code]

        for position in hold.values():
            age = index - position["signal_i"]
            high = high_map.get((day, position["code"]))
            split = position.get("split")
            if split and split["date"] < day_str and _finite(high) and high > 0:
                previous = position.get("max_high_after_split")
                position["max_high_after_split"] = (
                    float(high) if previous is None else max(previous, float(high))
                )
                split["max_high_after_split"] = position["max_high_after_split"]
            if age >= 2 and _finite(high) and high > 0:
                position["peak"] = max(position["peak"], float(high))

        nav = cash + sum(
            position["shares"] * position.get("last_price", position["cost"])
            for position in hold.values()
        )
        nav_rows.append((day, float(nav)))

        gated_today = gating_enabled and gate_left > 0
        if gated_today:
            gated_days += 1
            gate_left -= 1
            if gate_left == 0:
                peak_nav = nav
        else:
            peak_nav = max(peak_nav, nav)
            if (gating_enabled
                    and nav <= peak_nav * (1.0 - float(gate_x)) + 1e-12):
                activations.append(dict(
                    date=day_str, nav=float(nav), peak=float(peak_nav),
                    threshold=float(gate_x), cooldown=gate_k,
                    remaining_points=max(0, last_i - index),
                ))
                gate_left = gate_k

        if index == last_i:
            break

        gated_for_selection = gating_enabled and gate_left > 0
        slots = top - len(hold)
        if slots > 0:
            codes = _candidate_codes(per_day[day], hold, threshold, slots)
            budget = max(0.0, cash) * DEPLOY / slots
            if gated_for_selection:
                for code in codes:
                    score = _row_value(per_day[day], code, "total_new", 0.0)
                    skipped.append(dict(
                        signal_date=day_str, signal_i=index, code=code,
                        total_new=float(score), budget=float(budget),
                    ))
            elif budget > 0:
                pending = [
                    dict(code=code, signal_date=day_str, signal_i=index)
                    for code in codes
                ]

    for candidate in skipped:
        outcome = _single_entry_return(
            dates, maps, close_map, candidate["signal_i"], candidate["code"],
            candidate["budget"], n, slip,
        )
        candidate["counterfactual"] = outcome

    extra = dict(
        activations=activations,
        gated_days=gated_days,
        skipped_candidates=skipped,
        split_events=split_events,
        be_gaps=be_gaps,
        entry_audits=entry_audits,
    )
    return closed, nav_rows, split_events, extra


def seg_stats_from_nav(nav_pairs):
    if not nav_pairs:
        return dict(
            days=0, total_return=0.0, max_drawdown=0.0, final_nav=INITIAL,
            nav_start=INITIAL,
        )
    values = [row[1] for row in nav_pairs]
    running = INITIAL
    min_drawdown = 0.0
    for value in values:
        running = max(running, float(value))
        min_drawdown = min(min_drawdown, float(value) / running - 1.0)
    return dict(
        days=len(values), final_nav=float(values[-1]),
        total_return=float(values[-1] / INITIAL - 1.0),
        max_drawdown=float(min_drawdown),
    )


def legacy_anchor(out_dir):
    """用旧脚本及冻结 cache 原样复现 g2 五段锚点。"""
    import tp_trail_grid_20261215 as legacy

    _, dates, per_day, _, maps = load_cache("g2", anchor=True)
    os.environ["BT_DEPLOY_PCT"] = str(DEPLOY)
    rows, ok = [], True
    for name, start, end, kind in SEGMENTS:
        if kind != "test":
            continue
        dseg = segment_dates(dates, start, end)
        trades, daily, _ = legacy.simulate(
            dseg, per_day, maps, top=2, n=15, slip=0.001, threshold=60.0,
            cfg=dict(legacy.ARM_BY_ID["B0"], trigger="open"),
        )
        stats = legacy.seg_stats(daily, start, end)
        expected = ANCHOR[name]
        diff = abs(stats["total_return"] - expected["total_return"])
        passed = diff <= 1e-9 and len(trades) == expected["trades"]
        ok = ok and passed
        rows.append(dict(
            seg=name, got_ret=stats["total_return"],
            exp_ret=expected["total_return"], ret_diff=diff,
            got_trades=len(trades), exp_trades=expected["trades"],
            pass_=passed,
        ))
    write_json(os.path.join(out_dir, "anchor_g2.json"), rows)
    gc.collect()
    return ok, rows


def legacy_b0_trades(dates, per_day, maps, *, top, n, threshold, slip=0.001):
    import tp_trail_grid_20261215 as legacy

    out = {}
    for name, start, end, _ in SEGMENTS:
        dseg = segment_dates(dates, start, end)
        trades, daily, _ = legacy.simulate(
            dseg, per_day, maps, top=top, n=n, slip=slip, threshold=threshold,
            cfg=legacy.ARM_BY_ID["B0"],
        )
        out[name] = dict(
            trades=trades, stats=legacy.seg_stats(daily, start, end),
            dates=[str(pd.Timestamp(day).date()) for day in dseg],
        )
    return out


def _summarize_split_events(events):
    gains = [
        event["followup_max_gain"] for event in events
        if event.get("followup_max_gain") is not None
    ]
    above = [gain > 0.05 for gain in gains]
    return dict(
        split_count=len(events),
        followup_n=len(gains),
        followup_mean_gain=float(np.mean(gains)) if gains else None,
        above_5pct_n=sum(above),
        above_5pct_ratio=(float(sum(above) / len(gains)) if gains else None),
        events=events,
    )


def compare_trade_results(base, other, label, tol=1e-9):
    base_map, other_map = _trade_map(base), _trade_map(other)
    only_base = sorted(set(base_map) - set(other_map))
    only_other = sorted(set(other_map) - set(base_map))
    common = sorted(set(base_map) & set(other_map))
    mismatches = []
    max_ret_diff = 0.0
    for key in common:
        left, right = base_map[key], other_map[key]
        ret_diff = abs(float(left["ret"]) - float(right["ret"]))
        max_ret_diff = max(max_ret_diff, ret_diff)
        fields_equal = bool(
            left["buy_date"] == right["buy_date"]
            and left["exit_date"] == right["exit_date"]
            and left.get("reasons") == right.get("reasons")
            and int(left["sell_count"]) == int(right["sell_count"])
        )
        if ret_diff > tol or not fields_equal:
            mismatches.append(dict(
                key=list(key), ret_diff=ret_diff,
                base=dict(
                    buy_date=left["buy_date"], exit_date=left["exit_date"],
                    reasons=left.get("reasons"), sell_count=left["sell_count"],
                ),
                other=dict(
                    buy_date=right["buy_date"], exit_date=right["exit_date"],
                    reasons=right.get("reasons"), sell_count=right["sell_count"],
                ),
            ))
    return dict(
        label=label, passes=bool(
            not only_base and not only_other and not mismatches
        ),
        common_n=len(common), only_base_n=len(only_base),
        only_other_n=len(only_other), mismatch_n=len(mismatches),
        max_abs_ret_diff=float(max_ret_diff),
        only_base=[list(key) for key in only_base],
        only_other=[list(key) for key in only_other],
        mismatches=mismatches,
    )


def _slim_result(result):
    return dict(
        pool=result["pool"], slip=result["slip"], cfg=result["cfg"],
        segments=result["segments"], trades={},
    )


def _validate_nav_identity(result):
    violations = []
    for name, _, _, _ in SEGMENTS:
        seg = result["segments"][name]
        pnl = float(sum(
            trade["proceeds"] - trade["buy_outflow"]
            for trade in result["trades"][name]
        ))
        expected = float(INITIAL + pnl)
        diff = abs(float(seg["final_nav"]) - expected)
        if diff > 1e-9:
            violations.append(dict(
                segment=name, final_nav=seg["final_nav"],
                reconstructed_nav=expected, diff=diff,
            ))
    return dict(
        passes=not violations,
        max_abs_diff=(float(max((row["diff"] for row in violations), default=0.0))),
        violations=violations,
    )


def _validate_partial_sales(arms, arm_specs, slip_by_arm):
    violations = []
    checked_trades = 0
    split_trades = 0
    max_breakeven_shortfall = 0.0
    for arm, result in arms.items():
        if arm == "B0" or arm not in arm_specs:
            continue
        cfg = result.get("cfg", {})
        if cfg.get("mode") != "partial":
            continue
        slip = float(slip_by_arm[arm])
        for name, _, _, _ in SEGMENTS:
            for trade in result["trades"][name]:
                checked_trades += 1
                sells = trade.get("sells", [])
                if trade["sell_count"] != trade["split_count"] + 1:
                    violations.append(dict(
                        arm=arm, segment=name, signal_date=trade["signal_date"],
                        code=trade["code"], issue="sell_count != split_count + 1",
                        sell_count=trade["sell_count"],
                        split_count=trade["split_count"],
                    ))
                fee_sum = float(sum(sale["fee"] for sale in sells))
                if abs(fee_sum - float(trade["sell_fees"])) > 1e-9:
                    violations.append(dict(
                        arm=arm, segment=name, signal_date=trade["signal_date"],
                        code=trade["code"], issue="sale fee sum mismatch",
                        fee_sum=fee_sum, reported=trade["sell_fees"],
                    ))
                split = trade.get("split")
                if not split:
                    continue
                split_trades += 1
                if trade["split_count"] != 1 or not sells or sells[0]["reason"] != "PARTIAL_TP":
                    violations.append(dict(
                        arm=arm, segment=name, signal_date=trade["signal_date"],
                        code=trade["code"], issue="split event/reason mismatch",
                    ))
                    continue
                original_shares = int(sum(sale["shares"] for sale in sells))
                remaining = original_shares - int(split["shares_sold"])
                if (int(split["shares_sold"]) % 100 != 0
                        or remaining % 100 != 0
                        or int(split["shares_left"]) != remaining
                        or int(sells[0]["shares"]) != int(split["shares_sold"])):
                    violations.append(dict(
                        arm=arm, segment=name, signal_date=trade["signal_date"],
                        code=trade["code"], issue="board-lot split arithmetic",
                        original_shares=original_shares,
                        shares_sold=split["shares_sold"],
                        shares_left=split["shares_left"],
                    ))
                if abs(float(split["fee"]) - float(sells[0]["fee"])) > 1e-9:
                    violations.append(dict(
                        arm=arm, segment=name, signal_date=trade["signal_date"],
                        code=trade["code"], issue="partial fee not first sale fee",
                    ))
                if cfg.get("rem") == "B" and remaining > 0:
                    line = split.get("breakeven_line")
                    if not _finite(line) or line <= 0:
                        violations.append(dict(
                            arm=arm, segment=name, signal_date=trade["signal_date"],
                            code=trade["code"], issue="missing breakeven line",
                        ))
                    else:
                        basis_remaining = (
                            float(trade["buy_outflow"]) * remaining / original_shares
                        )
                        gross = remaining * float(line)
                        net = gross - sell_fee(gross, trade["code"], slip)
                        shortfall = float(basis_remaining - net)
                        max_breakeven_shortfall = max(
                            max_breakeven_shortfall, shortfall
                        )
                        if shortfall > 1e-7:
                            violations.append(dict(
                                arm=arm, segment=name,
                                signal_date=trade["signal_date"],
                                code=trade["code"],
                                issue="breakeven line below fee-inclusive basis",
                                shortfall=shortfall, line=line,
                                basis_remaining=basis_remaining, net=net,
                            ))
    return dict(
        passes=not violations, checked_trades=checked_trades,
        split_trades=split_trades,
        max_breakeven_shortfall=float(max_breakeven_shortfall),
        violations=violations,
    )


def _validate_cost_monotonic(arms, arm_names):
    """在同一成交金额上重算两种滑点费用，避免把路径变化误判为费用错误。"""
    violations = []
    checked = []
    checked_buys = 0
    checked_sells = 0
    max_diff_error = 0.0
    for arm in arm_names:
        main = arms[arm]
        costly = arms.get(arm + "_slip002")
        if costly is None:
            violations.append(dict(arm=arm, issue="missing slip002 result"))
            continue
        if abs(float(main.get("slip", -1)) - 0.001) > 1e-12:
            violations.append(dict(
                arm=arm, issue="main slip mismatch", slip=main.get("slip"),
            ))
        if abs(float(costly.get("slip", -1)) - 0.002) > 1e-12:
            violations.append(dict(
                arm=arm, issue="slip002 result slip mismatch",
                slip=costly.get("slip"),
            ))
        checked.append(arm)
        for name, _, _, _ in SEGMENTS:
            for trade in main["trades"][name]:
                code = trade["code"]
                gross = float(trade["buy_gross"])
                fee1 = buy_fee(gross, code, 0.001)
                fee2 = buy_fee(gross, code, 0.002)
                err = abs((fee2 - fee1) - gross * 0.001)
                max_diff_error = max(max_diff_error, err)
                checked_buys += 1
                if (abs(float(trade["buy_fee"]) - fee1) > 1e-7
                        or fee2 + 1e-9 < fee1 or err > 1e-7):
                    violations.append(dict(
                        arm=arm, segment=name, side="BUY", code=code,
                        signal_date=trade["signal_date"], gross=gross,
                        fee001=fee1, fee002=fee2,
                        reported=trade["buy_fee"], diff_error=err,
                    ))
                for sale in trade["sells"]:
                    gross = float(sale["gross"])
                    fee1 = sell_fee(gross, code, 0.001)
                    fee2 = sell_fee(gross, code, 0.002)
                    err = abs((fee2 - fee1) - gross * 0.001)
                    max_diff_error = max(max_diff_error, err)
                    checked_sells += 1
                    if (abs(float(sale["fee"]) - fee1) > 1e-7
                            or fee2 + 1e-9 < fee1 or err > 1e-7):
                        violations.append(dict(
                            arm=arm, segment=name, side="SELL", code=code,
                            signal_date=trade["signal_date"],
                            date=sale["date"], reason=sale["reason"],
                            gross=gross, fee001=fee1, fee002=fee2,
                            reported=sale["fee"], diff_error=err,
                        ))
    return dict(
        passes=not violations,
        basis="same_path_recomputed_fees",
        checked_arms=checked,
        checked_buys=checked_buys,
        checked_sells=checked_sells,
        max_diff_error=float(max_diff_error),
        violations=violations,
    )


def run_pool_grid(out_dir, pool_key, mechanism, arm_specs):
    """先锚点/桥接门禁，再串行跑一个池的全部判定臂与验收臂。"""
    cfg_pool = POOLS[pool_key]
    harness, dates, per_day, market_daily, maps = load_cache(pool_key)
    close_map = load_close_map(dates, per_day)
    print("[%s] 缓存和收盘估值已载入，先跑新引擎 B0" % pool_key, flush=True)
    base_cfg = dict(mode="baseline")
    base = run_pool_new(
        pool_key, dates, per_day, maps, close_map,
        slip=0.001, cfg=base_cfg,
    )
    print("[%s] 跑旧引擎 B0 桥接" % pool_key, flush=True)
    old = legacy_b0_trades(
        dates, per_day, maps, top=cfg_pool["top"], n=cfg_pool["n"],
        threshold=cfg_pool["thr"], slip=0.001,
    )
    bridge = build_bridge(out_dir, pool_key, old, base, per_day=per_day)
    if not bridge["passes"]:
        raise RuntimeError(
            "B0 桥接门禁未通过：%s（unexplained old=%d new=%d exits=%d）"
            % (pool_key, bridge["unexplained_old_n"],
               bridge["unexplained_new_n"], bridge["common_exit_mismatch_n"])
        )

    arms = {"B0": base}
    arms["B0_slip002"] = _slim_result(run_pool_new(
        pool_key, dates, per_day, maps, close_map,
        slip=0.002, cfg=base_cfg,
    ))
    validation = dict(
        bridge=dict(
            passes=bridge["passes"],
            counts_equal=bridge["counts_equal"],
            only_old_n=bridge["only_old_n"],
            only_new_n=bridge["only_new_n"],
            common_n=bridge["common_n"],
        ),
        degenerate=[],
        nav_identity=_validate_nav_identity(base),
    )
    arm_order = ["B0"]
    slip_by_arm = {"B0": 0.001}
    for arm, spec in arm_specs:
        cfg = spec["cfg"]
        label = "validation_only" if spec.get("validation_only") else arm
        print("[%s] 跑 %s" % (pool_key, label), flush=True)
        result = run_pool_new(
            pool_key, dates, per_day, maps, close_map, slip=0.001, cfg=cfg,
        )
        if spec.get("validation_only"):
            validation["degenerate"].append(
                compare_trade_results(base, result, arm)
            )
            if mechanism == "B":
                validation["degenerate_size"] = 0
            continue
        arms[arm] = result
        arm_order.append(arm)
        slip_by_arm[arm] = 0.001
        arms[arm + "_slip002"] = _slim_result(run_pool_new(
            pool_key, dates, per_day, maps, close_map, slip=0.002, cfg=cfg,
        ))
        slip_by_arm[arm + "_slip002"] = 0.002

    validation["cost_monotonic"] = _validate_cost_monotonic(arms, arm_order)
    validation["gate_bounds"] = dict(
        passes=all(
            arms[arm]["segments"][name]["activations"]
            <= arms[arm]["segments"][name]["days"]
            for arm in arm_order
            for name, _, _, _ in SEGMENTS
        )
    )
    if mechanism == "B":
        validation["partial_sales"] = _validate_partial_sales(
            arms,
            {arm: spec for arm, spec in arm_specs},
            {arm: arms[arm]["slip"] for arm in arm_order},
        )
        for x in ("P3", "P5", "P8"):
            validation.setdefault("remainder_equivalence", []).append(
                compare_trade_results(
                    arms[x + "N"], arms[x + "T"], x + "N_vs_" + x + "T",
                )
            )
    validation["passes"] = bool(
        validation["bridge"]["passes"]
        and validation["nav_identity"]["passes"]
        and validation["cost_monotonic"]["passes"]
        and validation["gate_bounds"]["passes"]
        and all(item["passes"] for item in validation["degenerate"])
        and (mechanism != "B" or validation["partial_sales"]["passes"])
        and (
            mechanism != "B"
            or all(item["passes"] for item in validation["remainder_equivalence"])
        )
    )
    specs = dict(arm_specs)
    specs["B0"] = dict(
        family="BASE", primary=False, descriptive=False, cfg=base_cfg,
    )
    grid = dict(
        generated=datetime.now().isoformat(timespec="seconds"),
        mechanism=mechanism, pool=pool_key,
        arm_order=arm_order, arm_specs=specs, arms=arms,
        bridge=bridge, validation=validation,
        pool_inputs=dict(
            threshold=cfg_pool["thr"], top=cfg_pool["top"], n=cfg_pool["n"],
            dates=[str(pd.Timestamp(day).date()) for day in dates],
        ),
    )
    write_json(os.path.join(out_dir, "grid_%s.json" % pool_key), grid)
    del old, close_map, maps, per_day, market_daily, harness, dates, arms, grid
    gc.collect()
    return validation["passes"]


def run_pool_new(pool_key, dates, per_day, maps, close_map, *, slip, cfg):
    cfg_pool = POOLS[pool_key]
    segments, trades = {}, {}
    for name, start, end, _ in SEGMENTS:
        dseg = segment_dates(dates, start, end)
        closed, nav_pairs, split_events, extra = run_segment(
            dseg, per_day, maps, close_map, top=cfg_pool["top"],
            n=cfg_pool["n"], slip=slip, threshold=cfg_pool["thr"], cfg=cfg,
        )
        stats = seg_stats_from_nav(nav_pairs)
        skipped = extra.get("skipped_candidates", [])
        opportunity = [
            row["counterfactual"]["ret"] for row in skipped
            if row.get("counterfactual") and row["counterfactual"].get("ret") is not None
        ]
        stats.update(
            dates=[str(pd.Timestamp(day).date()) for day in dseg],
            trades=len(closed),
            total_sell_fees=float(sum(trade["sell_fees"] for trade in closed)),
            activations=len(extra.get("activations", [])),
            gated_days=int(extra.get("gated_days", 0)),
            gated_day_ratio=(float(extra.get("gated_days", 0) / len(dseg))
                             if dseg else 0.0),
            activation_events=extra.get("activations", []),
            skipped_candidates=len(skipped),
            skipped_fillable=len(opportunity),
            skipped_mean_ret=(float(np.mean(opportunity)) if opportunity else None),
            skipped_median_ret=(float(np.median(opportunity)) if opportunity else None),
            skipped_details=skipped,
            split_summary=_summarize_split_events(split_events),
            be_gaps=extra.get("be_gaps", []),
            be_gap_count=len(extra.get("be_gaps", [])),
            be_gap_loss=float(sum(row["loss"] for row in extra.get("be_gaps", []))),
            entry_audits=extra.get("entry_audits", []),
        )
        segments[name] = stats
        trades[name] = closed
    return dict(
        pool=pool_key, slip=float(slip), cfg=dict(cfg),
        segments=segments, trades=trades,
    )


def _trade_map(result):
    out = {}
    for name, _, _, _ in SEGMENTS:
        for trade in result["trades"][name]:
            out[(name, trade["signal_date"], trade["code"])] = trade
    return out


def pair_common(base, arm):
    base_map, arm_map = _trade_map(base), _trade_map(arm)
    keys = sorted(set(base_map) & set(arm_map))
    diffs = [arm_map[key]["ret"] - base_map[key]["ret"] for key in keys]
    return keys, diffs


def block_bootstrap_ci(values, n_boot=2000, block=10, seed=7):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if len(values) < 5:
        return [float("nan"), float("nan")]
    rng = np.random.default_rng(seed)
    means = []
    width = min(block, len(values))
    for _ in range(n_boot):
        starts = rng.integers(0, max(1, len(values) - width + 1),
                              size=int(math.ceil(len(values) / width)))
        indices = np.concatenate([
            np.arange(start, min(start + width, len(values))) for start in starts
        ])[:len(values)]
        means.append(float(values[indices].mean()))
    return [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]


def t_stat(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if len(values) < 3 or values.std(ddof=1) == 0:
        return float("nan")
    return float(values.mean() / (values.std(ddof=1) / math.sqrt(len(values))))


def paired_p_value(values):
    from scipy import stats as scipy_stats

    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    value = t_stat(values)
    if not np.isfinite(value):
        return float("nan")
    return float(2.0 * scipy_stats.t.sf(abs(value), len(values) - 1))


def holm_adjust(pvalues, alpha=0.05):
    names = list(pvalues)
    family_size = len(names)
    ordered = sorted(names, key=lambda name: (
        pvalues[name] if np.isfinite(pvalues[name]) else 1.0, name
    ))
    accepted = {name: False for name in names}
    thresholds = {}
    rejecting = True
    for rank, name in enumerate(ordered):
        threshold = alpha / (family_size - rank)
        thresholds[name] = threshold
        pvalue = pvalues[name]
        if rejecting and np.isfinite(pvalue) and pvalue <= threshold:
            accepted[name] = True
        else:
            rejecting = False
    return accepted, thresholds


def _pool_inputs(pool_key):
    cfg = POOLS[pool_key]
    panel = project_file("data", cfg["panel"])
    model = os.path.join(DATA_ROOT, "models", cfg["model"])
    meta = project_file("data", cfg["meta"])
    normal_cache = cache_path(pool_key)
    entry = dict(
        panel=cfg["panel"], panel_sha256=sha256(panel),
        panel_max_date=str(pd.read_parquet(panel, columns=["trade_date"])
                           ["trade_date"].max().date()),
        model=cfg["model"], model_sha256=sha256(model),
        meta=cfg["meta"], meta_sha256=sha256(meta),
        threshold=cfg["thr"], top=cfg["top"], n=cfg["n"],
        cache=os.path.relpath(normal_cache, DATA_ROOT).replace("\\", "/"),
        cache_sha256=sha256(normal_cache),
    )
    if pool_key == "g2":
        anchor_cache = cache_path("g2", anchor=True)
        entry.update(
            anchor_cache=os.path.relpath(anchor_cache, DATA_ROOT).replace("\\", "/"),
            anchor_cache_sha256=sha256(anchor_cache),
        )
    if cfg["model2"]:
        entry.update(
            model2=cfg["model2"],
            model2_sha256=sha256(os.path.join(DATA_ROOT, "models", cfg["model2"])),
            meta2=cfg["meta2"],
            meta2_sha256=sha256(project_file("data", cfg["meta2"])),
            ens_w=cfg["ens_w"],
        )
    return entry


def _display_path(path):
    return os.path.relpath(path, ROOT).replace("\\", "/")


def write_freeze(out_dir, mechanism, title, script_path, prereg_name):
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "freeze.json")
    old = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as handle:
            old = json.load(handle)
    prereg = os.path.join(PROJ, "specs", prereg_name)
    actual_prereg_sha = sha256(prereg)
    frozen = old.get("frozen_prereg", {})
    if frozen.get("sha256") and frozen["sha256"] != actual_prereg_sha:
        raise RuntimeError("预注册 SHA256 与已冻结值不一致：%s" % prereg)
    harness = project_file("scan_rotate_cost_real.py")
    legacy = os.path.join(HERE, "tp_trail_grid_20261215.py")
    inputs = old.get("pools") or {
        key: _pool_inputs(key) for key in POOLS
    }
    data = dict(old)
    data.update(dict(
        item="57", mechanism=mechanism, title=title,
        generated=data.get("generated") or datetime.now().isoformat(timespec="seconds"),
        frozen_at=data.get("frozen_at", "2026-12-15T00:00:00"),
        prereg=dict(
            path=_display_path(prereg), sha256=actual_prereg_sha,
        ),
        engine_split=dict(
            anchor_engine=(
                "tp_trail_grid_20261215.py legacy monetary/open valuation; "
                "anchor uses trigger=open/top2"
            ),
            mechanism_engine=(
                "lockprofit_common.py board lots/close NAV/actual fees; "
                "T-1 high closing reservation and B0 ORDER=CURRENT"
            ),
            comparable=False,
            reason="冻结锚点要求旧实现 1e-9；机制口径要求整手与收盘 NAV，不可跨引擎相减",
        ),
        hashes=dict(
            script=dict(path=_display_path(script_path), sha256=sha256(script_path)),
            common_script=dict(path=_display_path(__file__), sha256=sha256(__file__)),
            anchor_script=dict(path=_display_path(legacy), sha256=sha256(legacy)),
            anchor_harness=dict(path=_display_path(harness), sha256=sha256(harness)),
            mechanism_harness=dict(
                path=_display_path(harness), sha256=sha256(harness),
                note="机制引擎使用同一只读数据 harness 的费用/数据口径常量；不调用旧 simulate",
            ),
        ),
        git_head=subprocess.run(
            ["git", "-C", ROOT, "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False,
        ).stdout.strip(),
        pools=inputs,
        segments=SEGMENTS,
        costs=dict(
            commission=COMM_RATE, commission_min=COMM_MIN,
            stamp_sell=STAMP_RATE, transfer=TRANS_RATE,
            deploy=DEPLOY, initial=INITIAL, slip_primary=0.001,
            slip_robust=0.002, board_lot=100,
        ),
        caliber_notes=[
            "旧锚点门禁只证明旧实现/输入未变，不用于机制判定。",
            "新引擎 B0：cash+shares*close NAV，整手，实际费用；peak=cost，age>=2 的 high 仅在收盘后并入供下一交易日使用。",
            "B0 出场优先级：MATURE 开盘；STOP；TP；TRAIL。",
            "机制臂 d_seg/dd_seg/d_i 一律相对同引擎 B0。",
            "test 5 段已被历史研究使用，非干净 OOS；PASS 只进入纸面前向。",
        ],
    ))
    write_json(path, data)
    return data


def _old_trade_key(trade, segment_day_strings):
    signal_i = int(trade["buy_i"])
    signal_date = segment_day_strings[signal_i] if signal_i < len(segment_day_strings) else None
    buy_date = (segment_day_strings[signal_i + 1]
                if signal_i + 1 < len(segment_day_strings) else None)
    exit_i = int(trade.get("exit_i", len(segment_day_strings)))
    exit_date = (segment_day_strings[exit_i]
                 if 0 <= exit_i < len(segment_day_strings)
                 else segment_day_strings[-1])
    return (signal_date, str(trade["code"])), dict(
        signal_date=signal_date, buy_date=buy_date, exit_date=exit_date,
        ret=float(trade["ret"]), reason=trade.get("reason"),
    )


def _distribution(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if len(values) == 0:
        return dict(n=0, mean=None, median=None, p10=None, p90=None, min=None, max=None)
    return dict(
        n=int(len(values)), mean=float(values.mean()), median=float(np.median(values)),
        p10=float(np.percentile(values, 10)), p90=float(np.percentile(values, 90)),
        min=float(values.min()), max=float(values.max()),
    )


BRIDGE_OLD_CLASSES = {
    "OLD_SIGNAL_AT_SEGMENT_END_NO_T1",
    "NEW_ALREADY_HELD_CODE_AT_SIGNAL",
    "NEW_ENTRY_REJECTED",
    "NEW_SLOT_FULL_AT_SIGNAL",
    "NEW_FEWER_SLOTS_DUE_CAPITAL_PATH",
    "NEW_SELECTED_OTHER_CODE_SAME_SIGNAL",
}
BRIDGE_NEW_CLASSES = {
    "OLD_ALREADY_HELD_CODE_AT_SIGNAL",
    "OLD_SLOT_FULL_AT_SIGNAL",
    "OLD_FEWER_SLOTS_DUE_CAPITAL_PATH",
    "OLD_SELECTED_OTHER_CODE_SAME_SIGNAL",
    "OLD_SUSPEND_EMPTY_STRING_FILTER_BUG",
}


def _held_codes_at_signals(trade_map, signal_dates=None):
    signals = (
        sorted(str(date) for date in set(signal_dates))
        if signal_dates is not None
        else sorted({key[0] for key in trade_map})
    )
    result = {}
    for signal_date in signals:
        held = set()
        for (_, code), row in trade_map.items():
            buy_date = row.get("buy_date")
            exit_date = row.get("exit_date")
            if (buy_date is not None and exit_date is not None
                    and buy_date <= signal_date < exit_date):
                held.add(code)
        result[signal_date] = held
    return result


def _codes_by_signal(trade_map):
    result = {}
    for signal_date, code in trade_map:
        result.setdefault(signal_date, []).append(code)
    for codes in result.values():
        codes.sort()
    return result


def _old_empty_string_suspend_rejection(per_day, signal_date, code):
    """旧 _executable 把空串 suspend_next 当停牌；返回逐项证据。"""
    if per_day is None:
        return dict(matches=False, value=None, reason="per_day_not_supplied")
    try:
        day = pd.Timestamp(signal_date)
        row = per_day.get(day)
        if row is None:
            return dict(matches=False, value=None, reason="signal_day_missing")
        matches = row[row.index.astype(str) == str(code)]
        if matches.empty:
            return dict(matches=False, value=None, reason="code_not_in_signal_row")
        value = matches.iloc[0].get("suspend_next")
        return dict(
            matches=isinstance(value, str) and value == "",
            value=repr(value), reason="empty_string_rejected_by_old_executable",
        )
    except Exception as exc:
        return dict(matches=False, value=None,
                    reason="inspect_error:%s" % str(exc)[:80])


def build_bridge(out_dir, pool_key, old, new, per_day=None):
    segments = {}
    total_only_old, total_only_new, total_common = 0, 0, 0
    total_unexplained_old, total_unexplained_new = 0, 0
    total_exit_mismatches = 0
    all_dates_equal = True
    for name, _, _, _ in SEGMENTS:
        days = old[name]["dates"]
        new_days = new["segments"][name].get("dates", [])
        dates_equal = list(days) == list(new_days)
        all_dates_equal = all_dates_equal and dates_equal
        old_map = {}
        for trade in old[name]["trades"]:
            key, value = _old_trade_key(trade, days)
            old_map[key] = value
        new_map = {
            (trade["signal_date"], str(trade["code"])): dict(
                signal_date=trade["signal_date"], buy_date=trade["buy_date"],
                exit_date=trade["exit_date"], ret=float(trade["ret"]),
                reason=trade.get("exit_reason"),
            )
            for trade in new["trades"][name]
        }
        signal_dates = sorted(
            {key[0] for key in old_map} | {key[0] for key in new_map}
        )
        old_held = _held_codes_at_signals(old_map, signal_dates)
        new_held = _held_codes_at_signals(new_map, signal_dates)
        old_signal_codes = _codes_by_signal(old_map)
        new_signal_codes = _codes_by_signal(new_map)
        only_old_keys = sorted(set(old_map) - set(new_map))
        only_new_keys = sorted(set(new_map) - set(old_map))
        common_keys = sorted(set(old_map) & set(new_map))
        total_only_old += len(only_old_keys)
        total_only_new += len(only_new_keys)
        total_common += len(common_keys)

        audits = {
            (row["signal_date"], str(row["code"])): row
            for row in new["segments"][name].get("entry_audits", [])
        }

        def old_detail(key):
            row = dict(old_map[key])
            signal_date, code = key
            new_held_codes = sorted(new_held.get(signal_date, set()))
            old_held_codes = sorted(old_held.get(signal_date, set()))
            new_held_n = len(new_held_codes)
            old_held_n = len(old_held_codes)
            audit = audits.get(key)
            same_signal_new = new_signal_codes.get(signal_date, [])
            if row["buy_date"] is None:
                classification = "OLD_SIGNAL_AT_SEGMENT_END_NO_T1"
            elif code in new_held_codes:
                classification = "NEW_ALREADY_HELD_CODE_AT_SIGNAL"
            elif audit and audit.get("result") != "FILLED":
                classification = "NEW_ENTRY_REJECTED"
            elif new_held_n >= POOLS[pool_key]["top"]:
                classification = "NEW_SLOT_FULL_AT_SIGNAL"
            elif new_held_n > old_held_n:
                classification = "NEW_FEWER_SLOTS_DUE_CAPITAL_PATH"
            elif same_signal_new:
                classification = "NEW_SELECTED_OTHER_CODE_SAME_SIGNAL"
            else:
                classification = "UNCLASSIFIED"
            row.update(
                classification=classification,
                explained=classification in BRIDGE_OLD_CLASSES,
                evidence=dict(
                    old_held_n=old_held_n,
                    old_free_slots=max(POOLS[pool_key]["top"] - old_held_n, 0),
                    new_held_n=new_held_n,
                    new_free_slots=max(POOLS[pool_key]["top"] - new_held_n, 0),
                    old_held_codes=old_held_codes,
                    new_held_codes=new_held_codes,
                    new_audit=audit,
                    new_same_signal_codes=same_signal_new,
                ),
            )
            return row

        def new_detail(key):
            row = dict(new_map[key])
            signal_date, code = key
            new_held_codes = sorted(new_held.get(signal_date, set()))
            old_held_codes = sorted(old_held.get(signal_date, set()))
            new_held_n = len(new_held_codes)
            old_held_n = len(old_held_codes)
            same_signal_old = old_signal_codes.get(signal_date, [])
            suspend_evidence = None
            if code in old_held_codes:
                classification = "OLD_ALREADY_HELD_CODE_AT_SIGNAL"
            elif old_held_n >= POOLS[pool_key]["top"]:
                classification = "OLD_SLOT_FULL_AT_SIGNAL"
            elif old_held_n > new_held_n:
                classification = "OLD_FEWER_SLOTS_DUE_CAPITAL_PATH"
            elif same_signal_old:
                classification = "OLD_SELECTED_OTHER_CODE_SAME_SIGNAL"
            else:
                suspend_evidence = _old_empty_string_suspend_rejection(
                    per_day, signal_date, code
                )
                classification = (
                    "OLD_SUSPEND_EMPTY_STRING_FILTER_BUG"
                    if suspend_evidence["matches"] else "UNCLASSIFIED"
                )
            row.update(
                classification=classification,
                explained=classification in BRIDGE_NEW_CLASSES,
                evidence=dict(
                    old_held_n=old_held_n,
                    old_free_slots=max(POOLS[pool_key]["top"] - old_held_n, 0),
                    new_held_n=new_held_n,
                    new_free_slots=max(POOLS[pool_key]["top"] - new_held_n, 0),
                    old_held_codes=old_held_codes,
                    new_held_codes=new_held_codes,
                    old_same_signal_codes=same_signal_old,
                    new_entry_audit=audits.get(key),
                    old_suspend_rejection=suspend_evidence,
                ),
            )
            return row

        common_exit_mismatches = []
        for key in common_keys:
            old_row, new_row = old_map[key], new_map[key]
            if (old_row["exit_date"] != new_row["exit_date"]
                    or old_row["reason"] != new_row["reason"]):
                common_exit_mismatches.append(dict(
                    key=list(key), old=old_row, new=new_row,
                ))
        total_exit_mismatches += len(common_exit_mismatches)
        unexplained_old = [
            key for key in only_old_keys
            if not old_detail(key)["explained"]
        ]
        unexplained_new = [
            key for key in only_new_keys
            if not new_detail(key)["explained"]
        ]
        total_unexplained_old += len(unexplained_old)
        total_unexplained_new += len(unexplained_new)

        old_rets = [row["ret"] for row in old_map.values()]
        new_rets = [row["ret"] for row in new_map.values()]
        common_old_rets = [old_map[key]["ret"] for key in common_keys]
        common_new_rets = [new_map[key]["ret"] for key in common_keys]
        segments[name] = dict(
            old_ret=float(old[name]["stats"]["total_return"]),
            new_ret=float(new["segments"][name]["total_return"]),
            old_trades=len(old_map), new_trades=len(new_map),
            common_n=len(common_keys), only_old_n=len(only_old_keys),
            only_new_n=len(only_new_keys),
            old_return_distribution=_distribution(old_rets),
            new_return_distribution=_distribution(new_rets),
            common_old_distribution=_distribution(common_old_rets),
            common_new_distribution=_distribution(common_new_rets),
            only_old=[dict(key=list(key), **old_detail(key)) for key in only_old_keys],
            only_new=[dict(key=list(key), **new_detail(key)) for key in only_new_keys],
            dates_equal=dates_equal,
            old_dates=list(days), new_dates=list(new_days),
            common_exit_mismatches=common_exit_mismatches,
            nav_caliber=dict(old="cash+货币比例持仓/按 open 比例估值",
                             new="cash+股数×收盘价"),
            fee_caliber=dict(old="货币金额比例投资；费用按金额",
                             new="100 股整手；实际股数/费用；B 分批计两次卖费"),
            peak_caliber=dict(
                old="旧模拟当日 high 在决策前并入（CURRENT 口径）",
                new="peak=cost；age>=2 high 收盘后并入，仅下一交易日可用",
            ),
            order_caliber=dict(old="旧 B0 默认 CURRENT（本桥接同旧网格）",
                               new="冻结 ORDER=CURRENT：STOP→TP→TRAIL"),
            unexplained_old_n=len(unexplained_old),
            unexplained_new_n=len(unexplained_new),
            common_exit_mismatch_n=len(common_exit_mismatches),
            passes=bool(dates_equal and not unexplained_old and not unexplained_new
                        and not common_exit_mismatches),
        )
    counts_equal = total_only_old == 0 and total_only_new == 0
    passes = bool(all_dates_equal and total_unexplained_old == 0
                  and total_unexplained_new == 0
                  and total_exit_mismatches == 0)
    payload = dict(
        pool=pool_key, generated=datetime.now().isoformat(timespec="seconds"),
        comparison_basis="旧网格同池 B0 vs 新引擎同池 B0；另见 anchor_g2.json 的旧锚点 1e-9 门禁",
        common_n=total_common, only_old_n=total_only_old, only_new_n=total_only_new,
        counts_equal=counts_equal,
        unexplained_old_n=total_unexplained_old,
        unexplained_new_n=total_unexplained_new,
        common_exit_mismatch_n=total_exit_mismatches,
        all_dates_equal=all_dates_equal,
        all_differences_classified=bool(passes),
        passes=passes,
        segments=segments,
        note=(
            "两套口径并列展示且不可相减；机制判定只用同池新引擎 B0。"
            "整手、实际费用与 NAV 路径会造成笔数差异，逐项按槽位/拒单/持有状态分类；"
            "旧 _executable 把 suspend_next 空字符串误判为停牌，属已裁决的"
            "OLD_SUSPEND_EMPTY_STRING_FILTER_BUG；新引擎按空值=未停牌的正确语义运行。"
            "任一未分类项、共同入场出场日或交易日不对齐即 passes=false，阻止判定臂。"
        ),
    )
    path = os.path.join(out_dir, "bridge_old_vs_new.json")
    existing = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as handle:
            existing = json.load(handle)
    existing[pool_key] = payload
    write_json(path, existing)
    return payload


def run_walk_forward(pools, rows, base_results):
    """首段无历史选择时保持 B0；其后只使用已完成的 test 段挑主检验臂。"""
    primary = [row["arm"] for row in rows if row.get("primary")]
    ordered_primary = list(dict.fromkeys(primary))
    output = {}
    for pool in pools:
        by_arm = {row["arm"]: row for row in rows if row["pool"] == pool}
        base = base_results[pool]
        rolling = []
        for position, seg in enumerate(TEST_SEGS):
            if position == 0:
                chosen = "B0"
            else:
                prior = TEST_SEGS[:position]
                candidates = []
                for arm in ordered_primary:
                    row = by_arm[arm]
                    dd_improvement = float(np.mean([
                        base["segments"][name]["max_drawdown"]
                        - row["arm_result"]["segments"][name]["max_drawdown"]
                        for name in prior
                    ]))
                    ret_improvement = float(np.mean([
                        row["arm_result"]["segments"][name]["total_return"]
                        - base["segments"][name]["total_return"]
                        for name in prior
                    ]))
                    candidates.append((-dd_improvement, -ret_improvement, ordered_primary.index(arm), arm))
                candidates.sort()
                chosen = candidates[0][3]
            if chosen == "B0":
                seg_ret = base["segments"][seg]["total_return"]
            else:
                seg_ret = by_arm[chosen]["arm_result"]["segments"][seg]["total_return"]
            rolling.append(dict(seg=seg, arm=chosen, seg_ret=float(seg_ret)))

        fixed_candidates = []
        for arm in ordered_primary:
            row = by_arm[arm]
            dd_improvement = float(np.mean([
                base["segments"][name]["max_drawdown"]
                - row["arm_result"]["segments"][name]["max_drawdown"]
                for name in TEST_SEGS
            ]))
            ret_improvement = float(np.mean([
                row["arm_result"]["segments"][name]["total_return"]
                - base["segments"][name]["total_return"]
                for name in TEST_SEGS
            ]))
            fixed_candidates.append((-dd_improvement, -ret_improvement,
                                     ordered_primary.index(arm), arm))
        fixed_candidates.sort()
        fixed_arm = fixed_candidates[0][3]

        def compound(parts):
            value = 1.0
            for part in parts:
                value *= 1.0 + part
            return float(value - 1.0)

        output[pool] = dict(
            first_segment_policy="首个 test 段没有已完成历史，保持 B0",
            rolling=rolling,
            rolling_total_return=compound([row["seg_ret"] for row in rolling]),
            fixed_arm=fixed_arm,
            fixed_total_return=compound([
                by_arm[fixed_arm]["arm_result"]["segments"][seg]["total_return"]
                for seg in TEST_SEGS
            ]),
            fixed_only_reference=True,
        )
    return output


def _is_better_dd(a, b):
    return a < b


def analyze_mechanism(out_dir, mechanism, pool_keys):
    grids = {}
    for pool in pool_keys:
        with open(os.path.join(out_dir, "grid_%s.json" % pool), encoding="utf-8") as handle:
            grids[pool] = json.load(handle)
    rows = []
    pvalues = {}
    arm_order = []
    for pool in pool_keys:
        grid = grids[pool]
        base = grid["arms"]["B0"]
        for arm in grid["arm_order"]:
            if arm == "B0":
                continue
            arm_result = grid["arms"][arm]
            spec = grid["arm_specs"][arm]
            if spec["primary"] and arm not in arm_order:
                arm_order.append(arm)
        for arm in grid["arm_order"]:
            if arm == "B0":
                continue
            spec = grid["arm_specs"][arm]
            arm_result = grid["arms"][arm]
            keys, differences = pair_common(base, arm_result)
            common_test = sum(1 for key in keys if key[0] in TEST_SEGS)
            t_value = t_stat(differences)
            p_value = paired_p_value(differences)
            ci = block_bootstrap_ci(differences)
            d_seg_all, dd_seg_all, d_seg_test = [], [], []
            for name, _, _, _ in SEGMENTS:
                base_seg = base["segments"][name]
                arm_seg = arm_result["segments"][name]
                delta = arm_seg["total_return"] - base_seg["total_return"]
                d_seg_all.append(float(delta))
                dd_seg_all.append(float(
                    arm_seg["max_drawdown"] - base_seg["max_drawdown"]
                ))
                if name in TEST_SEGS:
                    d_seg_test.append(float(delta))
            base2 = grid["arms"]["B0_slip002"]
            arm2 = grid["arms"][arm + "_slip002"] if (arm + "_slip002") in grid["arms"] else None
            slip2 = (
                float(np.mean([
                    arm2["segments"][name]["total_return"]
                    - base2["segments"][name]["total_return"]
                    for name, _, _, _ in SEGMENTS
                ]))
                if arm2 else None
            )
            row = dict(
                pool=pool, arm=arm, family=spec["family"],
                primary=bool(spec["primary"]), descriptive=bool(spec["descriptive"]),
                n=len(differences), test_pair_n=common_test,
                mean_d=float(np.mean(differences)) if differences else None,
                t=float(t_value), p=float(p_value), ci=ci,
                d_seg_all=d_seg_all, dd_seg_all=dd_seg_all,
                d_seg_test=d_seg_test,
                mean_d_seg_all=float(np.mean(d_seg_all)),
                mean_d_seg_test=float(np.mean(d_seg_test)),
                mean_dd_seg_all=float(np.mean(dd_seg_all)),
                worst_dd_seg_all=float(np.max(dd_seg_all)),
                consistency_test=int(sum(value > 0 for value in d_seg_test)),
                positive_test=int(sum(
                    arm_result["segments"][name]["total_return"] > 0 for name in TEST_SEGS
                )),
                worst_underperformance_test=float(min(d_seg_test)),
                slip002_mean_d_seg=slip2,
                arm_result=arm_result,
            )
            row["opportunity"] = dict(
                skipped=int(sum(arm_result["segments"][name]["skipped_candidates"]
                                for name in TEST_SEGS)),
                fillable=int(sum(arm_result["segments"][name]["skipped_fillable"]
                                 for name in TEST_SEGS)),
                mean_ret=[arm_result["segments"][name]["skipped_mean_ret"] for name in TEST_SEGS],
                details_test=[
                    dict(segment=name, **candidate)
                    for name in TEST_SEGS
                    for candidate in arm_result["segments"][name].get(
                        "skipped_details", []
                    )
                ],
            )
            row["split_summary"] = dict(
                split_count=int(sum(arm_result["segments"][name]["split_summary"]["split_count"]
                                    for name, _, _, _ in SEGMENTS)),
                above_5pct_n=int(sum(arm_result["segments"][name]["split_summary"]["above_5pct_n"]
                                     for name, _, _, _ in SEGMENTS)),
                followup_n=int(sum(arm_result["segments"][name]["split_summary"]["followup_n"]
                                   for name, _, _, _ in SEGMENTS)),
                be_gap_count=int(sum(arm_result["segments"][name]["be_gap_count"]
                                     for name, _, _, _ in SEGMENTS)),
                be_gap_loss=float(sum(arm_result["segments"][name]["be_gap_loss"]
                                      for name, _, _, _ in SEGMENTS)),
            )
            row["sell_fees_all"] = float(sum(
                arm_result["segments"][name]["total_sell_fees"]
                for name, _, _, _ in SEGMENTS
            ))
            gated_all = int(sum(
                arm_result["segments"][name]["gated_days"]
                for name, _, _, _ in SEGMENTS
            ))
            trading_all = int(sum(
                arm_result["segments"][name]["days"]
                for name, _, _, _ in SEGMENTS
            ))
            gated_test = int(sum(
                arm_result["segments"][name]["gated_days"]
                for name in TEST_SEGS
            ))
            trading_test = int(sum(
                arm_result["segments"][name]["days"]
                for name in TEST_SEGS
            ))
            early_activations = []
            activation_events_all = []
            for name, _, _, _ in SEGMENTS:
                seg = arm_result["segments"][name]
                day_index = {day: index for index, day in enumerate(seg.get("dates", []))}
                for event in seg.get("activation_events", []):
                    activation_events_all.append(dict(segment=name, **event))
                    ordinal = day_index.get(event["date"])
                    if ordinal is not None and ordinal < 10:
                        early_activations.append(dict(
                            segment=name, date=event["date"],
                            trading_day_ordinal=ordinal,
                        ))
            row["gate_activity"] = dict(
                activations_all=int(sum(
                    arm_result["segments"][name]["activations"]
                    for name, _, _, _ in SEGMENTS
                )),
                activations_test=int(sum(
                    arm_result["segments"][name]["activations"]
                    for name in TEST_SEGS
                )),
                gated_days_all=gated_all,
                trading_days_all=trading_all,
                gated_ratio_all=(float(gated_all / trading_all) if trading_all else 0.0),
                gated_days_test=gated_test,
                trading_days_test=trading_test,
                gated_ratio_test=(float(gated_test / trading_test) if trading_test else 0.0),
                early_activations=early_activations,
                activation_events_all=activation_events_all,
            )
            split_extra_fees = float(sum(
                event.get("fee", 0.0)
                for name, _, _, _ in SEGMENTS
                for event in arm_result["segments"][name].get(
                    "split_summary", {}
                ).get("events", [])
            ))
            row["split_summary"].update(
                above_5pct_ratio=(
                    float(row["split_summary"]["above_5pct_n"]
                          / row["split_summary"]["followup_n"])
                    if row["split_summary"]["followup_n"] else None
                ),
                extra_sell_fees=split_extra_fees,
            )
            rows.append(row)
            if spec["primary"]:
                pvalues["%s/%s" % (pool, arm)] = p_value

    holm_ok, holm_thresholds = holm_adjust(pvalues)
    verdicts = []
    for row in rows:
        key = "%s/%s" % (row["pool"], row["arm"])
        opposite_direction = bool(
            row["mean_d_seg_all"] * row["mean_d_seg_test"] < 0
        )
        checks = {
            "幅度": bool(row["mean_d_seg_all"] >= 0.01
                         and row["mean_d_seg_test"] >= 0.005),
            "显著性": bool(np.isfinite(row["t"]) and row["t"] >= 2.0
                           and np.isfinite(row["ci"][0]) and row["ci"][0] > 0),
            "回撤守卫": bool(row["mean_dd_seg_all"] <= -0.005
                             and row["worst_dd_seg_all"] <= 0.03),
            "一致性": bool(row["consistency_test"] >= 4),
            "成本稳健": bool(row["slip002_mean_d_seg"] is not None
                             and row["slip002_mean_d_seg"] > 0),
            "Holm多重比较": bool(holm_ok.get(key, False)) if row["primary"] else False,
            "owner目标": bool(row["positive_test"] >= 4
                               and row["worst_underperformance_test"] >= -0.02),
        }
        additional_guards = {}
        if mechanism == "A":
            additional_guards["门控占比不超过30%"] = bool(
                row["gate_activity"]["gated_ratio_all"] <= 0.30
                and row["gate_activity"]["gated_ratio_test"] <= 0.30
            )
        if mechanism == "B":
            additional_guards["最差test段不落后B0超过2pp"] = bool(
                row["worst_underperformance_test"] >= -0.02
            )
        if opposite_direction:
            additional_guards["全段与test方向不相反"] = False
        sufficient = bool(row["n"] >= 200 and row["test_pair_n"] >= 100)
        if row["descriptive"]:
            verdict = "描述臂"
        elif not sufficient:
            verdict = "待观察（缺证据）"
        elif np.isfinite(row["t"]) and row["t"] <= -2.0:
            verdict = "不可行"
        elif row["worst_dd_seg_all"] > 0.03:
            verdict = "不可行"
        elif all(checks.values()) and all(additional_guards.values()):
            verdict = "可行"
        else:
            verdict = "待观察"
        verdicts.append(dict(
            pool=row["pool"], arm=row["arm"], verdict=verdict,
            sufficient=sufficient, checks=checks,
            additional_guards=additional_guards,
            opposite_direction=opposite_direction,
        ))

    base_results = {pool: grids[pool]["arms"]["B0"] for pool in pool_keys}
    walk_forward = run_walk_forward(pool_keys, rows, base_results)
    public_rows = []
    for row in rows:
        public = {key: value for key, value in row.items() if key != "arm_result"}
        public_rows.append(public)
    analysis = dict(
        generated=datetime.now().isoformat(timespec="seconds"),
        mechanism=mechanism, engine="lockprofit_common.py",
        rows=public_rows, verdicts=verdicts,
        holm=holm_ok, holm_thresholds=holm_thresholds,
        holm_family_n=len(pvalues),
        walk_forward=walk_forward,
        data_limits=[
            "test 5 段已被历史研究使用，不是干净 OOS。",
            "单一 astock 数据源。",
            "I1 用 O/H/L 近似，不含 tick 回放。",
            "item 56 修后须用修后峰值口径重跑，本文不得直接上线。",
            "机制引擎与旧锚点引擎口径不同，数字不可跨引擎相减。",
        ],
    )
    write_json(os.path.join(out_dir, "analysis.json"), analysis)
    write_verdict(out_dir, analysis)
    return analysis


def write_verdict(out_dir, analysis):
    lines = [
        "# item 57 %s · 判定（自动生成）" % analysis["mechanism"],
        "",
        "> 生成 %s｜新引擎 B0 内部对照｜PASS 仅进入纸面前向，不得据此上线"
        % analysis["generated"],
        "",
        "## 判定",
        "",
        "| 池 | 臂 | 判定 | 未过项 |",
        "|---|---|---|---|",
    ]
    by_key = {
        (row["pool"], row["arm"]): row
        for row in analysis["rows"]
    }
    for item in analysis["verdicts"]:
        failed = [name for name, passed in item["checks"].items() if not passed]
        failed += [
            "附加门槛:" + name
            for name, passed in item.get("additional_guards", {}).items()
            if not passed
        ]
        lines.append("| %s | %s | **%s** | %s |" % (
            item["pool"], item["arm"], item["verdict"], "、".join(failed) or "—",
        ))
    lines += [
        "",
        "## 数值",
        "",
        "| 池 | 臂 | n | mean_d | t | p | 全11段Δ收益均值 | test5Δ收益均值 | 全11段Δ回撤均值 | 最差段Δ回撤 | 一致性 | slip2 Δ |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in analysis["rows"]:
        lines.append(
            "| %s | %s | %d | %+.2f%% | %+.2f | %.4g | %+.2f%% | %+.2f%% | %+.2f%% | %+.2f%% | %d/5 | %s |"
            % (
                row["pool"], row["arm"], row["n"], row["mean_d"] * 100,
                row["t"], row["p"], row["mean_d_seg_all"] * 100,
                row["mean_d_seg_test"] * 100, row["mean_dd_seg_all"] * 100,
                row["worst_dd_seg_all"] * 100, row["consistency_test"],
                ("%+.2f%%" % (row["slip002_mean_d_seg"] * 100)
                 if row["slip002_mean_d_seg"] is not None else "—"),
            )
        )
    lines += [
        "",
        "## Walk-forward（滚动挑选才是证据）",
        "",
    ]
    for pool in analysis["walk_forward"]:
        item = analysis["walk_forward"][pool]
        choices = " → ".join("%s:%s" % (row["seg"], row["arm"])
                              for row in item["rolling"])
        lines.append(
            "- `%s`：%s；滚动总收益 %+.2f%%；固定最优 `%s` %+.2f%%（仅事后参照）"
            % (pool, choices, item["rolling_total_return"] * 100,
               item["fixed_arm"], item["fixed_total_return"] * 100)
        )
    lines += [
        "",
        "## 限制",
    ]
    lines.extend("- " + note for note in analysis["data_limits"])
    lines.append(
        "- Holm 家族 %d 项；B 的 N/T 为冻结表中的重复臂，保留在家族内但不构成独立证据。"
        % analysis["holm_family_n"]
    )
    with open(os.path.join(out_dir, "verdict.md"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
