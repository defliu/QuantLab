# coding: utf-8
"""item 57 机制 B：分批止盈 + 余仓保本 · 修后峰值口径合并重跑入口。"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import lockprofit_common as lp
import lockprofit_partial_tp_20261215 as old_runner
import lockprofit_rerun_helpers_20261216 as helper

MECHANISM = "B"
OUT_DIR = lp.worktree_file(
    "results", "lockprofit_partial_tp_peakpersist_20261216"
)
OLD_DIR = lp.worktree_file("results", "lockprofit_partial_tp_20261215")
PREREG = helper.SPEC_B
OLD_SCRIPT = "lockprofit_partial_tp_20261215.py"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pool", choices=list(lp.POOLS), action="append")
    parser.add_argument("--analyze-only", action="store_true")
    args = parser.parse_args()
    pools = args.pool or ["g2", "ens", "v1x"]
    if pools != [pool for pool in ("g2", "ens", "v1x") if pool in pools]:
        raise SystemExit("池必须按 g2 -> ens -> v1x 串行")
    helper.seed_freeze(OUT_DIR, MECHANISM, OLD_SCRIPT, OLD_DIR)
    lp.write_freeze(
        OUT_DIR, MECHANISM, "锁利机制B_分批止盈余仓保本_修后峰值合并重跑",
        os.path.abspath(__file__), PREREG,
    )
    if not args.analyze_only:
        for pool in pools:
            passed = lp.run_pool_grid(
                OUT_DIR, pool, MECHANISM, old_runner.arm_specs(),
            )
            if not passed:
                raise SystemExit("%s 新引擎自检/桥接门禁失败，停手" % pool)
        lp.analyze_mechanism(OUT_DIR, MECHANISM, pools)
    helper.finalize_analysis(OUT_DIR, MECHANISM, pools)
    helper.write_comparison(OUT_DIR, MECHANISM, OLD_DIR, pools)
    print("B rerun complete:", OUT_DIR, flush=True)


if __name__ == "__main__":
    main()
