# coding: utf-8
"""P0 备份轮转回归（2026-11-12）：refresh_panel_enh._rotate_panel_baks + 停机开关。

背景：每日 copy2 全量面板（~745MB）无轮转，09-29~11-09 堆 21 个 / 15.6GB，
D 盘余量 13G（97%）。修复 = 时间戳备份保留最近 BAK_KEEP=3 个，命名锚点永不删，
清理失败不影响刷新主流程；另给脚本补停机开关（AGENTS 硬规则）。

跑法：miniqmt venv python _test_panel_bak_rotation.py（纯文件系统桩，不碰生产数据）
"""
import os
import re
import shutil
import sys
import tempfile

PROJ = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJ)
import refresh_panel_enh as R  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}")


def mk(d, name):
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write("x")
    return p


def main():
    tmp = tempfile.mkdtemp(prefix="bakrot_")
    try:
        panel = os.path.join(tmp, "feature_panel_v3_enh.parquet")
        mk(tmp, os.path.basename(panel))

        # R1: 6 个时间戳备份 + 命名锚点 + 无关文件 → 删最旧 3，留最新 3 + 锚点 + 无关
        stamps = ["20260929_164324", "20260930_164337", "20261009_164422",
                  "20261012_164952", "20261102_174505", "20261109_174353"]
        for s in stamps:
            mk(tmp, os.path.basename(panel) + ".bak_" + s)
        anchor = mk(tmp, os.path.basename(panel) + ".bak_vintage0822_20260930")
        other = mk(tmp, "qmt_trade_log.csv.bak_hub_20261112")
        R._rotate_panel_baks(panel, keep=3)
        left = set(os.listdir(tmp))
        base = os.path.basename(panel)
        check("R1 删最旧3个", all((base + ".bak_" + s) not in left for s in stamps[:3]))
        check("R1 留最新3个", all((base + ".bak_" + s) in left for s in stamps[3:]))
        check("R1 命名锚点不删", os.path.basename(anchor) in left)
        check("R1 无关文件不删", os.path.basename(other) in left)

        # R2: 不足 keep 个 → 一个不删
        d2 = os.path.join(tmp, "r2"); os.makedirs(d2)
        p2 = os.path.join(d2, "feature_panel_v3_enh.parquet")
        mk(d2, os.path.basename(p2) + ".bak_20261101_002646")
        mk(d2, os.path.basename(p2) + ".bak_20261102_174505")
        R._rotate_panel_baks(p2, keep=3)
        check("R2 不足keep不删", len(os.listdir(d2)) == 2)

        # R3: 空目录无备份 → 不报错
        d3 = os.path.join(tmp, "r3"); os.makedirs(d3)
        p3 = os.path.join(d3, "feature_panel_v3_enh.parquet")
        R._rotate_panel_baks(p3, keep=3)
        check("R3 空目录无异常", os.listdir(d3) == [])

        # R4: os.remove 抛异常 → 吞掉不崩（fail-soft）
        d4 = os.path.join(tmp, "r4"); os.makedirs(d4)
        p4 = os.path.join(d4, "feature_panel_v3_enh.parquet")
        for s in ["20261001_000000", "20261002_000000", "20261003_000000", "20261004_000000"]:
            mk(d4, os.path.basename(p4) + ".bak_" + s)
        orig_remove = os.remove
        def boom(_):
            raise PermissionError("locked")
        os.remove = boom
        try:
            R._rotate_panel_baks(p4, keep=3)
            check("R4 删除失败不崩", True)
        except Exception:
            check("R4 删除失败不崩", False)
        finally:
            os.remove = orig_remove

        # R5: 各类命名锚点永不删（vintage / 纯日期 / caliber）
        d5 = os.path.join(tmp, "r5"); os.makedirs(d5)
        p5 = os.path.join(d5, "feature_panel_v3_enh.parquet")
        anchors5 = [".bak_vintage0822_20260930", ".bak_20261031", ".bak_caliber_fix"]
        for a in anchors5:
            mk(d5, os.path.basename(p5) + a)
        for s in ["20261001_000000", "20261002_000000", "20261003_000000", "20261004_000000"]:
            mk(d5, os.path.basename(p5) + ".bak_" + s)
        R._rotate_panel_baks(p5, keep=3)
        left5 = set(os.listdir(d5))
        check("R5 命名锚点全保留", all((os.path.basename(p5) + a) in left5 for a in anchors5))

        # R6: 同目录另一面板的备份不受影响（前缀精确匹配）
        d6 = os.path.join(tmp, "r6"); os.makedirs(d6)
        p6 = os.path.join(d6, "feature_panel_v3_enh.parquet")
        mk(d6, "feature_panel_v2.parquet.bak_20261001_000000")
        mk(d6, "feature_panel_v3_enh2.parquet.bak_20261001_000000")
        for s in ["20261001_000000", "20261002_000000", "20261003_000000", "20261004_000000"]:
            mk(d6, os.path.basename(p6) + ".bak_" + s)
        R._rotate_panel_baks(p6, keep=3)
        left6 = set(os.listdir(d6))
        check("R6 他面板备份不删", "feature_panel_v2.parquet.bak_20261001_000000" in left6
              and "feature_panel_v3_enh2.parquet.bak_20261001_000000" in left6)

        # R9: 同日两个备份按时间排序（keep=1 留较晚的）
        d9 = os.path.join(tmp, "r9"); os.makedirs(d9)
        p9 = os.path.join(d9, "feature_panel_v3_enh.parquet")
        mk(d9, os.path.basename(p9) + ".bak_20261019_164707")
        mk(d9, os.path.basename(p9) + ".bak_20261019_171442")
        R._rotate_panel_baks(p9, keep=1)
        left9 = set(os.listdir(d9))
        b9 = os.path.basename(p9)
        check("R9 同日留较晚", (b9 + ".bak_20261019_171442") in left9 and (b9 + ".bak_20261019_164707") not in left9)

        # R7/R8 安全前提：main() 用的是模块级路径常量（import 时由 DATA 派生），
        # 只替换 R.DATA 不够——必须把全部派生常量一起指到临时目录，
        # 否则守卫之后的步骤会读真实生产数据（2026-11-12 首跑事故根因）。
        PATH_ATTRS = ["DATA", "META", "V2_PANEL", "ENH_PANEL", "MERGED", "INCR", "STOCK_BASIC"]
        orig_paths = {a: getattr(R, a) for a in PATH_ATTRS}
        orig_argv = sys.argv

        def point_to(d):
            R.DATA = d
            R.META = os.path.join(d, "features_v3_enh.json")
            R.V2_PANEL = os.path.join(d, "feature_panel_v2.parquet")
            R.ENH_PANEL = os.path.join(d, "feature_panel_v3_enh.parquet")
            R.MERGED = os.path.join(d, "merged_daily_full.parquet")
            R.INCR = os.path.join(d, "incremental_daily.parquet")
            R.STOCK_BASIC = os.path.join(d, "stock_basic.parquet")

        def restore():
            for a in PATH_ATTRS:
                setattr(R, a, orig_paths[a])
            sys.argv = orig_argv

        # R7: 停机开关存在 → main 直接返回（不读 META，不触生产）
        d7 = os.path.join(tmp, "r7"); os.makedirs(os.path.join(d7, "schedules"))
        mk(os.path.join(d7, "schedules"), "refresh_panel_enh_off")
        point_to(d7)
        sys.argv = ["refresh_panel_enh.py"]
        try:
            R.main()  # 若开关失效会走到 json.load(META) 抛 FileNotFoundError（临时路径）
            check("R7 停机开关生效", True)
        except Exception as e:
            check(f"R7 停机开关生效（异常 {e!r}）", False)
        finally:
            restore()

        # R8: 无开关 → 越过守卫进前置检查（临时 META 缺失抛错证明未误拦，绝不触生产）
        d8 = os.path.join(tmp, "r8"); os.makedirs(d8)
        point_to(d8)
        sys.argv = ["refresh_panel_enh.py"]
        try:
            R.main()
            check("R8 无开关不拦", False)
        except FileNotFoundError:
            check("R8 无开关不拦", True)
        except SystemExit:
            check("R8 无开关不拦", False)
        finally:
            restore()

        # R10: 源码顺序守卫——轮转调用必须在 to_parquet 之后（写失败不删旧备份）
        src = open(os.path.join(PROJ, "refresh_panel_enh.py"), encoding="utf-8").read()
        i_write = src.find("df.to_parquet(ENH_PANEL")
        i_rot = src.find("_rotate_panel_baks(ENH_PANEL")
        check("R10 轮转在落盘后", 0 < i_write < i_rot)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果: {PASS} PASS / {FAIL} FAIL")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()