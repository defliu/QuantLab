#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""repowiki 知识卡「证据与口径」落地工具（2026-11-04 立，T-20261104-001）

解决两件事：
  1. 结论可溯源：卡片里的数字必须挂 prov 块（口径 / 来源 / 复算 / 校验）。
  2. 写入不互踩：改卡片前先比指纹，别人改过就中止，不静默覆盖。

四种模式：
  seal    为全部卡片建立/刷新指纹基线（.provenance/lock.json）
  check   比对当前内容与基线，报 MODIFIED / ADDED / DELETED
  append  安全追加：指纹不符即中止（exit 3），绝不覆盖；成功后自动刷新该卡指纹
  lint    找出「新写的数字没有 prov 块」的段落（按标题日期与 cutoff 比较）

退出码：0 正常 / 1 有漂移 / 2 lint 违规 / 3 追加冲突 / 4 基线缺失或参数错 / 5 卡片不存在
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(errors="replace")
        sys.stderr.reconfigure(errors="replace")
    except Exception:
        pass

DEFAULT_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".qoder", "repowiki"
)
CARD_DIRS = ("knowledge/zh", "zh/content")
LOCK_NAME = "lock.json"
LOCK_SCHEMA = 1

PROV_RE = re.compile(r"<!--\s*prov\b(.*?)-->", re.S)
SECTION_RE = re.compile(r"^##\s+.*$", re.M)
DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
# 需要证据的口径型数字：百分比 / 年化类指标 / t 值
CLAIM_RE = re.compile(
    r"(\d+(?:\.\d+)?\s*%)|(年化|夏普|回撤|胜率|盈亏比|卡玛|ICIR|IC\s*=)"
    r"|(\bt\s*=\s*-?\d+(?:\.\d+)?)",
    re.I,
)
REQUIRED_KEYS = ("口径", "来源", "复算", "校验")
VALID_STATUS = ("VERIFIED", "PARTIAL", "UNVERIFIED", "STALE")


# ---------------------------------------------------------------- 基础设施


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rel_key(root, path):
    return os.path.relpath(path, root).replace("\\", "/")


def iter_cards(root):
    out = []
    for sub in CARD_DIRS:
        base = os.path.join(root, sub)
        if not os.path.isdir(base):
            continue
        for dirpath, _dirnames, filenames in os.walk(base):
            for name in filenames:
                if name.endswith(".md"):
                    out.append(os.path.join(dirpath, name))
    return sorted(out)


def lock_path(root):
    return os.path.join(root, ".provenance", LOCK_NAME)


def load_lock(root):
    p = lock_path(root)
    if not os.path.isfile(p):
        return None
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def save_lock(root, data):
    p = lock_path(root)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, p)


def atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def build_snapshot(root):
    entries = {}
    for p in iter_cards(root):
        st = os.stat(p)
        entries[rel_key(root, p)] = {
            "sha256": sha256_file(p),
            "size": st.st_size,
            "mtime": int(st.st_mtime),
        }
    return entries


# ---------------------------------------------------------------- prov 块解析


def parse_prov_block(body):
    """解析 prov 块正文，返回 (fields, errors)。"""
    fields = {}
    errors = []
    for raw in body.splitlines():
        line = raw.strip().rstrip(",")
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            errors.append("无法解析的行: %r" % raw.strip()[:60])
            continue
        k, v = line.split(":", 1)
        fields[k.strip()] = v.strip()
    for k in REQUIRED_KEYS:
        if not fields.get(k):
            errors.append("缺少字段: %s" % k)
    # 状态值只取首个 token，允许其后跟「（复核日期/说明）」，如 VERIFIED（2026-11-04 复算一致）
    status = re.split(r"[（(\s]", (fields.get("校验") or "").strip(), 1)
    if status and status[0].upper() not in VALID_STATUS:
        errors.append(
            "校验值非法: %r（应为 %s 之一）" % (fields.get("校验"), "/".join(VALID_STATUS))
        )
    return fields, errors


