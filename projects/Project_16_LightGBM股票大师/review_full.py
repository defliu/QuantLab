# coding: utf-8
"""完整版复核脚本：多数据源实时行情 + 模型候选 → 完整版选股清单。

数据源优先级（由高到低）：
  1. miniQMT（本地 xtdata，实时 tick/日线，最优先）
  2. TDX（通过 MCP 采集，扩展指标最全：量比/主力资金/PE/板块涨幅）
  3. 腾讯财经免费 API（https://qt.gtimg.cn，基础行情兜底）
  4. 其他（回退标注）

哪个数据源通就用哪个；基础行情（最新价/开盘价/成交量/涨跌幅）优先 miniQMT/腾讯，
扩展指标（量比/主力资金/PE/换手率/板块涨幅）只有 TDX 能提供，TDX 不通时标注缺失、评分回退面板分。

输入：
  1) deploy_predict.py 输出的候选 CSV（data/selections/YYYYMMDD_model_topK.csv）
     提供 ts_code / model_prob / SC_F1 / SC_F4 / SC_F6（面板代理分，仅用 F1/F4/F6）
  2) 实时复核数据 data/tdx_review.json（由 AI 通过 TDX MCP 或 data_sources 采集后写入）：
     {
       "date": "20260819",
       "stocks": [
         {"ts_code":"603969.SH", "main_net_inflow":-5673766, "liangbi":0.89,
          "industry_pct":-7.0, "quote_pct":-3.66,
          "pe_ttm": 18.1, "turnover": 2.5,
          "catalyst_score":10, "catalyst_note":"半年报净利+40.35%确证利好"}
       ]
     }
     （pe_ttm=实时市盈率，turnover=实时换手率；T-20261024 起仅作差异提示参考，不参与 F6 打分）

逻辑：
  - F2(资金) = f(Tushare moneyflow T-1 权威, 实时量比)（无数据回退实时/5.0）
  - F3(催化) = 实时 catalyst_score（AI 结合新闻/公告给出 0-10；**无数据回退中性 5.0**，2026-10-30 拍板）
  - F5(板块) = f(申万一级行业信号日全天涨幅，本地自算)（对齐回测口径；无数据回退中性 5.0）
  - F1/F4 沿用 deploy 面板代理分；F6 = 信号日 Tushare daily_basic PE/换手打分（对齐回测 est 口径），
    缺失回退面板 SC_F6；实时 PE 仅作差异>50% 提示，不参与打分
  - 总分 = F1*25%+F2*20%+F3*20%+F4*15%+F5*10%+F6*10%（×10 得百分制）
  - 输出完整版清单 Markdown + CSV（data/selections/）

口径对齐说明（T-20261024 A 方案，诚哥拍板）：
  F5/F6 改为信号日（T，即候选 trade_date）全天口径，与已通过回测验证的 scorecard_real 口径一致；
  原实时口径（执行日 T+1 盘前 15 分钟）与回测不同日不同尺度，属跨日口径错配，已废除。

用法：
  python review_full.py --candidates data/selections/20260814_model_top5.csv
"""
import argparse
import json
import os
import sys
import time
import numpy as np
import pandas as pd

import position_filter as PF
import data_sources as ds

try:
    import scripts.tushare_source as TS
except Exception:
    TS = None

HERE = os.path.dirname(os.path.abspath(__file__))
SELECT_DIR = os.path.join(HERE, "data", "selections")
DEFAULT_REVIEW = os.path.join(HERE, "data", "tdx_review.json")
# Tushare moneyflow 本地快照（每日 19:30 刷新至 T-1，P16 F2 权威口径，T-20260903 与 G2 对齐）
MF_PATH = "D:/astock/moneyflow/moneyflow.parquet"

SC_WEIGHTS = {"F1": 0.25, "F2": 0.20, "F3": 0.20, "F4": 0.15, "F5": 0.10, "F6": 0.10}
# ★ 2026-10-30 拍板：F3（催化）**缺失时按中性 5.0 计**，不再按 0 计。
# 理由：F3 权重 20%，缺失按 0 等于系统性砍 20 分——AI 采集任务挂掉的那天会把所有候选
# 一刀砍到红线以下（2026-10-30 实测：10 只候选 F3 全 0 → 最高 54 分 < 红线 58 → 0 腿；
# 按中性 5 则最高 64、2 只过线）。语义上「没有催化信息」≠「负面催化」。
# 回测侧同一口径：F3 缺失一律按 5.0（历史回测里 catalyst 缺失即走中性）。
F3_NEUTRAL = 5.0


