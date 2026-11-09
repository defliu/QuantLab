# coding: utf-8
"""把夸克「一键下载目录」下载到本地的 14 个文件分发到 E 盘 5 个子目录。

用法：
  python scripts/quark_dispatch_download.py --src <下载目录>
  python scripts/quark_dispatch_download.py --src <下载目录> --apply
  python scripts/quark_dispatch_download.py --src <下载目录> --version 2026.11.6 --apply

默认 dry-run：只报告将分发什么、是否齐备，不写任何文件。
--apply 用 copy2（保留源文件）；目标已存在且字节一致则跳过。
不删源文件、不删目标目录里的其他文件（旧版本与 -hash 副本由人工清理）。

退出码：0 齐备（或 dry-run 齐备）；1 有缺失/大小不符/复制失败；2 参数或状态错误。
"""
import argparse
import json
import os
import shutil
import sys

for _s in ("stdout", "stderr"):
    try:
        getattr(sys, _s).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

STATE_FILE = r"D:\QuantLab\data\quark_share_update\state.json"
E_BASE = r"E:\temp\行情数据\1.2parquet格式股票数据"

TARGETS = [
    ("1.parquet格式个股行情数据", ["stock_daily.parquet", "stock_basic_data.parquet"]),
    ("财务数据parquet格式（已清洗去重）", [
        "balancesheet.parquet", "cashflow.parquet", "dividend.parquet", "express.parquet",
        "fina_indicator.parquet", "forecast.parquet", "income.parquet", "share_change_event.parquet",
    ]),
    ("parquet格式打板专题数据", ["top_list.parquet", "ths_daily.parquet"]),
    ("parquet格式特色数据", ["report_rc_daily.parquet"]),
    ("parquet格式资金流向数据", ["moneyflow_ind_ths.parquet"]),
]


def load_state():
    if not os.path.isfile(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def locate(src, files):
    """优先取 src 顶层，其次递归查找；返回 {文件名: 绝对路径}。"""
    found = {}
    for fn in files:
        direct = os.path.join(src, fn)
        if os.path.isfile(direct):
            found[fn] = direct
    missing = [fn for fn in files if fn not in found]
    if missing:
        for root, _dirs, names in os.walk(src):
            for fn in list(missing):
                if fn in names:
                    found[fn] = os.path.join(root, fn)
                    missing.remove(fn)
            if not missing:
                break
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="夸克下载到本地的目录")
    ap.add_argument("--version", default=None, help="版本号，默认读 state.last_version")
    ap.add_argument("--apply", action="store_true", help="真正分发（默认只报告）")
    ap.add_argument("--e-base", default=E_BASE, help="E 盘数据根目录")
    args = ap.parse_args()

    if not os.path.isdir(args.src):
        print("参数错误：下载目录不存在 %s" % args.src)
        return 2
    state = load_state()
    version = args.version or state.get("last_version")
    if not version:
        print("状态错误：state 无 last_version，且未传 --version")
        return 2
    expected = state.get("file_sizes") or {}
    if not expected:
        print("[WARN] state 无 file_sizes（周更脚本尚未跑过新版），跳过与分享的字节校验")

    all_files = [fn for _sub, files in TARGETS for fn in files]
    found = locate(args.src, all_files)
    dest_of = {fn: os.path.join(args.e_base, sub, "更新至%s" % version, fn)
               for sub, files in TARGETS for fn in files}

    print("版本=更新至%s  下载目录=%s  模式=%s" % (version, args.src, "APPLY" if args.apply else "DRY-RUN"))
    ok = 0
    problems = []
    for fn in all_files:
        src_path = found.get(fn)
        if not src_path:
            print("  MISSING   %-30s 下载目录里没有" % fn)
            problems.append("%s 缺失" % fn)
            continue
        size = os.path.getsize(src_path)
        if fn in expected and size != expected[fn]:
            print("  SIZE-BAD  %-30s local=%d share=%d" % (fn, size, expected[fn]))
            problems.append("%s 大小不符" % fn)
            continue
        dest = dest_of[fn]
        if os.path.isfile(dest) and os.path.getsize(dest) == size:
            print("  已就位    %-30s %d B" % (fn, size))
            ok += 1
            continue
        if not args.apply:
            print("  待分发    %-30s %d B -> %s" % (fn, size, dest))
            ok += 1
            continue
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(src_path, dest)
            if os.path.getsize(dest) != size:
                raise RuntimeError("复制后大小不符")
            print("  已分发    %-30s %d B" % (fn, size))
            ok += 1
        except Exception as exc:
            print("  FAIL      %-30s %s" % (fn, exc))
            problems.append("%s 分发失败: %s" % (fn, exc))

    print("\n齐备 %d / %d；问题 %d" % (ok, len(all_files), len(problems)))
    if not args.apply:
        print("dry-run 未写任何文件；确认后加 --apply")
    if problems:
        for p in problems:
            print("  - %s" % p)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
