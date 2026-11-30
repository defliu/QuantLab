# coding: utf-8
"""阶段4：特征扩展 —— 接入财务质量 + 事件催化（资金/催化类因子）。

在阶段0的20个量价特征基础上，新增两类共15个特征：
  A) 财务质量/增长（来自 D:/astock/finance/fina_indicator.parquet）
     fin_roe / fin_gross_margin / fin_netprofit_margin / fin_assets_turn /
     fin_ocfps / fin_cfps / fin_ocf_to_profit / fin_netprofit_yoy / fin_tr_yoy
     对齐：按 公告日(ann_date) <= T 的最近一期（merge_asof backward，防未来函数）
  B) 事件催化（业绩预告/快报/分红/股本变动）
     fc_days_since / fc_force / fc_pchange   (forecast 业绩预告)
     ex_days_since / ex_yoy                  (express 业绩快报)
     dv_year_sum                             (dividend 近365天税后现金分红)
     sc_days_since / sc_is_unlock            (share_change_event 解禁/增发)
     对齐：按事件日 <= T 的最近一次，窗口外(>90天) 置 0

用法：
  python build_features_v2.py --limit 200 ...   # 调试
  python build_features_v2.py                    # 全量
输出：
  data/feature_panel_v2.parquet   （35特征 + label + fwd_ret）
  data/features_v2.json
"""
import argparse
import json
import os
import numpy as np
import pandas as pd

import data_config as DC

HERE = DC.PROJECT_DIR
DATA = DC.MAIN_DAILY
UNIVERSE = DC.UNIVERSE
FIN = DC.FIN_FINA_INDICATOR
FORECAST = DC.FIN_FORECAST
EXPRESS = DC.FIN_EXPRESS
DIVIDEND = DC.FIN_DIVIDEND
SHARE_CHANGE = DC.FIN_SHARE_CHANGE
OUT_DIR = DC.DATA_DIR
OUT_PANEL = os.path.join(OUT_DIR, "feature_panel_v2.parquet")
OUT_META = os.path.join(OUT_DIR, "features_v2.json")

RAW_COLS = [
    "close", "open", "pre_close", "pct_chg", "vol", "amount", "turnover_rate", "volume_ratio",
    "pe_ttm", "pb", "dv_ttm", "circ_mv", "is_st", "adj_factor",
]

# 阶段0的量价特征（保持不变）
BASE_FEATURES = [
    "mom_5", "mom_10", "mom_20", "mom_60", "pos_250", "dist_250_low",
    "volume_ratio", "vol_ratio_5_20", "amount_ma5", "turn_ma5",
    "above_ma20", "above_ma60", "rsi6", "macd_hist", "vol20",
    "log_mv", "pe_ttm", "pb", "dv_ttm", "rel_mom_20",
]
# 阶段4新增：财务质量/增长
FIN_FEATURES = [
    "fin_roe", "fin_gross_margin", "fin_netprofit_margin", "fin_assets_turn",
    "fin_ocfps", "fin_cfps", "fin_ocf_to_profit",
    "fin_netprofit_yoy", "fin_tr_yoy", "fin_dt_netprofit_yoy",
]
# 阶段4新增：事件催化
EVENT_FEATURES = [
    "fc_days_since", "fc_force", "fc_pchange",
    "ex_days_since", "ex_yoy",
    "dv_year_sum",
    "sc_days_since", "sc_is_unlock",
]
ALL_FEATURES = BASE_FEATURES + FIN_FEATURES + EVENT_FEATURES

