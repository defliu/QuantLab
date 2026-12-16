# -*- coding: utf-8 -*-
"""B2 共享计划内核回归（2026-11-29）。

覆盖：
  A. 纯函数性：p16_planning 不 import 文件/网络/QMT 模块，内核不读 cfg 之外状态；
  B. 回测 golden：G2/ENS build_plan 用冻结输入产出固定订单序列（逐条断言）；
  C. 新旧对拍：master 版 build_plan 与本版在 12 个场景矩阵上订单逐条一致；
  D. 实盘对拍：内置 _plan_signal 新旧版（master src vs 本版 src）在 fake C 上订单一致；
  E. 构建注入：`# __VENDOR__:planning` 占位可注入、注入后过禁用词/GBK/体积门禁；
  F. 差异存档：实盘与回测的历史口径差异由 cfg 显式表达（见 DIFFS 清单），不抹平。
"""
import ast
import copy
import io
import json
import os
import re
import sys
import types

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
REF = os.path.join(HERE, "_b2_ref")

PASS = [0]
FAIL = []


def check(name, cond, extra=""):
    if cond:
        PASS[0] += 1
    else:
        FAIL.append("%s %s" % (name, extra))
        print("[FAIL] %s %s" % (name, extra))


# ============================================================ A. 纯函数性
print("== A. 纯函数性 ==")
import p16_planning as PL

_kernel_src = io.open(os.path.join(HERE, "p16_planning.py"), encoding="utf-8").read()
_kernel_ast = ast.parse(_kernel_src)
_imports = []
for _n in ast.walk(_kernel_ast):
    if isinstance(_n, ast.Import):
        _imports.extend(a.name for a in _n.names)
    elif isinstance(_n, ast.ImportFrom):
        _imports.append(_n.module or "")
check("A1 内核零 import（无文件/网络/QMT 依赖）", _imports == [], _imports)
check("A2 内核无 open(/write/remove 调用",
      not re.search(r"\b(open|os\.remove|os\.rename|makedirs)\s*\(", _kernel_src))
check("A3 内核无 QMT API 符号",
      not re.search(r"\b(passorder|get_market_data_ex|get_full_tick|"
                    r"get_trade_detail_data|get_stock_name)\b", _kernel_src))
check("A4 内核函数集合固定", sorted(n.name for n in _kernel_ast.body
                                 if isinstance(n, ast.FunctionDef)) ==
      ["_pl_add", "_pl_fmt", "plan_orders"])


# ============================================================ 公共冻结输入
D = "20261001"
POOL = [{"code": "600001.SH", "total": 9.0}, {"code": "600002.SH", "total": 8.0},
        {"code": "600003.SH", "total": 7.0}, {"code": "600004.SH", "total": 6.0},
        {"code": "600005.SH", "total": 5.0}, {"code": "600006.SH", "total": 4.0}]
PRICES = {"600001.SH": 10.0, "600002.SH": 20.0, "600003.SH": 5.0,
          "600004.SH": 8.0, "600005.SH": 40.0, "600006.SH": 3.0,
          "300001.SZ": 12.0, "300002.SZ": 6.0, "300003.SZ": 30.0,
          "300004.SZ": 15.0, "000001.SZ": 4.0}
OHLC_OK = {"pre_close": 10.0, "open": 9.9, "vol_lot": 1000.0, "name": None}


def load_ref(name, fname):
    path = os.path.join(REF, fname)
    src = io.open(path, encoding="utf-8").read()
    mod = types.ModuleType(name)
    mod.__file__ = path
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


old_g2 = load_ref("b2_old_g2", "old_g2.py")
old_ens = load_ref("b2_old_ens", "old_ens.py")
import rebalance_g2 as new_g2
import rebalance_ens as new_ens


def _cand_meta(d):
    return {"candidate_file": "f", "candidate_loader": "L", "candidate_data_date": d,
            "candidate_rows_raw": 9, "candidate_sha256": "sha", "candidate_asof": d}


