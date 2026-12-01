# -*- coding: utf-8 -*-
"""P19 可转债双低 - QMT 模拟盘转债委托链路验证单（单文件策略）。

目的：在沙箱客户端（账号 70180771）验证
    passorder 委托 -> get_trade_detail_data 反查 -> can_cancel_order/cancel 撤单
     -> 终态确认 -> 成交明细核对
全链路。只做一次，只在 TEST_DATE 的交易时段动作，其余日期/时段直接返回。

安全设计：
  * 硬编码账号 70180771；账号不符拒绝下单。
  * 买价 = 前收 * 0.81（约 -19%），始终在 -20% 跌停价之上且远离市价，
    正常行情下不可能成交；仅用于验证委托/撤单链路。
  * 数量 10 张（1 手），即使极端成交也只损失最小金额。
  * 不做任何文件 IO（沙箱文件 IO 不可依赖），状态只存内存。
  * 下单后最多等 ORDER_WAIT_SEC 查到委托号，再撤单；撤单后等
    CANCEL_WAIT_SEC 确认终态。全程 print 到 FormulaOutput 日志。

本文件由 build_p19_cb_order_probe.py 构建为 GBK 产物；
BUILD_TAG 由构建器注入，源码中只保留占位符。
"""
import time

BUILD_TAG = "__BUILD_TAG__"

ACCOUNT_ID = "70180771"
TEST_DATE = "20261201"
PRIMARY_CODE = "127082.SZ"
FALLBACK_CODES = ["123157.SZ", "123176.SZ", "118058.SH", "111024.SH"]
VOLUME = 10
REMARK = "P19CB_20261201"
USER_ORDER_ID = "P19CB02"
PRICE_RATIO = 0.81

# 2026-11-30 收盘价兜底（tick 不可用时使用）；买价 = round(pre * 0.81, 2)
STATIC_PRE_CLOSE = {
    "127082.SZ": 122.500,
    "123157.SZ": 160.200,
    "123176.SZ": 232.600,
    "118058.SH": 236.171,
    "111024.SH": 201.430,
}

ORDER_WAIT_SEC = 20.0
NO_ORDER_GIVEUP_SEC = 90.0
CANCEL_WAIT_SEC = 60.0
# 行情时钟落后本地时钟超过该阈值（秒）视为停更，改用本地时间。
STALE_TOLERANCE_SEC = 300
ACTIVE_STATUS = (48, 49, 50, 51, 52, 55)
TERMINAL_STATUS = (53, 54, 56, 57)
STATUS_NAME = {
    48: "UNREPORTED",
    49: "WAIT_REPORT",
    50: "REPORTED",
    51: "WAIT_CANCEL",
    52: "PART_CANCEL",
    53: "CANCELED",
    54: "PART_CANCELED",
    55: "PART_FILLED",
    56: "FILLED",
    57: "REJECTED",
}


def _log(msg):
    try:
        print("[P19CB] " + str(msg))
    except Exception:
        pass


def _norm(code):
    # QMT order details often return the bare 6-digit code (e.g. "127082")
    # while passorder takes the suffixed form ("127082.SZ").
    text = str(code or "").replace(".", "").strip().upper()
    return text[:6] if len(text) >= 6 else text


def _attr(obj, names, default=None):
    for name in names:
        try:
            value = getattr(obj, name, None)
        except Exception:
            value = None
        if value is not None:
            return value
    return default


def _status_of(order):
    try:
        return int(_attr(order, ["m_nOrderStatus", "m_nStatus"], -1))
    except (TypeError, ValueError):
        return -1


def _traded_of(order):
    try:
        return int(_attr(order, ["m_nVolumeTraded", "m_nTradedVolume"], 0) or 0)
    except (TypeError, ValueError):
        return 0


def _volume_of(order):
    try:
        return int(_attr(order, [
            "m_nVolumeTotalOriginal", "m_nVolume", "m_nOrderVolume",
        ], 0) or 0)
    except (TypeError, ValueError):
        return 0


