# -*- coding: utf-8 -*-
"""P19 可转债验证单：仅撤单 + 查询诊断（绝不下新单）。

背景：2026-12-01 09:30:30 / 09:36:18 沙箱 70180771 已真实报出两张
SZ127082 买入 10 张 @99.23 的验证单（sys 1186 / 3068），但策略内
get_trade_detail_data 查不到，导致探针未采纳也未撤单。本脚本只做：

  1) 打印 BUILD_TAG 与 QMT 时钟来源；
  2) 用 stock/STOCK、全局函数/上下文方法四种组合查询当日委托，
     逐字段 dump，定位过滤失败原因；
  3) 按 sysid 直接调用官方 can_cancel_order() + cancel() 撤销两张挂单；
  4) 轮询到终态（53/54/56/57）或超时后 DONE。

注意：本脚本不调用 passorder()（构建器仅要求文档里出现该关键字），
不读写任何本地文件，全部留痕走 FormulaOutput 日志。
"""

import time

BUILD_TAG = "__BUILD_TAG__"
ACCOUNT_ID = "70180771"
TARGET_SYSIDS = ("1186", "3068")
TERMINAL_STATUS = (53, 54, 56, 57)
POLL_TIMEOUT_SEC = 90.0
POLL_EVERY_SEC = 5.0

_T0 = 0.0
_LAST_POLL = 0.0
_DONE = False


def _log(text):
    try:
        print("[P19CBX] %s" % text)
    except Exception:
        pass


def _attr(obj, names, default=""):
    for name in names:
        try:
            value = getattr(obj, name)
        except Exception:
            continue
        if value is not None:
            return value
    return default


def _sid_of(order):
    return str(_attr(order, ["m_strOrderSysID", "m_strSysid", "m_strSysID"], "") or "").strip()


def _status_of(order):
    try:
        return int(_attr(order, ["m_nOrderStatus", "m_nStatus"], -1))
    except (TypeError, ValueError):
        return -1


def _clock(C):
    for name in ("get_current_time", "get_tick_timetag"):
        fn = getattr(C, name, None)
        if fn is None:
            continue
        try:
            value = fn()
        except Exception:
            continue
        _log("CLOCK_SRC=%s clock=%s" % (name, value))
        return
    _log("CLOCK_SRC=none action_clock=time.time")


def _queries(C):
    result = {}
    for label, acct_type in (("lower", "stock"), ("upper", "STOCK")):
        try:
            data = get_trade_detail_data(ACCOUNT_ID, acct_type, "order")
            result["global_" + label] = list(data or [])
        except Exception as exc:
            result["global_" + label] = "ERR:%s" % exc
    fn = getattr(C, "get_trade_detail_data", None)
    if fn is None:
        result["ctx"] = "ABSENT"
    else:
        for label, acct_type in (("lower", "stock"), ("upper", "STOCK")):
            try:
                data = fn(ACCOUNT_ID, acct_type, "order")
                result["ctx_" + label] = list(data or [])
            except Exception as exc:
                result["ctx_" + label] = "ERR:%s" % exc
    return result


def _dump(label, rows):
    if isinstance(rows, str):
        _log("Q_%s %s" % (label, rows))
        return
    _log("Q_%s n=%d" % (label, len(rows)))
    for index, order in enumerate(rows[:5]):
        try:
            raw = repr(order)
        except Exception:
            raw = "<repr failed>"
        _log("Q_%s[%d] code=%r remark=%r user=%r oid=%r oid2=%r sysid=%r "
             "status=%r vol=%r traded=%r raw=%s"
             % (label, index,
                _attr(order, ["m_strInstrumentID", "m_strStockCode", "m_strSecurityCode"]),
                _attr(order, ["m_strRemark", "m_strRemarkInfo"]),
                _attr(order, ["m_strUserOrderId", "m_strUserOrderID"]),
                _attr(order, ["m_nOrderID", "m_strOrderID", "m_strOrderId"]),
                _attr(order, ["m_strOrderRef", "m_nOrderRef"]),
                _sid_of(order), _status_of(order),
                _attr(order, ["m_nVolume", "m_nOrderVolume"]),
                _attr(order, ["m_nVolumeTraded", "m_nTradedVolume"]),
                raw[:900]))


def _cancel_one(C, sysid):
    for acct_type in ("stock", "STOCK"):
        try:
            can = can_cancel_order(sysid, ACCOUNT_ID, acct_type)
        except Exception as exc:
            can = "ERR:%s" % exc
        _log("CANCEL_PRECHECK sysid=%s type=%s can=%s" % (sysid, acct_type, can))
        try:
            ret = cancel(sysid, ACCOUNT_ID, acct_type, C)
        except Exception as exc:
            ret = "ERR:%s" % exc
        _log("CANCEL_SENT sysid=%s type=%s ret=%s" % (sysid, acct_type, ret))
        ret_text = str(ret)
        if not ret_text.startswith("ERR") and not (ret is False):
            return


def _scan(C):
    found = {}
    for label, rows in _queries(C).items():
        if isinstance(rows, str):
            continue
        for order in rows:
            sysid = _sid_of(order)
            if sysid in TARGET_SYSIDS and sysid not in found:
                found[sysid] = (label, _status_of(order),
                                _attr(order, ["m_nVolumeTraded", "m_nTradedVolume"]))
    return found


def init(C):
    global _T0
    _T0 = time.time()
    _log("INIT BUILD_TAG=%s account=%s targets=%s"
         % (BUILD_TAG, ACCOUNT_ID, ",".join(TARGET_SYSIDS)))
    _clock(C)
    for label, rows in _queries(C).items():
        _dump(label, rows)
    for sysid in TARGET_SYSIDS:
        _cancel_one(C, sysid)
    _log("CANCEL_STAGE started timeout=%.0fs" % POLL_TIMEOUT_SEC)


def handlebar(C):
    global _LAST_POLL, _DONE
    if _DONE:
        return
    now = time.time()
    if now - _LAST_POLL < POLL_EVERY_SEC:
        return
    _LAST_POLL = now
    found = _scan(C)
    _log("POLL t=%.1fs found=%s"
         % (now - _T0,
            " ".join("%s:%s/%s/%s" % (k, v[0], v[1], v[2])
                     for k, v in sorted(found.items())) or "-"))
    if len(found) == len(TARGET_SYSIDS) and all(
            found[sysid][1] in TERMINAL_STATUS for sysid in TARGET_SYSIDS):
        _DONE = True
        _log("DONE reason=all_terminal status=%s"
             % " ".join("%s:%s" % (k, found[k][1]) for k in sorted(found)))
        return
    if now - _T0 >= POLL_TIMEOUT_SEC:
        _DONE = True
        _log("DONE reason=poll_timeout found=%s (check XtClient log)"
             % (" ".join(sorted(found)) or "-"))