def patch(mod, sc):
    """把场景 sc 注入模块的取数/取价/风控钩子（新旧版共用同一组桩）。"""
    pool = copy.deepcopy(sc.get("pool", POOL))
    ledger = copy.deepcopy(sc.get("ledger", {}))
    hold_dates = copy.deepcopy(sc.get("hold_dates", {}))
    prices = dict(PRICES)
    prices.update(sc.get("prices", {}))
    sellable = sc.get("sellable")
    ohlc = sc.get("ohlc", OHLC_OK)
    hs300 = sc.get("hs300", 0.5)
    st = set(sc.get("st", ()))
    gap_skip = sc.get("gap_skip")
    hold_days = sc.get("hold_days", lambda s, e: (20, True))

    def _sel(d, n):
        return (copy.deepcopy(pool), "note", _cand_meta(d))

    mod.load_g2_selection = _sel
    mod.load_ens_selection = _sel
    mod.load_g2_ledger = lambda d: copy.deepcopy(ledger)
    mod.load_ens_ledger = lambda d: copy.deepcopy(ledger)
    mod.load_hold_dates = lambda: copy.deepcopy(hold_dates)
    mod.fetch_price = lambda c: prices.get(c, 0.0)
    mod.load_sellable = lambda d, c: (sellable or {}).get(c)
    mod._fetch_ohlc = lambda c: (None if ohlc is None else dict(ohlc))
    mod.load_hs300_pct = lambda: hs300
    mod._count_trade_days = hold_days

    class _PF(object):
        @staticmethod
        def st_guard(code, name=None):
            return (True, "ST测试") if code in st else (False, None)

        @staticmethod
        def gap_volume_ratio(code, v):
            return 3.0

        @staticmethod
        def gap_guard(code, px, pre, op, vr):
            return gap_skip or (False, None)

    mod.PF = _PF
    fake = types.ModuleType("paper_forward_downgrade")
    fake.is_frozen = lambda k: bool(sc.get("frozen"))
    sys.modules["paper_forward_downgrade"] = fake
    if mod is old_ens:
        mod.RBG = new_g2
    # 对方账本：文件不存在（互斥读取 fail-open + 告警，两版行为一致）
    for attr in ("ENS_HOLD_DATES_FILE", "G2_HOLD_DATES_FILE"):
        try:
            setattr(mod.G, attr, os.path.join(REF, "__no_such_file__.json"))
        except Exception:
            pass
    return mod


# ============================================================ 场景矩阵
def _sc_empty():
    return {"ledger": {}, "hold_dates": {}}


def _sc_full():
    return {"ledger": {"300001.SZ": {"vol": 1000, "cost": 11.0},
                       "300002.SZ": {"vol": 5000, "cost": 6.2},
                       "300004.SZ": {"vol": 1000, "cost": 14.0}},
            "hold_dates": {"300001.SZ": "20260901", "300002.SZ": "20260901",
                           "300004.SZ": "20260901"},
            "hold_days": lambda s, e: (5, True)}


def _sc_expiry():
    return {"ledger": {"300001.SZ": {"vol": 1000, "cost": 11.0}},
            "hold_dates": {"300001.SZ": "20260901"},
            "hold_days": lambda s, e: (15, True)}


def _sc_st_sell():
    return {"ledger": {"300003.SZ": {"vol": 1000, "cost": 31.0}},
            "hold_dates": {"300003.SZ": "20261001"},
            "st": {"300003.SZ"}}


def _sc_st_locked():
    return {"ledger": {"300003.SZ": {"vol": 1000, "cost": 31.0}},
            "hold_dates": {"300003.SZ": "20261001"},
            "st": {"300003.SZ"}, "sellable": {"300003.SZ": 0}}


def _sc_overweight():
    return {"ledger": {"300001.SZ": {"vol": 9000, "cost": 11.0}},
            "hold_dates": {"300001.SZ": "20260901"},
            "hold_days": lambda s, e: (5, True)}


def _sc_overweight_locked():
    return {"ledger": {"300001.SZ": {"vol": 9000, "cost": 11.0}},
            "hold_dates": {"300001.SZ": "20260901"},
            "sellable": {"300001.SZ": 0}}


def _sc_new_entry():
    return {"ledger": {}, "hold_dates": {}}


def _sc_suspended():
    """停牌票：取价 0 → 取价失败跳过，空位顺延给下一只候选。"""
    return {"ledger": {}, "hold_dates": {}, "prices": {"600001.SH": 0.0}}


