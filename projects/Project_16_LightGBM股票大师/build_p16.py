# coding=utf-8
"""Project_16 统一构建入口（A4）。
约定：
- 每次构建必须显式给 `--build-tag YYYYMMDD-HHMMSS`；BUILD_TAG 同时写进产物内容与文件名。
- 产物落 `build/<stem>_<BUILD_TAG>.py`，绝不覆盖 `build/` 下既有的固定名产物
  （`strategy_p16_g2_selfcontained_70180771.py` 等部署位由部署脚本按文件名消费）。
- 构建后只清理本入口自己产出的带 tag 旧件：按 stem 保留最新 `--keep` 份，
  且只删超过 `--max-age-days`、未被 Git 跟踪、tag 不以 `20261130` 开头的文件。
- `--dry-run`：g2-exec 走 builder 原生 dry-run；其余 target 写入临时目录后删除。
用法：
  python build_p16.py --target g2-selfcontained --account 70180771
      --pool p16_g2_selfcontained_sbx --build-tag 20261130-095000
  python build_p16.py --target g2-exec --account 70180771 --route g2sbx
      --build-tag 20261130-095000 --dry-run
"""
from __future__ import print_function

import argparse
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD_DIR = os.path.join(HERE, "build")
DEFAULT_ACCOUNT = "67014907"

TAG_RE = re.compile(r"^\d{8}-\d{6}$")
ARTIFACT_RE = re.compile(r"^(?P<stem>strategy_p16_[A-Za-z0-9_]+?)_(?P<tag>\d{8}-\d{6})\.py$")
PROTECTED_TAG_PREFIXES = ("20261130",)

TARGETS = {
    "g2-selfcontained": {
        "builder": "build_p16_g2_selfcontained.py",
        "stem": "strategy_p16_g2_selfcontained",
        "account_suffix": True,
        "kind": "selfcontained",
    },
    "g2-exec": {
        "builder": "build_p16_g2_exec.py",
        "stem": "strategy_p16_g2_exec",
        "account_suffix": True,
        "kind": "exec",
    },
    "v13-risk": {
        "builder": "build_p16_v13_risk.py",
        "stem": "strategy_p16_v13_risk",
        "account_suffix": False,
        "kind": "simple",
    },
    "ens": {
        "builder": "build_p16_ens_selfcontained.py",
        "stem": "strategy_p16_ens_selfcontained",
        "account_suffix": False,
        "kind": "simple",
    },
}


def validate_tag(tag):
    if not tag or not TAG_RE.match(tag):
        raise SystemExit("[TAG-REJECT] --build-tag 必须形如 YYYYMMDD-HHMMSS，实测 %r" % (tag,))
    try:
        time.strptime(tag, "%Y%m%d-%H%M%S")
    except ValueError:
        raise SystemExit("[TAG-REJECT] --build-tag 不是合法时间: %r" % (tag,))
    return tag


def artifact_name(target, account, tag):
    cfg = TARGETS[target]
    stem = cfg["stem"]
    if cfg["account_suffix"] and account and account != DEFAULT_ACCOUNT:
        stem = "%s_%s" % (stem, account)
    return "%s_%s.py" % (stem, tag)


