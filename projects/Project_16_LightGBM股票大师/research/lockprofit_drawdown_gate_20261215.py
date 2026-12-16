# coding: utf-8
"""item 57 机制 A：账户级回撤闸（冻结预注册执行入口）。"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import lockprofit_common as lp

MECHANISM = "A"
OUT_DIR = lp.worktree_file("results", "lockprofit_drawdown_gate_20261215")
PREREG = "锁利机制A_账户级回撤闸预注册_20261215.md"


def arm_specs():
    rows = []
    for pct in (2, 3, 5):
        for days in (3, 5, 10):
            name = "G%dK%d" % (pct, days)
            rows.append((name, dict(
                family="primary", primary=True, descriptive=False,
                cfg=dict(mode="gate", x=pct / 100.0, k=days),
            )))
    rows.extend([
        ("G2K20", dict(
            family="descriptive", primary=False, descriptive=True,
            cfg=dict(mode="gate", x=0.02, k=20),
        )),
        ("G8K5", dict(
            family="descriptive", primary=False, descriptive=True,
            cfg=dict(mode="gate", x=0.08, k=5),
        )),
        ("G2K0", dict(
            family="validation", primary=False, descriptive=False,
            validation_only=True,
            cfg=dict(mode="gate", x=0.02, k=0),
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
        OUT_DIR, MECHANISM, "锁利机制A_账户级回撤闸",
        os.path.abspath(__file__), PREREG,
    )
    if not args.analyze_only:
        if "g2" in pools:
            ok, _ = lp.legacy_anchor(OUT_DIR)
            if not ok:
                raise SystemExit("旧锚点门禁失败，停手")
        for pool in pools:
            passed = lp.run_pool_grid(
                OUT_DIR, pool, MECHANISM, arm_specs(),
            )
            if not passed:
                raise SystemExit("%s 新引擎自检/桥接门禁失败，停手" % pool)
    lp.analyze_mechanism(OUT_DIR, MECHANISM, pools)
    print("A complete:", OUT_DIR, flush=True)


if __name__ == "__main__":
    main()
