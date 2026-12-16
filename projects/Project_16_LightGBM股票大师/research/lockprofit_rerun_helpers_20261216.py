# coding: utf-8
"""item 57 修后峰值口径合并重跑：freeze 留痕与旧/新对照辅助。"""
import json
import os
from datetime import datetime

import lockprofit_common as lp

SPEC_A = "锁利机制A_账户级回撤闸预注册_20261215.md"
SPEC_B = "锁利机制B_分批止盈余仓保本预注册_20261215.md"


def prereg_sha(name):
    return lp.sha256(os.path.join(lp.PROJ, "specs", name))


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def seed_freeze(out_dir, mechanism, old_script, old_result_dir):
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "freeze.json")
    if os.path.isfile(path):
        return
    sha_a = prereg_sha(SPEC_A)
    sha_b = prereg_sha(SPEC_B)
    spec_name = SPEC_B if mechanism == "B" else SPEC_A
    spec_sha = sha_b if mechanism == "B" else sha_a
    payload = dict(
        frozen_prereg=dict(
            path=lp._display_path(os.path.join(lp.PROJ, "specs", spec_name)),
            sha256=spec_sha,
        ),
        frozen_prereg_b=dict(
            path=lp._display_path(os.path.join(lp.PROJ, "specs", SPEC_B)),
            sha256=sha_b,
        ),
        copy_verification=dict(
            mechanism_a_sha256=sha_a,
            mechanism_b_sha256=sha_b,
            ident="prereg files verified on disk at rerun start",
        ),
        predecessor=dict(
            results_dir=lp._display_path(old_result_dir),
            script=dict(
                path=lp._display_path(os.path.join(lp.HERE, old_script)),
                sha256=lp.sha256(os.path.join(lp.HERE, old_script)),
            ),
            freeze=dict(
                path=lp._display_path(os.path.join(old_result_dir, "freeze.json")),
                sha256=lp.sha256(os.path.join(old_result_dir, "freeze.json")),
            ),
        ),
        rerun=dict(
            date="2026-12-16",
            mechanism=mechanism,
            scope=(
                "combined_rerun: item56 peak persistence mapped to daily A "
                "caliber + suspend_next empty-string defect fix"
            ),
            changed=[
                "peak persistence: daily A caliber made explicit in new 51-arm "
                "runner; A/B engine already used age>=2 post-close peak",
                "suspend_next == '' treated as not suspended (old 51-arm grid "
                "treated '' as suspended)",
                "new output directories; old frozen results untouched",
            ],
            unchanged=[
                "A/B preregistered arms, thresholds, criteria, Holm family, "
                "pool windows and costs",
                "g2 -> ens -> v1x serial pool order",
                "lockprofit_common.py mechanism engine SHA unchanged",
                "old anchor scripts and old frozen results untouched",
            ],
            attribution_note=(
                "差异为峰值持久化日线映射与 suspend 空串缺陷修正的合并结果，"
                "不得单独归因于 item 56。"
            ),
            deployment_status="research_only_not_deployed",
        ),
    )
    lp.write_json(path, payload)


def _old_path(old_result_dir, filename):
    return os.path.join(old_result_dir, filename)


