#!/usr/bin/env python3
"""检索 TRAE 会话明文资产（memory/trae/）。

数据源由 scripts/export_trae_sessions.mjs 生成，本脚本只读。
整包 Markdown 过大，不要用 Read 整篇读进上下文；用本脚本按关键词定位，再用 --id 展开。

退出码：0 = 成功且有结果；1 = 无命中；2 = 数据缺失或参数错误。
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "memory" / "trae"
FIELDS = ("topic", "intent", "action", "outcome", "learned")
EXIT_NO_MATCH = 1
EXIT_DATA_MISSING = 2


def load_sessions(path: Path):
    if not path.is_file():
        raise FileNotFoundError(path)
    sessions = []
    bad = 0
    with io.open(path, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                sessions.append(json.loads(line))
            except json.JSONDecodeError as exc:
                bad += 1
                print("[WARN] %s 第 %d 行解析失败，已跳过：%s" % (path.name, lineno, exc), file=sys.stderr)
    return sessions, bad


def build_units(sessions):
    units = []
    for s in sessions:
        base = {
            "session_id": s.get("session_id") or "",
            "project": s.get("project") or "",
            "session_start": s.get("start_time") or "",
        }
        for topic in s.get("topics") or []:
            units.append(dict(base, time=topic.get("time") or "", field="topic",
                              text=topic.get("summary") or "", message_id=""))
        for msg in s.get("messages") or []:
            mb = dict(base, time=msg.get("time") or "", message_id=msg.get("message_id") or "")
            if msg.get("intent"):
                units.append(dict(mb, field="intent", text=str(msg["intent"])))
            actions = [str(a) for a in (msg.get("actions") or []) if a]
            if actions:
                units.append(dict(mb, field="action", text=" ; ".join(actions)))
            if msg.get("outcome"):
                units.append(dict(mb, field="outcome", text=str(msg["outcome"])))
            for item in msg.get("learned") or []:
                if item:
                    units.append(dict(mb, field="learned", text=str(item)))
    return units


def date_key(value):
    return (value or "")[:10].replace("-", "")


def parse_date(value, label):
    key = (value or "").replace("-", "").strip()
    if len(key) != 8 or not key.isdigit():
        raise ValueError("%s 必须是 YYYY-MM-DD 或 YYYYMMDD：%r" % (label, value))
    return key


def matches(unit, terms, fields, project, since, until, any_mode):
    if fields and unit["field"] not in fields:
        return False
    if project and unit["project"].lower() != project.lower():
        return False
    day = date_key(unit["time"])
    if since and day < since:
        return False
    if until and day > until:
        return False
    hay = unit["text"].lower()
    return any(t in hay for t in terms) if any_mode else all(t in hay for t in terms)


def snippet(text, terms, width):
    flat = " ".join(str(text).split())
    if width <= 0 or len(flat) <= width:
        return flat
    low = flat.lower()
    positions = [low.find(t) for t in terms if low.find(t) >= 0]
    pos = min(positions) if positions else 0
    start = max(0, pos - width // 3)
    end = min(len(flat), start + width)
    return ("..." if start else "") + flat[start:end] + ("..." if end < len(flat) else "")


def print_search(results, args, total):
    if args.json:
        payload = {
            "query": args.query,
            "terms": args.query.split(),
            "filters": {
                "field": args.field or [],
                "project": args.project,
                "since": args.since,
                "until": args.until,
                "any": args.any,
            },
            "total": total,
            "returned": len(results),
            "results": results,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    terms = [t.lower() for t in args.query.split()]
    print("[HIT] %d 条（总命中 %d，返回 %d）" % (total, total, len(results)))
    for r in results:
        print("%s | %s | %-7s | %s | %s" % (
            r["time"], r["project"], r["field"], r["session_id"],
            snippet(r["text"], terms, args.width)))
    if total > len(results):
        print("[TRUNCATED] 还有 %d 条，用 --limit 放宽" % (total - len(results)))


def print_session(session):
    print("# %s | %s | %s" % (session.get("start_time") or "-",
                              session.get("project") or "-", session.get("session_id") or "-"))
    print("")
    topics = session.get("topics") or []
    if topics:
        print("## 主题摘要（%d）" % len(topics))
        print("")
        for t in topics:
            print("- %s | %s" % (t.get("time") or "", t.get("summary") or ""))
        print("")
    print("## 摘要消息（%d）" % len(session.get("messages") or []))
    print("")
    for m in session.get("messages") or []:
        print("### %s" % (m.get("time") or ""))
        print("- 意图：%s" % (m.get("intent") or ""))
        for a in m.get("actions") or []:
            print("- 动作：%s" % a)
        print("- 结果：%s" % (m.get("outcome") or ""))
        for l in m.get("learned") or []:
            print("- 经验：%s" % l)
        print("")


def print_stats(sessions, units, path, bad):
    times = sorted(u["time"] for u in units if u["time"])
    mtime = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    print("数据文件：%s（mtime %s）" % (path, mtime))
    print("会话 %d | 主题 %d | 摘要 %d | 可检索单元 %d | 解析失败行 %d" % (
        len(sessions), sum(len(s.get("topics") or []) for s in sessions),
        sum(len(s.get("messages") or []) for s in sessions), len(units), bad))
    print("时间范围：%s ~ %s" % (times[0] if times else "-", times[-1] if times else "-"))
    for label, keys in (
        ("按项目", Counter(s.get("project") or "-" for s in sessions)),
        ("按月份", Counter((u["time"] or "")[:7] or "-" for u in units if u["field"] == "intent")),
        ("按字段", Counter(u["field"] for u in units)),
    ):
        print("%s：%s" % (label, ", ".join("%s=%d" % kv for kv in sorted(keys.items()))))


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="检索 TRAE 会话资产（memory/trae/）。主题摘要多为英文，中文查不到时换英文锚点。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python scripts/trae_memory_search.py --stats\n"
            "  python scripts/trae_memory_search.py -q \"F5 死代码\"\n"
            "  python scripts/trae_memory_search.py -q \"dead code\" --field topic --since 2026-09-01\n"
            "  python scripts/trae_memory_search.py --id 6aa4b1a2\n"
        ),
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("-q", "--query", help="关键词，空格分隔；默认全部命中（AND），--any 改 OR")
    mode.add_argument("--id", help="展开某会话全文，支持 session_id 前缀")
    mode.add_argument("--stats", action="store_true", help="资产概览")
    ap.add_argument("--field", action="append", choices=FIELDS, help="只搜指定字段，可重复")
    ap.add_argument("--project", help="按项目过滤（大小写不敏感）")
    ap.add_argument("--since", help="起始日期 YYYY-MM-DD / YYYYMMDD")
    ap.add_argument("--until", help="截止日期 YYYY-MM-DD / YYYYMMDD")
    ap.add_argument("--any", action="store_true", help="任一关键词命中即算（默认需全部命中）")
    ap.add_argument("--limit", type=int, default=20, help="最多返回条数，默认 20")
    ap.add_argument("--width", type=int, default=160, help="片段宽度，0 = 不截断，默认 160")
    ap.add_argument("--json", action="store_true", help="输出 JSON（供脚本消费）")
    ap.add_argument("--root", default=str(DEFAULT_ROOT), help="资产目录，默认 memory/trae/")
    args = ap.parse_args(argv)

    if args.limit < 1 or args.width < 0:
        ap.error("--limit 须 >=1，--width 须 >=0")
    if not any([args.query, args.id, args.stats]):
        ap.error("须指定 -q / --id / --stats 之一")
    try:
        since = parse_date(args.since, "--since") if args.since else None
        until = parse_date(args.until, "--until") if args.until else None
    except ValueError as exc:
        ap.error(str(exc))

    path = Path(args.root) / "sessions.jsonl"
    try:
        sessions, bad = load_sessions(path)
    except FileNotFoundError:
        print("[ERROR] 找不到 %s；先跑 node scripts/export_trae_sessions.mjs 重新导出" % path,
              file=sys.stderr)
        return EXIT_DATA_MISSING

    units = build_units(sessions)

    if args.stats:
        print_stats(sessions, units, path, bad)
        return 0

    if args.id:
        hits = [s for s in sessions if (s.get("session_id") or "").startswith(args.id)]
        if not hits:
            print("[NO-MATCH] 没有 session_id 以 %r 开头的会话" % args.id)
            return EXIT_NO_MATCH
        if len(hits) > 1:
            print("[ERROR] 前缀 %r 匹配到 %d 个会话，请给更长的前缀：%s" % (
                args.id, len(hits), ", ".join((s.get("session_id") or "")[:12] for s in hits)))
            return EXIT_DATA_MISSING
        s = hits[0]
        if args.json:
            print(json.dumps(s, ensure_ascii=False, indent=2))
        else:
            print_session(s)
        return 0

    terms = [t.lower() for t in args.query.split()]
    if not terms:
        ap.error("-q 不能为空")
    results = [u for u in units if matches(u, terms, args.field, args.project, since, until, args.any)]
    results.sort(key=lambda u: (u["time"], u["session_id"], u["field"]), reverse=True)
    total = len(results)
    shown = results[:args.limit]
    if not shown:
        if args.json:
            print(json.dumps({"query": args.query, "total": 0, "results": []}, ensure_ascii=False))
        else:
            print("[NO-MATCH] %r 无命中；主题摘要多为英文，试试英文锚点" % args.query)
        return EXIT_NO_MATCH
    print_search(shown, args, total)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
