# -*- coding: utf-8 -*-
"""P16 执行壳链「纸面 -> 实盘」四层链路覆盖度只读审计（2026-11-04）。

只读：不写任何生产目录，产物仅落 _eval_p16_chain/。
不重建逐日实盘 NAV：现链账本稀疏且多为人工补记、资金池无盯市、P23 实盘 NAV 已停更，
强行按 10-22 的 live_vs_paper.md 口径重算 -15.02pp 跟踪差会变成推测。
本脚本改为逐交易日核算四层覆盖度，定位背离落在哪一层。

四层定义：
  L1 计划 = P16/data/rebalance_{g2,v13}/rebalance_*_<date>.plan.json 的 orders
  L2 执行 = 主号 userdata/log/XtClient_FormulaOutput_<date>.log 的 [P16SIG][EXEC] 行
            按 reqid 中的 <模型>.py_NNN 精确归属（等值比较，不用子串）
  L3 回写 = D:/QMT_POOL/g2_bridge/g2_trade_log.csv（G2）/ P16/data/qmt_trade_log.csv（V13）
  L4 结算 = 两个资金池 JSON + P23 results/*_nav.csv、*_live_nav.csv

硬护栏：交易版客户端目录全程不出现在本脚本任何路径中；只访问主号（模拟盘）日志。
复现：D:/Python311/python.exe _eval_p16_chain/audit_chain.py
"""
from __future__ import print_function

import os
import re
import io
import json
import csv
from collections import defaultdict
from datetime import datetime

ROOT = r"D:\QuantLab"
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
G2B = r"D:\QMT_POOL\g2_bridge"
MAIN_LOG = r"D:\国金QMT交易端模拟\userdata\log"   # 主号（模拟盘），非交易版
P23 = os.path.join(ROOT, "projects", "Project_23_每日模拟盘")
OUT = os.path.join(ROOT, "_eval_p16_chain")

# 执行壳上主号首日 = 2026-10-29；10-31/11-01 为周末。共 5 个交易日。
DATES = ["20261029", "20261030", "20261102", "20261103", "20261104"]

PATHS_ACCESSED = [
    MAIN_LOG,
    os.path.join(P16, "data", "rebalance_g2"),
    os.path.join(P16, "data", "rebalance_v13"),
    os.path.join(P16, "data", "qmt_trade_log.csv"),
    os.path.join(P16, "data", "strategy_capital.json"),
    os.path.join(P16, "data", "schedules", "p16_close_20261104.md"),
    os.path.join(G2B, "g2_trade_log.csv"),
    os.path.join(G2B, "g2_strategy_capital.json"),
    os.path.join(P23, "results"),
]

STRATS = [
    {
        "key": "g2", "name": "G2 主号", "model": "STRATEGY_P16_G2_EXEC",
        "plan_dir": os.path.join(P16, "data", "rebalance_g2"),
        "plan_pat": "rebalance_g2_%s.plan.json",
        "plan_deadline_hhmm": 950,          # 09:50 执行窗口打开
        "ledger": os.path.join(G2B, "g2_trade_log.csv"),
        "ledger_has_reason": True,
        "capital": os.path.join(G2B, "g2_strategy_capital.json"),
        "paper_nav": os.path.join(P23, "results", "g2_nav.csv"),
        "live_nav": os.path.join(P23, "results", "g2_live_nav.csv"),
    },
    {
        "key": "v13", "name": "V13 主号", "model": "STRATEGY_P16_V13_EXEC",
        "plan_dir": os.path.join(P16, "data", "rebalance_v13"),
        "plan_pat": "rebalance_v13_%s.plan.json",
        "plan_deadline_hhmm": 946,          # 09:46 执行窗口打开
        "ledger": os.path.join(P16, "data", "qmt_trade_log.csv"),
        "ledger_has_reason": False,
        "capital": os.path.join(P16, "data", "strategy_capital.json"),
        "paper_nav": os.path.join(P23, "results", "v13_nav.csv"),
        "live_nav": os.path.join(P23, "results", "v13_live_nav.csv"),
    },
]

TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
MODEL_RE = re.compile(r"\\python\\([A-Za-z0-9_]+)\.py_\d+")
EV_RE = re.compile(r"\[P16SIG\]\[EXEC\]\s+([A-Z?\-]+)\s*(.*)$")
ORDER_RE = re.compile(r"(BUY|SELL)\s+([0-9]{6}\.[A-Z]{2})\s+(\d+)@([0-9.]+)")
FILL_RE = re.compile(r"([0-9]{6}\.[A-Z]{2})(?:\s+(BUY|SELL))?\s+(\d+)@([0-9.]+)")
REMARK_RE = re.compile(r"(?:remark|uid)=([0-9A-Za-z\-]+)")
STOP_MARK_RE = re.compile(r"(?:uid|remark)=[0-9A-Za-z]*ST(?![0-9A-Za-z])")
SID_RE = re.compile(r"sid=([0-9A-Za-z\-]+)")
LEGS_RE = re.compile(r"legs=(\d+)")
TAG_RE = re.compile(r"BUILD_TAG=([0-9A-Za-z\-]+)")

KNOWN = set([
    "PLAN", "ORDER", "FILL", "FILL?", "STOP-ORDER", "STOP", "REPORT", "SKIP",
    "OFFSESSION", "REJECT", "INIT", "POS", "MODE", "WARN", "HANDLEBAR-EXC",
    "SIG", "TRIM", "OTHER",
])


def _bucket():
    return {
        "events": defaultdict(int),
        "plan_lines": [],
        "orders": [],
        "fills": [],
        "fills_other": [],
        "stop_orders": [],
        "exc": [],
        "exc_count": 0,
        "init_tags": [],
        "seen": set(),
    }


def _g(pat, s, default=""):
    m = re.search(pat, s)
    return m.group(1) if m else default


def parse_log(path):
    """返回 (by_model, global_events)。续行沿用上一带时间戳行的模型归属。"""
    by_model = defaultdict(_bucket)
    global_events = defaultdict(int)
    if not os.path.exists(path):
        return by_model, global_events, False
    cur_model = None
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if TS_RE.match(line):
                mm = MODEL_RE.search(line)
                if mm:
                    cur_model = mm.group(1)
            em = EV_RE.search(line)
            if not em:
                continue
            tag = em.group(1)
            payload = em.group(2).strip()
            if tag not in KNOWN:
                tag = "OTHER"
            global_events[tag] += 1
            if not cur_model:
                continue
            b = by_model[cur_model]
            b["events"][tag] += 1

            if tag == "PLAN":
                b["plan_lines"].append({
                    "sid": _g(SID_RE, payload), "legs": _g(LEGS_RE, payload),
                    "raw": payload[:120],
                })
            elif tag in ("ORDER", "STOP-ORDER"):
                om = ORDER_RE.search(payload)
                if om:
                    side, code, vol, px = om.group(1), om.group(2), om.group(3), om.group(4)
                    remark = _g(REMARK_RE, payload)
                    rec = {"side": side, "code": code, "vol": int(vol), "px": float(px),
                           "remark": remark, "is_stop": bool(STOP_MARK_RE.search(payload))}
                    key = (tag, side, code, rec["vol"], rec["px"], remark)
                    if key not in b["seen"]:
                        b["seen"].add(key)
                        (b["stop_orders"] if tag == "STOP-ORDER" else b["orders"]).append(rec)
            elif tag == "FILL":
                fm = FILL_RE.search(payload)
                if fm:
                    code, side, vol, px = fm.group(1), fm.group(2), fm.group(3), fm.group(4)
                    remark = _g(REMARK_RE, payload)
                    rec = {"code": code, "side": side or "", "vol": int(vol),
                           "px": float(px), "remark": remark,
                           "is_stop": bool(STOP_MARK_RE.search(payload))}
                    key = ("FILL", code, rec["vol"], rec["px"], remark)
                    if key not in b["seen"]:
                        b["seen"].add(key)
                        b["fills"].append(rec)
            elif tag == "FILL?":
                fm = FILL_RE.search(payload)
                if fm:
                    rk = ("FILL?", fm.group(1), fm.group(3), fm.group(4), _g(REMARK_RE, payload))
                    if rk not in b["seen"]:
                        b["seen"].add(rk)
                        b["fills_other"].append({
                            "code": fm.group(1), "vol": fm.group(3), "px": fm.group(4),
                            "raw": payload[:120],
                        })
            elif tag == "HANDLEBAR-EXC":
                b["exc_count"] += 1
                if len(b["exc"]) < 3:
                    b["exc"].append(payload[:140])
            elif tag == "INIT":
                t = _g(TAG_RE, payload)
                if t and t not in b["init_tags"]:
                    b["init_tags"].append(t)
    return by_model, global_events, True


