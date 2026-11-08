#!/usr/bin/env python3
"""TRAE 会话资产备份 / 校验 / 恢复。

memory/trae/ 被 .gitignore 忽略，且 TRAE 源目录会定期清理；本脚本把当前归档
打成带 sha256 清单的 zip，落到仓库外的归档目录（默认 archive/trae_sessions/，
该目录同样不入库），换机时拷走 zip 用 --restore 解开即可。

退出码：0 = 成功；2 = 源缺失/校验失败/参数错误；3 = 恢复被已有文件阻挡。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = ROOT / "memory" / "trae"
DEFAULT_OUT = ROOT / "archive" / "trae_sessions"
MANIFEST = "manifest.json"
ARCHIVE_GLOB = ("README.md", "index.md", "sessions.jsonl", "messages.jsonl",
                "orphan_topics.md", "digest.md", "digest.json")
ZIP_PREFIX = "trae_sessions_"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def collect(src: Path):
    files = []
    for rel in ARCHIVE_GLOB:
        p = src / rel
        if p.is_file():
            files.append(p)
    proj = src / "projects"
    if proj.is_dir():
        files.extend(sorted(p for p in proj.glob("*.md") if p.is_file()))
    return files


def rel_name(p: Path, src: Path):
    return p.relative_to(src).as_posix()


def build_manifest(src: Path, files):
    entries = []
    for p in files:
        data = p.read_bytes()
        entries.append({
            "path": rel_name(p, src),
            "size": len(data),
            "sha256": sha256_bytes(data),
        })
    sessions_path = src / "sessions.jsonl"
    sessions = 0
    if sessions_path.is_file():
        with io.open(sessions_path, encoding="utf-8") as fh:
            sessions = sum(1 for line in fh if line.strip())
    return {
        "schema": "trae.archive.v1",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source_root": "memory/trae",
        "sessions": sessions,
        "files": entries,
    }


def do_backup(src: Path, out: Path, keep: int):
    files = collect(src)
    if not (src / "sessions.jsonl").is_file():
        print("[ERROR] 源资产缺失：%s；先跑 node scripts/export_trae_sessions.mjs" % (src / "sessions.jsonl"),
              file=sys.stderr)
        return 2
    manifest = build_manifest(src, files)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = out / ("%s%s.zip" % (ZIP_PREFIX, stamp))
    tmp = out / (target.name + ".tmp")
    payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST, payload)
        for p in files:
            zf.write(p, rel_name(p, src))
    os.replace(tmp, target)
    print("[BACKUP] %s（%d 文件 / %d 会话 / %.1f KB）" % (
        target, len(files), manifest["sessions"], target.stat().st_size / 1024))
    zips = sorted(out.glob("%s*.zip" % ZIP_PREFIX), key=lambda p: p.name, reverse=True)
    for old in zips[keep:]:
        old.unlink()
        print("[PRUNE] %s" % old.name)
    return 0


def read_manifest(zf: zipfile.ZipFile):
    try:
        return json.loads(zf.read(MANIFEST).decode("utf-8"))
    except (KeyError, ValueError) as exc:
        raise ValueError("归档缺少有效 %s：%s" % (MANIFEST, exc))


def verify_zip(path: Path):
    with zipfile.ZipFile(path) as zf:
        manifest = read_manifest(zf)
        for entry in manifest["files"]:
            name = entry["path"]
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError("归档内路径不安全：%s" % name)
            data = zf.read(name)
            if len(data) != entry["size"] or sha256_bytes(data) != entry["sha256"]:
                raise ValueError("校验失败：%s" % name)
    return manifest


def do_verify(path: Path):
    try:
        manifest = verify_zip(path)
    except (ValueError, zipfile.BadZipFile, KeyError) as exc:
        print("[FAIL] %s" % exc, file=sys.stderr)
        return 2
    print("[VERIFY] OK：%d 文件 / %d 会话 / 生成于 %s" % (
        len(manifest["files"]), manifest.get("sessions", -1), manifest.get("created_at", "-")))
    return 0


def do_restore(path: Path, to: Path, force: bool):
    try:
        manifest = verify_zip(path)
    except (ValueError, zipfile.BadZipFile, KeyError) as exc:
        print("[FAIL] 恢复前校验失败：%s" % exc, file=sys.stderr)
        return 2
    existing = [e["path"] for e in manifest["files"] if (to / e["path"]).is_file()]
    if existing and not force:
        print("[BLOCKED] 目标目录已有 %d 个同名文件（如 %s）；加 --force 才覆盖" % (
            len(existing), existing[0]), file=sys.stderr)
        return 3
    to.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path) as zf:
        for entry in manifest["files"]:
            name = entry["path"]
            if name.startswith("/") or ".." in Path(name).parts:
                print("[FAIL] 归档内路径不安全：%s" % name, file=sys.stderr)
                return 2
            dst = to / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(zf.read(name))
    print("[RESTORE] %d 文件已恢复到 %s%s" % (
        len(manifest["files"]), to, "" if not force else "（--force 覆盖）"))
    return 0


def do_list(out: Path):
    zips = sorted(out.glob("%s*.zip" % ZIP_PREFIX), reverse=True)
    if not zips:
        print("[EMPTY] %s 下还没有归档；跑 --backup" % out)
        return 0
    print("[LIST] %d 份归档" % len(zips))
    for p in zips:
        try:
            with zipfile.ZipFile(p) as zf:
                m = json.loads(zf.read(MANIFEST).decode("utf-8"))
            print("  %s | %.1f KB | %s 会话 | %s" % (
                p.name, p.stat().st_size / 1024, m.get("sessions", "?"), m.get("created_at", "-")))
        except (zipfile.BadZipFile, KeyError, ValueError):
            print("  %s | [损坏]" % p.name)
    return 0


def do_freshness(out: Path, max_age_days: int):
    zips = sorted(out.glob("%s*.zip" % ZIP_PREFIX), reverse=True)
    if not zips:
        print("[STALE] 没有任何归档；跑 --backup", file=sys.stderr)
        return 2
    age = (datetime.now() - datetime.fromtimestamp(zips[0].stat().st_mtime)).total_seconds() / 86400.0
    print("[FRESHNESS] 最新归档 %s，龄期 %.2f 天（阈值 %d 天）" % (zips[0].name, age, max_age_days))
    if age > max_age_days:
        print("[STALE] 归档已过期；跑 --backup 重新归档", file=sys.stderr)
        return 2
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="TRAE 会话资产备份 / 校验 / 恢复")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--backup", action="store_true", help="打包当前 memory/trae/")
    mode.add_argument("--verify", metavar="ZIP", help="校验归档 sha256 清单")
    mode.add_argument("--restore", metavar="ZIP", help="解包归档")
    mode.add_argument("--list", action="store_true", help="列出已有归档")
    mode.add_argument("--freshness", action="store_true", help="检查最新归档龄期")
    ap.add_argument("--src", default=str(DEFAULT_SRC), help="资产源目录")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="归档目录（默认 archive/trae_sessions/，不入库）")
    ap.add_argument("--to", default=str(DEFAULT_SRC), help="--restore 的目标目录")
    ap.add_argument("--keep", type=int, default=5, help="--backup 保留最近 N 份，默认 5")
    ap.add_argument("--force", action="store_true", help="--restore 允许覆盖已有文件")
    ap.add_argument("--max-age-days", type=int, default=14, help="--freshness 阈值，默认 14 天")
    args = ap.parse_args(argv)
    if args.keep < 1:
        ap.error("--keep 须 >=1")

    src, out = Path(args.src), Path(args.out)
    if args.backup:
        return do_backup(src, out, args.keep)
    if args.verify:
        return do_verify(Path(args.verify))
    if args.restore:
        return do_restore(Path(args.restore), Path(args.to), args.force)
    if args.list:
        return do_list(out)
    if args.freshness:
        return do_freshness(out, args.max_age_days)
    ap.error("须指定 --backup / --verify / --restore / --list / --freshness 之一")
    return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