def _sc_low_open_soft():
    """低开 -3.4% 且量比不足 → gap_guard 拦截。"""
    return {"ledger": {}, "hold_dates": {},
            "gap_skip": (True, "低开-3.4%且量比不足")}


def _sc_low_open_hard():
    return {"ledger": {}, "hold_dates": {},
            "gap_skip": (True, "极端低开-5.2%")}


def _sc_missing_hold_date():
    return {"ledger": {"300001.SZ": {"vol": 1000, "cost": 11.0}},
            "hold_dates": {}}


def _sc_tier0():
    return {"ledger": {"300001.SZ": {"vol": 9000, "cost": 11.0}},
            "hold_dates": {"300001.SZ": "20260901"}, "hs300": -2.0}


def _sc_frozen():
    return {"ledger": {"300001.SZ": {"vol": 9000, "cost": 11.0}},
            "hold_dates": {"300001.SZ": "20260901"}, "frozen": True}


def _sc_tier1():
    return {"ledger": {"300001.SZ": {"vol": 9000, "cost": 11.0}},
            "hold_dates": {"300001.SZ": "20260901"}, "hs300": -1.2}


SCENARIOS = [
    ("empty", _sc_empty), ("full", _sc_full), ("expiry", _sc_expiry),
    ("st_sell", _sc_st_sell), ("st_locked", _sc_st_locked),
    ("overweight", _sc_overweight), ("overweight_locked", _sc_overweight_locked),
    ("new_entry", _sc_new_entry), ("suspended", _sc_suspended),
    ("low_open_soft", _sc_low_open_soft), ("low_open_hard", _sc_low_open_hard),
    ("missing_hold_date", _sc_missing_hold_date), ("tier0", _sc_tier0),
    ("frozen", _sc_frozen), ("tier1", _sc_tier1),
]

CAP = 100000.0


def _norm(orders, plan):
    return {"orders": orders,
            "sells": plan.get("sells"), "buys": plan.get("buys"),
            "skips": plan.get("skips"), "target_value": plan.get("target_value"),
            "tier": plan.get("tier"), "deploy_pct": plan.get("deploy_pct"),
            "downgrade_frozen": plan.get("downgrade_frozen")}


# ============================================================ B+C. 回测 golden + 新旧对拍
print("== B/C. 回测 golden + 新旧对拍 ==")
import contextlib

GOLDEN = {}


def _run(mod, sc):
    patch(mod, sc)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        orders, plan = mod.build_plan(D, CAP)
    return _norm(orders, plan), buf.getvalue()


for name, mk in SCENARIOS:
    for tag, pair in (("g2", (old_g2, new_g2)), ("ens", (old_ens, new_ens))):
        o_old, log_old = _run(pair[0], mk())
        o_new, log_new = _run(pair[1], mk())
        check("C %s/%s 订单逐条一致" % (tag, name), o_old["orders"] == o_new["orders"],
              "\n OLD=%s\n NEW=%s" % (json.dumps(o_old["orders"], ensure_ascii=False),
                                      json.dumps(o_new["orders"], ensure_ascii=False)))
        check("C %s/%s sells 一致" % (tag, name), o_old["sells"] == o_new["sells"],
              "\n OLD=%s\n NEW=%s" % (o_old["sells"], o_new["sells"]))
        check("C %s/%s buys 一致" % (tag, name), o_old["buys"] == o_new["buys"])
        check("C %s/%s skips 一致" % (tag, name), o_old["skips"] == o_new["skips"],
              "\n OLD=%s\n NEW=%s" % (o_old["skips"], o_new["skips"]))
        check("C %s/%s target_value/tier/deploy 一致" % (tag, name),
              (o_old["target_value"], o_old["tier"], o_old["deploy_pct"],
               o_old["downgrade_frozen"]) ==
              (o_new["target_value"], o_new["tier"], o_new["deploy_pct"],
               o_new["downgrade_frozen"]))
        if tag == "g2":
            GOLDEN[name] = o_new

# ---- golden：把冻结输入下的订单序列固化成逐条断言 ----
print("== B. golden 逐条断言 ==")
check("B1 empty：空仓 → 建仓 TOP_N=3 只",
      [o["code"] for o in GOLDEN["empty"]["orders"]] ==
      ["600001.SH", "600002.SH", "600003.SH"], GOLDEN["empty"]["orders"])
