# -*- coding: utf-8 -*-
"""P24 基线裁决：只读 config/falsification_criteria.yaml 判据，零硬编码阈值。

输入：results/baseline_events_<year>.parquet（阶段 C 产出）
输出：results/裁决报告_<YYYYMMDD>.md + stdout 摘要 + 退出码（0=GO / 2=NO-GO / 3=数据不足）
纪律：所有阈值（含 bootstrap 参数、成本档、显著性门槛）必须来自 yaml，缺键即报错。
"""
import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

sys.stdout.reconfigure(errors="replace")

PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_CRITERIA = PROJECT / "config" / "falsification_criteria.yaml"
DEFAULT_RESULTS = PROJECT / "results"


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def need(cfg, *keys, ctx=""):
    node = cfg
    for k in keys:
        if not isinstance(node, dict) or k not in node:
            raise KeyError("yaml 缺判据键 %s%s" % (ctx, ".".join(keys)))
        node = node[k]
    return node


def clustered_t(x):
    a = np.asarray(x, dtype=float)
    a = a[~np.isnan(a)]
    if a.size < 2 or np.std(a, ddof=1) == 0:
        return float("nan"), int(a.size)
    return float(a.mean() / (a.std(ddof=1) / np.sqrt(a.size))), int(a.size)


def block_bootstrap_ci(x, B, block, seed, alpha):
    a = np.asarray(x, dtype=float)
    a = a[~np.isnan(a)]
    n = a.size
    if n < block * 2:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    n_blocks = int(np.ceil(n / block))
    starts_pool = np.arange(n - block + 1)
    means = np.empty(B)
    for b in range(B):
        starts = rng.choice(starts_pool, size=n_blocks, replace=True)
        sample = np.concatenate([a[s:s + block] for s in starts])[:n]
        means[b] = sample.mean()
    return float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2))


def max_consecutive_losses(series):
    best = cur = 0
    for v in series:
        if v < 0:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def fmt(v, nd=2):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "n/a"
    return ("%." + str(nd) + "f") % v


