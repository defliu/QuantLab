#!/usr/bin/env python3
"""trae_memory_search.py 离线回归（不依赖真实 memory/trae 资产）。"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

CLI = Path(__file__).resolve().parent / "trae_memory_search.py"
FAILS = []
CHECKS = [0]


def check(cond, name):
    CHECKS[0] += 1
    if not cond:
        FAILS.append(name)
        print("[FAIL] %s" % name)


def run(root, *args):
    proc = subprocess.run(
        [sys.executable, str(CLI), *args, "--root", str(root)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return proc.returncode, proc.stdout, proc.stderr


def fixture(root, bad_line=False):
    s1 = {
        "session_id": "6aa4b1a2f1664daf117bd6fd",
        "project": "QuantLab",
        "start_time": "2026-09-18 22:14:14",
        "end_time": "2026-09-19 13:49:47",
        "topics": [
            {"time": "2026-09-18 22:14:14",
             "summary": "User verified the F5 dead code issue and decided to fix it before live trading."},
            {"time": "2026-09-19 12:12:25",
             "summary": "TOP_N grid results confirmed K=4~5 is more robust than K=2."},
        ],
        "messages": [
            {"message_id": "m1", "time": "2026-09-18 22:33:46",
             "intent": "排查 F5 死代码", "actions": ["重跑历史选股", "核对口径"],
             "outcome": "确认 F5 死代码影响三个分支",
             "learned": ["F5 死代码导致实盘与回测口径不一致", "xtquant 连接失败属 fail-safe"]},
            {"message_id": "m2", "time": "2026-09-19 13:49:47",
             "intent": "询问历史结论是否可信", "actions": [], "outcome": "旧数字已证伪",
             "learned": ["TOP_N 调整需前向验证"]},
        ],
    }
    s2 = {
        "session_id": "6a878be5a4c6313ed16ebee3",
        "project": "Traework",
        "start_time": "2026-08-21 07:12:28",
        "end_time": "2026-08-21 07:12:28",
        "topics": [],
        "messages": [
            {"message_id": "m3", "time": "2026-08-21 07:12:28",
             "intent": "处理飞书桥消息", "actions": ["读取 inbox"], "outcome": "已归档",
             "learned": ["飞书桥只在本机运行"]},
        ],
    }
    lines = [json.dumps(s1, ensure_ascii=False), json.dumps(s2, ensure_ascii=False)]
    if bad_line:
        lines.append("{not json")
    with io.open(Path(root) / "sessions.jsonl", "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "ok"
        root.mkdir()
        fixture(root)

        rc, out, err = run(root, "--stats")
        check(rc == 0, "stats rc=0")
        check("会话 2" in out and "主题 2" in out and "摘要 3" in out, "stats 计数")
        check("时间范围：2026-08-21" in out, "stats 时间范围")
        check("按字段" in out and "learned=4" in out and "topic=2" in out, "stats 字段分布")

        rc, out, _ = run(root, "-q", "死代码")
        check(rc == 0 and "[HIT]" in out, "中文关键词命中")
        check("QuantLab" in out and "learned" in out, "中文命中含项目与字段")
        check("F5 死代码" in out, "中文输出无乱码")

        rc, out, _ = run(root, "-q", "DEAD CODE")
        check(rc == 0 and "topic" in out, "英文大小写不敏感 + topic 命中")

        rc, out, _ = run(root, "-q", "F5 死代码")
        check(rc == 0 and "[HIT]" in out, "多词 AND 命中")

        rc, out, _ = run(root, "-q", "F5 xtquant")
        check(rc == 1 and "[NO-MATCH]" in out, "多词 AND 无命中")
        rc, out, _ = run(root, "-q", "F5 xtquant", "--any")
        check(rc == 0 and "[HIT]" in out, "--any 改 OR")

        rc, out, _ = run(root, "-q", "TOP_N", "--field", "topic")
        check(rc == 0 and "topic" in out and "learned" not in out.replace("按字段", ""), "--field 过滤")

        rc, out, _ = run(root, "-q", "飞书", "--project", "traework")
        check(rc == 0 and "Traework" in out and "QuantLab" not in out, "--project 过滤")
        rc, out, _ = run(root, "-q", "死代码", "--project", "Traework")
        check(rc == 1, "--project 排除其他项目")

        rc, out, _ = run(root, "-q", "飞书", "--since", "2026-09-01")
        check(rc == 1, "--since 排除旧记录")
        rc, out, _ = run(root, "-q", "TOP_N", "--until", "20260831")
        check(rc == 1, "--until 排除新记录 + YYYYMMDD 格式")
        rc, out, _ = run(root, "-q", "TOP_N", "--since", "2026-09-01", "--until", "2026-09-30")
        check(rc == 0, "日期区间内命中")

        rc, out, _ = run(root, "--id", "6aa4b1a2")
        check(rc == 0 and "## 主题摘要（2）" in out and "## 摘要消息（2）" in out, "--id 前缀展开全文")
        check("dead code" in out and "- 经验：" in out, "--id 含主题正文与经验")
        rc, out, _ = run(root, "--id", "6a")
        check(rc == 2 and "匹配到 2 个会话" in out, "--id 歧义前缀报错")
        rc, out, _ = run(root, "--id", "nosuch")
        check(rc == 1 and "NO-MATCH" in out, "--id 不存在")

        rc, out, _ = run(root, "--id", "6aa4b1a2", "--json")
        check(rc == 0 and json.loads(out)["session_id"] == "6aa4b1a2f1664daf117bd6fd", "--id --json 可解析")
        rc, out, _ = run(root, "-q", "死代码", "--json")
        payload = json.loads(out)
        check(rc == 0 and payload["total"] >= 1 and len(payload["results"]) >= 1, "search --json 结构")
        check("session_id" in payload["results"][0] and "field" in payload["results"][0], "search --json 字段")

        rc, out, _ = run(root, "-q", "死代码", "--limit", "1")
        check(rc == 0 and "[TRUNCATED]" in out and out.count("| QuantLab |") == 1, "--limit 截断提示")
        rc, out, _ = run(root, "-q", "dead code", "--field", "topic", "--width", "0")
        check(rc == 0 and "..." not in out, "--width 0 不截断")

        rc, out, _ = run(root, "-q", "死代码", "--since", "bad-date")
        check(rc == 2, "非法日期参数拒绝")
        rc, out, _ = run(root, "-q", "")
        check(rc == 2, "空 query 拒绝")
        rc, out, _ = run(root)
        check(rc == 2, "缺模式参数拒绝")

        bad = Path(td) / "bad"
        bad.mkdir()
        fixture(bad, bad_line=True)
        rc, out, err = run(bad, "--stats")
        check(rc == 0 and "解析失败行 1" in out, "坏行不阻断且计数")
        check("WARN" in err and "第 3 行" in err, "坏行 WARN 到 stderr")

        missing = Path(td) / "missing"
        missing.mkdir()
        rc, out, err = run(missing, "-q", "x")
        check(rc == 2 and "ERROR" in err and "export_trae_sessions.mjs" in err, "缺数据文件 rc=2 并指路重跑")

    print("\n[RESULT] %d 项，%d 失败" % (CHECKS[0], len(FAILS)))
    if FAILS:
        for name in FAILS:
            print("  - %s" % name)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