def score_f2(net_inflow, liangbi):
    """F2 资金认可度（Project_15 规则，实时主力净额 + 量比）。"""
    if np.isnan(net_inflow):
        return 5.0
    if net_inflow > 5e7 and (liangbi > 2.5 if not np.isnan(liangbi) else False):
        return 10.0
    if net_inflow > 1e7 and (liangbi > 1.5 if not np.isnan(liangbi) else False):
        return 8.0
    if net_inflow > 0:
        return 6.0
    if not np.isnan(liangbi) and liangbi >= 2:
        return 5.0  # 净流出但放量 = 分歧
    if net_inflow <= -1e8:
        return 1.0  # 净流出超1亿
    return 2.0  # 净流出缩量


def _valid_main_inflow(s, rdate):
    """F2 主力资金时效校验（T-20260831-003，2026-08-31 实锤）：
    8/31 TDX 503 → F2 降级 iFind 前一日口径，300456 用「8/28 主力净流入 +5.26 亿」打出 F2=10，
    而东财实际 8/28 为 -2.79 亿、8/31 当日 -1.25 亿 —— 方向完全相反，TOP1 名不副实（86→68 分）。
    规则：复核数据带 main_net_inflow_date 且 != 当日时，视为无当日资金（F2=5 中性分），
    绝不用旧数据/错口径打高分。数据源未提供日期戳（字段缺失）时不拦截（保持原行为）。"""
    v = s.get("main_net_inflow", np.nan)
    asof = str(s.get("main_net_inflow_date", "") or "")
    if asof and asof != str(rdate):
        code = s.get("ts_code", "")
        if not (isinstance(v, float) and np.isnan(v)):
            print(f"    !! {code} 主力资金为 {asof} 口径(非当日 {rdate})，F2 按缺失处理(5分)防旧数据虚高")
        return np.nan
    return v


def _prev_trading_day(d):
    """d 的上一交易日（YYYYMMDD 字符串）；日历不可用/无更早交易日返回 None。

    2026-11-02：用于 F2 新鲜度判据 —— 自然日 lag 在跨周末/节假日后会误判，
    必须按交易日比较（周五数据在周一就是「上一交易日」，天然新鲜）。
    """
    try:
        import is_trade_day as ITD
        cal = ITD.load_calendar()
        if not cal:
            return None
        target = pd.Timestamp(d).strftime("%Y-%m-%d")
        ds = sorted(x for x in cal if x < target)
        return ds[-1].replace("-", "") if ds else None
    except Exception as e:
        print(f"  !! 交易日历读取失败（F2 新鲜度回退自然日判据）: {str(e)[:60]}")
        return None


def _tushare_f2_map(codes):
    """读本地 Tushare moneyflow parquet（每日 19:30 刷新至 T-1，权威四档口径），取候选最新交易日主力净额。

    主力净额 = (buy_lg_amount + buy_elg_amount - sell_lg_amount - sell_elg_amount)，Tushare 原生单位万元 → ×1e4 转元
    （与 score_f2 阈值 5e7/1e7/1e8 元口径一致，与 g2 mf_main_net 同源，零 train-serving skew）。
    返回 {ts_code: {"main_net": 元, "asof": YYYYMMDD, "source": "tushare_<asof>"}}；失败/缺失返回空 dict。"""
    if not os.path.exists(MF_PATH):
        return {}
    try:
        mf = pd.read_parquet(MF_PATH, columns=["buy_lg_amount", "buy_elg_amount", "sell_lg_amount", "sell_elg_amount"])
        mf = mf[mf.index.get_level_values("ts_code").isin(codes)]
        if mf.empty:
            return {}
        last = mf.index.get_level_values("trade_date").max()
        day = mf[mf.index.get_level_values("trade_date") == last]
        out = {}
        for code, r in day.groupby(level="ts_code"):
            r = r.iloc[-1]
            main_wan = float(r["buy_lg_amount"] + r["buy_elg_amount"] - r["sell_lg_amount"] - r["sell_elg_amount"])
            out[code] = {"main_net": main_wan * 1e4, "asof": last.strftime("%Y%m%d"), "source": "tushare_%s" % last.strftime("%Y%m%d")}
        return out
    except Exception as e:
        print("    !! tushare F2 读取失败: %s" % e)
        return {}