def plan_info(st, date):
    p = os.path.join(st["plan_dir"], st["plan_pat"] % date)
    if not os.path.exists(p):
        return {"exists": False}
    mt = datetime.fromtimestamp(os.path.getmtime(p))
    hhmm = mt.hour * 100 + mt.minute
    fresh = (mt.strftime("%Y%m%d") == date and hhmm <= st["plan_deadline_hhmm"])
    try:
        with io.open(p, "r", encoding="utf-8-sig") as f:
            j = json.load(f)
    except Exception as e:
        return {"exists": True, "error": str(e)[:120], "fresh": fresh}
    orders = j.get("orders", []) or []
    return {
        "exists": True,
        "fresh": fresh,
        "mtime": mt.strftime("%Y-%m-%d %H:%M:%S"),
        "deadline_hhmm": st["plan_deadline_hhmm"],
        "orders_n": len(orders),
        "buys": [o for o in orders if str(o.get("action", "")).upper() == "BUY"],
        "sells": [o for o in orders if str(o.get("action", "")).upper() == "SELL"],
        "note": str(j.get("note", ""))[:120],
        "path": p,
    }


def ledger_rows(path, date, has_reason):
    if not os.path.exists(path):
        return None
    rows = []
    with io.open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            t = (r.get("time") or "").strip()
            if t.replace("-", "")[:8] != date:
                continue
            reason = (r.get("reason") or "").strip() if has_reason else ""
            rows.append({
                "time": t, "code": (r.get("code") or "").strip(),
                "side": (r.get("side") or "").strip().upper(),
                "vol": (r.get("vol") or "").strip(),
                "price": (r.get("price") or "").strip(),
                "reason": reason,
                "remark": (r.get("remark") or "").strip(),
                "is_backfill": "backfill" in reason.lower(),
            })
    return rows


def load_json(path):
    if not os.path.exists(path):
        return None
    try:
        with io.open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception as e:
        return {"_error": str(e)[:120]}


def nav_info(path):
    if not os.path.exists(path):
        return None
    with io.open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return {"rows": 0}
    return {
        "rows": len(rows),
        "last_date": rows[-1].get("date"),
        "last_total_asset": rows[-1].get("total_asset"),
        "mtime": datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S"),
    }


def jaccard(a, b):
    a, b = set(a), set(b)
    u = a | b
    return None if not u else round(len(a & b) / float(len(u)), 4)


