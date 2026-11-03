# -*- coding: utf-8 -*-
"""用最新数据日（2026-11-02）特征重算 G2 候选 F2/F5，量化 10-23 陈旧快照的影响。

口径与 scripts/staleness_recheck_20261102.py 一致：只重算 F2/F5，F1/F3/F4/F6 沿用候选 CSV。
评分函数复刻 review_full.score_f2 / score_f5（deploy_predict_g2 经 scorecard_real 调用同源）。
快照来自临时目录（build_g2_daily.py --out），生产 parquet / selections 未改写。
"""
import os
import sys

import numpy as np
import pandas as pd

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLD = os.path.join(PROJ, "data_live", "g2_latest_features.parquet")
NEW = os.path.join(os.environ["TEMP"], "g2tmp_20261103", "snap_20261102.parquet")
CSV = os.path.join(PROJ, "data", "selections", "g2", "20261102_g2_top10.csv")


def score_f2(net_inflow, liangbi):
    if np.isnan(net_inflow):
        return 5.0
    if net_inflow > 5e7 and (liangbi > 2.5 if not np.isnan(liangbi) else False):
        return 10.0
    if net_inflow > 1e7 and (liangbi > 1.5 if not np.isnan(liangbi) else False):
        return 8.0
    if net_inflow > 0:
        return 6.0
    if not np.isnan(liangbi) and liangbi >= 2:
        return 5.0
    if net_inflow <= -1e8:
        return 1.0
    return 2.0


def score_f5(industry_pct):
    if np.isnan(industry_pct):
        return 5.0
    if industry_pct > 3:
        return 10.0
    if industry_pct > 1.5:
        return 8.0
    if industry_pct > 0:
        return 5.0
    if industry_pct > -1:
        return 4.0
    return 2.0


def main():
    old = pd.read_parquet(OLD).set_index("ts_code")
    new = pd.read_parquet(NEW).set_index("ts_code")
    cand = pd.read_csv(CSV, encoding="utf-8-sig")
    w = {"F1": 2.5, "F2": 2.0, "F3": 2.0, "F4": 1.5, "F5": 1.0, "F6": 1.0}
    rows = []
    for _, r in cand.iterrows():
        c = r["ts_code"]
        f1, f3, f4, f6 = r["SC_F1"], r["SC_F3"], r["SC_F4"], r["SC_F6"]
        base = r["total_new"]
        o_mf = float(old.loc[c, "mf_main_net"]) * 1e4 if c in old.index else float("nan")
        o_ind = float(old.loc[c, "ind_pct_ths"]) if c in old.index else float("nan")
        o_vr = float(old.loc[c, "volume_ratio"]) if c in old.index else float("nan")
        n_mf = float(new.loc[c, "mf_main_net"]) * 1e4 if c in new.index else float("nan")
        n_ind = float(new.loc[c, "ind_pct_ths"]) if c in new.index else float("nan")
        n_vr = float(new.loc[c, "volume_ratio"]) if c in new.index else float("nan")
        chk_f2, chk_f5 = score_f2(o_mf, o_vr), score_f5(o_ind)
        new_f2, new_f5 = score_f2(n_mf, n_vr), score_f5(n_ind)
        replay = (w["F1"] * f1 + w["F2"] * chk_f2 + w["F3"] * f3
                  + w["F4"] * f4 + w["F5"] * chk_f5 + w["F6"] * f6)
        ntot = (w["F1"] * f1 + w["F2"] * new_f2 + w["F3"] * f3
                + w["F4"] * f4 + w["F5"] * new_f5 + w["F6"] * f6)
        rows.append({
            "code": c, "prob": r["prob"], "base_total": base,
            "replay_total": round(replay, 1), "SC_F2_csv": r["SC_F2"], "SC_F5_csv": r["SC_F5"],
            "replay_ok": (abs(chk_f2 - r["SC_F2"]) < 1e-9 and abs(chk_f5 - r["SC_F5"]) < 1e-9
                          and abs(replay - base) < 1e-6),
            "mf_1023_yi": round(o_mf / 1e8, 2), "mf_1102_yi": round(n_mf / 1e8, 2),
            "ind_1023": round(o_ind, 2), "ind_1102": round(n_ind, 2),
            "vr_1023": round(o_vr, 2), "vr_1102": round(n_vr, 2),
            "new_F2": new_f2, "new_F5": new_f5, "new_total": round(ntot, 1),
            "pass60_new": bool(ntot >= 60.0), "delta": round(ntot - base, 1),
        })
    out = pd.DataFrame(rows)
    pd.set_option("display.width", 240)
    print(out.to_string(index=False))
    print()
    print("评分卡回放校验（replay_ok 全 True 才说明与生产同口径）:", bool(out["replay_ok"].all()))
    print("用 11-02 特征重算后过 60 红线的候选数: %d / %d" % (int(out["pass60_new"].sum()), len(out)))


if __name__ == "__main__":
    main()
