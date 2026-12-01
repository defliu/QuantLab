# coding: utf-8
"""各策略经营指标卡片：聚合各策略的资金池 / 累计收益 / 已实现·浮动 / 持仓 / 心跳，
单独推一张飞书 Card 2.0 卡片（供盘后复盘时一眼看清账户全景）。

数据源（运行时现读，无缓存）——两层，沙箱外优先（2026-10-16 T-20261016-001）：
  ① 沙箱外采集 qmt_account_metrics.py（xtquant 只读 + FormulaOutput 日志）：
     当日成交（remark 归属）、持仓数（code 集合归属）、build（日志）、心跳（日志 [HEART]/[hb]）。
     QMT 沙箱自闭环改造后策略不再回写 QMT_POOL，旧文件将停更 → 此层为主源。
  ② 旧文件兜底（过渡期；策略停写后为最后落盘值）：
     - Project_16 V1.3 : data/strategy_capital.json（资金池/已实现/浮动，仍为唯一源）
                         + D:/QMT_POOL/p16_v13_risk/state/heart_v13_<date>.json
                         + D:/QMT_POOL/p16_v13_risk/cmd/positions_cfg_v13_<date>.json
     - 价值小盘V2      : D:/QMT_POOL/v2_holdings_state.json + strategy_log_v2.txt（nav）
     - G2 大QMT文件桥  : D:/QMT_POOL/g2_bridge/g2_strategy_capital.json
                         + state/heart_<date>.json + data/reconcile_g2/*
     - 融合大QMT文件桥 : D:/QMT_POOL/p16_ensemble_bridge/ens_strategy_capital.json
                         + state/heart_<date>.json + data/reconcile_g2_ens/*
  资金池/已实现/浮动：现役两个内置执行壳（G2X/V13X）按各自账本口径计算——
    资金池 = 本金 100000 + 已实现（FIFO + 实盘费率）+ 持仓浮盈（账本成本 × 最新收盘价）。
    V1.3 的已实现直接调用 strategy_capital.calc_realized()（项目唯一权威口径）；
    G2 账本列序不同，用同一套费率函数做 FIFO。取不到时留空并注明原因，**不回退 0**。
    账户现金为共享资金无法按策略拆分，其余旧文件桥条目仍由旧文件提供（停写后为最后落盘值）。

各策略当日成交（买/卖笔数 + 成交明细表）：
  - 沙箱外：qmt_account_metrics deals（remark 归属），已验证与原文件源同口径。
  - 旧源（fallback）：V1.3 fills_v13_*.json / V2 reconcile orders_v2 / G2·融合 fills_*.json
（push_daily_summary_card 复用本模块的 loader 与成交源，单一事实源）

口径：累计收益 = (最新资金池 - 本金 100000) / 100000。
未部署策略（无 state 文件）按「未部署」如实标注，不臆造数据。

用法：
  python push_strategy_metrics_card.py               # 现读数据 → 推卡片
  python push_strategy_metrics_card.py --no-send     # 只打印卡片 JSON（不发送）
  python push_strategy_metrics_card.py --out card.json  # 发送前另存卡片 JSON
  python push_strategy_metrics_card.py --date 20261014

★ 2026-12-01（T-20261201-003）：恢复独立推送（16:55 工作日，Quant_P16_Metrics_Card），
  与 16:50 盘后复盘卡分离；沙箱 70180771 全内置壳 G2I 纳入现役合计。
"""
import argparse
import io
import json
import os
import re
import sys
import time

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

PROJECT = os.path.dirname(os.path.abspath(__file__))
if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)

import qmt_card as QC  # noqa: E402  卡片构建/发送出口
import qmt_account_metrics as QAM  # noqa: E402  沙箱外账户指标采集（xtquant + 日志）

POOL = r"D:/QMT_POOL"
CAP_BASE = 100000.0

V13_CAP = os.path.join(PROJECT, "data", "strategy_capital.json")
V13_HEART_DIR = os.path.join(POOL, "p16_v13_risk", "state")
V13_CMD_DIR = os.path.join(POOL, "p16_v13_risk", "cmd")

# ★ 2026-11-12（T-20261112-001 诚哥「方案2」）：V1.3 执行壳的真实成交账本。
#   与 p16_close_report.V13_LEDGER 是同一个文件、读法一致（都是 /report/v13
#   落的 67014907 账本、按 BUY-SELL 净额推持仓）。此前 collect_strategies
#   给 V13X 传 None，代码注释「V13 账本未接，持仓按 0 报」⇒ 经营指标段
#   恒显示 V1.3「持仓 0 只 / 资金池恰 ¥100,000 / 浮动 0」，而同一张盘后
#   复盘卡下半节【各策略账本净持仓】读本文件显示 V1.3 实有 5 只，自相矛盾。
V13_LEDGER = os.path.join(PROJECT, "data", "qmt_trade_log.csv")

# G2 执行壳真实成交账本（列序：time,account_id,code,side,vol,price,order_id,remark,reason，
# 与 V13 账本的 time,code,side,vol,price,score,order_id,account_id 不同）。
# 2026-12-01：卡片此前把 G2 已实现硬编码 0.0，权益低估真实已实现，见
# docs/reports/P16复盘卡片口径修正_20261201.md。
G2_LEDGER = os.path.join(POOL, "g2_bridge", "g2_trade_log.csv")

# 现役策略白名单（short）：主号 67014907 的两个内置执行壳 + 沙箱 70180771 的
# 全内置自闭环壳（G2I，2026-12-01 T-20261201-003 纳入）。
# 其余 2 条（价值小盘V2 / 融合内产版）都是文件桥时代或已退役
# （V2 已 10-22 清仓、ENS 10-30 搁置），不再计入合计。
# ★ 2026-12-02：Project_16 V1.3 的 legacy 条目已不再装配（V1.3 只认 V13X），
#   白名单里不存在 "V1.3"，卡片上不会再出现第二条 V1.3。
# 用 short 白名单硬判，不依赖 heartbeat —— 当日账户留档会把文件桥条目的
# heartbeat 刷成当日（日志 [HOLD] 解析），旧的「心跳>3天」停更判据会漏判，
# 已经发生 G2 内产版（资金池文件冻结在 10-30、¥93,501）混进合计的事故。
# G2I 现在走 _load_selfcontained（日志归集），不再读 QMT_POOL 旧文件。
ACTIVE_SHELL_SHORTS = ("G2X", "V13X", "G2I")

V2_STATE = os.path.join(POOL, "v2_holdings_state.json")
V2_LOG = os.path.join(POOL, "strategy_log_v2.txt")
V2_CAP = os.path.join(POOL, "v2_strategy_capital.json")
V2_HEART_DIR = POOL  # v2_heart_<date>.json 直落池根
V2_RECON_DIR = os.path.join(os.path.dirname(PROJECT), "Project_10_价值小盘V2", "data", "reconcile_v2")

G2_CAP = os.path.join(POOL, "g2_bridge", "g2_strategy_capital.json")
G2_HEART_DIR = os.path.join(POOL, "g2_bridge", "state")
G2_RECON_DIR = os.path.join(PROJECT, "data", "reconcile_g2")

ENS_CAP = os.path.join(POOL, "p16_ensemble_bridge", "ens_strategy_capital.json")
ENS_HEART_DIR = os.path.join(POOL, "p16_ensemble_bridge", "state")
ENS_RECON_DIR = os.path.join(PROJECT, "data", "reconcile_g2_ens")

# 成交源（与盘后总览同源；push_daily_summary_card 亦复用本模块）
V13_FILLS = os.path.join(POOL, "p16_v13_risk", "state", "fills_v13_%s.json")
G2_FILLS = os.path.join(POOL, "g2_bridge", "state", "fills_%s.json")
ENS_FILLS = os.path.join(POOL, "p16_ensemble_bridge", "state", "fills_%s.json")

# 已部署 4 个之外的策略（无 state 文件）→ 卡片底部如实标注「未部署」
NOT_DEPLOYED = ["ATR低波等权", "黄氏529主升浪", "全天候底仓"]


