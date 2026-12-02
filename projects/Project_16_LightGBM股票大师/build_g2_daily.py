# -*- coding: utf-8 -*-
"""g2 盘后链路（步骤①）—— 为最新交易日构建 g2 模型的 43 特征快照。

独立于 V1.1：不碰 run_scheduled.ps1 / deploy_predict.py / feature_panel_v3.parquet / lgb_model_v3.txt。
数据分层（2026-10-31 修订）：
  主库 D:/astock（Tushare 每日 17:40 追加，权威）为主；data_live/incremental_daily.parquet
  仅补主库之后的新交易日（xtdata 断链期可完全缺席）。amount 统一到千元（训练面板口径）。
  → 重算 19 个量价特征（真实最新日）
  基础面板 feature_panel_v3_enh.parquet asof → 14 个财务/事件/行业特征（慢变量近似）
  D:/astock 周更因子（moneyflow / lhb / northbound / research / board）→ 10 个 g2 新因子（最新可用≤目标日，前向填充，诚实标注滞后）

输出：data_live/g2_latest_features.parquet（43 特征，目标日，与 features_v3_g2_strong_real 同序）

用法：python build_g2_daily.py --date 2026-08-25   （缺省取主库/增量库较新日）
      python build_g2_daily.py --date 20261030 --out %TEMP%/g2tmp/snap.parquet   （验证用，不写生产）
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

import data_config as DC
import g2_realtime as RT

HERE = DC.PROJECT_DIR
DATA = DC.DATA_DIR
LIVE = DC.LIVE_DIR
ASTOCK = DC.ASTOCK_DIR
INCR = os.path.join(LIVE, "incremental_daily.parquet")
PANEL_ENH = os.path.join(DATA, "feature_panel_v3_enh.parquet")
G2_META = DC.g2_live()[1]  # 读 live 指针的 meta（周更重训 promote 后自动跟随），缺失回退 08-25 初始 live
OUT = os.path.join(LIVE, "g2_latest_features.parquet")

RAW_COLS = ["close", "pct_chg", "vol", "amount", "turnover_rate", "volume_ratio",
            "pe_ttm", "pb", "dv_ttm", "circ_mv", "is_st"]

# 量价特征计算窗口（每股最近 N 行）——2026-10-19 OOM 修复
# 背景：原实现对全历史 1,477 万行算 23 个滚动/EMA 特征，中间对象（每个 ~118MB）峰值 >5GB，
#   10-14/15/16/19 连续失败：numpy.core._exceptions._ArrayMemoryError:
#   Unable to allocate 56.3 MiB for an array with shape (14770324,) and data type int32
#   （build_g2_daily.py:76 groupby().transform(ewm)）。
# 安全性：main() 最终只消费「目标日」一列特征（L170-172），而 250 日滚动只需 250 行、
#   EMA(span<=26) / RSI6(alpha=1/6) 在 300 行后已数值收敛（(5/6)^300≈1e-24），
#   横截面中位数 rel_mom_20 同日股票亦全量在位 -> 与全历史计算等价。
FEATURE_WINDOW = 300


def compute_price_features(df):
    """复用 merge_live_features 的量价特征重算（真实最新日）。"""
    gkey = df["ts_code"]
    close = df["close"].astype(float)

    def gshift(s, n):
        return s.groupby(gkey).shift(n)

    def groll(s, w, agg="mean"):
        r = s.groupby(gkey).rolling(w, min_periods=w).agg(agg)
        r = r.reset_index(level=0, drop=True)
        r.index = df.index
        return r

    feats = pd.DataFrame(index=df.index)
    feats["mom_5"] = close / gshift(close, 5) - 1.0
    feats["mom_10"] = close / gshift(close, 10) - 1.0
    feats["mom_20"] = close / gshift(close, 20) - 1.0
    feats["mom_60"] = close / gshift(close, 60) - 1.0
    high250 = groll(close, 250, "max")
    low250 = groll(close, 250, "min")
    feats["pos_250"] = close / high250
    feats["dist_250_low"] = close / low250 - 1.0
    feats["volume_ratio"] = df["volume_ratio"].astype(float)
    vol_ma5 = groll(df["vol"].astype(float), 5)
    vol_ma20 = groll(df["vol"].astype(float), 20)
    feats["vol_ratio_5_20"] = vol_ma5 / vol_ma20
    feats["amount_ma5"] = np.log1p(groll(df["amount"].astype(float), 5))
    feats["turn_ma5"] = groll(df["turnover_rate"].astype(float), 5)
    ma20 = groll(close, 20)
    ma60 = groll(close, 60)
    feats["above_ma20"] = close / ma20 - 1.0
    feats["above_ma60"] = close / ma60 - 1.0
    delta = close.groupby(gkey).diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.groupby(gkey).transform(lambda s: s.ewm(alpha=1.0 / 6, min_periods=6).mean())
    avg_loss = loss.groupby(gkey).transform(lambda s: s.ewm(alpha=1.0 / 6, min_periods=6).mean())
    feats["rsi6"] = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss.replace(0.0, np.nan))
    ema12 = close.groupby(gkey).transform(lambda s: s.ewm(span=12, adjust=False).mean())
    ema26 = close.groupby(gkey).transform(lambda s: s.ewm(span=26, adjust=False).mean())
    dif = ema12 - ema26
    dea = dif.groupby(gkey).transform(lambda s: s.ewm(span=9, adjust=False).mean())
    feats["macd_hist"] = (dif - dea) * 2.0
    ret1 = close / gshift(close, 1) - 1.0
    feats["vol20"] = groll(ret1, 20, "std")
    feats["log_mv"] = np.log(df["circ_mv"].astype(float))
    feats["pe_ttm"] = df["pe_ttm"].astype(float)
    feats["pb"] = df["pb"].astype(float)
    feats["dv_ttm"] = df["dv_ttm"].astype(float)
    mkt_mom20 = feats["mom_20"].groupby(df["trade_date"]).transform("median")
    feats["rel_mom_20"] = feats["mom_20"] - mkt_mom20
    return feats


def asof_latest(df, cols, fill=0.0):
    """取每股 trade_date<=target 的最后一行（asof），缺失填 fill。df 需含 trade_date/ts_code。"""
    g = df.groupby("ts_code")[cols].last().fillna(fill)
    return g


# ---- [1/6] 合并行情：流式读取（T-20261020-001，2026-12-03）----
# 旧实现在主库全量 1,494 万行上 concat + drop_duplicates + sort，随后才截断到每股
# 最近 300 行（约 145 万行），9.2 GB 峰值主要花在「先全量合并、再截断」。
# 新实现：主库按 trade_date 全局升序（2026-12-03 实测 14,946,432 行 0 违规），
# 逐批读取 -> 过滤 -> 合并进「每股票最近 FEATURE_WINDOW 行」的运行缓冲，常驻行数
# 从 1,494 万降到约 150 万；一旦检测到顺序被破坏，回退全量路径保证语义不变。
MERGE_BATCH_ROWS = 1_000_000


class _MainDailyUnsorted(Exception):
    pass


def _universe_codes():
    uni = pd.read_csv(DC.UNIVERSE)
    uni_codes = set(uni[uni["enabled"] == True]["code"].astype(str))
    return set(c for c in uni_codes if not c.startswith("688") and not c.startswith(("4", "8")))


def _main_batch_columns():
    # 顺序即最终列序：[trade_date, ts_code] + RAW_COLS + float_share/pre_close
    return ["trade_date", "ts_code"] + RAW_COLS + ["float_share", "pre_close"]


def _read_main_streaming(uni_codes, target=None, batch_rows=MERGE_BATCH_ROWS):
    """流式读主库，只保留每股最近 FEATURE_WINDOW 行。返回 (main_df, main_max, rows_read)。"""
    cols = _main_batch_columns()
    pf = pq.ParquetFile(DC.MAIN_DAILY)
    buf = None
    last_date = None
    main_max = None
    rows_read = 0
    for batch in pf.iter_batches(batch_size=batch_rows, columns=cols):
        df = batch.to_pandas()
        if "ts_code" not in df.columns:  # parquet 带 pandas 索引元数据（真实主库即如此）
            df = df.reset_index()
        td = df["trade_date"]
        if not td.is_monotonic_increasing or (
                last_date is not None and len(td) and td.iloc[0] < last_date):
            raise _MainDailyUnsorted()
        if len(td):
            last_date = td.iloc[-1]
        df["ts_code"] = df["ts_code"].astype(str)
        df = df[df["ts_code"].isin(uni_codes) & (df["is_st"] == 0)]
        if len(df):
            bmax = df["trade_date"].max()
            if main_max is None or bmax > main_max:
                main_max = bmax
        if target is not None:
            df = df[df["trade_date"] <= target]
        rows_read += len(df)
        if buf is not None:
            df = pd.concat([buf, df], ignore_index=True) if len(df) else buf
        if len(df):
            df = df.groupby("ts_code", sort=False).tail(FEATURE_WINDOW)
        buf = df
    if buf is None:
        buf = pd.DataFrame(columns=cols)
    return buf, main_max, rows_read


def _read_main_full(uni_codes, target=None):
    """全量读取主库（排序守卫不通过时的回退路径，语义与 2026-12-03 前一致）。"""
    main_df = pd.read_parquet(DC.MAIN_DAILY, columns=RAW_COLS + ["float_share", "pre_close"]).reset_index()
    main_df["trade_date"] = pd.to_datetime(main_df["trade_date"])
    main_df["ts_code"] = main_df["ts_code"].astype(str)
    main_df = main_df[main_df["ts_code"].isin(uni_codes)]
    main_df = main_df[main_df["is_st"] == 0]
    main_max = main_df["trade_date"].max()
    if target is not None:
        main_df = main_df[main_df["trade_date"] <= target]
    rows_read = len(main_df)
    main_df = main_df.sort_values(["ts_code", "trade_date"]).groupby("ts_code").tail(FEATURE_WINDOW)
    return main_df, main_max, rows_read


def build_merged_daily(date_str=None):
    """[1/6] 构造合并行情（主库 + 增量）并截断到每股最近 FEATURE_WINDOW 行。

    返回 (merged, target)。业务口径（窗口 300、列、日期对齐、增量只补主库之后）
    与旧实现逐项一致；仅内存/IO 路径改为流式 + 增量缓冲。
    """
    uni_codes = _universe_codes()
    target_arg = pd.Timestamp(date_str) if date_str else None
    try:
        main_df, main_max, main_rows = _read_main_streaming(uni_codes, target=target_arg)
    except _MainDailyUnsorted:
        print("    !! 主库非按 trade_date 全局升序，回退全量读取（语义不变，峰值升高）")
        main_df, main_max, main_rows = _read_main_full(uni_codes, target=target_arg)

    # 增量库可能不存在（xtdata 断链期），也可能与主库日期重叠
    if os.path.exists(INCR):
        incr = pd.read_parquet(INCR)
        incr["trade_date"] = pd.to_datetime(incr["trade_date"])
        incr["ts_code"] = incr["ts_code"].astype(str)
        # 增量库列名为 xtdata 风格 volume；RAW_COLS 用 vol。不 rename 会导致最新日 vol 全 NaN
        # → vol_ratio_5_20/vol_ratio_5_20 等量价特征 train-serving skew（2026-09-02 修复，对齐 refresh_panel_v3）
        if "volume" in incr.columns and "vol" not in incr.columns:
            incr = incr.rename(columns={"volume": "vol"})
        if "preClose" in incr.columns and "pre_close" not in incr.columns:
            incr = incr.rename(columns={"preClose": "pre_close"})
        # 单位统一到「千元」（训练面板口径，2026-10-31 修复）：
        # 主库 stock_daily.amount 是千元（Tushare），增量库是元（xtdata），差 1000 倍。
        # 训练面板 feature_panel_v3 的 amount_ma5 中位 ≈11.8 = log1p(千元)，
        # 模型 1212 个 amount_ma5 分裂阈值全部落在 8.75~14.30（千元区间）；
        # 而旧实现直接喂元口径（≈18.3）→ 该特征恒在阈值右侧，等于失效。
        if "amount" in incr.columns:
            incr["amount"] = incr["amount"].astype(float) / 1000.0
        incr = incr[incr["ts_code"].isin(uni_codes)]
    else:
        incr = pd.DataFrame(columns=["trade_date", "ts_code"])
    incr_max = incr["trade_date"].max() if len(incr) else None
    # 目标日取主库/增量库较新者（2026-10-31 修复）：原实现只取增量库最大日，
    # 增量库断链时 target 被钉死在旧日期，主库已更新的交易日全部被 <=target 截掉，
    # 导致 10-26~10-30 候选缺失、夜间把 10-23 候选贴成次日文件名。
    if target_arg is not None:
        target = target_arg
    else:
        target = max(main_max, incr_max) if incr_max is not None else main_max
    print("    主库到 %s | 增量到 %s | 目标 %s" % (
        main_max.date(), incr_max.date() if incr_max is not None else "N/A", target.date()))
    # 慢变量基准必须 asof 目标日：主库已推进时直接取全表最后一行会把未来值带进历史回填
    # 主库覆盖的日期以主库为准（真实估值/换手），增量只补主库之后的新交易日
    incr_full = incr[incr["trade_date"] > main_max].copy() if len(incr) else incr.copy()
    # F6 估值补字段（2026-09-03 修复）：增量库仅 OHLCV，逐日用主库每股慢变量 × 当日真实 close
    # 反推当日估值，替代「主库最后值前向填充」（后者让增量日估值滞后 11 天，pe_ttm/pb/circ_mv 全用 8/21 旧值）。
    # 口径已在主库 daily 交叉验证（d0→d1 反推 vs 官方，pe/pb/dv/mv 中位误差 0.00%）：
    #   pe_ttm = close / EPS_ttm          EPS_ttm = close_主库 / pe_ttm_主库
    #   pb     = close / BVPS             BVPS    = close_主库 / pb_主库
    #   dv_ttm = DPS / close              DPS     = dv_ttm_主库 * close_主库
    #   circ_mv(万元)   = float_share(万股) * close(元)
    #   turnover_rate(%) = vol(手) / float_share(万股)
    #   pct_chg = close/preClose - 1（增量库自带 preClose，真实值）
    main_last = None
    if len(incr_full):
        # 只取每股最后一行（窗口截断后最后一行的日期不变，与旧全量路径等价）
        main_last = main_df.sort_values(["ts_code", "trade_date"]).groupby("ts_code").tail(1).set_index("ts_code")
    if not incr_full.empty and main_last is not None and "float_share" in main_last.columns:
        ml = main_last
        eps_ttm = incr_full["ts_code"].map(ml["close"] / ml["pe_ttm"].replace(0, np.nan))
        bvps = incr_full["ts_code"].map(ml["close"] / ml["pb"].replace(0, np.nan))
        dps = incr_full["ts_code"].map(ml["dv_ttm"] * ml["close"])
        fs = incr_full["ts_code"].map(ml["float_share"])
        incr_full["pct_chg"] = (incr_full["close"] / incr_full["pre_close"] - 1.0).replace([np.inf, -np.inf], np.nan)
        incr_full["turnover_rate"] = incr_full["vol"] / fs
        incr_full["circ_mv"] = fs * incr_full["close"]
        incr_full["pe_ttm"] = incr_full["close"] / eps_ttm
        incr_full["pb"] = incr_full["close"] / bvps
        incr_full["dv_ttm"] = dps / incr_full["close"]
        incr_full["is_st"] = incr_full["ts_code"].map(ml["is_st"])
        # volume_ratio 口径难精确复现（主库≈多日均量加权），保持主库最后值前向填充（滞后影响小）
        incr_full["volume_ratio"] = incr_full["ts_code"].map(ml["volume_ratio"])
    fill_cols = ["pct_chg", "turnover_rate", "volume_ratio", "pe_ttm", "pb", "dv_ttm", "circ_mv", "is_st"]
    if len(incr_full) and "ts_code" in incr_full.columns and main_last is not None:
        for c in fill_cols:
            if c not in incr_full.columns and c in main_last.columns:
                incr_full[c] = incr_full["ts_code"].map(main_last[c])
    parts = [main_df]
    if len(incr_full):
        parts.append(incr_full[[c for c in ["ts_code", "trade_date", "pre_close"] + RAW_COLS
                                if c in incr_full.columns]])
    merged = pd.concat(parts, ignore_index=True)
    for c in RAW_COLS:
        if c not in merged.columns:
            merged[c] = np.nan
    merged = merged.drop_duplicates(subset=["ts_code", "trade_date"], keep="last").sort_values(["ts_code", "trade_date"])
    merged = merged[merged["trade_date"] <= target]
    n_merged = len(merged)
    n_rows = main_rows + len(incr_full)
    print(f"    合并后（窗口截断前）{n_rows:,} 行 | 最新可用 {merged['trade_date'].max().date()}")
    merged = merged.groupby("ts_code", sort=False).tail(FEATURE_WINDOW).copy()
    print(f"    特征窗口截断：{n_merged:,} -> {len(merged):,} 行（每股最近 {FEATURE_WINDOW} 行）")
    return merged, target


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="目标交易日，缺省取增量库最新日")
    ap.add_argument("--realtime-f2", default=None,
                    help="对指定 ts_code 列表（逗号分隔）实时采集当日主力净额覆盖周更值；缺省仅周更")
    ap.add_argument("--realtime-f2-file", default=None,
                    help="从文件（每行一个 ts_code）读取实时采集 F2 的股票池")
    ap.add_argument("--out", default=None,
                    help="输出快照路径（默认 data_live/g2_latest_features.parquet；验证时指到临时目录）")
    args = ap.parse_args()
    os.makedirs(LIVE, exist_ok=True)
    feat_cols = json.load(open(G2_META, encoding="utf-8"))["feature_cols"]
    base_ev = ["sc_is_unlock", "fin_ocf_to_profit", "sc_days_since", "fin_dt_netprofit_yoy",
               "fc_days_since", "fin_netprofit_yoy", "fc_force", "ex_days_since", "fc_pchange",
               "dv_year_sum", "ex_yoy", "industry_mom20", "turnover_rank"]
    new_factors = ["lhb_net", "lhb_count", "north_chg", "rc_rating", "rc_num",
                   "mf_main_net", "mf_elg_net", "mf_main_ratio", "ind_pct_ths", "ind_net_ths"]

    print("[1/6] 构造合并行情（主库 + 增量） ...")
    merged, target = build_merged_daily(args.date)

    print("[2/6] 重算量价特征（真实最新日） ...")
    feats = compute_price_features(merged)
    latest = merged[merged["trade_date"] == merged["trade_date"].max()][["ts_code", "trade_date"]].copy()
    for c in feats.columns:
        latest[c] = feats.loc[latest.index, c].values

    print("[3/6] 财务/事件/行业特征（基础面板 asof 近似） ...")
    # 2026-12-03 内存列裁剪（T-20261203-003 续）：enh 面板 4,899,496 行全列读取只用于
    # base_ev 13 列（+ trade_date/ts_code 键），按下游实际用到的列裁剪；缺列时保持旧行为（置 NaN）。
    _panel_cols = ["trade_date", "ts_code"] + list(base_ev)
    _panel_avail = set(pq.ParquetFile(PANEL_ENH).schema_arrow.names)
    panel = pd.read_parquet(PANEL_ENH, columns=[c for c in _panel_cols if c in _panel_avail])
    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    base = panel[panel["trade_date"] == panel["trade_date"].max()].set_index("ts_code")
    for c in base_ev:
        if c in base.columns:
            latest[c] = latest["ts_code"].map(base[c])
        else:
            latest[c] = np.nan

    print("[4/6] g2 新因子（东财当日 → MCP 当日 → D:/astock 周更回退） ...")
    # 龙虎榜净买/次数：优先东财 datacenter 当日（方案B全自动，复刻 D:/astock 去重口径），
    # 次选悟道 MCP 当日文件（方案A），均缺失则回退 D:/astock 周更
    lhb = RT.fetch_lhb_eastmoney(target.strftime("%Y-%m-%d"))
    src = "东财"
    if not lhb:
        lhb = RT.fetch_lhb_from_mcp_file(target.strftime("%Y-%m-%d"), lhb_dir=os.path.join(DATA, "real"))
        src = "MCP"
    if lhb:
        latest["lhb_net"] = latest["ts_code"].map(lambda c: (lhb.get(c) or {}).get("lhb_net", 0.0)).fillna(0.0)
        latest["lhb_count"] = latest["ts_code"].map(lambda c: (lhb.get(c) or {}).get("lhb_count", 0)).fillna(0)
        print(f"    龙虎榜用{src}当日数据：覆盖 {len(lhb)} 只（{target.date()}）")
    else:
        tl = pd.read_parquet(os.path.join(ASTOCK, "lhb", "top_list.parquet")).reset_index()
        tl["trade_date"] = pd.to_datetime(tl["trade_date"])
        tl = tl[tl["trade_date"] <= target]
        tl_g = tl.groupby(["ts_code", "trade_date"]).agg(lhb_net=("net_amount", "sum"), lhb_count=("net_amount", "size")).reset_index()
        for c in ["lhb_net", "lhb_count"]:
            latest[c] = latest["ts_code"].map(asof_latest(tl_g, [c]).get(c, 0.0) if len(tl_g) else {}).fillna(0.0)
        print("    龙虎榜无当日源，回退 D:/astock 周更（可能滞后数天）")
    # 北向持股变动
    # 北向持股变动：2024-08 后一度季频披露；2026-09-14 实测 Tushare hk_hold 已恢复日频
    # （09-07~09-11 每日 959~1011 只），且 D:/astock/northbound/hk_hold_full.parquet 已由
    # scripts/refresh_online_incremental.py 在线增量补到 T-1。此处仍按 D:/astock 最新可用（≤目标日）。
    try:
        hk = pd.read_parquet(os.path.join(ASTOCK, "northbound", "hk_hold_full.parquet"))
        hk["trade_date"] = pd.to_datetime(hk["trade_date"])
        hk = hk[hk["trade_date"] <= target].sort_values(["ts_code", "trade_date"])
        hk["north_chg"] = hk.groupby("ts_code")["ratio"].diff()
        hk_chg = hk[["ts_code", "trade_date", "north_chg"]].dropna(subset=["north_chg"])
        latest["north_chg"] = latest["ts_code"].map(asof_latest(hk_chg, ["north_chg"]).get("north_chg", 0.0) if len(hk_chg) else {}).fillna(0.0)
    except Exception as e:
        latest["north_chg"] = 0.0
        print(f"    北向数据读取失败（{e}），置 0")
    # 研报评级/数量：优先东财 reportapi 当日（已落地），缺失回退 D:/astock 周更
    rc_em = RT.fetch_research_eastmoney(target.strftime("%Y-%m-%d"))
    if rc_em:
        latest["rc_rating"] = latest["ts_code"].map(lambda c: (rc_em.get(c) or {}).get("rc_rating", 0.0)).fillna(0.0)
        latest["rc_num"] = latest["ts_code"].map(lambda c: (rc_em.get(c) or {}).get("rc_num", 0)).fillna(0)
        print(f"    研报用东财当日数据：覆盖 {len(rc_em)} 只（{target.date()}）")
    else:
        rc = pd.read_parquet(os.path.join(ASTOCK, "research", "report_rc_daily.parquet")).reset_index()
        rc["trade_date"] = pd.to_datetime(rc["report_date"])
        rc["rc_rating_up"] = rc["rating"].map({"买入": 2, "增持": 1, "持有": 0, "中性": -1, "减持": -2, "卖出": -3})
        rc = rc[rc["trade_date"] <= target]
        rc_g = rc.groupby(["ts_code", "trade_date"]).agg(rc_num=("rating", "size"), rc_rating=("rc_rating_up", "mean")).reset_index()
        for c in ["rc_rating", "rc_num"]:
            latest[c] = latest["ts_code"].map(asof_latest(rc_g, [c]).get(c, 0.0) if len(rc_g) else {}).fillna(0.0)
        print("    研报无当日源，回退 D:/astock 周更（可能滞后数天）")
    # 个股五档资金流（moneyflow）
    # 2026-12-03 内存列裁剪（T-20261203-003 续）：14,885,017 行 × 20 列全表读取只用到
    # 6 个金额列 + 键列（ts_code/trade_date 由 parquet 索引元数据自动恢复）。
    mf = pd.read_parquet(os.path.join(ASTOCK, "moneyflow", "moneyflow.parquet"),
                         columns=["buy_sm_amount", "buy_md_amount", "buy_lg_amount",
                                  "buy_elg_amount", "sell_lg_amount", "sell_elg_amount"]).reset_index()
    mf["trade_date"] = pd.to_datetime(mf["trade_date"])
    mf = mf[mf["trade_date"] <= target]
    mf_fresh = (target - mf["trade_date"].max()).days <= 2  # Tushare 每日刷新后 T+1 新鲜
    mf["mf_main_net"] = mf["buy_lg_amount"] + mf["buy_elg_amount"] - mf["sell_lg_amount"] - mf["sell_elg_amount"]
    mf["mf_elg_net"] = mf["buy_elg_amount"] - mf["sell_elg_amount"]
    tot = mf[["buy_sm_amount", "buy_md_amount", "buy_lg_amount", "buy_elg_amount"]].sum(axis=1)
    mf["mf_main_ratio"] = np.where(tot > 0, mf["mf_main_net"] / tot, np.nan)
    for c in ["mf_main_net", "mf_elg_net", "mf_main_ratio"]:
        latest[c] = latest["ts_code"].map(asof_latest(mf, [c]).get(c, np.nan) if len(mf) else {}).fillna(0.0)
    # 同花顺板块涨幅（F5：增量库自算当日行业涨幅，替代 ths_daily 周更）与行业资金流（周更）
    comp = pd.read_parquet(os.path.join(ASTOCK, "board", "source", "parquet行业概念板块全量更新到20260814",
                                        "parquet", "行业概念板块", "行业板块成分汇总_同花顺.parquet"))
    comp["股票代码"] = comp["股票代码"].astype(str)
    comp["指数代码"] = comp["指数代码"].astype(str)
    stk2ind = comp.set_index("股票代码")["指数代码"].to_dict()
    # 当日行业涨幅：用「目标日合并行情」自算（成交额加权），与回测 ind_pct_ths 同属同花顺 881 分类
    # 2026-10-31 修复：原先取增量库当日行，增量库断链时为空 → 静默回退周更 ths_daily；
    # 现改用 merged（主库覆盖的日期以主库为准），并显式传 preClose（compute_industry_pct_daily
    # 内部按 close/preClose 重算 pct_chg，主库 pct_chg 是百分数、不能直接当小数用）。
    day_df = merged[merged["trade_date"] == target].copy()
    day_df["preClose"] = day_df["pre_close"].astype(float)
    ind_pct_daily = RT.compute_industry_pct_daily(day_df, comp)
    if ind_pct_daily:
        print("    F5 当日行业涨幅自算成功：覆盖 %d 个 881 板块（合并行情 %s）" % (len(ind_pct_daily), target.date()))
    else:
        print("    !! F5 当日自算为空，回退 ths_daily 周更")
        td = pd.read_parquet(os.path.join(ASTOCK, "board", "ths_daily.parquet")).reset_index()
        td["trade_date"] = pd.to_datetime(td["trade_date"])
        td["ts_code"] = td["ts_code"].astype(str)
        td = td[(td["ts_code"].str.startswith("881")) & (td["trade_date"] <= target)]
        ind_pct = td[["trade_date", "ts_code", "pct_change"]].rename(columns={"ts_code": "ths_ind", "pct_change": "ind_pct_ths"})
        ind_pct_l = ind_pct.groupby("ths_ind").last()
        ind_pct_daily = ind_pct_l["ind_pct_ths"].to_dict()
    latest["ths_ind"] = latest["ts_code"].map(stk2ind)
    latest["ind_pct_ths"] = latest["ths_ind"].map(ind_pct_daily).fillna(0.0)
    iths = pd.read_parquet(os.path.join(ASTOCK, "board_fundflow", "moneyflow_ind_ths.parquet")).reset_index()
    iths["trade_date"] = pd.to_datetime(iths["trade_date"])
    iths["ts_code"] = iths["ts_code"].astype(str)
    iths = iths[iths["trade_date"] <= target]
    iths_l = iths.groupby("ts_code")["net_amount"].last().rename("ind_net_ths")
    latest["ind_net_ths"] = latest["ths_ind"].map(iths_l).fillna(0.0)

    # F2 实时覆盖：对指定股票池实时采集当日主力净额，替换周更值（新浪资金流逐股，只对候选池用）
    rt_codes = []
    if args.realtime_f2:
        rt_codes += [c.strip() for c in args.realtime_f2.split(",") if c.strip()]
    if args.realtime_f2_file:
        if os.path.exists(args.realtime_f2_file):
            with open(args.realtime_f2_file, encoding="utf-8") as f:
                rt_codes += [ln.strip() for ln in f if ln.strip()]
    if rt_codes:
        rt_codes = list(dict.fromkeys(rt_codes))
        print(f"    F2 实时采集 {len(rt_codes)} 只（新浪当日主力净额，逐股） ...")
        rt = RT.fetch_main_net_sina(rt_codes, target_date=target.strftime("%Y-%m-%d"))
        hit = 0
        for c in rt_codes:
            if c not in rt:
                continue
            idx = latest["ts_code"] == c
            if not idx.any():
                continue
            for col in ("mf_main_net", "mf_elg_net", "mf_main_ratio"):
                latest.loc[idx, col] = rt[c].get(col, np.nan)
            hit += 1
        print(f"    实时覆盖 {hit}/{len(rt_codes)} 只 | 未命中回退周更值")
        # 诚实标注：把实时覆盖的日期写入说明（用增量库目标日）
    else:
        if mf_fresh:
            print("    未指定 --realtime-f2，F2 用 Tushare 每日快照主源（新鲜，T+1）")
        else:
            print("    未指定 --realtime-f2，F2 用 D:/astock 周更值（Tushare刷新未就绪，可能滞后）")

    print("[5/6] 组装 43 特征并保存 ...")
    latest["trade_date"] = target
    out = latest[["ts_code", "trade_date"] + feat_cols]
    out = out.replace([np.inf, -np.inf], np.nan)
    out_path = args.out or OUT
    out.to_parquet(out_path, index=False)
    print("    快照: %s  (%d 行, %d 特征)" % (out_path, len(out), len(feat_cols)))

    print("[6/6] 说明")
    print("    - 量价特征为最新真实日（主库，增量库仅补主库之后的新交易日）")
    print("    - amount 统一为千元口径（与训练面板 amount_ma5 一致）")
    print("    - F5 板块涨幅：合并行情自算当日行业涨幅（成交额加权，881 板块，与回测同分类）")
    print("    - F2 主力净额：Tushare moneyflow 每日快照主源（19:30 刷新至 T+1，零 skew 训练同口径）；未刷新/缺失时 --realtime-f2 指定新浪当日兜底")
    print("    - 其余 g2 新因子（lhb/北向/研报/行业资金流）为 D:/astock 周更最新可用值（诚实标注滞后）")
    print("    - 主数据 D:/astock 未修改；V1.1 资产未触碰")


if __name__ == "__main__":
    main()
