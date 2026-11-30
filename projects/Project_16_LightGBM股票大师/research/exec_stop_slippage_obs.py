# coding: utf-8
"""执行层止损滑点 / 跳空 / 卖飞观测（只读，2026-11-14，T-20261113-003）。

回答一个问题：-7% 止损线到真实成交之间，钱漏在哪一段。

数据全部来自既有产物，**不改任何生产代码**：
  · QMT FormulaOutput 日志：`STOP-ORDER`（触发价/委托价/uid）、`FILL`（真实成交价）
  · 账本：`D:/QMT_POOL/g2_bridge/g2_trade_log.csv`、`data/qmt_trade_log.csv`（成本价 FIFO）
  · 行情：`D:/astock/daily/stock_daily.parquet`（原始价 pre_close/open/close）

输出：results/exec_slippage_obs/events.csv + report_<YYYYMMDD>.md
用法：
  python research/exec_stop_slippage_obs.py --days 30
  python research/exec_stop_slippage_obs.py --since 2026-10-01 --until 2026-11-14 --include-sandbox

编辑期停机开关：data/schedules/p16_exec_stop_obs_off 存在即整轮跳过（rc=0，不写产物）。
"""
from __future__ import annotations

import argparse
import csv
import glob
import os
import re
import statistics as st
import sys
from datetime import datetime, timedelta

import pandas as pd

PROJ = r"D:\QuantLab\projects\Project_16_LightGBM股票大师"
OUT_DIR = os.path.join(PROJ, "results", "exec_slippage_obs")
LEDGERS = [
    (r"D:\QMT_POOL\g2_bridge\g2_trade_log.csv", "g2"),
    (os.path.join(PROJ, "data", "qmt_trade_log.csv"), "v13"),
]
LOG_DIRS = [
    (r"D:\国金QMT交易端模拟\userdata\log", "main", "67014907"),
    (r"D:\QMT交易端模拟\userdata\log", "sandbox", "70180771"),
]
STOCK_DAILY = r"D:\astock\daily\stock_daily.parquet"
STOP_PCT = 0.07
SCHED_DIR = os.path.join(r"D:\QuantLab", "data", "schedules")
STOP_SWITCH = os.path.join(SCHED_DIR, "p16_exec_stop_obs_off")

RE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+\s+\[INFO\].*?reqid\s*=\s*0(.+?)_(\d+),\s*output\s*=\s*(.*)$")
RE_STOP = re.compile(r"STOP-ORDER ret=(-?\d+|None) prtype=(\d+) px=([\d.]+)(?:\s+pxsrc=\S+)?\s+SELL (\S+) (\d+)@([\d.]+) uid=(\S+)")
RE_HIT = re.compile(r"STOP HIT (\S+) (\d+)@([\d.]+)")
RE_FILL = re.compile(r"FILL (\S+) (BUY|SELL) (\d+)@([\d.]+) remark=(\S*)")


def _decode(b: bytes) -> str:
    for enc in ("gbk", "utf-8", "latin-1"):
        try:
            return b.decode(enc)
        except Exception:
            continue
    return b.decode("latin-1", errors="replace")


