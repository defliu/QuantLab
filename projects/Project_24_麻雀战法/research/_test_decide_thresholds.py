# -*- coding: utf-8 -*-
"""P24 decide.py 离线回归：证明阈值全部来自 yaml + 六道门分支矩阵 + 报告声明。

运行：D:/Python311/python.exe research/_test_decide_thresholds.py
纪律：全部在临时目录做，不碰生产 config/yaml、不碰生产 results。
"""
import copy
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import decide

PROJECT = Path(__file__).resolve().parents[1]
PROD_CFG = PROJECT / "config" / "falsification_criteria.yaml"
N_DAYS = 50
EVENTS_PER_DAY = 5
BASE_DATE = pd.Timestamp("2024-01-02")


def base_cfg():
    with open(PROD_CFG, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def make_events(main_net=40.0, buyable_net=None, rc_net=0.0, pit_net=30.0,
                main_jitter=1.0, rc_jitter=0.5):
    rng = np.random.default_rng(7)
    dates = [d.strftime("%Y%m%d") for d in pd.bdate_range(BASE_DATE, periods=N_DAYS)]
    rows = []

    def add(layer, tier, variant, net, buyable=True):
        for dt in dates:
            for i in range(EVENTS_PER_DAY):
                v = net + rng.normal(0, main_jitter if layer != "random_control" else rc_jitter)
                rows.append(dict(
                    trade_date=dt, ts_code="%06d.SZ" % (i + 1), layer=layer,
                    slippage_tier_bps=tier, entry_variant=variant,
                    gross_bps=v + 20.4, cost_bps=20.4, net_bps=v,
                    buyable=buyable, exit_reason="CLOSE_DEADLINE",
                    gap_ret=0.001, intraday_ret=0.0, total_ret=0.001, c2c=0.002,
                ))

    add("proxy_t_close", 10, "tail_vwap_proxy", main_net, buyable=True)
    if buyable_net is not None:
        # 覆盖：让 buyable 子集净期望单独可控（非 buyable 事件反向配平）
        df = pd.DataFrame(rows)
        mask = (df["layer"] == "proxy_t_close") & (df["entry_variant"] == "tail_vwap_proxy")
        idx = df[mask].index
        half = len(idx) // 2
        df.loc[idx[:half], "net_bps"] = buyable_net
        df.loc[idx[:half], "buyable"] = True
        df.loc[idx[half:], "net_bps"] = 2 * main_net - buyable_net
        df.loc[idx[half:], "buyable"] = False
        rows = df.to_dict("records")
    add("random_control", 10, "tail_vwap_proxy", rc_net)
    add("pit_t_minus_1", 10, "tail_vwap_proxy", pit_net)
    # 仅展示档：极差但不参与裁决
    add("proxy_t_close", 0, "tail_vwap_proxy", -500.0)
    add("proxy_t_close", 20, "tail_vwap_proxy", -500.0)
    add("proxy_t_close", 10, "close", -500.0)
    return pd.DataFrame(rows)


def run(cfg, df, tmp, tag):
    cfg_path = Path(tmp) / ("cfg_%s.yaml" % tag)
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    ev_path = Path(tmp) / "baseline_events_2024.parquet"
    df.to_parquet(ev_path, index=False)
    out_dir = Path(tmp) / ("out_%s" % tag)
    out_dir.mkdir(exist_ok=True)
    rc = decide.main(["--criteria", str(cfg_path), "--events", str(ev_path),
                      "--out-dir", str(out_dir), "--date", "20261108"])
    rep = (out_dir / "裁决报告_20261108.md").read_text(encoding="utf-8")
    return rc, rep


def check(name, cond, results):
    results.append((name, bool(cond)))
    print("[%s] %s" % ("PASS" if cond else "FAIL", name))


def main():
    results = []
    tmp = tempfile.mkdtemp(prefix="p24_decide_test_")
    try:
        # T1 全门通过 -> GO
        cfg = base_cfg()
        rc, rep = run(cfg, make_events(), tmp, "t1")
        check("T1 GO 且 rc=0", rc == 0 and "结论：GO" in rep, results)
        check("T1 六门全 PASS", rep.count("| PASS |") >= 6, results)

        # T2 净期望为负 -> 门1 FAIL
        rc, rep = run(base_cfg(), make_events(main_net=-10.0, rc_net=-20.0, pit_net=-5.0), tmp, "t2")
        check("T2 NO-GO 且 rc=2", rc == 2 and "结论：NO-GO" in rep, results)
        check("T2 门1 FAIL", "| 1 净期望" in rep and "FAIL" in rep.split("| 1 净期望")[1].split("\n")[0], results)

        # T3 只改 yaml 的 net_expectancy_bps_gt -> 同一份数据由 GO 变 NO-GO
        cfg = base_cfg()
        cfg["criteria"]["net_expectancy_bps_gt"] = 1000.0
        rc, rep = run(cfg, make_events(), tmp, "t3")
        check("T3 阈值改大后 NO-GO（零硬编码）", rc == 2 and "结论：NO-GO" in rep, results)

        # T4 只改显著性与 bootstrap 门槛 -> 门3 FAIL
        cfg = base_cfg()
        cfg["criteria"]["clustered_t_gte"] = 1000.0
        cfg["criteria"]["fallback_bootstrap_ci_lower_gt"] = 1000.0
        rc, rep = run(cfg, make_events(), tmp, "t4")
        check("T4 显著性门槛改大后 NO-GO", rc == 2, results)
        check("T4 门3 FAIL", "FAIL" in rep.split("| 3 显著性")[1].split("\n")[0], results)

        # T5 buyable 子集为负 -> 门5 FAIL（全样本仍为正）
        rc, rep = run(base_cfg(), make_events(main_net=40.0, buyable_net=-20.0), tmp, "t5")
        check("T5 可买样本转负 -> NO-GO", rc == 2, results)
        check("T5 门5 FAIL", "FAIL" in rep.split("| 5 可买样本")[1].split("\n")[0], results)

        # T6 随机对照更强 -> 逐日差为负 -> 门4 FAIL
        rc, rep = run(base_cfg(), make_events(main_net=10.0, rc_net=50.0, pit_net=8.0), tmp, "t6")
        check("T6 随机对照优势消失 -> NO-GO", rc == 2, results)

        # T7 pit 层转负（主口径正）-> 门6 FAIL
        rc, rep = run(base_cfg(), make_events(pit_net=-30.0), tmp, "t7")
        check("T7 纯 PIT 层反向 -> NO-GO", rc == 2, results)
        check("T7 门6 FAIL", "FAIL" in rep.split("| 6 纯 PIT")[1].split("\n")[0], results)

        # T8 缺键即报错
        cfg = base_cfg()
        del cfg["criteria"]["cost_coverage_multiple_gte"]
        try:
            run(cfg, make_events(), tmp, "t8")
            ok = False
        except KeyError:
            ok = True
        check("T8 yaml 缺键抛 KeyError", ok, results)

        # T9 事件表不存在 -> rc=3
        cfg_path = Path(tmp) / "cfg_t9.yaml"
        cfg_path.write_text(yaml.safe_dump(base_cfg(), allow_unicode=True), encoding="utf-8")
        rc = decide.main(["--criteria", str(cfg_path),
                          "--events", str(Path(tmp) / "NOT_EXIST.parquet"),
                          "--out-dir", str(Path(tmp) / "out_t9"), "--date", "20261108"])
        check("T9 事件表缺失 rc=3", rc == 3, results)

        # T10 报告声明与判据溯源
        rc, rep = run(base_cfg(), make_events(), tmp, "t10")
        check("T10 单源声明", "单源结论（仅 astock）" in rep, results)
        check("T10 判据 sha256 溯源", "sha256:" in rep and "锁定" in rep, results)
        check("T10 零硬编码声明", "脚本内无任何硬编码阈值" in rep, results)

        # T11 非默认滑点档/买入价对照不参与裁决
        check("T11 展示档极差仍 GO", rc == 0, results)
        check("T11 滑点三档表", "| 滑点成分 bps |" in rep and "-500" in rep, results)
        check("T11 买入价对照表", "| entry_variant |" in rep and "close" in rep, results)

        # T12 report_only 量齐全
        for key in ["偏度", "最大单笔净亏损", "最长连亏", "逐年"]:
            check("T12 含 %s" % key, key in rep, results)

        # T13 GO 不自动生效
        check("T13 GO 须拍板", "GO 不自动生效" in rep or "须诚哥拍板" in rep, results)

        # T14 只认默认参数点纪律写入报告
        check("T14 纪律声明", "only_default_params_count=True" in rep and "no_post_hoc_threshold_change=True" in rep, results)

        # T15 生产 yaml 未被测试改写
        with open(PROD_CFG, "r", encoding="utf-8") as f:
            prod = yaml.safe_load(f)
        check("T15 生产 yaml 未被改", prod["criteria"]["net_expectancy_bps_gt"] == 0
              and prod["criteria"]["clustered_t_gte"] == 2.0, results)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    n_fail = sum(1 for _, ok in results if not ok)
    print("\n==== P24 decide regression: %d checks, %d failed ====" % (len(results), n_fail))
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