def _f2_value(tsh, tsh_fresh, s, rdate, code):
    """F2 主净额取值：tushare 本地快照（T-1 权威，新鲜 lag<=2）优先 → 实时复核源 → NaN。
    返回 (net_inflow_yuan_or_nan, f2_source_label)。T-20260903：与 G2 对齐 tushare 第一数据源。"""
    if tsh_fresh and code in tsh:
        return tsh[code]["main_net"], tsh[code]["source"]
    v = _valid_main_inflow(s, rdate)
    if not (isinstance(v, float) and np.isnan(v)):
        return v, "realtime"
    return np.nan, "missing"


def score_f5(industry_pct):
    """F5 板块β联动（所属行业当日涨幅）。"""
    if np.isnan(industry_pct):
        return 5.0
    if industry_pct > 3:
        return 10.0
    if industry_pct > 1.5:
        return 8.0
    if industry_pct > 0:
        return 5.0
    if industry_pct > -1:
        return 4.0
    return 2.0


def score_f6(pe_ttm, turnover):
    """F6 估值/流动性打分函数（纯函数，输入口径由调用方决定）。

    T-20261024 A 方案：入参 pe_ttm/turnover 由调用方以「信号日 Tushare daily_basic」
    主源传入（缺失回退面板 SC_F6）；实时 PE 不再进入本函数。PE<0 或 PE>100 硬性扣 1 分。
    """
    if np.isnan(pe_ttm):
        return 5.0
    if pe_ttm < 0 or pe_ttm > 100:
        return 1.0   # 亏损或估值畸高：硬性扣分
    if 10 <= pe_ttm <= 30 and (1 <= turnover <= 8 if not np.isnan(turnover) else True):
        return 10.0
    if 5 <= pe_ttm <= 50:
        return 7.0
    return 4.0


def _norm_stock(s):
    """把 JSON 复核数据里的 None/null 统一转成 np.nan，避免 isnan(None) 报错。"""
    out = dict(s)
    for k, v in out.items():
        if v is None:
            out[k] = np.nan
    return out


def _read_catalyst_cache(date):
    """读 9:25 集合竞价任务的 F3 催化缓存 data/cache/review_<date>.json。
    返回 {ts_code: {"catalyst_score": float, "catalyst_note": str}} 或 None（无缓存/读失败）。
    F3 催化（新闻/公告）为事件性数据、盘内变化小，9:25 采集缓存、9:45 缺失时兜底；
    F2 主力资金 / F5 板块涨幅保持 9:45 实时（分档敏感、分钟级波动）。"""
    path = os.path.join(HERE, "data", "cache", "review_%s.json" % date)
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        cats = d.get("catalysts")
        if not isinstance(cats, dict):
            return None
        return cats
    except Exception:
        return None


def _read_crosscheck(date):
    """读 9:25 集合竞价任务的盘前交叉验证 data/cache/crosscheck_<date>.json。
    返回 {ts_code: {"fund_flow": {...}, "quote": {...}, "sector": {...}}} 或 None。
    用于对多源不一致的关键指标预警（防 F2 类数据源口径事故，T-20260831-003）。"""
    path = os.path.join(HERE, "data", "cache", "crosscheck_%s.json" % date)
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d.get("stocks") or None
    except Exception:
        return None


def _crosscheck_warns(cc, code):
    """汇总某候选交叉验证不一致项，返回预警列表（如 ["F2资金:两源方向不一致"]）。"""
    item = (cc or {}).get(code)
    if not item:
        return []
    warns = []
    for key, label in (("fund_flow", "F2资金"), ("quote", "行情"), ("sector", "F5板块")):
        sub = item.get(key) or {}
        if sub.get("ok") is False:
            warns.append("%s:%s" % (label, sub.get("note") or "多源不一致"))
    return warns


def _safe_num(v, default=np.nan):
    """把可能为 None/字符串的值转成 float；失败返回 default（NaN）。"""
    try:
        if v is None:
            return default
        return float(v)
    except Exception:
        return default