def extract_prov_blocks(section_text):
    return [m.group(1) for m in PROV_RE.finditer(section_text)]


# ---------------------------------------------------------------- 分段与 lint


def split_sections(text):
    """按二级标题切段，返回 [(heading, body)]，首段 heading 为空。"""
    parts = []
    matches = list(SECTION_RE.finditer(text))
    if not matches:
        return [("", text)]
    if matches[0].start() > 0:
        parts.append(("", text[: matches[0].start()]))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        heading = m.group(0).strip()
        parts.append((heading, text[m.end():end]))
    return parts


def section_date(heading):
    m = DATE_RE.search(heading)
    if not m:
        return None
    return "%s-%s-%s" % (m.group(1), m.group(2), m.group(3))


def lint_card(path, cutoff):
    """返回 [(heading, reason)]。"""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    problems = []
    for heading, body in split_sections(text):
        blocks = extract_prov_blocks(body)
        if blocks:
            for body_block in blocks:
                _fields, errors = parse_prov_block(body_block)
                if errors:
                    problems.append((heading or "(文首)", "prov 块不合法: " + "; ".join(errors)))
            continue
        if not CLAIM_RE.search(body):
            continue
        d = section_date(heading)
        if d is not None and d >= cutoff:
            problems.append((heading, "含口径型数字但缺 prov 块"))
        elif heading.startswith("## 证据与口径"):
            problems.append((heading, "证据段缺 prov 块"))
    return problems


# ---------------------------------------------------------------- 命令实现


def cmd_seal(args):
    root = args.root
    snap = build_snapshot(root)
    data = {
        "schema": LOCK_SCHEMA,
        "sealed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "root": os.path.basename(root.rstrip("/\\")) or root,
        "count": len(snap),
        "files": snap,
    }
    save_lock(root, data)
    print("[SEAL] %d 篇卡片已封存 -> %s" % (len(snap), lock_path(root)))
    return 0


def cmd_check(args):
    root = args.root
    lock = load_lock(root)
    if lock is None:
        print("[NO-BASELINE] 未找到基线 %s，先跑 seal" % lock_path(root))
        return 4
    base = lock.get("files", {})
    cur = build_snapshot(root)
    modified = sorted(k for k in cur if k in base and cur[k]["sha256"] != base[k]["sha256"])
    added = sorted(k for k in cur if k not in base)
    deleted = sorted(k for k in base if k not in cur)
    for k in modified:
        print("[MODIFIED] %s" % k)
    for k in added:
        print("[ADDED]    %s" % k)
    for k in deleted:
        print("[DELETED]  %s" % k)
    total = len(modified) + len(added) + len(deleted)
    if total == 0:
        print("[OK] %d 篇卡片与基线一致（sealed_at=%s）" % (len(cur), lock.get("sealed_at")))
        return 0
    print("[DRIFT] 共 %d 项差异（modified=%d added=%d deleted=%d）"
          % (total, len(modified), len(added), len(deleted)))
    return 1


def _resolve_card(root, card_arg):
    p = card_arg
    if not os.path.isabs(p):
        p = os.path.join(root, p.replace("\\", "/"))
    return os.path.normpath(p)


