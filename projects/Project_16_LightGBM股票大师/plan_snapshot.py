# coding: utf-8
"""P16 计划产物：写盘口防覆盖守卫 + 首次落盘不可变快照（2026-11-05）。

背景（2026-11-04 只读诊断 `_eval_p16_chain/`）：
  rebalance_g2_20261030.plan.json mtime=19:22、rebalance_v13_20261030.plan.json
  mtime=11-01 17:47，都是事后重跑覆盖；当日 QMT 日志 `PLAN ok sid=g2-20261030-23af1b58
  n=2 legs=2` 紧随 2 条 ORDER BUY，留存 plan.json 的 orders 却只剩 1 条 SELL。
  hub 的 signal_id = sha8(计划全文)（qmt_signal_hub.py:264），内容一变执行壳会二次下单
  —— 覆盖不是「记录脏」，是实盘风险。

为什么守卫必须放在写盘口：
  rebalance_g2.py 原门是 `if args.plan_only and not args.date`（:759），带 `--date` 全绕过；
  V13 的门只在 wrapper v13_plan_daily.py。任何 wrapper / 任务层的门都堵不住
  `--date` 补跑、StartWhenAvailable 触发、手工调试三条路径。

不变量：
  1. 目标 .plan.json 已存在且 force=False → 不写任何字节。
  2. *.executed.json 一旦存在，force / 重跑 / 补跑都绝不覆盖（除非显式 reset_snapshot）。
  3. 计划写盘走 tmp + os.replace；失败删 tmp，原文件零变更。
  4. 快照的 signal_id_sha8 与首次落盘的计划字节一致，可独立复核。

纸面/对照侧优先读 *.executed.json（缺则回退 .plan.json）；
hub / mirror / 执行壳一律继续读 .plan.json，现网执行链零影响。
"""
from __future__ import print_function

import hashlib
import json
import os
import shutil
import time

SNAPSHOT_SUFFIX = ".executed.json"

_HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(_HERE))
# AGENTS 硬规则：编辑被计划任务调用的脚本前先落停机开关。
EDIT_OFF = os.path.join(REPO_ROOT, "data", "schedules", "p16_chain_edit_off")


def edit_stopped():
    """编辑期停机开关存在即 True（各调用方在 main 开头检查）。"""
    return os.path.exists(EDIT_OFF)


def snapshot_path(plan_path):
    """rebalance_g2_20261105.plan.json -> rebalance_g2_20261105.executed.json"""
    if plan_path.endswith(".plan.json"):
        return plan_path[: -len(".plan.json")] + SNAPSHOT_SUFFIX
    return plan_path + SNAPSHOT_SUFFIX


def guard(plan_path, force=False):
    """返回 (allow, reason)。"""
    if os.path.exists(plan_path) and not force:
        return False, "exists"
    return True, ""


def _forced_backup(plan_path):
    if not os.path.exists(plan_path):
        return ""
    bak = "%s.bak_force_%s" % (plan_path, time.strftime("%Y%m%d_%H%M%S"))
    try:
        shutil.copy2(plan_path, bak)
        return bak
    except Exception:
        return ""


def _atomic_text(path, text):
    """tmp + os.replace；任何失败删 tmp 且原文件零变更。

    ★ newline="" 是必须的：Windows 文本写默认把 \n 转成 \r\n，会让磁盘字节与
      `text` 不一致，进而快照里的 signal_id_sha8 无法按文件字节复核。hub 侧按文本
      读（universal newlines）算 _sha8(raw_text)，统一写 LF 后三者完全一致，
      且 signal_id 相对改造前不变（原先 CRLF 也会被 hub 读成 LF）。
    """
    tmp = path + ".tmp_plan"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def write_plan(plan_path, payload, force=False, reset_snapshot=False, snapshot_meta=None):
    """原子写计划 + 首次落盘固化不可变快照。返回 (ok, reason, snapshot_path)。

    force=True          : 允许覆盖已存在的 .plan.json（先备份 .bak_force_<戳>）。
    reset_snapshot=True : 允许重建 *.executed.json（默认 False，快照一经落盘永不改）。
    reason != "" 时调用方必须打印告警；ok=False 表示计划文件零变更。
    """
    if not isinstance(payload, dict):
        return False, "bad_payload", ""
    allow, why = guard(plan_path, force)
    if not allow:
        return False, why, ""
    d = os.path.dirname(plan_path)
    if d and not os.path.isdir(d):
        try:
            os.makedirs(d)
        except Exception as e:
            return False, "mkdir_failed:%s" % str(e)[:60], ""
    if force:
        _forced_backup(plan_path)
    try:
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    except Exception as e:
        return False, "dumps_failed:%s" % str(e)[:60], ""
    if not _atomic_text(plan_path, text):
        return False, "write_failed", ""

    sp = snapshot_path(plan_path)
    if os.path.exists(sp) and not reset_snapshot:
        return True, "", sp
    meta = {
        "snapshot_of": os.path.basename(plan_path),
        "first_written_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "signal_id_sha8": hashlib.sha256(text.encode("utf-8")).hexdigest()[:8],
    }
    if snapshot_meta:
        meta.update(snapshot_meta)
    body = dict(payload)
    body["_snapshot"] = meta
    try:
        stext = json.dumps(body, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return True, "snapshot_dumps_failed", sp
    if not _atomic_text(sp, stext):
        # 计划已落盘且执行链要用，不能回滚；大声返回供调用方告警。
        return True, "snapshot_write_failed", sp
    return True, "", sp
