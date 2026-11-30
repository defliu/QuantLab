# coding: utf-8
"""one_shot_ledger 分支矩阵回归（B1，2026-11-29，op 亲写）。

全临时目录，不碰生产账本 / 交易数据 / QMT 目录。覆盖：
  原子追加、字节级保留历史、去重幂等、坏行 fail-closed、规划门
  （pending/success/unknown 阻断，failed/canceled 放行）、QMT 状态码映射、
  对账补录 / 状态变化 / authoritative 缺失 / 空委托、锁与写失败回滚。

复现：D:/Python311/python.exe _test_one_shot_ledger.py
"""
from __future__ import print_function

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
spec = importlib.util.spec_from_file_location(
    "one_shot_ledger", os.path.join(HERE, "one_shot_ledger.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)

PASS = 0
FAIL = 0


def ck(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("  [FAIL] " + msg)


def raw(path):
    with open(path, "rb") as f:
        return f.read()


def main():
    global PASS, FAIL
    tmp = tempfile.mkdtemp(prefix="p16_one_shot_ledger_")
    try:
        # ---- A. 追加 / 字段 / 日期归一 ----
        lp = os.path.join(tmp, "ledger.jsonl")
        r1 = L.append_action(lp, "2026-11-30", "task_a", "planned", "pending",
                             detail={"note": "第一笔"})
        ck(r1["written"] is True, "A1 首次追加 written=True")
        recs = L.load(lp)
        ck(len(recs) == 1, "A1 读回 1 条")
        ck(recs[0]["date"] == "20261130", "A1 日期归一为 YYYYMMDD")
        for k in ("date", "task", "stage", "status", "order_id"):
            ck(k in recs[0], "A1 字段含 " + k)
        ck(recs[0]["detail"]["note"] == "第一笔", "A1 detail 中文原样保留")
        ck(recs[0]["schema"] == 1, "A1 schema=1")

        # ---- B. 幂等去重 ----
        before = raw(lp)
        r2 = L.append_action(lp, "20261130", "task_a", "planned", "pending",
                             detail={"note": "重复"})
        ck(r2["written"] is False, "B1 同键第二次 written=False")
        ck(raw(lp) == before, "B1 同键追加不改一个字节")
        ck(len(L.load(lp)) == 1, "B1 仍只有 1 条")

        # ---- C. 状态推进是不同 stage，历史字节级保留 ----
        before = raw(lp)
        L.append_action(lp, "20261130", "task_a", "filled", "success",
                        order_id="OID-1")
        after = raw(lp)
        ck(after.startswith(before), "C1 追加后历史字节级保留")
        ck(after.count(b"\n") == 2, "C1 变成 2 行")

        # ---- D. 规划门 ----
        g = L.plan_guard(lp, "20261130", "task_a")
        ck(g["blocked"] is True and g["already_done"] is True,
           "D1 success 已执行 => blocked/already_done")
        ck("OID-1" in g["orders"], "D1 orders 含 order_id")
        ck(L.plan_guard(lp, "20261130", "task_other")["blocked"] is False,
           "D2 不同 task 互不影响")
        ck(L.plan_guard(lp, "20261201", "task_a")["blocked"] is False,
           "D3 不同日期互不影响")
        try:
            L.assert_clear(lp, "20261130", "task_a")
            ck(False, "D4 assert_clear 应抛异常")
        except L.OneShotAlreadyDone:
            ck(True, "D4 assert_clear 抛 OneShotAlreadyDone")

        lp2 = os.path.join(tmp, "ledger2.jsonl")
        L.append_action(lp2, "20261130", "t", "planned", "pending")
        g = L.plan_guard(lp2, "20261130", "t")
        ck(g["blocked"] is True and g["reason"] == "order_active_or_unknown",
           "D5 planned/pending 阻断")
        L.append_action(lp2, "20261130", "t", "submitted", "pending",
                        order_id="OID-P")
        L.append_action(lp2, "20261130", "t", "aborted", "failed")
        ck(L.plan_guard(lp2, "20261130", "t")["blocked"] is True,
           "D6 无 order_id 的失败不能解掉有 order_id 的 pending")
        L.append_action(lp2, "20261130", "t", "canceled", "canceled",
                        order_id="OID-X")
        ck(L.plan_guard(lp2, "20261130", "t")["blocked"] is True,
           "D7 无 order pending + 另一单撤单仍阻断（未指定 order 的 pending 视为全局）")

        lp3 = os.path.join(tmp, "ledger3.jsonl")
        L.append_action(lp3, "20261130", "t", "submitted", "pending",
                        order_id="OID-Y")
        L.append_action(lp3, "20261130", "t", "canceled", "canceled",
                        order_id="OID-Y")
        ck(L.plan_guard(lp3, "20261130", "t")["blocked"] is False,
           "D8 同一 order_id 最新为 canceled => 放行重试")

        lp4 = os.path.join(tmp, "ledger4.jsonl")
        L.append_action(lp4, "20261130", "t", "reconcile", "unknown",
                        order_id="OID-Z")
        ck(L.plan_guard(lp4, "20261130", "t")["blocked"] is True,
           "D9 unknown 阻断（missing 不得当没成交）")

        # ---- E. 坏行 fail-closed ----
        lp5 = os.path.join(tmp, "ledger5.jsonl")
        with open(lp5, "wb") as f:
            f.write(b'{"date":"20261130","task":"t","stage":"filled",'
                    b'"status":"success","order_id":"A"}\n')
            f.write(b'{not-json}\n')
        g = L.plan_guard(lp5, "20261130", "t")
        ck(g["blocked"] is True and g["reason"] == "ledger_corrupt",
           "E1 坏行 => blocked/ledger_corrupt")
        try:
            L.load(lp5)
            ck(False, "E2 strict load 应抛 LedgerCorrupt")
        except L.LedgerCorrupt:
            ck(True, "E2 strict load 抛 LedgerCorrupt")
        try:
            L.append_action(lp5, "20261130", "t", "planned", "pending")
            ck(False, "E3 坏账本不得追加")
        except L.LedgerCorrupt:
            ck(True, "E3 坏账本拒绝追加")

        # ---- F. 状态码 / 文本映射 ----
        ck(L.normalize_order_status("56")[0] == "success", "F1 56=已成")
        ck(L.normalize_order_status(55)[0] == "partial", "F2 55=部成")
        ck(L.normalize_order_status("54")[0] == "canceled", "F3 54=已撤")
        ck(L.normalize_order_status("57")[0] == "rejected", "F4 57=废单")
        ck(L.normalize_order_status("已报")[0] == "pending", "F5 已报=pending")
        ck(L.normalize_order_status("全部成交")[0] == "success", "F6 全部成交=success")
        ck(L.normalize_order_status(None)[0] == "unknown", "F7 None=unknown")
        ck(L.normalize_order_status("??")[0] == "unknown", "F8 未知文本=unknown")
        ck(L.normalize_order_status("unsuccessful")[0] == "unknown",
           "F9 英文子串不得误判 success")

        # ---- G. 对账：补录 / 状态变化 / 幂等 ----
        lp6 = os.path.join(tmp, "ledger6.jsonl")
        L.append_action(lp6, "20261130", "t", "planned", "pending")
        orders = [
            {"order_id": "A", "status": "50"},          # 已报，账本没有 => 补录
            {"order_id": "B", "status": "56"},          # 已成，账本没有 => 补录
            {"status": "56"},                           # 无 id => invalid
        ]
        rep = L.reconcile(lp6, "20261130", "t", orders)
        ck(rep["orders_valid"] == 2 and len(rep["orders_invalid"]) == 1,
           "G1 2 条有效 + 1 条无效")
        ck(sorted(rep["unrecorded"]) == ["A", "B"], "G2 两条未入账委托都被补录")
        ck(len(rep["appended"]) == 2, "G3 追加 2 条")
        ck(rep["blocked"] is True, "G4 补录后 blocked")
        n_before = len(L.load(lp6))
        rep2 = L.reconcile(lp6, "20261130", "t", orders)
        ck(len(rep2["appended"]) == 0 and len(L.load(lp6)) == n_before,
           "G5 重复对账幂等")

        orders2 = [
            {"order_id": "A", "status": "56"},
            {"order_id": "B", "status": "56"},
        ]
        rep3 = L.reconcile(lp6, "20261130", "t", orders2)
        ck(rep3["status_changes"] == [
            {"order_id": "A", "from": "pending", "to": "success"}],
           "G6 只记录真实状态变化")
        ck(L.plan_guard(lp6, "20261130", "t")["already_done"] is True,
           "G7 对账出 success => already_done")

        # ---- H. authoritative 缺失 / 空委托 ----
        lp7 = os.path.join(tmp, "ledger7.jsonl")
        L.append_action(lp7, "20261130", "t", "submitted", "pending",
                        order_id="A")
        rep = L.reconcile(lp7, "20261130", "t", [{"order_id": "B", "status": "50"}],
                          authoritative=True)
        ck(rep["missing"] == ["A"], "H1 authoritative 标出账本有、委托没有的 A")
        ck(any(r.get("detail", {}).get("event") == "missing_from_broker"
               for r in rep["appended"]), "H2 missing 落账")
        ck(L.plan_guard(lp7, "20261130", "t")["blocked"] is True,
           "H3 missing => unknown => blocked")

        lp8 = os.path.join(tmp, "ledger8.jsonl")
        rep = L.reconcile(lp8, "20261130", "t", [])
        ck(rep["orders_empty"] is True and rep["blocked"] is True,
           "H4 空委托不推断清仓/空仓，直接 blocked")
        ck(len(L.load(lp8)) == 0, "H5 空委托不写任何记录")

        lp8b = os.path.join(tmp, "ledger8b.jsonl")
        L.append_action(lp8b, "20261130", "t", "planned", "pending",
                        strategy_order_id="S1")
        L.append_action(lp8b, "20261130", "t", "planned", "pending",
                        strategy_order_id="S2")
        rep = L.reconcile(lp8b, "20261130", "t",
                          [{"order_id": "B", "status": "50"}],
                          authoritative=True)
        ck(sorted(rep["missing"]) == ["S1", "S2"],
           "H6 仅 strategy_order_id 的两单都可标 missing")
        n_before = len(L.load(lp8b))
        rep2 = L.reconcile(lp8b, "20261130", "t",
                           [{"order_id": "B", "status": "50"}],
                           authoritative=True)
        ck(len(rep2["appended"]) == 0 and len(L.load(lp8b)) == n_before,
           "H7 strategy_order_id 去重键不碰撞，重复对账幂等")

        # ---- I. 原子写失败：原文件零变更 ----
        lp9 = os.path.join(tmp, "ledger9.jsonl")
        L.append_action(lp9, "20261130", "t", "planned", "pending")
        before = raw(lp9)
        orig_replace = L.os.replace

        def boom(*_a, **_k):
            raise OSError("simulated replace failure")

        L.os.replace = boom
        try:
            try:
                L.append_action(lp9, "20261130", "t", "filled", "success",
                                order_id="OID-9")
                ck(False, "I1 写失败应抛 LedgerWriteError")
            except L.LedgerWriteError:
                ck(True, "I1 写失败抛 LedgerWriteError")
        finally:
            L.os.replace = orig_replace
        ck(raw(lp9) == before, "I2 写失败原文件零变更")
        ck(not [n for n in os.listdir(tmp) if n.endswith(".tmp")],
           "I3 写失败不残留 tmp")

        # ---- J. 锁：残锁超时清理 / 锁竞争报错 ----
        lp10 = os.path.join(tmp, "ledger10.jsonl")
        lock = lp10 + ".lock"
        with open(lock, "wb") as f:
            f.write(b"stale")
        old = time.time() - 3600
        os.utime(lock, (old, old))
        with L.file_lock(lp10, wait=1.0, stale=0.01):
            ck(True, "J1 残锁按龄期清理后可获取")
        ck(not os.path.exists(lock), "J2 上下文退出删除锁")
        with open(lock, "wb") as f:
            f.write(b"held")
        try:
            with L.file_lock(lp10, wait=0.1, stale=3600):
                ck(False, "J3 活锁应报 LedgerBusy")
        except L.LedgerBusy:
            ck(True, "J3 活锁报 LedgerBusy")
        finally:
            os.remove(lock)

        # ---- K. 日期校验 / CLI ----
        for bad in ("2026-13-01", "abc", "", "2026113"):
            try:
                L.normalize_date(bad)
                ck(False, "K1 非法日期应拒绝: %r" % bad)
            except L.LedgerError:
                ck(True, "K1 拒绝非法日期 %r" % bad)
        ck(L.normalize_date("20261130") == "20261130", "K2 合法日期")

        lp11 = os.path.join(tmp, "ledger11.jsonl")
        rc = L.main(["--ledger", lp11, "check", "--date", "20261130",
                     "--task", "t"])
        ck(rc == 0, "K3 CLI check 空账本 rc=0")
        rc = L.main(["--ledger", lp11, "record", "--date", "20261130",
                     "--task", "t", "--stage", "planned", "--status", "pending"])
        ck(rc == 0, "K4 CLI record rc=0")
        rc = L.main(["--ledger", lp11, "check", "--date", "20261130",
                     "--task", "t"])
        ck(rc == 3, "K5 CLI check 已规划 rc=3")

        # ---- L. 备份：同日首写留一份原始档 ----
        lp12 = os.path.join(tmp, "ledger12.jsonl")
        L.append_action(lp12, "20261130", "t", "planned", "pending")
        first = raw(lp12)
        L.append_action(lp12, "20261130", "t", "submitted", "pending",
                        order_id="OID-12")
        bak = lp12 + ".bak_20261130"
        ck(os.path.exists(bak) and raw(bak) == first,
           "L1 同日首写前留原始备份，后续不覆盖")
        L.append_action(lp12, "20261130", "t", "filled", "success",
                        order_id="OID-12")
        ck(raw(bak) == first, "L2 备份保持当日首份")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("")
    print("PASS=%d FAIL=%d" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