# 业绩预告类型 -> 利好分
FORECAST_FORCE = {
    "预增": 2.0, "扭亏": 2.0, "略增": 1.0, "续盈": 1.0,
    "略减": -1.0, "预减": -1.0, "首亏": -2.0, "续亏": -2.0, "减亏": 1.0,
}
EVENT_WINDOW = 90   # 事件窗口（天），窗口外事件特征置0
DIV_WINDOW = 365    # 分红累计窗口（天）


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2018-01-01")
    ap.add_argument("--panel_start", default="2019-01-01")
    ap.add_argument("--fwd", type=int, default=1)
    # 2026-10-19 新增（审计 A1）：可成交标签口径开关。默认 close 保持现网行为，
    # 切到 open 后标签 = open(T+1) → open(T+1+hold)，与实盘「T 收盘出信号、T+1 开盘买」
    # 一致。切换后必须重训并过门禁，不可直接替换生产模型。
    ap.add_argument("--label-mode", default="close", choices=["close", "open"],
                    help="close=close(T)->close(T+fwd)（旧口径，含不可成交隔夜跳空）；"
                         "open=open(T+1)->open(T+1+hold)（可成交口径）")
    ap.add_argument("--hold", type=int, default=0,
                    help="label-mode=open 的持有交易日数；0 表示沿用 --fwd")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    os.makedirs(OUT_DIR, exist_ok=True)

    # ---------- 1. 日线 + 基础量价特征（复用阶段0逻辑） ----------
    print("[1/6] 读取行情并构造基础量价特征 ...")
    df = pd.read_parquet(DATA, columns=RAW_COLS)
    df = df[pd.to_datetime(df.index.get_level_values("trade_date")) >= args.start]
    uni = pd.read_csv(UNIVERSE)
    uni_codes = set(uni[uni["enabled"] == True]["code"].astype(str).tolist())
    df = df[df.index.get_level_values("ts_code").isin(uni_codes)]
    df = df[df["is_st"] == 0]
    codes = df.index.get_level_values("ts_code")
    df = df[~codes.str.startswith("688") & ~codes.str.startswith(("4", "8"))]
    if args.limit > 0:
        keep = list(dict.fromkeys(df.index.get_level_values("ts_code")))[: args.limit]
        df = df[df.index.get_level_values("ts_code").isin(keep)]
    for c in df.columns:
        if df[c].dtype == "float64":
            df[c] = df[c].astype("float32")
    df = df.reset_index()
    df["trade_date"] = pd.to_datetime(df["trade_date"]).astype("datetime64[ns]")
    df["ts_code"] = df["ts_code"].astype(str)
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    print(f"    行情行数: {len(df):,}  股票数: {df['ts_code'].nunique()}")

    close = df["close"].astype(float)
    # 2026-08-22 审计修复 R2：量价特征与标签改用复权价（close × adj_factor），
    # 避免除权除息日未复权导致的假跳空污染动量/均线/RSI/MACD 与 fwd_ret 标签。
    adj = df["adj_factor"].astype(float)
    adj_close = close * adj  # 后复权价（复权因子单调，动量/均线/比值不受基数影响）
    gkey = df["ts_code"]

    def gshift(s, n):
        return s.groupby(gkey).shift(n)

    def groll(s, w, agg="mean"):
        r = s.groupby(gkey).rolling(w, min_periods=w).agg(agg)
        r = r.reset_index(level=0, drop=True)
        r.index = df.index
        return r

    feats = pd.DataFrame(index=df.index)
    feats["mom_5"] = adj_close / gshift(adj_close, 5) - 1.0
    feats["mom_10"] = adj_close / gshift(adj_close, 10) - 1.0
    feats["mom_20"] = adj_close / gshift(adj_close, 20) - 1.0
    feats["mom_60"] = adj_close / gshift(adj_close, 60) - 1.0
    high250 = groll(adj_close, 250, "max")
    low250 = groll(adj_close, 250, "min")
    feats["pos_250"] = adj_close / high250
    feats["dist_250_low"] = adj_close / low250 - 1.0
    feats["volume_ratio"] = df["volume_ratio"]
    vol_ma5 = groll(df["vol"].astype(float), 5)
    vol_ma20 = groll(df["vol"].astype(float), 20)
    feats["vol_ratio_5_20"] = vol_ma5 / vol_ma20
    feats["amount_ma5"] = np.log1p(groll(df["amount"].astype(float), 5))
    feats["turn_ma5"] = groll(df["turnover_rate"].astype(float), 5)
    ma20 = groll(adj_close, 20)
    ma60 = groll(adj_close, 60)
    feats["above_ma20"] = adj_close / ma20 - 1.0
    feats["above_ma60"] = adj_close / ma60 - 1.0
    delta = adj_close.groupby(gkey).diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.groupby(gkey).transform(lambda s: s.ewm(alpha=1.0 / 6, min_periods=6).mean())
    avg_loss = loss.groupby(gkey).transform(lambda s: s.ewm(alpha=1.0 / 6, min_periods=6).mean())
    feats["rsi6"] = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss.replace(0.0, np.nan))
    ema12 = adj_close.groupby(gkey).transform(lambda s: s.ewm(span=12, adjust=False).mean())
    ema26 = adj_close.groupby(gkey).transform(lambda s: s.ewm(span=26, adjust=False).mean())
    dif = ema12 - ema26
    dea = dif.groupby(gkey).transform(lambda s: s.ewm(span=9, adjust=False).mean())
    feats["macd_hist"] = (dif - dea) * 2.0
    ret1 = adj_close / gshift(adj_close, 1) - 1.0
    feats["vol20"] = groll(ret1, 20, "std")
    feats["log_mv"] = np.log(df["circ_mv"].astype(float))
    feats["pe_ttm"] = df["pe_ttm"].astype(float)
    feats["pb"] = df["pb"].astype(float)
    feats["dv_ttm"] = df["dv_ttm"].astype(float)
    mkt_mom20 = feats["mom_20"].groupby(df["trade_date"]).transform("median")
    feats["rel_mom_20"] = feats["mom_20"] - mkt_mom20

    # ---------- 2. 财务质量/增长（asof 对齐到公告日） ----------
    print("[2/6] 构造财务质量/增长特征 ...")
    RAW_FIN_COLS = [
        "roe", "gross_margin", "netprofit_margin", "assets_turn",
        "ocfps", "cfps", "ocf_to_profit", "netprofit_yoy", "tr_yoy", "dt_netprofit_yoy",
    ]
    fin = pd.read_parquet(FIN, columns=["ts_code", "end_date", "ann_date"] + RAW_FIN_COLS)
    fin = fin.rename(columns=dict(zip(RAW_FIN_COLS, FIN_FEATURES)))
    fin = fin.dropna(subset=["ann_date"])
    fin["ann_date"] = pd.to_datetime(fin["ann_date"], errors="coerce").astype("datetime64[ns]")
    fin = fin.dropna(subset=["ann_date"]).copy()
    fin["ts_code"] = fin["ts_code"].astype(str)
    fin = fin.sort_values(["ts_code", "ann_date"])
    fin_groups = {k: g for k, g in fin.groupby("ts_code")}

    fin_vals = {}
    for col in FIN_FEATURES:
        fin_vals[col] = np.full(len(df), np.nan, dtype="float32")
    fin_days = np.full(len(df), 9999, dtype="int32")

    grp_idx = df.groupby("ts_code").indices
    for code, idx in grp_idx.items():
        sub = df.iloc[idx]
        f = fin_groups.get(code)
        if f is None or len(f) == 0:
            continue
        m = pd.merge_asof(
            sub[["trade_date"]], f[["ann_date"] + FIN_FEATURES],
            left_on="trade_date", right_on="ann_date", direction="backward",
        )
        for col in FIN_FEATURES:
            fin_vals[col][idx] = m[col].astype("float32").values
        # 用 numpy 计算天数差（避免 Series 按 index 对齐导致长度翻倍）
        # T-20260912-001 修复：NaT.astype(float64) 是 -9.2e18 而非 NaN，np.isnan 拦不住，
        # int32 转换溢出成 -2147483648（该股首份财报公告晚于面板日的行）。显式 NaT→NaN。
        td_raw = (sub["trade_date"].values - m["ann_date"].values).astype("timedelta64[D]")
        td = td_raw.astype("float64")
        td[np.isnat(td_raw)] = np.nan
        fin_days[idx] = np.where(np.isnan(td), 9999, td).astype("int32")
    for col in FIN_FEATURES:
        feats[col] = fin_vals[col]
    feats["fin_days_since"] = fin_days
    # 财务报告太旧（>400天）视为缺失
    stale = fin_days > 400
    for col in FIN_FEATURES:
        feats[col] = feats[col].mask(stale)

    # ---------- 3. 事件催化：业绩预告 / 快报 ----------
    print("[3/6] 构造业绩预告/快报事件特征 ...")

    def event_merge(ev_df, ev_cols, ev_key):
        """按 ts_code 循环 merge_asof 取最近一次事件，返回 {col: ndarray} 与 days_since。"""
        ev = ev_df.copy()
        ev["ts_code"] = ev["ts_code"].astype(str)
        ev[ev_key] = pd.to_datetime(ev[ev_key], errors="coerce").astype("datetime64[ns]")
        ev = ev.dropna(subset=[ev_key])
        ev = ev.sort_values(["ts_code", ev_key])
        groups = {k: g for k, g in ev.groupby("ts_code")}
        out = {c: np.full(len(df), 0.0, dtype="float32") for c in ev_cols}
        days = np.full(len(df), 9999, dtype="int32")
        grp_idx = df.groupby("ts_code").indices
        for code, idx in grp_idx.items():
            g = groups.get(code)
            if g is None or len(g) == 0:
                continue
            sub = df.iloc[idx]
            m = pd.merge_asof(
                sub[["trade_date"]], g[[ev_key] + ev_cols],
                left_on="trade_date", right_on=ev_key, direction="backward",
            )
            # T-20260912-001 修复：NaT.astype(float64) 是 -9.2e18 而非 NaN → int32 溢出 -2147483648
            td_raw = (sub["trade_date"].values - m[ev_key].values).astype("timedelta64[D]")
            td = td_raw.astype("float64")
            td[np.isnat(td_raw)] = np.nan
            days[idx] = np.where(np.isnan(td), 9999, td).astype("int32")
            for c in ev_cols:
                out[c][idx] = m[c].astype("float32").values
        return out, days

    # 业绩预告
    fc = pd.read_parquet(FORECAST, columns=["ts_code", "ann_date", "type", "p_change_max"])
    fc["force"] = fc["type"].map(FORECAST_FORCE).fillna(0.0).astype("float32")
    fc = fc[["ts_code", "ann_date", "force", "p_change_max"]].rename(columns={"p_change_max": "pchange"})
    fc_res, fc_days = event_merge(fc, ["force", "pchange"], "ann_date")
    feats["fc_days_since"] = fc_days
    feats["fc_force"] = np.where(fc_days <= EVENT_WINDOW, fc_res["force"], 0.0)
    feats["fc_pchange"] = np.where(fc_days <= EVENT_WINDOW, fc_res["pchange"], 0.0)

    # 业绩快报
    ex = pd.read_parquet(EXPRESS, columns=["ts_code", "ann_date", "yoy_net_profit"])
    ex_res, ex_days = event_merge(ex.rename(columns={"yoy_net_profit": "yoy"}), ["yoy"], "ann_date")
    feats["ex_days_since"] = ex_days
    feats["ex_yoy"] = np.where(ex_days <= EVENT_WINDOW, ex_res["yoy"], 0.0)

    # ---------- 4. 事件催化：分红 / 股本变动 ----------
    print("[4/6] 构造分红/股本变动特征 ...")
    dv = pd.read_parquet(DIVIDEND, columns=["ts_code", "ann_date", "cash_div_tax"])
    dv["ann_date"] = pd.to_datetime(dv["ann_date"], errors="coerce").astype("datetime64[ns]")
    dv = dv.dropna(subset=["ann_date"]).copy()
    dv["ts_code"] = dv["ts_code"].astype(str)
    # 近 DIV_WINDOW 天税后现金分红合计
    dv_sum = np.zeros(len(df), dtype="float32")
    dv_groups = {k: g for k, g in dv.sort_values(["ts_code", "ann_date"]).groupby("ts_code")}
    grp_idx = df.groupby("ts_code").indices
    for code, idx in grp_idx.items():
        g = dv_groups.get(code)
        if g is None or len(g) == 0:
            continue
        sub = df.iloc[idx]
        pos = np.searchsorted(g["ann_date"].values, sub["trade_date"].values, side="right")
        total = np.zeros(len(sub), dtype="float32")
        gdates = g["ann_date"].values
        gcash = g["cash_div_tax"].fillna(0.0).to_numpy()
        for i, p in enumerate(pos):
            lo = max(0, p - 30)  # 最多回溯30条分红记录，窗口内累计
            seg = gcash[lo:p]
            segd = (sub["trade_date"].values[i] - gdates[lo:p]).astype("timedelta64[D]").astype(int)
            total[i] = seg[(segd <= DIV_WINDOW) & (segd >= 0)].sum()
        dv_sum[idx] = total
    feats["dv_year_sum"] = dv_sum

    # 股本变动（解禁/增发）
    sc = pd.read_parquet(SHARE_CHANGE, columns=["ts_code", "change_date", "change_reason"])
    sc["change_date"] = pd.to_datetime(sc["change_date"], errors="coerce")
    sc = sc.dropna(subset=["change_date"]).copy()
    sc["ts_code"] = sc["ts_code"].astype(str)
    reason = sc["change_reason"].fillna("")
    sc["is_unlock"] = (reason.str.contains("限售|增发|非公开|配股", na=False)).astype("float32")
    sc = sc[["ts_code", "change_date", "is_unlock"]]
    sc_res, sc_days = event_merge(sc, ["is_unlock"], "change_date")
    feats["sc_days_since"] = sc_days
    feats["sc_is_unlock"] = np.where(sc_days <= EVENT_WINDOW, sc_res["is_unlock"], 0.0)

    # ---------- 5. 标签 + 保存 ----------
    print("[5/6] 构造标签并过滤 ...")
    # R2：fwd_ret 用复权价计算（adj_close），除权日不再产生假跳空标签
    if args.label_mode == "open":
        # 可成交口径：入场 = T+1 开盘（实盘执行时点），出场 = T+1+hold 开盘。
        # 复权后开盘价（open * adj_factor）保证除权日不产生假跳空。
        _hold = args.hold or args.fwd
        _o_adj = df["open"].astype(float) * adj
        fwd_ret = gshift(_o_adj, -(1 + _hold)) / gshift(_o_adj, -1) - 1.0
        print(f"    标签口径: open(T+1)->open(T+{1 + _hold})（可成交）")
    else:
        fwd_ret = gshift(adj_close, -args.fwd) / adj_close - 1.0
        print(f"    标签口径: close(T)->close(T+{args.fwd})（旧口径，含隔夜跳空）")
    feats["fwd_ret"] = fwd_ret
    # 2026-10-19 修复（审计 B5）：fwd_ret 为 NaN 时 (NaN > 0) 为 False，原实现会把
    # 面板最后一个交易日全部标成 label=0（实测 2840 行，约占最后一日全样本），
    # 等于把"未知"当成"下跌"喂进训练。改为保留 NaN，由训练侧 dropna 排除。
    feats["label"] = np.where(fwd_ret.isna(), np.nan,
                              (fwd_ret > 0.0).astype("float64"))

    # 入场可执行性（2026-10-19 新增，审计 A1/P0）：
    # 实盘 T 日收盘出信号 → T+1 开盘买入。若 T+1 开盘即涨停（open >= up_limit）
    # 或停牌/无量，实盘根本买不进；这类样本若留在训练集，模型会被优化成
    # "追买不到的票"（实测实盘模型 Top2 中 30.1% 开盘即涨停）。
    # 该列由训练脚本与 IC 评估统一排除，不参与预测。
    # 用 pre_close + 板块规则推涨停价（不用 up_limit：增量区无该字段，会被主库
    # 最后一日旧值 ffill，导致最近两周判断失真）。
    _o_n = gshift(df["open"].astype(float), -1)
    _pc_n = gshift(df["pre_close"].astype(float), -1)
    _v_n = gshift(df["vol"].astype(float), -1)
    _code6 = df["ts_code"].astype(str).str.split(".").str[0]
    _is_st = df["is_st"].astype(float).fillna(0.0)
    _lim = np.where(_is_st > 0, 0.05,
                    np.where(_code6.str.startswith(("300", "688")), 0.20,
                             np.where(_code6.str.startswith("8"), 0.30, 0.10)))
    _up = _pc_n * (1.0 + _lim)
    _blocked = (_o_n.isna()) | (_v_n.isna()) | (_v_n <= 0)
    _blocked = _blocked | ((_up.notna()) & (_o_n.notna()) & (_o_n >= _up - 0.005))
    feats["entry_blocked"] = _blocked.astype("int8")

    feats["trade_date"] = df["trade_date"]
    feats["ts_code"] = df["ts_code"]

    # 2026-11-30 T-20261130-003：分块过滤+流式落盘。整表 feats[mask].copy() 在
    # 7.8M 行 × ~200 列时触发 numpy OOM（Unable to allocate 1.22 GiB, shape (21,7805563)），
    # 生产机 31.4GB 内存 / 12.4GB 页面文件在盘中多进程并存时必然复现。
    # 改为按行位置分块 copy/过滤/写 parquet，再用 ParquetWriter 顺序拼接，数值与行序不变
    # （2026-11-30 全量实测：4,915,814 行，2019-01-10 → 2026-11-30，与旧面板 11-27 尾部逐值 diff=0）。
    print("[6/6] 保存（分块）...")
    _mask = (feats["trade_date"] >= pd.Timestamp(args.panel_start)).to_numpy()
    _pos = np.flatnonzero(_mask)
    import pyarrow.parquet as _pq
    _parts_dir = os.path.join(OUT_DIR, "_v2_build_parts")
    os.makedirs(_parts_dir, exist_ok=True)
    for _f in os.listdir(_parts_dir):
        if _f.endswith(".parquet"):
            os.remove(os.path.join(_parts_dir, _f))
    _CH = 600000
    _parts = []
    _before = 0
    _n_rows = 0
    _min_d = None
    _max_d = None
    _codes = set()
    for _i in range(0, len(_pos), _CH):
        _blk = feats.iloc[_pos[_i:_i + _CH]].copy()
        _before += len(_blk)
        _blk = _blk.replace([np.inf, -np.inf], np.nan)
        _blk = _blk.dropna(subset=BASE_FEATURES)
        if len(_blk) == 0:
            continue
        _p = os.path.join(_parts_dir, "part_%03d.parquet" % (_i // _CH))
        _blk.to_parquet(_p, index=False)
        _parts.append(_p)
        _n_rows += len(_blk)
        _d0 = _blk["trade_date"].min(); _d1 = _blk["trade_date"].max()
        _min_d = _d0 if _min_d is None or _d0 < _min_d else _min_d
        _max_d = _d1 if _max_d is None or _d1 > _max_d else _max_d
        _codes.update(_blk["ts_code"].unique().tolist())
        print(f"    分块 {_i // _CH + 1}: {len(_blk):,} 行")
        del _blk
    _writer = None
    for _p in _parts:
        _t = _pq.read_table(_p)
        if _writer is None:
            _writer = _pq.ParquetWriter(OUT_PANEL, _t.schema)
        _writer.write_table(_t)
        del _t
    if _writer is not None:
        _writer.close()
    print(f"    过滤前: {_before:,} -> 过滤后: {_n_rows:,}")
    meta = {
        "feature_cols": ALL_FEATURES,
        "base_features": BASE_FEATURES,
        "fin_features": FIN_FEATURES,
        "event_features": EVENT_FEATURES,
        "label_col": "label",
        "fwd_ret_col": "fwd_ret",
        "entry_blocked_col": "entry_blocked",
        "fwd_days": args.fwd,
        "label_mode": args.label_mode,
        "label_hold_days": (args.hold or args.fwd) if args.label_mode == "open" else None,
        "n_rows": _n_rows,
        "n_stocks": int(len(_codes)),
        "date_range": [str(_min_d), str(_max_d)],
    }
    with open(OUT_META, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print("    保存到:", OUT_PANEL)
    print("    特征总数:", len(ALL_FEATURES), "（基础", len(BASE_FEATURES), "+ 财务", len(FIN_FEATURES), "+ 事件", len(EVENT_FEATURES), "）")
    print("    面板日期:", _min_d, "->", _max_d)


if __name__ == "__main__":
    main()
