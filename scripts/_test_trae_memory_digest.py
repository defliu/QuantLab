#!/usr/bin/env python3
"""trae_memory_digest.py 离线回归（临时目录，不碰真实资产）。"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

CLI = Path(__file__).resolve().parent / "trae_memory_digest.py"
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


def fixture(root, agents):
    root.mkdir(parents=True)
    msgs = [
        {"session_id": "s1", "time": "2026-09-18 10:00:00",
         "learned": ["DE 委派任务书后必须独立复算", "DE 委派任务书后必须独立复算", "F5 死代码影响三条链路"],
         "intent": "", "actions": [], "outcome": ""},
        {"session_id": "s2", "time": "2026-09-19 11:00:00",
         "learned": ["QMT 内置 BUILD_TAG 必须与盘上一致", "今日止损触发 -7% 共 3 笔", "飞书卡片推送成功"],
         "intent": "", "actions": [], "outcome": ""},
    ]
    sessions = [
        {"session_id": "s1", "project": "QuantLab", "start_time": "2026-09-18 10:00:00",
         "topics": [{"time": "2026-09-18 10:05:00", "summary": "User asked DE to validate TOP_N grid."}]},
        {"session_id": "s2", "project": "QuantLab", "start_time": "2026-09-19 11:00:00",
         "topics": [{"time": "2026-09-19 11:05:00", "summary": "QMT passorder remark attribution fixed."}]},
    ]
    with io.open(root / "messages.jsonl", "w", encoding="utf-8") as fh:
        for m in msgs:
            fh.write(json.dumps(m, ensure_ascii=False) + "\n")
    with io.open(root / "sessions.jsonl", "w", encoding="utf-8") as fh:
        for s in sessions:
            fh.write(json.dumps(s, ensure_ascii=False) + "\n")
    agents.write_text("# 规则\nDE 委派必须审核\nQMT passorder 禁止裸调\n", encoding="utf-8")


def main():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        root, agents = base / "memory" / "trae", base / "AGENTS.md"
        fixture(root, agents)

        rc, out, _ = run("--root", str(root), "--agents", str(agents), "--top", "2")
        check(rc == 0 and "[DIGEST]" in out, "digest 正常生成")
        md = (root / "digest.md").read_text(encoding="utf-8")
        d = json.loads((root / "digest.json").read_text(encoding="utf-8"))

        check(d["schema"] == "trae.digest.v1", "digest.json schema")
        check(d["counts"]["learned_raw"] == 6 and d["counts"]["learned_unique"] == 5,
              "去重计数（重复经验合并）")
        check(d["counts"]["topics"] == 2 and d["counts"]["sessions"] == 2, "主题与会话计数")

        by_name = {s["topic"]: s for s in d["topic_stats"]}
        check(by_name["DE 协作与独立复算"]["unique_items"] >= 1, "DE 主题分类")
        check(by_name["QMT / 内置策略 / 执行壳"]["unique_items"] >= 1, "QMT 主题分类")
        check("DE" in by_name["DE 协作与独立复算"]["agents_anchors"], "AGENTS 锚点对照")
        check(by_name["风控 / 资金 / 账号"]["historical_items"] >= 1, "历史状态型标记")

        check("机器聚类，未经逐条独立复算" in md and "UNVERIFIED" in md, "md 含边界声明")
        check("## 一、总览" in md and "## 三、主题摘要时间线" in md, "md 段落齐全")
        check("DE 委派任务书后必须独立复算" in md, "md 含高频条目")
        check("出现 2 次" in md, "md 标出重复次数")
        check(md.count("[待复核]") + md.count("[历史状态]") >= 2, "md 条目标注状态")

        timeline = d["topic_timeline"]
        check([t["time"] for t in timeline] == sorted(t["time"] for t in timeline),
              "主题时间线按时间排序")
        check(timeline[0]["session_id"] == "s1", "时间线保留 session_id")

        rc, _, _ = run("--root", str(root), "--agents", str(agents), "--top", "1")
        d2 = json.loads((root / "digest.json").read_text(encoding="utf-8"))
        check(all(len(v) <= 1 for v in d2["highlights"].values()), "--top 限制每主题条数")

        missing = base / "missing"
        missing.mkdir()
        rc, _, err = run("--root", str(missing))
        check(rc == 2 and "export_trae_sessions.mjs" in err, "缺源拒绝并指路重跑")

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