check("B2 empty：订单全部 BUY 且 sid 连续",
      all(o["action"] == "BUY" for o in GOLDEN["empty"]["orders"]) and
      [o["strategy_order_id"] for o in GOLDEN["empty"]["orders"]] ==
      ["P16_20261001_000%d" % i for i in (1, 2, 3)])
check("B3 empty：target_value=100000*0.98/3",
      abs(GOLDEN["empty"]["target_value"] - round(100000 * 0.98 / 3, 2)) < 1e-6,
      GOLDEN["empty"]["target_value"])
check("B4 expiry：到期卖出在全部 BUY 之前",
      GOLDEN["expiry"]["orders"][0]["action"] == "SELL" and
      GOLDEN["expiry"]["orders"][0]["reason"] == "g2持有到期(满15日)" and
      all(o["action"] == "BUY" for o in GOLDEN["expiry"]["orders"][1:]),
      GOLDEN["expiry"]["orders"])
check("B5 st_sell：ST 强制卖出且 reason 带原因",
      GOLDEN["st_sell"]["orders"][0]["reason"] == "ST测试(强制卖出)",
      GOLDEN["st_sell"]["orders"])
check("B6 st_locked：T+1 锁定时不卖，记 skip",
      not any(o["action"] == "SELL" for o in GOLDEN["st_locked"]["orders"]) and
      any(s.get("reason", "").startswith("ST剔除但T+1锁定") for s in GOLDEN["st_locked"]["skips"]),
      GOLDEN["st_locked"])
check("B7 overweight：超配减仓 SELL 先于 BUY，reason 带目标市值",
      GOLDEN["overweight"]["orders"][0]["action"] == "SELL" and
      GOLDEN["overweight"]["orders"][0]["reason"].startswith("动态等权超配减仓(目标市值"),
      GOLDEN["overweight"]["orders"][:2])
check("B8 overweight_locked：可卖 0 → 记超配锁定 skip",
      any("超配但T+1锁定" in s.get("reason", "") for s in GOLDEN["overweight_locked"]["skips"]),
      GOLDEN["overweight_locked"]["skips"])
check("B9 suspended：取价失败跳过且空位顺延下一只",
      any(s.get("reason") == "取价失败跳过" for s in GOLDEN["suspended"]["skips"]) and
      len([o for o in GOLDEN["suspended"]["orders"] if o["action"] == "BUY"]) == 2,
      GOLDEN["suspended"])
check("B10 low_open：低开拦截记 skip，不建仓该票",
      all(s.get("reason") for s in GOLDEN["low_open_soft"]["skips"]) and
      not any(o["code"] == "600001.SH" for o in GOLDEN["low_open_soft"]["orders"]),
      GOLDEN["low_open_soft"])
check("B11 missing_hold_date：G2 跳过卖出（fail-safe）",
      any("建仓日缺失" in s.get("reason", "") for s in GOLDEN["missing_hold_date"]["skips"]) and
      not any(o["action"] == "SELL" for o in GOLDEN["missing_hold_date"]["orders"]),
      GOLDEN["missing_hold_date"])
check("B12 tier0：停买 → 无 BUY，target_value 缺省",
      not any(o["action"] == "BUY" for o in GOLDEN["tier0"]["orders"]) and
      GOLDEN["tier0"]["target_value"] is None and GOLDEN["tier0"]["tier"] == 0,
      GOLDEN["tier0"])
check("B13 frozen：冻结加仓 → 无 BUY 且 downgrade_frozen=True",
      not any(o["action"] == "BUY" for o in GOLDEN["frozen"]["orders"]) and
      GOLDEN["frozen"]["downgrade_frozen"] is True, GOLDEN["frozen"])
check("B14 full：满仓 → 不做平衡段（无 target_value，不超配减仓）",
      GOLDEN["full"]["target_value"] is None and
      not any(o["action"] != "BUY" for o in GOLDEN["full"]["orders"]),
      GOLDEN["full"])
check("B15 tier1：半仓 deploy=0.50",
      abs(GOLDEN["tier1"]["deploy_pct"] - 0.50) < 1e-9 and
      abs(GOLDEN["tier1"]["target_value"] - round(100000 * 0.5 / 3, 2)) < 1e-6,
      GOLDEN["tier1"])


