# coding: utf-8
"""B2 共享换仓计划内核（纯函数：不读写文件、不碰 QMT API）。

回测 build_plan 与内置 _plan_signal 共用。实盘/回测历史口径差异（资金基数、
取价源、T=0、一次性补仓、孤儿持仓、空位记账、超配边界、可卖量、建仓日缺失）
由调用方用 cfg/io 显式表达，内核不抹平、不猜测。
"""


def _pl_add(store, item):
    if store is not None:
        store.append(item)


def _pl_fmt(tpl, arg):
    return (tpl % arg) if "%" in tpl else tpl


def plan_orders(date, ledger, hold_dates, params, io, cfg):
    """产出订单计划（先卖后买）。ledger={code:{vol,cost}}，hold_dates={code:YYYYMMDD}，
    params=top_n/hold_days/min_vol/capital/deploy_pct，io=取数钩子，cfg=口径开关。"""
    top_n = int(params["top_n"])
    hold_days = int(params["hold_days"])
    min_vol = int(params["min_vol"])
    capital = float(params["capital"])
    log = io.get("log")
    skips = [] if cfg.get("record_skips") else None
    orders = []
    sells = []
    seq = int(cfg.get("seq_base", 0) or 0)
    quiet = cfg.get("quiet_sells")
    guard_px = cfg.get("guard_nonpos_price")

    def _sid():
        return "P16_%s_%04d" % (date, seq + len(orders) + 1)

    def _say(msg):
        if log is not None:
            log(msg)

    def _cb(name, *args):
        fn = cfg.get(name)
        if fn is not None:
            fn(*args)

    # ---- 卖出：ST 强制 + 持有到期 ----
    sold = set()
    for code, ld in ledger.items():
        vol0 = int(ld.get("vol", 0) or 0)
        st_skip, st_why = io["st_guard"](code)
        if st_skip:
            s = io["sellable"](code)
            vol = vol0 if s is None else min(vol0, s)
            if vol <= 0:
                _pl_add(skips, {"code": code, "vol": vol0, "reason": cfg["st_locked_reason"]})
                _cb("st_locked_log", code, st_why)
                continue
            px = io["price_hold"](code) or ld.get("cost", 0)
            if guard_px and px <= 0:
                continue
            orders.append({"action": "SELL", "code": code, "vol": vol, "price": round(px, 3),
                           "reason": _pl_fmt(cfg["st_reason"], st_why),
                           "strategy_order_id": _sid()})
            sells.append({"code": code, "vol": vol, "cost": ld.get("cost", 0),
                          "price": round(px, 3)})
            sold.add(code)
            _cb("st_sell_log", code, vol)
            continue
        since = hold_dates.get(code)
        if not since:
            if cfg["missing_hold_date"] == "skip":
                _pl_add(skips, {"code": code, "vol": vol0, "reason": cfg["missing_reason"]})
                _cb("missing_log", code)
                continue
            held, cal_ok = hold_days, True
        else:
            held, cal_ok = io["hold_days"](since)
        if since and held < hold_days:
            _pl_add(skips, {"code": code, "vol": vol0,
                            "reason": "持有未满%d日(%s起,已%d日,日历%s)" % (
                                hold_days, since, held, "OK" if cal_ok else "缺失")})
            continue
        s = io["sellable"](code)
        vol = vol0 if s is None else min(vol0, s)
        if vol <= 0:
            _pl_add(skips, {"code": code, "vol": vol0, "reason": cfg["locked_reason"]})
            continue
        px = io["price_hold"](code) or ld.get("cost", 0)
        if guard_px and px <= 0:
            continue
        orders.append({"action": "SELL", "code": code, "vol": vol, "price": round(px, 3),
                       "reason": _pl_fmt(cfg["expiry_reason"], hold_days),
                       "strategy_order_id": _sid()})
        sells.append({"code": code, "vol": vol, "cost": ld.get("cost", 0),
                      "price": round(px, 3)})
        sold.add(code)

    # ---- 保留持仓与空位数 ----
    if cfg["kept_from"] == "hold_dates":
        kept = set(hold_dates.keys()) - sold
    else:
        # 与回测原式逐字一致（集合构造方式影响超配减仓下单序）
        kept = {c for c in ledger if c not in sold}
    n_slots = top_n - len(kept)
    if n_slots < 0:
        n_slots = 0

    # 门控由调用方给，返回 (buy_enabled, deploy_pct, n_slots)
    buy_enabled, deploy, n_slots = cfg["gate"](kept, n_slots)
    block = bool(buy_enabled)
    if cfg.get("slots_required") and n_slots <= 0:
        block = False
    if not block and cfg.get("gate_closed") == "stop":
        return {"orders": orders, "sells": sells, "buys": [], "skips": skips or [],
                "target_value": None, "kept": kept, "new_targets": [], "stopped": True}

    target_value = None
    new_targets = []
    new_buys = []
    topup_buys = []
    ow_sells = []
    lot_stage = cfg["lot_stage"]

    if block:
        if lot_stage == "inline":
            target_value = capital * deploy / float(top_n)

        # 第一步：预取最多 n_slots 只新晋票
        n_ok = 0
        n_try = 0
        for code, meta in io["candidates"](kept, sold):
            if cfg["slot_mode"] == "attempts":
                if n_try >= n_slots:
                    break
                n_try += 1
            elif n_ok >= n_slots:
                break
            px = io["fetch_price"](code)
            if not px or px <= 0:
                _pl_add(skips, {"code": code, "reason": "取价失败跳过"})
                _cb("price_fail_log", code)
                continue
            bad, why = io["vet_buy"](code, px)
            if bad:
                _pl_add(skips, {"code": code, "reason": why})
                continue
            if lot_stage == "inline":
                tv = int(target_value / px / min_vol) * min_vol
                if tv < min_vol:
                    _pl_add(skips, {"code": code, "reason": "资金不足一手(%s@%.2f)" % (code, px)})
                    _cb("small_log", code, px)
                    continue
                new_targets.append((code, px, meta))
                new_buys.append({"code": code, "vol": tv, "price": round(px, 3),
                                 "meta": meta, "kind": "new"})
            else:
                new_targets.append((code, px, meta))
            n_ok += 1

        if lot_stage != "inline":
            target_value = capital * deploy / float(top_n)
            for code, px, meta in new_targets:
                tv = int(target_value / px / min_vol) * min_vol
                if tv < min_vol:
                    _pl_add(skips, {"code": code, "reason": "资金不足一手(%s@%.2f)" % (code, px)})
                    _cb("small_log", code, px)
                    continue
                new_buys.append({"code": code, "vol": tv, "price": round(px, 3),
                                 "meta": meta, "kind": "new"})

        # 第二步：kept 超配减仓（仅下界修正）
        for code in kept:
            ld = ledger.get(code)
            if not ld:
                continue
            px = io["price_hold"](code) or ld.get("cost", 0)
            if not px or px <= 0:
                continue
            tv = int(target_value / px / min_vol) * min_vol
            held_vol = int(ld.get("vol", 0) or 0)
            diff = held_vol - tv
            if cfg["ow_boundary"] == "le":
                if diff <= 0:
                    continue
            elif diff < min_vol:
                continue
            s = io["sellable_ow"](code)
            v = diff if s is None else min(diff, s)
            if v < min_vol:
                if cfg.get("record_ow_skip"):
                    _pl_add(skips, {"code": code, "vol": held_vol,
                                    "reason": "超配但T+1锁定/不足一手"})
                continue
            ow_sells.append({"code": code, "vol": v, "cost": ld.get("cost", 0),
                             "price": round(px, 3)})

        # 第三步（仅实盘 G2）：一次性补仓到等权目标
        if cfg.get("topup"):
            n_top = 0
            amt = 0.0
            for code in sorted(kept):
                ld = ledger.get(code)
                if not ld:
                    continue
                px = io["topup_price"](code)
                if px <= 0:
                    _cb("topup_skip_price", code)
                    continue
                tv = int(target_value / px / min_vol) * min_vol
                cur = int(ld.get("vol", 0) or 0)
                diff = int((tv - cur) / min_vol) * min_vol
                if diff < min_vol:
                    _cb("topup_skip_done", code, cur, tv)
                    continue
                topup_buys.append({"code": code, "vol": diff, "price": round(px, 3),
                                   "meta": None, "kind": "topup"})
                n_top += 1
                amt += diff * px
            _cb("topup_log", date, n_top, target_value, amt, capital, deploy)

    # ---- 先卖后买：超配 SELL → 补仓 BUY → 新晋 BUY ----
    out_buys = []
    for s in ow_sells:
        orders.append({"action": "SELL", "code": s["code"], "vol": s["vol"],
                       "price": s["price"], "reason": _pl_fmt(cfg["ow_reason"], target_value),
                       "strategy_order_id": _sid()})
        sells.append({"code": s["code"], "vol": s["vol"], "cost": s["cost"],
                      "price": s["price"], "note": "等权减仓"})
    for i, b in enumerate(topup_buys + new_buys):
        if b["kind"] == "topup":
            reason = cfg["topup_reason"](b, target_value)
        else:
            reason = cfg["buy_reason"](b, i, target_value)
        orders.append({"action": "BUY", "code": b["code"], "vol": b["vol"],
                       "price": b["price"], "reason": reason,
                       "strategy_order_id": _sid()})
        if cfg.get("record_buys") and b["kind"] == "new":
            out_buys.append({"code": b["code"], "vol": b["vol"], "price": b["price"],
                             "held": 0, "target_vol": b["vol"], "total": b["meta"]})
    return {"orders": orders, "sells": sells, "buys": out_buys,
            "skips": skips if skips is not None else [],
            "target_value": target_value, "kept": kept, "new_targets": new_targets,
            "stopped": False}