def write_comparison(out_dir, mechanism, old_result_dir, pools):
    old_analysis = read_json(_old_path(old_result_dir, "analysis.json"))
    new_analysis = read_json(os.path.join(out_dir, "analysis.json"))
    old_rows = {(r["pool"], r["arm"]): r for r in old_analysis["rows"]}
    new_rows = {(r["pool"], r["arm"]): r for r in new_analysis["rows"]}
    old_verdict = {
        (v["pool"], v["arm"]): v["verdict"] for v in old_analysis["verdicts"]
    }
    new_verdict = {
        (v["pool"], v["arm"]): v["verdict"] for v in new_analysis["verdicts"]
    }
    rows, identical = [], True
    for pool in pools:
        for arm in sorted(
            key[1] for key in new_rows if key[0] == pool
        ):
            key = (pool, arm)
            old_row, new_row = old_rows[key], new_rows[key]
            metrics = (
                "n", "mean_d", "t", "p", "mean_d_seg_all",
                "mean_d_seg_test", "mean_dd_seg_all",
                "worst_dd_seg_all", "consistency_test",
                "worst_underperformance_test",
            )
            diff = {}
            for metric in metrics:
                old_value = old_row.get(metric)
                new_value = new_row.get(metric)
                if isinstance(old_value, (int, float)) and isinstance(
                    new_value, (int, float)
                ):
                    delta = float(new_value) - float(old_value)
                    diff[metric] = delta
                    if abs(delta) > 1e-9:
                        identical = False
                elif old_value != new_value:
                    diff[metric] = dict(old=old_value, new=new_value)
                    identical = False
            same_verdict = old_verdict[key] == new_verdict[key]
            identical = identical and same_verdict
            embed = (
                "pool", "arm", "family", "primary", "descriptive", "n",
                "test_pair_n", "mean_d", "t", "p", "ci", "d_seg_all",
                "dd_seg_all", "mean_d_seg_all", "mean_d_seg_test",
                "mean_dd_seg_all", "worst_dd_seg_all", "consistency_test",
                "positive_test", "worst_underperformance_test",
                "slip002_mean_d_seg",
            )
            old_brief = {name: old_row.get(name) for name in embed}
            new_brief = {name: new_row.get(name) for name in embed}
            rows.append(dict(
                pool=pool, arm=arm,
                old_verdict=old_verdict[key],
                new_verdict=new_verdict[key],
                diff=diff,
                old=old_brief, new=new_brief,
            ))
    payload = dict(
        generated=datetime.now().isoformat(timespec="seconds"),
        mechanism=mechanism,
        old_results=lp._display_path(old_result_dir),
        scope="%d 行（A/B 池内全部臂）" % len(rows),
        **{"identical_within_1e-9": bool(identical)},
        interpretation=(
            "若逐项一致，则为修后口径下的复现性验证，不是新的参数结论。"
            if identical else
            "存在差异；差异为合并口径重跑的差异，不得单独归因于 item 56。"
        ),
        rows=rows,
    )
    lp.write_json(os.path.join(out_dir, "compare_old_vs_new.json"), payload)
    lines = [
        "# item 57 机制 %s · 旧/新重跑对照" % mechanism,
        "",
        "> 与 %s 逐臂比较；容差 1e-9。" % lp._display_path(old_result_dir),
        "> 旧/新一致：**%s**" % ("是（复现性验证）" if identical else "否"),
        "",
        "| 池 | 臂 | 旧判定 | 新判定 | Δmean_d | Δt | Δtest段收益 |",
        "|---|---|---|---|---:|---:|---:|",
    ]
    for row in rows:
        diff = row["diff"]
        lines.append(
            "| %s | %s | %s | %s | %+.2e | %+.2e | %+.2e |"
            % (
                row["pool"], row["arm"], row["old_verdict"],
                row["new_verdict"], diff.get("mean_d", 0.0),
                diff.get("t", 0.0), diff.get("mean_d_seg_test", 0.0),
            )
        )
    with open(
        os.path.join(out_dir, "compare_old_vs_new.md"),
        "w", encoding="utf-8",
    ) as handle:
        handle.write("\n".join(lines) + "\n")
    return payload


def finalize_analysis(out_dir, mechanism, pools):
    path = os.path.join(out_dir, "analysis.json")
    analysis = read_json(path)
    analysis["combined_rerun"] = dict(
        date="2026-12-16",
        scope=(
            "peak persistence daily A mapping + suspend_next empty-string "
            "defect fix"
        ),
        attribution_note=(
            "差异为合并口径重跑结果，不得单独归因于 item 56；"
            "若与旧结果一致，仅作复现性验证。"
        ),
        not_deployed=True,
    )
    analysis["data_limits"] = [
        "test 5 段已被历史研究使用，不是干净 OOS；PASS 仅进入另立预注册的纸面前向。",
        "单一 astock 数据源。",
        "峰值口径为日线 A 口径：age>=2 的 high 收盘后并入、次日可用；非 tick 级盘中映射。",
        "suspend_next == '' 按不停牌；本次为峰值映射 + suspend 缺陷修正的合并重跑。",
        "机制引擎与旧锚点引擎口径不同，数字不可跨引擎相减。",
    ]
    lp.write_json(path, analysis)
    lp.write_verdict(out_dir, analysis)
    return analysis
