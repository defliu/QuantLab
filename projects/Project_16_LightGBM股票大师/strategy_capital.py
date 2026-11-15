# coding: utf-8
"""策略资金池计算：初始启动资金 + 已实现盈亏 + 策略持仓浮盈 = 当前可加仓额度。

账户约 1000 万，但策略只用 START_CAPITAL 建仓；收益（已实现 + 浮盈）滚动进资金池，
下次买入的 --total 用此资金池，实现"赚的钱滚动加仓"。

输出：
  - 控制台打印资金池构成
  - 写入 data/strategy_capital.json（供 9:45 买入任务读取 --total）

用法：
  python strategy_capital.py
"""
import csv
import json
import os
import sys
import time
from collections import defaultdict, deque

import qmt_config as C

sys.path.append(C.XTPACK)

CAP_FILE = os.path.join(os.path.dirname(C.SIGNAL_FILE), "strategy_capital.json")

# ---- 浮盈数据可用性标记（2026-11-15 立，T-20261115-004 P1，诚哥拍板「预算口径选 A：V1.3 资金池维持现状」）----
# 背景：xtquant 外部通道在 QMT 2.1.33 已死，calc_position_float() 连不上时静默按 0 计，
#   导致 capital = 初始 + 已实现 + 0，**不含浮动盈亏**，但账本文件里没有任何标记，
#   报表读者会误以为它是完整权益。此前 reconcile_20261113.md 亦写「QMT 连接失败，未实测」。
# 整改（只加标记、不改数值）：FLOAT_PNL_STATUS 由 calc_position_float() 各分支设置，
#   main() 写入 strategy_capital.json 的 float_pnl_status / float_pnl_reason 两个新字段，
#   并在不可用时 FAIL-LOUD 打印。capital 公式与 float_pnl 数值**完全不变**（选 A 维持现状）。
# 下游兼容：push_strategy_metrics_card.py 读 float_pnl/capital/realized，nightly_check.py 读
#   account_id，新增字段不影响；push 卡另有「沙箱实时浮动优先」口径，仍以 derived 字段标注。
FLOAT_PNL_STATUS = {"available": False, "reason": "not_checked"}


def _set_float_status(available, reason):
    global FLOAT_PNL_STATUS
    FLOAT_PNL_STATUS = {"available": bool(available), "reason": str(reason)}


def _buy_fee(amt, code):
    """买入手续费：佣金(最低5元) + 沪市过户费。"""
    return max(C.COMM_MIN, amt * C.COMM_RATE) + (amt * C.TRANS_RATE if code.startswith("6") else 0.0)


def _sell_fee(amt, code):
    """卖出手续费：佣金(最低5元) + 印花税 + 沪市过户费。"""
    return (max(C.COMM_MIN, amt * C.COMM_RATE) + amt * C.STAMP_RATE
            + (amt * C.TRANS_RATE if code.startswith("6") else 0.0))


# ---- 资金池口径：排除超买标的（策略真实盈利口径，2026-08-27 诚哥拍板） ----
# 8/24 bug1 用账户全量资金买入 300684（939万），其已实现/浮盈不属于策略真实选股收益；
# 资金池基数只保留策略真实盈利（START_CAPITAL + 策略真实已实现 + 策略真实持仓浮盈）。
# 新增超买/手工标的时把代码加进此集合（同时该标的后续盈亏不再计入资金池）。
EXCLUDE_CODES = {"300684.SZ"}


