# -*- coding: utf-8 -*-
"""P24 尾盘买入 → 次日卖出 执行规则（纯函数，零 IO）。

所有判据参数由调用方从 config/falsification_criteria.yaml 读入后显式传入；
本模块不读文件、不依赖 pandas/yaml，只做单笔事件的成交价与三段收益判定。
价格入参一律为「后复权连续价」（raw * 当日 adj_factor），见 specs/成交与卖出口径_20261108.md。
"""
_EPS = 1e-6  # 浮点比较容差，非判据阈值


def to_hfq(price, adj_factor):
    if price is None or adj_factor is None:
        return None
    return float(price) * float(adj_factor)


def tail_vwap_proxy(amount_thousand_cny, vol_hands, adj_factor):
    """T 日尾盘 VWAP 代理：amount(千元)*10/vol(手) 元/股，再乘当日 adj_factor。"""
    if amount_thousand_cny is None or vol_hands is None:
        return None
    if float(amount_thousand_cny) <= 0 or float(vol_hands) <= 0:
        return None
    return to_hfq(float(amount_thousand_cny) * 10.0 / float(vol_hands), adj_factor)


def _eq(a, b):
    return a is not None and b is not None and abs(float(a) - float(b)) <= _EPS


def is_t_day_buyable(t_suspended, t_open, t_high, t_low, t_close,
                     t_up_limit, limit_up_ratio):
    """T 日尾盘能否买进。返回 (bool, reason)。"""
    if t_suspended:
        return False, "T_SUSPENDED"
    if _eq(t_open, t_up_limit) and _eq(t_high, t_up_limit) and _eq(t_low, t_up_limit):
        return False, "T_ONE_WORD_LIMIT_UP"
    if t_up_limit is not None and t_close is not None and \
            float(t_close) >= float(t_up_limit) * float(limit_up_ratio):
        return False, "T_CLOSE_AT_LIMIT_UP"
    return True, ""


def is_t1_sellable(t1_present, t1_open, t1_high, t1_low, t1_down_limit):
    """T+1 能否卖掉。返回 (bool, reason)。涨停开盘不剔除。"""
    if not t1_present:
        return False, "T1_SUSPENDED"
    if _eq(t1_open, t1_down_limit) and _eq(t1_high, t1_down_limit) \
            and _eq(t1_low, t1_down_limit):
        return False, "T1_ONE_WORD_LIMIT_DOWN"
    return True, ""


def low_open_tier(gap_pct, tiers):
    """低开分档：仅作事后归因标签，不改变处置。"""
    bounds = sorted([float(t) for t in tiers if float(t) < 0], reverse=True)
    if not bounds or gap_pct >= bounds[0]:
        return "NORMAL"
    for i in range(len(bounds) - 1):
        if bounds[i] > gap_pct >= bounds[i + 1]:
            return "TIER_%g_%g" % (bounds[i], bounds[i + 1])
    return "TIER_LT_%g" % bounds[-1]


def resolve_exit(entry_px, t1_open, t1_high, t1_close, *,
                 take_profit_pct, low_open_tiers_pct, t1_down_limit=None,
                 sellable=True, sellable_reason=""):
    """按固定顺序判定成交价，返回 exit_px / exit_reason / 三段收益。

    顺序：不可卖 → 开盘已达止盈 → 盘中触及止盈 → 低开认亏 → 收盘平仓。
    """
    if entry_px is None or float(entry_px) <= 0:
        raise ValueError("entry_px must be positive")

    gap = (float(t1_open) / float(entry_px) - 1.0) if t1_open is not None else None
    tier = low_open_tier(gap * 100.0, low_open_tiers_pct) if gap is not None else "N/A"
    tp_px = float(entry_px) * (1.0 + float(take_profit_pct))

    if not sellable:
        if sellable_reason == "T1_SUSPENDED":
            return dict(exit_px=None, exit_reason="T1_SUSPENDED",
                        low_open_tier=tier, gap_ret=gap,
                        intraday_ret=None, total_ret=None)
        exit_px = float(t1_down_limit) if t1_down_limit is not None else float(t1_close)
        reason = "UNSELLABLE_LIMIT_DOWN"
    elif t1_open is not None and float(t1_open) >= tp_px:
        exit_px, reason = float(t1_open), "TAKE_PROFIT_OPEN"
    elif t1_high is not None and float(t1_high) >= tp_px:
        exit_px, reason = tp_px, "TAKE_PROFIT"
    elif gap is not None and gap < 0:
        exit_px, reason = float(t1_open), "STOP_LOSS_GAP"
    else:
        exit_px, reason = float(t1_close), "CLOSE_DEADLINE"

    return dict(
        exit_px=exit_px,
        exit_reason=reason,
        low_open_tier=tier,
        gap_ret=gap,
        intraday_ret=exit_px / float(t1_open) - 1.0,
        total_ret=exit_px / float(entry_px) - 1.0,
    )


def evaluate_event(entry_px, entry_variant, t_day, t1_day, *,
                   take_profit_pct, low_open_tiers_pct, limit_up_ratio):
    """组合单笔事件，返回可直接进事件表的 dict。

    t_day / t1_day 为 hfq 字段 dict：open/high/low/close/up_limit/down_limit，
    另 t_day['suspended']、t1_day['present']。t1_day 可为 None（次日停牌）。
    """
    buyable, b_reason = is_t_day_buyable(
        t_day.get("suspended", False), t_day.get("open"), t_day.get("high"),
        t_day.get("low"), t_day.get("close"), t_day.get("up_limit"), limit_up_ratio)

    t1_present = bool(t1_day) and bool(t1_day.get("present", True))
    sellable, s_reason = is_t1_sellable(
        t1_present,
        t1_day.get("open") if t1_day else None,
        t1_day.get("high") if t1_day else None,
        t1_day.get("low") if t1_day else None,
        t1_day.get("down_limit") if t1_day else None,
    )

    ex = resolve_exit(
        entry_px,
        t1_day.get("open") if t1_day else None,
        t1_day.get("high") if t1_day else None,
        t1_day.get("close") if t1_day else None,
        take_profit_pct=take_profit_pct,
        low_open_tiers_pct=low_open_tiers_pct,
        t1_down_limit=t1_day.get("down_limit") if t1_day else None,
        sellable=sellable, sellable_reason=s_reason,
    )

    c2c = None
    if t1_day and t1_day.get("close") is not None and t_day.get("close") is not None:
        c2c = float(t1_day["close"]) / float(t_day["close"]) - 1.0

    return dict(
        buyable=buyable, buyable_reason=b_reason,
        sellable=sellable, sellable_reason=s_reason,
        entry_px=entry_px, entry_variant=entry_variant,
        low_open_tier=ex["low_open_tier"],
        exit_px=ex["exit_px"], exit_reason=ex["exit_reason"],
        gap_ret=ex["gap_ret"], intraday_ret=ex["intraday_ret"],
        total_ret=ex["total_ret"], c2c=c2c,
    )
