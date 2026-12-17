# coding=gbk
r"""STRATEGY_P16_G2_EXEC —— 外部模型信号的 QMT 内执行壳（2026-10-29 立）。

定位：**本文件不做任何选股/评分**。组合由外部（Python 3.11 + D:/astock + LightGBM）
算好后经回环 HTTP 送来，这里只负责「校验 → 过闸 → 下单 → 打日志」。

为什么这样拆（实测依据，见 specs/外部信号→QMT执行通道方案_20261029.md）：
  * 内置侧拿不到干净特征源（get_finance 无属性 / get_financial_data 全 nan /
    FloatVolume 18/20 失真 / turnover 接口空）=> 信号内产不可用；
  * 内置 open() 一律 Foribdden FileIO => 文件桥不可用；回环网络全开 => 走 HTTP。

安全口径（每一条都不可省）：
  1. DRY_RUN 默认 True：只在日志里写明「本应下什么单」，不产生任何委托；
  2. 时段闸：仅 09:30–11:30 / 13:00–14:57 允许下单（收盘后一律拒绝）；
  3. 校验不过整单放弃：schema/日期/账号/过期/字段/重复腿/空订单，见 g2_signal_client；
  4. 幂等：remark = signal_id + "-" + 腿序号；当日委托 remark 已含 signal_id 即视为执行过，
     进程重启也不会重复下单（账户委托是真相源，不依赖内存）；
  5. 只执行计划里出现的代码：**绝不**清理「不在计划里的持仓」（那是别的策略的票）；
  6. 卖腿按账户可卖量夹取；买腿总额不得超过 CAPITAL_BASE（防计划损坏导致超量买入）；
  7. 任何异常只打印，不抛出——绝不能把异常冒到 QMT 引擎里去；
  8. 止损腿（2026-11-04，T-20261103-002）：只评估信封下发的 stop_watch（外部按各自账本
     算好的成本/持有天数），盘中触线 -7% 卖出；同账号多策略，壳内**零归属推断**。
  9. 止盈/追盈腿（2026-11-17，T-20261103-002 遗留缺口）：复用同一份 stop_watch 的 cost，
     盘中 +15% 固定止盈、峰值≥成本×(1+8%) 后回撤 8% 追盈；与止损腿同批评估，先止损后止盈。
     追盈峰值只在进程内维护（重启从当日高点重锚，固定止盈不受影响）。

部署：`python build_p16_g2_exec.py` → `build/strategy_p16_g2_exec.py`（GBK）→
`qmt_autodeploy.py --product ... --model STRATEGY_P16_G2_EXEC --qmt-dir D:\QMT交易端模拟`。
**新模型名需先在客户端手工注册一次**（任意内容的同名策略即可）。
"""
BUILD_TAG = "20261214-105401"

import hashlib
import time

SCHEMA = "p16.signal.v1"

# ---- 配置（改这里，别改下面的逻辑）----
SIGNAL_URL = "http://127.0.0.1:58610/signal/g2"
REPORT_URL = SIGNAL_URL.replace("/signal", "/report")   # 成交回写账本（hub 落 CSV）
ACCOUNT_ID = "67014907"
CAPITAL_BASE = 100000.0          # 与 config/capital_allocation.yaml 的 g2_bridge 一致
DRY_RUN = False                 # builder --live 覆盖
# ★ 执行窗口：必须与回测口径一致。G2 的回测成交价取「开盘价」，实盘既有确认口径是
#   09:50 触发（原换仓时点）、09:58 未成则当日放弃——见 build/strategy_p16_g2_selfcontained.py
#   的 SIGNAL_HM / SIGNAL_DEADLINE_HM。执行壳照抄这个窗口，**不允许**在盘中任意时刻执行：
#   10:30 拿到的信号若照单执行，成交价就与回测口径脱钩了。
EXEC_HM_START = 950
EXEC_HM_END = 958
POLL_MIN_SEC = 5.0               # handlebar 内最小轮询间隔
HTTP_TIMEOUT = 2.0               # 拉信号超时（绝不允许拖住 handlebar）
MAX_SIGNAL_AGE_SEC = 600         # 信号超过 10 分钟即视为过期
PRICE_TOLERANCE = 1.02           # 买腿总额允许上浮 2%（价格漂移）

# ---- 止损腿（2026-11-04 立，T-20261103-002：恢复回测/桥既定的 -7% 止损）----
# 口径出处：回测 scan_rotate「买入日起第 2 个交易日起判、破 cost×(1-7%) 卖」+ 桥自包含版
# _check_risk 的盘中 tick 触发（get_full_tick lastPrice、T+1 卫生、ret==0 才记防重）。
# 归属/成本/天数**全部由外部算好**随信封下发（外部各臂账本 → 计划 stop_watch → hub 透传），
# 本壳只做「取行情 → 比线 → 卖」，绝不扫账户全量持仓（那是别人的票）。
STOP_LOSS_PCT = 0.07          # 与 P16 系回测/桥同口径（AGENTS：P16 例外 -7%，严于全局 8%）

# ---- 止盈/追盈腿（2026-11-17：补 T-20261103-002 只补止损、止盈仍悬空的缺口）----
# 口径出处（逐行照抄，不改阈值）：strategy_p16_v13_risk_src.py:1030-1041 与
# build/strategy_p16_g2_selfcontained.py:3172-3183 ——
#   固定止盈 +15%；追盈回撤 8%；激活阈值 8%（T-20260907-002：峰值≥成本×1.08 才追踪，
#   线=max(成本, 峰值×0.92)，防「追盈=追跌」）。
# 与止损腿共用信封 stop_watch（code/vol/cost/buy_date/armed），壳内零归属推断。
TAKE_PROFIT_PCT = 0.15
TRAILING_PCT = 0.08
TRAIL_ACTIVATE_PCT = 0.08
TP_MAX_RETRY = 2              # 止盈/追盈腿当日重报上限（不含首次），与 STOP_MAX_RETRY 同口径

# passorder 常量（与 G2 自包含版一致：prType=5 最新价，第8参 remark，第9参 2，第11参 C）
OP_BUY = 23
OP_SELL = 24
ORDER_TYPE_VOL = 1101
PRTYPE_LATEST = 5       # 最新价（实测模拟端＝按当时价挂限价，价格一走就挂着不成交）
PRTYPE_LIMIT = 11       # 指定价（用 price 做限价；执行壳改用这个 + 让价）
PRICE_SLIP_BPS = 30     # 让价 0.30%：BUY 加价 / SELL 降价，保证能穿价成交
ORDER_VERIFY_SEC = 12   # 下单后首次回查账户委托（查不到=>大概率仍在模拟模式）
# ★ 2026-11-06（柜台 200003 超时事故）：passorder 返回 0 只代表**函数调用成功**，
#   不代表柜台受理。当天 5 笔委托（G2 止损 1 + V13 清仓 4）全在**下单后正好 120 秒**
#   收到柜台 `ErrorID 200003 超时` + `doExceptionStop 3->10`，委托从未进客户端委托列表、
#   全天零成交；旧实现只查 12 秒「可见就收工」，恰好落在超时窗口之前，零告警。
#   现改为**非阻塞回执队列**：下单即登记，逐 tick 复核到 ORDER_CONFIRM_SEC；
#   从未可见 / 确认后又消失且无成交 => ORDER-LOST（报告侧列为 P0）。
ORDER_CONFIRM_SEC = 150   # 回执复核窗口（覆盖柜台 120 秒超时 + 30 秒余量）
ORDER_WATCH_MAX = 200     # 回执队列上限（防脏数据无限堆积）
# ★ 2026-11-14（T-20261113-003）：ORDER-LOST 只留痕不处置，仓位会裸奔。
#   11-06 603986 止损单 200003 超时后无成交、策略层无重试无告警，100 股持过周末，
#   11-09 以 238.83 再卖（比 11-06 触发价多亏 0.82%）。止损腿丢失时当日有限次重报：
#   仅在账户仍持有该票时重报，上限 STOP_MAX_RETRY 次，超限保留 stop_sold 防刷单并留痕。
STOP_MAX_RETRY = 2        # 止损腿当日重报上限（不含首次）
# 持仓自报间隔（秒）。2026-11-02：xtquant 在 2.1.33 已死，外部拿不到持仓，
# 本壳的 POS 行是唯一可信持仓源 -> 默认 30 分钟打一次 + 持仓变化立即打。
POS_DUMP_SEC = 1800
POS_QUERY_SEC = 30      # 持仓查询节流（handlebar 每 5s 一轮，别每轮都打 QMT 接口）
PENDING_REPORTS_MAX = 200   # /report 失败重试队列容量上限（防脏数据无限堆积；超出丢最老）

_g = {
    "last_poll": 0.0,
    "last_sid": None,
    "last_reject": "",
    "last_reject_ts": 0.0,
    "placed_sids": set(),
    "fills_seen": set(),
    "fill_no_remark_warned": False,
    "fill_tradeid_warned": False,
    "legs_side": {},
    "n_legs": 0,
    "pos_ts": 0.0,        # 上次持仓自报时刻
    "pos_sig": None,      # 上次持仓指纹（变化即自报）
    "stop_sold": set(),   # 当日已触发止损的 code（ret==0 才记，失败下轮重试——桥 _g_risk_sold 口径）
    "stop_sold_day": "",  # stop_sold 所属交易日（跨日清零，客户端连跑多日不清进程）
    "stop_retry": {},     # code -> 当日止损重报次数（ORDER-LOST 后重新触发，上限 STOP_MAX_RETRY）
    "last_stop_info": "", # 上次止损评估备注（变化才打日志）
    "tp_sold": set(),     # 当日已触发止盈/追盈的 code（ret==0 才记，失败下轮重试）
    "tp_sold_day": "",    # tp_sold 所属交易日（跨日清零，与 stop_sold_day 同口径）
    "tp_retry": {},       # code -> 当日止盈重报次数（ORDER-LOST 后重新触发，上限 TP_MAX_RETRY）
    "tp_peak": {},        # code -> 进程内峰值（追盈用，只升不降；重启从当日高点重锚）
    "tp_peak_meta": {},   # code -> buy_date（换仓重建/重新买入时峰值归零，防隔代峰值误触发）
    "last_tp_info": "",   # 上次止盈评估备注（变化才打日志）
    "unattr_seen": set(),   # sid 未就位期间已留痕待归属的成交 key（sid 就位即清空，重回重扫）
    "pending_reports": [],  # /report 失败的成交重试队列（handlebar 每轮先重试；hub 去重键防双写）
    "order_watch": [],      # 委托回执复核队列（下单即登记，覆盖柜台 120 秒超时窗）
    "order_watch_day": "",  # 回执队列所属交易日（跨日清零，防昨日委托在今早误报 LOST）
}