def main(argv=None):
    ap = argparse.ArgumentParser(description="P24 sparrow baseline verdict")
    ap.add_argument("--criteria", default=str(DEFAULT_CRITERIA))
    ap.add_argument("--events", default=None)
    ap.add_argument("--out-dir", default=str(DEFAULT_RESULTS))
    ap.add_argument("--date", default=None, help="报告日期后缀 YYYYMMDD")
    args = ap.parse_args(argv)

    crit_path = Path(args.criteria)
    cfg = load_yaml(crit_path)
    sha = hashlib.sha256(crit_path.read_bytes()).hexdigest()[:12]

    year = need(cfg, "window", "baseline_year")
    events_path = Path(args.events) if args.events else DEFAULT_RESULTS / ("baseline_events_%s.parquet" % year)
    if not events_path.is_file():
        print("[ABORT] 事件表不存在：%s（阶段 C 尚未产出）" % events_path)
        return 3

    primary = need(cfg, "signal", "primary_layer")
    entry_primary = need(cfg, "execution", "entry_primary")
    tier = need(cfg, "cost", "default_slippage_tier_bps")
    net_gt = need(cfg, "criteria", "net_expectancy_bps_gt")
    gross_gte = need(cfg, "criteria", "gross_expectancy_bps_gte")
    cov_gte = need(cfg, "criteria", "cost_coverage_multiple_gte")
    t_gte = need(cfg, "criteria", "clustered_t_gte")
    ci_gt = need(cfg, "criteria", "fallback_bootstrap_ci_lower_gt")
    B = need(cfg, "criteria", "bootstrap", "B")
    block = need(cfg, "criteria", "bootstrap", "block")
    seed = need(cfg, "criteria", "bootstrap", "seed")
    alpha = need(cfg, "criteria", "bootstrap", "alpha")
    rc_required = need(cfg, "criteria", "random_control", "required")
    rc_reuse_t = need(cfg, "criteria", "random_control", "use_criteria_clustered_t")
    if rc_reuse_t:
        rc_t_gte = t_gte
    else:
        rc_t_gte = need(cfg, "criteria", "random_control", "daily_diff_clustered_t_gte")
    buyable_gte = need(cfg, "criteria", "buyable_subset", "net_expectancy_bps_gte")
    pit_same = need(cfg, "criteria", "pit_layer_same_direction")
    requires_all = need(cfg, "gate", "requires_all")
    if not requires_all:
        need(cfg, "gate", "min_pass_count")
    gate_pass = need(cfg, "gate", "pass")
    gate_fail = need(cfg, "gate", "fail")
    single_source = need(cfg, "known_limitations", "single_source")

    df = pd.read_parquet(events_path)
    required_cols = {"trade_date", "layer", "slippage_tier_bps", "entry_variant",
                     "gross_bps", "cost_bps", "net_bps", "buyable", "c2c"}
    missing = required_cols - set(df.columns)
    if missing:
        print("[ABORT] 事件表缺列：%s" % sorted(missing))
        return 3

    def pick(layer):
        return df[(df["layer"] == layer)
                  & (df["slippage_tier_bps"] == tier)
                  & (df["entry_variant"] == entry_primary)]

    main_df = pick(primary)
    if main_df.empty:
        print("[ABORT] 主口径无事件（layer=%s tier=%s entry=%s）" % (primary, tier, entry_primary))
        return 3

    net = float(main_df["net_bps"].mean())
    gross = float(main_df["gross_bps"].mean())
    cost = float(main_df["cost_bps"].mean())
    coverage = gross / cost if cost > 0 else float("nan")
    daily = main_df.groupby("trade_date")["net_bps"].mean().sort_index()
    t_stat, n_days = clustered_t(daily.values)
    ci_lo, ci_hi = block_bootstrap_ci(daily.values, B, block, seed, alpha)

    buyable_df = main_df[main_df["buyable"]]
    buyable_net = float(buyable_df["net_bps"].mean()) if len(buyable_df) else float("nan")
    buyable_n = len(buyable_df)
    excluded_n = len(main_df) - buyable_n

    rc_df = pick("random_control")
    rc_daily = rc_df.groupby("trade_date")["net_bps"].mean().sort_index() if len(rc_df) else pd.Series(dtype=float)
    diff = (daily - rc_daily).dropna()
    rc_t, rc_n_days = clustered_t(diff.values) if len(diff) else (float("nan"), 0)
    rc_net = float(rc_df["net_bps"].mean()) if len(rc_df) else float("nan")

    pit_df = pick("pit_t_minus_1")
    pit_net = float(pit_df["net_bps"].mean()) if len(pit_df) else float("nan")

    g1 = net > net_gt
    g2 = (gross >= gross_gte) and (coverage >= cov_gte)
    g3 = (t_stat >= t_gte) or (not np.isnan(ci_lo) and ci_lo > ci_gt)
    g4 = (rc_t >= rc_t_gte) if rc_required else True
    g5 = (not np.isnan(buyable_net)) and (buyable_net >= buyable_gte)
    if pit_same:
        g6 = (not np.isnan(pit_net)) and (pit_net > 0) == (net > 0)
    else:
        g6 = True
    gates = [g1, g2, g3, g4, g5, g6]
    if requires_all:
        go = all(gates)
    else:
        go = sum(gates) >= need(cfg, "gate", "min_pass_count")
    verdict = "GO" if go else "NO-GO"

    skew = float(main_df["net_bps"].skew()) if len(main_df) > 2 else float("nan")
    worst = float(main_df["net_bps"].min())
    consec = max_consecutive_losses(main_df.sort_values("trade_date")["net_bps"].values)
    c2c_bps = float(main_df["c2c"].mean() * 10000)

    tier_rows = []
    for tval in sorted(df["slippage_tier_bps"].unique()):
        sub = df[(df["layer"] == primary) & (df["entry_variant"] == entry_primary)
                 & (df["slippage_tier_bps"] == tval)]
        tier_rows.append((int(tval), len(sub), float(sub["net_bps"].mean()), float(sub["cost_bps"].mean())))
    variant_rows = []
    for var in sorted(df["entry_variant"].unique()):
        sub = df[(df["layer"] == primary) & (df["entry_variant"] == var)
                 & (df["slippage_tier_bps"] == tier)]
        variant_rows.append((var, len(sub), float(sub["net_bps"].mean())))
    yearly_rows = []
    for yr, sub in main_df.assign(_yr=main_df["trade_date"].astype(str).str[:4]).groupby("_yr"):
        yearly_rows.append((yr, len(sub), float(sub["net_bps"].mean())))

    date_suffix = args.date or pd.Timestamp.now().strftime("%Y%m%d")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / ("裁决报告_%s.md" % date_suffix)

    L = []
    L.append("# P24 麻雀战法基线裁决报告（%s）" % date_suffix)
    L.append("")
    L.append("## 结论：%s —— %s" % (verdict, gate_pass if go else gate_fail))
    L.append("")
    L.append("**口径**：`%s` 层 / `%s` 买入 / 滑点档 %s bps / 单笔等权 / %s 年 / 仅 astock 主源"
             % (primary, entry_primary, tier, year))
    L.append("")
    L.append("| 门 | 阈值（yaml） | 实测 | 结果 |")
    L.append("|---|---|---|---|")
    L.append("| 1 净期望 | > %s bps | %s bps（n=%d） | %s |" % (fmt(net_gt), fmt(net), len(main_df), "PASS" if g1 else "FAIL"))
    L.append("| 2 毛期望与成本覆盖 | 毛 ≥ %s bps 且覆盖 ≥ %s | 毛 %s / 覆盖 %s / 均成本 %s | %s |"
             % (fmt(gross_gte), fmt(cov_gte), fmt(gross), fmt(coverage), fmt(cost), "PASS" if g2 else "FAIL"))
    L.append("| 3 显著性 | 聚类 t ≥ %s 或 bootstrap 下界 > %s | t=%s（n_days=%d）/ CI[%s, %s] | %s |"
             % (fmt(t_gte), fmt(ci_gt), fmt(t_stat), n_days, fmt(ci_lo), fmt(ci_hi), "PASS" if g3 else "FAIL"))
    L.append("| 4 随机对照优势 | 逐日差聚类 t ≥ %s | t=%s（n_days=%d）；对照净 %s bps | %s |"
             % (fmt(rc_t_gte), fmt(rc_t), rc_n_days, fmt(rc_net), "PASS" if g4 else "FAIL"))
    L.append("| 5 可买样本 | 净期望 ≥ %s bps | %s bps（n=%d，剔除 %d） | %s |"
             % (fmt(buyable_gte), fmt(buyable_net), buyable_n, excluded_n, "PASS" if g5 else "FAIL"))
    L.append("| 6 纯 PIT 对照同向 | 与主口径同号 | pit 层净 %s bps | %s |"
             % (fmt(pit_net), "PASS" if g6 else "FAIL"))
    L.append("")
    L.append("判据来源：`%s`（sha256:%s，锁定 %s）。脚本内无任何硬编码阈值。"
             % (crit_path.name, sha, need(cfg, "meta", "locked_at")))
    L.append("")
    L.append("## 一、必报但不过线的量（report_only）")
    L.append("")
    L.append("- 净期望偏度 = %s（负值 = 左尾更厚，小赚多次、一次大亏）" % fmt(skew, 3))
    L.append("- 最大单笔净亏损 = %s bps" % fmt(worst))
    L.append("- 最长连亏（按交易日事件顺序）= %d 笔" % consec)
    L.append("- `close_T→close_{T+1}` 对照均值 = %s bps（**仅展示，不作裁决口径**）" % fmt(c2c_bps))
    L.append("")
    L.append("滑点三档（仅默认档参与裁决）：")
    L.append("")
    L.append("| 滑点成分 bps | 事件数 | 净期望 bps | 有效成本 bps |")
    L.append("|---|---|---|---|")
    for tval, n, m, c in tier_rows:
        L.append("| %d | %d | %s | %s |" % (tval, n, fmt(m), fmt(c)))
    L.append("")
    L.append("买入价口径对照（仅展示）：")
    L.append("")
    L.append("| entry_variant | 事件数 | 净期望 bps |")
    L.append("|---|---|---|")
    for var, n, m in variant_rows:
        L.append("| %s | %d | %s |" % (var, n, fmt(m)))
    L.append("")
    L.append("逐年（基线为单年，**不构成逐年稳健性证据**）：")
    L.append("")
    L.append("| 年 | 事件数 | 净期望 bps |")
    L.append("|---|---|---|")
    for yr, n, m in yearly_rows:
        L.append("| %s | %d | %s |" % (yr, n, fmt(m)))
    L.append("")
    L.append("## 二、口径核验与声明")
    L.append("")
    L.append("- **%s**" % single_source)
    L.append("- 交叉验证要求：%s" % need(cfg, "known_limitations", "cross_validation"))
    L.append("- 时点近似：%s" % need(cfg, "signal", "asof_note"))
    L.append("- 宇宙：PIT 逐日、`static_pool_forbidden=%s`；剔除 ST/北交所/科创/上市 <%s 日/停牌。"
             % (need(cfg, "data", "static_pool_forbidden"), need(cfg, "data", "min_listed_days")))
    L.append("- 只认预注册默认参数点：`only_default_params_count=%s`、`no_post_hoc_threshold_change=%s`；"
             "敏感性扫描仅展示。" % (need(cfg, "discipline", "only_default_params_count"),
                                    need(cfg, "discipline", "no_post_hoc_threshold_change")))
    L.append("- **GO 不自动生效**：%s" % gate_pass if go else "- 按预注册直接归档结题，不优化、不扫参。")
    L.append("")
    out_path.write_text("\n".join(L), encoding="utf-8")

    print("==== P24 VERDICT ====")
    print("gates=%s -> %s" % ("".join("P" if g else "F" for g in gates), verdict))
    print("net=%s bps gross=%s coverage=%s t=%s ci_lo=%s" % (fmt(net), fmt(gross), fmt(coverage), fmt(t_stat), fmt(ci_lo)))
    print("random_control_t=%s buyable_net=%s pit_net=%s" % (fmt(rc_t), fmt(buyable_net), fmt(pit_net)))
    print("report: %s" % out_path)
    return 0 if go else 2


if __name__ == "__main__":
    sys.exit(main())
