# coding: utf-8
"""item 56/57：按日线 A 峰值口径重跑 51 臂 TP/TRAIL 网格。

这是独立重跑入口，不覆盖 2026-12-15 的冻结产物。相对旧网格只改两项口径：
1. peak 从买入价起步；当日出场只使用截至前一交易日已确认的 peak，
   age>=2 且非一字跌停的当日 high 在收盘后才并入，供下一交易日使用。
2. suspend_next == '' 视为不停牌；None/NaN 也视为无停牌。

预注册臂、阈值、判据、Holm 家族、三池窗口与费用口径都不变。
"""
import argparse
import gc
import json
import os
import pickle
import subprocess
import sys
from datetime import datetime

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import lockprofit_common as lp
import tp_trail_grid_20261215 as legacy

OUT_DIR = os.path.join(PROJ, "results", "tp_trail_grid_peakpersist_20261216")
OLD_DIR = os.path.join(PROJ, "results", "tp_trail_grid_20261215")
PREREG = os.path.join(
    PROJ, "specs", "P16出场腿TP_TRAIL网格预注册_20261215.md"
)
ARMS = legacy.ARMS
ARM_BY_ID = legacy.ARM_BY_ID
PRIMARY_IDS = legacy.PRIMARY_IDS
SEGMENTS = legacy.SEGMENTS
POOLS = legacy.POOLS
STOP = legacy.STOP
DEPLOY = legacy.DEPLOY
DELIST_DAYS = legacy.DELIST_DAYS
DELIST_LOSS = legacy.DELIST_LOSS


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


def _buy_fee(amount, code, slip):
    commission = max(lp.COMM_MIN, amount * lp.COMM_RATE)
    return commission + amount * lp.TRANS_RATE + amount * slip


def _sell_fee(amount, code, slip):
    commission = max(lp.COMM_MIN, amount * lp.COMM_RATE)
    return (
        commission + amount * lp.STAMP_RATE
        + amount * lp.TRANS_RATE + amount * slip
    )


def _merge_peak(item, age, high):
    if age >= 2 and _finite(high) and high > 0:
        item["peak"] = max(item["peak"], float(high))