# ============================================================
# 基础工具
# ============================================================
def _log(msg):
    print("[P16SIG][EXEC] " + str(msg))


def _qmt_now(C):
    """取 QMT 行情时间。返回 (date_str, hhmm_int, epoch_ts)。

    绝不用 datetime.now()：设备 CMOS 可能错乱（AGENTS 实盘执行红线）。取不到时降级为
    本机时间并打标，宁可少交易也不误交易。
    """
    t = None
    try:
        t = C.get_current_time()
    except Exception:
        t = None
    if t is None:
        try:
            t = time.localtime()
            src = "LOCAL"
        except Exception:
            return "", -1, int(time.time())
    else:
        src = "QMT"
    if hasattr(t, "tm_year"):                   # time.struct_time（QMT 实测就返回这个）
        d = "%04d%02d%02d" % (t.tm_year, t.tm_mon, t.tm_mday)
        hm = t.tm_hour * 100 + t.tm_min
        try:
            ts = int(time.mktime(t))
        except Exception:
            ts = int(time.time())
        return d, hm, ts
    if hasattr(t, "year"):                      # datetime / date
        d = "%04d%02d%02d" % (t.year, t.month, t.day)
        hm = t.hour * 100 + t.minute
        try:
            ts = int(t.timestamp())
        except Exception:
            ts = int(time.time())
        return d, hm, ts
    # ★ 2026-10-29 修：C.get_current_time() 不保证是 'YYYYMMDDHHMMSS' 纯数字串
    #   （实测拿到过含 'product_' 的对象 repr，直接 int(s[8:12]) 抛 ValueError，
    #   结果 handlebar 每轮都异常、永远不下单）。只接受「前 12 位全是数字」的串，
    #   其余一律退回本机时间并把原始值打一次，便于事后定位。
    s = str(t)
    if len(s) >= 12 and s[:12].isdigit():
        return s[:8], int(s[8:12]), int(time.time())
    if s.isdigit() and len(s) >= 14:            # 可能是秒级时间戳
        try:
            lt = time.localtime(int(s[:10]))
            return time.strftime("%Y%m%d", lt), lt.tm_hour * 100 + lt.tm_min, int(time.time())
        except Exception:
            pass
    if not _g.get("bad_time_logged"):
        _g["bad_time_logged"] = True
        _log("WARN C.get_current_time() 返回不可解析值 %r，退回本机时间" % (s[:80],))
    lt = time.localtime()
    return time.strftime("%Y%m%d", lt), lt.tm_hour * 100 + lt.tm_min, int(time.time())


def in_session(hhmm):
    """连续竞价时段：09:30–11:30 / 13:00–14:57。收盘后一律不下单。"""
    if hhmm < 0:
        return False
    return (930 <= hhmm <= 1130) or (1300 <= hhmm <= 1457)


def in_exec_window(hhmm):
    """执行窗口 09:50–09:58（与回测口径对齐，见 EXEC_HM_START 注释）。"""
    if hhmm < 0:
        return False
    return EXEC_HM_START <= hhmm <= EXEC_HM_END


def _extract_positions(objs):
    """把 QMT position 对象列表转成 {code: {'vol','can_use','cost'}}，字段名多版本兜底。"""
    out = {}
    for o in objs or []:
        try:
            code = _obj_code(o)
            if not code:
                continue
            vol = _obj_int(o, ("m_nVolume", "m_nVol", "m_nCurrentVolume"))
            can = _obj_int(o, ("m_nCanUseVolume", "m_nCanUseVol", "m_nAvailableVolume"))
            if can <= 0:
                can = vol
            # 2026-11-02：成本价一并取出，供持仓自报（外部拿不到时靠这个还原建仓价）
            cost = _obj_float(o, ("m_dOpenPrice", "m_dAvgPrice", "m_dCostPrice",
                                  "m_dPositionCost"))
            out[code] = {"vol": vol, "can_use": can, "cost": cost}
        except Exception:
            continue
    return out


def _obj_code(o):
    try:
        ins = getattr(o, "m_strInstrumentID", "") or getattr(o, "m_strCode", "")
        ex = getattr(o, "m_strExchangeID", "") or getattr(o, "m_strExchange", "")
        if ins and ex:
            return "%s.%s" % (ins, ex.upper())
        return str(ins or "")
    except Exception:
        return ""


def _obj_int(o, names):
    for n in names:
        try:
            v = getattr(o, n, None)
            if v is not None:
                return int(v)
        except Exception:
            continue
    return 0


def _obj_float(o, names):
    for n in names:
        try:
            v = getattr(o, n, None)
            if v is not None:
                return float(v)
        except Exception:
            continue
    return 0.0


def _extract_remarks(objs):
    out = []
    for o in objs or []:
        for n in ("m_strRemark", "m_strOrderRef", "m_strRemarkEx"):
            try:
                v = getattr(o, n, None)
                if v:
                    out.append(str(v))
                    break
            except Exception:
                continue
    return out


def _verify_order_visible(C, leg, timeout=12):
    """下单后回查账户委托列表里有没有我们这条 remark。

    为什么需要：客户端「运行模式=模拟」时 passorder 只在内部记账、**不进柜台委托列表**
    （2026-10-29 实测 10:46 那笔即如此，且日志层完全看不出来）。这里用「委托能不能查到」
    做第二证据，查不到就打一条显式 WARN，避免"以为下了单、实际只在模拟里转"。
    """
    t0 = time.time()
    # ★ 2026-11-02：委托 remark 里实际落的是 userOrderId（短 uid），完整 remark
    #   只在第 8 参 strategyName（实测不落）。两种形态都接受，否则会误报
    #   「委托未出现在账户委托列表 → 疑模拟模式」——11-02 主号那笔即因此误判。
    _full = leg.get("remark") or ""
    _uid = leg.get("uid") or ""
    while time.time() - t0 < timeout:
        remarks = _extract_remarks(_tdd(C, "order"))
        for r in remarks:
            if _full and _full in r:
                return True
            if _uid and _uid in r:
                return True
        time.sleep(2)
    return False


def _watch_register(leg, kind="PLAN"):
    """下单成功后登记到回执复核队列（按 uid 去重）。

    kind: PLAN=换仓腿 / STOP=止损腿 / TP=止盈追盈腿。仅记录，不阻塞 handlebar。
    """
    uid = leg.get("uid") or ""
    if not uid:
        return
    for w in _g.get("order_watch") or []:
        if w.get("uid") == uid:
            return
    _g.setdefault("order_watch", []).append({
        "uid": uid, "remark": leg.get("remark") or "", "kind": kind,
        "action": leg.get("action"), "code": leg.get("code"),
        "vol": leg.get("vol"), "price": leg.get("price"),
        "ts": time.time(), "seen": False, "warned": False,
    })
    if len(_g["order_watch"]) > ORDER_WATCH_MAX:
        _g["order_watch"] = _g["order_watch"][-ORDER_WATCH_MAX:]


def _reset_watch_if_new_day(today):
    """跨日清零回执队列（昨日未复核完的委托不能在今早误报 ORDER-LOST）。"""
    if _g.get("order_watch_day") != today:
        _g["order_watch_day"] = today
        _g["order_watch"] = []


def _position_vol(C, code):
    """账户该票持仓股数。0=已无持仓（视为已处置）；-1=查询异常（保守不重报）。"""
    try:
        for p in _tdd(C, "position") or []:
            if _obj_code(p) == code:
                return int(_obj_int(p, ("m_nVolume", "m_nCanUseVolume")))
    except Exception:
        return -1
    return 0


def _rearm_stop(C, w):
    """止损腿回执丢失后的处置：仍持仓则解除 stop_sold，让下 tick 重新触发。

    防重复卖出三道闸：
      1) 账户已无该票持仓 => 视为已成交/已处置，不重报；
      2) 持仓查询异常 => 保守不重报（fail-safe，宁可少卖不重复卖）；
      3) 当日重报次数 > STOP_MAX_RETRY => 保留 stop_sold 并留痕，交人工核对。
    """
    code = w.get("code")
    vol = _position_vol(C, code)
    if vol == 0:
        _log("STOP-REARM-SKIP %s 账户已无持仓（视为已成交/已处置）uid=%s" % (code, w.get("uid")))
        return
    if vol < 0:
        _log("STOP-REARM-SKIP %s 持仓查询异常，保守不重报 uid=%s" % (code, w.get("uid")))
        return
    cnt = int((_g.get("stop_retry") or {}).get(code, 0)) + 1
    _g.setdefault("stop_retry", {})[code] = cnt
    if cnt > STOP_MAX_RETRY:
        _g.setdefault("stop_sold", set()).add(code)
        _log("STOP-GIVEUP %s uid=%s 当日重报 %d 次仍未成交（%d@%.2f），保留 stop_sold 防刷单，需人工核对"
             % (code, w.get("uid"), STOP_MAX_RETRY, int(w.get("vol") or 0), float(w.get("price") or 0)))
        return
    _g.setdefault("stop_sold", set()).discard(code)
    _log("STOP-REARM %s uid=%s 止损单未成交（seen=%s），当日第 %d/%d 次重新触发（下 tick 重报，uid 换后缀）"
         % (code, w.get("uid"), "True" if w.get("seen") else "False", cnt, STOP_MAX_RETRY))