# ---------------- 读取工具 ----------------

def _read_json(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _latest_json(d, prefix, suffix=".json"):
    """目录下匹配 prefix 的最新文件全路径（按文件名排序取最后）；无则 None。"""
    try:
        files = sorted(f for f in os.listdir(d)
                       if f.startswith(prefix) and f.endswith(suffix))
    except Exception:
        files = []
    return os.path.join(d, files[-1]) if files else None


def _heart(d, prefix, date):
    """先精确命中当日，回退最近一份。"""
    exact = _read_json(os.path.join(d, "%s%s.json" % (prefix, date)))
    if exact:
        return exact
    return _read_json(_latest_json(d, prefix)) or {}


def _pick_json(d, prefix, date):
    """先精确命中当日，回退最近一份。"""
    exact = _read_json(os.path.join(d, "%s%s.json" % (prefix, date)))
    if exact:
        return exact
    return _read_json(_latest_json(d, prefix)) or {}


def _bridge_fills(path):
    """读桥的 fills_<date>.json，取 FILLED 且 vol>0。返回 [{action,code,vol,price,status}]。"""
    d = _read_json(path) or {}
    fills = []
    for x in (d.get("fills") or []):
        if str(x.get("status") or "").upper() != "FILLED":
            continue
        if int(x.get("vol") or 0) <= 0:
            continue
        fills.append({"action": x.get("action"), "code": x.get("code"),
                      "vol": x.get("vol"), "price": x.get("price"),
                      "status": x.get("status")})
    return fills


def _v2_fills(recon):
    """从 reconcile_v2 的 orders_v2 取当日成交（traded_volume>0）。
    方向取自 remark（strategy_v2.py 写「V2买入/V2卖出」）。"""
    fills = []
    for o in (recon.get("orders_v2") or []):
        traded = int(o.get("traded_volume") or 0)
        if traded <= 0:
            continue
        rk = str(o.get("remark") or "")
        action = "BUY" if "买入" in rk else ("SELL" if "卖出" in rk else "")
        fills.append({"action": action, "code": o.get("code"), "vol": traded,
                      "price": o.get("price"), "status": o.get("status")})
    return fills


def _count(fills):
    buy = sum(1 for f in fills if f.get("action") == "BUY")
    sell = sum(1 for f in fills if f.get("action") == "SELL")
    return buy, sell


def _hhmm(ts):
    ts = (ts or "").strip()
    return ts[:16] if len(ts) >= 16 else ts


# ---------------- 沙箱外采集层（T-20261016-001） ----------------

def _sandbox_metrics(date):
    """优先现采（xtquant 只读 + FormulaOutput 日志），失败回退当日留档。

    现采成功即写留档（同日幂等覆盖）→ 任何一次卡片推送都顺带维护档案，
    卡片失败也不丢当日数据（T-20261016-001：模拟端 deal/order 仅当日，留档是跨日统计刚需）。
    采集/回退均失败返回 {}（各 loader 自动退回旧文件源，不阻断卡片）。
    """
    try:
        m = QAM.collect(date, dry_run=False, write=True)
        if m and any(a.get("connected") for a in (m.get("accounts") or [])):
            return m
    except Exception as e:
        print("[SANDBOX] 现采失败, 回退留档: %r" % (e,))
    try:
        m = QAM.load(date)
        if m:
            print("[SANDBOX] 使用当日留档 %s" % m.get("generated_at", ""))
            return m
    except Exception:
        pass
    return {}


def _sb_account_ok(m, tag):
    """策略 tag 对应账号是否连通（V13/V2=67014907，G2I/ENSI/ATR=70180771）。

    账号未连通时沙箱数据为空壳，返回 False → loader 退回旧文件源。
    """
    want = "67014907" if tag in ("V13", "V2") else "70180771"
    for a in (m.get("accounts") or []):
        if a.get("account_id") == want:
            return bool(a.get("connected"))
    return False


def _slice_txt(m, tag):
    """版本切片文案：内产版独立口径（基线→当前）或文件桥版历史。"""
    if not m:
        return ""
    sl = ((m.get("version_slice") or {}).get("slice") or {}).get(tag)
    if not sl:
        return ""
    if sl.get("version") != "inprod":
        return "版本 文件桥版(历史) · build %s" % (sl.get("build") or "—")
    if sl.get("pnl_since_baseline") is None:
        return "版本 内产版 · build %s · 基线缺失" % (sl.get("build") or "—")
    return ("**内产版独立业绩** 自 %s 基线 %s → 现 %s　Δ%s（%+.2f%%）"
            % (sl.get("baseline_date") or "—",
               _money(sl.get("baseline_capital")),
               _money(sl.get("current_capital")),
               _signed(sl.get("pnl_since_baseline")),
               float(sl.get("return_since_baseline") or 0) * 100))


def _sb_fills(m, tag):
    """沙箱成交 → 卡片 fills 格式 [{action,code,vol,price,status}]。

    账号未连通或 tag 缺失返回 None（loader 保留旧文件源）；
    连通则返回列表（可为空=当日无成交，如实覆盖）。
    """
    if not m or not _sb_account_ok(m, tag):
        return None
    s = (m.get("strategies") or {}).get(tag)
    if s is None:
        return None
    return [{"action": f.get("action"), "code": f.get("code"),
             "vol": f.get("vol"), "price": f.get("price"), "status": "FILLED"}
            for f in (s.get("fills") or []) if f.get("vol")]


def _sb_hold(m, tag):
    """持仓数：账户连通用账户真相；第二实例无直连时退回日志 [HOLD] 计数。"""
    if not m:
        return None
    s = (m.get("strategies") or {}).get(tag) or {}
    h = s.get("hold")
    if h is not None:
        return h
    hh = ((m.get("log") or {}).get("holds") or {}).get(tag)
    return hh.get("n") if hh else None


def _sb_float(m, tag):
    """沙箱实时浮动（账户市值 − 成本×股数）。账号未连通返回 None（保留旧文件值）。"""
    if not m or not _sb_account_ok(m, tag):
        return None
    s = (m.get("strategies") or {}).get(tag) or {}
    return s.get("float_pnl")


def _sb_cost_src(m, tag):
    """浮动/市值的来源：account=账户真实持仓；unavailable=无来源（不可当 0 用）。"""
    s = ((m.get("strategies") or {}).get(tag)) or {}
    return s.get("cost_src") or ""


def _sb_money(m, tag):
    """沙箱 (持仓市值, 持仓成本)。账号未连通或无真实持仓数据返回 (None, None)。"""
    if not m or not _sb_account_ok(m, tag) or _sb_cost_src(m, tag) != "account":
        return None, None
    s = (m.get("strategies") or {}).get(tag) or {}
    return s.get("market_value"), s.get("cost")


def _sb_build(m, tag):
    s = ((m.get("strategies") or {}).get(tag)) or {}
    return s.get("build") or ""


def _sb_heartbeat(m, tag):
    s = ((m.get("strategies") or {}).get(tag)) or {}
    h = s.get("heart") or {}
    return h.get("ts") or ""


# ---------------- 各策略加载 ----------------

def _latest_close(codes):
    """最新可得收盘价 {code: (close, asof_date)}。读主库 D:/astock（缺失返回空）。"""
    if not codes:
        return {}
    try:
        import data_config as DC
        df = DC.read_main_daily(columns=["close"])
        idx = df.index
        dates = sorted(set(idx.get_level_values(0)))
        if not dates:
            return {}
        asof = dates[-1]
        sub = df.xs(asof, level=0)["close"]
        out = {}
        for c in codes:
            try:
                v = float(sub.loc[c])
            except Exception:
                continue
            if v > 0:
                out[c] = (v, str(asof)[:10])
        return out
    except Exception as e:
        print("    [WARN] 取收盘价失败（浮动按缺省处理）: %s" % (str(e)[:60],))
        return {}


def _ledger_fills(csv_path, date):
    """从账本 CSV 取**当日**成交（YYYYMMDD）。

    ★ 2026-11-02 为什么要这条：卡片原先把「当日成交」只认日志里的 `FILL` 行。
      而 11-02 主号那笔 603986 因为 passorder remark 没落 m_strRemark，执行壳打的是
      `FILL? ...（非本策略，不回写）`，日志里**没有 FILL 行** ⇒ 卡片显示「成交 0 笔」，
      但客户端主日志 `npos: 100` 和账本补录都证明这笔确实成交了。
      账本是策略自己的成交记录（已人工核验补录），应当作为成交的**主源**之一。
    """
    import csv as _csv
    if not os.path.exists(csv_path):
        return []
    out = []
    try:
        with io.open(csv_path, encoding="utf-8-sig", newline="") as f:
            for r in _csv.DictReader(f):
                t = (r.get("time") or "").strip()
                if not t.replace("-", "").replace(" ", "").startswith(date):
                    continue
                try:
                    vol = int(float(r.get("vol") or 0))
                    px = float(r.get("price") or 0)
                except (TypeError, ValueError):
                    continue
                code = (r.get("code") or "").strip()
                side = (r.get("side") or "").strip().upper()
                if not code or vol <= 0 or side not in ("BUY", "SELL"):
                    continue
                out.append({"action": side, "code": code, "vol": vol, "price": px,
                            "status": "账本"})
    except Exception as e:
        print("    [WARN] 账本成交读取失败 %s: %s" % (csv_path, str(e)[:60]))
    return out


def _read_ledger_rows(path):
    """账本 CSV → DictReader 行列表。返回 (rows, 原因)；不可读时 rows 为 None。

    ★ 2026-12-01：卡片原先把执行壳「已实现」硬编码 0.0，资金池只算浮动，
      V1.3 因此虚高 2.9 万。算不出来时必须留空并说明原因，**绝不回退 0**。
    """
    import csv as _csv
    if not path:
        return None, "账本路径为空"
    if not os.path.exists(path):
        return None, "账本不存在"
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return list(_csv.DictReader(f)), ""
    except Exception as e:
        return None, "账本读取失败: %s" % str(e)[:80]


def _fifo_realized(rows, exclude_codes, buy_fee, sell_fee):
    """按 FIFO + 实盘费率算已实现盈亏（镜像 strategy_capital.calc_realized 口径）。

    买入按含费成本入账（成交额 + 买入费），卖出按净回笼（成交额 − 卖出费）；
    price=0 的 SELL 只消耗成本层、不计该笔盈亏；exclude_codes 整条跳过。
    V1.3 走 `strategy_capital.calc_realized()`，本函数只服务列序不同的 G2 账本。
    """
    from collections import defaultdict, deque
    q = defaultdict(deque)          # code -> deque[[vol, 含费成本/股]]
    realized = 0.0
    excl = set(exclude_codes or ())
    for r in sorted(rows or [], key=lambda x: (x.get("time") or "")):
        code = (r.get("code") or "").strip()
        side = (r.get("side") or "").strip().upper()
        if not code or code in excl:
            continue
        try:
            vol = int(float(r.get("vol") or 0))
            price = float(r.get("price") or 0)
        except (TypeError, ValueError):
            continue
        if vol <= 0:
            continue
        if side == "BUY":
            amt = price * vol
            q[code].append([vol, (amt + buy_fee(amt, code)) / vol])
        elif side == "SELL":
            sell_vol = vol
            while sell_vol > 0 and q[code]:
                lot = q[code][0]
                take = min(lot[0], sell_vol)
                if price > 0:
                    sell_amt = price * take
                    realized += (sell_amt - sell_fee(sell_amt, code)) - lot[1] * take
                sell_vol -= take
                lot[0] -= take
                if lot[0] <= 0:
                    q[code].popleft()
    return realized


def _realized_v13():
    """V1.3 已实现：直接调项目唯一权威口径 strategy_capital.calc_realized()。"""
    try:
        import strategy_capital as SC
    except Exception as e:
        return None, "strategy_capital 导入失败: %s" % str(e)[:60]
    try:
        return round(float(SC.calc_realized()), 2), ""
    except Exception as e:
        return None, "calc_realized 计算失败: %s" % str(e)[:60]


def _realized_g2():
    """G2 已实现：读 G2 账本（列序与 V13 不同），用同一套实盘费率做 FIFO。"""
    try:
        import strategy_capital as SC
        buy_fee, sell_fee = SC._buy_fee, SC._sell_fee
        excl = getattr(SC, "EXCLUDE_CODES", None) or {"300684.SZ"}
    except Exception as e:
        return None, "实盘费率口径不可用: %s" % str(e)[:60]
    rows, err = _read_ledger_rows(G2_LEDGER)
    if rows is None:
        return None, err
    try:
        return round(_fifo_realized(rows, excl, buy_fee, sell_fee), 2), ""
    except Exception as e:
        return None, "G2 FIFO 计算失败: %s" % str(e)[:60]


def _realized_for(short):
    """按执行壳 short 分派已实现口径。返回 (金额, 不可得原因)。"""
    if short == "V13X":
        return _realized_v13()
    if short == "G2X":
        return _realized_g2()
    return None, "未知执行壳 %s，未接已实现口径" % short


def _ledger_positions(csv_path):
    """从账本 CSV（g2_trade_log）按 BUY-SELL 净额推导持仓；FIFO 成本。"""
    import csv as _csv
    if not os.path.exists(csv_path):
        return {}
    buys, vols = {}, {}
    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            for r in _csv.DictReader(f):
                code = (r.get("code") or "").strip()
                side = (r.get("side") or "").strip().upper()
                try:
                    vol = int(float(r.get("vol") or 0))
                    px = float(r.get("price") or 0)
                except (TypeError, ValueError):
                    continue
                if not code or vol <= 0 or px <= 0 or side not in ("BUY", "SELL"):
                    continue
                if side == "BUY":
                    buys.setdefault(code, []).append([vol, px])
                    vols[code] = vols.get(code, 0) + vol
                else:
                    left = vol
                    for lot in buys.get(code, []):
                        if left <= 0:
                            break
                        take = min(lot[0], left)
                        lot[0] -= take
                        left -= take
                    vols[code] = max(0, vols.get(code, 0) - vol)
    except Exception as e:
        print("    [WARN] 账本读取失败 %s: %s" % (csv_path, str(e)[:60]))
        return {}
    out = {}
    for c, v in vols.items():
        if v <= 0:
            continue
        lots = [l for l in buys.get(c, []) if l[0] > 0]
        cost = (sum(l[0] * l[1] for l in lots) / sum(l[0] for l in lots)) if lots else 0.0
        out[c] = {"vol": v, "cost": round(cost, 4)}
    return out


def _load_exec_shell(date, m, tag, name, short, ledger_csv, note="", realized_loader=None):
    """主号执行壳（G2_EXEC / V13_EXEC）：运行版本 + 持仓 + 当日成交。

    ★ 持仓口径：执行壳的 POS 自报是**整个账号**的（G2/V13 共用 67014907），
      不能按模型直接切分 ⇒ 这里用**各自账本**推导持仓（G2=g2_trade_log.csv；
      V13=qmt_trade_log.csv，2026-11-12 方案2 接上，此前传 None 恒报 0 只），
      POS 只用来佐证「账号级真相」并计数校验，不参与资金池/浮动计算。

    ★ 2026-12-01（资金池口径修正）：资金池 = 本金 + **已实现** + 浮动。
      旧实现 `capital = CAP_BASE + float_pnl` 漏算已实现，V1.3 虚高 2.9 万。
      已实现由 realized_loader（默认按 short 分派）提供；取不到时 capital 置
      None 并写明原因，**绝不回退 0.0**——静默当 0 正是本次事故的根因。
    """
    log = (m or {}).get("log") or {}
    builds = log.get("builds") or {}
    holds = log.get("holds") or {}
    log_fills = log.get("fills") or {}
    pos = _ledger_positions(ledger_csv) if ledger_csv else {}
    codes = list(pos)
    px = _latest_close(codes) if codes else {}
    mv = 0.0
    cost_total = 0.0
    px_asof = ""
    miss = []
    for c, v in pos.items():
        cost_total += v["vol"] * v["cost"]
        p = px.get(c)
        if p is None:
            miss.append(c)
            mv += v["vol"] * v["cost"]
        else:
            mv += v["vol"] * p[0]
            px_asof = p[1]
    float_pnl = (mv - cost_total) if pos else 0.0
    loader = realized_loader or _realized_for
    try:
        realized, realized_note = loader(short)
    except Exception as e:
        realized, realized_note = None, "已实现取数异常: %s" % str(e)[:60]
    if realized is None:
        capital = None
        realized_note = realized_note or "已实现不可得"
    else:
        capital = round(CAP_BASE + float(realized) + float_pnl, 2)
        realized_note = ""
    fills = [{"action": f.get("action"), "code": f.get("code"), "vol": f.get("vol"),
              "price": f.get("price"), "status": "FILLED"} for f in (log_fills.get(tag) or [])]
    # ★ 账本成交兜底（remark 未落 m_strRemark 时日志里只有 FILL?，见 _ledger_fills 注释）
    if ledger_csv:
        _seen = set((f["action"], f["code"], int(f["vol"] or 0), round(float(f["price"] or 0), 2))
                    for f in fills)
        for f in _ledger_fills(ledger_csv, date):
            k = (f["action"], f["code"], int(f["vol"] or 0), round(float(f["price"] or 0), 2))
            if k not in _seen:
                fills.append(f)
                _seen.add(k)
    n_buy = sum(1 for f in fills if f["action"] == "BUY")
    n_sell = sum(1 for f in fills if f["action"] == "SELL")
    acct_pos_n = (holds.get(tag) or {}).get("n")
    vs = "执行壳 live · 内置 passorder"
    if acct_pos_n is not None:
        vs += " · 账号POS自报 %d 只" % acct_pos_n
    if miss:
        vs += " · 缺价 %d 只(按成本计)" % len(miss)
    if px_asof:
        vs += " · 价格asof %s" % px_asof
    if note:
        vs += " · " + note
    out = {
        "name": name, "short": short,
        "channel": "主号 67014907 · 内置执行壳",
        "capital": capital, "realized": realized, "float": float_pnl,
        "hold": len(pos), "mv": mv if pos else None,
        "buy": n_buy, "sell": n_sell, "fills": fills,
        "heartbeat": (holds.get(tag) or {}).get("ts") or "",
        "build": builds.get(tag) or "",
        "version_slice": vs,
        "derived": "已实现(账本FIFO+实盘费率) + 浮动(账本成本×收盘价)",
    }
    if realized_note:
        out["realized_note"] = realized_note
    return out


def _load_v13(date, m=None):
    cap = _read_json(V13_CAP) or {}
    heart = _heart(V13_HEART_DIR, "heart_v13_", date)
    pos = _pick_json(V13_CMD_DIR, "positions_cfg_v13_", date)
    hold = len([p for p in (pos.get("positions") or [])
                if int(p.get("vol", 0) or 0) > 0])
    fills = _bridge_fills(V13_FILLS % date)
    # 沙箱外优先：成交/持仓/build/心跳（策略停写后旧文件停更）
    sb_hold = _sb_hold(m, "V13") if m else None
    sb_fills = _sb_fills(m, "V13") if m else None
    sb_build = _sb_build(m, "V13") if m else ""
    sb_hb = _sb_heartbeat(m, "V13") if m else ""
    if sb_hold is not None:
        hold = sb_hold
    if sb_fills is not None:
        fills = sb_fills
    buy, sell = _count(fills)

    realized = cap.get("realized")
    float_ = cap.get("float_pnl")
    mv = None
    derived = False
    # 沙箱实时浮动优先（账户市值−成本，2026-10-16 截图核对：旧文件浮动失真）
    sb_float = _sb_float(m, "V13") if m else None
    if sb_float is not None:
        float_ = sb_float
        mv, _c = _sb_money(m, "V13")
        if realized is not None:
            capital = round(CAP_BASE + float(realized) + float(sb_float), 2)
            derived = "已实现(文件) + 浮动(账户实时)"
        else:
            capital = cap.get("capital")
    else:
        capital = cap.get("capital")

    return {
        "short": "V1.3",
        "name": "Project_16 V1.3",
        "channel": "miniQMT · 67014907",
        "capital": capital,
        "realized": realized,
        "float": float_,
        "derived": derived,
        "mv": mv,
        "hold": hold,
        "buy": buy, "sell": sell, "fills": fills,
        "heartbeat": sb_hb or heart.get("last_heartbeat", ""),
        "build": sb_build or heart.get("build_tag", ""),
        "asof": cap.get("updated_at", ""),
    }


def _load_v2(date, mets=None):
    # 参数名 mets：函数体下方有 `m = re.search(...)`，与沙箱 metrics 参数同名会互相覆盖
    st = _read_json(V2_STATE) or {}
    holdings = st.get("holdings") or {}
    entry = st.get("entry_prices") or {}
    hold = len([c for c, v in holdings.items() if float(v or 0) > 0])

    # 原生产物优先（2026-10-14 起 V2 自报 capital/heart，与其他 3 个策略同构）；
    # 缺失则回退「日志 nav + 账本反推」（旧版策略兼容）。
    cap_native = _read_json(V2_CAP) or {}
    heart = _heart(V2_HEART_DIR, "v2_heart_", date)
    recon = _pick_json(V2_RECON_DIR, "reconcile_v2_", date)

    nav = None
    hb = ""          # 日志兜底心跳
    log_build = ""   # 日志兜底 build（[init] 行，取最后一个）
    try:
        with open(V2_LOG, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.search(r"nav=([0-9.]+)", line)
                if m:
                    nav = float(m.group(1))
                    hb = line.strip()[:19]
                mb = re.search(r"\[init\].*?\bbuild=([A-Za-z0-9\-]+)", line)
                if mb:
                    log_build = mb.group(1)
    except Exception:
        pass

    cash = st.get("cash")
    # 账本反推（旧版回退口径）。资金池 = 现金 + 持仓市值；浮动 = 持仓市值 − 持仓成本：
    #   cost     = Σ entry_price × 持股数
    #   realized = cash + cost − 本金       （不依赖 nav，精确）
    #   float    = (资金池 − cash) − cost   （依赖 nav，日志 3 位小数 → ±50 元粒度）
    # 任一持仓缺 entry_price（账本不完整）则整体留空，不臆造。
    cost = realized = float_ = None
    if cash is not None:
        _cost = 0.0
        complete = True
        for c, v in holdings.items():
            v = float(v or 0)
            if v <= 0:
                continue
            px = entry.get(c)
            if px is None:
                complete = False
                break
            _cost += float(px) * v
        if complete:
            cost = round(_cost, 2)
            realized = round(float(cash) + cost - CAP_BASE, 2)

    capital = cap_native.get("capital")
    if capital is None:
        capital = round(CAP_BASE * nav, 2) if nav else None
    # 原生 realized/float 优先（精确到元），否则用反推值
    if cap_native.get("realized") is not None:
        realized = cap_native.get("realized")
    if cap_native.get("float_pnl") is not None:
        float_ = cap_native.get("float_pnl")
    elif capital is not None and cash is not None and cost is not None:
        float_ = round(float(capital) - float(cash) - cost, 2)

    mv = None
    if capital is not None and cash is not None:
        mv = round(float(capital) - float(cash), 2)

    # 对账视角（reconcile_v2_<date>.json）：交叉持仓（同账号他策略）/ 孤儿 / 异常
    cross = recon.get("cross_strategy") or []
    orphans = recon.get("orphans") or []
    issues = recon.get("issues") or []
    recon_txt = ""
    if recon:
        seg = []
        if cross:
            tag = "V1.3" if (recon.get("v13_hold_codes") or []) else "他策略"
            seg.append("交叉 %d只(%s)" % (len(cross), tag))
        if orphans:
            seg.append("孤儿 %d只" % len(orphans))
        seg.append("对账正常" if not issues else "对账异常 %d" % len(issues))
        recon_txt = " · ".join(seg)

    fills = _v2_fills(recon)
    buy, sell = _count(fills)
    pending = heart.get("pending_count")
    derived = False
    sb_hold = _sb_hold(mets, "V2") if mets else None
    sb_fills = _sb_fills(mets, "V2") if mets else None
    sb_build = _sb_build(mets, "V2") if mets else ""
    sb_hb = _sb_heartbeat(mets, "V2") if mets else ""
    sb_float = _sb_float(mets, "V2") if mets else None
    if sb_hold is not None:
        hold = sb_hold
    if sb_fills is not None:
        fills = sb_fills
        buy, sell = _count(fills)
    # 沙箱实时浮动优先（账户市值−成本；2026-10-16 截图核对：旧 nav 反推浮动失真）
    if sb_float is not None:
        float_ = sb_float
        mv, _c = _sb_money(mets, "V2")
        if realized is not None:
            capital = round(CAP_BASE + float(realized) + float(sb_float), 2)
            derived = "已实现(文件) + 浮动(账户实时)"
    return {
        "short": "价值小盘V2",
        "name": "价值小盘V2",
        "channel": "QMT单文件 · 67014907",
        "capital": capital,
        "realized": realized,
        "float": float_,
        "derived": derived if derived else
                   (cap_native.get("realized") is None and realized is not None),
        "cost": cost,
        "mv": mv,
        "hold": hold,
        "buy": buy, "sell": sell, "fills": fills,
        "pending": pending,
        "suspended": len(heart.get("suspended_sells") or []),
        "recon": recon_txt,
        "heartbeat": sb_hb or heart.get("last_heartbeat", "") or hb,
        "build": sb_build or heart.get("build_tag", "") or cap_native.get("build_tag", "") or log_build,
        "asof": cap_native.get("updated_at", "") or (heart.get("last_heartbeat", "") or hb),
        "cash": cash,
        "nav": nav if nav is not None else heart.get("nav"),
        "nav_peak": st.get("nav_peak"),
    }


def _load_bridge(cap_path, heart_dir, heart_prefix, recon_dir, recon_prefix,
                 date, name, channel, fills_path=None, short=None, sb_tag=None, m=None):
    cap = _read_json(cap_path) or {}
    heart = _heart(heart_dir, heart_prefix, date)
    realized = float_ = None
    m_re = re.search(r"realized=(-?\d+(?:\.\d+)?)\s+float=(-?\d+(?:\.\d+)?)",
                     str(cap.get("note", "") or ""))
    if m_re:
        realized = float(m_re.group(1))
        float_ = float(m_re.group(2))
    recon = _pick_json(recon_dir, recon_prefix, date)
    hold = len([c for c, v in (recon.get("ledger") or {}).items()
                if int(v or 0) > 0])
    fills = _bridge_fills(fills_path % date) if fills_path else []
    buy, sell = _count(fills)
    sb_hold = _sb_hold(m, sb_tag) if (m and sb_tag) else None
    sb_fills = _sb_fills(m, sb_tag) if (m and sb_tag) else None
    sb_build = _sb_build(m, sb_tag) if (m and sb_tag) else ""
    sb_hb = _sb_heartbeat(m, sb_tag) if (m and sb_tag) else ""
    sb_float = _sb_float(m, sb_tag) if (m and sb_tag) else None
    if sb_hold is not None:
        hold = sb_hold
    if sb_fills is not None:
        fills = sb_fills
        buy, sell = _count(fills)
    # 沙箱实时浮动优先（账户市值−成本；2026-10-16 截图核对：旧文件浮动失真）
    mv = None
    derived = False
    capital = cap.get("capital")
    # 仅在确有账户侧浮动数据时才用派生口径；第二实例无 xtquant 直连时
    # sb_float 恒为 0/None，必须保留 capital 文件原值，否则会凭空算出假回撤
    if sb_float is not None and _sb_account_ok(m, sb_tag) and _sb_cost_src(m, sb_tag) == "account":
        float_ = sb_float
        mv, _c = _sb_money(m, sb_tag)
        if realized is not None:
            capital = round(CAP_BASE + float(realized) + float(sb_float), 2)
            derived = "已实现(文件) + 浮动(账户实时)"
    return {
        "short": short or name,
        "name": name,
        "channel": channel,
        "capital": capital,
        "realized": realized,
        "float": float_,
        "derived": derived,
        "mv": mv,
        "hold": hold,
        "buy": buy, "sell": sell, "fills": fills,
        "heartbeat": sb_hb or heart.get("last_heartbeat", ""),
        "build": sb_build or heart.get("build_tag", ""),
        "asof": cap.get("updated_at", ""),
        "version_slice": _slice_txt(m, sb_tag) if sb_tag else "",
    }


def _load_selfcontained(date, m, tag="G2I", name="G2 全内置(沙箱)",
                        short="G2I", channel="沙箱 70180771 · 全内置自闭环"):
    """沙箱全内置壳（STRATEGY_P16_G2_SELFCONTAINED）：从 FormulaOutput 日志归集。

    ★ 2026-12-01（T-20261201-003）：G2I 已改为 QMT 内自闭环，不再回写
      `D:/QMT_POOL/g2_sbx_selfcontained/`（该目录实测不存在），`_load_bridge`
      依赖的 capital / recon / fills 文件全停更。唯一活数据源是 qmt_account_metrics
      对沙箱日志的归集（remark 归属 + [POOL]/[HOLD]/[FILL] 行）。

    口径（缺就留 None / 「数据缺口」，绝不臆造 0）：
      资金池   ← 日志 [POOL] 自报（固定 10 万池）；缺失标 data_gap
      持仓     ← 日志 [HOLD]（唯一旁路源；第二实例无 xtquant 直连）
      当日成交 ← 日志 [FILL]（vol=N px=X，status=FILLED）
      浮动     ← Σ vol×(astock 收盘 − cost) 派生；缺价只统计有价的，并留痕
      已实现   ← 日志无 realized/pnl 口径 ⇒ 恒 None（卡片显示「—」）
    """
    log = (m or {}).get("log") or {}
    holds = log.get("holds") or {}
    log_fills = log.get("fills") or {}
    pools = log.get("pools") or {}
    strat = ((m or {}).get("strategies") or {}).get(tag) or {}

    pool = pools.get(tag) or {}
    capital = pool.get("capital")
    capital_src = "FormulaOutput [POOL]"
    data_gap = None
    if capital is None:
        # 归集层已把 [POOL] 写进 strategies[tag].capital（capital_src=log_pool），
        # 兜底再读一次；两处都没有才是真缺口。
        if strat.get("capital_src") == "log_pool" and strat.get("capital") is not None:
            capital = strat.get("capital")
            pool = {"key": strat.get("pool_key"), "snap": strat.get("pool_snap"),
                    "ts": strat.get("pool_ts")}
        else:
            data_gap = "沙箱日志无 [POOL] 资金池自报"
            capital_src = "FormulaOutput [POOL] 缺失"

    hold_obj = holds.get(tag) or {}
    items = [i for i in (hold_obj.get("items") or []) if int(i.get("vol") or 0) > 0]
    hold = hold_obj.get("n")
    if hold is None:
        hold = len(items) if items else (strat.get("hold") if strat else None)
    if not items and strat.get("hold_src") == "log_hold":
        hold = strat.get("hold")

    px = _latest_close([i["code"] for i in items]) if items else {}
    mv = 0.0
    cost_total = 0.0
    priced = 0
    miss = []
    px_asof = ""
    for it in items:
        _cost = float(it.get("cost") or 0) * int(it.get("vol") or 0)
        cost_total += _cost
        p = px.get(it["code"])
        if p is None:
            miss.append(it["code"])
            mv += _cost  # 缺价按成本计，不制造假盈亏
        else:
            mv += int(it["vol"]) * p[0]
            px_asof = p[1]
            priced += 1
    float_pnl = round(mv - cost_total, 2) if (items and priced) else None

    fills = [{"action": f.get("action"), "code": f.get("code"),
              "vol": f.get("vol"), "price": f.get("price"), "status": "FILLED"}
             for f in (log_fills.get(tag) or []) if int(f.get("vol") or 0) > 0]
    if not fills and strat.get("fills"):
        # 归集层 strategies[tag].fills 是 remark 归属的成交（xtquant 可读时更全）
        fills = [{"action": f.get("action"), "code": f.get("code"),
                  "vol": f.get("vol"), "price": f.get("price"),
                  "status": f.get("status") or "FILLED"}
                 for f in strat["fills"] if int(f.get("vol") or 0) > 0]
    n_buy, n_sell = _count(fills)

    derived = "浮动由 HOLD×astock 收盘派生（已实现日志无口径）"
    if miss:
        derived += " · 缺价 %d 只(按成本计)" % len(miss)
    vs = "全内置自闭环 · 日志归集"
    if pool.get("key"):
        vs += " · 池 %s" % pool["key"]
    if pool.get("snap") is not None and capital is not None:
        vs += " · snap %s" % _money(pool.get("snap"))
    if data_gap:
        vs += " · 数据缺口：%s" % data_gap

    return {
        "name": name, "short": short, "channel": channel,
        "capital": capital,
        "capital_basis": "fixed",
        "realized": None,
        "float": float_pnl,
        "derived": derived,
        "mv": round(mv, 2) if items else None,
        "cost": round(cost_total, 2) if items else None,
        "hold": int(hold) if hold is not None else 0,
        "buy": n_buy, "sell": n_sell, "fills": fills,
        "heartbeat": hold_obj.get("ts") or "",
        "build": _sb_build(m, tag) or strat.get("build") or "",
        "version_slice": vs,
        "asof": hold_obj.get("ts") or pool.get("ts") or "",
        "data_src": capital_src + " + [HOLD]/[FILL]",
        "data_gap": data_gap,
    }


# ---------------- 数值格式化 ----------------

def _fmt(x, nd=2):
    try:
        return ("%." + str(nd) + "f") % float(x)
    except (TypeError, ValueError):
        return "—"


def _money(x):
    try:
        return "¥{:,.0f}".format(float(x))
    except (TypeError, ValueError):
        return "—"


def _money2(x):
    """精确到分（策略级资金池用；合计行仍用 _money 保持历史口径）。"""
    try:
        return "¥{:,.2f}".format(float(x))
    except (TypeError, ValueError):
        return "—"


def _signed(x, nd=0):
    try:
        return ("{:+,." + str(nd) + "f}").format(float(x))
    except (TypeError, ValueError):
        return "—"


def _signed_pct(x, nd=2):
    """盈亏比例：金额 / 本金 10 万 × 100%。"""
    try:
        return ("{:+,." + str(nd) + "f}%").format(float(x) / CAP_BASE * 100)
    except (TypeError, ValueError, ZeroDivisionError):
        return "—"


def _signed_with_pct(x, nd=0):
    """「金额（比例）」组合，如 +1,234（+1.23%）；缺失返回 —。"""
    if x is None:
        return "—"
    return "%s（%s）" % (_signed(x, nd), _signed_pct(x))


def _pnl_txt(s, key):
    """已实现/浮动渲染：有值给「金额（比例）」；缺失给「—（原因）」，不写 0。"""
    val = s.get(key)
    if val is not None:
        return _signed_with_pct(val, 2)
    reason = s.get("%s_note" % key) or "不可得"
    return "—（%s）" % reason


def _cum_pct(capital):
    try:
        return (float(capital) / CAP_BASE - 1) * 100
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _equity(s):
    """策略权益口径：资金池 + 未滚入资金池的浮动。

    ★ 2026-12-01（T-20261201-003）：G2X/V13X 的资金池本身已是「本金+浮动」，
      权益=资金池；G2I 是固定 10 万池（不随盈亏滚动），浮动必须单独加上，
      否则其 +3,433 不进综合累计，合计收益会被读成「G2I 没赚钱」。
    """
    cap = s.get("capital")
    if cap is None:
        return None
    if s.get("capital_basis") == "fixed" and s.get("float") is not None:
        return float(cap) + float(s["float"])
    return float(cap)


def _color(cum):
    # A 股配色惯例（2026-10-14 全局统一）：红涨绿跌 —— 上涨/盈利=红，下跌/亏损=绿
    if cum is None:
        return "grey"
    if cum > 0.05:
        return "red"
    if cum < -0.05:
        return "green"
    return "grey"


# ---------------- 卡片构建 ----------------

def _trade_txt(s):
    """成交笔数行：买/卖来源缺失标「—」（与盘后总览同口径）。"""
    if s.get("buy") is None:
        return "—"
    return "%d笔（买%d/卖%d）" % (int(s["buy"]) + int(s["sell"]),
                                  int(s["buy"]), int(s["sell"]))


def _block(s):
    cum = _cum_pct(s.get("capital"))
    color = _color(cum)
    # 固定池（沙箱全内置壳）资金池不随盈亏滚动，累计收益无口径 ⇒ 不报 0.00%
    if s.get("capital_basis") == "fixed":
        cum_txt = "—（固定基数）"
    else:
        cum_txt = ("%+.2f%%" % cum) if cum is not None else "—"
    lines = [
        {"tag": "markdown",
         "content": "**%s**　<font color='grey'>%s</font>" % (s["name"], s["channel"])},
        {"tag": "markdown",
         "content": "资金池 **%s**　累计 <font color='%s'>%s</font>　持仓 %d只　成交 %s"
                    % (_money2(s.get("capital")), color, cum_txt,
                       int(s.get("hold") or 0), _trade_txt(s))},
    ]
    parts = []
    if s.get("realized") is not None or s.get("float") is not None:
        parts.append("已实现 %s / 浮动 %s"
                     % (_pnl_txt(s, "realized"), _pnl_txt(s, "float")))
    elif s.get("realized_note"):
        parts.append("已实现 %s" % _pnl_txt(s, "realized"))
    if s.get("derived"):
        # 可为 True（默认「由账本反推」）或自定义字符串
        parts.append(s["derived"] if isinstance(s["derived"], str)
                     else "已实现/浮动由账本反推")
    if s.get("version_slice"):
        parts.append(s["version_slice"])
    if s.get("mv") is not None:
        parts.append("持仓市值 %s" % _money(s.get("mv")))
    if s.get("cash") is not None:
        parts.append("现金 %s" % _money(s.get("cash")))
    if s.get("nav") is not None:
        parts.append("nav %s（峰 %s）" % (_fmt(s.get("nav"), 4), _fmt(s.get("nav_peak"), 4)))
    if s.get("pending"):
        parts.append("待成交 %d" % int(s["pending"]))
    if s.get("suspended"):
        parts.append("暂缓卖出 %d" % int(s["suspended"]))
    if s.get("recon"):
        parts.append(s["recon"])
    if s.get("heartbeat"):
        parts.append("心跳 %s" % _hhmm(s.get("heartbeat")))
    if s.get("build"):
        parts.append("build %s" % s["build"])
    # 数据源与 asof（T-20261201-003）：停更/缺口条目必须能一眼看出数据从哪来
    if s.get("data_src"):
        parts.append("数据源 %s" % s["data_src"])
    if s.get("asof"):
        parts.append("asof %s" % _hhmm(s["asof"]))
    if parts:
        lines.append({"tag": "markdown", "text_size": "notation",
                      "content": "<font color='grey'>%s</font>" % " · ".join(parts)})
    return {
        "tag": "interactive_container", "width": "fill", "has_border": True,
        "border_color": "%s-100" % color, "background_style": "%s-50" % color,
        "corner_radius": "8px", "padding": "12px", "vertical_spacing": "4px",
        "margin": "0px 0px 10px 0px", "elements": lines,
    }


def _fills_table(strategies):
    """汇总当日所有成交（跨策略）到一张表。无成交返回 None。"""
    rows = []
    for s in strategies:
        for f in s.get("fills") or []:
            act = "买" if f.get("action") == "BUY" else (
                "卖" if f.get("action") == "SELL" else (f.get("action") or "—"))
            rows.append("| %s | %s | %s | %s | %s | %s |" % (
                s.get("short") or s.get("name") or "", act, f.get("code", ""),
                _fmt(f.get("vol"), 0), _fmt(f.get("price")), f.get("status", "")))
    if not rows:
        return None
    head = "| 策略 | 方向 | 代码 | 数量 | 价格 | 状态 |"
    sep = "|---|---|---|---|---|---|"
    return "\n".join([head, sep] + rows)


def _build_card(strategies, date):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    # ★ 2026-11-02：已停更的文件桥条目不计入「已部署/合计资金池」，
    #   否则新版执行壳与旧口径混在一起，总数没有意义。
    # ★ 2026-12-01：已实现取不到（capital=None）时条目仍要出，并写明原因；
    #   它不进合计，但也不能从卡片上整条消失——静默缺项同样是口径失真。
    shown = [s for s in strategies
             if not s.get("stale") and (s.get("capital") is not None or s.get("realized_note"))]
    dep = [s for s in shown if s.get("capital") is not None]
    tot_cap = sum(float(s["capital"]) for s in dep)
    tot_base = CAP_BASE * len(dep)
    # ★ 2026-12-01（T-20261201-003）：综合累计按**权益**口径，固定池（G2I）
    #   的浮动单独加回，否则 10 万固定池按 0 收益计入、+3,433 被吞掉。
    tot_eq = sum(_equity(s) for s in dep)
    tot_cum = ((tot_eq / tot_base - 1) * 100) if tot_base else None
    tot_color = _color(tot_cum)
    tot_pct = ("%+.2f%%" % tot_cum) if tot_cum is not None else "—"

    elements = [
        {"tag": "markdown",
         "content": "已部署 **%d** 个策略　合计资金池 **%s**　综合累计 "
                    "<font color='%s'>%s</font>"
                    % (len(dep), _money(tot_cap), tot_color, tot_pct)},
    ]
    for s in shown:
        elements.append(_block(s))
    # ★ 2026-11-12 方案2：成交明细也只列现役条目（dep），否则被剔出合计的
    #   文件桥僵尸仍会以「今日成交明细」出现，与「已部署 N 个策略」自相矛盾。
    tbl = _fills_table(dep)
    if tbl:
        elements.append({"tag": "markdown", "content": "**今日成交明细**"})
        elements.append({"tag": "markdown", "content": tbl})
    # 停更 / 未部署条目：如实列出（含最后可得资金与停更原因），但不进合计
    ex = [s for s in strategies if s not in dep]
    if ex:
        rows = []
        for s in ex:
            rows.append("- %s：资金池 %s ｜ 累计 %s ｜ %s" % (
                s.get("name") or s.get("short") or "?",
                _money(s.get("capital")) if s.get("capital") is not None else "—（数据缺口）",
                ("%+.2f%%" % _cum_pct(s.get("capital")))
                if s.get("capital") is not None else "—",
                s.get("version_slice") or "未计入合计"))
        elements.append({"tag": "markdown", "content": "**未计入合计（停更/未部署）**"})
        elements.append({"tag": "markdown", "text_size": "notation",
                         "content": "<font color='grey'>%s</font>" % "\n".join(rows)})
    elements.append({"tag": "markdown", "text_size": "notation",
                     "content": "<font color='grey'>未部署：%s</font>" % " · ".join(NOT_DEPLOYED)})
    elements.append({"tag": "markdown", "text_size": "notation", "text_align": "center",
                     "content": "<font color='grey'>数据现读 %s · 合计 %d 条现役"
                                "（G2X/V13X 账本反推 · G2I 沙箱日志 [POOL]/[HOLD]/[FILL] 归集）"
                                " · 累计收益=(Σ资金池+固定池浮动-本金)/本金（G2I 固定池，"
                                "已实现无日志口径未计入）"
                                " · 仅供内部复盘</font>" % (ts, len(dep))})

    return {
        "schema": "2.0",
        "config": {"width_mode": "default", "update_multi": True},
        "header": {
            "title": {"tag": "plain_text", "content": "各策略经营指标 · %s-%s-%s" % (date[:4], date[4:6], date[6:8])},
            "subtitle": {"tag": "plain_text", "content": "%s · %s" % (
                ts, " + ".join(s.get("short") or s.get("name") for s in dep))},
            "template": "indigo",
            "icon": {"tag": "standard_icon", "token": "notification_colorful"},
            "text_tag_list": [{"tag": "text_tag",
                               "text": {"tag": "plain_text", "content": "经营指标"},
                               "color": "indigo"}],
        },
        "body": {
            "direction": "vertical", "padding": "12px 12px 20px 12px", "vertical_spacing": "8px",
            "elements": elements,
        },
    }


def collect_strategies(date, m=None):
    """组装各策略经营指标（单一事实源，供卡片与盘后复盘共用）。

    ★ 2026-11-11（T-20261111-003 A 方案）：把 main() 里这段 loader 装配抽成函数，
    单一事实源（避免「卡片一个数、复盘另一个数」）。

    ★ 2026-12-01（T-20261201-003）：经营指标已从 16:50 盘后复盘拆回**独立卡**
    （16:55 单独推）。p16_close_report 不再调用本函数（只保留函数作历史/工具用）；
    本函数仍是独立卡的唯一装配入口。

    m：沙箱外账户指标 dict。None（默认）时现采（QAM.collect，含 xtquant 只读
    + 写当日留档）——与独立卡 main() 完全一致；p16_close_report 会显式传
    QAM.load(date) 的当日留档或 {}，走纯读、不现采、不落盘、不推卡。

    ★ 2026-11-12（T-20261112-001 方案2）：两处口径修正（与诚哥核对后定）：
      ① V13X 接上真实账本 V13_LEDGER（data/qmt_trade_log.csv），持仓/浮动/
         成交不再恒 0，与盘后复盘【各策略账本净持仓】节同源对齐。
      ② 只让 ACTIVE_SHELL_SHORTS（G2X/V13X 两个现役执行壳）进入合计；
         文件桥时代/已退役 4 条统一打 stale=True 排除。判据改为 short
         白名单硬判，替代会被留档刷新 heartbeat 骗过的「心跳>3天」旧判据。

    ★ 2026-12-01（T-20261201-003）：沙箱 70180771 全内置壳（G2I）纳入现役，
      改由 _load_selfcontained 从日志归集（QMT_POOL 已停写）；ENSI 仍走
      _load_bridge（文件桥时代，stale 排除）。

    ★ 2026-12-02（T-20261202-001）：不再装配 _load_v13 的 legacy「V1.3」条目。
      它读旧文件 data/strategy_capital.json（文件桥时代冻结值），与 V13X 的
      账本口径同一策略却数字不同，卡片上出现两条 V1.3（¥73,972.46 / -26.03%
      与 ¥70,640 / -29.36%），owner 误以为 V1.3 未被统计。V1.3 现役口径
      唯一由 _load_exec_shell(..., "V13X", ..., V13_LEDGER) 代表；_load_v13
      函数体保留（push_daily_summary_card 等历史/工具入口仍在用），此处只是
      不再进入经营指标装配。返回 5 条，由 _build_card 的「not stale」过滤
      决定谁进合计/明细。
    """
    if m is None:
        m = _sandbox_metrics(date)
    strategies = [
        _load_exec_shell(date, m, "G2X", "G2 执行壳", "G2X",
                         G2_LEDGER),
        _load_exec_shell(date, m, "V13X", "V1.3 执行壳", "V13X",
                         V13_LEDGER),
        # 已移除 _load_v13(date, m=m)：V1.3 已由上面的 V13X 账本口径代表，
        # 再装配 legacy 条目会让同一策略在卡片上重复且数字互相矛盾
        # （2026-12-02 T-20261202-001）。函数保留，不删函数体。
        _load_v2(date, mets=m),
        _load_selfcontained(date, m, tag="G2I", name="G2 全内置(沙箱)",
                            short="G2I"),
        _load_bridge(ENS_CAP, ENS_HEART_DIR, "heart_", ENS_RECON_DIR, "reconcile_g2_ens_",
                     date, "融合内产版", "QMT内置 · 70180771",
                     fills_path=ENS_FILLS, short="ENSI", sb_tag="ENSI", m=m),
    ]
    # ★ 现役白名单硬判（2026-11-12 方案2）：非现役执行壳一律 stale=True。
    #   仍在装配的条目（V2/ENSI）不删，保留历史资金/收益口径可追溯，只排除
    #   出合计/明细；V1.3 的 legacy 条目已于 2026-12-02 停止装配。
    #   _build_card 与 metrics_text_lines 都用「not stale」过滤，故两卡同步。
    #   兼容：未带 short 的外部构造（如回归桩）走原「心跳>3天」判据，不误伤。
    for s in strategies:
        short = s.get("short") or ""
        if short and short not in ACTIVE_SHELL_SHORTS:
            s["version_slice"] = ((s.get("version_slice") or "") +
                                  " · 文件桥时代/已退役，不计入现役合计").strip(" ·")
            s["stale"] = True
            continue
        hb = s.get("heartbeat") or ""
        if hb[:10]:
            try:
                _d = time.mktime(time.strptime(hb[:10], "%Y-%m-%d"))
                if (time.time() - _d) > 3 * 86400:
                    s["version_slice"] = ((s.get("version_slice") or "") +
                                          " · 已停更(>3d，文件桥时代，仅供参考)").strip(" ·")
                    s["stale"] = True
            except Exception:
                pass
    return strategies


def metrics_text_lines(strategies):
    """把经营指标渲染成纯文本行（历史载体，现由独立 Card 2.0 承担）。

    ★ 2026-11-11（T-20261111-003 A 方案）：供 16:50 盘后复盘正文使用。
    ★ 2026-12-01（T-20261201-003）：经营指标已拆回独立卡（16:55），
      p16_close_report 不再调用本函数；保留纯格式化实现，供工具/回归使用。
    与独立卡 _build_card 同源（同一 strategies + 同一 _money/_cum_pct 口径）。
    """
    # ★ 2026-12-01：已实现取不到（capital=None）的现役条目仍要渲染并注明原因，
    #   只是不进合计——让读者看见「缺什么、为什么缺」，而不是整条消失。
    shown = [s for s in strategies
             if not s.get("stale") and (s.get("capital") is not None or s.get("realized_note"))]
    dep = [s for s in shown if s.get("capital") is not None]
    tot_cap = sum(float(s["capital"]) for s in dep)
    tot_base = CAP_BASE * len(dep)
    tot_eq = sum(_equity(s) for s in dep)
    tot_cum = ((tot_eq / tot_base - 1) * 100) if tot_base else None

    lines = ["  已部署 %d 个策略 ｜ 合计资金池 %s ｜ 综合累计 %s" % (
        len(dep), _money(tot_cap),
        ("%+.2f%%" % tot_cum) if tot_cum is not None else "—")]
    for s in shown:
        cum = _cum_pct(s.get("capital"))
        if s.get("capital_basis") == "fixed":
            cum_txt = "—（固定基数）"
        else:
            cum_txt = ("%+.2f%%" % cum) if cum is not None else "—"
        head = "  %s：资金池 %s ｜ 累计 %s ｜ 持仓 %d 只 ｜ 成交 %s" % (
            s.get("name") or s.get("short") or "?",
            _money2(s.get("capital")),
            cum_txt,
            int(s.get("hold") or 0), _trade_txt(s))
        lines.append(head)
        # 已实现 / 浮动（缺失如实标 —，不臆造 0）
        lines.append("      已实现 %s ｜ 浮动 %s ｜ 持仓市值 %s ｜ build %s" % (
            _pnl_txt(s, "realized"),
            _pnl_txt(s, "float"),
            _money(s.get("mv")) if s.get("mv") is not None else "—",
            s.get("build") or "—"))
    lines.append("  ⚠ 口径：现役三壳 G2X/V13X/G2I（含沙箱 70180771 全内置固定池 10 万），"
                 "文件桥时代/已退役条目不计入合计；V1.3 持仓/浮动已接真实账本 "
                 "qmt_trade_log.csv；资金池=本金10万+已实现+浮动（2026-12-01 修正，"
                 "此前漏算已实现）；V1.3 已实现调 strategy_capital.calc_realized()"
                 "（FIFO+实盘费率，排除超买标的），G2 已实现由 g2_trade_log.csv 同口径 FIFO，"
                 "G2I 由沙箱日志 [POOL]/[HOLD]/[FILL] 归集（已实现无日志口径标 —）；"
                 "取不到时留空并注明原因、不回退 0；累计=(资金池-10万)/10万，"
                 "固定池不计累计；浮动成本不含手续费（账本成本×收盘价）。")
    # ★ 2026-12-02：本函数不含 V1.3 专属分支——V1.3 只有 V13X 一条（现役），
    #   legacy「Project_16 V1.3」条目已停止装配，不再出现第二条 V1.3。
    return lines


def main():
    ap = argparse.ArgumentParser(description="各策略经营指标卡片推送")
    ap.add_argument("--date", default=time.strftime("%Y%m%d"))
    ap.add_argument("--no-send", action="store_true")
    ap.add_argument("--out", default="",
                    help="卡片 JSON 落盘路径（默认 data/schedules/strategy_metrics_card_<date>.json）")
    ap.add_argument("--no-sandbox", action="store_true",
                    help="跳过沙箱外采集，只用旧文件源（排查用）")
    args = ap.parse_args()

    m = {} if args.no_sandbox else _sandbox_metrics(args.date)
    if m:
        print("[SANDBOX] 已接入沙箱外数据源（xtquant + FormulaOutput），账号 %d/%d 连通"
              % (sum(1 for a in (m.get("accounts") or []) if a.get("connected")),
                 len(m.get("accounts") or [])))
    else:
        print("[SANDBOX] 沙箱外数据源不可用，全部退回旧文件源")

    strategies = collect_strategies(args.date, m)

    for s in strategies:
        cum = _cum_pct(s.get("capital"))
        print("[DATA] %-18s 资金池=%s 累计=%s 已实现=%s 浮动=%s 持仓=%s 成交=%s 心跳=%s build=%s"
              % (s["name"], _money(s.get("capital")),
                 ("%+.2f%%" % cum) if cum is not None else "—",
                 _signed_with_pct(s.get("realized")), _signed_with_pct(s.get("float")),
                 s.get("hold"), _trade_txt(s),
                 _hhmm(s.get("heartbeat")) or "—", s.get("build") or "—"))
        if s.get("version_slice"):
            print("[SLICE] %-18s %s" % (s["name"], s["version_slice"]))

    card = _build_card(strategies, args.date)
    # 落盘卡片 JSON：推送回执之外留证据（T-20261201-003 验收要求）
    out_path = args.out or os.path.join(
        PROJECT, "data", "schedules", "strategy_metrics_card_%s.json" % args.date)
    try:
        _od = os.path.dirname(os.path.abspath(out_path))
        if _od and not os.path.isdir(_od):
            os.makedirs(_od)
        with io.open(out_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(card, ensure_ascii=False, indent=2))
        print("[CARD] 已落盘 %s" % out_path)
    except Exception as e:
        print("[CARD] 落盘失败 %r" % (e,))
    if args.no_send:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return
    ok = QC.send_lark_card(card)
    print("[SEND] %s → 各策略经营指标" % ("成功" if ok else "失败"))
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