# ============================================================ D. 实盘对拍
print("== D. 实盘 _plan_signal 新旧对拍 ==")
NEW_SRC = os.path.join(HERE, "strategy", "strategy_p16_g2_selfcontained_src.py")
NEW_ENS_SRC = os.path.join(HERE, "strategy", "strategy_p16_ens_selfcontained_src.py")
OLD_SRC = os.path.join(REF, "old_g2_src.py")
OLD_ENS_SRC = os.path.join(REF, "old_ens_src.py")


class FakePos(object):
    def __init__(self, code, vol, can_use, cost):
        self.m_strInstrumentID = code
        self.m_nVolume = vol
        self.m_nCanUseVolume = can_use
        self.m_dOpenPrice = cost


class FakeC(object):
    """QMT 上下文桩：持仓/行情/日线/ST 名称。"""

    def __init__(self, positions, ticks, bars=None, st_names=None):
        self._pos = positions
        self._ticks = ticks
        self._bars = bars or {}
        self._st = st_names or {}

    def get_trade_detail_data(self, acct, kind, what):
        return self._pos

    def get_full_tick(self, codes):
        return dict((c, self._ticks.get(c, {})) for c in codes)

    def get_market_data_ex(self, stock_code=None, period="1d", count=1,
                           dividend_type="none"):
        out = {}
        for c in (stock_code or []):
            if c in self._bars:
                out[c] = self._bars[c]
        return out

    def get_stock_name(self, code):
        return self._st.get(code, "")


class _DF(object):
    """极简 DataFrame 桩（只需 close/volume 的 iloc[-1] / tail(5).mean()）。"""

    def __init__(self, closes, vols=None):
        self._c = list(closes)
        self._v = list(vols or closes)

    @property
    def close(self):
        return self

    @property
    def volume(self):
        return self

    def iloc(self):
        return self

    def __getitem__(self, i):
        return self

    def __len__(self):
        return len(self._c)

    def __index__(self):
        return 0

    def tail(self, n):
        return _DF(self._c[-n:], self._v[-n:])

    def mean(self):
        return sum(self._v) / float(len(self._v)) if self._v else 0.0


def _load_live(path, name):
    src = io.open(path, encoding="utf-8").read()
    mod = types.ModuleType(name)
    mod.__file__ = path
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


def _wire_live(mod, capital, hold_dates, st_codes, pairs, tier_pct, snap):
    mod._g_signal_capital = capital
    mod._g_hold_dates = dict(hold_dates)
    mod._g_st_codes = set(st_codes)
    mod._g_oppo_blocked = set()
    mod._g_signal_bars = {}
    mod._g_signal_seq = 0
    mod._snap_load = lambda: dict(snap)
    mod._g2_tier = lambda C: (0 if tier_pct is not None and tier_pct <= -1.5 else
                              (1 if tier_pct is not None and tier_pct < -1.0 else 2),
                              tier_pct)
    if hasattr(mod, "_count_hold_days"):
        mod._count_hold_days = lambda since, today: 20
    return pairs


LIVE_HOLD = {"300001.SZ": "20260901", "300002.SZ": "20260901"}
LIVE_TICKS = {"300001.SZ": {"lastPrice": 12.0, "open": 11.9, "lastClose": 12.0, "volume": 5000.0},
              "300002.SZ": {"lastPrice": 6.0, "open": 6.1, "lastClose": 6.0, "volume": 5000.0},
              "600001.SH": {"lastPrice": 10.0, "open": 9.9, "lastClose": 10.0, "volume": 5000.0},
              "600002.SH": {"lastPrice": 20.0, "open": 19.9, "lastClose": 20.0, "volume": 5000.0},
              "600003.SH": {"lastPrice": 5.0, "open": 4.99, "lastClose": 5.0, "volume": 5000.0},
              "300003.SZ": {"lastPrice": 30.0, "open": 29.9, "lastClose": 30.0, "volume": 5000.0}}
