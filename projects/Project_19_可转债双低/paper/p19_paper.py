# -*- coding: utf-8 -*-
"""Project_19 可转债双低 - 10 万模拟盘前向引擎（不接实盘下单）。

口径（镜像定稿 `research/cb_double_low.py` 的 loose_call 月频 top20）：
  universe : cb_type=="CB" / vol>0 / close>0 / 正股 close>0 / is_st==0 /
             issue_rating ∈ {AA-,AA,AA+,AAA} / maturity_date >= T+183d /
             cb_over_rate ∈ [-50,500] / 未退市 / 已上市 / 未公告实施强赎
  score    : double_low = close + 1.0 * cb_over_rate
  signal   : 每月最后一个交易日收盘选 top20
  exec     : 次一交易日 **open** 等权建仓；单票目标 = NAV_open / 20；
             转债一手 = 10 张，向下取整到 10 张（不足一手不买）
  cost     : 单边 0.0002（万 2，无印花税）
  nav      : cash + Σ(qty × 当日 close)；停牌沿用上一有效 close（state 内 last_close）
  事件腿   : 强赎/到期赎回**公告次一交易日开盘卖出**（定稿报告的表述规则；
             定稿回测代码只做“不再买入”，未实现事件卖出 —— 差异见报告）

与定稿回测的已知差异（报告里逐条列）：
1. 定稿回测零股/权重制、无整手约束；本引擎按 10 张整手下单。
2. 定稿回测无事件卖出腿；本引擎有（task 要求）。
3. 定稿回测成本按权重变动计；本引擎按实际成交额计。
4. 定稿回测的 universe 用离线 cb_list/cb_call；本引擎用 paper/data 刷新快照，
   强赎事件以 cb_call 为主源（与定稿一致），astock/东财只补 cb_call 未覆盖的券。

用法：
  python paper/p19_paper.py seed --date 20261130 --nav 100000
  python paper/p19_paper.py run  --date 20261201
  python paper/p19_paper.py status
  python paper/p19_paper.py replay --start 20190102 --end 20261130 \
      --out paper/replay/loose_call --event-sell off
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

PAPER_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(PAPER_DIR)
DEFAULT_DATA_DIR = os.path.join(PAPER_DIR, "data")
DEFAULT_STATE = os.path.join(PAPER_DIR, "state", "paper_state.json")
DEFAULT_LEDGER = os.path.join(PAPER_DIR, "ledger")
DEFAULT_SIGNALS = os.path.join(PAPER_DIR, "signals")

PAPER_SCHEMA = "p19.paper.v1"
INITIAL_NAV = 100000.0
TOPN = 20
COST = 0.0002
LOT = 10
RATING_OK = frozenset({"AA-", "AA", "AA+", "AAA"})
MIN_REMAIN_DAYS = 183
PREM_MIN = -50.0
PREM_MAX = 500.0

TRADE_FIELDS = (
    "date,ts_code,side,qty,price,amount,fee,reason,signal_date,nav_after"
)
NAV_FIELDS = "date,nav,cash,market_value,n_positions,note"
SIGNAL_FIELDS = (
    "rank,ts_code,bond_short_name,close,cb_over_rate,double_low,"
    "target_weight,target_qty,target_notional"
)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def d8(value) -> str:
    """任意日期表示 -> 'YYYYMMDD'；空值返回空串。"""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    if not text or text.lower() in ("nan", "nat", "none"):
        return ""
    if " " in text:
        text = text.split(" ")[0]
    if "." in text:
        text = text.split(".")[0]
    return text.replace("-", "").replace("/", "")


def add_days(day: str, days: int) -> str:
    try:
        base = datetime.strptime(d8(day), "%Y%m%d")
    except ValueError:
        return ""
    return (base + timedelta(days=days)).strftime("%Y%m%d")


def _round(value, digits=4) -> float:
    return float(round(float(value), digits))


def _ensure_dir(path: str) -> str:
    if path and not os.path.isdir(path):
        os.makedirs(path)
    return path


def _append_csv(path: str, header: str, rows: list[dict]) -> None:
    if not rows:
        return
    exists = os.path.exists(path) and os.path.getsize(path) > 0
    _ensure_dir(os.path.dirname(path))
    frame = pd.DataFrame(rows)
    frame.to_csv(path, mode="a", header=not exists, index=False, encoding="utf-8")


# ---------------------------------------------------------------------------
# 数据层
# ---------------------------------------------------------------------------
class PaperData(object):
    """paper/data 快照的只读索引层。

    `frames` 用于单测注入内存快照（daily/basic/stock/events/calendar），
    避免测试依赖 pyarrow 与本地 D:/astock 数据包；生产路径仍走 parquet。
    """

    def __init__(self, data_dir: str = DEFAULT_DATA_DIR, frames: dict | None = None):
        self.data_dir = data_dir
        self._bars_cache: dict[str, pd.DataFrame] = {}
        if frames is None:
            self.daily = self._load_daily(os.path.join(data_dir, "cb_daily.parquet"))
            self.basic = self._load_basic(os.path.join(data_dir, "cb_basic.parquet"))
            self.stock = self._load_stock(os.path.join(data_dir, "stock_daily.parquet"))
            self.events = self._load_events(os.path.join(data_dir, "events.parquet"))
            cal = pd.read_parquet(os.path.join(data_dir, "trade_cal.parquet"))
        else:
            self.daily = self._prep_daily(frames["daily"])
            self.basic = self._prep_basic(frames["basic"])
            self.stock = self._prep_stock(frames["stock"])
            self.events = self._prep_events(frames.get("events"))
            cal = frames["calendar"]
        if not isinstance(cal, pd.DataFrame):
            cal = pd.DataFrame({"cal_date": list(cal)})
        self.calendar = sorted({d8(v) for v in cal["cal_date"].tolist() if d8(v)})
        self.cal_set = set(self.calendar)
        months: dict[str, str] = {}
        for day in self.calendar:
            months[day[:6]] = day
        self.month_end = set(months.values())
        self._day_index = {day: i for i, day in enumerate(self.calendar)}

    # -- 载入 ---------------------------------------------------------------
    @staticmethod
    def _prep_daily(frame: pd.DataFrame) -> pd.DataFrame:
        frame["trade_date"] = frame["trade_date"].map(d8)
        frame["ts_code"] = frame["ts_code"].astype(str)
        frame = frame[frame["trade_date"].ne("")]
        frame = frame.drop_duplicates(["trade_date", "ts_code"], keep="last")
        for col in ("open", "high", "low", "close", "pre_close", "vol", "amount",
                    "cb_over_rate", "bond_value", "cb_value"):
            if col in frame.columns:
                frame[col] = pd.to_numeric(frame[col], errors="coerce")
        frame = frame.set_index(["trade_date", "ts_code"]).sort_index()
        return frame

    @classmethod
    def _load_daily(cls, path: str) -> pd.DataFrame:
        return cls._prep_daily(pd.read_parquet(path))

    @staticmethod
    def _prep_basic(frame: pd.DataFrame) -> pd.DataFrame:
        frame["ts_code"] = frame["ts_code"].astype(str)
        for col in ("list_date", "delist_date", "maturity_date"):
            if col in frame.columns:
                frame[col] = frame[col].map(d8)
        frame = frame.drop_duplicates(["ts_code"], keep="last").set_index("ts_code")
        return frame

    @classmethod
    def _load_basic(cls, path: str) -> pd.DataFrame:
        return cls._prep_basic(pd.read_parquet(path))

    @staticmethod
    def _prep_stock(frame: pd.DataFrame) -> pd.DataFrame:
        frame["trade_date"] = frame["trade_date"].map(d8)
        frame["ts_code"] = frame["ts_code"].astype(str)
        frame = frame[frame["trade_date"].ne("")]
        frame = frame.drop_duplicates(["trade_date", "ts_code"], keep="last")
        for col in ("open", "close", "pre_close", "vol", "amount", "is_st"):
            if col in frame.columns:
                frame[col] = pd.to_numeric(frame[col], errors="coerce")
        return frame.set_index(["trade_date", "ts_code"]).sort_index()

    @classmethod
    def _load_stock(cls, path: str) -> pd.DataFrame:
        return cls._prep_stock(pd.read_parquet(path))

    @staticmethod
    def _prep_events(frame: pd.DataFrame | None) -> pd.Series:
        if frame is None or frame.empty:
            return pd.Series(dtype=object)
        frame["ts_code"] = frame["ts_code"].astype(str)
        frame["notice_date"] = frame["notice_date"].map(d8)
        frame = frame[frame["notice_date"].ne("")]
        return frame.groupby("ts_code")["notice_date"].min()

    @classmethod
    def _load_events(cls, path: str) -> pd.Series:
        if not os.path.exists(path):
            return pd.Series(dtype=object)
        return cls._prep_events(pd.read_parquet(path))

    # -- 查询 ---------------------------------------------------------------
    def is_trading_day(self, day: str) -> bool:
        return d8(day) in self.cal_set

    def next_trading_day(self, day: str) -> str:
        index = self._day_index.get(d8(day))
        if index is None or index + 1 >= len(self.calendar):
            return ""
        return self.calendar[index + 1]

    def prev_trading_day(self, day: str) -> str:
        index = self._day_index.get(d8(day))
        if index is None or index == 0:
            return ""
        return self.calendar[index - 1]

    def bars(self, day: str) -> pd.DataFrame:
        day = d8(day)
        cached = self._bars_cache.get(day)
        if cached is not None:
            return cached
        try:
            frame = self.daily.xs(day, level="trade_date")
        except KeyError:
            frame = pd.DataFrame()
        if len(self._bars_cache) >= 8:
            self._bars_cache.clear()
        self._bars_cache[day] = frame
        return frame

    def stock_bars(self, day: str) -> pd.DataFrame:
        day = d8(day)
        try:
            return self.stock.xs(day, level="trade_date")
        except KeyError:
            return pd.DataFrame()


# ---------------------------------------------------------------------------
# 选券（纯函数，便于离线回归）
# ---------------------------------------------------------------------------
def build_universe(day: str, data: PaperData, events: pd.Series | None = None,
                   rating_ok=RATING_OK, topn: int = TOPN) -> pd.DataFrame:
    """返回 signal 日 T 收盘的合格券并按 double_low 升序取 topn。"""
    day = d8(day)
    bars = data.bars(day)
    if bars.empty:
        return pd.DataFrame()
    bars = bars.copy()
    bars = bars[(bars["vol"].fillna(0.0) > 0) & (bars["close"].fillna(0.0) > 0)]
    if bars.empty:
        return pd.DataFrame()

    basic = data.basic
    for col in ("cb_type", "list_date", "delist_date", "maturity_date",
                "issue_rating", "stk_code", "bond_short_name"):
        if col in basic.columns:
            bars[col] = bars.index.map(basic[col])
        else:
            bars[col] = np.nan

    bars = bars[bars["cb_type"].astype(str) == "CB"]
    if bars.empty:
        return pd.DataFrame()

    stock = data.stock_bars(day)
    if stock.empty:
        return pd.DataFrame()
    stk_close = stock["close"] if "close" in stock.columns else pd.Series(dtype=float)
    stk_st = stock["is_st"] if "is_st" in stock.columns else pd.Series(dtype=float)
    bars["stk_close"] = bars["stk_code"].map(stk_close)
    bars["stk_st"] = bars["stk_code"].map(stk_st).fillna(1.0)

    prem = pd.to_numeric(bars["cb_over_rate"], errors="coerce")
    deadline = add_days(day, MIN_REMAIN_DAYS)
    # 注意 NaN：d8(NaN) 归一为 ""，先归一再判空，不能直接 `not value`（bool(nan)=True）。
    # 缺失口径对齐定稿：maturity 缺失按 99991231（放行）、list/delist 缺失按放行。
    remain_ok = bars["maturity_date"].map(
        lambda value: (d8(value) or "99991231") >= deadline
    )
    listed_ok = bars["list_date"].map(lambda value: d8(value) == "" or day >= d8(value))
    delist_ok = bars["delist_date"].map(lambda value: d8(value) == "" or day < d8(value))
    event_map = data.events if events is None else events
    notice = bars.index.map(lambda code: event_map.get(str(code), ""))
    notice_ok = [not n or day < str(n) for n in notice]

    keep = (
        bars["close"].notna()
        & bars["stk_close"].notna()
        & (bars["stk_close"].fillna(0.0) > 0)
        & (bars["stk_st"].fillna(1.0) == 0)
        & bars["issue_rating"].isin(rating_ok)
        & remain_ok
        & listed_ok
        & delist_ok
        & prems_ok(prem)
        & pd.Series(notice_ok, index=bars.index)
    )
    bars = bars[keep].copy()
    if bars.empty:
        return pd.DataFrame()
    bars["cb_over_rate"] = prem[keep]
    bars["double_low"] = bars["close"] + 1.0 * bars["cb_over_rate"]
    bars = bars.sort_values(["double_low", "ts_code"])
    return bars.head(topn)


def prems_ok(prem: pd.Series) -> pd.Series:
    return prem.notna() & (prem >= PREM_MIN) & (prem <= PREM_MAX)


# ---------------------------------------------------------------------------
# 账户引擎
# ---------------------------------------------------------------------------
class PaperEngine(object):
    """虚拟账户：state JSON + trades/nav CSV。"""

    def __init__(self, data: PaperData, state_path: str = DEFAULT_STATE,
                 ledger_dir: str = DEFAULT_LEDGER, signals_dir: str = DEFAULT_SIGNALS,
                 initial_nav: float = INITIAL_NAV, topn: int = TOPN,
                 cost: float = COST, event_sell: bool = True, verbose: bool = True):
        self.data = data
        self.state_path = state_path
        self.ledger_dir = ledger_dir
        self.signals_dir = signals_dir
        self.initial_nav = float(initial_nav)
        self.topn = int(topn)
        self.cost = float(cost)
        self.event_sell = bool(event_sell)
        self.verbose = bool(verbose)
        self.state = self._load_state()

    # -- state --------------------------------------------------------------
    def _load_state(self) -> dict:
        if os.path.exists(self.state_path):
            with open(self.state_path, "r", encoding="utf-8") as handle:
                state = json.load(handle)
            if state.get("schema") != PAPER_SCHEMA:
                raise RuntimeError("state schema 不符: %s" % state.get("schema"))
            return state
        return self.fresh_state()

    def fresh_state(self, inception: str = "") -> dict:
        return {
            "schema": PAPER_SCHEMA,
            "inception_date": d8(inception),
            "initial_nav": self.initial_nav,
            "last_date": "",
            "cash": float(self.initial_nav),
            "positions": {},
            "pending": None,
            "deferred_buys": [],
            "deferred_sells": [],
            "config": {
                "topn": self.topn,
                "cost": self.cost,
                "lot": LOT,
                "event_sell": self.event_sell,
                "score": "close + 1.0 * cb_over_rate",
            },
            "history": [],
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def save(self) -> None:
        _ensure_dir(os.path.dirname(self.state_path))
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self.state, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, self.state_path)

    # -- 账户查询 -----------------------------------------------------------
    def _price(self, code: str, day: str, field: str = "open"):
        bars = self.data.bars(day)
        if bars.empty or code not in bars.index:
            return None
        value = bars.at[code, field] if field in bars.columns else np.nan
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        if not np.isfinite(value) or value <= 0:
            return None
        return value

    def market_value(self, day: str, field: str = "close") -> float:
        total = 0.0
        for code, pos in self.state["positions"].items():
            price = self._price(code, day, field)
            if price is None:
                price = float(pos.get("last_close") or 0.0)
            total += int(pos.get("qty") or 0) * price
        return total

    def nav_at(self, day: str, field: str = "close") -> float:
        return float(self.state["cash"]) + self.market_value(day, field)

    # -- 成交 ---------------------------------------------------------------
    def _record(self, rows: list[dict], day: str, code: str, side: str, qty: int,
                price: float, reason: str, signal_date: str = "") -> None:
        rows.append(
            {
                "date": day,
                "ts_code": code,
                "side": side,
                "qty": int(qty),
                "price": _round(price, 4),
                "amount": _round(qty * price, 2),
                "fee": _round(qty * price * self.cost, 2),
                "reason": reason,
                "signal_date": signal_date,
                "nav_after": "",
            }
        )

    def _buy(self, rows: list[dict], day: str, code: str, qty: int, price: float,
             reason: str, signal_date: str = "") -> bool:
        if qty <= 0 or qty % LOT != 0:
            return False
        gross = qty * price
        fee = gross * self.cost
        if self.state["cash"] < gross + fee - 1e-9:
            return False
        self.state["cash"] = _round(self.state["cash"] - gross - fee, 2)
        pos = self.state["positions"].get(code)
        if pos:
            old_qty = int(pos["qty"])
            new_qty = old_qty + qty
            pos["cost"] = _round(
                (old_qty * float(pos["cost"]) + gross + fee) / new_qty, 4
            )
            pos["qty"] = new_qty
        else:
            self.state["positions"][code] = {
                "qty": int(qty),
                "cost": _round((gross + fee) / qty, 4),
                "open_date": day,
                "last_close": _round(price, 4),
            }
        self._record(rows, day, code, "BUY", qty, price, reason, signal_date)
        return True

    def _sell(self, rows: list[dict], day: str, code: str, qty: int, price: float,
              reason: str, signal_date: str = "") -> bool:
        pos = self.state["positions"].get(code)
        if not pos:
            return False
        qty = min(int(qty), int(pos["qty"]))
        if qty <= 0:
            return False
        gross = qty * price
        fee = gross * self.cost
        self.state["cash"] = _round(self.state["cash"] + gross - fee, 2)
        pos["qty"] = int(pos["qty"]) - qty
        if pos["qty"] <= 0:
            del self.state["positions"][code]
        self._record(rows, day, code, "SELL", qty, price, reason, signal_date)
        return True

    def _liquidate(self, rows: list[dict], day: str, code: str, reason: str,
                   signal_date: str = "") -> bool:
        pos = self.state["positions"].get(code)
        if not pos:
            return False
        price = self._price(code, day, "open")
        if price is None:
            if code not in self.state["deferred_sells"]:
                self.state["deferred_sells"].append(code)
            return False
        return self._sell(rows, day, code, int(pos["qty"]), price, reason, signal_date)

    def _settle_expired(self, rows: list[dict], day: str, code: str) -> bool:
        """退市/到期后的虚拟赎回：无行情持仓按最近估值转现金。

        不做这一步，已退市券会永久锁在 positions 里（资金不再参与换仓），
        复算会系统性低估收益。赎回无佣金，故 fee=0。
        """
        pos = self.state["positions"].get(code)
        if not pos:
            return False
        try:
            info = self.data.basic.loc[code]
        except KeyError:
            return False
        delist = d8(info.get("delist_date"))
        maturity = d8(info.get("maturity_date"))
        expired = (bool(delist) and day > delist) or (bool(maturity) and day > maturity)
        if not expired:
            return False
        price = float(pos.get("last_close") or pos.get("cost") or 0.0)
        qty = int(pos.get("qty") or 0)
        if price <= 0 or qty <= 0:
            return False
        self.state["cash"] = _round(self.state["cash"] + qty * price, 2)
        del self.state["positions"][code]
        if code in self.state["deferred_sells"]:
            self.state["deferred_sells"].remove(code)
        rows.append(
            {
                "date": day,
                "ts_code": code,
                "side": "SELL",
                "qty": qty,
                "price": _round(price, 4),
                "amount": _round(qty * price, 2),
                "fee": 0.0,
                "reason": "delist_settle",
                "signal_date": "",
                "nav_after": "",
            }
        )
        return True

    # -- 事件 ---------------------------------------------------------------
    def call_notice(self, code: str) -> str:
        try:
            return str(self.data.events.get(str(code), "") or "")
        except (AttributeError, TypeError):
            return ""

    def announced_between(self, code: str, after: str, before: str) -> bool:
        notice = self.call_notice(code)
        if not notice:
            return False
        # 公告日 T 触发 T+1 开盘卖：T == 上一已处理交易日时同样要触发，
        # 故这里是 notice < after（不是 <=），否则公告当天的下一交易日永远不卖。
        if after and notice < after:
            return False
        return notice < before

    # -- 单日推进 -----------------------------------------------------------
    def run_day(self, day: str, persist: bool = True) -> dict:
        day = d8(day)
        if not self.data.is_trading_day(day):
            raise SystemExit("[paper] %s 不是交易日" % day)
        last = self.state.get("last_date") or ""
        if last and day <= last:
            if self.verbose:
                print("[paper] %s 已处理过（last_date=%s），跳过" % (day, last))
            return {"date": day, "status": "skipped"}

        rows: list[dict] = []
        notes: list[str] = []
        if not last:
            self.state["inception_date"] = self.state.get("inception_date") or day

        # 1) 强赎/到期赎回：公告次一交易日开盘卖出
        if self.event_sell:
            for code in sorted(list(self.state["positions"])):
                if self.announced_between(code, last, day):
                    if self._liquidate(rows, day, code, "event_sell"):
                        notes.append("event_sell %s" % code)
                    else:
                        notes.append("event_sell_deferred %s" % code)

        # 2) 退市/到期虚拟赎回（否则资金永久锁死）
        for code in sorted(list(self.state["positions"])):
            if self._price(code, day, "open") is not None:
                continue
            if self._settle_expired(rows, day, code):
                notes.append("delist_settle %s" % code)

        # 3) 顺延的卖出腿
        for code in list(self.state["deferred_sells"]):
            if self._liquidate(rows, day, code, "deferred_sell"):
                self.state["deferred_sells"].remove(code)

        # 4) 月频换仓执行
        pending = self.state.get("pending")
        if pending and d8(pending.get("exec_date")) and d8(pending["exec_date"]) <= day:
            rows.extend(self._execute_pending(day, pending, notes))

        # 5) 顺延的买入腿
        for leg in list(self.state["deferred_buys"]):
            code = leg.get("code")
            qty = int(leg.get("qty") or 0)
            price = self._price(code, day, "open")
            if price is None:
                continue
            if self._buy(rows, day, code, qty, price, "deferred_buy", leg.get("signal_date", "")):
                self.state["deferred_buys"].remove(leg)

        # 6) 收盘估值
        nav = self.nav_at(day, "close")
        for code, pos in self.state["positions"].items():
            price = self._price(code, day, "close")
            if price is not None:
                pos["last_close"] = _round(price, 4)
        self.state["last_date"] = day

        # 7) 月末生成下月信号（放在净值 entry 之前，signal 说明要进 note）
        if day in self.data.month_end:
            self._make_signal(day, notes)

        entry = {
            "date": day,
            "nav": _round(nav, 2),
            "cash": _round(self.state["cash"], 2),
            "market_value": _round(self.market_value(day, "close"), 2),
            "n_positions": len(self.state["positions"]),
            "note": "; ".join(notes),
        }
        self.state["history"].append(entry)

        for row in rows:
            row["nav_after"] = _round(nav, 2)

        if persist:
            self.save()
            _append_csv(os.path.join(self.ledger_dir, "trades.csv"), TRADE_FIELDS, rows)
            _append_csv(os.path.join(self.ledger_dir, "nav.csv"), NAV_FIELDS, [entry])

        if self.verbose:
            print(
                "[paper] %s nav=%.2f cash=%.2f mv=%.2f pos=%d trades=%d %s"
                % (day, nav, self.state["cash"], entry["market_value"],
                   entry["n_positions"], len(rows), entry["note"])
            )
            for row in rows:
                print(
                    "        %s %s %s %d@%.4f (%s)"
                    % (row["date"], row["side"], row["ts_code"], row["qty"],
                       row["price"], row["reason"])
                )
        return {"date": day, "status": "ok", "nav": nav, "trades": rows, "entry": entry}

    def _execute_pending(self, day: str, pending: dict, notes: list[str]) -> list[dict]:
        rows: list[dict] = []
        signal_date = d8(pending.get("signal_date"))
        raw_targets = [str(c) for c in pending.get("targets") or []]
        # 事件券同日不买（定稿 ok_notice：trade_date < notice_date 才合格）
        targets = [
            code for code in raw_targets
            if not (self.call_notice(code) and day >= self.call_notice(code))
        ]
        dropped = [c for c in raw_targets if c not in targets]
        if dropped:
            notes.append("event_skip_buy=%s" % ",".join(dropped))

        # 先卖非目标（含事件券）
        for code in sorted(list(self.state["positions"])):
            if code not in targets:
                if self._liquidate(rows, day, code, "rebalance_sell", signal_date):
                    notes.append("sell %s" % code)
                else:
                    notes.append("sell_deferred %s" % code)

        if not targets:
            notes.append("empty_targets_keep_state")
            self.state["pending"] = None
            return rows

        nav_open = self.nav_at(day, "open")
        per_name = nav_open / float(len(targets))
        ref_close = pending.get("ref_close") or {}
        deferred: list[dict] = []
        for rank, code in enumerate(targets, 1):
            price = self._price(code, day, "open")
            pos = self.state["positions"].get(code)
            current = int((pos or {}).get("qty") or 0)
            ref = price
            if ref is None:
                # 停牌/缺 bar：优先用持仓最近估值，其次用信号日收盘（选券依据）。
                ref = float(pos.get("last_close") or 0.0) if pos else 0.0
                if ref <= 0:
                    ref = float(ref_close.get(code) or 0.0)
            if ref <= 0:
                notes.append("no_price %s" % code)
                continue
            target_qty = int(per_name / (ref * LOT)) * LOT
            if target_qty <= 0:
                continue
            if price is None:
                if current < target_qty:
                    deferred.append(
                        {"code": code, "qty": target_qty - current, "rank": rank,
                         "signal_date": signal_date}
                    )
                    notes.append("buy_deferred %s" % code)
                continue
            if current < target_qty:
                if not self._buy(rows, day, code, target_qty - current, price,
                                 "rebalance_buy", signal_date):
                    deferred.append(
                        {"code": code, "qty": target_qty - current, "rank": rank,
                         "signal_date": signal_date}
                    )
                    notes.append("buy_deferred_cash %s" % code)
            elif current > target_qty:
                self._sell(rows, day, code, current - target_qty, price,
                           "rebalance_trim", signal_date)
        self.state["deferred_buys"] = deferred
        self.state["pending"] = None
        return rows

    def _make_signal(self, day: str, notes: list[str]) -> None:
        selected = build_universe(day, self.data, self.data.events, topn=self.topn)
        if selected.empty:
            notes.append("signal_empty_keep_previous")
            return
        nxt = self.data.next_trading_day(day)
        if not nxt:
            notes.append("signal_no_next_day")
            return
        targets = [str(code) for code in selected.index]
        self.state["pending"] = {
            "signal_date": day,
            "exec_date": nxt,
            "targets": targets,
            "ref_close": {
                str(code): _round(float(row["close"]), 4)
                for code, row in selected.iterrows()
            },
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.deferred_buys_reset()
        self._write_signal_csv(day, selected, nxt)
        notes.append("signal n=%d exec=%s" % (len(targets), nxt))

    def deferred_buys_reset(self) -> None:
        self.state["deferred_buys"] = []

    def _write_signal_csv(self, day: str, selected: pd.DataFrame, exec_date: str) -> None:
        _ensure_dir(self.signals_dir)
        path = os.path.join(self.signals_dir, "%s_signals.csv" % day)
        target_weight = 1.0 / float(len(selected))
        # 参考数量按信号日收盘 NAV 估算；实际成交以 T+1 open 重算（见 _execute_pending）。
        nav_ref = self.nav_at(day, "close")
        per_name = nav_ref / float(len(selected))
        rows = []
        for rank, (code, row) in enumerate(selected.iterrows(), 1):
            close = float(row["close"])
            rows.append(
                {
                    "rank": rank,
                    "ts_code": code,
                    "bond_short_name": row.get("bond_short_name") or "",
                    "close": _round(close, 4),
                    "cb_over_rate": _round(row["cb_over_rate"], 4),
                    "double_low": _round(row["double_low"], 4),
                    "target_weight": _round(target_weight, 6),
                    "target_qty": int(per_name / (close * LOT)) * LOT,
                    "target_notional": _round(per_name, 2),
                }
            )
        frame = pd.DataFrame(rows)
        frame.to_csv(path, index=False, encoding="utf-8")
        meta_path = os.path.join(self.signals_dir, "%s_meta.json" % day)
        with open(meta_path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "signal_date": day,
                    "exec_date": exec_date,
                    "n": len(rows),
                    "nav_ref": _round(nav_ref, 2),
                    "source": "paper/data snapshot",
                    "score": "close + 1.0*cb_over_rate",
                },
                handle, ensure_ascii=False, indent=2,
            )

    # -- 展示 ---------------------------------------------------------------
    def status(self) -> str:
        state = self.state
        last = state.get("last_date") or ""
        nav = float(state["history"][-1]["nav"]) if state["history"] else float(state["cash"])
        lines = [
            "schema      : %s" % state["schema"],
            "inception   : %s" % (state.get("inception_date") or "-"),
            "last_date   : %s" % (last or "-"),
            "initial_nav : %.2f" % float(state["initial_nav"]),
            "cash        : %.2f" % float(state["cash"]),
            "market_value: %.2f" % (
                float(state["history"][-1]["market_value"]) if state["history"] else 0.0
            ),
            "nav         : %.2f" % nav,
            "return      : %.4f%%" % ((nav / float(state["initial_nav"]) - 1) * 100),
            "positions   : %d" % len(state["positions"]),
        ]
        for code, pos in sorted(state["positions"].items()):
            lines.append(
                "  %s qty=%d cost=%.4f last_close=%.4f mv=%.2f"
                % (code, int(pos["qty"]), float(pos["cost"]),
                   float(pos.get("last_close") or 0.0),
                   int(pos["qty"]) * float(pos.get("last_close") or 0.0))
            )
        pending = state.get("pending")
        if pending:
            lines.append(
                "pending     : signal=%s exec=%s n=%d"
                % (pending.get("signal_date"), pending.get("exec_date"),
                   len(pending.get("targets") or []))
            )
        else:
            lines.append("pending     : -")
        if state.get("deferred_buys") or state.get("deferred_sells"):
            lines.append(
                "deferred    : buys=%d sells=%d"
                % (len(state.get("deferred_buys") or []),
                   len(state.get("deferred_sells") or []))
            )
        text = "\n".join(lines)
        print(text)
        return text


# ---------------------------------------------------------------------------
# 指标
# ---------------------------------------------------------------------------
def nav_metrics(nav_series: pd.Series) -> dict:
    if len(nav_series) < 2:
        return {"total": 0.0, "cagr": 0.0, "maxdd": 0.0, "calmar": np.nan, "sharpe": 0.0}
    nav_series = nav_series.astype(float)
    returns = nav_series.pct_change().dropna()
    years = len(returns) / 244.0
    total = nav_series.iloc[-1] / nav_series.iloc[0] - 1.0
    cagr = (nav_series.iloc[-1] / nav_series.iloc[0]) ** (1.0 / years) - 1.0 if years > 0 else 0.0
    drawdown = (nav_series / nav_series.cummax() - 1.0).min()
    calmar = cagr / abs(drawdown) if drawdown < 0 else np.nan
    sharpe = returns.mean() / (returns.std() + 1e-12) * np.sqrt(244) if returns.std() > 0 else 0.0
    return {
        "total": float(total),
        "cagr": float(cagr),
        "maxdd": float(drawdown),
        "calmar": float(calmar) if calmar == calmar else np.nan,
        "sharpe": float(sharpe),
        "years": float(years),
        "n_days": int(len(nav_series)),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _build_engine(args, data: PaperData) -> PaperEngine:
    return PaperEngine(
        data,
        state_path=getattr(args, "state", DEFAULT_STATE) or DEFAULT_STATE,
        ledger_dir=getattr(args, "ledger", DEFAULT_LEDGER) or DEFAULT_LEDGER,
        signals_dir=getattr(args, "signals", DEFAULT_SIGNALS) or DEFAULT_SIGNALS,
        initial_nav=getattr(args, "nav", INITIAL_NAV) or INITIAL_NAV,
        topn=getattr(args, "topn", TOPN) or TOPN,
        cost=getattr(args, "cost", COST),
        event_sell=getattr(args, "event_sell", True),
        verbose=not getattr(args, "quiet", False),
    )


def cmd_seed(args) -> int:
    data = PaperData(args.data)
    if os.path.exists(args.state) and not args.force:
        print("[seed] state 已存在：%s（--force 覆盖）" % args.state, file=sys.stderr)
        return 3
    engine = _build_engine(args, data)
    engine.state = engine.fresh_state(args.date)
    engine.save()
    result = engine.run_day(args.date)
    print("[seed] 完成：date=%s nav=%.2f pending=%s" % (
        args.date, result.get("nav", 0.0),
        (engine.state.get("pending") or {}).get("exec_date")))
    return 0


def cmd_run(args) -> int:
    data = PaperData(args.data)
    engine = _build_engine(args, data)
    if not engine.state.get("last_date"):
        print("[run] state 未初始化，请先 seed", file=sys.stderr)
        return 3
    result = engine.run_day(args.date)
    print("[run] %s status=%s" % (args.date, result.get("status")))
    return 0


def cmd_status(args) -> int:
    data = PaperData(args.data)
    engine = _build_engine(args, data)
    engine.status()
    return 0


def cmd_replay(args) -> int:
    data = PaperData(args.data)
    out_dir = args.out
    _ensure_dir(out_dir)
    engine = PaperEngine(
        data,
        state_path=os.path.join(out_dir, "state.json"),
        ledger_dir=out_dir,
        signals_dir=os.path.join(out_dir, "signals"),
        initial_nav=args.nav,
        topn=args.topn,
        cost=args.cost,
        event_sell=args.event_sell == "on",
        verbose=False,
    )
    # replay 必须从干净台账起算：CSV 是追加写，不清会重复历史行。
    for name in ("state.json", "trades.csv", "nav.csv", "metrics.json"):
        path = os.path.join(out_dir, name)
        if os.path.exists(path):
            os.remove(path)
    engine.state = engine.fresh_state(args.start)
    days = [d for d in data.calendar if args.start <= d <= args.end]
    if not days:
        print("[replay] 区间内无交易日", file=sys.stderr)
        return 3
    for i, day in enumerate(days, 1):
        engine.run_day(day)
        if i % 250 == 0:
            print("[replay] %d/%d %s nav=%.2f" % (
                i, len(days), day, engine.state["history"][-1]["nav"]), flush=True)
    history = pd.DataFrame(engine.state["history"])
    if history.empty:
        print("[replay] 无净值序列", file=sys.stderr)
        return 3
    series = history.set_index("date")["nav"]
    metrics = nav_metrics(series)
    print("=" * 72)
    print("[replay] %s ~ %s  event_sell=%s  topn=%d  nav0=%.0f" % (
        args.start, args.end, args.event_sell, args.topn, args.nav))
    print("  total=%.1f%%  CAGR=%.1f%%  MaxDD=%.1f%%  Calmar=%.2f  Sharpe=%.2f  days=%d" % (
        metrics["total"] * 100, metrics["cagr"] * 100, metrics["maxdd"] * 100,
        metrics["calmar"], metrics["sharpe"], metrics["n_days"]))
    print("=" * 72)
    with open(os.path.join(out_dir, "metrics.json"), "w", encoding="utf-8") as handle:
        payload = {k: v for k, v in vars(args).items() if k != "func"}
        json.dump({"args": payload, "metrics": metrics}, handle,
                  ensure_ascii=False, indent=2)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="P19 可转债双低 10 万模拟盘引擎")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--data", default=DEFAULT_DATA_DIR)
        p.add_argument("--state", default=DEFAULT_STATE)
        p.add_argument("--ledger", default=DEFAULT_LEDGER)
        p.add_argument("--signals", default=DEFAULT_SIGNALS)
        p.add_argument("--nav", type=float, default=INITIAL_NAV)
        p.add_argument("--topn", type=int, default=TOPN)
        p.add_argument("--cost", type=float, default=COST)
        p.add_argument("--quiet", action="store_true")

    p_seed = sub.add_parser("seed", help="以指定交易日收盘播种（净值 = --nav）")
    common(p_seed)
    p_seed.add_argument("--date", required=True)
    p_seed.add_argument("--force", action="store_true")
    p_seed.set_defaults(func=cmd_seed, event_sell=True)

    p_run = sub.add_parser("run", help="推进一个交易日")
    common(p_run)
    p_run.add_argument("--date", required=True)
    p_run.set_defaults(func=cmd_run, event_sell=True)

    p_status = sub.add_parser("status", help="打印账户状态")
    common(p_status)
    p_status.set_defaults(func=cmd_status, event_sell=True)

    p_replay = sub.add_parser("replay", help="离线回放（用于与定稿回测对口径）")
    common(p_replay)
    p_replay.add_argument("--start", required=True)
    p_replay.add_argument("--end", required=True)
    p_replay.add_argument("--out", required=True)
    p_replay.add_argument("--event-sell", choices=["on", "off"], default="off")
    p_replay.set_defaults(func=cmd_replay)

    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