def _remark_of(order):
    return str(_attr(order, ["m_strRemark", "m_strRemarkInfo"], "") or "").strip()


def _oid_of(order):
    return str(_attr(order, [
        "m_nOrderID", "m_strOrderID", "m_strOrderId",
        "m_strOrderRef", "m_nOrderRef",
    ], "") or "").strip()


def _sysid_of(order):
    return str(_attr(order, ["m_strOrderSysID", "m_strSysid", "m_strSysID"], "") or "").strip()


def _code_of(order):
    return str(_attr(order, ["m_strInstrumentID", "m_strStockCode"], "") or "").strip()


def _cancel_id(order):
    return _sysid_of(order) or _oid_of(order)


def _is_ours(order, code):
    if _norm(_code_of(order)) != _norm(code):
        return False
    remark = _remark_of(order)
    user_id = str(_attr(order, ["m_strUserOrderId", "m_strUserOrderID"], "") or "").strip()
    # 沙箱 QMT 的 m_strRemark 可能在 strategyName 前后附加内容；
    # 生产 G2I 同样用包含匹配，避免因展示字段差异漏认自己的委托。
    # 2026-12-01 沙箱实测：passorder 的 userOrderId 落在 m_strRemark
    # （本单为 P19CB01/P19CB02），m_strUserOrderId 为空；两处都要认。
    return (REMARK in remark or USER_ORDER_ID in remark
            or user_id == USER_ORDER_ID)


def _parse_clock(value):
    """QMT 时间值 -> (y, m, d, H, M, S)；无法解析返回 None。

    兼容 struct_time / datetime / epoch（秒、毫秒、微秒）/ 14 位时间串。
    沙箱 3.12 宿主 __PyContext 的 get_tick_timetag / get_bar_timetag 返回
    毫秒时间戳（2026-12-01 实测），必须按量级归一，否则 localtime 溢出。
    """
    if value is None:
        return None
    try:
        if hasattr(value, "tm_year"):
            return (int(value.tm_year), int(value.tm_mon), int(value.tm_mday),
                    int(value.tm_hour), int(value.tm_min), int(value.tm_sec))
        if hasattr(value, "year") and hasattr(value, "hour"):
            return (int(value.year), int(value.month), int(value.day),
                    int(value.hour), int(value.minute), int(value.second))
        if isinstance(value, str):
            digits = "".join(ch for ch in value.strip() if ch.isdigit())
            if len(digits) >= 14:
                return (int(digits[0:4]), int(digits[4:6]), int(digits[6:8]),
                        int(digits[8:10]), int(digits[10:12]), int(digits[12:14]))
            return None
        if isinstance(value, bool):
            return None
        stamp = float(value)
        if stamp <= 0:
            return None
        # 14 位纯数字是 yyyymmddHHMMSS（如 20261201093100），必须先按
        # 日历串解析；否则会被当成微秒时间戳除以 1e6，落到 1976 年。
        if 19000101000000 <= stamp <= 21001231235959:
            digits = "%014d" % int(stamp)
            return (int(digits[0:4]), int(digits[4:6]), int(digits[6:8]),
                    int(digits[8:10]), int(digits[10:12]), int(digits[12:14]))
        if stamp > 1e14:
            stamp /= 1e6
        elif stamp > 1e11:
            stamp /= 1e3
        local = time.localtime(stamp)
        return (int(local.tm_year), int(local.tm_mon), int(local.tm_mday),
                int(local.tm_hour), int(local.tm_min), int(local.tm_sec))
    except Exception:
        return None


def _fmt_clock(clock):
    if not clock:
        return "-"
    return "%04d%02d%02d-%02d%02d%02d" % clock


