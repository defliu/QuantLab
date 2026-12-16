# coding: utf-8
"""G2 权益账本 FIFO 重算（T-20261115-002 第二批 / T-20261130-011，2026-12-03）。

【新账本口径】
- 账本源 = D:/QMT_POOL/g2_bridge/g2_trade_log.csv（2026-10-22 建立，执行壳落账，活口径）；
- 起点 = 100000.0（诚哥 2026-10-29 拍板「旧桥账归档、新账号 10 万重新起算」，第一批已重置预算基数）；
- 按【标的维度】维护 FIFO 成本层，按【成交时间 + 账本行序】排序（同秒多笔按行序）；
- 卖出按先进先出结转 realized，买入含费入成本、卖出扣费入净回笼（费率沿用 v13，同账号 67014907 同券商）；
- 浮盈统一写 float_pnl_status="unavailable"，float_pnl=None，不再输出估算浮盈（FAIL-LOUD 供调用方打印降级原因）。

【文件桥时代 legacy 隔离】
- 旧桥 fills 时代的 realized（g2_strategy_capital.json.bak note 里的 -6499）不在 g2_trade_log.csv 内，
  不得混入新账本 FIFO；以 legacy_entries=[{era, source, realized}] 单独传入，
  仅在 era_breakdown 统计，不进 realized / equity。

【硬边界】纯计算模块，无 QMT / xtquant / 下单依赖；只读输入，不改任何账本或资金池文件。

用法见 scripts/oneoff/g2_ledger_reconcile_20261203.py。
"""
from collections import defaultdict, deque

# 费率来源：p16_param_schema.py:126-129（v13 段，同账号 67014907 同券商费率）。
# G2 profile 不带费率字段，复用 v13 费率是本项目既有约定（reconcile/strategy_capital 同口径）。
DEFAULT_FEES = {
    "comm_rate": 0.0002,
    "comm_min": 5.0,
    "stamp_rate": 0.0005,
    "trans_rate": 0.00001,
}
FLOAT_STATUS_UNAVAILABLE = "unavailable"
DEFAULT_START_CAPITAL = 100000.0


def _buy_fee(amt, code, fees):
    """买入费用：佣金(单笔最低 comm_min) + 沪市过户费。"""
    return max(fees["comm_min"], amt * fees["comm_rate"]) + (
        amt * fees["trans_rate"] if str(code).startswith("6") else 0.0
    )


def _sell_fee(amt, code, fees):
    """卖出费用：佣金(单笔最低 comm_min) + 印花税 + 沪市过户费。"""
    return (max(fees["comm_min"], amt * fees["comm_rate"]) + amt * fees["stamp_rate"]
            + (amt * fees["trans_rate"] if str(code).startswith("6") else 0.0))


def _sort_key(r, idx):
    """成交时间优先；同秒按账本行序稳定结转（FIFO 同刻不歧义）。"""
    return (str(r.get("time", "")), idx)


