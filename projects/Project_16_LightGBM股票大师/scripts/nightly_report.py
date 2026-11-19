# coding: utf-8
"""01:00 夜间检修 → 盘前就绪晨报 + 飞书推送（脚本层）。

背景（2026-11-19 T-20261119-001）：
  - 2026-10-29 TRAE 面板退役时，夜间检修任务没有迁到 Qoder：`qoder_cron list` 只有 8 条
    白天任务（5 启用 / 3 停用），`logs/runs` 里也没有任何 01:00 档 run。
  - 结果：`data/real/盘前就绪晨报_*.md` 停在 2026-10-28，01:00 的 FAIL 告警与晨报从
    10-28 起彻底断链；Windows 检修任务本身一直在跑，但包装脚本从未启用 --push-alert。
  - 本脚本接在 nightly_check_task.ps1 之后，把「读报告 → 写晨报 → 推一张卡」迁到脚本层，
    不再依赖任何 agent 会话（agent 侧已退役，重建成 Qoder 任务等于再欠一层调度）。

门禁口径（与旧 TRAE 任务书的差异，已刻意修正）：
  - 旧任务书用「次日 D+1」门禁（01:00 判断今天+1 是否交易日），周五 01:00 判周六 → 跳过，
    等于周五当天的晨报永远不推。
  - 本脚本按「当日 D」门禁：01:00 之后即将开盘的就是 D，D 非交易日（周末/节假日）自然跳过。

用法：
  python scripts/nightly_report.py                            # 01:00 任务调用
  python scripts/nightly_report.py --date 20261119 --no-push   # 本地演练（只生成不推送）
  python scripts/nightly_report.py --force                     # 跳过交易日门禁
退出码：0=已生成并推送 / 已跳过；2=检修报告缺失或格式不识别；3=推送失败（不阻断检修任务）。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
DATA = os.path.join(PROJ, "data")
CACHE = os.path.join(DATA, "cache")
REAL = os.path.join(DATA, "real")
PUSH = os.path.join(PROJ, "push_alert_card.py")
GATE = os.path.join(PROJ, "is_trade_day.py")

# 检修报告的模块字母 → 晨报五项口径（F/G 单列，不硬凑成五项）
GROUPS = [
    ("A", "数据"),
    ("B", "面板"),
    ("C", "任务"),
    ("D", "数据源"),
    ("E", "账户/链路"),
    ("F", "环境"),
    ("G", "报告"),
]
RANK = {"PASS": 0, "WARN": 1, "FAIL": 2}
ICON = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌"}

# 子进程（is_trade_day.py / push_alert_card.py）在管道里默认用 GBK 输出，必须钉 UTF-8，
# 否则 01:00 计划任务里拿到的中文会变成乱码（2026-11-19 实测：门禁 reason 乱码）。
CHILD_ENV = dict(os.environ)
CHILD_ENV["PYTHONIOENCODING"] = "utf-8"
CHILD_ENV["PYTHONUTF8"] = "1"


def log(msg):
    print("[REPORT] %s" % msg)


def fmt(ds):
    """20261119 → 2026-11-19；已带横线则原样返回。"""
    ds = (ds or "").strip()
    if len(ds) == 8 and ds.isdigit():
        return "%s-%s-%s" % (ds[:4], ds[4:6], ds[6:])
    return ds


def trade_gate(ds):
    """ds=YYYYMMDD。返回 (is_trade, reason)。门禁脚本异常时默认放行并留痕。"""
    try:
        r = subprocess.run(
            [PY, GATE, fmt(ds), "--json"], cwd=PROJ, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120, env=CHILD_ENV)
        out = (r.stdout or "").strip()
        if r.returncode == 0:
            try:
                j = json.loads(out.splitlines()[-1])
                return True, j.get("reason") or "交易日"
            except Exception:
                return True, "exit=0（JSON 解析失败）"
        return False, (out or (r.stderr or "")).strip()[:200]
    except Exception as e:
        # 漏推比多推更难发现：门禁本身异常时宁可推一张，也不静默吞掉
        return True, "门禁异常，默认继续：%r" % (e,)


def parse_report(path):
    """返回 (fails, warns, total, rows)。rows=[{mod,item,status,note}]；结论行缺失返回 fails=-1。"""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    m = re.search(r"FAIL\s+(\d+)\s*/\s*WARN\s+(\d+)\s*/\s*总检查\s+(\d+)", text)
    fails = int(m.group(1)) if m else -1
    warns = int(m.group(2)) if m else -1
    total = int(m.group(3)) if m else -1
    rows = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4:
            continue
        mod, item, status, note = cells
        status = status.replace("*", "").strip()
        if status not in RANK or mod not in [g[0] for g in GROUPS]:
            continue
        rows.append({"mod": mod, "item": item, "status": status, "note": note})
    return fails, warns, total, rows


def group_view(rows):
    """[(label, worst_status, rows)]，按 GROUPS 顺序，缺模块跳过。"""
    out = []
    for letter, label in GROUPS:
        rs = [r for r in rows if r["mod"] == letter]
        if not rs:
            continue
        worst = max(rs, key=lambda r: RANK[r["status"]])["status"]
        out.append((label, worst, rs))
    return out


def _group_detail(rs):
    bad = [r for r in rs if r["status"] in ("FAIL", "WARN")]
    if not bad:
        return "全部 PASS（%d 项）" % len(rs)
    return "；".join("%s %s" % (r["item"], (r["note"] or "")[:80]) for r in bad[:3])


def _group_items(rs):
    """卡片正文只列条目标题，细节留给明细段，避免手机上一条占三行。"""
    bad = [r for r in rs if r["status"] in ("FAIL", "WARN")]
    if not bad:
        return "全部 PASS（%d 项）" % len(rs)
    return "、".join(r["item"] for r in bad[:3]) + ("…" if len(bad) > 3 else "")


def build_body(ds, fails, warns, total, rows):
    """飞书卡片正文（纯 markdown 行，避免表格在卡片里错位）。"""
    lines = ["**结论**：FAIL %d / WARN %d / 总检查 %d" % (fails, warns, total), ""]
    for label, worst, rs in group_view(rows):
        lines.append("**%s** %s %s" % (label, ICON[worst], _group_items(rs)))
    fl = [r for r in rows if r["status"] == "FAIL"]
    if fl:
        lines += ["", "**FAIL 明细**"]
        for r in fl[:6]:
            lines.append("· %s %s：%s" % (r["mod"], r["item"], (r["note"] or "")[:100]))
    wl = [r for r in rows if r["status"] == "WARN"]
    if wl:
        lines += ["", "**WARN 明细**"]
        for r in wl[:5]:
            lines.append("· %s %s：%s" % (r["mod"], r["item"], (r["note"] or "")[:90]))
    fx = [r for r in rows if "修复" in r["item"] and r["status"] == "PASS"]
    if fx:
        lines += ["", "**已自动修复**"]
        for r in fx:
            lines.append("· %s" % r["item"])
    lines += ["", "检修报告：data/cache/nightly_check_%s.md" % ds]
    return "\n".join(lines)


def _next_step(rows):
    items = [r["item"] for r in rows if r["status"] == "FAIL"]
    if not items:
        return "无 FAIL，无需人工介入；09:15 候选预生成照常。"
    if any(k in " ".join(items) for k in ("主库", "面板", "merged")):
        return ("数据/面板未就绪：先 `python scripts/refresh_daily_tushare.py --apply` 补主库，"
                "再 `python scripts/nightly_check.py --fix` 重刷面板；09:15 前未恢复不阻塞候选预生成，"
                "但候选口径会用旧数据。")
    return "见 FAIL 明细；09:15 前未恢复不阻塞候选预生成（09:15 有兜底）。"


def build_md(ds, fails, warns, total, rows, report_path, gate_reason):
    # 生成时刻取真实时钟：01:00 计划任务下就是 01:00，白天手工补跑也不会写成假时间
    L = ["# Project_16 盘前就绪晨报（%s %s 生成，面向 %s 交易日）"
         % (fmt(ds), time.strftime("%H:%M"), fmt(ds)), ""]
    L.append("**门禁**：`is_trade_day.py %s --json` → 交易日（%s）。" % (fmt(ds), gate_reason))
    L.append("**检修报告**：`%s`" % os.path.relpath(report_path, PROJ).replace("\\", "/"))
    L.append("")
    L.append("**结论**：FAIL %d / WARN %d / 总检查 %d" % (fails, warns, total))
    L.append("")
    L.append("## 分项状态")
    L.append("")
    L.append("| 项 | 状态 | 明细 |")
    L.append("|---|---|---|")
    for label, worst, rs in group_view(rows):
        detail = _group_detail(rs).replace("|", "\\|")
        L.append("| %s | **%s** | %s |" % (label, worst, detail))
    L.append("")
    fl = [r for r in rows if r["status"] == "FAIL"]
    L.append("## FAIL 明细" if fl else "## FAIL 明细（无）")
    L.append("")
    for i, r in enumerate(fl, 1):
        L.append("%d. **%s %s**：%s" % (i, r["mod"], r["item"], r["note"] or "—"))
    if not fl:
        L.append("无。")
    L.append("")
    wl = [r for r in rows if r["status"] == "WARN"]
    L.append("## WARN 明细" if wl else "## WARN 明细（无）")
    L.append("")
    for i, r in enumerate(wl, 1):
        L.append("%d. **%s %s**：%s" % (i, r["mod"], r["item"], r["note"] or "—"))
    if not wl:
        L.append("无。")
    fx = [r for r in rows if "修复" in r["item"] and r["status"] == "PASS"]
    if fx:
        L += ["", "## 已自动修复", ""]
        for r in fx:
            L.append("- %s（%s）" % (r["item"], (r["note"] or "")[:120]))
    L += ["", "## 开盘前建议", "", _next_step(rows), ""]
    L.append("> 本报告由 `scripts/nightly_report.py` 从检修报告自动生成，不再依赖 agent 会话。")
    return "\n".join(L)


def push_card(ds, level, body, no_push):
    body_path = os.path.join(CACHE, "nightly_report_card_%s.md" % ds)
    os.makedirs(CACHE, exist_ok=True)
    with open(body_path, "w", encoding="utf-8") as f:
        f.write(body)
    title = "P16 盘前就绪晨报 %s" % fmt(ds)
    if no_push:
        log("--no-push：卡片正文 -> %s" % body_path)
        print(body)
        return 0
    if not os.path.exists(PUSH):
        log("push_alert_card.py 缺失：%s" % PUSH)
        return 3
    try:
        r = subprocess.run(
            [PY, PUSH, "--title", title, "--body-file", body_path, "--level", level],
            cwd=PROJ, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=300, env=CHILD_ENV)
    except Exception as e:
        log("推送异常：%r" % (e,))
        return 3
    out = (r.stdout or "").strip()
    if out:
        print(out)
    if r.returncode != 0:
        log("推送失败 rc=%d：%s" % (r.returncode, (r.stderr or out or "")[:300]))
        return 3
    log("已推送 %s（level=%s）" % (title, level))
    return 0


def main():
    ap = argparse.ArgumentParser(description="01:00 夜间检修 → 盘前就绪晨报 + 飞书推送")
    ap.add_argument("--date", default=None, help="报告日期 YYYYmmdd（默认今天）")
    ap.add_argument("--no-push", action="store_true", help="只生成晨报与卡片正文，不推送")
    ap.add_argument("--force", action="store_true", help="跳过交易日门禁")
    a = ap.parse_args()
    ds = (a.date or time.strftime("%Y%m%d")).replace("-", "")

    if a.force:
        ok, reason = True, "force 跳过门禁"
    else:
        ok, reason = trade_gate(ds)
    if not ok:
        print("[SKIP-NON-TRADING] %s %s" % (ds, reason))
        return 0

    report = os.path.join(CACHE, "nightly_check_%s.md" % ds)
    if not os.path.exists(report):
        log("检修报告缺失：%s（先跑 scripts/nightly_check.py --fix）" % report)
        return 2
    fails, warns, total, rows = parse_report(report)
    if fails < 0:
        log("报告格式不识别（缺「FAIL n / WARN n / 总检查 n」结论行）：%s" % report)
        return 2

    level = "error" if fails > 0 else ("warn" if warns > 0 else "info")
    body = build_body(ds, fails, warns, total, rows)
    md = build_md(ds, fails, warns, total, rows, report, reason)
    os.makedirs(REAL, exist_ok=True)
    md_path = os.path.join(REAL, "盘前就绪晨报_%s.md" % ds)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md + "\n")
    log("晨报 -> %s（FAIL=%d WARN=%d level=%s）" % (md_path, fails, warns, level))
    return push_card(ds, level, body, a.no_push)


if __name__ == "__main__":
    sys.exit(main())