class Probe(object):
    """单次委托验证状态机；QMT 每个 handlebar 调一次 step()。"""

    def __init__(self, now_fn=None):
        self._now = now_fn or time.time
        self.stage = "WAIT"
        self.done = False
        self.code = ""
        self.price = 0.0
        self.t_order = 0.0
        self.t_cancel = 0.0
        self.oid = ""
        self.sysid = ""
        self.passorder_ret = None
        self.last_status = None
        self.cancel_ret = None
        self.can_cancel = None
        self.traded = 0
        self._src = ""
        self._src_notes = []
        self._last_full_probe = 0.0
        self._window_logged = False
        self._pick_fail_ts = 0.0
        self._pick_notes = []
        self._diag_done = False

    @staticmethod
    def _barpos(C):
        try:
            value = getattr(C, "barpos", None)
            if callable(value):
                value = value()
            return value
        except Exception:
            return None

    def _note(self, text):
        if len(self._src_notes) < 12 and text not in self._src_notes:
            self._src_notes.append(text)

    def _cheap_clock(self, C):
        # 沙箱 3.12 宿主 __PyContext 没有 get_current_time（2026-12-01 实测）；
        # get_tick_timetag / get_bar_timetag 返回毫秒时间戳，需 _parse_clock 归一。
        getters = (
            ("get_current_time", ()),
            ("get_tick_timetag", ()),
            ("get_bar_timetag", (self._barpos(C),)),
        )
        for name, args in getters:
            getter = getattr(C, name, None)
            if not callable(getter):
                self._note("%s=absent" % name)
                continue
            try:
                value = getter(*args)
            except Exception as exc:
                self._note("%s=err(%s)" % (name, exc))
                continue
            parsed = _parse_clock(value)
            if parsed:
                return name, parsed
            self._note("%s=bad(%r)" % (name, value))
        return "", None

    def _full_clock(self, C):
        """重量级兜底：tick 快照 / tick K 线索引；最多每 60 秒探一次，防刷屏。"""
        now = self._now()
        if now - self._last_full_probe < 60.0:
            return "", None
        self._last_full_probe = now
        code = self.code or PRIMARY_CODE
        info = self._tick(C, code)
        for key in ("time", "timetag", "stime"):
            parsed = _parse_clock(info.get(key))
            if parsed:
                return "full_tick.%s" % key, parsed
        try:
            md = C.get_market_data_ex(["open"], [code], period="tick", count=1)
            frame = md.get(code) if isinstance(md, dict) else None
            index = list(frame.index) if frame is not None and len(frame) else []
            if index:
                parsed = _parse_clock(index[-1])
                if parsed:
                    return "md_tick_index", parsed
        except Exception as exc:
            self._note("md_tick=err(%s)" % exc)
        return "", None

    def _clock(self, C):
        """返回 (clock, source)。优先 QMT 行情时间；全不可用时本地时间兜底并留痕。"""
        source, clock = self._cheap_clock(C)
        if not clock:
            source, clock = self._full_clock(C)
        local = self._local_clock()
        if clock and local and self._stale(clock, local):
            # 沙箱 3.12 宿主盘前 get_tick_timetag 停在上一交易日 15:00:06
            # （2026-12-01 实测）；开盘后若仍不推进，用本地时间行动，
            # 但源标签保留 stale 现场，报告可见。
            source = "local(stale:%s@%s)" % (source, _fmt_clock(clock))
            clock = local
        if not clock:
            if not local:
                return None, "none"
            clock, source = local, "local"
        if source != self._src:
            self._src = source
            _log("CLOCK_SRC=%s clock=%s notes=%s"
                 % (source, _fmt_clock(clock), " | ".join(self._src_notes)[:360]))
        return clock, source

    def _local_clock(self):
        try:
            local = time.localtime()
            return (local.tm_year, local.tm_mon, local.tm_mday,
                    local.tm_hour, local.tm_min, local.tm_sec)
        except Exception:
            return None

    def _stale(self, market, local):
        """行情时钟是否停更。只在本地日期 == TEST_DATE 时允许覆盖。"""
        market_date = "%04d%02d%02d" % market[:3]
        local_date = "%04d%02d%02d" % local[:3]
        if local_date != TEST_DATE:
            return False
        if market_date < TEST_DATE:
            return True
        if market_date == TEST_DATE:
            m_sec = market[3] * 3600 + market[4] * 60 + market[5]
            l_sec = local[3] * 3600 + local[4] * 60 + local[5]
            return l_sec - m_sec > STALE_TOLERANCE_SEC
        return False

    def _in_window(self, C):
        clock, source = self._clock(C)
        if clock is None:
            return False
        # 双保险：本地日期不是 TEST_DATE 时绝不动作，防止行情时间停更
        # 在 TEST_DATE 盘中造成隔日误触发。
        local = self._local_clock()
        if not local or "%04d%02d%02d" % local[:3] != TEST_DATE:
            return False
        year, month, day, hour, minute, second = clock
        date_text = "%04d%02d%02d" % (year, month, day)
        if date_text != TEST_DATE:
            return False
        seconds = hour * 3600 + minute * 60 + second
        in_window = (9 * 3600 + 30 * 60 + 30 <= seconds <= 11 * 3600 + 30 * 60) or \
                    (13 * 3600 <= seconds <= 14 * 3600 + 57 * 60)
        if in_window and not self._window_logged:
            self._window_logged = True
            _log("WINDOW_OPEN clock=%s src=%s" % (_fmt_clock(clock), source))
        return in_window

    def diag(self, C):
        """部署后首帧打印一次上下文能力，供报告留证。"""
        if self._diag_done:
            return
        self._diag_done = True
        try:
            _log("DIAG type=%s barpos=%r period=%r"
                 % (type(C), self._barpos(C), getattr(C, "period", None)))
        except Exception as exc:
            _log("DIAG ctx_err=%s" % exc)
        try:
            names = [name for name in dir(C)
                     if any(key in name.lower() for key in ("time", "date", "tick", "bar"))]
            _log("DIAG attrs=%s" % ",".join(sorted(names)[:48]))
        except Exception as exc:
            _log("DIAG attrs_err=%s" % exc)
        clock, source = self._clock(C)
        _log("DIAG clock_src=%s clock=%s" % (source, _fmt_clock(clock)))
        info = self._tick(C, PRIMARY_CODE)
        _log("DIAG tick_n=%d keys=%s"
             % (len(info), ",".join(sorted(list(info.keys()))[:24])))
        _log("DIAG tick time=%r timetag=%r stime=%r lastPrice=%r lastClose=%r stockStatus=%r"
             % (info.get("time"), info.get("timetag"), info.get("stime"),
                info.get("lastPrice"), info.get("lastClose"), info.get("stockStatus")))

    def _tick(self, C, code):
        try:
            data = C.get_full_tick([code])
        except Exception as exc:
            _log("TICK_ERR code=%s err=%s" % (code, exc))
            return {}
        if not isinstance(data, dict):
            return {}
        if code in data:
            return data.get(code) or {}
        for key in data:
            if _norm(key) == _norm(code):
                return data.get(key) or {}
        return {}

    def _pre_close(self, info, code):
        for name in ("lastClose", "preClose", "pre_close"):
            try:
                value = float(info.get(name) or 0.0)
            except (TypeError, ValueError, AttributeError):
                value = 0.0
            if value > 0:
                return value
        return float(STATIC_PRE_CLOSE.get(code, 0.0))

    def _choose(self, C):
        for code in [PRIMARY_CODE] + list(FALLBACK_CODES):
            info = self._tick(C, code)
            if not info:
                self._pick_note("PICK_SKIP code=%s reason=no_tick" % code)
                continue
            try:
                stock_status = int(info.get("stockStatus") or 0)
            except (TypeError, ValueError):
                stock_status = 0
            if stock_status == 1:
                self._pick_note("PICK_SKIP code=%s reason=suspended status=%s"
                                % (code, stock_status))
                continue
            pre = self._pre_close(info, code)
            if pre <= 0:
                self._pick_note("PICK_SKIP code=%s reason=no_pre_close" % code)
                continue
            try:
                last = float(info.get("lastPrice") or 0.0)
            except (TypeError, ValueError):
                last = 0.0
            price = round(pre * PRICE_RATIO, 2)
            floor_price = round(pre * 0.8 + 0.01, 2)
            if price < floor_price:
                price = floor_price
            if last > 0 and price >= last:
                self._pick_note("PICK_SKIP code=%s reason=would_be_marketable "
                                "last=%.3f price=%.2f" % (code, last, price))
                continue
            self.code = code
            self.price = price
            _log("PICK code=%s pre_close=%.3f price=%.2f last=%.3f status=%s ratio=%.2f"
                 % (code, pre, price, last, stock_status, PRICE_RATIO))
            return True
        return False

    def _pick_note(self, text):
        if text in self._pick_notes:
            return
        self._pick_notes.append(text)
        if len(self._pick_notes) <= 10:
            _log(text)

    def _orders(self, C):
        try:
            return list(get_trade_detail_data(ACCOUNT_ID, "stock", "order") or [])
        except Exception as exc:
            _log("QUERY_ERR err=%s" % exc)
            return []

    def _ours(self, C):
        return [order for order in self._orders(C) if _is_ours(order, self.code)]

    def _adopt(self, order):
        self.oid = _oid_of(order) or self.oid
        self.sysid = _sysid_of(order) or self.sysid
        self.traded = _traded_of(order)
        self.last_status = _status_of(order)

    def _log_query(self, order, tag="QUERY"):
        self._adopt(order)
        _log("%s code=%s oid=%s sysid=%s status=%s(%s) traded=%d/%d remark=%s"
             % (tag, _code_of(order), self.oid or "-", self.sysid or "-",
                self.last_status, STATUS_NAME.get(self.last_status, "?"),
                _traded_of(order), _volume_of(order), _remark_of(order)))

    def _check_preexisting(self, C):
        if not getattr(self, "_scan_logged", False):
            self._scan_logged = True
            _log("PREEXIST_SCAN total=%d" % len(self._orders(C)))
        orders = self._ours(C)
        if not orders:
            return False
        order = orders[-1]
        self._log_query(order, "PREEXIST")
        status = _status_of(order)
        if status in TERMINAL_STATUS:
            self.stage = "DONE"
            self.done = True
            _log("DONE reason=preexisting_terminal status=%s(%s) traded=%d"
                 % (status, STATUS_NAME.get(status, "?"), _traded_of(order)))
            return True
        self.stage = "ORDERED"
        self.t_order = self._now()
        _log("ADOPT oid=%s sysid=%s (no re-order, cancel in %ds)"
             % (self.oid or "-", self.sysid or "-", int(ORDER_WAIT_SEC)))
        return True

    def _place(self, C):
        if ACCOUNT_ID != "70180771":
            _log("ABORT account_guard=%s" % ACCOUNT_ID)
            self.stage = "DONE"
            self.done = True
            return
        try:
            self.passorder_ret = passorder(
                23, 1101, ACCOUNT_ID, self.code, 11, self.price, VOLUME,
                REMARK, 2, USER_ORDER_ID, C,
            )
            _log("ORDER code=%s price=%.2f vol=%d ret=%s"
                 % (self.code, self.price, VOLUME, self.passorder_ret))
        except Exception as exc:
            _log("ORDER_ERR code=%s err=%s" % (self.code, exc))
            self.stage = "DONE"
            self.done = True
            return
        self.stage = "ORDERED"
        self.t_order = self._now()

    def _poll(self, C):
        orders = self._ours(C)
        if not orders:
            return None
        order = orders[-1]
        self._log_query(order)
        return order

    def _cancel(self, C):
        cid = self.sysid or self.oid
        if not cid:
            _log("CANCEL_SKIP reason=no_order_id")
            return
        try:
            self.can_cancel = can_cancel_order(cid, ACCOUNT_ID, "stock")
        except Exception as exc:
            self.can_cancel = "ERR:%s" % exc
        _log("CANCEL_PRECHECK oid=%s can=%s" % (cid, self.can_cancel))
        try:
            self.cancel_ret = cancel(cid, ACCOUNT_ID, "stock", C)
            _log("CANCEL_SENT oid=%s ret=%s (delivered only; wait for terminal)"
                 % (cid, self.cancel_ret))
        except Exception as exc:
            self.cancel_ret = "ERR:%s" % exc
            _log("CANCEL_ERR oid=%s err=%s" % (cid, exc))
        self.stage = "CANCEL_SENT"
        self.t_cancel = self._now()

    def _finish(self, C, reason):
        deals = []
        try:
            deals = list(get_trade_detail_data(ACCOUNT_ID, "stock", "deal") or [])
        except Exception as exc:
            _log("DEAL_QUERY_ERR err=%s" % exc)
        ours = [deal for deal in deals if _is_ours(deal, self.code)]
        qty = 0
        amount = 0.0
        for deal in ours:
            try:
                volume = int(_attr(
                    deal, ["m_nVolume", "m_nVolumeTraded", "m_nDealVolume"], 0) or 0)
                price = float(_attr(deal, ["m_dPrice", "m_dDealPrice"], 0.0) or 0.0)
            except (TypeError, ValueError):
                volume, price = 0, 0.0
            qty += volume
            amount += price * volume
        _log("DEAL n=%d qty=%d amount=%.2f" % (len(ours), qty, amount))
        _log("FINAL reason=%s code=%s oid=%s sysid=%s status=%s(%s) traded=%d "
             "passorder_ret=%s can_cancel=%s cancel_ret=%s"
             % (reason, self.code, self.oid or "-", self.sysid or "-",
                self.last_status, STATUS_NAME.get(self.last_status, "?"),
                self.traded, self.passorder_ret, self.can_cancel, self.cancel_ret))
        self.stage = "DONE"
        self.done = True
        _log("DONE")

    def step(self, C):
        if self.done:
            return
        if not self._in_window(C):
            return
        now = self._now()
        if self.stage == "WAIT":
            if not self.code and not self._choose(C):
                # 开盘首帧 tick 可能尚未就绪；保持 WAIT 重试，最多每分钟留一行。
                if now - self._pick_fail_ts >= 60.0:
                    self._pick_fail_ts = now
                    _log("PICK_FAIL codes=%s notes=%s"
                         % (",".join([PRIMARY_CODE] + list(FALLBACK_CODES)),
                            " | ".join(self._pick_notes[-8:])))
                return
            if self._check_preexisting(C):
                return
            self._place(C)
            return
        if self.stage == "ORDERED":
            order = self._poll(C)
            if order is not None and _status_of(order) in TERMINAL_STATUS:
                self._finish(C, "terminal_before_cancel")
                return
            if self.oid or self.sysid:
                if now - self.t_order >= ORDER_WAIT_SEC:
                    self._cancel(C)
                return
            if now - self.t_order >= NO_ORDER_GIVEUP_SEC:
                self._finish(C, "no_order_found")
            return
        if self.stage == "CANCEL_SENT":
            order = self._poll(C)
            if order is not None and _status_of(order) in TERMINAL_STATUS:
                self._finish(C, "cancel_confirmed")
                return
            if now - self.t_cancel >= CANCEL_WAIT_SEC:
                self._finish(C, "cancel_unconfirmed")
            return


PROBE = Probe()


def init(C):
    _log("INIT BUILD_TAG=%s account=%s test_date=%s primary=%s volume=%d remark=%s"
         % (BUILD_TAG, ACCOUNT_ID, TEST_DATE, PRIMARY_CODE, VOLUME, REMARK))
    _log("INIT fallback=%s price_ratio=%.2f"
         % (",".join(FALLBACK_CODES), PRICE_RATIO))
    try:
        PROBE.diag(C)
    except Exception as exc:
        _log("DIAG_ERR err=%s" % exc)


def handlebar(C):
    try:
        PROBE.diag(C)
        PROBE.step(C)
    except Exception as exc:
        _log("STEP_ERR err=%s" % exc)