def compute_fifo(rows, *, start_capital=DEFAULT_START_CAPITAL, fees=None,
                 fee_mode="net", legacy_entries=None):
    """按标的维度 FIFO 滚动已实现盈亏。

    参数：
      rows: 成交行序列，每行 dict 至少含 time/code/side/vol/price；可选 era/source。
      start_capital: 新账本起点（默认 100000）。
      fees: 费率 dict（默认 DEFAULT_FEES）。
      fee_mode: "net"（含费，默认）或 "gross"（毛额，仅对账参考，对齐第一批 -3104 量级）。
      legacy_entries: 文件桥时代遗留条目 [{era, source, realized, note}]，仅统计不并账。

    返回 dict：
      realized / equity / positions / float_pnl_status / float_pnl /
      realized_gross / era_breakdown / legacy_breakdown / buys / sells /
      zero_price_sells / fee_mode / start_capital
    """
    fees = dict(fees or DEFAULT_FEES)
    legacy_entries = list(legacy_entries or [])
    if fee_mode not in ("net", "gross"):
        raise ValueError("fee_mode must be 'net' or 'gross'")

    # code -> deque([vol, cost_per_share_net, cost_per_share_gross])
    q = defaultdict(deque)
    realized = 0.0
    realized_gross = 0.0
    era_realized = defaultdict(float)
    buys = sells = zero_price_sells = 0
    indexed = list(enumerate(rows))

    for idx, r in sorted(indexed, key=lambda ir: _sort_key(ir[1], ir[0])):
        code = str(r.get("code", "") or "").strip()
        side = str(r.get("side", "") or "").upper()
        if not code or side not in ("BUY", "SELL"):
            continue
        try:
            vol = int(float(r["vol"]))
            price = float(r["price"])
        except (KeyError, TypeError, ValueError):
            continue
        if vol <= 0:
            continue
        era = str(r.get("era", "new_ledger") or "new_ledger")

        if side == "BUY":
            amt = price * vol
            fee = _buy_fee(amt, code, fees)
            cps_net = (amt + fee) / vol
            cps_gross = price
            q[code].append([vol, cps_net, cps_gross])
            buys += 1
            continue

        # SELL：零价成交价未回填 → 消耗 FIFO 层但不计盈亏（对齐 V13 calc_realized 口径）
        sells += 1
        if price <= 0:
            zero_price_sells += 1
        rem = vol
        while rem > 0 and q[code]:
            v, cps_net, cps_gross = q[code][0]
            take = min(v, rem)
            if price > 0:
                sell_amt = price * take
                net_pl = (sell_amt - _sell_fee(sell_amt, code, fees)) - cps_net * take
                gross_pl = (price - cps_gross) * take
                realized += net_pl
                realized_gross += gross_pl
                era_realized[era] += net_pl
            rem -= take
            q[code][0][0] = v - take
            if q[code][0][0] <= 0:
                q[code].popleft()

    positions = {}
    for code, lots in q.items():
        vol = sum(int(x[0]) for x in lots)
        if vol <= 0:
            continue
        cost_net = sum(x[0] * x[1] for x in lots)
        cost_gross = sum(x[0] * x[2] for x in lots)
        positions[code] = {
            "vol": vol,
            "cost_net": round(cost_net, 6),
            "cost_gross": round(cost_gross, 6),
            "lots": len(lots),
        }

    legacy_breakdown = {}
    for e in legacy_entries:
        key = "%s|%s" % (e.get("era", "legacy"), e.get("source", "unknown"))
        legacy_breakdown[key] = legacy_breakdown.get(key, 0.0) + float(e.get("realized", 0.0))

    return {
        "realized": round(realized, 6),
        "realized_gross": round(realized_gross, 6),
        "equity": round(start_capital + realized, 6),
        "equity_gross": round(start_capital + realized_gross, 6),
        "positions": positions,
        "float_pnl_status": FLOAT_STATUS_UNAVAILABLE,
        "float_pnl": None,
        "era_breakdown": {k: round(v, 6) for k, v in era_realized.items()},
        "legacy_breakdown": {k: round(v, 6) for k, v in legacy_breakdown.items()},
        "buys": buys,
        "sells": sells,
        "zero_price_sells": zero_price_sells,
        "fee_mode": fee_mode,
        "start_capital": start_capital,
    }


def estimate_float_for_report_only(positions, price_map, fees=None):
    """【仅对账展示】用外部收盘价估算剩余持仓浮盈。

    ⚠️ 不进 equity、不写账本、不参与任何买入预算；只为回答
    「新口径下被标记为 unavailable 的浮盈金额量级是多少」。
    真实 QMT 通道已停用（account_metrics 20261202 connect rc=-1），此估算不可作真相源。
    """
    fees = dict(fees or DEFAULT_FEES)
    total = 0.0
    detail = {}
    for code, pos in positions.items():
        px = price_map.get(code) or price_map.get(code.split(".")[0])
        if px is None:
            detail[code] = {"price": None, "float": None}
            continue
        px = float(px)
        amt = px * pos["vol"]
        # 卖出方向估算费用（毛额减估算卖出费），与 net realized 口径一致
        est = (amt - _sell_fee(amt, code, fees)) - pos["cost_net"]
        total += est
        detail[code] = {"price": px, "vol": pos["vol"], "float": round(est, 6)}
    return {"float_pnl_est": round(total, 6), "detail": detail,
            "status": FLOAT_STATUS_UNAVAILABLE}