def _isnan_safe(v):
    try:
        return bool(np.isnan(v))
    except Exception:
        return True


def _resolve_rdate(args_date, review_date):
    """T-20261009-004：输出日期锚 fail-closed。

    优先级：--date 显式指定 > 复核 JSON 的 date > 今日墙钟。
    背景（2026-10-09 事故）：国庆假期后 09:45 任务沿用/误写旧 tdx_review.json
    （date=20260930）→ 本脚本照单全收 → 产物写成 20260930_selection_full.csv →
    rebalance_daily 找 20261009 清单落空 → V1.x 静默空仓一整天（P0 断流）。
    规则：复核 JSON 的 date 非今日且未显式传 --date → 拒绝生成（exit 2），
    绝不静默产出错日文件；复盘/补跑场景必须显式 --date（guard 补跑已同步加传）。"""
    today = time.strftime("%Y%m%d")
    if args_date:
        if str(args_date) != today:
            print(f"[WARN] --date={args_date} 非今日({today})，按显式指示生成（复盘/补跑场景）")
        return str(args_date)
    rdate = str(review_date) if review_date else today
    if rdate != today:
        print(f"!! tdx_review.json date={rdate} 非今日({today}) —— 疑似旧数据，拒绝生成错日清单（T-20261009-004 fail-closed）")
        print(f"   处置：更新复核 JSON 的 date 为今日后重跑；复盘/补跑请显式传 --date {rdate}")
        sys.exit(2)
    return rdate


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidates", required=True, help="deploy_predict 输出的候选 CSV 路径")
    ap.add_argument("--review", default=DEFAULT_REVIEW, help="实时复核 JSON 路径（TDX/多数据源统一格式）")
    ap.add_argument("--threshold", type=float, default=58.0, help="评分卡红线")
    ap.add_argument("--date", default=None,
                    help="显式指定输出日期 YYYYMMDD（复盘/补跑场景；缺省取复核 JSON 的 date，且必须=今日，否则 fail-closed 拒绝生成）")
    args = ap.parse_args()

    cand = pd.read_csv(args.candidates, dtype={"ts_code": str})
    cand["ts_code"] = cand["ts_code"].str.strip()

    # 读取复核数据（TDX 优先；缺失时自动回退多数据源）
    if os.path.exists(args.review):
        review = json.load(open(args.review, encoding="utf-8"))
    else:
        review = {"date": time.strftime("%Y%m%d"), "stocks": []}
    rdate = _resolve_rdate(args.date, review.get("date"))
    stocks = {s["ts_code"]: _norm_stock(s) for s in review["stocks"]}

    # F3 催化缓存兜底（9:25 集合竞价任务写 data/cache/review_<date>.json）
    # 仅当实时复核缺失 catalyst（字段缺/NaN）时用缓存；显式 0=真实无催化，不动。
    cache = _read_catalyst_cache(rdate)
    if cache:
        n_f3 = 0
        for code, s in stocks.items():
            c = cache.get(code)
            if not c:
                continue
            cur = s.get("catalyst_score")
            if cur is None or (isinstance(cur, float) and np.isnan(cur)):
                cs = c.get("catalyst_score")
                s["catalyst_score"] = float(cs) if cs is not None else F3_NEUTRAL
                s["catalyst_note"] = c.get("catalyst_note", "") or ""
                src = str(s.get("source", "") or "")
                s["source"] = (src + "+cache") if src else "cache"
                n_f3 += 1
        if n_f3:
            print(f"  [F3缓存] 从 9:25 缓存补 catalyst {n_f3} 只 (data/cache/review_{rdate}.json)")

    # 检查缺失 → 多数据源回退
    missing_codes = [r["ts_code"] for _, r in cand.iterrows() if r["ts_code"] not in stocks]
    if missing_codes:
        print(f"  !! {len(missing_codes)} 只候选无复核数据，尝试多数据源回退: {missing_codes}")
        fallback = ds.fetch_all(missing_codes)
        errors = fallback.pop("_errors", [])
        for code, s in fallback.items():
            stocks[code] = {
                "ts_code": code,
                "name": s.get("name", ""),
                "last": s.get("last"),
                "open": s.get("open"),
                "close": s.get("close"),
                "volume": s.get("volume"),
                "quote_pct": s.get("quote_pct"),
                "main_net_inflow": s.get("main_net_inflow", np.nan),
                "liangbi": s.get("liangbi", np.nan),
                "industry_pct": s.get("industry_pct", np.nan),
                "pe_ttm": s.get("pe_ttm", np.nan),
                "turnover": s.get("turnover", np.nan),
                "catalyst_score": s.get("catalyst_score", 0.0),
                "catalyst_note": s.get("catalyst_note", ""),
                "source": s.get("source", ""),
            }
        if errors:
            print(f"  回退数据源错误: {errors}")
        else:
            print(f"  回退成功: {set(s.get('source','') for s in stocks.values() if s.get('source'))}")

    print(f"[1/3] 候选 {len(cand)} 只 + 复核数据 {rdate} (来源: {set(s.get('source','') for s in stocks.values())})")

    # F2 主源 = Tushare moneyflow 本地快照（T-1 权威口径，每日 19:30 刷新）
    # ★ 2026-11-02 修（周一必现的周期性 bug）：旧判据用**自然日** `lag <= 2`。
    #   moneyflow 周五 19:30 刷到周五，周一 09:36 时自然日 lag=3 > 2 ⇒ 主源被误弃，
    #   F2 全部退化为中性 5 分（实测 11-02：10 只候选 f2_source 全 missing，
    #   用真实 F2 重算后过线数从 2 只变 4 只）。节后第一天同理必中。
    #   现改为**按交易日**判断：asof 等于「信号日的上一交易日」即新鲜（跨周末天然成立）。
    #   日历不可用时保守回退 lag<=4（覆盖周末+1 天假）。
    tsh_map = _tushare_f2_map(list(cand["ts_code"]))
    tsh_fresh = False
    if tsh_map:
        asof_str = str(next(iter(tsh_map.values()))["asof"])
        asof = pd.to_datetime(asof_str, format="%Y%m%d")
        lag = (pd.Timestamp.now().normalize() - asof).days
        prev_td = _prev_trading_day(rdate)
        if prev_td is not None:
            tsh_fresh = (asof_str == prev_td)
            why = "asof==上一交易日 %s" % prev_td if tsh_fresh else \
                  "asof!=上一交易日 %s（自然日 lag=%d）" % (prev_td, lag)
        else:
            tsh_fresh = lag <= 4
            why = "交易日历不可用，回退自然日 lag=%d<=4" % lag
        if tsh_fresh:
            print(f"  [F2主源] Tushare moneyflow 本地快照 {asof.date()}（{why}）→ 权威口径主源")
        else:
            print(f"  [F2主源] Tushare 快照 {asof.date()} 不新鲜（{why}）→ 回退实时源")

    # T-20260903 三源补充（全部 fail-safe，失败回退现有逻辑）：
    #   F5 = 申万一级行业信号日自算（本地 sw_l1 成分 + 增量库收盘，asof=候选 trade_date）
    #   F6 = Tushare daily_basic 信号日（主源；缺失回退面板 SC_F6）
    #   F3 = Tushare forecast/express 业绩公告（实时/9:25缓存均缺失时兜底）
    sw_map, db_map, ea_map = {}, {}, {}
    if TS is not None:
        try:
            asof_t = rdate
            if "trade_date" in cand.columns and len(cand):
                asof_t = str(cand["trade_date"].iloc[0]).strip()
            _codes = list(cand["ts_code"])
            try:
                sw_map = TS.sw_l1_pct_map(_codes, asof_t)
                if sw_map:
                    print("  [F5主源] 申万一级行业信号日自算（%s）: %s" % (
                        next(iter(sw_map.values()))["asof"],
                        ", ".join("%s=%s%.2f%%" % (c, v["sw_l1"], v["pct"]) for c, v in sw_map.items())))
            except Exception as e:
                print("  !! sw_l1 行业读取失败: %s" % e)
            try:
                db_map = TS.daily_basic_map(_codes, asof_t)
                if db_map:
                    print("  [F6校验] Tushare daily_basic %s 覆盖 %d/%d 只" % (asof_t, len(db_map), len(_codes)))
            except Exception as e:
                print("  !! daily_basic 读取失败: %s" % e)
            try:
                ea_map = TS.earnings_anns_map(_codes, asof_t)
                if ea_map:
                    print("  [F3公告] Tushare 业绩预告/快报覆盖 %d 只: %s" % (len(ea_map), ", ".join(sorted(ea_map))))
            except Exception as e:
                print("  !! forecast/express 读取失败: %s" % e)
        except Exception as e:
            print("  !! Tushare 三源取数失败（整体降级）: %s" % e)

    # 盘前交叉验证标注（9:25 写 data/cache/crosscheck_<date>.json，防 F2 类口径事故）
    cc = _read_crosscheck(rdate)
    if cc:
        cc_bad = sum(1 for c in cand["ts_code"] if _crosscheck_warns(cc, c))
        if cc_bad:
            print(f"  [交叉验证] {cc_bad} 只候选存在指标不一致，详见明细")

    rows = []
    for _, r in cand.iterrows():
        code = r["ts_code"]
        s = stocks.get(code)
        if s is None:
            print(f"    !! 候选 {code} 无任何数据源可用，跳过")
            continue
        cwarns = _crosscheck_warns(cc, code) if cc else []
        if cwarns:
            print(f"    !! [交叉验证] {code} {'; '.join(cwarns)}")
        main_net, f2_src = _f2_value(tsh_map, tsh_fresh, s, rdate, code)
        f2 = score_f2(main_net, s.get("liangbi", np.nan))
        # F3 催化：实时 > 9:25缓存（上面已回填）> Tushare 业绩公告兜底（T-20260903）
        f3 = float(s.get("catalyst_score", 0.0))
        f3_note = s.get("catalyst_note", "")
        f3_src = ""
        if (np.isnan(f3) or f3 == 0.0) and not f3_note:
            ea = ea_map.get(code)
            if ea:
                f3 = float(ea["score"])
                f3_note = ea["note"]
                f3_src = "tushare_anns"
        # ★ 缺失时的回退顺序（2026-10-30 拍板，优先级：与回测同口径 > 中性）：
        #   1) 面板代理分 SC_F3 —— 与 backtest_b21_strategy.py 的 F3 公式**完全同源**
        #      （4 + 3*(fc<=90|ex<=90) + 2*(fc_pchg>20) + 1*(dv>1)，上限 10）；
        #   2) 都没有才用中性 5.0。
        # 为什么优先 SC_F3：实时 catalyst_score 是 AI 读新闻给的 0-10，**回测里没有这一项**，
        # 拿它当主源会让实盘偏离回测口径；SC_F3 才是回测真正用的那个分。
        if (np.isnan(f3) or (f3 == 0.0 and not f3_note)):
            try:
                _sc3 = float(r.get("SC_F3", np.nan))
            except Exception:
                _sc3 = np.nan
            if not np.isnan(_sc3):
                f3 = _sc3
                f3_src = "panel_SC_F3"
            else:
                f3 = F3_NEUTRAL
                f3_src = "neutral_5.0"
        # F5 板块：申万一级行业信号日全天涨幅（对齐回测 scorecard_real 口径，T-20261024 A 方案）。
        # 唯一主源=sw_l1 自算；缺失 → 中性 5.0（与回测 score_f5(nan) 一致），不再用实时 industry_pct 打分
        # （实时值是执行日 T+1 时点，与回测信号日口径不同日不同尺度，混用会破坏 110% 回测验证的口径）。
        sw = sw_map.get(code)
        if sw is not None and "pct" in sw:
            f5 = score_f5(sw["pct"])
            f5_src = "sw_l1_%s" % sw["asof"]
            ind_used = sw["pct"]
            ind_label = "%s(%s)" % (sw["sw_l1"], f5_src)
        else:
            f5 = score_f5(np.nan)
            f5_src = "neutral_5.0"
            ind_used = s.get("industry_pct", np.nan)  # 仅展示参考，不参与打分
            ind_label = "无信号日行业数据→中性"
        # F6 估值：信号日（T）Tushare daily_basic 权威主源（对齐回测 est 口径，T-20261024 A 方案）；
        # 缺失回退候选 CSV 的 SC_F6（面板 pe_ttm+turn_ma5，与回测 est 缺失回退路径同构）。
        # 实时 PE 不再参与打分（执行日 T+1 时点口径），仅当与信号日差异>50% 时提示供人工参考。
        db = db_map.get(code)
        if db is not None and not np.isnan(db.get("pe_ttm", np.nan)):
            pe_ttm = db["pe_ttm"]
            turnover = db.get("turnover_rate", np.nan)
        else:
            pe_ttm = np.nan
            turnover = np.nan
        rpe = s.get("pe_ttm", np.nan)  # 实时 PE，仅作差异提示参考
        tcb_warn = ""
        if db is not None and not np.isnan(rpe) and not np.isnan(pe_ttm):
            try:
                ratio = abs(float(rpe) - float(pe_ttm)) / max(abs(float(pe_ttm)), 1e-9)
                if ratio > 0.5 or (float(rpe) < 0) != (float(pe_ttm) < 0):
                    tcb_warn = "F6参考:实时PE(%.1f) vs 信号日(%.1f)差异大" % (rpe, pe_ttm)
            except Exception:
                pass
        f1 = float(r["SC_F1"])
        f4 = float(r["SC_F4"])
        f6 = score_f6(pe_ttm, turnover) if not np.isnan(pe_ttm) else float(r["SC_F6"])
        total = sum(SC_WEIGHTS[k] * v for k, v in {"F1": f1, "F2": f2, "F3": f3, "F4": f4, "F5": f5, "F6": f6}.items()) * 10.0
        rows.append({
            "ts_code": code, "name": s.get("name", ""),
            "quote_pct": s.get("quote_pct", np.nan), "model_prob": float(r["model_prob"]),
            "F1": f1, "F2": f2, "F3": f3, "F4": f4, "F5": f5, "F6": f6,
            "total": round(total, 1),
            "pe_ttm": pe_ttm,
            "main_net_inflow": s.get("main_net_inflow", np.nan),
            "liangbi": s.get("liangbi", np.nan),
            "industry_pct": s.get("industry_pct", np.nan),
            "catalyst_note": f3_note,
            "source": s.get("source", ""),
            "f2_source": f2_src,
            "f5_source": f5_src,
            "ind_used": ind_used,
            "ind_label": ind_label,
            "crosscheck_warn": "; ".join(cwarns),
            "tushare_crosscheck": tcb_warn,
        })

    out = pd.DataFrame(rows).sort_values("total", ascending=False).reset_index(drop=True)
    # ---- 位置过滤（V1.4，T2）：V1.3 红线58 口径验证后仅用 lite（R2 高位剔除）----
    # 依据 2026-09-08 三步验证：58-lite 日均超额 +0.157% 有效；full（R1/R3）在 58 下过严
    # （+0.010%）会误伤，故 V1.3 不开 R1/R3。PF_DISABLE=1 一键回滚。
    _reasons = {}
    _n_before = len(out)
    out = PF.apply_rules(out, target_date=str(rdate),
                         mode=os.environ.get("PF_MODE_V13", "lite"), reason_out=_reasons)
    if _reasons:
        print(f"    !! 位置过滤(lite)剔除 {len(_reasons)}/{_n_before} 只: {_reasons}")
    if len(out) == 0:
        print("    !! 位置过滤后无候选 → 空仓（宁缺毋滥）")
        return
    # ---- ST 风险警示剔除（T-20261012-001，诚哥拍板 2026-10-12）：候选生成端根治 ----
    # name 为腾讯实时简称（rows 已取，含 ST 前缀）直接判；名称缺失的回退主库 is_st 快照。
    # 背景：候选链特征快照无 is_st 列（G2 10-12 实盘买入 *ST华鹏 603021 实锤）。
    _st_codes_r = PF.load_st_codes() or set()
    _st_mask = out["name"].apply(PF.is_st_name) | out["ts_code"].isin(_st_codes_r)
    if bool(_st_mask.any()):
        _st_hit = sorted(out.loc[_st_mask, "ts_code"].tolist())
        print(f"    !! [ST剔除] 候选剔除 {len(_st_hit)} 只: {','.join(_st_hit)}")
        out = out[~_st_mask].reset_index(drop=True)
    if len(out) == 0:
        print("    !! ST 剔除后无候选 → 空仓（宁缺毋滥）")
        return
    print("[2/3] 完整版评分：")
    show = out[["ts_code", "name", "quote_pct", "model_prob", "F1", "F2", "F3", "F4", "F5", "F6", "total"]].copy()
    # 2026-10-30 修：多源回退可能给出 quote_pct=None（当日行情取不到），
    # Series.round 遇到 None 会抛 TypeError: type NoneType doesn't define __round__。
    # 用 pd.to_numeric 强制成数值（None→NaN），NaN 的 round 是安全的。
    show["quote_pct"] = pd.to_numeric(show["quote_pct"], errors="coerce").round(2)
    show["model_prob"] = pd.to_numeric(show["model_prob"], errors="coerce").round(3)
    show["pass"] = np.where(out["total"] >= args.threshold, "PASS", "")
    print(show.to_string(index=False))

    print("[3/3] 输出完整版清单 ...")
    date_str = rdate
    os.makedirs(SELECT_DIR, exist_ok=True)
    csv_path = os.path.join(SELECT_DIR, f"{date_str}_selection_full.csv")
    md_path = os.path.join(SELECT_DIR, f"{date_str}_selection_full.md")
    out.to_csv(csv_path, index=False, encoding="utf-8-sig")

    lines = [
        f"# 双轨选股 · 完整版清单（多数据源实时复核）",
        "",
        f"> 生成时间：{rdate}  |  数据口径：模型分基于面板特征；F2 Tushare T-1 权威；F5/F6 信号日全天口径（对齐回测，T-20261024 A 方案）；F1/F3/F4 含实时复核",
        f"> 评分卡红线：{args.threshold:.0f} 分",
        f"> 数据来源：{', '.join(sorted(set(s.get('source','') for s in stocks.values() if s.get('source'))))}",
        "",
        "| 排名 | 代码 | 名称 | 当日涨跌 | F1位置 | F2资金 | F3催化 | F4技术 | F5板块 | F6估值 | 总分 | 模型分 | 结论 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, (_, r) in enumerate(out.iterrows(), 1):
        _qp = _safe_num(r["quote_pct"])
        pct = ("%.2f%%" % _qp) if not _isnan_safe(_qp) else "—"
        p = "✅" if r["total"] >= args.threshold else "⚠️"
        lines.append(
            f"| {i} | {r['ts_code']} | {r['name']} | {pct} | {r['F1']:.0f} | {r['F2']:.0f} | {r['F3']:.0f} "
            f"| {r['F4']:.0f} | {r['F5']:.0f} | {r['F6']:.0f} | {r['total']:.1f} | {r['model_prob']:.3f} | {p} |"
        )
    lines += ["", "## 实时复核明细"]
    for i, (_, r) in enumerate(out.iterrows(), 1):
        _net = _safe_num(r["main_net_inflow"])
        net = ("%.0f 万" % (_net / 1e4)) if not _isnan_safe(_net) else "—"
        ind = f"{r['ind_used']:.2f}%" if not np.isnan(r["ind_used"]) else "—"
        lb = f"{r['liangbi']:.2f}" if not np.isnan(r["liangbi"]) else "—"
        src = f" (来源: {r['source']})" if r.get("source") else ""
        lines += [
            f"### {i}. {r['ts_code']} {r['name']}（总分 {r['total']:.1f}）{src}",
            f"- F2 资金：今日主力净额 **{net}**，量比 {lb} → {r['F2']:.0f} 分（来源: {r.get('f2_source','')}）",
            f"- F3 催化：{r['catalyst_note'] or '—'} → {r['F3']:.0f} 分",
            f"- F5 板块：{r['ind_label']} **{ind}** → {r['F5']:.0f} 分",
        ]
        if r.get("tushare_crosscheck"):
            lines.append(f"- ⚠️ {r['tushare_crosscheck']}")
        lines.append(f"- ⚠️ 盘前交叉验证：{r['crosscheck_warn']}" if r.get("crosscheck_warn") else "- 盘前交叉验证：无异常")
        lines.append("")
    lines += [
        "---",
        "> ⚠️ 免责声明：本清单为模型 + 多数据源实时数据复核的研究信号，不构成投资建议。",
    ]
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print("    CSV:", csv_path)
    print("    MD :", md_path)


if __name__ == "__main__":
    main()
