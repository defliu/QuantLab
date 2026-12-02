# coding: utf-8
"""T-20261115-002 第二批对账：G2 权益账本旧口径 vs 新口径（2026-12-02 收盘）。

只读复算脚本：读 g2_trade_log.csv / g2_strategy_capital.json.bak / astock 日线，
调用 g2_ledger_fifo 计算；产物写入 data/account_metrics/ 下【新文件名】，不覆盖历史 CSV。

口径：
- 账户 67014907（模拟盘主号），时点 2026-12-02 收盘；
- 新口径 realized = g2_trade_log.csv 全量成交 FIFO（含费 net / 毛 gross 双列）；
- 旧口径 realized = -6499（迁移前旧 fills，文件桥时代，来自 g2_strategy_capital.json.bak note）；
- legacy -6499 作为 era=file_bridge_legacy 隔离，不混入新账本 realized；
- 浮盈 = 用 12-02 收盘价对 FIFO 剩余持仓估算，仅对账展示，状态标记 unavailable。
"""
import csv
import json
import os
import sys
from collections import defaultdict, deque

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import g2_ledger_fifo as F  # noqa: E402

PROJ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(PROJ, "data", "account_metrics")
LEDGER = r"D:\QMT_POOL\g2_bridge\g2_trade_log.csv"
CAP_BAK = r"D:\QMT_POOL\g2_bridge\g2_strategy_capital.json.bak_pre_reset_20261115_184105"
ASTOCK = r"D:\astock\daily\stock_daily.parquet"
ASOF = "20261202"

TAG = "g2_ledger_fifo_reconcile_20261203"


def load_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def detail_fifo(rows, fees):
    """逐笔 FIFO 结转 realized（与 g2_ledger_fifo.compute_fifo 同口径），产出明细供归因。"""
    q = defaultdict(deque)
    out = []
    for idx, r in sorted(enumerate(rows), key=lambda ir: (str(ir[1].get("time", "")), ir[0])):
        code = str(r.get("code", "")).strip()
        side = str(r.get("side", "")).upper()
        try:
            vol = int(float(r["vol"]))
            price = float(r["price"])
        except (KeyError, TypeError, ValueError):
            continue
        if side == "BUY":
            amt = price * vol
            q[code].append([vol, (amt + F._buy_fee(amt, code, fees)) / vol, price])
            continue
        rem = vol
        legs = []
        while rem > 0 and q[code]:
            v, cps_net, cps_gross = q[code][0]
            take = min(v, rem)
            leg = {"take": take, "buy_price": round(cps_gross, 6)}
            if price > 0:
                sell_amt = price * take
                leg["realized_net"] = round((sell_amt - F._sell_fee(sell_amt, code, fees)) - cps_net * take, 6)
                leg["realized_gross"] = round((price - cps_gross) * take, 6)
            else:
                leg["realized_net"] = 0.0
                leg["realized_gross"] = 0.0
            legs.append(leg)
            rem -= take
            q[code][0][0] = v - take
            if q[code][0][0] <= 0:
                q[code].popleft()
        out.append({
            "time": r.get("time"), "code": code, "side": side, "vol": vol, "price": price,
            "remark": r.get("remark", ""), "reason": r.get("reason", ""),
            "realized_net": round(sum(x["realized_net"] for x in legs), 6),
            "realized_gross": round(sum(x["realized_gross"] for x in legs), 6),
            "legs": legs,
        })
    return out


