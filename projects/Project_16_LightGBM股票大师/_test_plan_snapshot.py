# coding: utf-8
"""plan_snapshot / rebalance 写盘口 分支矩阵回归（2026-11-05，op 亲写）。

覆盖：首次落盘、重跑拒绝、force 覆盖但快照不重置、force-snapshot 才重建、
写失败零字节、计划成功但快照失败、tmp 清理、停机开关、快照 sha8 可复核、
以及两个调用脚本的静态契约检查 + G2 真实 `_save_plan` 集成（临时目录）。

绝不跑真实 `--plan-only` 入口：AGENTS「测耗时不得用真实入口」——它会写生产目录。
复现：D:/Python311/python.exe _test_plan_snapshot.py
"""
from __future__ import print_function

import hashlib
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import plan_snapshot as PS  # noqa: E402

PASS = 0
FAIL = 0


def ck(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("  [FAIL] " + msg)


def _bytes(p):
    with open(p, "rb") as f:
        return f.read()


def _read(p):
    with io.open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def _plan(legs=None, tag="v1"):
    return {
        "date": "20261105", "account_id": "67014907", "capital": 100000.0,
        "note": "unit-test " + tag, "_plan_only": True, "written": False,
        "sells": [], "buys": [], "skips": [],
        "orders": legs if legs is not None else [
            {"action": "BUY", "code": "603558.SH", "strategy_order_id": "t-1",
             "vol": 3500, "price": 11.53, "reason": "新晋"}],
    }


def main():
    global PASS, FAIL
    tmp = tempfile.mkdtemp(prefix="p16_plan_snap_")
    try:
        # ---- A. 单元：纯函数 ----
        p = os.path.join(tmp, "rebalance_g2_20261105.plan.json")
        sp = PS.snapshot_path(p)
        ck(sp.endswith("rebalance_g2_20261105.executed.json"), "snapshot_path 命名")
        ck(not sp.endswith(".plan.json"), "快照名不会被 hub 精确路径误读")
        ck(PS.guard(p) == (True, ""), "guard 不存在时放行")

        # A1 首次落盘
        ok, why, out_sp = PS.write_plan(p, _plan(), snapshot_meta={"strategy": "g2"})
        ck(ok is True and why == "", "A1 首次落盘 ok")
        ck(os.path.exists(p) and os.path.exists(sp), "A1 计划 + 快照都生成")
        snap = _read(sp)
        ck(snap["_snapshot"]["snapshot_of"] == os.path.basename(p), "A1 快照元信息")
        ck(snap["_snapshot"]["strategy"] == "g2", "A1 自定义 meta 透传")
        plan_raw = _bytes(p)
        ck(snap["_snapshot"]["signal_id_sha8"] ==
           hashlib.sha256(plan_raw).hexdigest()[:8], "A1 快照 sha8 与计划字节一致")
        ck(snap["orders"] == _plan()["orders"], "A1 快照内容 = 首次计划")

        # A2 重跑拒绝（核心回归）
        b1, b2 = _bytes(p), _bytes(sp)
        ok2, why2, _ = PS.write_plan(p, _plan(tag="v2"))
        ck(ok2 is False and why2 == "exists", "A2 重跑被拒")
        ck(_bytes(p) == b1 and _bytes(sp) == b2, "A2 两个文件零变更（不写任何字节）")

        # A3 force 覆盖但快照绝不重置
        ok3, why3, sp3 = PS.write_plan(p, _plan(tag="v3"), force=True)
        ck(ok3 is True and why3 == "", "A3 force 允许覆盖计划")
        ck(_bytes(p) != b1, "A3 计划内容已变")
        ck(_bytes(sp) == b2, "A3 快照字节不变（防二次下单的真相源锁死）")
        ck(sp3 == sp, "A3 返回既有快照路径")
        baks = [x for x in os.listdir(tmp) if ".bak_force_" in x]
        ck(len(baks) == 1, "A3 force 生成 .bak_force 备份")

        # A4 只有 reset_snapshot 才重建快照
        sid_before = _read(sp)["_snapshot"]["signal_id_sha8"]
        ok4, why4, _ = PS.write_plan(p, _plan(tag="v4"), force=True, reset_snapshot=True)
        ck(ok4 is True and why4 == "", "A4 force-snapshot 落盘 ok")
        ck(_read(sp)["_snapshot"]["signal_id_sha8"] != sid_before,
           "A4 快照已重建（signal_id_sha8 随 v4 改变）")
        ck(_read(sp)["note"] == "unit-test v4", "A4 快照内容是 v4")

        # A5 非法 payload 不落盘
        bad = os.path.join(tmp, "bad.plan.json")
        ok5, why5, _ = PS.write_plan(bad, ["not", "a", "dict"])
        ck(ok5 is False and why5 == "bad_payload", "A5 非 dict 拒绝")
        ck(not os.path.exists(bad), "A5 未创建文件")

        # A6 写失败：原文件零变更 + tmp 清理
        p6 = os.path.join(tmp, "fail.plan.json")
        orig_atomic = PS._atomic_text
        PS._atomic_text = lambda path, text: False
        ok6, why6, _ = PS.write_plan(p6, _plan())
        PS._atomic_text = orig_atomic
        ck(ok6 is False and why6 == "write_failed", "A6 写失败返回 write_failed")
        ck(not os.path.exists(p6), "A6 失败时计划文件零变更")
        ck(not os.path.exists(p6 + ".tmp_plan"), "A6 tmp 已清理")

        # A7 计划成功但快照写失败：不能回滚计划，必须大声返回
        p7 = os.path.join(tmp, "snapfail.plan.json")
        calls = [0]

        def flaky(path, text):
            calls[0] += 1
            return orig_atomic(path, text) if calls[0] == 1 else False

        PS._atomic_text = flaky
        ok7, why7, _ = PS.write_plan(p7, _plan())
        PS._atomic_text = orig_atomic
        ck(ok7 is True and why7 == "snapshot_write_failed", "A7 快照失败大声返回")
        ck(os.path.exists(p7), "A7 计划不回滚（执行链要用）")
        ck(not os.path.exists(PS.snapshot_path(p7)), "A7 未生成半截快照")

        # A8 tmp 无残留
        ck(not [x for x in os.listdir(tmp) if ".tmp_plan" in x], "A8 目录无 tmp 残留")

        # A9 停机开关（不动生产 off 文件）
        orig_off = PS.EDIT_OFF
        PS.EDIT_OFF = os.path.join(tmp, "p16_chain_edit_off")
        ck(PS.edit_stopped() is False, "A9 无开关时放行")
        with open(PS.EDIT_OFF, "w") as f:
            f.write("test")
        ck(PS.edit_stopped() is True, "A9 有开关时停机")
        os.remove(PS.EDIT_OFF)
        PS.EDIT_OFF = orig_off

        # ---- B. 静态契约：两个调用脚本确实接上了守卫 ----
        with io.open(os.path.join(HERE, "rebalance_g2.py"), "r", encoding="utf-8") as f:
            s_g2 = f.read()
        with io.open(os.path.join(HERE, "rebalance_daily.py"), "r", encoding="utf-8") as f:
            s_v13 = f.read()
        for name, s in (("g2", s_g2), ("v13", s_v13)):
            ck("import plan_snapshot as PS" in s, "B %s 导入 PS" % name)
            ck("PS.edit_stopped()" in s, "B %s main 有停机开关" % name)
            ck('"--force"' in s, "B %s 有 --force 逃生阀" % name)
            ck('"--force-snapshot"' in s, "B %s 有 --force-snapshot" % name)
            ck("PS.write_plan(" in s, "B %s 走写盘口守卫" % name)
            ck("reset_snapshot=args.force_snapshot" in s, "B %s 传递 force_snapshot" % name)
        ck(s_g2.count("_save_plan(plan, date, force=args.force") == 2,
           "B g2 两个 _save_plan 调用点都传 force（NOOP 分支也要）")
        ck("def _save_plan(plan, date, force=False, reset_snapshot=False):" in s_g2,
           "B g2 _save_plan 签名已扩展")

        # ---- C. 集成：真实 _save_plan（G.DATA_DIR 指向临时目录）----
        import rebalance_g2 as RG
        orig_data = RG.G.DATA_DIR
        RG.G.DATA_DIR = os.path.join(tmp, "g2data")
        try:
            RG._save_plan(_plan(), "20261105")
            gdir = os.path.join(tmp, "g2data", "rebalance_g2")
            cjp = os.path.join(gdir, "rebalance_g2_20261105.plan.json")
            csp = os.path.join(gdir, "rebalance_g2_20261105.executed.json")
            cmd = os.path.join(gdir, "rebalance_g2_20261105.plan.md")
            ck(os.path.exists(cjp) and os.path.exists(csp) and os.path.exists(cmd),
               "C1 集成：json/快照/md 三者齐")
            cb1, cs1 = _bytes(cjp), _bytes(csp)
            RG._save_plan(_plan(tag="v2"), "20261105")           # 重跑
            ck(_bytes(cjp) == cb1 and _bytes(csp) == cs1, "C2 集成：重跑零变更")
            RG._save_plan(_plan(tag="v3"), "20261105", force=True)  # force
            ck(_bytes(cjp) != cb1, "C3 集成：force 改计划")
            ck(_bytes(csp) == cs1, "C3 集成：force 不改快照")
            ck(len([x for x in os.listdir(gdir) if ".bak_force_" in x]) == 1,
               "C3 集成：force 生成备份")
        finally:
            RG.G.DATA_DIR = orig_data

        print("\n=== plan_snapshot 分支矩阵：%d PASS / %d FAIL ===" % (PASS, FAIL))
        return 1 if FAIL else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
