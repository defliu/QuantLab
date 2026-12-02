#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""QMT 客户端 down_queue 下载缓冲区轮转（只读扫描 + 显式 --apply 才删）。

背景（2026-12-02 实测）：`<客户端>\\userdata_mini\\down_queue_<序号>` 是 QMT 每次向
服务器请求历史行情时预分配的下载缓冲区，客户端用完不删。主号客户端从 2026-08-22 起
堆到 972 个文件 / 25.66 GB 才被发现，单文件约 72 MB、内部约 11% 有内容，其余零填充。
文件在客户端运行期间未被锁定（可 rename），因此清理不需要停客户端。

安全边界（硬编码，CLI 不可放宽）：
  * 只认 `D:\\国金QMT交易端模拟`（主号模拟盘）；交易版 `D:\\国金证券QMT交易端`
    与沙箱 `D:\\QMT交易端模拟` 一律 exit 5 拒绝；
  * 只扫 `<client>\\userdata_mini` 一层，不递归、不进任何子目录；
  * 只处理文件名 `down_queue_<纯数字>` 的普通文件；`down_queue_*__mutex` 等拿不准的
    名字跳过并记录；其他文件完全不看；
  * 不写 QMT 目录内任何文件：删除前先 rename 成 `<file>.rotate_tmp_<ts>` 再删，
    rename 失败视为被占用，跳过该文件（不中断整轮）。

用法：
  python scripts/qmt_down_queue_rotate.py                       # dry-run（默认）
  python scripts/qmt_down_queue_rotate.py --dry-run             # 同上，显式声明
  python scripts/qmt_down_queue_rotate.py --apply               # 真删
  python scripts/qmt_down_queue_rotate.py --json --apply        # 机器可读
  python scripts/qmt_down_queue_rotate.py --keep-hours 48

退出码：0=正常（单文件失败只告警）  3=客户端/userdata_mini 不存在  5=路径不在白名单
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import stat
import sys
import time

ALLOWED_CLIENT_DIR = r"D:\国金QMT交易端模拟"
CLIENT_SUBDIR = "userdata_mini"
FILE_PREFIX = "down_queue_"
OFF_SWITCH_NAME = "qmt_down_queue_rotate_off"
RE_SEQ = re.compile(r"^[0-9]+$")

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHED_DIR = os.path.join(REPO_ROOT, "data", "schedules")

REASON_TEXT = {
    "unexpected_name": "文件名不符合 down_queue_<数字>，拿不准不删",
    "rename_failed": "重命名失败（可能被占用），跳过",
    "delete_failed": "重命名成功但删除失败，已尝试改回原名",
    "stat_failed": "读取文件状态失败，跳过",
}


def _norm(path):
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _is_reparse(st):
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _rename(src, dst):
    os.rename(src, dst)


def _unlink(path):
    os.remove(path)


def is_allowed_client_dir(client_dir):
    return _norm(client_dir) == _norm(ALLOWED_CLIENT_DIR)


def is_candidate_name(name):
    """`down_queue_1796127021` 才是预期格式；`down_queue_abc.txt` / `*__mutex` 不算。"""
    if not name.lower().startswith(FILE_PREFIX):
        return False
    return bool(RE_SEQ.match(name[len(FILE_PREFIX):]))


def collect_targets(userdata_dir, keep_hours, now):
    """返回 (kept, candidates, skipped)。

    kept       : 保留期内的合法 down_queue 文件（不参与删除）
    candidates : 超期、待删除的合法 down_queue 文件
    skipped    : [{"path", "reason", "detail"}]，名字拿不准 / 读状态失败
    """
    kept, candidates, skipped = [], [], []
    cutoff = now - float(keep_hours) * 3600.0
    with os.scandir(userdata_dir) as it:
        for entry in it:
            name = entry.name
            if not name.lower().startswith(FILE_PREFIX):
                continue
            path = os.path.join(userdata_dir, name)
            if not is_candidate_name(name):
                skipped.append({"path": path, "reason": "unexpected_name", "detail": name})
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as exc:
                skipped.append({"path": path, "reason": "stat_failed", "detail": str(exc)})
                continue
            if not stat.S_ISREG(st.st_mode) or _is_reparse(st):
                skipped.append({"path": path, "reason": "unexpected_name", "detail": "非普通文件"})
                continue
            item = {"path": path, "bytes": int(st.st_size), "mtime": float(st.st_mtime)}
            if st.st_mtime >= cutoff:
                kept.append(item)
            else:
                candidates.append(item)
    candidates.sort(key=lambda x: x["mtime"])
    kept.sort(key=lambda x: x["mtime"])
    return kept, candidates, skipped