def main():
    rows = load_rows(LEDGER)
    with open(CAP_BAK, encoding="utf-8") as f:
        cap_old = json.load(f)
    old_capital = float(cap_old["capital"])            # 93501
    old_note = cap_old.get("note", "")
    # legacy realized 从 note 解析：reconcile 滚动 realized=-6499 float=0
    import re
    m = re.search(r"realized=(-?\d+(?:\.\d+)?)", old_note)
    legacy_realized = float(m.group(1)) if m else None
    assert legacy_realized is not None, "legacy realized not found in cap bak note"
    assert abs(old_capital - (100000.0 + legacy_realized)) < 0.01, "旧口径 capital 与 realized 不自洽"

    fees = F.DEFAULT_FEES
    legacy = [{"era": "file_bridge_legacy", "source": "g2_strategy_capital.json.bak",
               "realized": legacy_realized, "note": old_note}]
    # 一次计算同时产出含费(net)/毛(gross) 两套 realized，均不含 legacy
    res = F.compute_fifo(rows, fees=fees, fee_mode="net", legacy_entries=legacy)
    sells = detail_fifo(rows, fees)

    # 12-02 收盘价（估算浮盈，仅对账展示）
    held = list(res["positions"].keys())
    close_map = {}
    if held:
        import pandas as pd
        df = pd.read_parquet(ASTOCK, columns=["close"])
        di = df.index
        mask = (di.get_level_values(0) == pd.Timestamp("2026-12-02")) & (di.get_level_values(1).isin(held))
        for (dt, code), row in df[mask].iterrows():
            close_map[code] = float(row["close"])
    fl = F.estimate_float_for_report_only(res["positions"], close_map, fees=fees)

    # ---- 三组对账数字 ----
    r_new_net = res["realized"]          # 含费（真相源口径）
    r_new_gross = res["realized_gross"]  # 毛额（对齐第一批 -3104 粗算量级）
    r_old = legacy_realized
    eq_new_net = res["equity"]
    eq_new_gross = res["equity_gross"]
    eq_old = old_capital
    out = {
        "meta": {
            "task": "T-20261115-002 第二批", "asof": ASOF, "account_id": "67014907",
            "account_type": "模拟盘主号", "ledger": LEDGER, "ledger_rows": len(rows),
            "calc_dir": os.path.dirname(os.path.abspath(__file__)),
            "fee_source": "p16_param_schema.py:126-129 (v13 段，同账号同券商)",
            "new_start_capital": 100000.0,
            "caps": "含费=net / 不含费=gross；realized=账面已实现，浮盈=12-02收盘市值估算(unavailable)",
        },
        "numbers": {
            "realized_old": round(r_old, 2),
            "realized_new_net": round(r_new_net, 2),
            "realized_new_gross": round(r_new_gross, 2),
            "realized_diff_net": round(r_new_net - r_old, 2),
            "realized_diff_gross": round(r_new_gross - r_old, 2),
            "equity_old": round(eq_old, 2),
            "equity_new_net": round(eq_new_net, 2),
            "equity_new_gross": round(eq_new_gross, 2),
            "equity_diff_net": round(eq_new_net - eq_old, 2),
            "equity_diff_gross": round(eq_new_gross - eq_old, 2),
            "float_pnl_unavailable_amount_est": fl["float_pnl_est"],
            "float_pnl_status": fl["status"],
        },
        "positions": res["positions"],
        "float_detail": fl["detail"],
        "legacy_breakdown": res["legacy_breakdown"],
        "era_breakdown": res["era_breakdown"],
        "sell_detail": sells,
        "counts": {"buys": res["buys"], "sells": res["sells"],
                   "zero_price_sells": res["zero_price_sells"]},
    }

    os.makedirs(OUT, exist_ok=True)
    jp = os.path.join(OUT, TAG + ".json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    # 对账表 CSV（逐笔已实现，归因用）
    cp = os.path.join(OUT, TAG + "_detail.csv")
    with open(cp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "code", "side", "vol", "price", "remark", "reason",
                    "realized_net", "realized_gross"])
        for s in sells:
            w.writerow([s["time"], s["code"], s["side"], s["vol"], s["price"],
                        s["remark"], s["reason"], s["realized_net"], s["realized_gross"]])

    # 汇总表 CSV（三组数字）
    sp = os.path.join(OUT, TAG + "_summary.csv")
    with open(sp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["指标", "旧口径", "新口径(含费net)", "新口径(毛gross)", "差额net", "差额gross"])
        w.writerow(["realized 已实现", r_old, r_new_net, r_new_gross,
                    r_new_net - r_old, r_new_gross - r_old])
        w.writerow(["equity G2权益", eq_old, eq_new_net, eq_new_gross,
                    eq_new_net - eq_old, eq_new_gross - eq_old])
        w.writerow(["float_pnl 浮盈", "估算(未入账)", fl["float_pnl_est"], fl["float_pnl_est"],
                    "unavailable", "unavailable"])

    print("=== 三组数字 ===")
    n = out["numbers"]
    for k, v in n.items():
        print("  %-38s %s" % (k, v))
    print("=== 持仓(12-02 FIFO剩余) ===")
    for c, p in res["positions"].items():
        print("  %s vol=%d cost_net=%.4f close=%s" % (
            c, p["vol"], p["cost_net"], close_map.get(c)))
    print("=== 已实现归因(SELL, net) ===")
    for s in sells:
        if s["side"] == "SELL" and s["price"] > 0:
            print("  %s %s vol=%d @%s → %+.2f" % (
                s["time"], s["code"], s["vol"], s["price"], s["realized_net"]))
    print("OUT:", jp, cp, sp, sep="\n  ")


if __name__ == "__main__":
    main()