def cmd_append(args):
    root = args.root
    card = _resolve_card(root, args.card)
    if not os.path.isfile(card):
        print("[MISSING] 卡片不存在: %s" % card)
        return 5
    body_path = args.body
    if not os.path.isfile(body_path):
        print("[MISSING] 正文文件不存在: %s" % body_path)
        return 4
    with open(body_path, "r", encoding="utf-8") as f:
        body = f.read().rstrip("\n")
    if not body.strip():
        print("[EMPTY] 正文为空，拒绝追加")
        return 4

    lock = load_lock(root)
    key = rel_key(root, card)
    cur_sha = sha256_file(card)
    if lock is None:
        print("[NO-BASELINE] 未找到基线，先跑 seal（拒绝在无基线状态下写入）")
        return 4
    base = lock.get("files", {}).get(key)
    if base is None and not args.allow_drift:
        print("[UNTRACKED] 该卡不在基线内: %s（加 --allow-drift 强写）" % key)
        return 3
    if base is not None and base["sha256"] != cur_sha and not args.allow_drift:
        print("[CONFLICT] 卡片自封存后被改过，已中止（未写入任何内容）: %s" % key)
        print("          基线 sha=%s" % base["sha256"][:12])
        print("          当前 sha=%s" % cur_sha[:12])
        print("          处置：先人工合并/确认，再 seal 刷新基线；确需覆盖加 --allow-drift")
        return 3

    with open(card, "r", encoding="utf-8") as f:
        original = f.read()
    addition = ""
    if args.heading:
        addition += "\n\n## %s\n" % args.heading.strip()
    addition += "\n" + body + "\n"
    new_text = original.rstrip("\n") + addition
    atomic_write(card, new_text)

    st = os.stat(card)
    lock.setdefault("files", {})[key] = {
        "sha256": sha256_file(card),
        "size": st.st_size,
        "mtime": int(st.st_mtime),
    }
    lock["count"] = len(lock["files"])
    lock["last_append"] = {
        "file": key,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "drift_forced": bool(
            args.allow_drift and (base is None or base["sha256"] != cur_sha)
        ),
    }
    save_lock(root, lock)
    print("[APPEND] 已追加 %d 字符 -> %s（指纹已刷新）" % (len(addition), key))
    return 0


def cmd_lint(args):
    root = args.root
    cards = iter_cards(root)
    if args.card:
        pat = args.card
        cards = [p for p in cards if pat in rel_key(root, p)]
    hits = 0
    for p in cards:
        problems = lint_card(p, args.cutoff)
        if problems:
            hits += len(problems)
            print("[LINT] %s" % rel_key(root, p))
            for heading, reason in problems:
                print("       %s :: %s" % (heading[:60], reason))
    if hits == 0:
        print("[OK] %d 篇卡片无证据缺口（cutoff=%s）" % (len(cards), args.cutoff))
        return 0
    print("[LINT] 共 %d 处缺口（cutoff=%s）" % (hits, args.cutoff))
    return 2 if args.strict else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="repowiki 证据与口径工具")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="repowiki 根目录")
    sub = ap.add_subparsers(dest="mode", required=True)

    sub.add_parser("seal", help="建立/刷新指纹基线")

    sub.add_parser("check", help="比对当前内容与基线")

    p_app = sub.add_parser("append", help="安全追加（指纹不符即中止）")
    p_app.add_argument("--card", required=True, help="卡片相对路径（相对 repowiki 根）")
    p_app.add_argument("--body", required=True, help="要追加的正文文件")
    p_app.add_argument("--heading", default=None, help="插入的二级标题（可选）")
    p_app.add_argument("--allow-drift", action="store_true", help="指纹不符仍写入（留痕）")

    p_lint = sub.add_parser("lint", help="检查新写数字是否带 prov 块")
    p_lint.add_argument("--cutoff", default="2026-11-04", help="只检查该日期及以后的段落")
    p_lint.add_argument("--card", default=None, help="只检查路径包含该子串的卡片")
    p_lint.add_argument("--strict", action="store_true", help="有缺口时退出码 2")

    args = ap.parse_args(argv)
    if not os.path.isdir(args.root):
        print("[MISSING] repowiki 根目录不存在: %s" % args.root)
        return 4
    if args.mode == "seal":
        return cmd_seal(args)
    if args.mode == "check":
        return cmd_check(args)
    if args.mode == "append":
        return cmd_append(args)
    if args.mode == "lint":
        return cmd_lint(args)
    return 4


if __name__ == "__main__":
    sys.exit(main())