def simulate(dates, per_day, maps, *, top, n, slip, threshold, cfg, exec_ok=True):
    """旧网格的货币额/open 估值引擎，只修正 peak 时序与空串停牌语义。"""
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
                buy_price = (
                    open_map.get((dates[item["buy_i"] + 1], code))
                    if item["buy_i"] + 1 < M else None
                )
                cur_price = open_map.get((day, code))
                if buy_price and cur_price and buy_price > 0:
                    item["value"] = item["invest"] * cur_price / buy_price
        for code in list(hold):
            item = hold[code]
            buy_price = (
                open_map.get((dates[item["buy_i"] + 1], code))
                if item["buy_i"] + 1 < M else None
            )
            cur_price = open_map.get((day, code))
            if not (buy_price and cur_price and buy_price > 0):
                item["missing_days"] = item.get("missing_days", 0) + 1
                if item["missing_days"] >= DELIST_DAYS:
                    amount = item["value"]
                    cash += (
                        amount * (1 - DELIST_LOSS)
                        - _sell_fee(amount, code, slip)
                    )
                    trades.append(dict(
                        buy_i=item["buy_i"], exit_i=i, code=code,
                        reason="DELIST",
                        ret=(
                            amount * (1 - DELIST_LOSS)
                            - _sell_fee(amount, code, slip)
                        ) / item["buy_val"] - 1,
                    ))
                    del hold[code]
                continue
            item["missing_days"] = 0
            high = high_map.get((day, code))
            down = down_map.get((day, code))
            one_word_down = (
                down is not None and down == down
                and cur_price <= down + 1e-9
            )
            if one_word_down:
                continue
            decision_peak = item.get("peak") or buy_price
            if not decision_peak or decision_peak <= 0:
                decision_peak = buy_price
                item["peak"] = buy_price
            age = i - item["buy_i"]
            ratio, reason, fill = legacy._exit_decision(
                o_cur=cur_price, high=high,
                low=low_map.get((day, code)), cost=buy_price,
                peak=decision_peak, cfg=cfg, age=age,
                mature=age >= n + 1, slip=slip,
            )
            if ratio <= 0:
                _merge_peak(item, age, high)
                continue
            if fill is not None and fill > 0 and reason != "MATURE":
                item["value"] = item["invest"] * fill / buy_price
            sold_value = item["value"] * ratio
            cash += sold_value - _sell_fee(sold_value, code, slip)
            trades.append(dict(
                buy_i=item["buy_i"], exit_i=i, code=code, reason=reason,
                ratio=ratio,
                ret=(
                    sold_value - _sell_fee(sold_value, code, slip)
                ) / item["buy_val"] - 1,
            ))
            if ratio >= 1:
                del hold[code]
            else:
                item["value"] -= sold_value
                item["invest"] -= sold_value
                item["buy_val"] -= sold_value
                _merge_peak(item, age, high)
        while len(hold) < top:
            candidates = row[~row.index.isin(hold)]
            candidates = candidates[candidates["total_new"] >= threshold]
            if exec_ok:
                candidates = candidates[
                    candidates.apply(_executable, axis=1)
                ]
            if len(candidates) == 0:
                break
            best = candidates.nlargest(1, "total_new").index[0]
            budget = (
                cash * float(os.environ.get("BT_DEPLOY_PCT", DEPLOY))
                / (top - len(hold))
            )
            fee = _buy_fee(budget, best, slip)
            invest = budget - fee
            if invest <= 0:
                break
            cash -= budget
            hold[best] = dict(
                value=invest, buy_val=invest, buy_i=i, invest=invest,
                peak=(
                    open_map.get((dates[i + 1], best))
                    if i + 1 < M else None
                ),
            )
            entries.append(dict(
                buy_i=i, code=best,
                buy_price=(
                    open_map.get((dates[i + 1], best))
                    if i + 1 < M else None
                ),
                invest=invest, buy_val=invest,
            ))
        total_now = cash + sum(item["value"] for item in hold.values())
        daily_ret.append(
            total_now / prev_total - 1 if prev_total > 0 else 0.0
        )
        prev_total = total_now
    for code, item in hold.items():
        amount = item["value"]
        trades.append(dict(
            buy_i=item["buy_i"], exit_i=M, code=code, reason="EOS",
            ratio=1.0,
            ret=(
                amount - _sell_fee(amount, code, slip)
            ) / item["buy_val"] - 1,
        ))
    return (
        trades,
        pd.Series(daily_ret, index=dates[:len(daily_ret)]),
        entries,
    )