def parse_logs(since: str, until: str, accounts: set):
    """扫描 FormulaOutput，返回 stop_orders / fills 两个列表。"""
    orders, fills = [], []
    s, e = pd.Timestamp(since), pd.Timestamp(until)
    for d, acct_name, acct_id in LOG_DIRS:
        if acct_name not in accounts:
            continue
        for path in sorted(glob.glob(os.path.join(d, "XtClient_FormulaOutput_*.log"))):
            m = re.search(r"(\d{4})(\d{2})(\d{2})\.log$", path)
            if not m:
                continue
            day = pd.Timestamp("%s-%s-%s" % m.groups())
            if day < s or day > e:
                continue
            with open(path, "rb") as f:
                cur_ts, cur_engine = None, None
                for raw in f:
                    line = _decode(raw)
                    pm = RE_PREFIX.match(line)
                    if pm:
                        cur_ts, cur_engine = pm.group(1), pm.group(2)
                        output = pm.group(4)
                    else:
                        # QMT 会把同一条 print 拆成多行：续行没有时间戳/reqid 前缀，
                        # 必须继承上一行的 ts/engine，否则 STOP-ORDER / FILL 会漏采。
                        output = line
                    if not cur_ts:
                        continue
                    ts = cur_ts
                    engine = cur_engine
                    o = RE_STOP.search(output)
                    if o:
                        ret_raw, prtype, limit_px, code, vol, trig, uid = o.groups()
                        orders.append(dict(
                            ts=ts, date=ts[:10], account=acct_id, acct_name=acct_name,
                            engine=os.path.basename(engine.replace("\\", "/")),
                            code=code, vol=int(vol), trigger_px=float(trig),
                            limit_px=float(limit_px), uid=uid,
                            ret=None if ret_raw == "None" else int(ret_raw)))
                        continue
                    h = RE_HIT.search(output)
                    if h:
                        code, vol, trig = h.groups()
                        orders.append(dict(
                            ts=ts, date=ts[:10], account=acct_id, acct_name=acct_name,
                            engine=os.path.basename(engine.replace("\\", "/")),
                            code=code, vol=int(vol), trigger_px=float(trig),
                            limit_px=None, uid=None, ret=None))
                        continue
                    fl = RE_FILL.search(output)
                    if fl:
                        code, side, vol, px, remark = fl.groups()
                        fills.append(dict(
                            ts=ts, date=ts[:10], account=acct_id, acct_name=acct_name,
                            engine=os.path.basename(engine.replace("\\", "/")),
                            code=code, side=side, vol=int(vol), fill_px=float(px), remark=remark))
    # 同一事件 STOP HIT + STOP-ORDER 去重：同 code/同日 10 秒内，保留带 uid 的
    orders.sort(key=lambda x: (x["date"], x["code"], x["ts"], 0 if x["uid"] else 1))
    dedup = []
    for o in orders:
        if dedup and dedup[-1]["date"] == o["date"] and dedup[-1]["code"] == o["code"] \
                and abs((datetime.strptime(o["ts"], "%Y-%m-%d %H:%M:%S")
                         - datetime.strptime(dedup[-1]["ts"], "%Y-%m-%d %H:%M:%S")).total_seconds()) <= 10:
            if o["uid"] and not dedup[-1]["uid"]:
                dedup[-1] = o
            continue
        dedup.append(o)
    return dedup, fills


def log_coverage(since: str, until: str, accounts: set):
    """实际可见 FormulaOutput 日志文件的覆盖范围：(起, 止, 文件数)，无日志返回 None。"""
    s, e = pd.Timestamp(since), pd.Timestamp(until)
    days = []
    for d, acct_name, _ in LOG_DIRS:
        if acct_name not in accounts:
            continue
        for path in glob.glob(os.path.join(d, "XtClient_FormulaOutput_*.log")):
            m = re.search(r"(\d{4})(\d{2})(\d{2})\.log$", path)
            if not m:
                continue
            day = pd.Timestamp("%s-%s-%s" % m.groups())
            if s <= day <= e:
                days.append(day)
    if not days:
        return None
    return min(days).strftime("%Y-%m-%d"), max(days).strftime("%Y-%m-%d"), len(days)


def load_costs():
    """FIFO 持仓成本：返回 {(account, code, 'YYYY-MM-DD') -> 剩余持仓加权成本}。
    对每个卖出日，取该日之前所有买卖重建后的剩余成本（近似券商成本价）。"""
    lots = {}  # (account, code) -> list[[ts, vol, price]]
    cost_at = {}  # (account, code, date) -> avg cost
    rows = []
    for path, kind in LEDGERS:
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            rd = csv.DictReader(f)
            for r in rd:
                try:
                    rows.append((r["time"], r.get("account_id") or "67014907", r["code"],
                                 r["side"].upper(), int(float(r["vol"])), float(r["price"])))
                except Exception:
                    continue
    rows.sort()
    for ts, acct, code, side, vol, px in rows:
        key = (acct, code)
        ls = lots.setdefault(key, [])
        if side == "BUY":
            ls.append([vol, px])
        else:
            left = vol
            while left > 0 and ls:
                take = min(left, ls[0][0])
                ls[0][0] -= take
                left -= take
                if ls[0][0] == 0:
                    ls.pop(0)
        if ls:
            tot = sum(v for v, _ in ls)
            cost_at[(acct, code, ts[:10])] = sum(v * p for v, p in ls) / tot
    return cost_at