def _rearm_tp(C, w):
    """止盈/追盈腿回执丢失后的处置（与 _rearm_stop 同构、独立计数）。

    防重复卖出三道闸同止损：账户无持仓不重报 / 持仓查询异常保守不重报 /
    当日重报超 TP_MAX_RETRY 保留 tp_sold 并留痕交人工。
    """
    code = w.get("code")
    vol = _position_vol(C, code)
    if vol == 0:
        _log("TP-REARM-SKIP %s 账户已无持仓（视为已成交/已处置）uid=%s" % (code, w.get("uid")))
        return
    if vol < 0:
        _log("TP-REARM-SKIP %s 持仓查询异常，保守不重报 uid=%s" % (code, w.get("uid")))
        return
    cnt = int((_g.get("tp_retry") or {}).get(code, 0)) + 1
    _g.setdefault("tp_retry", {})[code] = cnt
    if cnt > TP_MAX_RETRY:
        _g.setdefault("tp_sold", set()).add(code)
        _log("TP-GIVEUP %s uid=%s 当日重报 %d 次仍未成交（%d@%.2f），保留 tp_sold 防刷单，需人工核对"
             % (code, w.get("uid"), TP_MAX_RETRY, int(w.get("vol") or 0), float(w.get("price") or 0)))
        return
    _g.setdefault("tp_sold", set()).discard(code)
    _log("TP-REARM %s uid=%s 止盈单未成交（seen=%s），当日第 %d/%d 次重新触发（下 tick 重报，uid 换后缀）"
         % (code, w.get("uid"), "True" if w.get("seen") else "False", cnt, TP_MAX_RETRY))


def _check_order_watch(C):
    """委托回执复核（2026-11-06 立，柜台 200003 超时事故）。

    **为什么不能只看 passorder 返回值**：`passorder` 返回 0 只代表函数调用成功。
    2026-11-06 实测 5 笔委托（G2 止损 603986 + V13 清仓 4 只）全在下单后**正好 120 秒**
    收到柜台 `ErrorID 200003 超时` 并 `doExceptionStop 3->10` —— 委托从未进入客户端
    委托列表、全天零成交；而旧实现只在 12 秒内查一次「委托可见」，恰好落在超时窗口
    之前 → 校验通过、无任何告警，报告也把"函数调用"当成了"已下单"。

    本函数每 tick 调用（放在时段闸**之前**，收盘前最后一笔的 120 秒窗口也能覆盖）：
      · 任一轮在账户委托里看到 uid/remark => 打一次 `ORDER-CONFIRM`；
      · 成交里已有同 uid => 静默出队（`FILL` 由 _log_new_fills 负责）；
      · 到 ORDER_CONFIRM_SEC：从未可见 => `ORDER-LOST`（柜台未受理）；
        确认过但已消失且无成交 => `ORDER-LOST ... seen=True`（被撤/废单）。
    """
    ws = _g.get("order_watch") or []
    if not ws:
        return
    now = time.time()
    try:
        remarks = _extract_remarks(_tdd(C, "order"))
        deals = _extract_deals(_tdd(C, "deal"))
    except Exception as e:
        _log("ORDER-WATCH-ERR %s: %s" % (type(e).__name__, e))
        return
    deal_text = "|".join([str(d[3] or "") for d in deals])
    keep = []
    for w in ws:
        uid = w.get("uid") or ""
        full = w.get("remark") or ""
        age = now - float(w.get("ts") or now)

        def _hit(seq):
            for r in seq:
                if uid and uid in r:
                    return True
                if full and full in r:
                    return True
            return False

        if uid and uid in deal_text:
            continue    # 已有成交，出队（FILL 由 _log_new_fills 统一记账）
        visible = _hit(remarks)
        if visible and not w.get("seen"):
            w["seen"] = True
            _log("ORDER-CONFIRM %s %s %d@%.2f uid=%s age=%.0fs（委托已进账户委托列表）"
                 % (w.get("action"), w.get("code"), int(w.get("vol") or 0),
                    float(w.get("price") or 0), uid, age))
        if (not w.get("seen")) and age >= ORDER_VERIFY_SEC and not w.get("warned"):
            # 12 秒仍未见：先快速留痕（模拟模式/柜台未收的第一信号），继续观察到 CONFIRM_SEC
            w["warned"] = True
            _log("ORDER-UNSEEN %s %s uid=%s age=%.0fs（下单后未见委托：疑似模拟模式或柜台未接收，继续观察至 %.0fs）"
                 % (w.get("action"), w.get("code"), uid, age, float(ORDER_CONFIRM_SEC)))
        if age >= ORDER_CONFIRM_SEC:
            if not w.get("seen") or not visible:
                _log("ORDER-LOST %s %s %d@%.2f uid=%s age=%.0fs seen=%s（柜台未受理/委托已消失，无成交）"
                     % (w.get("action"), w.get("code"), int(w.get("vol") or 0),
                        float(w.get("price") or 0), uid, age,
                        "True" if w.get("seen") else "False"))
                if w.get("kind") == "STOP" and str(w.get("action") or "").upper() == "SELL":
                    _rearm_stop(C, w)
                elif w.get("kind") == "TP" and str(w.get("action") or "").upper() == "SELL":
                    _rearm_tp(C, w)
                continue    # 出队，不再重复报
        keep.append(w)
    _g["order_watch"] = keep


def _obj_remark(o):
    for n in ("m_strRemark", "m_strRemarkEx", "m_strOrderRef"):
        try:
            v = getattr(o, n, None)
            if v:
                return str(v)
        except Exception:
            continue
    return ""


def _obj_side(o):
    """成交方向：优先 m_strOptName 中文操作名（AGENTS 实盘红线：判方向用它，别用未实测的码值）。"""
    try:
        nm = str(getattr(o, "m_strOptName", "") or "")
        if "买" in nm:
            return "BUY"
        if "卖" in nm:
            return "SELL"
    except Exception:
        pass
    return ""


def _norm_time_text(v):
    """把各版本 deal 的时间字段归一成可比较字符串；缺失时返回空串。"""
    if v is None or v is False:
        return ""
    try:
        if isinstance(v, float) and v.is_integer():
            v = int(v)
    except Exception:
        pass
    s = str(v).strip()
    if not s:
        return ""
    digits = "".join([ch for ch in s if "0" <= ch <= "9"])
    if not digits:
        return s.upper()
    if len(digits) <= 6:
        return digits.zfill(6)
    return digits


def _obj_trade_time(o):
    """读取成交发生时间（不是成交号）；字段缺失由调用方用同键序号兜底。"""
    trade_date = ""
    trade_time = ""
    for name in ("m_strTradeDate", "m_nTradeDate", "m_strDealDate",
                 "m_nDealDate", "m_nTradingDay", "m_strTradingDay"):
        try:
            v = getattr(o, name, None)
        except Exception:
            continue
        trade_date = _norm_time_text(v)
        if trade_date:
            break
    for name in ("m_strTradeTime", "m_nTradeTime", "m_strDealTime",
                 "m_nDealTime", "m_strTradeDateTime", "m_strOrderTime",
                 "m_nOrderTime"):
        try:
            v = getattr(o, name, None)
        except Exception:
            continue
        trade_time = _norm_time_text(v)
        if trade_time:
            break
    return trade_date, trade_time


def _norm_trade_id(v):
    """把各版本 deal 的成交号归一成非空字符串；缺失/空白返回空串。"""
    if v is None or v is False:
        return ""
    try:
        if isinstance(v, float) and v.is_integer():
            v = int(v)
    except Exception:
        pass
    return str(v).strip()


def _obj_trade_id(o):
    """读取成交级唯一号（2026-12-17 主号宿主只读探针实测字段 m_strTradeID）。"""
    try:
        return _norm_trade_id(getattr(o, "m_strTradeID", ""))
    except Exception:
        return ""


def _make_trade_fill_id(code, trade_day, trade_id):
    """以成交级唯一号生成稳定 fill_id：账号 + 代码 + 成交日 + 成交号。"""
    payload = repr((
        "p16.fill.v3", str(ACCOUNT_ID), str(code),
        str(trade_day), str(trade_id),
    ))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _make_fill_id(code, vol, px, remark, raw_side, trade_day, trade_time, ordinal):
    """无成交号时的确定性回退：由累计成交快照同签名序号生成 fill_id。"""
    payload = repr((
        "p16.fill.v2", str(ACCOUNT_ID), str(code), int(vol),
        "%.6f" % float(px), str(remark), str(raw_side),
        str(trade_day), str(trade_time), int(ordinal),
    ))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _deal_identities(deals, trade_day=""):
    """给每条 deal 绑定稳定 fill_id；兼容旧测试直接注入的五元组。

    2026-12-17 主号宿主只读探针实测 CDealDetail.m_strTradeID 是成交级唯一号
    （50023584/50023585 与 client deal push biz 一一对应，两轮查询稳定）。
    有 m_strTradeID 时以 (账号, code, 成交日, 成交号) 生成 v3 主键，成交日入场
    防跨日复用同一成交号；成交号缺失/空白时才退回 v2 同签名序号兜底并告警一次。
    """
    counts = {}
    out = []
    warned = bool(_g.get("fill_tradeid_warned"))
    for d in deals:
        code, vol, px, remark, raw_side = d[:5]
        trade_date = d[5] if len(d) > 5 else ""
        trade_time = d[6] if len(d) > 6 else ""
        trade_id = _norm_trade_id(d[7]) if len(d) > 7 else ""
        effective_day = str(trade_date or trade_day or "")
        if trade_id:
            fid = _make_trade_fill_id(code, effective_day, trade_id)
        else:
            base = (code, int(vol), "%.6f" % float(px), remark,
                    raw_side, effective_day, trade_time)
            ordinal = counts.get(base, 0) + 1
            counts[base] = ordinal
            fid = _make_fill_id(code, vol, px, remark, raw_side,
                                effective_day, trade_time, ordinal)
            if not warned:
                warned = True
                _g["fill_tradeid_warned"] = True
                _log("WARN deal 缺 m_strTradeID，fill_id 降级为同签名序号兜底"
                     "（同签名跨快照顺序变化时可能错位）")
        out.append((d, fid))
    return out