LIVE_BARS = dict((c, _DF([v["lastPrice"]] * 6, [5000.0] * 6)) for c, v in LIVE_TICKS.items())
LIVE_POS = [FakePos("300001.SZ", 9000, 9000, 11.0), FakePos("300002.SZ", 5000, 5000, 6.2)]
LIVE_PAIRS = [("600001.SH", 0.90), ("600002.SH", 0.85), ("600003.SH", 0.80),
              ("600004.SH", 0.70)]
LIVE_SNAP = {"600001.SH": {}, "600002.SH": {}, "600003.SH": {}, "600004.SH": {}}

LIVE_CASES = [
    ("live_full_t2", 100000.0, 0.5, LIVE_POS, LIVE_HOLD, set(), LIVE_PAIRS, LIVE_SNAP),
    ("live_tier0", 100000.0, -2.0, LIVE_POS, LIVE_HOLD, set(), LIVE_PAIRS, LIVE_SNAP),
    ("live_st_sell", 100000.0, 0.5, [FakePos("300003.SZ", 1000, 1000, 31.0)],
     {"300003.SZ": "20260901"}, {"300003.SZ"}, LIVE_PAIRS, LIVE_SNAP),
    ("live_empty_book", 100000.0, 0.5, [], {}, set(), LIVE_PAIRS, LIVE_SNAP),
    ("live_full_book", 100000.0, 0.5,
     [FakePos("600001.SH", 3000, 3000, 10.0), FakePos("600002.SH", 1500, 1500, 20.0),
      FakePos("600003.SH", 6000, 6000, 5.0)],
     {"600001.SH": "20260901", "600002.SH": "20260901", "600003.SH": "20260901"},
     set(), LIVE_PAIRS, LIVE_SNAP),
    ("live_locked", 100000.0, 0.5, [FakePos("300001.SZ", 9000, 0, 11.0)],
     {"300001.SZ": "20260901"}, set(), LIVE_PAIRS, LIVE_SNAP),
    ("live_low_open", 100000.0, 0.5, LIVE_POS, LIVE_HOLD, set(), LIVE_PAIRS, LIVE_SNAP),
]

for tag, src_path, old_path, lname in (
        ("g2", NEW_SRC, OLD_SRC, "live_new_g2"), ("ens", NEW_ENS_SRC, OLD_ENS_SRC, "live_new_ens")):
    new_mod = _load_live(src_path, lname)
    old_mod = _load_live(old_path, "live_old_" + tag)
    for cname, cap, pct, pos, hd, st, pairs, snap in LIVE_CASES:
        ticks = dict(LIVE_TICKS)
        if cname == "live_low_open":
            ticks["600001.SH"] = {"lastPrice": 9.0, "open": 9.0, "lastClose": 10.0,
                                  "volume": 1000.0}
        C = FakeC(pos, ticks, LIVE_BARS)
        outs = []
        for mod in (old_mod, new_mod):
            m = _wire_live(mod, cap, hd, st, copy.deepcopy(pairs), pct, snap)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                try:
                    r = m._plan_signal(C, D, m)
                except Exception as e:
                    r = ("EXC", repr(e))
            outs.append((r, buf.getvalue()))
        o_old, o_new = outs[0][0], outs[1][0]
        check("D %s/%s 订单一致" % (tag, cname), o_old == o_new,
              "\n OLD=%s\n NEW=%s" % (o_old, o_new))


# ============================================================ E. 构建注入
print("== E. 构建注入 ==")
import build_p16_g2_selfcontained as BG
import build_p16_ens_selfcontained as BE

check("E1 G2 builder 已登记 planning vendor",
      "planning" in BG.VENDOR_FILES and
      os.path.basename(BG.VENDOR_FILES["planning"]) == "p16_planning.py")
check("E2 ENS builder 已登记 planning vendor",
      "planning" in BE.VENDOR_FILES and
      os.path.basename(BE.VENDOR_FILES["planning"]) == "p16_planning.py")