def replay_entries(dates, maps, entries, *, n, slip, cfg, count_conflict=False):
    """固定 B0 入场序列，按同一 A 峰值口径重放各臂出场。"""
    open_map = maps["open"]
    high_map, low_map, down_map = maps["high"], maps["low"], maps["down"]
    M = len(dates)
    out = []
    for entry in entries:
        buy_i, code = entry["buy_i"], entry["code"]
        cost = (
            open_map.get((dates[buy_i + 1], code))
            if buy_i + 1 < M else None
        )
        if not cost or cost <= 0:
            continue
        peak = cost
        result = None
        last_cur = None
        missing_days = 0
        for j in range(buy_i + 1, M):
            day = dates[j]
            cur = open_map.get((day, code))
            if not cur or cur <= 0:
                missing_days += 1
                if missing_days >= DELIST_DAYS:
                    result = dict(
                        reason="DELIST",
                        ret=(last_cur if last_cur else cost) / cost - 1,
                        ratio=1.0,
                        loss=DELIST_LOSS,
                    )
                    break
                continue
            missing_days = 0
            last_cur = cur
            high = high_map.get((day, code))
            low = low_map.get((day, code))
            down = down_map.get((day, code))
            one_word_down = (
                down is not None and down == down
                and cur <= down + 1e-9
            )
            if one_word_down:
                continue
            age = j - buy_i
            decision_peak = peak
            if count_conflict and age >= 2:
                tp_line = (
                    cost * (1 + cfg["tp"])
                    if cfg["tp"] is not None else None
                )
                activated = (
                    cfg["trail"] is not None
                    and decision_peak >= cost * (1 + cfg["activate"])
                )
                trail_line = (
                    max(cost, decision_peak * (1 - cfg["trail"]))
                    if activated else None
                )
                has_tp = tp_line is not None and (
                    cur >= tp_line
                    or (_finite(high) and high >= tp_line)
                )
                has_trail = trail_line is not None and (
                    cur <= trail_line
                    or (_finite(low) and low <= trail_line)
                )
                if has_tp and has_trail:
                    entry["conflict_count"] = (
                        entry.get("conflict_count", 0) + 1
                    )
            ratio, reason, fill = legacy._exit_decision(
                o_cur=cur, high=high, low=low, cost=cost,
                peak=decision_peak, cfg=cfg, age=age,
                mature=age >= n + 1, slip=slip,
            )
            if ratio > 0:
                ret = (
                    fill / cost - 1
                    if fill and fill > 0 else cur / cost - 1
                )
                result = dict(reason=reason, ret=ret, ratio=ratio)
                break
            if age >= 2 and _finite(high) and high > 0:
                peak = max(peak, float(high))
        if result is None:
            eos_price = last_cur if last_cur is not None else cost
            result = dict(reason="EOS", ret=eos_price / cost - 1, ratio=1.0)
        amount = entry["invest"] * (1 + result["ret"])
        loss = result.pop("loss", 0.0)
        result["ret"] = (
            amount * (1 - loss) - _sell_fee(amount, code, slip)
        ) / entry["buy_val"] - 1
        result["code"] = code
        result["buy_i"] = buy_i
        out.append(result)
    return out


def _sha_file(path):
    return lp.sha256(path)


