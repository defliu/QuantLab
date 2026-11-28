# coding=utf-8
"""QMT 只写部署脚本（A3）：只落盘，不重启、不杀进程、不改配置。
能力：
- 部署：`--source` + `--target-dir` + `--build-tag` + `--sha256`；
  校验 GBK / 无 BOM / 首行 coding / BUILD_TAG / SHA256，备份旧文件到客户端目录之外，
  原子写入后再回读校验。
- 回滚：`--rollback <backup>` + `--target-dir` + `--sha256`；
  回滚前仍先备份当前目标，保证可再次回滚。
硬拒绝：目标路径落在交易版 `D:\\国金证券QMT交易端` 下（真钱账户，任何写入都不允许）。
本脚本不含 subprocess / 进程操作，禁止被扩展成重启器。
用法（示例）：
  python qmt_deploy_write_only.py --source build/strategy_p16_g2_selfcontained_70180771_20261130-095000.py
      --name strategy_p16_g2_selfcontained_70180771.py --target-dir "D:/QMT交易端模拟/python"
      --build-tag 20261130-095000 --sha256 <64hex>
  python qmt_deploy_write_only.py --rollback <backup.py> --target-dir "D:/QMT交易端模拟/python"
      --name strategy_p16_g2_selfcontained_70180771.py --sha256 <backup 64hex>
"""
from __future__ import print_function

import argparse
import hashlib
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FORBIDDEN_DIR = "D:\\国金证券QMT交易端"
DEFAULT_BACKUP_ROOT = "D:\\QMT_POOL\\_deploy_bak_write_only"
TAG_LINE_RE = re.compile(r'^BUILD_TAG\s*=\s*"(\d{8}-\d{6})"\s*$', re.M)
SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class DeployError(Exception):
    def __init__(self, code, msg):
        Exception.__init__(self, msg)
        self.code = code


def norm(path):
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def assert_not_forbidden(path):
    p = norm(path)
    f = norm(FORBIDDEN_DIR)
    if p == f or p.startswith(f + os.sep):
        raise DeployError(5, "[FORBIDDEN] 目标落在交易版目录 %s，硬拒绝" % FORBIDDEN_DIR)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_product(path, expected_tag, expected_sha):
    if not os.path.isfile(path):
        raise DeployError(2, "[VERIFY] 文件不存在: %s" % path)
    if not SHA_RE.match(expected_sha or ""):
        raise DeployError(2, "[VERIFY] --sha256 必须是 64 位十六进制")
    raw = open(path, "rb").read()
    if not raw:
        raise DeployError(2, "[VERIFY] 文件为空: %s" % path)
    if raw.startswith(b"\xef\xbb\xbf"):
        raise DeployError(3, "[ENCODING] 文件含 UTF-8 BOM: %s" % path)
    try:
        text = raw.decode("gbk")
    except UnicodeDecodeError as e:
        raise DeployError(3, "[ENCODING] 不是合法 GBK: %s" % e)
    if not text.lstrip().startswith("# coding=gbk"):
        raise DeployError(3, "[ENCODING] 首行必须是 # coding=gbk")
    tags = TAG_LINE_RE.findall(text)
    if len(tags) != 1:
        raise DeployError(4, "[TAG] BUILD_TAG 赋值应恰 1 处，实测 %d 处" % len(tags))
    if expected_tag and tags[0] != expected_tag:
        raise DeployError(4, "[TAG] BUILD_TAG=%s，期望 %s" % (tags[0], expected_tag))
    actual = hashlib.sha256(raw).hexdigest()
    if actual.lower() != expected_sha.lower():
        raise DeployError(2, "[VERIFY] SHA256 不符：实际 %s，期望 %s" % (actual, expected_sha))
    return tags[0], actual