def _git_tracked(paths):
    """返回 paths 中已被 Git 跟踪的相对路径集合（只读查询）。"""
    rels = [os.path.relpath(p, HERE).replace("\\", "/") for p in paths]
    if not rels:
        return set()
    try:
        out = subprocess.check_output(
            ["git", "-C", HERE, "ls-files", "--", *rels],
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return set(rels)
    return set(x for x in out.decode("utf-8", "replace").splitlines() if x)


def find_stale_artifacts(build_dir, keep=3, max_age_days=14,
                         protected_prefixes=PROTECTED_TAG_PREFIXES,
                         now=None, tracked=None):
    """返回可安全删除的 (path, stem, tag, age_days) 列表。只读。"""
    if not os.path.isdir(build_dir):
        return []
    now = now or time.time()
    groups = {}
    for name in os.listdir(build_dir):
        m = ARTIFACT_RE.match(name)
        if not m:
            continue
        path = os.path.join(build_dir, name)
        if not os.path.isfile(path):
            continue
        groups.setdefault(m.group("stem"), []).append(
            (path, m.group("tag"), os.path.getmtime(path)))

    if tracked is None:
        tracked = _git_tracked([p for items in groups.values() for p, _, _ in items])
    stale = []
    for stem, items in groups.items():
        items.sort(key=lambda x: (x[1], x[2]), reverse=True)
        for path, tag, mtime in items[keep:]:
            if tag.startswith(tuple(protected_prefixes)):
                continue
            rel = os.path.relpath(path, HERE).replace("\\", "/")
            if rel in tracked or path in tracked or os.path.abspath(path) in tracked:
                continue
            age_days = (now - mtime) / 86400.0
            if age_days < max_age_days:
                continue
            stale.append((path, stem, tag, age_days))
    return stale


def clean_stale_artifacts(build_dir, keep=3, max_age_days=14,
                          protected_prefixes=PROTECTED_TAG_PREFIXES, now=None,
                          tracked=None):
    removed = []
    for path, stem, tag, age_days in find_stale_artifacts(
            build_dir, keep, max_age_days, protected_prefixes, now, tracked):
        real = os.path.realpath(path)
        if os.path.dirname(real) != os.path.realpath(build_dir):
            raise SystemExit("[CLEAN-REJECT] 拒绝删除 build/ 之外的文件: %s" % path)
        os.remove(real)
        removed.append((path, tag, age_days))
        print("[clean] 删除旧产物 %s（tag=%s, %.0f 天）" % (
            os.path.basename(path), tag, age_days))
    if not removed:
        print("[clean] 无超过 %d 天且超出保留份数 %d 的旧产物" % (max_age_days, keep))
    return removed


def verify_artifact(path, tag):
    if not os.path.exists(path):
        raise SystemExit("[VERIFY-REJECT] 产物不存在: %s" % path)
    if os.path.basename(path).find(tag) < 0:
        raise SystemExit("[VERIFY-REJECT] 产物文件名不含 BUILD_TAG: %s" % os.path.basename(path))
    raw = open(path, "rb").read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise SystemExit("[VERIFY-REJECT] 产物含 UTF-8 BOM")
    try:
        text = raw.decode("gbk")
    except UnicodeDecodeError as e:
        raise SystemExit("[VERIFY-REJECT] 产物不是合法 GBK: %s" % e)
    if not text.lstrip().startswith("# coding=gbk"):
        raise SystemExit("[VERIFY-REJECT] 产物首行不是 # coding=gbk")
    if 'BUILD_TAG = "%s"' % tag not in text:
        raise SystemExit("[VERIFY-REJECT] 产物内容 BUILD_TAG != %s" % tag)
    return len(raw), hashlib.sha256(raw).hexdigest()


def _load_builder(filename):
    path = os.path.join(HERE, filename)
    spec = importlib.util.spec_from_file_location("_p16_builder_" + filename[:-3], path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_build(args):
    cfg = TARGETS[args.target]
    tag = validate_tag(args.build_tag)
    if cfg["account_suffix"]:
        account = args.account or DEFAULT_ACCOUNT
    else:
        account = None

    name = artifact_name(args.target, account, tag)
    out = os.path.join(BUILD_DIR, name)

    if os.path.exists(out):
        raise SystemExit("[OVERWRITE-REJECT] 产物已存在，拒绝覆盖: %s（换 tag 或先人工确认）" % out)
    if _git_tracked([out]):
        raise SystemExit("[OVERWRITE-REJECT] 产物已被 Git 跟踪，拒绝覆盖: %s" % out)

    os.makedirs(BUILD_DIR, exist_ok=True)
    mod = _load_builder(cfg["builder"])

    if args.dry_run and cfg["kind"] != "exec":
        tmp_dir = tempfile.mkdtemp(prefix="p16_build_")
        tmp_out = os.path.join(tmp_dir, name)
        try:
            _invoke(cfg, mod, args, tag, tmp_out, dry_run_effective=False)
            size, sha = verify_artifact(tmp_out, tag)
            print("[DRY] %s ok size=%d sha256=%s（临时目录已清理，未落 build/）" % (
                name, size, sha[:16]))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return 0

    _invoke(cfg, mod, args, tag, out, dry_run_effective=args.dry_run)
    if args.dry_run:
        return 0

    size, sha = verify_artifact(out, tag)
    print("[A4] 产物: %s" % out)
    print("[A4] size=%d sha256=%s" % (size, sha))
    if args.clean:
        clean_stale_artifacts(BUILD_DIR, keep=args.keep, max_age_days=args.max_age_days)
    return 0


def _invoke(cfg, mod, args, tag, out, dry_run_effective):
    kind = cfg["kind"]
    if kind == "selfcontained":
        refresh = args.refresh_snapshot
        if refresh is None:
            refresh = not dry_run_effective
        # issue #13：仅 G2 全内置版要求 HOLD_DATES 非空（空账本会让存量持仓变孤儿）。
        # 其他 target 的 kind 不是 selfcontained，不走此分支，不受影响。
        mod.build(account=args.account or DEFAULT_ACCOUNT,
                  refresh_snapshot=refresh, pool=args.pool,
                  build_tag=tag, out_path=out,
                  require_hold_dates=not getattr(args, "allow_empty_hold_dates", False))
        return
    if kind == "exec":
        mod.build(dry_run=dry_run_effective, account=args.account,
                  port=args.port, capital=args.capital, live=args.live,
                  window=args.window, out_name=os.path.basename(out),
                  route=args.route, build_tag=tag)
        return
    mod.build(build_tag=tag, out_path=out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Project_16 统一构建入口（BUILD_TAG 进文件名）")
    ap.add_argument("--target", required=True, choices=sorted(TARGETS),
                    help="构建目标：%s" % ", ".join(sorted(TARGETS)))
    ap.add_argument("--build-tag", required=True, help="BUILD_TAG，必须形如 YYYYMMDD-HHMMSS")
    ap.add_argument("--account", default=None, help="账号（默认 67014907；非默认账号进文件名）")
    ap.add_argument("--pool", default=None, help="资金池 key（g2-selfcontained 同账号多池时必填）")
    ap.add_argument("--port", type=int, default=None, help="信号 hub 端口（g2-exec）")
    ap.add_argument("--capital", type=int, default=None, help="资金池金额（g2-exec）")
    ap.add_argument("--route", default=None, help="信号路由 g2/g2sbx/v13（g2-exec）")
    ap.add_argument("--window", default=None, help="覆盖执行窗口 HHMM-HHMM（仅联调）")
    ap.add_argument("--live", action="store_true", help="g2-exec 置 DRY_RUN=False（危险）")
    ap.add_argument("--refresh-snapshot", dest="refresh_snapshot", action="store_true",
                    default=None, help="构建前刷新 L3 快照（默认：真实构建刷新，dry-run 不刷新）")
    ap.add_argument("--no-refresh-snapshot", dest="refresh_snapshot", action="store_false",
                    help="跳过快照刷新（仅离线复现）")
    ap.add_argument("--dry-run", action="store_true", help="只校验，不落 build/")
    ap.add_argument("--allow-empty-hold-dates", action="store_true",
                    help="允许 g2-selfcontained HOLD_DATES 空映射（仅确认账户确实空仓时使用）")
    ap.add_argument("--no-clean", dest="clean", action="store_false", default=True,
                    help="构建后不清理旧 tagged 产物")
    ap.add_argument("--keep", type=int, default=3, help="每个 stem 保留最新份数（默认 3）")
    ap.add_argument("--max-age-days", type=float, default=14.0,
                    help="只清理超过该天数的旧产物（默认 14）")
    args = ap.parse_args(argv)
    if args.keep < 1:
        raise SystemExit("[ARG-REJECT] --keep 必须 >= 1")
    return run_build(args)


if __name__ == "__main__":
    sys.exit(main())
