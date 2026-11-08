# -*- coding: utf-8 -*-
"""P24 麻雀战法 2024 单年只读基线（阶段 C）。

零下单、零账本写入、不修改任何现役策略文件。
唯一数据源：D:/astock/daily/stock_daily.parquet（单源结论）。
全部参数来自 config/falsification_criteria.yaml；执行规则唯一实现 = research/execution_rules.py。
产物：results/baseline_events_<year>.parquet + results/麻雀战法基线报告_<date>.md
**本脚本不产出裁决**；裁决由 research/decide.py 单独跑。
"""
import argparse
import hashlib
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import yaml

sys.stdout.reconfigure(errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import execution_rules as er

PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_CRITERIA = PROJECT / "config" / "falsification_criteria.yaml"
DEFAULT_RESULTS = PROJECT / "results"

PRICE_COLS = ["open", "high", "low", "close", "pre_close", "up_limit", "down_limit"]
NEED_COLS = ["trade_date", "ts_code"] + PRICE_COLS + [
    "vol", "amount", "adj_factor", "turnover_rate", "is_st", "listed_days",
    "suspend_timing",
]
IND_COLS = ["ma5", "ma10", "ma20", "close", "low",
            "vol_ratio5", "ret20", "amp_pct", "turnover_rate"]


def need(cfg, *keys):
    node = cfg
    for k in keys:
        if not isinstance(node, dict) or k not in node:
            raise KeyError("yaml 缺键 %s" % ".".join(keys))
        node = node[k]
    return node


def load_panel(cfg):
    daily = need(cfg, "data", "daily_path")
    start = pd.Timestamp(need(cfg, "window", "warmup_start"))
    end = pd.Timestamp(need(cfg, "window", "end"))
    end_plus = end + pd.Timedelta(days=20)  # 保证年末最后一个信号有 T+1
    tbl = pq.read_table(
        daily, columns=NEED_COLS,
        filters=[("trade_date", ">=", start), ("trade_date", "<=", end_plus)],
    )
    df = tbl.to_pandas().reset_index()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df["ts_code"] = df["ts_code"].astype(str)

    prefixes = tuple(str(p) for p in need(cfg, "data", "exclude_prefix"))
    df = df[~df["ts_code"].str.startswith(prefixes)].copy()

    df["close_raw"] = df["close"].astype(float)
    df["vwap_raw"] = np.where(
        (df["vol"] > 0) & (df["amount"] > 0),
        df["amount"] * 10.0 / df["vol"], np.nan,
    )
    adj = df["adj_factor"].astype(float)
    for c in PRICE_COLS:
        df[c] = df[c].astype(float) * adj
    df["vwap_hfq"] = df["vwap_raw"] * adj
    df["vwap_close_ratio"] = df["vwap_raw"] / df["close_raw"]

    df["is_st"] = df["is_st"].fillna(0)
    df["listed_days"] = df["listed_days"].fillna(0)
    df["suspended"] = ~(df["suspend_timing"].fillna("").astype(str).str.strip() == "")
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    return df, start, end


def sanity_check(df, cfg):
    r = df["vwap_close_ratio"].dropna()
    p1, p50, p99 = np.percentile(r, [1, 50, 99])
    out = int(((r < 0.5) | (r > 2.0)).sum())
    ok = 0.9 <= p50 <= 1.1
    return dict(n=len(r), p1=float(p1), p50=float(p50), p99=float(p99),
                out_of_band=out, ok=ok)


def compute_indicators(df, rules):
    g = df.groupby("ts_code", sort=False)
    for n in rules["ma_windows"]:
        df["ma%d" % n] = g["close"].transform(
            lambda s, n=n: s.rolling(n, min_periods=n).mean())
    w = rules["vol_ratio_window"]
    df["vol_ratio5"] = df["vol"] / g["vol"].transform(
        lambda s, w=w: s.rolling(w, min_periods=w).mean())
    df["ret20"] = df["close"] / g["close"].shift(20) - 1.0
    df["amp_pct"] = (df["high"] - df["low"]) / df["pre_close"]
    return df


def make_mask(s, rules):
    tol = rules["pullback_tol"]
    return (
        (s["ma5"] > s["ma10"])
        & (s["ma10"] > s["ma20"])
        & (s["close"] > s["ma20"])
        & (s["close"] >= s["ma5"])
        & (s["low"] <= s["ma5"] * (1.0 + tol))
        & (s["vol_ratio5"] <= rules["vol_ratio_max"])
        & (s["ret20"] <= rules["ret20_max"])
        & (s["amp_pct"] <= rules["amp_max"])
        & (s["turnover_rate"] >= rules["turnover_min"])
        & (s["turnover_rate"] <= rules["turnover_max"])
    ).fillna(False)


def universe_ok(df, cfg):
    return (
        (df["is_st"] == 0)
        & (df["listed_days"] >= need(cfg, "data", "min_listed_days"))
        & (~df["suspended"])
        & df["vwap_hfq"].notna()
        & (df["vwap_hfq"] > 0)
        & (df["close"] > 0)
    )


def build_event_keys(df, cfg, start, end):
    rules = need(cfg, "signal", "rules")
    prev = df.groupby("ts_code", sort=False)[IND_COLS].shift(1)
    sig_t = make_mask(df[IND_COLS], rules)
    sig_pit = make_mask(prev, rules)
    ok = universe_ok(df, cfg)
    in_window = (df["trade_date"] >= pd.Timestamp(need(cfg, "window", "start"))) \
        & (df["trade_date"] <= end)

    cal = [pd.Timestamp(d) for d in sorted(df["trade_date"].unique())]
    next_map = dict(zip(cal[:-1], cal[1:]))
    df["_next"] = df["trade_date"].map(next_map)
    has_next = df["_next"].notna() & in_window

    base = df[ok & has_next]
    keys = []
    for layer, mask in (("proxy_t_close", sig_t), ("pit_t_minus_1", sig_pit)):
        sub = base[mask.loc[base.index]]
        keys.append((layer, sub[["trade_date", "_next", "ts_code"]].copy()))

    # 随机对照：同日同数量，排除当日主口径信号票
    main = keys[0][1]
    sig_by_day = defaultdict(set)
    for d, c in zip(main["trade_date"], main["ts_code"]):
        sig_by_day[d].add(c)
    pool_by_day = defaultdict(list)
    for d, c in zip(base["trade_date"], base["ts_code"]):
        pool_by_day[d].append(c)
    rng = np.random.default_rng(need(cfg, "signal", "random_control", "seed"))
    rc_rows = []
    for d in sorted(sig_by_day):
        n = len(sig_by_day[d])
        pool = [c for c in pool_by_day[d] if c not in sig_by_day[d]]
        if not pool or n == 0:
            continue
        pick = rng.choice(np.array(pool, dtype=object), size=min(n, len(pool)), replace=False)
        nd = next_map.get(d)
        for c in pick:
            rc_rows.append((d, nd, c))
    rc = pd.DataFrame(rc_rows, columns=["trade_date", "_next", "ts_code"])
    keys.append(("random_control", rc))
    return keys, base


def evaluate_layer(key_df, t_part, t1_part, layer, cfg, entry_variant):
    tp = need(cfg, "signal", "take_profit_pct")
    tiers = need(cfg, "execution", "low_open_tiers_pct")
    ratio = need(cfg, "execution", "limit_up_ratio")

    ev = key_df.merge(t_part, on=["trade_date", "ts_code"], how="left")
    ev = ev.merge(t1_part, on=["_next", "ts_code"], how="left")
    ev["t1_present"] = ev["t1_open"].notna()

    rows = []
    for e in ev.itertuples(index=False):
        def clean(v):
            return None if v is None or (isinstance(v, float) and np.isnan(v)) else float(v)

        t_day = dict(open=clean(e.t_open), high=clean(e.t_high), low=clean(e.t_low),
                     close=clean(e.t_close), up_limit=clean(e.t_up_limit),
                     suspended=bool(e.t_suspended))
        if e.t1_present:
            t1_day = dict(present=True, open=clean(e.t1_open), high=clean(e.t1_high),
                          low=clean(e.t1_low), close=clean(e.t1_close),
                          down_limit=clean(e.t1_down_limit))
        else:
            t1_day = None
        entry_px = clean(e.t_vwap_hfq) if entry_variant == "tail_vwap_proxy" else clean(e.t_close)
        if entry_px is None or entry_px <= 0:
            continue
        out = er.evaluate_event(entry_px, entry_variant, t_day, t1_day,
                                take_profit_pct=tp, low_open_tiers_pct=tiers,
                                limit_up_ratio=ratio)
        out["trade_date"] = pd.Timestamp(e.trade_date).strftime("%Y%m%d")
        out["ts_code"] = e.ts_code
        out["layer"] = layer
        rows.append(out)
    return pd.DataFrame(rows)


def expand_costs(base_df, cfg):
    fixed = need(cfg, "cost", "fixed_bps_ex_slippage_post")
    tiers = need(cfg, "cost", "slippage_tiers_bps")
    parts = []
    for tier in tiers:
        d = base_df.copy()
        d["slippage_tier_bps"] = int(tier)
        d["gross_bps"] = d["total_ret"] * 10000.0
        d["cost_bps"] = float(fixed) + float(tier)
        d["net_bps"] = d["gross_bps"] - d["cost_bps"]
        parts.append(d)
    return pd.concat(parts, ignore_index=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="P24 sparrow 2024 read-only baseline")
    ap.add_argument("--criteria", default=str(DEFAULT_CRITERIA))
    ap.add_argument("--out-dir", default=str(DEFAULT_RESULTS))
    ap.add_argument("--date", default=None)
    args = ap.parse_args(argv)

    crit_path = Path(args.criteria)
    cfg = yaml.safe_load(crit_path.read_text(encoding="utf-8"))
    sha = hashlib.sha256(crit_path.read_bytes()).hexdigest()[:12]
    year = need(cfg, "window", "baseline_year")
    date_suffix = args.date or pd.Timestamp.now().strftime("%Y%m%d")

    print("[1/5] load panel ...")
    df, start, end = load_panel(cfg)
    sc = sanity_check(df, cfg)
    print("     rows=%d codes=%d vwap/close p50=%.4f out_of_band=%d"
          % (len(df), df["ts_code"].nunique(), sc["p50"], sc["out_of_band"]))
    if not sc["ok"]:
        print("[ABORT] vwap/close 中位数 %.4f 偏离 1.0，amount/vol 单位假设可疑，先停下修口径" % sc["p50"])
        return 3

    print("[2/5] indicators + layers ...")
    df = compute_indicators(df, need(cfg, "signal", "rules"))
    keys, base = build_event_keys(df, cfg, start, end)
    for layer, k in keys:
        print("     %-16s events=%d" % (layer, len(k)))

    print("[3/5] evaluate ...")
    primary = need(cfg, "signal", "primary_layer")
    entry_primary = need(cfg, "execution", "entry_primary")
    t_cols = ["trade_date", "ts_code", "open", "high", "low", "close",
              "up_limit", "vwap_hfq", "suspended"]
    t_part = df[t_cols].rename(columns={c: "t_" + c for c in t_cols
                                        if c not in ("trade_date", "ts_code")})
    t1_cols = ["trade_date", "ts_code", "open", "high", "low", "close", "down_limit"]
    t1_part = df[t1_cols].rename(columns={"trade_date": "_next", **{
        c: "t1_" + c for c in t1_cols if c not in ("trade_date", "ts_code")}})
    base_parts = [evaluate_layer(k, t_part, t1_part, layer, cfg, entry_primary)
                  for layer, k in keys]
    primary_keys = [k for layer, k in keys if layer == primary]
    close_parts = [evaluate_layer(k, t_part, t1_part, primary, cfg, "close")
                   for k in primary_keys]
    base_df = pd.concat([p for p in base_parts + close_parts if len(p)], ignore_index=True)
    if base_df.empty or "total_ret" not in base_df.columns:
        print("[ABORT] 三层均无事件，零产出必须 fail-loud")
        return 4

    print("[4/5] expand costs ...")
    events = expand_costs(base_df, cfg)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ev_path = out_dir / ("baseline_events_%s.parquet" % year)
    events.to_parquet(ev_path, index=False)
    print("     events=%d -> %s" % (len(events), ev_path))

    print("[5/5] report ...")
    tier = need(cfg, "cost", "default_slippage_tier_bps")
    main_df = events[(events["layer"] == primary)
                     & (events["entry_variant"] == entry_primary)
                     & (events["slippage_tier_bps"] == tier)]

    def stats(sub):
        return (len(sub), float(sub["net_bps"].mean()),
                float(sub["gap_ret"].mean() * 10000),
                float(sub["intraday_ret"].mean() * 10000))

    L = []
    L.append("# P24 麻雀战法基线报告（%s，阶段 C 事实层）" % date_suffix)
    L.append("")
    L.append("> **本报告只报事实，不产出裁决。** 裁决由 `research/decide.py` 读同一份事件表单独跑。")
    L.append("> **%s**" % need(cfg, "known_limitations", "single_source"))
    L.append("")
    L.append("## 一、口径")
    L.append("")
    L.append("- 判据文件：`%s`（sha256:%s，锁定 %s）" % (crit_path.name, sha, need(cfg, "meta", "locked_at")))
    L.append("- 窗口：`%s` ~ `%s`（warmup 自 `%s`），**单年基线不构成逐年稳健性证据**"
             % (need(cfg, "window", "start"), need(cfg, "window", "end"),
                need(cfg, "window", "warmup_start")))
    L.append("- 信号默认点：`%s`，参数来自 yaml；只认这一组，无网格、无取优" % need(cfg, "signal", "default_point_name"))
    L.append("- 买入：`%s`；卖出：`execution_rules.py`；成本 = %.1f + 滑点档 bps（默认档 %s）"
             % (entry_primary, need(cfg, "cost", "fixed_bps_ex_slippage_post"), tier))
    L.append("- 统计单位：**单笔等权 bps**，非聚合 PnL、非年化、非市值加权")
    L.append("")
    L.append("## 二、数据 sanity（单位假设硬闸）")
    L.append("")
    L.append("| 指标 | 值 |")
    L.append("|---|---|")
    L.append("| `amount*10/vol / close` p1 / p50 / p99 | %.4f / %.4f / %.4f |"
             % (sc["p1"], sc["p50"], sc["p99"]))
    L.append("| 越界（<0.5 或 >2.0）计数 | %d / %d |" % (sc["out_of_band"], sc["n"]))
    L.append("| 面板行数 / 股票数 | %d / %d |" % (len(df), df["ts_code"].nunique()))
    L.append("| 交易日数（全窗口） | %d |" % df["trade_date"].nunique())
    L.append("")
    L.append("## 三、三层事件与信号密度")
    L.append("")
    L.append("| layer | 事件数 | 净期望 bps | gap 均值 bps | intraday 均值 bps |")
    L.append("|---|---|---|---|---|")
    for layer in need(cfg, "signal", "layers"):
        sub = events[(events["layer"] == layer)
                     & (events["entry_variant"] == entry_primary)
                     & (events["slippage_tier_bps"] == tier)]
        n, net, gap, intr = stats(sub)
        L.append("| %s | %d | %.2f | %.2f | %.2f |" % (layer, n, net, gap, intr))
    L.append("")
    L.append("## 四、成交分支分布（主口径 / 默认档）")
    L.append("")
    L.append("| exit_reason | 笔数 | 占比 |")
    L.append("|---|---|---|")
    for reason, cnt in main_df["exit_reason"].value_counts().items():
        L.append("| %s | %d | %.1f%% |" % (reason, cnt, 100.0 * cnt / max(len(main_df), 1)))
    L.append("")
    L.append("低开分档（仅描述性，不改变处置）：")
    L.append("")
    L.append("| low_open_tier | 笔数 |")
    L.append("|---|---|")
    for tier_name, cnt in main_df["low_open_tier"].value_counts().items():
        L.append("| %s | %d |" % (tier_name, cnt))
    L.append("")
    L.append("不可成交计数：`buyable=False` %d 笔；`sellable=False` %d 笔；其中 T+1 停牌（不进收益统计）%d 笔。"
             % (int((~main_df["buyable"]).sum()), int((~main_df["sellable"]).sum()),
                int((main_df["exit_reason"] == "T1_SUSPENDED").sum())))
    L.append("")
    L.append("## 五、口径局限（必须随报告引用）")
    L.append("")
    L.append("- %s" % need(cfg, "signal", "asof_note"))
    L.append("- %s" % need(cfg, "execution", "low_open_rule"))
    L.append("- %s" % need(cfg, "execution", "intraday_path_note"))
    L.append("- 交叉验证：%s" % need(cfg, "known_limitations", "cross_validation"))
    L.append("- 低开分档仅描述性（`low_open_tiers_descriptive_only=%s`）。" % need(cfg, "execution", "low_open_tiers_descriptive_only"))
    L.append("")
    L.append("## 六、边界")
    L.append("")
    L.append("零下单、零账本写入、未部署、未重启、未写 `plan/state`、未碰 QMT 客户端；只写 `results/` 下两份产物。")
    L.append("本报告不含裁决结论；`GO/NO-GO` 见 `research/decide.py` 输出的裁决报告。")
    L.append("")
    rep_path = out_dir / ("麻雀战法基线报告_%s.md" % date_suffix)
    rep_path.write_text("\n".join(L), encoding="utf-8")
    print("     report: %s" % rep_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