def atomic_write(target, data):
    d = os.path.dirname(target)
    if not os.path.isdir(d):
        os.makedirs(d)
    tmp = target + ".deploy_tmp_%d" % os.getpid()
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def backup_target(target, backup_root, tag):
    if not os.path.exists(target):
        return None
    os.makedirs(backup_root, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = "%s_%s_%s.bak.py" % (
        os.path.splitext(os.path.basename(target))[0], tag or "notag", stamp)
    dst = os.path.join(backup_root, name)
    n = 1
    while os.path.exists(dst):
        dst = os.path.join(backup_root, "%s_%d.bak.py" % (os.path.splitext(name)[0], n))
        n += 1
    with open(target, "rb") as src, open(dst, "wb") as out:
        out.write(src.read())
        out.flush()
        os.fsync(out.fileno())
    if sha256_file(dst) != sha256_file(target):
        raise DeployError(6, "[BACKUP] 备份校验失败: %s" % dst)
    return dst


def resolve_target(target_dir, name):
    assert_not_forbidden(target_dir)
    if not name:
        raise DeployError(2, "[ARGS] 缺少 --name")
    if os.path.basename(name) != name or name in (".", ".."):
        raise DeployError(2, "[ARGS] --name 只能是文件名: %r" % name)
    target = os.path.join(target_dir, name)
    assert_not_forbidden(target)
    return target


def do_deploy(args):
    assert_not_forbidden(args.source)
    assert_not_forbidden(args.backup_dir)
    target = resolve_target(args.target_dir, args.name)
    if norm(args.backup_dir).startswith(norm(args.target_dir) + os.sep) or \
            norm(args.backup_dir) == norm(args.target_dir):
        raise DeployError(2, "[ARGS] 备份目录必须在客户端目录之外: %s" % args.backup_dir)
    tag, sha = validate_product(args.source, args.build_tag, args.sha256)
    data = open(args.source, "rb").read()
    print("[plan] source=%s" % args.source)
    print("[plan] target=%s" % target)
    print("[plan] BUILD_TAG=%s sha256=%s" % (tag, sha))
    if args.dry_run:
        print("[dry-run] 未写盘")
        return 0

    backup = backup_target(target, args.backup_dir, tag)
    if backup:
        print("[backup] %s" % backup)
    atomic_write(target, data)
    back = open(target, "rb").read()
    if hashlib.sha256(back).hexdigest() != sha:
        raise DeployError(7, "[VERIFY] 落盘后 SHA256 不符，请立即回滚（备份: %s）" % backup)
    print("[deploy] OK %s (%d bytes) BUILD_TAG=%s" % (target, len(back), tag))
    return 0


def do_rollback(args):
    assert_not_forbidden(args.rollback)
    assert_not_forbidden(args.backup_dir)
    target = resolve_target(args.target_dir, args.name)
    if norm(args.backup_dir).startswith(norm(args.target_dir) + os.sep) or \
            norm(args.backup_dir) == norm(args.target_dir):
        raise DeployError(2, "[ARGS] 备份目录必须在客户端目录之外: %s" % args.backup_dir)
    tag, sha = validate_product(args.rollback, args.build_tag, args.sha256)
    data = open(args.rollback, "rb").read()
    print("[plan] rollback=%s -> %s (BUILD_TAG=%s sha256=%s)" % (
        args.rollback, target, tag, sha))
    if args.dry_run:
        print("[dry-run] 未写盘")
        return 0
    backup = backup_target(target, args.backup_dir, "pre_rollback")
    if backup:
        print("[backup] 当前目标已备份: %s" % backup)
    atomic_write(target, data)
    if sha256_file(target) != sha:
        raise DeployError(7, "[VERIFY] 回滚后 SHA256 不符")
    print("[rollback] OK %s BUILD_TAG=%s" % (target, tag))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="QMT 只写部署（不重启、不杀进程）")
    ap.add_argument("--source", default=None, help="待部署产物")
    ap.add_argument("--rollback", default=None, help="回滚用的备份文件")
    ap.add_argument("--target-dir", required=True, help="客户端 python 目录（交易版硬拒绝）")
    ap.add_argument("--name", default=None, help="目标模型文件名（默认 source basename）")
    ap.add_argument("--build-tag", default=None, help="期望 BUILD_TAG（YYYYMMDD-HHMMSS）")
    ap.add_argument("--sha256", required=True, help="源文件/备份文件的 SHA256")
    ap.add_argument("--backup-dir", default=DEFAULT_BACKUP_ROOT,
                    help="旧文件备份目录（必须在客户端目录之外）")
    ap.add_argument("--dry-run", action="store_true", help="只校验并打印计划")
    args = ap.parse_args(argv)

    if bool(args.source) == bool(args.rollback):
        print("[ARGS] --source 与 --rollback 必须二选一", file=sys.stderr)
        return 2
    if args.name is None and args.source:
        args.name = os.path.basename(args.source)
    try:
        if args.source:
            return do_deploy(args)
        return do_rollback(args)
    except DeployError as e:
        print(str(e), file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
