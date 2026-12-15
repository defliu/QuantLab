# coding: utf-8
"""item 57 非判定性补充：slip=0.0005（0.05%）三档费用口径敏感性。"""
import argparse
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import numpy as np

import lockprofit_common as lp
import lockprofit_drawdown_gate_20261215 as mech_a
import lockprofit_partial_tp_20261215 as mech_b


SLIP = 0.0005


def summarize_arm(base, arm_result, spec):
    keys, differences = lp.pair_common(base, arm_result)
    d_seg = []
    dd_seg = []
    d_seg_test = []
    for name, _, _, _ in lp.SEGMENTS:
        base_seg = base["segments"][name]
        arm_seg = arm_result["segments"][name]
        delta = float(arm_seg["total_return"] - base_seg["total_return"])
        d_seg.append(delta)
        dd_seg.append(float(arm_seg["max_drawdown"] - base_seg["max_drawdown"]))
        if name in lp.TEST_SEGS:
            d_seg_test.append(delta)
    return dict(
        primary=bool(spec.get("primary")),
        descriptive=bool(spec.get("descriptive")),
        cfg=spec["cfg"],
        n=len(differences),
        mean_d=float(np.mean(differences)) if differences else None,
        t=float(lp.t_stat(differences)),
        p=float(lp.paired_p_value(differences)),
        d_seg=d_seg,
        dd_seg=dd_seg,
        d_seg_test=d_seg_test,
        mean_d_seg_all=float(np.mean(d_seg)),
        mean_d_seg_test=float(np.mean(d_seg_test)),
        mean_dd_seg_all=float(np.mean(dd_seg)),
        worst_dd_seg_all=float(np.max(dd_seg)),
        consistency_test=int(sum(value > 0 for value in d_seg_test)),
        positive_test=int(sum(
            arm_result["segments"][name]["total_return"] > 0
            for name in lp.TEST_SEGS
        )),
        worst_underperformance_test=float(min(d_seg_test)),
        segment_returns={
            name: dict(
                b0=float(base["segments"][name]["total_return"]),
                arm=float(arm_result["segments"][name]["total_return"]),
                b0_max_drawdown=float(base["segments"][name]["max_drawdown"]),
                arm_max_drawdown=float(arm_result["segments"][name]["max_drawdown"]),
            )
            for name, _, _, _ in lp.SEGMENTS
        },
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mechanism", choices=["A", "B"], required=True)
    args = parser.parse_args()
    if args.mechanism == "A":
        module = mech_a
        out_dir = lp.worktree_file("results", "lockprofit_drawdown_gate_20261215")
    else:
        module = mech_b
        out_dir = lp.worktree_file("results", "lockprofit_partial_tp_20261215")
    specs = module.arm_specs()
    payload = dict(
        mechanism=args.mechanism,
        generated=datetime.now().isoformat(timespec="seconds"),
        role="non_adjudicative_sensitivity",
        slip=SLIP,
        note=(
            "补充 handoff 要求的 0.05%/0.1%/0.2% 三档费用；"
            "0.1%/0.2% 为冻结预注册判定口径，本文件仅列 0.05% 描述性敏感性，"
            "不参与 verdict、Holm 家族或任何可行性判定。"
        ),
        hashes=dict(
            script=lp.sha256(os.path.abspath(__file__)),
            common_script=lp.sha256(os.path.join(HERE, "lockprofit_common.py")),
        ),
        pools={},
    )
    for pool in ("g2", "ens", "v1x"):
        _, dates, per_day, _, maps = lp.load_cache(pool)
        close_map = lp.load_close_map(dates, per_day)
        base = lp.run_pool_new(
            pool, dates, per_day, maps, close_map,
            slip=SLIP, cfg=dict(mode="baseline"),
        )
        arms = {}
        for arm, spec in specs:
            if spec.get("validation_only"):
                continue
            arm_result = lp.run_pool_new(
                pool, dates, per_day, maps, close_map,
                slip=SLIP, cfg=spec["cfg"],
            )
            arms[arm] = summarize_arm(base, arm_result, spec)
            print("[%s][%s] %s done" % (args.mechanism, pool, arm), flush=True)
        payload["pools"][pool] = dict(
            b0_segments={
                name: dict(
                    total_return=float(base["segments"][name]["total_return"]),
                    max_drawdown=float(base["segments"][name]["max_drawdown"]),
                )
                for name, _, _, _ in lp.SEGMENTS
            },
            arms=arms,
        )
    path = os.path.join(out_dir, "slip0005_sensitivity.json")
    lp.write_json(path, payload)
    print("wrote", path, flush=True)


if __name__ == "__main__":
    main()