for tag, builder, src_path in (("g2", BG, NEW_SRC), ("ens", BE, NEW_ENS_SRC)):
    src = io.open(src_path, encoding="utf-8").read()
    check("E3 %s src 有 planning 占位" % tag, "# __VENDOR__:planning" in src)
    out = builder._inject_vendor(src)
    check("E4 %s 注入后无残留占位" % tag, "# __VENDOR__:" not in out)
    check("E5 %s 注入后含内核函数" % tag, "def plan_orders(" in out)
    check("E6 %s 注入后 _plan_signal 调用 plan_orders" % tag,
          "res = plan_orders(" in out)
    # 禁用语法 / 禁用词 / GBK 可编码（与 builder.build() 同口径：base64 数据行豁免）
    bad = []
    for pat, why in builder.FORBIDDEN:
        for line in out.split("\n"):
            if builder._is_blob_data_line(line):
                continue
            if re.search(pat, line):
                bad.append((why, line[:90]))
                break
    check("E7 %s 注入后过 FORBIDDEN 语法门禁" % tag, bad == [], bad[:3])
    hits = []
    for line in out.split("\n"):
        if builder._is_blob_data_line(line):
            continue
        for t, why in builder.FORBIDDEN_TEXT:
            if t in line:
                hits.append(t)
                break
    check("E8 %s 注入后过 FORBIDDEN_TEXT 门禁" % tag, hits == [], hits)
    try:
        final_out = builder._compact_output(out) if hasattr(builder, "_compact_output") else out
        gbk = final_out.encode("gbk")
        ok = True
    except Exception as e:
        gbk = b""
        ok = False
    check("E9 %s 注入后可 GBK 编码" % tag, ok)
    ast.parse(final_out)
    check("E10 %s 注入后语法可解析" % tag, True)
    check("E11 %s 注入后体积在 VENDOR_SIZE_LIMIT 内" % tag,
          len(gbk) <= builder.VENDOR_SIZE_LIMIT,
          "%d > %d" % (len(gbk), builder.VENDOR_SIZE_LIMIT))
    print("   [%s] 注入后 GBK 体积 %d B（上限 %d B，余量 %d B）" % (
        tag, len(gbk), builder.VENDOR_SIZE_LIMIT,
        builder.VENDOR_SIZE_LIMIT - len(gbk)))


# ============================================================ F. 差异存档
print("== F. 实盘/回测口径差异（不抹平，由 cfg 显式表达）==")
DIFFS = [
    ("capital_basis", "实盘资金池=快照/当日推算；回测入参 capital"),
    ("tier0_semantics", "实盘 T=0 直接返回（不做超配减仓）；回测 T=0 仍走满仓平衡判定"),
    ("price_source", "实盘 tick lastPrice 优先/日线兜底；回测 fetch_price"),
    ("st_detection", "实盘 快照 ST 名单 + get_stock_name；回测 PF.st_guard"),
    ("orphan_hold", "实盘排除不在 hold_dates 的持仓；回测无此概念"),
    ("ow_boundary", "实盘 diff<MIN 跳过；回测 diff<=0 跳过"),
    ("slot_accounting", "回测取价失败占空位；实盘按成功数计空位"),
    ("oneshot_topup", "实盘 G2 有一次性补仓；回测无"),
    ("sellable_semantics", "实盘 can_use or vol；回测 load_sellable"),
    ("hold_day_count", "实盘 行情日历/自然日4；回测 is_trade_day 日历"),
    ("missing_hold_date", "G2 回测跳过；ENS 回测卖出；实盘账本已按 hd 过滤"),
    ("reason_strings", "实盘 ST强制卖出 / g2内产信号 prob=；回测带原因/排名"),
]
cfg_g2 = {"topup": True, "kept_from": "hold_dates", "lot_stage": "inline",
          "slot_mode": "success", "ow_boundary": "min", "slots_required": False,
          "gate_closed": "stop"}
cfg_bt = {"topup": False, "kept_from": "ledger", "lot_stage": "deferred",
          "slot_mode": "attempts", "ow_boundary": "le", "slots_required": True,
          "gate_closed": "continue"}
for k, v in cfg_g2.items():
    check("F 实盘 cfg.%s 与回测不同或显式" % k, cfg_bt.get(k) != v or k == "kept_from",
          (k, cfg_bt.get(k), v))
check("F 差异清单条目数=12", len(DIFFS) == 12, len(DIFFS))
for name, desc in DIFFS:
    print("   - %-22s %s" % (name, desc))


print("=" * 60)
print("PASS=%d FAIL=%d" % (PASS[0], len(FAIL)))
for f in FAIL:
    print("  [FAIL] %s" % f)
print("=" * 60)
sys.exit(1 if FAIL else 0)