def _extract_deals(objs):
    """把 deal 对象转成 [(code, vol, price, remark, side, date, time, trade_id)]。

    remark 是判断「这笔成交属于哪个策略」的唯一依据：G2 与 V1.3 同账号 67014907、
    各自 capital_base 独立，只能靠 remark 里的 signal_id 前缀区分。
    """
    out = []
    for o in objs or []:
        try:
            code = _obj_code(o)
            if not code:
                continue
            vol = _obj_int(o, ("m_nVolume", "m_nDealVolume"))
            px = 0.0
            for n in ("m_dPrice", "m_dDealPrice", "m_nPrice"):
                try:
                    v = getattr(o, n, None)
                    if v is not None:
                        px = float(v)
                        break
                except Exception:
                    continue
            trade_date, trade_time = _obj_trade_time(o)
            out.append((code, vol, px, _obj_remark(o), _obj_side(o),
                        trade_date, trade_time, _obj_trade_id(o)))
        except Exception:
            continue
    return out


def _post_fills(fills):
    """把成交 POST 回 hub。成功返回 None，失败返回错误串（不重试、不打印——刷屏由调用方控制）。"""
    try:
        import json as _json
        try:
            from urllib.request import Request, urlopen
        except ImportError:
            from urllib2 import Request, urlopen
        payload = _json.dumps({
            "account_id": ACCOUNT_ID,
            "signal_id": _g.get("last_sid") or "",
            "reason": "exec_shell",
            "fills": fills,
        }).encode("utf-8")
        req = Request(REPORT_URL, data=payload,
                      headers={"Content-Type": "application/json"})
        resp = urlopen(req, timeout=HTTP_TIMEOUT)
        body = resp.read()
        resp.close()
        _log("REPORT fills=%d -> %s" % (len(fills), body.decode("utf-8", "replace")[:120]))
        return None
    except Exception as e:
        return str(e)[:120]


def _report_fills(fills):
    """把新成交 POST 回 hub，由 hub 追加到外部账本（G2: g2_trade_log.csv / V13: qmt_trade_log.csv）。

    为什么：执行壳在 QMT 内置侧下单，外部账本不会自动更新；不回写的话次日计划仍以为空仓
    → 重复建仓。上报失败只打日志，绝不影响下单主流程。
    ★ 2026-11-04 修（止损首日审计漏测#2/P2③）：失败不再只打 REPORT-FAIL 就丢——本次 fills
      进 _g["pending_reports"]，handlebar 每轮先重试（_retry_pending）。重发幂等由 hub
      按 fill_id 保证；旧客户端无 fill_id 时仍按原签名去重，可放心重发。
      已知边界：pending 跨零点后重试，账本 time/建仓日按 hub 收到时刻落（与 stop_backfill
      同性质，SELL 无实害；BUY 建仓日会偏晚——hub 整晚不可达才触发，记录在案不特判）。
    """
    if not fills:
        return
    err = _post_fills(fills)
    if err:
        _g["pending_reports"].extend(fills)
        if len(_g["pending_reports"]) > PENDING_REPORTS_MAX:
            _g["pending_reports"] = _g["pending_reports"][-PENDING_REPORTS_MAX:]
        _log("REPORT-FAIL pending=%d %s（已入重试队列，handlebar 每轮重试）" % (
            len(_g["pending_reports"]), err))


def _retry_pending():
    """重试 pending_reports 里的成交回报（handlebar 每轮调用）。

    全部成功才清空；失败保留整批下轮再试（整批重发安全：hub 按 fill_id 防双写）。
    刷屏控制：失败每轮只打一行 REPORT-RETRY-FAIL。
    """
    pend = _g.get("pending_reports") or []
    if not pend:
        return
    err = _post_fills(pend)
    if err:
        _log("REPORT-RETRY-FAIL pending=%d %s" % (len(pend), err))
        return
    _g["pending_reports"] = []
    _log("REPORT-RETRY-OK fills=%d（pending 清空）" % len(pend))


def _log_new_fills(C, sid_marker):
    """把当日成交里**属于本 signal_id** 的腿打出来并回写账本。

    ★ 归属判定（2026-10-30 修，串账事故）：G2 与 V1.3 共用账号 67014907、各自 capital_base
      独立，`get_trade_detail_data(acct,'stock','deal')` 返回的是**整个账号当日全部成交**。
      现口径：
      1. 只认 remark 里含本策略 signal_id（或其短 token）的成交；
      2. 当日成交一条 remark 都没有则无法归属，一律不上报（只打一行告警），宁可漏记不串账；
      3. 有 remark 但不属于本策略，打 `FILL?` 留痕，绝不回写；
      4. sid_marker 为空（如重启后首 tick），只留痕不上报。
    ★ 2026-11-04 修（止损首日审计漏测#1/P2④）——归属前置：
      旧实现把 fills_seen.add 放在归属判定之前、对所有 deal 无差别执行 => 壳重启后首 tick
      内已存在的本策略成交（last_sid 未就位）被打成 FILL? 且 key 已进 fills_seen，次 tick
      last_sid 就位后归属可判也被去重跳过——永久漏记（deal 每轮全量返回，唯一让它
      "回不来"的就是 fills_seen 占位）。现拆成两个语义不同的集合：
      · fills_seen  = 归属已定的 key（本策略已上报 / 外策略已留痕），永不重扫；
      · unattr_seen = sid 未就位时已留痕待归属的 key，只防每 tick 重复打 FILL?；
        sid 一就位立即整体清空，这些成交重回重扫范围（无需暂存列表）。
      边界保住：外策略成交绝不回写、绝不因重扫被当成本策略重报（mine 判定不变）。
    """
    sid = str(sid_marker or "")
    deals = _extract_deals(_tdd(C, "deal"))
    if not deals:
        return
    try:
        trade_day = str(_qmt_now(C)[0] or "")
    except Exception:
        trade_day = ""
    any_remark = any(d[3] for d in deals)
    if not any_remark:
        # 无 remark 字段/全为空 = 无法判断归属。只打一次，避免每 tick 刷屏。（维持现状）
        if not _g.get("fill_no_remark_warned"):
            _g["fill_no_remark_warned"] = True
            _log("WARN 当日成交无 remark 字段，无法归属到本策略——本次不回写账本（宁可漏记不串账）")
        return
    if sid and _g["unattr_seen"]:
        # sid 就位：清空暂存集，待归属成交重回重扫范围（放在 deals 非空检查之后——
        # 本轮拿不到 deal 时不清，等真有成交可扫时再清，防白清后 API 抖动漏扫）
        _g["unattr_seen"] = set()
    fresh = []
    foreign = 0
    for deal, key in _deal_identities(deals, trade_day):
        code, vol, px, remark, dside = deal[:5]
        if key in _g["fills_seen"]:
            continue
        if not sid:
            # 归属未定：留痕一次（防每 tick 刷屏），不进 fills_seen、不上报
            if key in _g["unattr_seen"]:
                continue
            _g["unattr_seen"].add(key)
            _log("FILL? %s %d@%.3f remark=%s fid=%s（sid未就位，待last_sid就位后重扫归属）" % (
                code, vol, px, remark or "-", key[:12]))
            continue
        mine = bool(sid) and (sid in remark)
        if not mine and sid:
            # ★ 2026-11-02：passorder 第 10 参 userOrderId 只放得下**短 uid**
            #   （`bfa7dfda-1`），成交 remark 里只会有短串。同时接受两种形态：
            #   完整 sid（若某版本原样保留）或短 uid（当前版本实际形态）。
            _tok = _short_token(sid)
            mine = bool(_tok) and (_tok in remark)
        if not mine:
            _g["fills_seen"].add(key)
            foreign += 1
            _log("FILL? %s %d@%.3f remark=%s fid=%s（非本策略，不回写）" % (
                code, vol, px, remark or "-", key[:12]))
            continue
        # 归属成功才占 fills_seen（/report 失败由 pending 队列重试兜底，不靠重扫）
        _g["fills_seen"].add(key)
        # 方向：成交对象自带的操作名最可靠；取不到才退回本轮下过的腿方向（重启后为空则按 BUY）
        side = dside or _g["legs_side"].get(code) or "BUY"
        fresh.append({"code": code, "side": side, "vol": vol, "price": px,
                      "fill_id": key})
        _log("FILL %s %s %d@%.3f remark=%s fid=%s" % (
            code, side, vol, px, remark, key[:12]))
    if fresh:
        _report_fills(fresh)


def _tdd(C, kind):
    """get_trade_detail_data 兜底调用（全局函数优先，其次 C 方法）。"""
    f = globals().get("get_trade_detail_data")
    try:
        if f is not None:
            return f(ACCOUNT_ID, "stock", kind)
        g = getattr(C, "get_trade_detail_data", None)
        if g is not None:
            return g(ACCOUNT_ID, "stock", kind)
    except Exception as e:
        _log("TD-ERR %s: %s" % (kind, e))
    return []


def _query_positions(C):
    """查账户持仓。成功返回 dict（可能为空），**查询失败返回 None**。

    ★ 为什么不能复用 `_tdd`：`_tdd` 把异常吞掉返回 `[]`，于是「查询失败」和「真的空仓」
    在调用方看来完全一样 —— 正是 AGENTS 红线「账号不可读 ≠ 空仓」的同款陷阱。
    持仓自报必须能区分两者：失败打 POS-ERR，空仓打 POS n=0，绝不把查不到说成没持仓。
    """
    f = globals().get("get_trade_detail_data")
    try:
        if f is not None:
            objs = f(ACCOUNT_ID, "stock", "position")
        else:
            g = getattr(C, "get_trade_detail_data", None)
            if g is None:
                return None
            objs = g(ACCOUNT_ID, "stock", "position")
    except Exception as e:
        _log("POS-ERR query %s: %s" % (type(e).__name__, e))
        return None
    if objs is None:
        return None
    return _extract_positions(objs)