def load_quotes(since: str, until: str):
    df = pd.read_parquet(STOCK_DAILY, columns=["trade_date", "ts_code", "open", "close", "pre_close"]).reset_index()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df = df[(df["trade_date"] >= pd.Timestamp(since) - pd.Timedelta(days=10))
            & (df["trade_date"] <= pd.Timestamp(until))]
    return {(str(r.trade_date.date()), r.ts_code): (float(r.open), float(r.close), float(r.pre_close))
            for r in df.itertuples(index=False)}


def attach(fills, o):
    """给止损单找当日同 code 的卖出成交：优先 uid 精确匹配 remark，其次 15 分钟内最近一笔。"""
    cand = [f for f in fills if f["date"] == o["date"] and f["code"] == o["code"] and f["side"] == "SELL"]
    if o["uid"]:
        hit = [f for f in cand if f["remark"] == o["uid"]]
        if hit:
            return hit[0]
    t0 = datetime.strptime(o["ts"], "%Y-%m-%d %H:%M:%S")
    best, best_gap = None, 1e9
    for f in cand:
        gap = (datetime.strptime(f["ts"], "%Y-%m-%d %H:%M:%S") - t0).total_seconds()
        if 0 <= gap <= 900 and gap < best_gap:
            best, best_gap = f, gap
    return best


def build(since, until, accounts):
    orders, fills = parse_logs(since, until, accounts)
    costs = load_costs()
    quotes = load_quotes(since, until)
    events = []
    for o in orders:
        cost = None
        for back in range(0, 10):
            d = (pd.Timestamp(o["date"]) - pd.Timedelta(days=back)).date().isoformat()
            if (o["account"], o["code"], d) in costs:
                cost = costs[(o["account"], o["code"], d)]
                break
        q = quotes.get((o["date"], o["code"]))
        f = attach(fills, o)
        line = cost * (1 - STOP_PCT) if cost else None
        fill_px = f["fill_px"] if f else None
        ev = dict(date=o["date"], ts=o["ts"], account=o["account"], engine=o["engine"],
                  code=o["code"], vol=o["vol"], cost=cost, line=line,
                  trigger_px=o["trigger_px"], limit_px=o["limit_px"],
                  uid=o["uid"], ret=o["ret"], fill_px=fill_px,
                  fill_ts=f["ts"] if f else "")
        if q:
            op, cl, pre = q
            ev.update(open=op, close=cl, pre_close=pre,
                      overnight_pct=(op / pre - 1) * 100 if pre else None,
                      trig_vs_open_pct=(o["trigger_px"] / op - 1) * 100 if op else None,
                      close_vs_trig_pct=(cl / o["trigger_px"] - 1) * 100 if o["trigger_px"] else None)
        if cost and line:
            ev["gap_at_detect_pp"] = (line - o["trigger_px"]) / cost * 100
            if fill_px:
                ev["fill_vs_line_pp"] = (line - fill_px) / cost * 100
            if q:
                ev["close_vs_line_pct"] = (q[1] / line - 1) * 100
        if fill_px:
            ev["slip_trig_to_fill_pct"] = (o["trigger_px"] - fill_px) / o["trigger_px"] * 100
            if q:
                ev["close_vs_fill_pct"] = (q[1] / fill_px - 1) * 100
        # 归类
        if ev.get("overnight_pct") is not None and ev["overnight_pct"] <= -STOP_PCT * 100:
            ev["kind"] = "GAP_OPEN"
        elif fill_px and line and fill_px < line:
            ev["kind"] = "BELOW_LINE"
        else:
            ev["kind"] = "NORMAL"
        if ev.get("close_vs_line_pct") is not None and ev["close_vs_line_pct"] > 0:
            ev["kind"] += "+WHIPSAW"
        events.append(ev)
    return events


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def fmt(v, nd=2, unit="", signed=True):
    if v is None:
        return "—"
    return (("%+.*f" if signed else "%.*f") % (nd, v)) + unit