def calc_realized():
    """FIFO 配对成交记录，按实盘费率扣交易成本，计算已实现盈亏（净额）。

    买入按含费成本入账（成交额 + 买入手续费），卖出按净回笼（成交额 - 卖出手续费），
    已实现 = Σ 卖出净回笼 - Σ 配对买入含费成本。结算口径统一用实盘费率（qmt_config）。
    排除 EXCLUDE_CODES（超买/手工标的）。

    零价 SELL（price=0，成交价未回填）语义（T-20261002-001 项2 修复）：
      - **消耗** FIFO 成本层：成交是真实的，持仓必须扣减。历史实现整条 continue，
        导致后续有价 SELL 错配更早那批买入成本，把 A 批成本记到 B 批卖出上；
        且与同文件 _fifo_positions_from_log()（浮盈成本，已正确消耗）口径相反，
        导致「已实现」与「浮盈」用了两套成本基准，资金池失真。
      - **不计算**该笔已实现盈亏：成交价未知，若照算会把整批成本一次性写成巨额亏损。
      - 下游须把这类记录落 qmt_pending_fills.jsonl 待回补（见 order_guard）。
    """
    q = defaultdict(deque)  # code -> deque[(vol, cost_per_share含费)]
    realized = 0.0
    rows = C.load_trade_log_rows()
    rows.sort(key=lambda r: r.get("time", ""))
    for r in rows:
        code, side = r.get("code", ""), r.get("side", "")
        if not code or code in EXCLUDE_CODES:
            continue
        try:
            vol = int(float(r["vol"]))
            price = float(r["price"])
        except (TypeError, ValueError, KeyError):
            continue
        if side == "BUY":
            amt = price * vol
            q[code].append((vol, (amt + _buy_fee(amt, code)) / vol))
        elif side == "SELL":
            sell_vol = vol
            while sell_vol > 0 and q[code]:
                v, cost_per = q[code][0]
                take = min(v, sell_vol)
                # price=0 成交价未回填：不算该笔盈亏，但必须扣减 FIFO 成本层
                # （与 reconcile_trades.derive_positions / _fifo_positions_from_log 同口径）
                if price > 0:
                    sell_amt = price * take
                    realized += (sell_amt - _sell_fee(sell_amt, code)) - cost_per * take
                sell_vol -= take
                q[code][0] = (v - take, cost_per)
                if q[code][0][0] <= 0:
                    q[code].popleft()
    return realized


def _query_positions_with_retry(trader, account, retries=2, wait=8):
    """query_stock_positions 非交易时段不稳定，重试直至非空。"""
    for i in range(retries + 1):
        time.sleep(wait)
        positions = trader.query_stock_positions(account)
        if positions:
            return positions
        print(f"    持仓查询第 {i+1} 次为空，重试 ...")
    return None


def _fifo_positions_from_log():
    """从 qmt_trade_log.csv 用 FIFO 推导当前持仓与成本（含费均价，与 reconcile_trades 同口径）。

    返回 {code: (net_vol, avg_cost_含费)}。price=0 的市价清仓记录同样扣减；未买入过的代码忽略。
    """
    q = {}
    from collections import defaultdict, deque
    qq = defaultdict(deque)
    rows = C.load_trade_log_rows()
    rows.sort(key=lambda r: r.get("time", ""))
    for r in rows:
        code, side = r.get("code", ""), r.get("side", "")
        if not code or code in EXCLUDE_CODES:
            continue
        try:
            vol = int(float(r["vol"]))
            price = float(r["price"])
        except (TypeError, ValueError, KeyError):
            continue
        if side == "BUY":
            amt = price * vol
            qq[code].append((vol, (amt + _buy_fee(amt, code)) / vol))
        elif side == "SELL":
            # price=0 市价清仓同样扣减持仓量（与 reconcile_trades.derive_positions 同口径）；
            # 盈亏由 calc_realized 单独计算并在 price<=0 时跳过，此处只维护 FIFO 持仓。
            sv = vol
            while sv > 0 and qq[code]:
                v, cp = qq[code][0]
                take = min(v, sv)
                sv -= take
                qq[code][0] = (v - take, cp)
                if qq[code][0][0] <= 0:
                    qq[code].popleft()
    for code, dq in qq.items():
        tv = sum(v for v, _ in dq)
        if tv > 0:
            tc = sum(v * c for v, c in dq)
            q[code] = (tv, tc / tv)
    return q