def _pos_sig(positions):
    """持仓指纹：用于「变化即自报」，避免只在固定间隔才更新。"""
    return "|".join("%s:%d" % (c, int(v.get("vol") or 0))
                    for c, v in sorted(positions.items()))


def _dump_positions(C, tag=""):
    """自报账户持仓明细（2026-11-02 立）。

    **为什么需要**：xtquant 在 QMT 2.1.33 上已死（`userdata_mini` 不存在、`connect rc=-1`），
    外部 `reconcile` / `sync_deals` / 持仓对账全部失败 -> 盘后报告只能写「以客户端为准」，
    实际拿不到任何持仓数字。而本壳跑在 QMT 内置 Python 里，`get_trade_detail_data(acct,
    'stock','position')` 是**可用**的（不依赖外部 xtquant）-> 每轮把它打成一行一票的明细，
    外部只需 grep `FormulaOutput` 日志即可还原账户真实持仓。

    输出形态（一行一票，便于正则解析）：
      `POS <code> vol=<总量> can=<可卖> cost=<成本价>`
    零持仓：`POS n=0 -`；**查询失败：`POS-ERR ...` 且返回 None**（绝不把查不到当空仓）。

    **注意**：返回的是**整个账号**的持仓（G2 与 V13 共用 67014907），不是本策略的账本。
    归属要靠 remark 成交或外部账本判断，本函数只报账户真相。
    """
    positions = _query_positions(C)
    if positions is None:
        return None
    pre = ("POS %s " % tag) if tag else "POS "
    if not positions:
        _log(pre + "n=0 -")
        return positions
    for code in sorted(positions):
        v = positions[code]
        _log("%s%s vol=%d can=%d cost=%.4f" % (
            pre, code, int(v.get("vol") or 0), int(v.get("can_use") or 0),
            float(v.get("cost") or 0.0)))
    return positions


