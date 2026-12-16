# coding: utf-8
"""item 57 机制 B：分批止盈 + 余仓保本（冻结预注册执行入口）。"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import lockprofit_common as lp

MECHANISM = "B"
OUT_DIR = lp.worktree_file("results", "lockprofit_partial_tp_20261215")
PREREG = "锁利机制B_分批止盈余仓保本预注册_20261215.md"


def arm_specs():
    rows = []
    for pct in (3, 5, 8):
        for rem in ("B", "N", "T"):
            name = "P%d%s" % (pct, rem)
            rows.append((name, dict(
                family="primary", primary=True, descriptive=False,
                cfg=dict(mode="partial", x=pct / 100.0, rem=rem),
            )))
    rows.extend([
        ("P3T20", dict(
            family="descriptive", primary=False, descriptive=True,
            cfg=dict(mode="partial", x=0.03, rem="T20"),
        )),
        ("P12B", dict(
            family="descriptive", primary=False, descriptive=True,
            cfg=dict(mode="partial", x=0.12, rem="B"),
        )),
        ("P100T", dict(
            family="validation", primary=False, descriptive=False,
            validation_only=True,
            cfg=dict(mode="partial", x=1.0, rem="T"),
        )),
    ])
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pool", choices=list(lp.POOLS), action="append")
    parser.add_argument("--analyze-only", action="store_true")
    args = parser.parse_args()
    pools = args.pool or ["g2", "ens", "v1x"]
    if pools != [pool for pool in ("g2", "ens", "v1x") if pool in pools]:
        raise SystemExit("池必须按 g2 -> ens -> v1x 串行")
    lp.write_freeze(
        OUT_DIR, MECHANISM, "锁利机制B_分批止盈余仓保本",
        os.path.abspath(__file__), PREREG,
    )
    if not args.analyze_only:
        for pool in pools:
            passed = lp.run_pool_grid(
                OUT_DIR, pool, MECHANISM, arm_specs(),
            )
            if not passed:
                raise SystemExit("%s 新引擎自检/桥接门禁失败，停手" % pool)
    lp.analyze_mechanism(OUT_DIR, MECHANISM, pools)
    print("B complete:", OUT_DIR, flush=True)


if __name__ == "__main__":
    main()