def build():
    result = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dates": DATES,
        "paths_accessed": PATHS_ACCESSED,
        "trade_client_touched": False,
        "rows": [],
    }
    for date in DATES:
        log_path = os.path.join(MAIN_LOG, "XtClient_FormulaOutput_%s.log" % date)
        by_model, global_events, log_exists = parse_log(log_path)
        for st in STRATS:
            b = by_model.get(st["model"], _bucket())
            pi = plan_info(st, date)
            lr = ledger_rows(st["ledger"], date, st["ledger_has_reason"])
            cap = load_json(st["capital"])
            pnav = nav_info(st["paper_nav"])
            lnav = nav_info(st["live_nav"])

            plan_buy = set(o.get("code") for o in pi.get("buys", []))
            order_buy = set(o["code"] for o in b["orders"] if o["side"] == "BUY")
            fill_buy = set(o["code"] for o in b["fills"] if o["side"] in ("", "BUY"))
            ledger_buy = set(r["code"] for r in (lr or []) if r["side"] == "BUY")

            price_bps = []
            for o in pi.get("buys", []):
                for fl in b["fills"]:
                    if fl["code"] == o.get("code") and fl["side"] in ("", "BUY"):
                        try:
                            pp = float(o.get("price"))
                            if pp > 0:
                                price_bps.append({
                                    "code": o.get("code"),
                                    "plan_px": pp, "fill_px": fl["px"],
                                    "bps": round((fl["px"] / pp - 1.0) * 10000, 1),
                                })
                        except (TypeError, ValueError):
                            pass
                        break

            plan_legs_log = 0
            for pl in b["plan_lines"]:
                try:
                    plan_legs_log = max(plan_legs_log, int(pl["legs"]))
                except (TypeError, ValueError):
                    pass

            gaps = []
            if not pi.get("exists"):
                gaps.append("L1_MISSING")
            elif not pi.get("fresh"):
                gaps.append("L1_STALE_PLAN")
            if plan_legs_log and pi.get("orders_n") != plan_legs_log:
                gaps.append("L2_PLAN_MISMATCH")
            if plan_buy and not b["orders"]:
                gaps.append("L2_NO_ORDER")
            if b["orders"] and not b["fills"]:
                gaps.append("L2_NO_FILL")
            if b["exc_count"]:
                gaps.append("L2_EXC")
            if b["fills"] and not (lr or []):
                gaps.append("L3_NO_LEDGER")
            if lr and all(r["is_backfill"] for r in lr):
                gaps.append("L3_ALL_BACKFILL")
            cap_date = str((cap or {}).get("updated_at", ""))[:10].replace("-", "")
            if cap_date != date:
                gaps.append("L4_CAPITAL_STALE")
            if not lnav or lnav.get("last_date", "").replace("-", "") != date:
                gaps.append("L4_LIVE_NAV_STALE")

            result["rows"].append({
                "date": date, "strat": st["key"], "name": st["name"],
                "model": st["model"],
                "L1": pi,
                "L2": {
                    "log_exists": log_exists,
                    "log_path": log_path,
                    "init_tags": b["init_tags"],
                    "plan_lines": b["plan_lines"],
                    "plan_legs_log": plan_legs_log,
                    "orders": b["orders"],
                    "fills": b["fills"],
                    "stop_orders": b["stop_orders"],
                    "fills_other_n": len(b["fills_other"]),
                    "exc_n": b["exc_count"],
                    "exc_samples": b["exc"],
                    "events": dict(sorted(b["events"].items())),
                },
                "L3": {
                    "path": st["ledger"],
                    "exists": lr is not None,
                    "rows": lr or [],
                    "rows_n": len(lr or []),
                    "backfill_n": sum(1 for r in (lr or []) if r["is_backfill"]),
                    "has_reason_col": st["ledger_has_reason"],
                },
                "L4": {
                    "capital_path": st["capital"], "capital": cap,
                    "capital_date": cap_date,
                    "paper_nav": pnav, "live_nav": lnav,
                },
                "plan_buy": sorted(plan_buy),
                "order_buy": sorted(order_buy),
                "fill_buy": sorted(fill_buy),
                "ledger_buy": sorted(ledger_buy),
                "jaccard_plan_order": jaccard(plan_buy, order_buy),
                "jaccard_order_fill": jaccard(order_buy, fill_buy),
                "jaccard_fill_ledger": jaccard(fill_buy, ledger_buy),
                "price_bps": price_bps,
                "gaps": gaps,
            })
    return result


def _fmt_set(s, limit=4):
    if not s:
        return "—"
    x = list(s)
    return ", ".join(x[:limit]) + ("…" if len(x) > limit else "")


