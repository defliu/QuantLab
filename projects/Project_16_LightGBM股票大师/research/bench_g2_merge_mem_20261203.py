# coding=utf-8
"""T-20261020-001 基准：build_g2_daily [1/6] 合并行情段 峰值内存 old vs new。

old = build_g2_daily.py @ 853f2f9 的 [1/6] 段逐字拷贝（仅 args.date -> date_str 参数）。
new = 当前 build_g2_daily.build_merged_daily（流式读取 + 每股最近 300 行运行缓冲）。

用法（一次一个进程，串行执行；每个模式至少 2 次）:
  python research/bench_g2_merge_mem_20261203.py --mode old --out D:/Workspace/tmp/g2_build_test
  python research/bench_g2_merge_mem_20261203.py --mode new --out D:/Workspace/tmp/g2_build_test

输出：BENCH_RESULT JSON 行（peak_gb/rows/cols/dtypes/content_md5/seconds），
并写 <out>/<mode>.parquet 供逐字节/内容哈希对照。不写生产文件、不调网络。
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
sys.path.insert(0, PROJ)

import build_g2_daily as B  # noqa: E402
import data_config as DC  # noqa: E402

RAW_COLS = B.RAW_COLS
FEATURE_WINDOW = B.FEATURE_WINDOW
INCR = B.INCR


class _PMC(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


class _MEMSTAT(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def avail_gb():
    m = _MEMSTAT()
    m.dwLength = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.ullAvailPhys / 1e9


def _start_watchdog(floor_gb=2.0):
    """内存看门狗：可用物理内存低于 floor 时立刻中止，保护宿主。"""
    import threading

    def _w():
        while True:
            if avail_gb() < floor_gb:
                print("WATCHDOG: available < %.1f GB, abort" % floor_gb, flush=True)
                os._exit(99)
            time.sleep(1)

    threading.Thread(target=_w, daemon=True).start()


def peak_ws_bytes():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PMC), wt.DWORD]
    psapi.GetProcessMemoryInfo.restype = wt.BOOL
    pmc = _PMC()
    pmc.cb = ctypes.sizeof(pmc)
    ok = psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(pmc.PeakWorkingSetSize)


def merge_old(date_str=None):
    """基线：build_g2_daily.py @ 853f2f9 [1/6] 段逐字拷贝。"""
    print("[1/6] 构造合并行情（主库 + 增量） ...")
    # float_share（流通股本，万股）用于 F6 估值反推（2026-09-03 补字段），不在 RAW_COLS
    main_df = pd.read_parquet(DC.MAIN_DAILY, columns=RAW_COLS + ["float_share", "pre_close"]).reset_index()
    main_df["trade_date"] = pd.to_datetime(main_df["trade_date"])
    main_df["ts_code"] = main_df["ts_code"].astype(str)
    # 训练宇宙对齐（2026-10-31 修复）：build_features_v2 建面板时按
    # universe_all_a.csv enabled ∩ is_st==0 ∩ 非 688 ∩ 非 4/8 开头（北交所）筛选，
    # 而服务端此前用主库全量（含 688/北交所）→ 模型给训练中从未出现过的股票打分。
    # 旧口径下 amount_ma5 失效掩盖了这一点；修复单位后北交所票会直接排到第一，必须同口径。
    uni = pd.read_csv(DC.UNIVERSE)
    uni_codes = set(uni[uni["enabled"] == True]["code"].astype(str))
    uni_codes = set(c for c in uni_codes if not c.startswith("688") and not c.startswith(("4", "8")))
    main_df = main_df[main_df["ts_code"].isin(uni_codes)]
    main_df = main_df[main_df["is_st"] == 0]
    main_max = main_df["trade_date"].max()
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
    if date_str:
        target = pd.Timestamp(date_str)
    else:
        target = max(main_max, incr_max) if incr_max is not None else main_max
    print("    主库到 %s | 增量到 %s | 目标 %s" % (
        main_max.date(), incr_max.date() if incr_max is not None else "N/A", target.date()))
    # 慢变量基准必须 asof 目标日：主库已推进时直接取全表最后一行会把未来值带进历史回填
    main_asof = main_df[main_df["trade_date"] <= target]
    main_last = main_asof.sort_values(["ts_code", "trade_date"]).groupby("ts_code").tail(1).set_index("ts_code")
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
    if not incr_full.empty and "float_share" in main_last.columns:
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
    if len(incr_full) and "ts_code" in incr_full.columns:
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
    print(f"    合并后 {len(merged):,} 行 | 最新可用 {merged['trade_date'].max().date()}")

    # 2026-10-19 OOM 修复：量价特征只需「每股最近 FEATURE_WINDOW 行」。
    # 全历史 1,477 万行时 compute_price_features 的 23 个滚动/EMA 中间对象峰值 >5GB
    # （10-14/15/16/19 连续 numpy._ArrayMemoryError）。截断后仍完整覆盖 250 日滚动窗口
    # 与 EMA/RSI 收敛所需历史，且同日横截面股票全量在位 -> 目标日特征与全历史计算等价。
    n_merged = len(merged)
    merged = merged.groupby("ts_code", sort=False).tail(FEATURE_WINDOW).copy()
    print(f"    特征窗口截断：{n_merged:,} -> {len(merged):,} 行（每股最近 {FEATURE_WINDOW} 行）")
    del main_df  # 主库全历史已并入 merged 并完成截断，此后无引用 -> 释放 ~1.4GB

    return merged, target


def collect(merged, out_path):
    """确定性内容指纹：按 (ts_code, trade_date) 排序后逐列 hash_pandas_object -> md5。"""
    m = merged.sort_values(["ts_code", "trade_date"], kind="mergesort").reset_index(drop=True)
    cols = list(m.columns)
    dtypes = [str(d) for d in m.dtypes]
    h = hashlib.md5()
    h.update(json.dumps({"rows": len(m), "cols": cols, "dtypes": dtypes},
                        ensure_ascii=False).encode("utf-8"))
    for c in cols:
        arr = pd.util.hash_pandas_object(m[c], index=False).to_numpy(dtype="uint64", copy=False)
        h.update(arr.tobytes())
    m.to_parquet(out_path, index=False)
    return {"rows": len(m), "cols": cols, "dtypes": dtypes,
            "content_md5": h.hexdigest(), "file": out_path}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["old", "new"], required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    print("PREFLIGHT avail %.1f GB | mode %s" % (avail_gb(), args.mode), flush=True)
    _start_watchdog()
    t0 = time.perf_counter()
    if args.mode == "old":
        merged, target = merge_old(args.date)
    else:
        merged, target = B.build_merged_daily(args.date)
    sec = time.perf_counter() - t0
    peak = peak_ws_bytes()
    info = collect(merged, os.path.join(args.out, "%s.parquet" % args.mode))
    info.update({"mode": args.mode, "target": str(target),
                 "peak_gb": round(peak / float(2 ** 30), 3), "peak_bytes": peak,
                 "seconds": round(sec, 1)})
    print("BENCH_RESULT " + json.dumps(info, ensure_ascii=False))


if __name__ == "__main__":
    main()
