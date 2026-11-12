# coding: utf-8
"""G2 日终对账（2026-11-03 重写：数据源全部换活口径，T-20261103 P0-1）。

旧版读文件桥 state/fills_*.json + cmd/positions_cfg_*.json——那条链自 10-16 起
架构性死亡（QMT 沙箱 Forbidden FileIO），旧版只能靠 source_unavailable 诚实承认
「没在看」（fills=0/孤儿=0 ≠ 通过）。本版按 20261103 对账审计卡指令换活源：

  账本   = xt_exec.ledger_from_trades(G)      ← g2_trade_log.csv（hub /report 落账，活）
  持仓   = 执行壳 POS 自报（check_running_tag.latest_positions，主号 FormulaOutput，活）
  归属   = 同账号 67014907 三账本（G2 / V13=data/qmt_trade_log.csv / ENS=ens_trade_log.csv）；
           POS 是**全账户**口径，凡不归属三账本之一的才算孤儿（绝不纳管）
  成交   = g2_trade_log.csv 当日行（能进账本的都已成交，无状态机）
  建仓日 = 自动回补：账本有净持仓但 g2_hold_dates.json 无记录 → 取该票账本最早 BUY 日
           （修 603986.SH 案例：执行壳下单落了账本、但写不了 hold_dates 文件，
            缺建仓日会让 15 日持有规则永久 skip）
  资金池 = **只读上报，不滚动**：现值 93501 里的 -6499 已实现盈亏来自迁移（10-22）前
           旧 fills，g2_trade_log.csv 里没有这些记录；从现账本重算会把基数当 100000
           → 次日买入预算超配。真修复（按账户权益滚动）需单独拍板，本版不做。

JSON 键保持向后兼容（p16_close_report._reconcile_line / de_guard_runner 消费）。
用法：
  python reconcile_g2.py                # 今天
  python reconcile_g2.py --date 20261102
产物：data/reconcile_g2/reconcile_g2_<date>.md/.json；有 issues 退出码 1。
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import g2_config as G
import xt_exec
import check_running_tag as TC
from qmt_bridge_client import notify_feishu

# 主号客户端（67014907）：G2/V13 执行壳 POS 自报所在（D:\国金QMT交易端模拟）。
# ★ 绝不是交易版（D:\国金证券QMT交易端 = 真钱，禁碰）；沙箱在另一目录、账号 70180771 不在此口径内。
MAIN_QMT_DIR = r"D:\国金QMT交易端模拟"

TERMINAL_STATUS = ("FILLED", "PARTIAL_FILLED", "CANCELED", "REJECTED", "UNCONFIRMED", "ABANDONED")
_DATE_RE = re.compile(r"^\d{8}$")


# ---------------------------------------------------------------- 建仓日

def _load_hold_dates(path=None):
    """读建仓日，**走 rebalance_g2.save_hold_dates 的包装结构**：
    {"account_id", "strategy", "hold_dates": {code: "YYYYMMDD"}, "updated_at"}。
    账号戳不符 → 不消费（返回 {}，防幽灵持仓，T-20260823-004 同族）；
    兼容扁平 {code: date} 档（测试/早期手工档）。"""
    path = path or G.HOLD_DATES_FILE
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    if not isinstance(d, dict):
        return {}
    if "hold_dates" in d:
        acct = str(d.get("account_id", "") or "")
        if acct and acct != str(G.ACCOUNT_ID):
            print("[建仓日] 账号戳不符（档=%s，本策略=%s）→ 不消费，按无记录处理"
                  % (acct, G.ACCOUNT_ID))
            return {}
        d = d.get("hold_dates")
        if not isinstance(d, dict):
            return {}
    return {str(k): str(v) for k, v in d.items() if isinstance(v, str) and v}


def _save_hold_dates(hold_dates, path=None):
    """原子写建仓日（与 rebalance_g2.save_hold_dates 同构的包装结构，写前备份旧档
    ——建仓日属交易账本数据，AGENTS：改前必备份）。"""
    path = path or G.HOLD_DATES_FILE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        bak = "%s.bak_%s" % (path, time.strftime("%Y%m%d_%H%M%S"))
        try:
            with open(path, encoding="utf-8") as f:
                old = f.read()
            with open(bak, "w", encoding="utf-8") as f:
                f.write(old)
        except Exception as e:
            print("[建仓日] 备份失败 %r（放弃回补，不改原档）" % (e,))
            return False
    payload = {
        "account_id": G.ACCOUNT_ID,
        "strategy": G.STRATEGY,
        "hold_dates": {str(k): str(v) for k, v in sorted(hold_dates.items())},
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": "reconcile_g2 建仓日回补（缺记录按账本最早 BUY 日补）",
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return True


def backfill_hold_dates(ledger, trades, apply=True, path=None):
    """账本净持仓缺建仓日 → 回补为该票账本**最早 BUY 日**。

    背景（2026-11-03 审计卡 P1-3）：执行壳 BUY 只写 g2_trade_log.csv（hub /report
    append_ledger），写不了 g2_hold_dates.json（QMT 沙箱）；旧外部补账脚本只补
    trade_log 不补 hold_dates ⇒ 603986.SH 永远「缺建仓日 skip」、15 日持有规则失效。
    返回 (hold_dates, backfilled)；apply=False 只算不写（测试用）。
    """
    hold_dates = _load_hold_dates(path)
    first_buy = {}
    for r in trades:
        if str(r.get("side", "")).upper() != "BUY":
            continue
        code = (r.get("code") or "").strip()
        if code not in ledger:
            continue
        ts = (r.get("time") or "").strip()
        if len(ts) >= 10 and ts[4] == "-" and ts[7] == "-":
            d = ts[0:4] + ts[5:7] + ts[8:10]
            if _DATE_RE.match(d) and (code not in first_buy or d < first_buy[code]):
                first_buy[code] = d
    backfilled = {}
    for code in ledger:
        cur = hold_dates.get(code, "")
        if _DATE_RE.match(cur or ""):
            continue
        d = first_buy.get(code)
        if d:
            backfilled[code] = d
    if backfilled and apply:
        hold_dates.update(backfilled)
        if not _save_hold_dates(hold_dates, path):
            # 备份失败未落盘：回退为盘上原档，回补视为未生效
            return _load_hold_dates(path), {}
    elif backfilled:
        hold_dates.update(backfilled)
    return hold_dates, backfilled


# ---------------------------------------------------------------- 采集

def collect(date):
    """采集对账原始输入（全部只读）。

    返回 dict：trades（全账本行）/ fills（当日行）/ ledger（G2 净持仓）/
    v13_ledger / ens_ledger（同账号他策略账本，归属判定用）/
    pos / pos_meta（执行壳 POS 自报，主号 FormulaOutput）。
    """
    trades = xt_exec.load_trades(G)
    day_prefix = "%s-%s-%s" % (date[:4], date[4:6], date[6:8])
    fills = [r for r in trades if (r.get("time") or "").startswith(day_prefix)]
    ledger = xt_exec.ledger_from_trades(G)

    v13_ledger = {}
    try:
        import qmt_config as C
        v13_ledger = xt_exec.ledger_from_trades(C)
    except Exception as e:
        print("[归属] V1.3 账本读取失败（孤儿判定少一道归属，仅提示）: %r" % (e,))
    ens_ledger = {}
    try:
        import g2_ens_config as E
        ens_ledger = xt_exec.ledger_from_trades(E)
    except Exception as e:
        print("[归属] ENS 账本读取失败（孤儿判定少一道归属，仅提示）: %r" % (e,))

    # latest_positions 用 %Y%m%d 拼日志文件名；--date 接受 2026-11-12，须归一
    pos, pos_meta = TC.latest_positions(MAIN_QMT_DIR, date.replace("-", ""))
    return {
        "trades": trades, "fills": fills, "ledger": ledger,
        "v13_ledger": v13_ledger, "ens_ledger": ens_ledger,
        "pos": pos, "pos_meta": pos_meta,
    }


# ---------------------------------------------------------------- 报告

def build_report(date, c, hold_dates, backfilled):
    """纯函数：由采集结果组装报告 dict（不落盘、不写状态）。"""
    ledger = c["ledger"]
    pos = c["pos"]
    pos_meta = c["pos_meta"]
    _has_pos = bool(pos_meta.get("found"))
    fills = c["fills"]

    report = {
        "date": date, "account_id": G.ACCOUNT_ID, "strategy": "g2",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        # 本地脚本无「连接」概念，恒 True 占位：渲染层把 connected:false 当连接失败
        "connected": True,
        "fills": [{"code": r.get("code", ""), "side": r.get("side", ""),
                   "vol": r.get("vol", 0), "price": r.get("price", 0),
                   "time": r.get("time", "")} for r in fills],
        "fills_total": len(fills),
        "fills_by_status": {"FILLED": len(fills)},
        "pending": [], "pending_count": 0,
        "ledger": {k: v["vol"] for k, v in ledger.items()},
        "ledger_detail": {k: {"vol": v["vol"], "cost": v["cost"]} for k, v in ledger.items()},
        "account_positions": {k: v["vol"] for k, v in pos.items()},
        "orphans": [], "cross_strategy": [], "issues": [], "notes": [],
        "hold_dates": hold_dates,
        "hold_dates_backfilled": backfilled,
        "pos_source": {"client": MAIN_QMT_DIR, "ts": pos_meta.get("ts"),
                       "n": pos_meta.get("n"), "err": pos_meta.get("err") or ""},
    }

    # ---- 持仓源状态（★ 保留旧字符串口径：snapshot_missing 单判据 = not _has_pos）----
    source_unavailable = not _has_pos
    snapshot_missing = not _has_pos
    report["source_unavailable"] = source_unavailable
    report["snapshot_missing"] = snapshot_missing
    report["source"] = {"pos_self_report_today": _has_pos}

    if source_unavailable:
        report["notes"].append(
            "SOURCE_UNAVAILABLE：当日主号 FormulaOutput 无 POS 自报行（执行壳未启动/"
            "当日无行情触发/POS-ERR）。**查询失败 ≠ 空仓**，本次差额与孤儿判定已跳过——"
            "不是「无差额」，是「账户侧没看到」。err=%s" % (pos_meta.get("err") or "-"))
    else:
        if pos_meta.get("n") == 0:
            report["notes"].append(
                "EMPTY_POSITIONS：POS 自报存在且为空（账户真空仓），已按空仓对账")
        if pos_meta.get("err"):
            report["notes"].append(
                "POS 自报最后一次带 err=%s（此前查询失败过，以最后一次成功自报为准）"
                % pos_meta["err"])

    # ---- 差额（G2 账本 vs 账户 POS，仅 G2 账本内的票）----
    deltas = {}
    if not snapshot_missing:
        for code, ld in ledger.items():
            acc_vol = (pos.get(code) or {}).get("vol", 0)
            diff = acc_vol - ld["vol"]
            if diff:
                deltas[code] = diff
                report["issues"].append(
                    "持仓差额: %s 账本 %d / 账户 %d 股（%s）" % (
                        code, ld["vol"], acc_vol,
                        "账户多，疑买入未落账" if diff > 0 else "账本多，疑卖出未回写，需排查"))
    report["deltas"] = deltas

    # ---- 孤儿 / 跨策略归属（POS 是全账户口径：67014907 = G2 + V1.3 共用）----
    other_codes = set(c["v13_ledger"]) | set(c["ens_ledger"])
    report["other_strategy_holdings"] = sorted(other_codes)
    if not snapshot_missing:
        for code, pv in sorted(pos.items()):
            if code in ledger:
                continue
            # ★ 2026-11-04 修（对账假阳性）：QMT position 对当日已清仓票仍保留
            #   vol=0 行，执行壳 POS 自报如实照抄 → 旧实现把每条清仓记录报成
            #   「孤儿持仓 账户 0 股」，每有票清仓就固定误报一条「需人工裁决」。
            #   孤儿语义 = 账户**有量**但三账本均无记录；0 股残留行不算。
            if (pv.get("vol") or 0) <= 0:
                continue
            if code in c["v13_ledger"]:
                report["cross_strategy"].append(
                    {"code": code, "vol": pv["vol"], "owner": "v13",
                     "hint": "V1.3 账本持仓（同账号 67014907，非 G2 孤儿）"})
            elif code in c["ens_ledger"]:
                report["cross_strategy"].append(
                    {"code": code, "vol": pv["vol"], "owner": "ens",
                     "hint": "ENS 账本持仓（同账号，非 G2 孤儿）"})
            else:
                report["orphans"].append(
                    {"code": code, "vol": pv["vol"],
                     "hint": "账户有票但三账本（G2/V1.3/ENS）均无记录，孤儿持仓，"
                             "G2 不纳管，需人工裁决"})
                report["issues"].append(
                    "孤儿持仓: %s 账户 %d 股无任何账本归属（不纳管，人工裁决）"
                    % (code, pv["vol"]))
        if report["cross_strategy"]:
            report["notes"].append(
                "账户含 %d 只他策略持仓（%s），同账号归属正常，非孤儿"
                % (len(report["cross_strategy"]),
                   ",".join(o["code"] + "→" + o["owner"] for o in report["cross_strategy"])))

    # ---- 建仓日回补提示（修复动作，进 notes 不进 issues，防 DE 每日误触发）----
    if backfilled:
        report["notes"].append(
            "HOLD_DATES_BACKFILLED：账本持仓缺建仓日已自动回补 %d 只（%s）——"
            "执行壳 BUY 落了账本但写不了 hold_dates 文件，此处按账本最早 BUY 日补"
            % (len(backfilled),
               ",".join("%s→%s" % (k, v) for k, v in sorted(backfilled.items()))))

    # ---- 资金池（只读上报，不滚动，见模块 docstring）----
    report["capital_rolled"] = None
    try:
        report["capital"] = G.load_g2_capital()
    except Exception as e:
        report["capital"] = None
        print("[资金池] 读取失败（不影响对账）: %r" % (e,))
    report["notes"].append(
        "资金池只读上报（capital=%s），本次不滚动：现值含迁移（10-22）前旧 fills 的已实现盈亏，"
        "g2_trade_log.csv 无这些记录，按现账本重算会把基数当 100000 超配买入预算；"
        "真修复（按账户权益滚动）需单独拍板" % report["capital"])
    report["notes"].append(
        "pending 无上报口径（文件桥已作废，活跃单以客户端委托页为准）；"
        "asset 无外部源（xtquant 在 2.1.33 已死），以客户端为准")

    return report


# ---------------------------------------------------------------- 输出

def write_md(report, path):
    date = report["date"]
    ledger = report["ledger_detail"]
    pos = report["account_positions"]
    lines = ["# G2 日终对账 %s" % date, "",
             "- 账号 %s（主号，G2/V1.3 执行壳共用）" % report["account_id"],
             "- 生成 %s" % report["generated_at"], ""]
    lines.append("## 成交（%d 笔）" % report["fills_total"])
    for f in report["fills"]:
        lines.append("- %s %s %s %s@%s" % (f.get("time", ""), f.get("side", ""),
                                           f.get("code", ""), f.get("vol", 0), f.get("price", 0)))
    if not report["fills"]:
        lines.append("- 当日无成交")
    lines.append("")
    lines.append("## G2 账本 vs 账户持仓（POS 自报 %s）"
                 % (report["pos_source"].get("ts") or "无"))
    for code in sorted(set(ledger) | set(pos)):
        lv = ledger.get(code, {}).get("vol", 0)
        av = pos.get(code, 0)
        cost = ledger.get(code, {}).get("cost", 0)
        diff = av - lv
        flag = "✓" if diff == 0 else ("⚠ 账户多 %d" % diff if diff > 0 else "⚠ 账户少 %d" % -diff)
        lines.append("- %s G2账本=%d@%.4f 账户=%d %s" % (code, lv, cost, av, flag))
    if not (ledger or pos):
        lines.append("- （账本与账户均空）")
    if report.get("snapshot_missing"):
        lines.append("⚠ SNAPSHOT_MISSING: 当日无 POS 自报，差额与孤儿判定跳过，"
                     "查询失败 ≠ 空仓，请人工核对客户端。")
    lines.append("")
    lines.append("## 他策略 / 孤儿")
    for o in report["cross_strategy"]:
        lines.append("- %s %d 股：%s" % (o["code"], o["vol"], o["hint"]))
    for o in report["orphans"]:
        lines.append("- %s %d 股：%s" % (o["code"], o["vol"], o["hint"]))
    if not (report["cross_strategy"] or report["orphans"]):
        lines.append("- 无")
    if report["hold_dates_backfilled"]:
        lines.append("")
        lines.append("## 建仓日回补")
        for k, v in sorted(report["hold_dates_backfilled"].items()):
            lines.append("- %s → %s" % (k, v))
    lines.append("")
    lines.append("## 备注")
    for n in report["notes"]:
        lines.append("- %s" % n)
    lines.append("")
    lines.append("## 问题")
    if report["issues"]:
        for i in report["issues"]:
            lines.append("- ⚠ %s" % i)
    else:
        lines.append("- 无")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser(description="G2 日终对账（活口径：账本+POS 自报）")
    ap.add_argument("--date", default=None)
    ap.add_argument("--no-backfill", action="store_true",
                    help="只诊断不回补建仓日（测试/人工核对用）")
    args = ap.parse_args()
    date = args.date or time.strftime("%Y%m%d")

    c = collect(date)
    hold_dates, backfilled = backfill_hold_dates(
        c["ledger"], c["trades"], apply=not args.no_backfill)
    report = build_report(date, c, hold_dates, backfilled)

    out_dir = os.path.join(G.DATA_DIR, "reconcile_g2")
    os.makedirs(out_dir, exist_ok=True)
    jp = os.path.join(out_dir, "reconcile_g2_%s.json" % date)
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    mp = os.path.join(out_dir, "reconcile_g2_%s.md" % date)
    write_md(report, mp)
    print("对账完成: %s" % jp)
    print("成交=%d 账本=%d 持仓=%d 差额=%d 孤儿=%d 跨策略=%d 问题=%d 建仓日回补=%d" % (
        report["fills_total"], len(report["ledger"]), len(report["account_positions"]),
        len(report["deltas"]), len(report["orphans"]), len(report["cross_strategy"]),
        len(report["issues"]), len(backfilled)))
    for i in report["issues"]:
        print("  [ISSUE] %s" % i)
    # 飞书通知（对账结果摘要；有 issue 标 ⚠）
    try:
        issue_txt = "\n".join("⚠ " + i for i in report["issues"]) if report["issues"] else "无问题"
        notify_feishu("【G2对账 %s】成交=%d 差额=%d 孤儿=%d 问题=%d 建仓日回补=%d\n%s" % (
            date, report["fills_total"], len(report["deltas"]), len(report["orphans"]),
            len(report["issues"]), len(backfilled), issue_txt))
    except Exception as e:
        print("[通知] 对账飞书异常: %s" % e)
    return 1 if report["issues"] else 0


if __name__ == "__main__":
    sys.exit(main())