def render_md(r):
    rows = r["rows"]
    L = []
    A = L.append
    A("# P16 执行壳链「纸面 → 实盘」对照诊断（2026-11-04）")
    A("")
    A("> 生成：`_eval_p16_chain/audit_chain.py`（只读，可重跑）｜口径：主号 67014907 / G2 EXEC + V13 EXEC / hub 58610 / 执行窗口 V13 09:46–09:56、G2 09:50–09:58")
    A("> 性质：**只读诊断**，未改任何策略、配置、账本、资金池、部署、定时任务；未下单；交易版客户端目录全程未出现在本脚本任何路径中。")
    A("")
    A("## 〇、结论先行")
    A("")
    A("**现链无法按 `live_vs_paper.md`（2026-10-22）口径重算「-15.02pp 跟踪差」，而且这个「算不出来」本身就是本次最重要的发现**：背离不在选股 alpha 层，而在**「计划产物 → 委托/成交 → 账本回写 → 逐日结算」这条数据链**。最下游 L4 是**全量缺口**（10/10 策略日没有逐日实盘 NAV）；L1 计划产物被事后覆盖（3/10）、L2 计划有腿却零委托（4/10）是计划与成交对不上的直接原因，L3 账本靠人工补记（3/10，仅 G2 可判）。")
    A("")
    A("具体地说：回测口径 G2 是年化 +113.56%（2024-07~2026-08、open→open 可执行、滑点 0.1%/边、SC60/TOP2/deploy 0.98），而现链 5 个交易日里只有 2 天出现本策略 FILL；纸面侧每天照常推进（P23 到 11-04），实盘侧逐日 NAV 停在 10-20/10-21。**在补上数据链之前，任何「策略收益率下降」的归因都不成立** —— 观测到的差异主要来自记录缺口，不是选股失效。")
    A("")
    A("## 一、口径与环境")
    A("")
    A("- 覆盖交易日：**%s**（执行壳上主号首日 10-29；10-31/11-01 周末），共 **%d 日 × 2 策略 = %d 个策略日**。" % ("/".join(DATES), len(DATES), len(rows)))
    A("- L1 计划：`rebalance_g2_<date>.plan.json` / `rebalance_v13_<date>.plan.json` 的 `orders`；`fresh` 判据 = 文件 mtime 与计划同日且 hhmm ≤ 窗口打开（G2 09:50 / V13 09:46）。")
    A("- L2 执行：主号 `XtClient_FormulaOutput_<date>.log` 的 `[P16SIG][EXEC]` 行；按 `reqid` 里 `\\python\\<模型>.py_NNN` **等值**归属（防 `_G2_EXEC` 吃掉 `_G2_EXEC_SBX`），续行沿用上一时间戳行模型；按 `(tag, side, code, vol, px, remark)` 去重（同一成交会被同账号两个壳各扫一遍）。")
    A("- L3 回写：G2 `g2_trade_log.csv`（有 `reason` 列）/ V13 `qmt_trade_log.csv`（无 `reason` 列）；`backfill` 字样判人工补记。")
    A("- L4 结算：两资金池 JSON（当前快照，**无逐日序列**）+ P23 `*_nav.csv`（纸面）/ `*_live_nav.csv`（实盘）。")
    A("- **不做 NAV 重算的三条硬理由**：①G2 账本现链 5 行全部为人工 `*_backfill`，无自动回写；②资金池 `float_pnl` 为 0 却与执行壳 POS 自报 5 只持仓矛盾，无盯市即无逐日净值；③P23 实盘 NAV 末日期停在 10-20/10-21，而纸面 NAV 每天推进到 11-04。按 AGENTS「历史缺口如实留空、不插值」红线，不伪造序列。")
    A("- **单源结论（仅 astock）**，未经备用源交叉验证：`data/gpsj_reader.py` 缺 `duckdb` 不可用。")
    A("")
    A("## 二、四层覆盖度矩阵")
    A("")
    A("| 日期 | 策略 | L1 计划腿 | L1 fresh | L2 PLAN行(legs) | L2 ORDER | L2 FILL | L2 他人FILL? | L2 异常 | L3 账本行(补记) | L4 资金池快照日 | 缺口标签 |")
    A("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for x in rows:
        l1, l2, l3, l4 = x["L1"], x["L2"], x["L3"], x["L4"]
        A("| %s | %s | %s | %s | %s | %d | %d | %d | %s | %d(%d) | %s | %s |" % (
            x["date"], x["name"],
            l1.get("orders_n", "MISSING") if l1.get("exists") else "MISSING",
            "✔" if l1.get("fresh") else "✘ " + str(l1.get("mtime", ""))[:16],
            (",".join("%s" % p["legs"] for p in l2["plan_lines"]) or "—"),
            len(l2["orders"]), len(l2["fills"]), l2["fills_other_n"],
            l2["exc_n"] if l2["exc_n"] else "—",
            l3["rows_n"], l3["backfill_n"],
            l4["capital_date"] or "—",
            ", ".join(x["gaps"]) or "—",
        ))
    A("")
    A("> `L1 fresh=✘` 表示计划文件 mtime 晚于执行窗口打开（事后重跑/补写），已非当时实际下单的那一份；`L4 资金池快照日` 是**当前文件**的 `updated_at`，不是该交易日的快照，故旧日期会落在历史行上。")
    A("")
    A("## 三、逐日交叉一致性")
    A("")
    A("| 日期 | 策略 | 计划BUY | 日志ORDER BUY | 日志FILL BUY | 账本BUY | J(计划,委托) | J(委托,成交) | J(成交,账本) | 计划价→成交价 |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for x in rows:
        A("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            x["date"], x["name"],
            _fmt_set(x["plan_buy"]), _fmt_set(x["order_buy"]),
            _fmt_set(x["fill_buy"]), _fmt_set(x["ledger_buy"]),
            x["jaccard_plan_order"] if x["jaccard_plan_order"] is not None else "—",
            x["jaccard_order_fill"] if x["jaccard_order_fill"] is not None else "—",
            x["jaccard_fill_ledger"] if x["jaccard_fill_ledger"] is not None else "—",
            "; ".join("%s %.2f→%.2f (%+.1fbps)" % (p["code"], p["plan_px"], p["fill_px"], p["bps"]) for p in x["price_bps"]) or "—",
        ))
    A("")
    A("> J = Jaccard（交集/并集），空集记「—」不记 0，避免把「双方都无腿」误读成「完全背离」。")
    A("")
    A("## 四、关键证据（逐条可复算）")
    A("")
    A("1. **计划文件被事后覆盖**：10-30 的 G2 计划 mtime = 19:22、V13 的 10-30 计划 mtime = 11-01 17:47，均晚于当日窗口；而 10-30 日志 `PLAN ok sid=g2-20261030-23af1b58 n=2 legs=2` 且紧随 2 条 `ORDER BUY`，但留存 `plan.json` 的 `orders` 只有 1 条 `SELL`。→ **纸面侧产物不是当时真相源**，`L2_PLAN_MISMATCH` 由此而来。这与 AGENTS「测耗时不得用真实 `--plan-only` 入口，会覆盖当天计划」是同一类事故。")
    A("2. **V13 11-03 计划 5 腿、日志 0 ORDER / 0 FILL**：当天日志只有 SKIP/OFFSESSION/INIT/POS 和 1 条 SIG，执行壳没有拿到可下单信号（或没进窗口）；对应 `L2_NO_ORDER`。")
    A("3. **10-29 首日 9 次 `HANDLEBAR-EXC`**：`ValueError: invalid literal for int() with base 10: 'uct_'`（`C.get_current_time()` 返回 `struct_time` 被当字符串切），当日 G2 计划 3 腿、V13 计划 1 腿全部零成交。")
    A("4. **11-02 G2 的成交被判「他人」**：日志 `FILL? 603986.SH 100@258.950 remark=4456932500287512249（非本策略，不回写）`，两个壳各留一次痕；该笔最终以 `exec_shell_backfill` 人工补进账本。→ remark 归属防线**正常工作、没有串账**，但自动回写链断了（对应看板 T-20261102-001）。")
    A("5. **G2 账本现链 5 行全是人工补记**：`reason` 全为 `exec_shell_backfill` / `stop_backfill`；11-04 止损腿 `300223.SZ 100@102.91` 也是 `stop_backfill`，而当天两个壳都打了 `FILL? ... 12d3356eST（非本策略，不回写）`。**边界**：V13 的 `qmt_trade_log.csv` 没有 `reason` 列，11-04 那 2 行**无法判定是自动回写还是人工补记**，故 `L3_ALL_BACKFILL` 只对 G2 成立，不得反推「V13 自动回写正常」。")
    A("6. **资金池与持仓矛盾 / 停更**：G2 `g2_strategy_capital.json` 停在 10-30 15:47（此后 11-02 建仓、11-04 止损都未入池）；V13 `strategy_capital.json` 11-04 19:49 更新但 `float_pnl=0`，而执行壳 POS 自报 5 只持仓。两者都不含盯市，无法逐日估值。")
    A("7. **P23 两条链分叉**：纸面 `g2_nav.csv` / `v13_nav.csv` 由每日 20:45 任务推进到 **11-04**（total=84117.92 / 92944.76），但实盘 `g2_live_nav.csv` 末行 **10-21**、`v13_live_nav.csv` 末行 **10-20**，文件 mtime 均停在 **10-22 09:28**。且 `config/paper.yaml` 的信号源仍是 `70180771` + `_g2_top10.csv` / `_selection_full.csv`（旧链），**两边都不对齐现链执行壳 plan.json**。")
    A("8. **16:50 盘后报告的「V1.3 hub 账本当日 0 行」是日期格式假阴性、不是 `/report` 链断**：`p16_close_report.py:186-196` 注释显示同一天已修（`time` 带连字符 vs `D` 无连字符），但 16:50 那份产物是修复前生成的。另 16:50 报告的运行态 `[STALE] 090931/090932`，20:54 客户端自重启后日志 INIT 已为 `20261104-121808` —— 两个时点，勿混。")
    A("")
    A("## 五、四层归因")
    A("")
    n = len(rows)
    cnt = defaultdict(int)
    for x in rows:
        for g in x["gaps"]:
            cnt[g] += 1
    A("| 层 | 缺口标签 | 命中策略日 | 判读 |")
    A("|---|---|---|---|")
    layer_desc = [
        ("L1", "L1_MISSING", "计划产物缺失"),
        ("L1", "L1_STALE_PLAN", "计划文件 mtime 晚于执行窗口，非当时下单版本"),
        ("L2", "L2_PLAN_MISMATCH", "留存计划腿数 ≠ 日志 PLAN legs"),
        ("L2", "L2_NO_ORDER", "计划有 BUY 腿但零委托（信号/执行层断）"),
        ("L2", "L2_NO_FILL", "有委托但零成交回报"),
        ("L2", "L2_EXC", "handlebar 异常"),
        ("L3", "L3_NO_LEDGER", "有成交但账本当日 0 行"),
        ("L3", "L3_ALL_BACKFILL", "账本行全部人工补记，无自动回写"),
        ("L4", "L4_CAPITAL_STALE", "资金池当日未更新"),
        ("L4", "L4_LIVE_NAV_STALE", "实盘逐日 NAV 停在 10-20/10-21"),
    ]
    for layer, tag, desc in layer_desc:
        A("| %s | `%s` | %d/%d | %s |" % (layer, tag, cnt[tag], n, desc))
    A("")
    A("**判定**：`L4_LIVE_NAV_STALE` **全量命中 %d/%d**，说明「逐日实盘净值」这条最下游产物在现链根本没有生产者；`L4_CAPITAL_STALE` 命中 %d/%d（V13 11-04 与 G2 10-30 当日更新过快照，但快照仍无盯市、无逐日序列）。往上 `L2_NO_ORDER`（%d/%d）与 `L1_STALE_PLAN`（%d/%d）解释了为什么计划与成交对不上；`L3_ALL_BACKFILL`（%d/%d，仅 G2 可判）说明成交回写靠人工。因此 **10-22 报告的 -15.02pp / 买入重合率 41.0%% 不能外推为 11-04 现状**：那组数字来自旧链（70180771/文件桥/xtquant），现链连可比的实盘 NAV 序列都不存在。" % (
        cnt["L4_LIVE_NAV_STALE"], n, cnt["L4_CAPITAL_STALE"], n,
        cnt["L2_NO_ORDER"], n, cnt["L1_STALE_PLAN"], n, cnt["L3_ALL_BACKFILL"], n))
    A("")
    A("## 六、与看板已知断链的对应")
    A("")
    A("- **T-20261104-004 · B4 `feature_panel_v3` 当日行重建归属**（待拍板）：属信号/特征层，可能影响计划质量，但**不是**本次观测到的 L4 全量缺口与 L1/L2 失配的主因；不建议拿它解释收益差。")
    A("- **T-20261102-001 成交回写 remark 归属**（P0 未修）：本次证据 ④ 直接命中——同账号两策略的 `FILL?` 判定虽防住串账，但本策略成交也没自动回写，最终靠人工补。")
    A("- **11-04 首日团队审计 P2「fills_seen 重启窗口永久漏记」**：证据 ⑤ 的 `stop_backfill` 与 `FILL?` 形态同源。")
    A("- **16:50 报告 `[STALE]` 运行态**：已由 20:54 自重启加载到 `20261104-121808`；属时段差，不计入背离。")
    A("")
    A("## 七、要让「纸面 vs 实盘」重新可比，最少补三件（本轮不实施）")
    A("")
    A("1. **计划产物只读化 / 版本化**：当日 09:40/09:42 落盘后禁止重跑覆盖，或另写 `*.executed.json` 快照（含 `sid` 与 legs），让纸面侧引用当时真正下发过的那份。")
    A("2. **成交回写单入口原子化**：执行壳 `FILL` → hub `/report` → 账本 + 资金池 + 逐日 NAV 一次写完，缺任一大声 ABORT；补上 V13 的 `reason` 列以便区分自动/人工。")
    A("3. **P23 对照切现链**：`config/paper.yaml` 的账号改 67014907、信号源改 `rebalance_*.plan.json` 的 `orders`、撮合价口径对齐 `prType=11` 让价限价；实盘 NAV 改从现链账本重算。之后才有资格重算跟踪差与 Jaccard。")
    A("")
    A("补完后建议先跑 **≥30 笔**纸面前向再谈「收益率」，与 `results/持仓只数最优论证_20260921.md:138` 的裁判标准一致。")
    A("")
    A("## 八、复现与边界")
    A("")
    A("- 复现：`D:/Python311/python.exe _eval_p16_chain/audit_chain.py`，产物 `chain_audit.json` + 本文件。")
    A("- 访问路径（全部只读，交易版未触碰）：")
    for p in PATHS_ACCESSED:
        A("  - `%s`" % p)
    A("- 本审计**不判断策略收益好坏**，只判断「记录链有没有断」。数字正确性与策略归因仍需补完数据链后重算。")
    A("- 样本仅 5 个交易日，不足以做统计显著性判断；所有结论是**结构性覆盖度**，不是收益归因。")
    A("")
    return "\n".join(L)


def main():
    if not os.path.isdir(OUT):
        os.makedirs(OUT)
    r = build()
    with io.open(os.path.join(OUT, "chain_audit.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    md = render_md(r)
    with io.open(os.path.join(OUT, "P16执行壳链对照诊断_20261104.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print("rows=%d" % len(r["rows"]))
    for x in r["rows"]:
        print("%s %-4s L1=%s fresh=%s PLAN(legs)=%s ORDER=%d FILL=%d LEDGER=%d backfill=%d gaps=%s" % (
            x["date"], x["strat"],
            x["L1"].get("orders_n", "M"), x["L1"].get("fresh"),
            x["L2"]["plan_legs_log"], len(x["L2"]["orders"]), len(x["L2"]["fills"]),
            x["L3"]["rows_n"], x["L3"]["backfill_n"], ",".join(x["gaps"]) or "-"))
    print("OK -> " + OUT)


if __name__ == "__main__":
    main()