# ============================================================
# 决策（纯函数，离线可测）
# ============================================================
def plan_legs(env, today, hhmm, positions, applied_sids, dry_run):
    """把信号信封转成「本 tick 要下的腿」。

    返回 (legs, info)。legs 为空时 info 是人话原因（写日志用）。
    纯函数：不碰 C、不碰网络、不写全局状态 => 可在 CPython 3.11 里直接回归。
    """
    if not env:
        return [], "无信号"
    if env.get("schema") != SCHEMA:
        return [], "schema不符(%s)" % env.get("schema")
    if str(env.get("trade_date") or "") != str(today):
        return [], "日期不符(%s≠%s)" % (env.get("trade_date"), today)
    if str(env.get("account_id") or "") != ACCOUNT_ID:
        return [], "账号不符(%s)" % env.get("account_id")
    sid = str(env.get("signal_id") or "")
    if not sid:
        return [], "缺 signal_id"
    if applied_sids and sid in applied_sids:
        return [], "已执行(%s)" % sid
    if not in_exec_window(hhmm):
        return [], "非执行窗口(%s，要求%d-%d)" % (hhmm, EXEC_HM_START, EXEC_HM_END)

    raw = env.get("orders")
    if not isinstance(raw, list) or not raw:
        return [], "订单为空"          # 空订单 ≠ 清仓

    legs = []
    notes = []
    seen = set()
    buy_notional = 0.0
    for idx, o in enumerate(raw):
        act = str(o.get("action") or "").upper()
        code = str(o.get("code") or "")
        try:
            vol = int(o.get("vol") or 0)
        except Exception:
            vol = 0
        try:
            price = float(o.get("price") or 0.0)
        except Exception:
            price = 0.0
        if act not in ("BUY", "SELL") or not code or vol <= 0 or vol % 100 != 0:
            return [], "第%d条非法(%s %s %d)" % (idx + 1, act, code, vol)
        key = (act, code)
        if key in seen:
            return [], "第%d条重复(%s %s)" % (idx + 1, act, code)
        seen.add(key)
        if act == "SELL":
            pos = positions.get(code) or {}
            can = int(pos.get("can_use") or 0)
            if can <= 0:
                # 可能是本账号里另一策略（V1.3）刚挂出卖单占用了可卖量。**留痕跳过**，
                # 不静默缩量——第二天对账才看得出这是账户竞争而不是信号错误。
                notes.append("SKIP %s 无可用量(计划=%d)" % (code, vol))
                continue
            if vol > can:
                notes.append("TRIM %s %d->%d(可用=%d)" % (code, vol, (can // 100) * 100, can))
                vol = (can // 100) * 100
            if vol <= 0:
                continue
        else:
            buy_notional += price * vol
        legs.append({
            "action": act,
            "code": code,
            "vol": vol,
            "price": price,
            "remark": "%s-%d" % (sid, idx + 1),
            # ★ 2026-11-02：passorder 的**第 10 参 userOrderId**才是能落到成交/委托
            #   `m_strRemark` 的字段（第 8 参 strategyName 实测不落，见 _place 注释）。
            #   长度压到 10 字符（8 位 sid 哈希段 + 腿号），避免 userOrderId 长度上限被拒。
            "uid": "%s-%d" % (_short_token(sid), idx + 1),
            "reason": str(o.get("reason") or ""),
        })
    if buy_notional > CAPITAL_BASE * PRICE_TOLERANCE:
        return [], "买腿总额超限(%.0f>%.0f)" % (buy_notional, CAPITAL_BASE * PRICE_TOLERANCE)
    if not legs:
        return [], "无可执行腿（卖腿均无可卖量/其余为空）"
    if notes:
        return legs, "ok sid=%s n=%d | %s" % (sid, len(legs), "; ".join(notes))
    return legs, "ok sid=%s n=%d" % (sid, len(legs))


# ============================================================
# 止损腿（2026-11-04，T-20261103-002）
# ============================================================
def stop_plan(watch, ticks, positions, sold_codes, sid, stop_pct=None):
    """把信封 stop_watch + 最新 tick 转成止损卖腿（纯函数，离线可测）。

    watch:      信封里的 stop_watch 列表（code/vol/cost/buy_date/held_days/armed）
    ticks:      {code: {"lastPrice": float}}（C.get_full_tick 返回形态）
    positions:  {code: {"vol","can_use","cost"}}（账户持仓，可卖夹取）
    sold_codes: 当日已触发过止损的 code 集合
    返回 (legs, notes)：legs 为空时 notes 是留痕原因（不静默）。

    口径（照抄回测 scan_rotate + 桥 _check_risk）：
      · armed=False（买入起不足 2 个交易日）→ 不评估（回测 day-2 起判）；
      · cost<=0 / 账户可卖<=0 → 跳过（T+1 卫生，桥 T-20260907-002 同款）；
      · lastPrice <= cost×(1-STOP_LOSS_PCT) → SELL；
      · 数量 = min(信封 vol, 账户可卖) 向下取整到整百；夹成 0 则留痕跳过。
    """
    pct = STOP_LOSS_PCT if stop_pct is None else stop_pct
    legs = []
    notes = []
    sold = sold_codes or set()
    for w in watch or []:
        code = str(w.get("code") or "")
        try:
            vol = int(w.get("vol") or 0)
            cost = float(w.get("cost") or 0.0)
        except Exception:
            continue
        if not code or vol <= 0 or cost <= 0:
            continue
        if not w.get("armed"):
            continue
        if code in sold:
            continue
        tick = (ticks or {}).get(code) or {}
        try:
            last = float(tick.get("lastPrice") or 0)
        except Exception:
            last = 0.0
        if last <= 0:
            continue
        can = int(((positions or {}).get(code) or {}).get("can_use") or 0)
        if can <= 0:
            notes.append("SKIP %s 可卖0(T+1锁定或不在账户)，止损不触发" % code)
            continue
        stop_line = cost * (1.0 - pct)
        if last > stop_line:
            continue
        sell_vol = min(vol, can)
        sell_vol = (sell_vol // 100) * 100
        if sell_vol <= 0:
            notes.append("SKIP %s 止损触发但整百夹取后为0(计划%d/可卖%d)" % (code, vol, can))
            continue
        legs.append({
            "action": "SELL", "code": code, "vol": sell_vol, "price": last,
            # uid（第10参，落 m_strRemark）= <8位token>ST，恰 10 字符：
            #   · 含完整 token → /report 归属（_log_new_fills 的 mine 判定）可用；
            #   · ST 后缀避开换仓腿的 "<token>-N" 形态 → 不会把当日计划误判「已执行」。
            # remark（第8参，人读，实测不落）不带完整 sid，防个别版本落第 8 参时
            # already_applied(完整 sid) 误拦换仓腿。
            "remark": "STOP-%s" % _short_token(sid),
            "uid": "%sST" % _short_token(sid),
            "reason": "STOP 现价%.3f<=线%.3f(成本%.3f,-%d%%)" % (
                last, stop_line, cost, int(pct * 100)),
        })
        notes.append("HIT %s %d@%.3f 线%.3f" % (code, sell_vol, last, stop_line))
    return legs, notes


def _check_stop(C, env, today, hhmm, positions, orders, sid):
    """止损腿主循环：盘中全时段监控信封 stop_watch，触线卖出。

    跨重启去重：当日委托 remark 已含 "<token>ST" 的 code 视为已触发（账户委托是
    真相源）；进程内另有 stop_sold 集合双保险。已知边界：盘中重发计划（mtime 变
    → 新 sha → 新 token）后旧止损 uid 不再匹配，靠 can_use 夹取兜底，发生频率极低
    （计划落盘被时间门拦在窗口前）。
    返回本轮实际下出的止损腿数（调用方据此刷新持仓快照，防同 tick 换仓腿拿旧
    can_use 重复卖同一只票）。
    """
    n_placed = 0
    if not in_session(hhmm):
        return 0
    watch = env.get("stop_watch") or []
    if not watch:
        return 0
    if _g.get("stop_sold_day") != today:
        _g["stop_sold_day"] = today
        _g["stop_sold"] = set()
        _g["stop_retry"] = {}
    _tok = _short_token(sid)
    for o in orders or []:
        try:
            _oc = _obj_code(o)
            # 覆盖首次 ST 与重报 S2/S3（见 _rearm_stop）：重启后仍能把当日止损腿认回来
            if _oc and (_tok + "S") in _obj_remark(o):
                _g["stop_sold"].add(_oc)
        except Exception:
            continue
    ticks = {}
    try:
        ticks = C.get_full_tick([str(w.get("code") or "") for w in watch
                                 if w.get("code")])
    except Exception as e:
        _log("STOP tick 取行情失败 %r（本轮不评估）" % (e,))
        return 0
    legs, notes = stop_plan(watch, ticks, positions, _g["stop_sold"], sid)
    if notes:
        _info = "; ".join(notes)
        if _info != _g.get("last_stop_info"):
            _g["last_stop_info"] = _info
            _log("STOP %s" % _info)
    for leg in legs:
        _n = int((_g.get("stop_retry") or {}).get(leg["code"], 0))
        if _n > 0:
            # 重报必须换 uid，否则 qmt_order 侧按 userOrderId 去重会把它当成同一笔
            _tk = _short_token(sid)
            leg["uid"] = _tk + ("S%d" % min(9, _n + 1))
            leg["remark"] = "STOP-%s-R%d" % (_tk, _n)
        line = "%s %s %d@%.3f uid=%s reason=%s" % (
            leg["action"], leg["code"], leg["vol"], leg["price"],
            leg["uid"], leg["reason"])
        if DRY_RUN:
            _log("DRY " + line)
            _g["stop_sold"].add(leg["code"])    # dry 也记，防每 5s 重复刷屏
            n_placed += 1
            continue
        ret, px, prtype = _place(C, leg)
        _g["legs_side"][leg["code"]] = "SELL"
        _log("STOP-ORDER ret=%s prtype=%s px=%.2f pxsrc=%s %s" % (
            ret, prtype, px, _g.get("last_px_src") or "?", line))
        n_placed += 1
        if ret == 0:
            _g["stop_sold"].add(leg["code"])    # 成功才记，失败下轮重试（桥口径）
            # ★ 2026-11-06：止损腿同样登记回执复核——当天 603986 止损单 passorder 返回 0
            #   但柜台 120 秒超时未受理，旧实现只记 stop_sold 就再无下文，风险敞口未关闭。
            _watch_register(leg, "STOP")
        else:
            _log("STOP-RETRY-NEXT-TICK %s ret=%s（未记 stop_sold）" % (leg["code"], ret))
    return n_placed


# ============================================================
# 止盈/追盈腿（2026-11-17，补 T-20261103-002 遗留：只补了止损、止盈仍悬空）
# ============================================================
def tp_plan(watch, ticks, positions, sold_codes, sid, tp_pct=None,
            trail_pct=None, activate_pct=None, peaks=None, peak_meta=None):
    """把信封 stop_watch + 最新 tick 转成止盈/追盈卖腿（纯函数，离线可测）。

    watch:       信封里的 stop_watch 列表（code/vol/cost/buy_date/held_days/armed）
    ticks:       {code: {"lastPrice": float, "high": float}}
    positions:   {code: {"vol","can_use","cost"}}（账户持仓，可卖夹取）
    sold_codes:  当日已触发过止盈/追盈的 code 集合
    peaks:       {code: 峰值}（**原地更新**，跨 tick 保留；只升不降）
    peak_meta:   {code: buy_date}（buy_date 变化 = 换仓重建/重新买入 => 峰值归零）
    返回 (legs, notes)：legs 为空时 notes 是留痕原因（不静默）。

    口径（照抄桥 _check_risk_signals:1030-1041，阈值不改）：
      · armed=False / cost<=0 / 可卖<=0 => 不评估（与止损腿同款 T+1 卫生）；
      · lastPrice >= cost×(1+TAKE_PROFIT_PCT)                       => SELL_TAKE_PROFIT；
      · 峰值 >= cost×(1+TRAIL_ACTIVATE_PCT) 且
        lastPrice <= max(cost, 峰值×(1-TRAILING_PCT))               => SELL_TRAILING。
    止损优先于止盈：调用方先跑止损腿，本函数对同 tick 已止损的 code 不再出腿
    （两条线互斥，此处作为防御性去重）。
    """
    pct = TAKE_PROFIT_PCT if tp_pct is None else tp_pct
    trail = TRAILING_PCT if trail_pct is None else trail_pct
    act = TRAIL_ACTIVATE_PCT if activate_pct is None else activate_pct
    pk = peaks if peaks is not None else {}
    meta = peak_meta if peak_meta is not None else {}
    legs = []
    notes = []
    sold = sold_codes or set()
    for w in watch or []:
        code = str(w.get("code") or "")
        try:
            vol = int(w.get("vol") or 0)
            cost = float(w.get("cost") or 0.0)
        except Exception:
            continue
        if not code or vol <= 0 or cost <= 0:
            continue
        if not w.get("armed"):
            continue
        if code in sold:
            continue
        tick = (ticks or {}).get(code) or {}
        try:
            last = float(tick.get("lastPrice") or 0)
        except Exception:
            last = 0.0
        try:
            high = float(tick.get("high") or 0)
        except Exception:
            high = 0.0
        if last <= 0:
            continue
        # 换仓重建/重新买入 => 峰值归零（防用上一次持仓的隔代高点触发追盈）
        bd = str(w.get("buy_date") or "")
        if meta.get(code) != bd:
            meta[code] = bd
            pk[code] = 0.0
        peak = max(float(pk.get(code) or 0.0), high, last)
        pk[code] = peak
        can = int(((positions or {}).get(code) or {}).get("can_use") or 0)
        if can <= 0:
            notes.append("SKIP %s 可卖0(T+1锁定或不在账户)，止盈不触发" % code)
            continue
        tp_line = cost * (1.0 + pct)
        action = ""
        reason = ""
        if last >= tp_line:
            action = "SELL_TAKE_PROFIT"
            reason = "TP 现价%.3f>=线%.3f(成本%.3f,+%d%%)" % (
                last, tp_line, cost, int(pct * 100))
        elif peak >= cost * (1.0 + act):
            # 激活阈值 + 保本底线（T-20260907-002）：线=max(成本, 峰值×(1-回撤))
            trail_line = max(cost, peak * (1.0 - trail))
            if last <= trail_line:
                action = "SELL_TRAILING"
                reason = "TRAIL 现价%.3f<=线%.3f(峰值%.3f回撤%d%%,成本%.3f)" % (
                    last, trail_line, peak, int(trail * 100), cost)
        if not action:
            continue
        sell_vol = min(vol, can)
        sell_vol = (sell_vol // 100) * 100
        if sell_vol <= 0:
            notes.append("SKIP %s 止盈触发但整百夹取后为0(计划%d/可卖%d)" % (code, vol, can))
            continue
        legs.append({
            "action": "SELL", "code": code, "vol": sell_vol, "price": last,
            # uid = <8位token>TP，恰 10 字符：含完整 token 供 /report 归属；
            # 与换仓腿 "<token>-N"、止损腿 "<token>ST"、重报 "<token>S2" 互不匹配。
            "remark": "TP-%s" % _short_token(sid),
            "uid": "%sTP" % _short_token(sid),
            "reason": reason,
            "_tag": action,
        })
        notes.append("HIT %s %s %d@%.3f" % (action, code, sell_vol, last))
    return legs, notes


def _check_tp(C, env, today, hhmm, positions, orders, sid):
    """止盈/追盈腿主循环：盘中全时段监控，触线卖出（与止损腿同批、紧随其后）。

    跨重启去重：当日委托 remark 已含 "<token>T" 的 code 视为已触发（覆盖 TP 与 T2/T3）；
    进程内另有 tp_sold 集合双保险。峰值 tp_peak 只在进程内维护——壳重启后从当日高点
    重锚，固定 +15% 止盈不受影响，追盈阈值可能偏保守（宁可不卖，不拿幻影高点卖）。
    返回本轮实际下出的止盈腿数（调用方据此刷新持仓快照）。
    """
    n_placed = 0
    if not in_session(hhmm):
        return 0
    watch = env.get("stop_watch") or []
    if not watch:
        return 0
    if _g.get("tp_sold_day") != today:
        _g["tp_sold_day"] = today
        _g["tp_sold"] = set()
        _g["tp_retry"] = {}
    _tok = _short_token(sid)
    for o in orders or []:
        try:
            _oc = _obj_code(o)
            if _oc and (_tok + "T") in _obj_remark(o):
                _g["tp_sold"].add(_oc)
        except Exception:
            continue
    ticks = {}
    try:
        ticks = C.get_full_tick([str(w.get("code") or "") for w in watch
                                 if w.get("code")])
    except Exception as e:
        _log("TP tick 取行情失败 %r（本轮不评估）" % (e,))
        return 0
    sold = set(_g.get("tp_sold") or set()) | set(_g.get("stop_sold") or set())
    legs, notes = tp_plan(watch, ticks, positions, sold, sid,
                          peaks=_g.setdefault("tp_peak", {}),
                          peak_meta=_g.setdefault("tp_peak_meta", {}))
    if notes:
        _info = "; ".join(notes)
        if _info != _g.get("last_tp_info"):
            _g["last_tp_info"] = _info
            _log("TP %s" % _info)
    for leg in legs:
        _tag = leg.pop("_tag", "SELL_TAKE_PROFIT")
        _n = int((_g.get("tp_retry") or {}).get(leg["code"], 0))
        if _n > 0:
            # 重报必须换 uid，否则 qmt_order 侧按 userOrderId 去重会当成同一笔
            leg["uid"] = _tok + ("T%d" % min(9, _n + 1))
            leg["remark"] = "TP-%s-R%d" % (_tok, _n)
        line = "%s %s %d@%.3f uid=%s reason=%s" % (
            leg["action"], leg["code"], leg["vol"], leg["price"],
            leg["uid"], leg["reason"])
        if DRY_RUN:
            _log("DRY " + line)
            _g["tp_sold"].add(leg["code"])      # dry 也记，防每 5s 重复刷屏
            n_placed += 1
            continue
        ret, px, prtype = _place(C, leg)
        _g["legs_side"][leg["code"]] = "SELL"
        _log("TP-ORDER[%s] ret=%s prtype=%s px=%.2f pxsrc=%s %s" % (
            _tag, ret, prtype, px, _g.get("last_px_src") or "?", line))
        n_placed += 1
        if ret == 0:
            _g["tp_sold"].add(leg["code"])      # 成功才记，失败下轮重试（桥口径）
            _watch_register(leg, "TP")
        else:
            _log("TP-RETRY-NEXT-TICK %s ret=%s（未记 tp_sold）" % (leg["code"], ret))
    return n_placed


# ============================================================
# 下单
# ============================================================
# ★ 2026-11-12（T-20261112-002 诚哥「先修让价基准」）：限价基准从「计划价」改为
#   「下单时刻 get_full_tick 实时价」，计划价只作兜底与偏离护栏的锚。
#   事故：11-12 V1.3 计划 09:42 落盘（腾讯实时快照 600487=44.97 / 600522=24.72），
#   执行壳 09:46 才下单，旧 _limit_price 拿这 4 分钟前的计划价 ×1.003 挂限价
#   （45.10 / 24.79）。两只开盘后急拉（600487 最高 46.90、600522 最高 25.29），
#   BUY 限价低于市价 → 挂「已报」等价格回落：600522 直到 10:50 才穿价成交，
#   600487 全天未成交。知识库 AGENTS.md [QMT 红线 / 下单方式] 条的「prType=11 + 让价 0.3%」本身没错，
#   错在让价基准是陈旧计划价；改实时价后挂单当下就贴近盘口、当场穿价。
#   零新 API（get_full_tick 止损腿已在用）、不撤单、不重挂、不动执行窗口径。
TICK_MAX_DEVIATION = 0.05   # 实时价相对计划价偏离 >5% 视为脏/除权/串码，回退计划价
TICK_MIN_PRICE = 1.0        # 实时价低于此值视为无效（停牌/集合竞价脏值）


def _resolve_limit_price(action, plan_price, tick_price, slip_bps=PRICE_SLIP_BPS):
    """纯函数：决定最终限价（可离线回归）。

    基准优先级：有效实时价 > 计划价。两者都无效返回 0.0（调用方退回 PRTYPE_LATEST）。
    让价方向：BUY 加价 / SELL 降价，保证穿价成交。
    护栏：实时价相对计划价偏离超 TICK_MAX_DEVIATION 时回退计划价——防止脏 tick
    把 BUY 挂到涨停附近、或除权日昨收口径错配导致穿价过猛。
    """
    try:
        plan = float(plan_price or 0.0)
    except (TypeError, ValueError):
        plan = 0.0
    try:
        tick = float(tick_price or 0.0)
    except (TypeError, ValueError):
        tick = 0.0
    base = plan
    src = "plan"
    if tick >= TICK_MIN_PRICE and (plan <= 0.0 or abs(tick - plan) / plan <= TICK_MAX_DEVIATION):
        base = tick
        src = "tick"
    if base <= 0.0:
        return 0.0, src
    k = 1.0 + slip_bps / 10000.0 if action == "BUY" else 1.0 - slip_bps / 10000.0
    return round(base * k, 2), src


def _tick_price(C, code):
    """取下单时刻实时价（get_full_tick）。失败/异常/无该票返回 0.0，绝不抛到 handlebar。"""
    try:
        ticks = C.get_full_tick([code]) or {}
        t = ticks.get(code) or {}
        return float(t.get("lastPrice") or 0.0)
    except Exception as e:
        _log("LIMIT tick 取行情失败 %s %r（回退计划价）" % (code, e))
        return 0.0


def _limit_price(leg, tick_price=0.0):
    """BUY 加价、SELL 降价，保证穿价成交（回测按开盘价成交，一点点让价反而更贴口径）。

    2026-11-12：基准改为实时价（_resolve_limit_price），tick_price=0 时等价旧行为。
    返回 (px, src)；src 仅用于 ORDER 日志标注价格来源，便于事后审计穿价是否贴盘口。
    """
    return _resolve_limit_price(leg["action"], leg.get("price"), tick_price)


def _short_token(sid):
    """sid 的短标识（最后一个连字符段，8 位哈希），用于 userOrderId。

    sid 形如 `g2-20261102-bfa7dfda` → `bfa7dfda`。
    """
    s = str(sid or "")
    parts = s.split("-")
    return parts[-1] if parts else s


def _place(C, leg):
    op = OP_BUY if leg["action"] == "BUY" else OP_SELL
    # ★ 2026-11-12：用下单时刻实时价做让价基准；取不到才回退计划价（旧行为）。
    #   只在这里取一次 tick（每腿一次、不做重试），get_full_tick 是 QMT 内部同步 API。
    _tick = _tick_price(C, leg["code"])
    px, _src = _limit_price(leg, tick_price=_tick)
    _g["last_px_src"] = _src
    prtype = PRTYPE_LIMIT if px > 0 else PRTYPE_LATEST
    # ★ 2026-11-02 关键修（remark 归属从未生效）：
    #   passorder 签名 = (opType, orderType, acct, code, prType, price, volume,
    #                    strategyName, quickTrade, userOrderId, C)
    #   旧实现把 remark 放在**第 8 参 strategyName**、第 10 参传 ""。实测（11-02 主号
    #   客户端日志 `[order][REQ] ... remark:  ` 为空；全历史 FILL 行零条带我方 remark）
    #   -> strategyName 不落到委托/成交的 `m_strRemark`，于是 `_log_new_fills` 永远判
    #   「非本策略」不回写账本（10-30 那 3 条账本是人工 exec_shell_backfill 补的）。
    #   现改为：第 8 参仍传完整 remark（人读/审计），第 10 参 userOrderId 传**短 uid**
    #   （8 位哈希+腿号，10 字符，避长度上限），让它真正落到 m_strRemark。
    uid = leg.get("uid") or leg.get("remark") or ""
    try:
        ret = passorder(op, ORDER_TYPE_VOL, ACCOUNT_ID, leg["code"], prtype,
                        px, leg["vol"], leg["remark"], 2, uid, C)
        return ret, px, prtype
    except Exception as e:
        _log("PASSORDER-ERR %s %s: %s" % (leg["action"], leg["code"], e))
        return None, px, prtype


# ============================================================
# 生命周期
# ============================================================
def init(C):
    _log("INIT BUILD_TAG=%s account=%s dry_run=%s url=%s capital=%.0f"
         % (BUILD_TAG, ACCOUNT_ID, DRY_RUN, SIGNAL_URL, CAPITAL_BASE))
    if DRY_RUN:
        _log("MODE=DRY_RUN 只打日志不下单（确认后把 DRY_RUN 改 False 重新构建部署）")
    # 2026-11-02：启动即自报一次账户持仓（外部无 xtquant，这是唯一可信持仓源）
    try:
        pos = _dump_positions(C, "INIT")
        if pos is not None:
            _g["pos_sig"] = _pos_sig(pos)
            _g["pos_ts"] = time.time()
    except Exception as e:
        _log("POS-ERR init %s: %s" % (type(e).__name__, e))


def handlebar(C):
    try:
        now = time.time()
        if now - _g["last_poll"] < POLL_MIN_SEC:
            return
        _g["last_poll"] = now

        today, hhmm, ts = _qmt_now(C)

        # 2026-11-02 持仓自报：**放在非交易时段早退之前**，这样盘后/夜间也能看到持仓。
        # 查询节流 POS_QUERY_SEC（避免每 5s 都打一次 QMT 接口）；
        # 打印条件 = 距上次超过 POS_DUMP_SEC，或持仓指纹变化（成交后很快就能反映）。
        # 查询失败（None）时**不更新指纹**，避免把「查不到」误判成「仓位清空」。
        try:
            if now - _g.get("pos_q_ts", 0) > POS_QUERY_SEC:
                _g["pos_q_ts"] = now
                _pos = _query_positions(C)
                if _pos is not None:
                    _sig = _pos_sig(_pos)
                    if now - _g.get("pos_ts", 0) > POS_DUMP_SEC or _sig != _g.get("pos_sig"):
                        _g["pos_ts"] = now
                        _g["pos_sig"] = _sig
                        _dump_positions(C, "")
        except Exception as e:
            _log("POS-ERR %s: %s" % (type(e).__name__, e))

        if not in_session(hhmm) and not DRY_RUN:
            # 非交易时段静默（每 10 分钟最多说一次，避免刷屏）
            if now - _g.get("off_ts", 0) > 600:
                _g["off_ts"] = now
                _log("OFFSESSION hhmm=%s 不下单" % hhmm)
            return

        # ★ 2026-11-06：委托回执复核放在时段闸**之前**——收盘前最后一笔（14:56）的
        #   120 秒超时窗口会落到 14:58（已出会话），若放在闸后则永远观察不到。
        _reset_watch_if_new_day(today)
        try:
            _check_order_watch(C)
        except Exception as e:
            _log("ORDER-WATCH-EXC %s: %s" % (type(e).__name__, e))

        # ★ 2026-11-04 修（审计漏测#2）：先重试上轮失败的成交回报，再扫新成交
        try:
            _retry_pending()
        except Exception:
            pass

        try:
            _log_new_fills(C, _g.get("last_sid"))
        except Exception:
            pass

        env, err = fetch(SIGNAL_URL, HTTP_TIMEOUT)
        if env is None:
            if err != _g["last_reject"] or now - _g["last_reject_ts"] > 60:
                _g["last_reject"] = err
                _g["last_reject_ts"] = now
                _log("REJECT fetch: %s" % err)
            return

        positions = _extract_positions(_tdd(C, "position"))
        _orders = _tdd(C, "order")
        remarks = _extract_remarks(_orders)
        applied = set(_g["placed_sids"])
        sid = str(env.get("signal_id") or "")
        # ★ 2026-11-02：userOrderId 只放得下短 uid -> 委托 remark 里可能是短串，
        #   跨重启去重必须同时认「完整 sid」与「短 uid」两种形态。
        #   ★ 2026-11-04 修：短 uid 一律带腿号后缀（"<token>-N"），裸 token 子串判定
        #   会把止损单 uid（"<token>ST"）也当「已执行」，触发止损的当天换仓腿全被
        #   误拦——短串判定收紧为 "<token>-"。
        _tok = _short_token(sid)
        # ★ 2026-11-04 修（当日实盘事故）：last_sid 必须在「拿到信封」这一刻就落，
        #   不能等换仓腿下完才落——0 腿计划（候选池<红线）会在 `if not legs: return`
        #   提前退出，last_sid 永远是空 → 止损成交被 `_log_new_fills(C, None)` 判成
        #   「非本策略，不回写」，账本漏记当日止损卖出（300223.SZ 100@102.910 实证）。
        #   注意 _log_new_fills 在 fetch 之前调用，本 tick 设置、下一 tick 生效——
        #   止损成交最块也要数秒后回扫，跨 tick 足够覆盖。
        if sid:
            _g["last_sid"] = sid
        if sid and (already_applied(sid, remarks)
                    or already_applied(_tok + "-", remarks)):
            applied.add(sid)

        # ---- 止损腿（T-20261103-002）：盘中全时段，先于换仓计划评估 ----
        # 必须放在 plan_legs 的「非执行窗口/订单为空」早退**之前**，否则 09:58 后
        # （窗口已过）handlebar 在换仓分支 return，止损永远不跑。
        # 同 tick 刚止损卖掉的票，换仓腿若也计划卖它，必须拿刷新后的持仓快照
        # （can_use 已减），否则重复下卖单。
        _n_stop = 0
        try:
            _n_stop = _check_stop(C, env, today, hhmm, positions, _orders, sid)
        except Exception as e:
            _log("STOP-EXC %s: %s" % (type(e).__name__, e))
        if _n_stop:
            positions = _extract_positions(_tdd(C, "position"))

        # ---- 止盈/追盈腿（2026-11-17）：同批全时段，紧随止损之后 ----
        # 位置理由同止损腿：必须在 plan_legs 的非窗口/空订单早退**之前**；
        # 同 tick 已有卖出的票，换仓腿必须拿刷新后的持仓快照（can_use 已减）。
        _n_tp = 0
        try:
            _n_tp = _check_tp(C, env, today, hhmm, positions, _orders, sid)
        except Exception as e:
            _log("TP-EXC %s: %s" % (type(e).__name__, e))
        if _n_tp:
            positions = _extract_positions(_tdd(C, "position"))

        legs, info = plan_legs(env, today, hhmm, positions, applied, DRY_RUN)
        if not legs:
            if info != _g.get("last_info"):
                _g["last_info"] = info
                _log("SKIP %s" % info)
            return
        _g["last_info"] = info
        _log("PLAN %s legs=%d" % (info, len(legs)))

        for leg in legs:
            line = "%s %s %d@%.2f remark=%s reason=%s" % (
                leg["action"], leg["code"], leg["vol"], leg["price"],
                leg["remark"], leg["reason"])
            if DRY_RUN:
                _log("DRY " + line)
                continue
            ret, px, prtype = _place(C, leg)
            _g["legs_side"][leg["code"]] = leg["action"]
            _g["n_legs"] += 1
            _log("ORDER ret=%s prtype=%s px=%.2f pxsrc=%s %s" % (
                ret, prtype, px, _g.get("last_px_src") or "?", line))
            # ★ 2026-11-06：不再用 12 秒阻塞式校验当唯一证据——登记到回执队列，
            #   由 _check_order_watch 逐 tick 复核到 ORDER_CONFIRM_SEC（覆盖柜台 120s 超时）。
            if ret == 0:
                _watch_register(leg, "PLAN")
        if sid:
            _g["placed_sids"].add(sid)
    except Exception as e:
        # 绝不冒泡到 QMT 引擎
        _log("HANDLEBAR-EXC %s: %s" % (type(e).__name__, e))


# ==== vendored: g2_signal_client.py ====
"""QMT 内置侧：信号拉取 + 校验 + 去重（可整段 vendored 进单文件产物）。

设计约束（全部来自实测，不是假设）：
  * **不能读文件**：内置策略 open() 一律 `Foribdden FileIO` => 信号只能走回环 HTTP；
  * **必须 3.6 语法**：不能用 f-string / 海象 / 类型注解泛型 / dataclass；
  * **必须 fail-safe**：拿不到信号、信号过期、账号不符、字段非法 => 一律「不下单」，
    绝不把「没信号」当成「清仓」或「空仓」；也绝不部分执行（校验不过就整单放弃）；
  * **必须可重放**：signal_id 由「日期 + 计划内容哈希」构成，重启后按 sid 去重；
    跨重启的去重状态以账户委托（remark/sid）为真相源，不用内存当唯一依据。

对接契约见 specs/外部信号→QMT执行通道方案_20261029.md；外部出口见 qmt_signal_hub.py。
"""

import json
import re

SCHEMA = "p16.signal.v1"
_CODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
_ACTIONS = ("BUY", "SELL")


def fetch(url, timeout=2.0):
    """拉取信号。返回 (env | None, err | None)。任何异常都收敛成 err，不抛出。

    用标准库 urllib：内置环境里 `requests` 虽然在，但 urllib 零依赖、行为更可控。
    """
    try:
        try:
            from urllib.request import urlopen
        except ImportError:                       # pragma: no cover - py2 兜底
            from urllib2 import urlopen
        resp = urlopen(url, timeout=timeout)
        body = resp.read()
        code = getattr(resp, "getcode", lambda: 200)()
        resp.close()
        if code != 200:
            return None, "http_%s" % code
        env = json.loads(body.decode("utf-8"))
        if not isinstance(env, dict):
            return None, "not_object"
        return env, None
    except Exception as exc:
        return None, "fetch_error:%s" % str(exc)[:120]


def validate(env, today, account_id, now_ts, max_age_s=600, applied_ids=None):
    """校验信封。返回 (ok, reasons, orders)。

    reasons 是给人看的中文短语列表；ok=False 时调用方必须整单放弃。
    """
    reasons = []
    if not env:
        return False, ["空信号"], []
    if env.get("schema") != SCHEMA:
        reasons.append("schema不符(%s)" % env.get("schema"))
    if str(env.get("trade_date") or "") != str(today):
        reasons.append("日期不符(%s≠%s)" % (env.get("trade_date"), today))
    if str(env.get("account_id") or "") != str(account_id):
        reasons.append("账号不符(%s≠%s)" % (env.get("account_id"), account_id))
    try:
        age = int(now_ts) - int(env.get("served_ts") or 0)
    except Exception:
        age = 10 ** 9
    if age < -120:
        reasons.append("时间戳在未来(%ds)" % age)
    elif age > max_age_s:
        reasons.append("信号过期(%ds>%ds)" % (age, max_age_s))
    sid = str(env.get("signal_id") or "")
    if not sid:
        reasons.append("缺 signal_id")
    elif applied_ids and sid in applied_ids:
        reasons.append("已执行过(%s)" % sid)

    raw_orders = env.get("orders")
    if not isinstance(raw_orders, list) or not raw_orders:
        reasons.append("订单为空")
        raw_orders = []

    orders = []
    seen = set()
    for idx, o in enumerate(raw_orders):
        if not isinstance(o, dict):
            reasons.append("第%d条不是对象" % (idx + 1))
            continue
        act = str(o.get("action") or "").upper()
        code = str(o.get("code") or "")
        try:
            vol = int(o.get("vol") or 0)
        except Exception:
            vol = 0
        try:
            price = float(o.get("price") or 0.0)
        except Exception:
            price = -1.0
        if act not in _ACTIONS:
            reasons.append("第%d条动作非法(%s)" % (idx + 1, act))
        if not _CODE_RE.match(code):
            reasons.append("第%d条代码非法(%s)" % (idx + 1, code))
        if vol <= 0 or vol % 100 != 0:
            reasons.append("第%d条股数非法(%d)" % (idx + 1, vol))
        if price < 0:
            reasons.append("第%d条价格非法(%s)" % (idx + 1, price))
        key = (act, code)
        if key in seen:
            reasons.append("第%d条重复(%s %s)" % (idx + 1, act, code))
        seen.add(key)
        orders.append({
            "action": act,
            "code": code,
            "vol": vol,
            "price": price,
            "reason": str(o.get("reason") or ""),
            "strategy_order_id": str(o.get("strategy_order_id") or ""),
        })
    return (len(reasons) == 0), reasons, orders


def already_applied(signal_id, today_orders_remarks):
    """跨重启去重：从当日委托的 remark 里找 signal_id。

    `today_orders_remarks` 由调用方从 get_trade_detail_data(..., 'order') 收集
    （G2 生产里的 remark 约定就是以 signal_id 打头）。这样「内存丢了 / 进程重启了」
    也不会重复下单——账户委托才是真相源。
    """
    if not signal_id:
        return False
    for remark in today_orders_remarks or []:
        if str(remark).find(signal_id) >= 0:
            return True
    return False


def describe(env, ok, reasons, orders):
    """一行可 grep 的日志串（写进 FormulaOutput，供沙箱外旁路采集）。"""
    sid = (env or {}).get("signal_id") or "-"
    head = "[P16SIG][%s] sid=%s n=%d" % ("OK" if ok else "REJECT", sid, len(orders))
    if ok:
        legs = []
        for o in orders[:12]:
            legs.append("%s %s %d@%.2f" % (o["action"], o["code"], o["vol"], o["price"]))
        return head + " | " + "; ".join(legs)
    return head + " | " + "; ".join(reasons)
# ==== end vendor ====