def fmt_uncollected(v, nd=3):
    """None 表示日志未采集（只有 STOP HIT、无 STOP-ORDER），不能显示成 0。"""
    return "未采集" if v is None else fmt(v, nd, signed=False)


def fmt_ret(v):
    return "未采集" if v is None else str(v)


def unfilled_note(e):
    ret = e.get("ret")
    if ret is None:
        return "返回码未采集，需核对原始日志/柜台回报"
    if ret != 0:
        return "passorder 返回 %s（被拒/失败），未形成有效委托" % ret
    return "passorder 成功（ret=0）但无成交记录，需核对柜台 200003 超时/撤单"


def report(events, since, until, coverage=None):
    os.makedirs(OUT_DIR, exist_ok=True)
    cols = ["date", "ts", "account", "engine", "code", "vol", "cost", "line", "trigger_px",
            "limit_px", "uid", "ret", "fill_px", "open", "pre_close", "close",
            "overnight_pct", "trig_vs_open_pct", "gap_at_detect_pp", "fill_vs_line_pp",
            "slip_trig_to_fill_pct", "close_vs_trig_pct", "close_vs_line_pct",
            "close_vs_fill_pct", "kind"]
    with open(os.path.join(OUT_DIR, "events.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for e in events:
            w.writerow(e)

    prod = [e for e in events if e["account"] == "67014907"]
    if coverage:
        cov_start, cov_end, n_logs = coverage
        span = "%s ~ %s" % (cov_start, cov_end)
        cov_note = "> 标称窗口 %s ~ %s；实际日志覆盖 %s ~ %s（%d 个日志文件）。" % (
            since, until, cov_start, cov_end, n_logs)
    else:
        span = "%s ~ %s" % (since, until)
        cov_note = "> 标称窗口 %s ~ %s；窗口内未找到 FormulaOutput 日志。" % (since, until)
    lines = ["# 执行层止损滑点观测（%s）" % span, "",
             cov_note,
             "> 只读派生：FormulaOutput + 账本 + astock。未改生产代码、未下单、未写 QMT / QMT_POOL。", "",
             "## 一、总览（主号 67014907）", "",
             "| 指标 | n | 均值 | 中位 | 说明 |", "|---|---|---|---|---|"]
    def row(name, key, note):
        xs = [e.get(key) for e in prod]
        vals = [x for x in xs if x is not None]
        lines.append("| %s | %d | %s | %s | %s |" % (
            name, len(vals), fmt(mean(vals)), fmt(st.median(vals) if vals else None), note))
    row("隔夜跳空（开/前收）", "overnight_pct", "%")
    row("触发价偏离止损线（pp，占成本）", "gap_at_detect_pp", "检测时已在线下的幅度")
    row("**成交偏离止损线（pp，占成本）**", "fill_vs_line_pp", "**1.66pp 对应的口径**")
    row("触发→成交滑点（%）", "slip_trig_to_fill_pct", "让价与撮合损耗")
    row("收盘 vs 触发价（%）", "close_vs_trig_pct", "正=卖完反弹（卖飞）")
    row("收盘 vs 止损线（%）", "close_vs_line_pct", "正=收盘已回到线上")
    lines += ["", "## 二、卖飞计数", ""]
    whip = [e for e in prod if e.get("close_vs_line_pct") is not None and e["close_vs_line_pct"] > 0]
    cont = [e for e in prod if e.get("close_vs_trig_pct") is not None and e["close_vs_trig_pct"] < 0]
    gapn = [e for e in prod if e.get("kind", "").startswith("GAP_OPEN")]
    lines += ["- 收盘回到止损线之上：**%d/%d**" % (len(whip), len(prod)),
              "- 收盘仍低于触发价（继续下跌）：**%d/%d**" % (len(cont), len(prod)),
              "- 开盘即跳空破线：**%d/%d**" % (len(gapn), len(prod))]
    unf = [e for e in prod if not e.get("fill_px")]
    ret_ok = len([e for e in prod if e.get("ret") == 0])
    ret_bad = len([e for e in prod if e.get("ret") is not None and e.get("ret") != 0])
    ret_na = len([e for e in prod if e.get("ret") is None])
    lines += ["", "## 三、委托返回码与未成交明细", "",
              "- passorder 返回码：ret=0 **%d/%d**；ret≠0 **%d/%d**；未采集 **%d/%d**" % (
                  ret_ok, len(prod), ret_bad, len(prod), ret_na, len(prod)),
              "- **止损单未成交：%d/%d**（仓位继续暴露）" % (len(unf), len(prod)),
              "", "### 未成交明细", ""]
    if unf:
        lines += ["| 日期 | 代码 | 触发价 | 委托价 | 返回码 | 当日收盘 | 说明 |",
                  "|---|---|---|---|---|---|---|"]
        for e in unf:
            lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                e["date"], e["code"], fmt(e.get("trigger_px"), 3, signed=False),
                fmt_uncollected(e.get("limit_px")), fmt_ret(e.get("ret")),
                fmt(e.get("close"), 3, signed=False), unfilled_note(e)))
    else:
        lines.append("无未成交止损。")
    lines += ["", "## 四、逐笔", "",
              "| 日期 | 引擎 | 代码 | 成本 | 止损线 | 触发 | 委托 | uid | 返回码 | 成交 | 收盘 | 成交偏离线 | 收盘vs触发 | 归类 |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for e in events:
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            e["date"], e["engine"].replace("STRATEGY_P16_", "").replace(".py", ""), e["code"],
            fmt(e.get("cost"), 3, signed=False), fmt(e.get("line"), 3, signed=False),
            fmt(e.get("trigger_px"), 3, signed=False),
            fmt_uncollected(e.get("limit_px")),
            e.get("uid") or "未采集",
            fmt_ret(e.get("ret")),
            fmt(e.get("fill_px"), 3, signed=False) if e.get("fill_px") else "未成交",
            fmt(e.get("close"), 3, signed=False),
            fmt(e.get("fill_vs_line_pp"), 2, "pp"), fmt(e.get("close_vs_trig_pct"), 2, "%"),
            e.get("kind", "")))
    lines += ["", "## 五、口径与限制", "",
              "- 成本价用账本 FIFO 重建（近似券商成本），账本缺失则该笔的「偏离线」类指标为空。",
              "- 成交价取 `FILL` 行；优先 uid 精确匹配，其次同 code 15 分钟内最近一笔卖单。",
              "- 「未采集」表示该笔只有 `STOP HIT`、没有 `STOP-ORDER`，委托价/uid/返回码不可得；不等同于 0。",
              "- `ret` 为 `passorder` 返回码：0=委托成功，非 0 或 None=被拒/异常；ret=0 但无成交需另查柜台回执。",
              "- 行情用 astock 原始价（不复权）；与成交价同口径。",
              "- 日志存在少量字节损坏（QMT 自身写入交错），仅使用 ASCII 字段，中文 reason 不参与解析。",
              "- 沙箱 70180771 默认不纳入总览（dry_run）；需要时加 `--include-sandbox`。"]
    out = os.path.join(OUT_DIR, "report_%s.md" % until.replace("-", ""))
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines[:30]))
    print("\n[out] %s" % out)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--include-sandbox", action="store_true")
    a = ap.parse_args()
    # 第 0 条护栏（AGENTS.md §9）：编辑/排障期落 data/schedules/p16_exec_stop_obs_off，
    # 存在即整轮跳过（退 0，不读日志、不写 events.csv / report）。
    if os.path.exists(STOP_SWITCH):
        print("[SKIP] 停机开关存在（%s），本轮跳过，exit 0" % STOP_SWITCH)
        return 0
    until = a.until or datetime.now().strftime("%Y-%m-%d")
    since = a.since or (datetime.strptime(until, "%Y-%m-%d") - timedelta(days=a.days)).strftime("%Y-%m-%d")
    accounts = {"main", "sandbox"} if a.include_sandbox else {"main"}
    ev = build(since, until, accounts)
    coverage = log_coverage(since, until, accounts)
    cov_txt = ("%s~%s（%d 个日志文件）" % coverage) if coverage else "无"
    print("[scan] 标称 %s~%s；实际日志 %s；止损事件 %d 笔" % (since, until, cov_txt, len(ev)))
    report(ev, since, until, coverage)
    return 0


if __name__ == "__main__":
    sys.exit(main())
