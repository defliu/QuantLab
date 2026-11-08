#!/usr/bin/env python3
"""trae_sessions_archive.py 离线回归（临时目录，不碰真实资产）。"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

CLI = Path(__file__).resolve().parent / "trae_sessions_archive.py"
FAILS = []
CHECKS = [0]


def check(cond, name):
    CHECKS[0] += 1
    if not cond:
        FAILS.append(name)
        print("[FAIL] %s" % name)


def run(*args):
    p = subprocess.run([sys.executable, str(CLI), *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    return p.returncode, p.stdout, p.stderr


def make_source(src: Path):
    src.mkdir(parents=True)
    (src / "projects").mkdir()
    (src / "README.md").write_text("# readme\n", encoding="utf-8")
    (src / "index.md").write_text("# index\n", encoding="utf-8")
    (src / "orphan_topics.md").write_text("# orphan\n", encoding="utf-8")
    (src / "messages.jsonl").write_text('{"a":1}\n', encoding="utf-8")
    (src / "projects" / "QuantLab.md").write_text("中文纪要\n", encoding="utf-8")
    (src / "sessions.jsonl").write_text(
        json.dumps({"session_id": "s1"}) + "\n" + json.dumps({"session_id": "s2"}) + "\n",
        encoding="utf-8")


def main():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        src, out = base / "memory" / "trae", base / "archive"
        make_source(src)

        rc, out1, _ = run("--backup", "--src", str(src), "--out", str(out), "--keep", "3")
        zips = sorted(out.glob("trae_sessions_*.zip"))
        check(rc == 0 and len(zips) == 1 and "[BACKUP]" in out1, "backup 生成归档")
        check("2 会话" in out1, "backup 统计会话数")

        zp = zips[0]
        with zipfile.ZipFile(zp) as zf:
            names = set(zf.namelist())
            m = json.loads(zf.read("manifest.json").decode("utf-8"))
        check("manifest.json" in names and "projects/QuantLab.md" in names, "zip 含清单与项目纪要")
        check(m["schema"] == "trae.archive.v1" and m["sessions"] == 2, "manifest schema 与会话数")
        check(len(m["files"]) == 6 and all("sha256" in e for e in m["files"]), "manifest 文件清单")

        rc, out2, _ = run("--verify", str(zp))
        check(rc == 0 and "[VERIFY] OK" in out2, "verify 正常归档")

        corrupt = base / "corrupt.zip"
        with zipfile.ZipFile(zp) as zin, zipfile.ZipFile(corrupt, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "index.md":
                    data = b"tampered\n"
                zout.writestr(item, data)
        rc, _, err = run("--verify", str(corrupt))
        check(rc == 2 and "校验失败" in err, "verify 拒绝被篡改文件")

        evil = base / "evil.zip"
        with zipfile.ZipFile(evil, "w") as zf:
            zf.writestr("manifest.json", json.dumps({
                "schema": "trae.archive.v1", "created_at": "-", "sessions": 0,
                "files": [{"path": "../escape.txt", "size": 3, "sha256": "x"}]}))
            zf.writestr("../escape.txt", b"bad")
        rc, _, err = run("--verify", str(evil))
        check(rc == 2 and "路径不安全" in err, "verify 拒绝 zip-slip 路径")

        dst = base / "restored"
        rc, out3, _ = run("--restore", str(zp), "--to", str(dst))
        check(rc == 0 and "[RESTORE]" in out3, "restore 到空目录")
        check((dst / "projects" / "QuantLab.md").read_bytes() ==
              (src / "projects" / "QuantLab.md").read_bytes(),
              "restore 内容逐字节一致（含中文）")
        check((dst / "sessions.jsonl").read_text(encoding="utf-8").count("session_id") == 2,
              "restore 会话数据完整")

        (dst / "index.md").write_text("KEEP ME", encoding="utf-8")
        rc, _, err = run("--restore", str(zp), "--to", str(dst))
        check(rc == 3 and "BLOCKED" in err, "restore 默认不覆盖已有文件")
        check((dst / "index.md").read_text(encoding="utf-8") == "KEEP ME", "被阻挡时原文件未动")
        rc, out4, _ = run("--restore", str(zp), "--to", str(dst), "--force")
        check(rc == 0 and "--force" in out4 and (dst / "index.md").read_text(encoding="utf-8") == "# index\n",
              "--force 覆盖")

        rc, out5, _ = run("--list", "--out", str(out))
        check(rc == 0 and "[LIST] 1 份归档" in out5, "list 列出归档")

        rc, out6, _ = run("--freshness", "--out", str(out), "--max-age-days", "14")
        check(rc == 0 and "[FRESHNESS]" in out6, "freshness 新鲜归档通过")

        empty = base / "empty"
        rc, _, err = run("--freshness", "--out", str(empty), "--max-age-days", "14")
        check(rc == 2 and "没有任何归档" in err, "freshness 无归档返回 2")

        nosrc = base / "nosrc"
        nosrc.mkdir()
        rc, _, err = run("--backup", "--src", str(nosrc), "--out", str(base / "out2"))
        check(rc == 2 and "源资产缺失" in err and "export_trae_sessions.mjs" in err,
              "缺源目录拒绝并指路重跑")

        for stamp in ("20260101-000000", "20260102-000000", "20260103-000000", "20260104-000000"):
            (out / ("trae_sessions_%s.zip" % stamp)).write_bytes(b"old")
        rc, _, _ = run("--backup", "--src", str(src), "--out", str(out), "--keep", "3")
        check(rc == 0, "backup（带旧归档）")
        remaining = sorted(out.glob("trae_sessions_*.zip"))
        check(len(remaining) == 3, "--keep 只保留最近 N 份")
        check("trae_sessions_20260101-000000.zip" not in [p.name for p in remaining],
              "--keep 淘汰最旧归档")

        rc, _, _ = run()
        check(rc == 2, "缺模式参数拒绝")

    print("\n[RESULT] %d 项，%d 失败" % (CHECKS[0], len(FAILS)))
    if FAILS:
        for n in FAILS:
            print("  - %s" % n)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