def calc_position_float():
    """查询 QMT 实际持仓中"策略买入过"的股票浮盈。

    成本用成交记录 FIFO 含费均价（与 reconcile_trades 一致；QMT open_price 对 300684 曾返回异常值
    -40.92/1002.90，不可信，仅作无 FIFO 记录的兜底）。
    """
    float_pnl = 0.0
    # 策略持仓 = 成交记录 FIFO 净持仓>0 的代码（账户历史持仓不计入）
    fifo = _fifo_positions_from_log()
    if not fifo:
        # 无持仓时浮盈为 0 是**真实值**，不是降级；但为避免与「连不上按 0 计」混淆，仍显式标注。
        _set_float_status(True, "无策略持仓，浮盈为 0（正常，非降级）")
        return 0.0
    try:
        from xtquant import xttrader, xttype
        trader = xttrader.XtQuantTrader(C.USERDATA, int(time.time()))
        trader.start()
        if trader.connect() != 0:
            _set_float_status(False, "xtquant connect != 0（QMT 外部通道不可读，2.1.33 已死）")
            return 0.0
        account = xttype.StockAccount(C.ACCOUNT_ID)
        trader.subscribe(account)
        positions = _query_positions_with_retry(trader, account)
        if not positions:
            print("    !! 多次查询持仓仍为空，浮盈按 0 计（非交易时段常见）")
            _set_float_status(False, "多次查询持仓仍为空（非交易时段 / 通道不可读）")
            trader.stop()
            return 0.0
        # 取现价兜底（market_value 可能缺失）
        prices = {}
        try:
            from xtquant import xtdata
            codes = [getattr(p, "stock_code", "") for p in positions if getattr(p, "stock_code", "") in fifo]
            if codes:
                xtdata.subscribe_quote(codes, period="tick", count=-1)
                time.sleep(1)
                ticks = xtdata.get_full_tick(codes)
                prices = {c: float(t.get("lastPrice", 0) or 0) for c, t in ticks.items()}
        except Exception as e:
            # 取现价兜底失败：market_value 仍可用于估值，不算完全降级，但必须可见（FAIL-LOUD）。
            print(f"    !! 实时行情取价失败，浮盈改用 market_value 兜底: {e!r}")
        for p in positions:
            code = getattr(p, "stock_code", "")
            if code not in fifo:
                continue
            vol = int(getattr(p, "volume", 0) or 0)
            if vol <= 0:
                # QMT 当天卖出后，持仓列表仍会显示该股但数量为 0（次日才清除）。
                # 判断持仓必须以持仓数量 >0 为准，vol=0 即已卖出，必须过滤，否则误算浮盈/资金池。
                continue
            cost = fifo[code][1] if fifo[code][0] > 0 else 0.0   # FIFO 含费均价（权威成本）
            if cost <= 0:
                cost = float(getattr(p, "open_price", 0) or 0)    # 仅无 FIFO 记录时兜底
            mkt = getattr(p, "market_value", 0) or 0
            if mkt > 0:
                float_pnl += mkt - cost * vol
            elif prices.get(code, 0) > 0:
                float_pnl += (prices[code] - cost) * vol
        trader.stop()
        _set_float_status(True, "QMT 持仓与估值可用，浮盈为真实值")
    except Exception as e:
        print(f"    !! 查询持仓浮盈异常: {e!r}（按 0 计）")
        _set_float_status(False, "查询持仓浮盈异常: %r（按 0 计，capital 不含浮盈）" % e)
    return float_pnl


def main():
    realized = calc_realized()
    float_pnl = calc_position_float()
    capital = C.START_CAPITAL + realized + float_pnl
    print(f"策略资金池 = 初始 {C.START_CAPITAL:,.0f} + 已实现盈亏 {realized:,.0f} + 策略持仓浮盈 {float_pnl:,.0f}")
    print(f"             = {capital:,.0f} 元（下次买入 --total 用此值，仓位上限 {capital * (1 - C.RESERVE_CASH_PCT):,.0f}）")
    if not FLOAT_PNL_STATUS["available"]:
        # FAIL-LOUD（T-20261115-004 P1）：不改数值，只让「capital 不含浮动盈亏」这件事可见。
        print("[FAIL-LOUD][float_pnl] 浮盈数据不可用 → capital 仅含 初始+已实现，不含浮动盈亏；"
              "原因: %s" % FLOAT_PNL_STATUS["reason"])
    out = {
        "account_id": C.ACCOUNT_ID,
        "start": C.START_CAPITAL,
        "realized": round(realized, 2),
        "float_pnl": round(float_pnl, 2),
        "float_pnl_status": FLOAT_PNL_STATUS["available"],
        "float_pnl_reason": FLOAT_PNL_STATUS["reason"],
        "capital": round(capital, 2),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    os.makedirs(os.path.dirname(CAP_FILE), exist_ok=True)
    with open(CAP_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("已写入:", CAP_FILE)


if __name__ == "__main__":
    main()
