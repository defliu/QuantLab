#!/usr/bin/env python3
"""把 TRAE 会话资产里的经验条目与主题摘要做成可复现的主题索引。

产出 memory/trae/digest.md（人读）与 digest.json（机器可读），两者随
trae_sessions_archive.py 一起打包备份。

边界：机器聚类 + 去重 + 与 AGENTS.md 锚点对照，**不是逐条独立复算**；
所有条目一律视为历史快照，数字/口径默认 UNVERIFIED，引用前必须复核。
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
from collections import Counter, OrderedDict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = ROOT / "memory" / "trae"

TOPICS = [
    ("DE 协作与独立复算", ["DE", "deveco", "opencode", "audit_r8", "复算", "审核", "委派", "任务书"]),
    ("QMT / 内置策略 / 执行壳", ["QMT", "passorder", "BUILD_TAG", "沙箱", "白名单", "执行壳", "hub", "xtquant", "GBK", "BOM"]),
    ("数据源与口径", ["口径", "Tushare", "F2", "F3", "F5", "面板", "特征", "数据日", "amount", "parquet"]),
    ("调度与计划任务", ["定时任务", "ps1", "schtasks", "计划任务", "调度", "模型降级", "Qoder", "TRAE", "盘后监控"]),
    ("风控 / 资金 / 账号", ["止损", "资金", "回撤", "夏普", "仓位", "额度", "账号", "本金", "capital"]),
    ("选股 / 候选 / 评分", ["候选", "TOP_N", "选股", "红线", "宇宙", "评分", "top10", "持仓数"]),
    ("对账 / 账本 / 成交", ["对账", "账本", "持仓", "成交", "委托", "孤儿", "ledger", "FILL"]),
    ("通知 / 飞书 / 告警", ["飞书", "推送", "告警", "卡片", "Lark", "lark-cli"]),
    ("研究 / 回测 / 证伪", ["回测", "IC", "年化", "实证", "证伪", "网格", "OOS", "样本外"]),
    ("离线数据 / 网盘", ["夸克", "网盘", "astock", "离线包", "供应商"]),
    ("模拟仓 / 盈亏快照", ["浮盈", "浮亏", "总市值", "减仓", "主力净", "明星股", "模拟仓", "止盈提醒", "板块集中度", "净盈亏", "持仓票"]),
    ("TraeWORK 消息桥 / 本机环境", ["inbox", "outbox", "GameViewer", "AlibabaProtect", "内核级", "会话相互独立", "每台机器", "目录已存在"]),
]

HISTORICAL_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}|\b\d{8}\b|\d+(?:\.\d+)?%|[+-]?\d+\.\d+\s*(?:pp|元|万|亿)"
    r"|今日|昨日|当日|当天|本周|上周|截至|实测|已修|已上线|当前)"
)


def load_jsonl(path: Path):
    if not path.is_file():
        raise FileNotFoundError(path)
    rows = []
    with io.open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def classify(text):
    low = str(text).lower()
    for name, keys in TOPICS:
        if any(k.lower() in low for k in keys):
            return name
    return "其它 / 未归类"


def norm(text):
    return " ".join(str(text).split()).strip()


def build(messages, sessions, agents_text, top_n):
    items = OrderedDict()
    for msg in messages:
        date = (msg.get("time") or "")[:10]
        sid = msg.get("session_id") or ""
        for raw in msg.get("learned") or []:
            text = norm(raw)
            if not text:
                continue
            key = text.lower()
            rec = items.get(key)
            if rec is None:
                rec = {
                    "text": text,
                    "topic": classify(text),
                    "historical": bool(HISTORICAL_RE.search(text)),
                    "count": 0,
                    "sessions": [],
                    "first_date": date,
                }
                items[key] = rec
            rec["count"] += 1
            if sid and sid not in rec["sessions"]:
                rec["sessions"].append(sid)

    topic_names = [t[0] for t in TOPICS] + ["其它 / 未归类"]
    grouped = OrderedDict((name, []) for name in topic_names)
    for rec in items.values():
        grouped[rec["topic"]].append(rec)

    agents_low = agents_text.lower()
    anchors = {}
    for name, keys in TOPICS:
        anchors[name] = [k for k in keys[:4] if k.lower() in agents_low]

    topics = []
    for s in sessions:
        for t in s.get("topics") or []:
            topics.append({
                "time": t.get("time") or "",
                "session_id": s.get("session_id") or "",
                "project": s.get("project") or "",
                "summary": norm(t.get("summary")),
                "topic": classify(t.get("summary")),
            })
    topics.sort(key=lambda x: x["time"])

    return {
        "schema": "trae.digest.v1",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "memory/trae/messages.jsonl + sessions.jsonl",
        "reproduce": "python scripts/trae_memory_digest.py",
        "boundary": "机器聚类，未经逐条独立复算；历史快照不是权威结论，数字/口径默认 UNVERIFIED",
        "counts": {
            "learned_raw": sum(len(m.get("learned") or []) for m in messages),
            "learned_unique": len(items),
            "topics": len(topics),
            "sessions": len(sessions),
        },
        "topic_stats": [
            {
                "topic": name,
                "unique_items": len(grouped[name]),
                "historical_items": sum(1 for r in grouped[name] if r["historical"]),
                "agents_anchors": anchors.get(name, []),
            }
            for name in topic_names
        ],
        "highlights": {
            name: [
                {
                    "text": r["text"],
                    "date": r["first_date"],
                    "session_id": r["sessions"][0] if r["sessions"] else "",
                    "count": r["count"],
                    "historical": r["historical"],
                }
                for r in (sorted(grouped[name], key=lambda x: (x["historical"], -x["count"], x["first_date"]))[:top_n])
            ]
            for name in topic_names
        },
        "topic_timeline": topics,
    }


def render_md(d, top_n):
    lines = [
        "# TRAE 历史会话经验索引（自动生成）",
        "",
        "> 生成时间：%s｜数据源：`%s`｜复现：`%s`" % (
            d["generated_at"], d["source"], d["reproduce"]),
        "> **边界**：%s" % d["boundary"],
        "",
        "## 一、总览",
        "",
        "| 主题 | 去重条目 | 历史状态型 | 现行 AGENTS 已有锚点 |",
        "| --- | ---: | ---: | --- |",
    ]
    for s in d["topic_stats"]:
        lines.append("| %s | %d | %d | %s |" % (
            s["topic"], s["unique_items"], s["historical_items"],
            ", ".join(s["agents_anchors"]) or "—"))
    lines += [
        "",
        "原始经验 %d 条 / 去重 %d 条；主题摘要 %d 条 / 会话 %d 个。" % (
            d["counts"]["learned_raw"], d["counts"]["learned_unique"],
            d["counts"]["topics"], d["counts"]["sessions"]),
        "",
        "## 二、按主题的高频条目（每主题 Top %d，均为待复核线索）" % top_n,
        "",
    ]
    for name, rows in d["highlights"].items():
        if not rows:
            continue
        lines += ["### %s" % name, ""]
        for r in rows:
            flag = "[历史状态]" if r["historical"] else "[待复核]"
            lines.append("- %s %s｜%s｜`%s`｜出现 %d 次" % (
                flag, r["text"], r["date"], r["session_id"], r["count"]))
        lines.append("")
    lines += [
        "## 三、主题摘要时间线（%d 条）" % d["counts"]["topics"],
        "",
    ]
    for t in d["topic_timeline"]:
        lines.append("- %s｜%s｜`%s`｜%s｜%s…" % (
            t["time"], t["project"], t["session_id"], t["topic"], t["summary"][:120]))
    lines += [
        "",
        "## 四、复核方式",
        "",
        "1. 按关键词定位：`python scripts/trae_memory_search.py -q \"<关键词>\"`",
        "2. 展开完整上下文：`python scripts/trae_memory_search.py --id <session_id>`",
        "3. 只看某类字段：`--field topic` / `--field learned`；主题摘要多为英文，中文无命中时换英文锚点。",
        "4. 引用前对照当前代码、`AGENTS.md`、任务看板与审计报告；**本索引不承担结论正确性**。",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成 TRAE 会话经验主题索引")
    ap.add_argument("--root", default=str(DEFAULT_ROOT), help="资产目录")
    ap.add_argument("--agents", default=str(ROOT / "AGENTS.md"), help="现行规则文件，用于锚点对照")
    ap.add_argument("--out", help="digest.md 输出路径（默认 <root>/digest.md）")
    ap.add_argument("--top", type=int, default=8, help="每主题展示条数，默认 8")
    args = ap.parse_args(argv)
    if args.top < 1:
        ap.error("--top 须 >=1")

    root = Path(args.root)
    try:
        messages = load_jsonl(root / "messages.jsonl")
        sessions = load_jsonl(root / "sessions.jsonl")
    except FileNotFoundError as exc:
        print("[ERROR] 找不到 %s；先跑 node scripts/export_trae_sessions.mjs" % exc,
              file=sys.stderr)
        return 2
    agents_text = ""
    apath = Path(args.agents)
    if apath.is_file():
        agents_text = apath.read_text(encoding="utf-8", errors="replace")

    digest = build(messages, sessions, agents_text, args.top)
    out_md = Path(args.out) if args.out else root / "digest.md"
    out_json = out_md.with_suffix(".json")
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(render_md(digest, args.top), encoding="utf-8")
    out_json.write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[DIGEST] %d 条经验去重为 %d 条，归入 %d 个主题；主题摘要 %d 条" % (
        digest["counts"]["learned_raw"], digest["counts"]["learned_unique"],
        len(digest["topic_stats"]), digest["counts"]["topics"]))
    print("[DIGEST] %s / %s" % (out_md, out_json))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