def _write_manifest(manifest_path, items):
    parent = os.path.dirname(manifest_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(manifest_path, "w", encoding="utf-8", newline="\n") as fh:
        for item in items:
            fh.write("{0}\t{1}\n".format(item["path"], item["bytes"]))


def rotate(client_dir, keep_hours=24, apply=False, now=None, sched_dir=None):
    """扫描并（apply 时）删除超期 down_queue 文件；返回结果 dict。"""
    now = time.time() if now is None else float(now)
    sched_dir = SCHED_DIR if sched_dir is None else sched_dir
    client_dir = os.path.abspath(client_dir)
    userdata_dir = os.path.join(client_dir, CLIENT_SUBDIR)

    result = {
        "status": "ok",
        "client_dir": client_dir,
        "userdata_mini": userdata_dir,
        "keep_hours": float(keep_hours),
        "apply": bool(apply),
        "dry_run": not apply,
        "kept": 0,
        "kept_bytes": 0,
        "deleted": 0,
        "deleted_bytes": 0,
        "would_delete": 0,
        "would_delete_bytes": 0,
        "skipped": 0,
        "skipped_detail": [],
        "manifest": None,
        "planned": [],
    }

    if not is_allowed_client_dir(client_dir):
        result["status"] = "rejected"
        result["error"] = "client-dir 不在硬编码白名单（只允许 {0}）".format(ALLOWED_CLIENT_DIR)
        return result
    if not os.path.isdir(userdata_dir):
        result["status"] = "missing_dir"
        result["error"] = "目录不存在：{0}".format(userdata_dir)
        return result
    if os.path.islink(userdata_dir) or _is_reparse(os.lstat(userdata_dir)):
        result["status"] = "rejected"
        result["error"] = "userdata_mini 是链接/重解析点，拒绝跟随"
        return result

    kept, candidates, skipped = collect_targets(userdata_dir, keep_hours, now)
    result["kept"] = len(kept)
    result["kept_bytes"] = sum(x["bytes"] for x in kept)
    result["skipped_detail"].extend(skipped)
    result["would_delete"] = len(candidates)
    result["would_delete_bytes"] = sum(x["bytes"] for x in candidates)
    result["planned"] = [{"path": x["path"], "bytes": x["bytes"]} for x in candidates]

    if not apply:
        result["skipped"] = len(result["skipped_detail"])
        return result

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    manifest_path = os.path.join(sched_dir, "qmt_down_queue_rotate_{0}.txt".format(stamp))
    # 删前落清单（先写全部计划项），删完按实际成功项重写，保证清单与真实删除一致。
    _write_manifest(manifest_path, candidates)
    result["manifest"] = manifest_path

    deleted = []
    for idx, item in enumerate(candidates):
        src = item["path"]
        tmp = "{0}.rotate_tmp_{1}_{2}".format(src, stamp, idx)
        try:
            _rename(src, tmp)
        except OSError as exc:
            result["skipped_detail"].append(
                {"path": src, "reason": "rename_failed", "detail": str(exc)}
            )
            continue
        try:
            _unlink(tmp)
        except OSError as exc:
            detail = str(exc)
            try:
                _rename(tmp, src)
            except OSError as exc2:
                detail = "{0}; 改回原名也失败：{1}".format(detail, exc2)
            result["skipped_detail"].append(
                {"path": src, "reason": "delete_failed", "detail": detail}
            )
            continue
        deleted.append(item)

    _write_manifest(manifest_path, deleted)
    result["deleted"] = len(deleted)
    result["deleted_bytes"] = sum(x["bytes"] for x in deleted)
    result["skipped"] = len(result["skipped_detail"])
    if result["skipped_detail"]:
        result["status"] = "partial"
    return result


def _fmt_gb(n):
    return "{0:.2f} GB".format(n / 1024.0 ** 3)


def _print_text(res):
    if res["status"] == "rejected":
        print("[REJECT] {0}".format(res["error"]))
        return
    if res["status"] == "missing_dir":
        print("[MISS] {0}".format(res["error"]))
        return
    if res["status"] == "skipped_off_switch":
        print("[STOP] 停机开关存在（{0}）——本轮跳过".format(res["error"]))
        return
    mode = "DRY-RUN" if res["dry_run"] else "APPLY"
    print("[{0}] {1}".format(mode, res["userdata_mini"]))
    print("  保留 {0} 个（{1}，keep-hours={2:g}）".format(
        res["kept"], _fmt_gb(res["kept_bytes"]), res["keep_hours"]))
    if res["dry_run"]:
        print("  将删除 {0} 个 / 释放 {1}".format(
            res["would_delete"], _fmt_gb(res["would_delete_bytes"])))
    else:
        print("  已删除 {0} 个 / 释放 {1}".format(
            res["deleted"], _fmt_gb(res["deleted_bytes"])))
        if res["manifest"]:
            print("  清单 {0}".format(res["manifest"]))
    print("  跳过 {0} 个".format(res["skipped"]))
    reasons = {}
    for item in res["skipped_detail"]:
        reasons[item["reason"]] = reasons.get(item["reason"], 0) + 1
    for reason, count in sorted(reasons.items()):
        print("    {0}: {1}（{2}）".format(
            reason, count, REASON_TEXT.get(reason, reason)))
    for item in res["planned"][:5]:
        print("    {0}  {1}".format(item["path"], _fmt_gb(item["bytes"])))
    if len(res["planned"]) > 5:
        print("    ... 其余 {0} 个省略".format(len(res["planned"]) - 5))


def main(argv=None):
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="QMT down_queue 下载缓冲区轮转（默认 dry-run）")
    ap.add_argument("--client-dir", default=ALLOWED_CLIENT_DIR,
                    help="客户端根目录（只允许 %s）" % ALLOWED_CLIENT_DIR)
    ap.add_argument("--keep-hours", type=float, default=24.0,
                    help="保留最近 N 小时内修改过的文件（默认 24）")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true",
                      help="真正删除；不传则只扫描（dry-run 为默认）")
    mode.add_argument("--dry-run", action="store_true",
                      help="只扫描不删除（默认行为，显式写出便于定时任务自证）")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--off-switch", default=None,
                    help="停机开关路径（默认 data/schedules/%s）" % OFF_SWITCH_NAME)
    args = ap.parse_args(argv)

    if args.keep_hours < 0:
        ap.error("--keep-hours 不能为负")

    if not is_allowed_client_dir(args.client_dir):
        res = {"status": "rejected", "dry_run": not args.apply, "apply": bool(args.apply),
               "client_dir": args.client_dir, "planned": [], "skipped_detail": [],
               "kept": 0, "kept_bytes": 0, "deleted": 0, "deleted_bytes": 0,
               "would_delete": 0, "would_delete_bytes": 0, "skipped": 0,
               "manifest": None, "keep_hours": args.keep_hours,
               "userdata_mini": os.path.join(args.client_dir, CLIENT_SUBDIR),
               "error": "client-dir 不在硬编码白名单（只允许 {0}）".format(ALLOWED_CLIENT_DIR)}
        if args.json:
            print(json.dumps(res, ensure_ascii=True, indent=2))
        else:
            _print_text(res)
        return 5

    off_switch = args.off_switch or os.path.join(SCHED_DIR, OFF_SWITCH_NAME)
    if args.apply and os.path.exists(off_switch):
        res = {
            "status": "skipped_off_switch", "error": off_switch, "apply": True,
            "dry_run": False, "kept": 0, "kept_bytes": 0, "deleted": 0,
            "deleted_bytes": 0, "would_delete": 0, "would_delete_bytes": 0,
            "skipped": 0, "skipped_detail": [], "manifest": None, "planned": [],
            "keep_hours": args.keep_hours, "client_dir": args.client_dir,
            "userdata_mini": os.path.join(args.client_dir, CLIENT_SUBDIR),
        }
        if args.json:
            print(json.dumps(res, ensure_ascii=True, indent=2))
        else:
            _print_text(res)
        return 0

    res = rotate(args.client_dir, keep_hours=args.keep_hours, apply=args.apply)
    if args.json:
        print(json.dumps(res, ensure_ascii=True, indent=2))
    else:
        _print_text(res)
    if res["status"] == "rejected":
        return 5
    if res["status"] == "missing_dir":
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