def freeze(pool_keys):
    os.makedirs(OUT_DIR, exist_ok=True)
    pools = {}
    for key in pool_keys:
        cfg = POOLS[key]
        panel = legacy.project_file("data", cfg["panel"])
        model = os.path.join(lp.DATA_ROOT, "models", cfg["model"])
        meta = legacy.project_file("data", cfg["meta"])
        entry = dict(
            panel=cfg["panel"], panel_sha256=_sha_file(panel),
            panel_max_date=str(
                pd.read_parquet(panel, columns=["trade_date"])
                ["trade_date"].max().date()
            ),
            model=cfg["model"], model_sha256=_sha_file(model),
            meta=cfg["meta"], meta_sha256=_sha_file(meta),
            threshold=cfg["thr"], top=cfg["top"], n=cfg["n"],
            cache=lp.cache_path(key),
            cache_sha256=_sha_file(lp.cache_path(key)),
        )
        if cfg["model2"]:
            entry.update(
                model2=cfg["model2"],
                model2_sha256=_sha_file(os.path.join(
                    lp.DATA_ROOT, "models", cfg["model2"]
                )),
                meta2=cfg["meta2"],
                meta2_sha256=_sha_file(
                    legacy.project_file("data", cfg["meta2"])
                ),
                ens_w=cfg["ens_w"],
            )
        pools[key] = entry
    old_analysis = os.path.join(OLD_DIR, "analysis.json")
    data = dict(
        item="56+57",
        title="修后峰值口径重跑：51 臂 TP/TRAIL 网格",
        generated=datetime.now().isoformat(timespec="seconds"),
        data_root=lp.DATA_ROOT,
        script=dict(
            path=os.path.relpath(os.path.abspath(__file__), PROJ)
            .replace("\\", "/"),
            sha256=_sha_file(os.path.abspath(__file__)),
        ),
        common_engine=dict(
            path=os.path.relpath(lp.__file__, PROJ).replace("\\", "/"),
            sha256=_sha_file(lp.__file__),
            note="只复用旧缓存载入与费用常量；51 臂仍用本文件货币额/open 引擎",
        ),
        old_reference_engine=dict(
            path=os.path.relpath(legacy.__file__, PROJ)
            .replace("\\", "/"),
            sha256=_sha_file(legacy.__file__),
            unchanged=True,
        ),
        old_results=dict(
            dir=os.path.relpath(OLD_DIR, PROJ).replace("\\", "/"),
            analysis_sha256=_sha_file(old_analysis),
            grids={
                key: _sha_file(os.path.join(OLD_DIR, "grid_%s.json" % key))
                for key in POOLS
            },
            anchor_g2_sha256=_sha_file(
                os.path.join(OLD_DIR, "anchor_g2.json")
            ),
        ),
        prereg=dict(
            path=os.path.relpath(PREREG, PROJ).replace("\\", "/"),
            sha256=_sha_file(PREREG),
        ),
        pools=pools,
        arms=ARMS,
        primary_arms=PRIMARY_IDS,
        segments=SEGMENTS,
        stop=STOP,
        deploy=DEPLOY,
        slip=[0.001, 0.002, 0.003],
        method="合并重跑：峰值持久化日线映射 + suspend_next='' 缺陷修正",
        changed_vs_old=[
            "出场决策只读截至前一交易日已确认的 peak；age>=2 且非一字跌停的当日 high 在收盘后并入。",
            "suspend_next == '' 视为不停牌；旧锚点脚本原样保留且不改写。",
            "基准改为本次修正后新 B0，所有配对差与段差均相对该 B0。",
        ],
        unchanged_vs_old=[
            "17 个预注册臂、主/描述分组与顺序不变。",
            "STOP=-7%、B0 TP=+15%、TRAIL=8%/激活8% 原样。",
            "三池 g2/ens/v1x、11 段窗口、费用、滑点与统计判据不变。",
        ],
        limits=[
            "旧锚点只证明旧实现与输入未变，不证明旧实现无缺陷。",
            "本次差异不能单独归因于 item 56；同时修正了 suspend 空串缺陷。",
            "test 5 段已被使用过，不是干净 OOS。",
            "PASS 只代表值得进入另立预注册的纸面前向，不授权生产参数变更。",
            "A/B 机制引擎与旧 51 臂引擎口径不同，不可跨引擎相减。",
        ],
        git_head=subprocess.run(
            ["git", "-C", PROJ, "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False,
        ).stdout.strip(),
    )
    with open(os.path.join(OUT_DIR, "freeze.json"), "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    return data


def _segment_stats(daily, start, end):
    return legacy.seg_stats(daily, start, end)


def run_pool(pool_key):
    cfg = POOLS[pool_key]
    os.environ["BT_DEPLOY_PCT"] = str(DEPLOY)
    with open(lp.cache_path(pool_key), "rb") as handle:
        dates, per_day, _, maps = pickle.load(handle)
    print(
        "[%s] 构建完成 dates=%d 起=%s 止=%s"
        % (pool_key, len(dates), dates[0].date(), dates[-1].date()),
        flush=True,
    )
    baseline_cfg = ARM_BY_ID["B0"]
    direct_by_seg = {}
    entries_by_seg = {}
    base_segs = {}
    for name, start, end, _ in SEGMENTS:
        dseg = legacy.segment_dates(dates, start, end)
        trades, daily, seg_entries = simulate(
            dseg, per_day, maps, top=cfg["top"], n=cfg["n"],
            slip=0.001, threshold=cfg["thr"], cfg=baseline_cfg,
        )
        direct_by_seg[name] = [
            dict(trade) for trade in trades
            if trade["buy_i"] + 1 < len(dseg)
        ]
        base_segs[name] = _segment_stats(daily, start, end)
        entries_by_seg[name] = [dict(entry) for entry in seg_entries]
    base_cf = []
    base_cf_by_seg = {}
    for name, start, end, _ in SEGMENTS:
        dseg = legacy.segment_dates(dates, start, end)
        seg_cf = replay_entries(
            dseg, maps, [dict(entry) for entry in entries_by_seg[name]],
            n=cfg["n"], slip=0.001, cfg=baseline_cfg,
        )
        base_cf_by_seg[name] = seg_cf
        base_cf.extend(seg_cf)
    direct_trades = [
        trade for name, _, _, _ in SEGMENTS
        for trade in direct_by_seg[name]
    ]
    got_map = {
        (name, entry["buy_i"], entry["code"]): entry["ret"]
        for name, entries in base_cf_by_seg.items()
        for entry in entries
    }
    exp_map = {
        (name, trade["buy_i"], trade["code"]): trade["ret"]
        for name, trades in direct_by_seg.items()
        for trade in trades
    }
    same_count = set(got_map) == set(exp_map)
    max_diff = (
        float(max(abs(got_map[key] - exp_map[key]) for key in got_map))
        if same_count and got_map
        else (0.0 if same_count else float("inf"))
    )
    self_check = dict(
        passes=bool(same_count and max_diff <= 1e-9),
        direct_trades=len(exp_map), replayed_trades=len(got_map),
        max_abs_diff=max_diff, atol=1e-9,
        boundary_note="不含信号日在段末、无 T+1 开盘可成交的未执行入场",
    )
    if not self_check["passes"]:
        raise RuntimeError(
            "修正后 B0 重放自检失败：%s"
            % json.dumps(self_check, ensure_ascii=False)
        )
    print("[%s] B0 自检 PASS n=%d" % (pool_key, len(base_cf)), flush=True)
    grid = []
    for arm_cfg in ARMS:
        arm_id = arm_cfg["id"]
        conflicts = 0
        if arm_id == "B0":
            cf = [dict(entry) for entry in base_cf]
        else:
            cf = []
            for name, start, end, _ in SEGMENTS:
                dseg = legacy.segment_dates(dates, start, end)
                entry_copies = [
                    dict(entry) for entry in entries_by_seg[name]
                ]
                cf.extend(replay_entries(
                    dseg, maps,
                    entry_copies,
                    n=cfg["n"], slip=0.001, cfg=arm_cfg,
                    count_conflict=True,
                ))
                conflicts += sum(
                    entry.get("conflict_count", 0)
                    for entry in entry_copies
                )
        seg_cells, reasons = {}, {}
        for name, start, end, _ in SEGMENTS:
            dseg = legacy.segment_dates(dates, start, end)
            trades, daily, _ = simulate(
                dseg, per_day, maps, top=cfg["top"], n=cfg["n"],
                slip=0.001, threshold=cfg["thr"], cfg=arm_cfg,
            )
            seg_cells[name] = _segment_stats(daily, start, end)
            for trade in trades:
                reasons[trade["reason"]] = reasons.get(trade["reason"], 0) + 1
        sensitivity = {}
        if not arm_cfg["descriptive"] or arm_id == "S_50":
            for slip in (0.002, 0.003):
                sens = []
                for name, start, end, _ in SEGMENTS:
                    dseg = legacy.segment_dates(dates, start, end)
                    _, _, seg_entries = simulate(
                        dseg, per_day, maps, top=cfg["top"], n=cfg["n"],
                        slip=slip, threshold=cfg["thr"], cfg=baseline_cfg,
                    )
                    sens.extend(replay_entries(
                        dseg, maps,
                        [dict(entry) for entry in seg_entries],
                        n=cfg["n"], slip=slip, cfg=arm_cfg,
                    ))
                sensitivity["%.3f" % slip] = [
                    entry["ret"] for entry in sens
                ]
        grid.append(dict(
            arm=arm_id, family=arm_cfg["family"],
            descriptive=arm_cfg["descriptive"],
            pair=[
                dict(reason=entry["reason"], ret=entry["ret"])
                for entry in cf
            ],
            segs=seg_cells, reasons=reasons, conflict_n=conflicts,
            sensitivity=sensitivity,
        ))
        print(
            "[%s] %s n=%d reasons=%s"
            % (pool_key, arm_id, len(cf), reasons),
            flush=True,
        )
    o1_cfg = dict(baseline_cfg, trigger="open")
    o1_trades, o1_daily, _ = simulate(
        legacy.segment_dates(dates, "2024-07-01", "2024-12-31"),
        per_day, maps, top=cfg["top"], n=cfg["n"], slip=0.001,
        threshold=cfg["thr"], cfg=o1_cfg,
    )
    result = dict(
        pool=pool_key,
        config=dict(top=cfg["top"], n=cfg["n"], thr=cfg["thr"]),
        base_source="tp_trail_grid_peakpersist_20261216: corrected B0",
        base_rets=[entry["ret"] for entry in base_cf],
        base_grid_segs=base_segs,
        base_self_check=self_check,
        base_entry_counts={
            name: len(entries) for name, entries in entries_by_seg.items()
        },
        o1_baseline_2024h2=_segment_stats(
            o1_daily, "2024-07-01", "2024-12-31"
        ),
        grid=grid,
        calibration="peak-persist daily mapping + suspend empty-string fix",
    )
    with open(
        os.path.join(OUT_DIR, "grid_%s.json" % pool_key),
        "w", encoding="utf-8",
    ) as handle:
        json.dump(result, handle, ensure_ascii=False)
    del dates, per_day, maps, entries_by_seg
    gc.collect()
    return result


def _holm(pvalues):
    return legacy._holm(pvalues)


def analyze(pool_keys):
    from scipy import stats as scipystats
    rows, pvalues = [], {}
    for pool_key in pool_keys:
        path = os.path.join(OUT_DIR, "grid_%s.json" % pool_key)
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        base = np.array(data["base_rets"], dtype=float)
        base_segs = data["base_grid_segs"]
        for row in data["grid"]:
            arm_cfg = ARM_BY_ID[row["arm"]]
            current = np.array(
                [entry["ret"] for entry in row["pair"]], dtype=float
            )
            if len(current) != len(base):
                raise RuntimeError(
                    "%s/%s 配对笔数不一致：%d vs %d"
                    % (pool_key, row["arm"], len(current), len(base))
                )
            diff = current - base
            t_value = legacy.t_paired(diff)
            p_value = (
                float(2 * scipystats.t.sf(abs(t_value), len(diff) - 1))
                if np.isfinite(t_value) else float("nan")
            )
            ci = legacy.block_bootstrap_ci(diff)
            test_diffs, dd_diffs = [], []
            for name, start, end, kind in SEGMENTS:
                if kind != "test":
                    continue
                test_diffs.append(
                    row["segs"][name]["total_return"]
                    - base_segs[name]["total_return"]
                )
                dd_diffs.append(
                    row["segs"][name]["max_drawdown"]
                    - base_segs[name]["max_drawdown"]
                )
            direction = float(np.mean(test_diffs))
            consistency = sum(
                1 for value in test_diffs
                if np.sign(value) == np.sign(direction) and direction != 0
            )
            all_diffs = [
                row["segs"][name]["total_return"]
                - base_segs[name]["total_return"]
                for name, _, _, _ in SEGMENTS
            ]
            sens2 = row.get("sensitivity", {}).get("0.002")
            sensitivity2 = (
                float(np.mean(np.array(sens2) - base))
                if sens2 is not None and len(sens2) == len(base) else None
            )
            key = "%s/%s" % (pool_key, row["arm"])
            if arm_cfg.get("primary"):
                pvalues[key] = p_value
            rows.append(dict(
                pool=pool_key, arm=row["arm"], family=arm_cfg["family"],
                descriptive=bool(arm_cfg["descriptive"]),
                primary=bool(arm_cfg.get("primary")),
                n=int(len(diff)), mean_d=float(np.mean(diff)),
                t=float(t_value), p=p_value,
                ci=[float(ci[0]), float(ci[1])],
                seg_diff=float(direction),
                dd_mean=float(np.mean(dd_diffs)),
                dd_worst=float(np.min(dd_diffs)),
                consistency=int(consistency),
                all_direction=float(np.nansum(all_diffs)),
                cost_slip002=sensitivity2,
                reasons=row["reasons"], conflict_n=row["conflict_n"],
            ))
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
                "幅度": bool(
                    row["mean_d"] >= 0.01 and row["seg_diff"] >= 0.005
                ),
                "显著性": bool(
                    np.isfinite(row["t"]) and row["t"] >= 2.0
                    and row["ci"][0] > 0
                ),
                "回撤守卫": bool(
                    row["dd_mean"] >= -0.01
                    and row["dd_worst"] >= -0.03
                ),
                "一致性": bool(row["consistency"] >= 4),
                "成本稳健": bool(
                    row["cost_slip002"] is not None
                    and row["cost_slip002"] > 0
                ),
                "Holm多重比较": bool(holm_ok.get(
                    "%s/%s" % (row["pool"], row["arm"]), False
                )),
                "方向一致": bool(
                    np.sign(row["all_direction"]) == np.sign(row["seg_diff"])
                ),
            }
            if all(checks.values()):
                verdict = "PASS"
            elif np.isfinite(row["t"]) and row["t"] <= -2.0:
                verdict = "REJECT"
            else:
                verdict = "INCONCLUSIVE"
        verdicts.append(dict(
            pool=row["pool"], arm=row["arm"], family=row["family"],
            verdict=verdict, primary=row["primary"],
            descriptive=row["descriptive"], n=row["n"],
            mean_d=row["mean_d"], t=row["t"], p=row["p"],
            ci=row["ci"], seg_diff=row["seg_diff"],
            dd_mean=row["dd_mean"], dd_worst=row["dd_worst"],
            consistency=row["consistency"],
            cost_slip002=row["cost_slip002"],
            conflict_n=row["conflict_n"], checks=checks,
            holm=(
                holm_ok.get("%s/%s" % (row["pool"], row["arm"]))
                if row["primary"] else None
            ),
        ))
    analysis = dict(
        generated=datetime.now().isoformat(timespec="seconds"),
        calibration="peak-persist daily mapping + suspend empty-string fix",
        rows=rows, verdicts=verdicts, holm=holm_ok,
        holm_thresholds=holm_threshold,
    )
    with open(
        os.path.join(OUT_DIR, "analysis.json"), "w", encoding="utf-8"
    ) as handle:
        json.dump(analysis, handle, ensure_ascii=False, indent=2)
    _write_verdict(analysis, pool_keys)
    _write_comparison(analysis, pool_keys)
    return analysis


def _write_verdict(analysis, pool_keys):
    lines = [
        "# P16 出场腿 TP / TRAIL 网格 · 修后峰值口径重跑",
        "",
        "> 生成 %s｜合并口径：峰值持久化日线映射 + suspend 空串缺陷修正"
        % analysis["generated"],
        "> 预注册臂/阈值/判据/Holm 不变；PASS 只进入另立预注册的纸面前向。",
        "",
        "## 一、判定",
        "",
        "| 池 | 臂 | 家族 | 判定 | 未过项 |",
        "|---|---|---|---|---|",
    ]
    for item in analysis["verdicts"]:
        failed = [
            key for key, passed in item["checks"].items() if not passed
        ]
        lines.append(
            "| %s | %s | %s | **%s** | %s |"
            % (
                item["pool"], item["arm"], item["family"],
                item["verdict"], "、".join(failed) or "—",
            )
        )
    lines += [
        "",
        "## 二、口径",
        "",
        "- 峰值从 T+1 开盘买入价起步；出场先用前一日已确认 peak。",
        "- age>=2 且非一字跌停的当日 high 仅在收盘后并入，供下一交易日使用。",
        "- `suspend_next == ''` 视为不停牌；旧锚点代码与结果未改写。",
        "- 所有差均相对本次修正后的新 B0，不与旧网格跨基线相减。",
        "- test 5 段已被历史研究使用，不是干净 OOS。",
    ]
    with open(
        os.path.join(OUT_DIR, "verdict.md"), "w", encoding="utf-8"
    ) as handle:
        handle.write("\n".join(lines) + "\n")


def _write_comparison(analysis, pool_keys):
    with open(
        os.path.join(OLD_DIR, "analysis.json"), encoding="utf-8"
    ) as handle:
        old_analysis = json.load(handle)
    old_by_key = {
        (row["pool"], row["arm"]): row
        for row in old_analysis["rows"]
    }
    new_by_key = {
        (row["pool"], row["arm"]): row for row in analysis["rows"]
    }
    old_verdict = {
        (row["pool"], row["arm"]): row["verdict"]
        for row in old_analysis["verdicts"]
    }
    new_verdict = {
        (row["pool"], row["arm"]): row["verdict"]
        for row in analysis["verdicts"]
    }
    rows = []
    for pool_key in pool_keys:
        for arm in ARM_BY_ID:
            key = (pool_key, arm)
            old_row = old_by_key[key]
            new_row = new_by_key[key]
            rows.append(dict(
                pool=pool_key, arm=arm,
                old_verdict=old_verdict[key],
                new_verdict=new_verdict[key],
                flipped_to_pass=(
                    old_verdict[key] != "PASS"
                    and new_verdict[key] == "PASS"
                ),
                old=old_row, new=new_row,
                delta=dict(
                    mean_d=new_row["mean_d"] - old_row["mean_d"],
                    t=new_row["t"] - old_row["t"],
                    seg_diff=new_row["seg_diff"] - old_row["seg_diff"],
                    dd_mean=new_row["dd_mean"] - old_row["dd_mean"],
                ),
            ))
    old_counts, new_counts = {}, {}
    for verdict in old_verdict.values():
        old_counts[verdict] = old_counts.get(verdict, 0) + 1
    for verdict in new_verdict.values():
        new_counts[verdict] = new_counts.get(verdict, 0) + 1
    payload = dict(
        generated=datetime.now().isoformat(timespec="seconds"),
        scope="17 臂 × 3 池 = 51 行；主/描述/验证臂均列出",
        old_counts=old_counts, new_counts=new_counts,
        flipped_to_pass=[
            dict(pool=row["pool"], arm=row["arm"])
            for row in rows if row["flipped_to_pass"]
        ],
        rows=rows,
    )
    with open(
        os.path.join(OUT_DIR, "compare_old_vs_new.json"),
        "w", encoding="utf-8",
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    lines = [
        "# 旧/新 51 臂对照",
        "",
        "> 合并重跑：峰值持久化日线映射 + suspend 空串缺陷修正。",
        "> 未通过其他对照时，差异不能单独归因于某项修正。",
        "",
        "| 池 | 臂 | 旧判定 | 新判定 | 旧 mean_d | 新 mean_d | 新 t | 新段收益差 | 翻转 PASS |",
        "|---|---|---|---|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        lines.append(
            "| %s | %s | %s | %s | %+.2f%% | %+.2f%% | %+.2f | %+.2f%% | %s |"
            % (
                row["pool"], row["arm"], row["old_verdict"],
                row["new_verdict"], row["old"]["mean_d"] * 100,
                row["new"]["mean_d"] * 100, row["new"]["t"],
                row["new"]["seg_diff"] * 100,
                "Y" if row["flipped_to_pass"] else "N",
            )
        )
    with open(
        os.path.join(OUT_DIR, "compare_old_vs_new.md"),
        "w", encoding="utf-8",
    ) as handle:
        handle.write("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--pool", default="all", choices=["g2", "ens", "v1x", "all"]
    )
    parser.add_argument("--analyze-only", action="store_true")
    args = parser.parse_args()
    keys = list(POOLS) if args.pool == "all" else [args.pool]
    if args.analyze_only:
        analyze(keys)
        return
    freeze(list(POOLS))
    for key in keys:
        run_pool(key)
    analyze(keys)
    print("complete:", OUT_DIR, flush=True)


if __name__ == "__main__":
    main()
