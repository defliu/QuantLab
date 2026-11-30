# coding: utf-8
"""增量行情拉取：miniQMT xtdata → 临时增量库（不碰主数据）。

设计原则：
  - 主数据 D:/astock（周更权威快照）只读，绝不修改
  - 每日临时拉取的行情单独存入 data_live/incremental_daily.parquet
  - 可重复拉取（重建临时库），可丢弃，不污染主库

用法：
  python xtdata_update.py --start 2026-08-15 --end 2026-08-20    # 全市场增量
  python xtdata_update.py --start 2026-08-15 --limit 100         # 调试(前100只)
  python xtdata_update.py                                        # 自动: 主库最后日+1 到 今天
"""
import argparse
import json
import os
import sys
import time

import numpy as np
import pandas as pd

import data_config as DC
import qmt_config as C

sys.path.append(C.XTPACK)

HERE = DC.PROJECT_DIR
LIVE_DIR = DC.LIVE_DIR
MAIN_DAILY = DC.MAIN_DAILY
OUT_INCR = os.path.join(LIVE_DIR, "incremental_daily.parquet")
OUT_META = os.path.join(LIVE_DIR, "update_meta.json")

FIELDS_KEEP = ["open", "high", "low", "close", "volume", "amount", "preClose", "suspendFlag"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=None, help="增量起始日期(YYYY-MM-DD)，默认主库最后交易日+1")
    ap.add_argument("--end", default=None, help="增量结束日期，默认今天")
    ap.add_argument("--limit", type=int, default=0, help="仅前N只股票(调试)")
    ap.add_argument("--dry-run", action="store_true", help="只校验 xtquant 导入与区间/股票数，不下载不写文件")
    args = ap.parse_args()
    os.makedirs(LIVE_DIR, exist_ok=True)

    # 2026-11-30（T-20261130-004）：xtquant 服务不可用时必须显式失败（rc=3），
    # 不能把 ImportError/连接异常混成「非交易日」静默跳过。qmt_config.XTPACK 指向
    # QMT 客户端自带 xtquant（非侵入接入，不改交易版安装）。
    if not os.path.isdir(C.XTPACK):
        print("[XTDATA][IMPORT-FAIL] XTPACK 不存在: %s" % C.XTPACK)
        return 3
    try:
        from xtquant import xtdata
    except Exception as e:
        print("[XTDATA][IMPORT-FAIL] 无法导入 xtquant（XTPACK=%s）: %r" % (C.XTPACK, e))
        return 3

    # 主库最后日期
    main_df = DC.read_main_daily(columns=[])
    last_date = main_df.index.get_level_values("trade_date").max()
    start = args.start or (last_date + pd.Timedelta(days=1)).strftime("%Y%m%d")
    end = args.end or time.strftime("%Y%m%d")
    start_s = start.replace("-", "")
    end_s = end.replace("-", "")
    print(f"[1/4] 主库最后交易日: {last_date.date()} | 增量区间: {start_s} ~ {end_s}")

    # 股票列表（主库全市场代码，保证与主库口径一致）
    codes = list(dict.fromkeys(main_df.index.get_level_values("ts_code").astype(str).tolist()))
    if args.limit:
        codes = codes[: args.limit]
    if args.dry_run:
        print("[DRY-RUN] xtquant 导入 OK（XTPACK=%s）| 区间 %s ~ %s | 股票数 %d | 未下载、未写文件"
              % (C.XTPACK, start_s, end_s, len(codes)))
        return 0

    # T-20261130-004：连接预检——行情服务不可用时 download_history_data 会逐票阻塞
    # （5863 只可拖数十分钟），必须先探活再进入下载循环。
    print("[2/4] 行情服务连接预检 ...")
    try:
        xtdata.get_market_data_ex([], codes[:1], period="1d", count=1, dividend_type="none")
    except Exception as e:
        print("[XTDATA][SERVICE-UNAVAILABLE] 行情服务连接预检失败（QMT 极简版/投研版未启动，"
              "或 2.1.33 客户端已不再提供 XtMiniQmt）：%r" % (e,))
        return 3
    print(f"[2b/4] 股票数: {len(codes)}，先 download_history_data 下载区间 ...")

    # 关键：xtdata 本地缓存可能落后，必须先按区间下载，再 get_market_data_ex 才能读到
    n_dl = 0
    for i, code in enumerate(codes):
        try:
            xtdata.download_history_data(code, period="1d", start_time=start_s, end_time=end_s)
            n_dl += 1
            if i % 500 == 0:
                print(f"    已下载 {i}/{len(codes)} ...")
        except Exception:
            pass
    print(f"    下载完成 {n_dl}/{len(codes)}")

    print("[3/4] xtdata 读取增量日线 ...")
    try:
        data = xtdata.get_market_data_ex(
            [], codes, period="1d",
            start_time=start_s, end_time=end_s,
            dividend_type="none",
        )
    except Exception as e:
        print("[XTDATA][SERVICE-UNAVAILABLE] 无法连接行情服务（QMT 极简版/投研版未启动，"
              "或 2.1.33 客户端已不再提供 XtMiniQmt）：%r" % (e,))
        return 3
    frames = []
    for code, df in data.items():
        if df is None or len(df) == 0:
            continue
        # df: index=日期, columns=字段
        sub = df.copy()
        sub["ts_code"] = code
        sub = sub.reset_index().rename(columns={"index": "trade_date"})
        # 只保留需要的字段（xtdata 有的）
        keep = ["trade_date", "ts_code"] + [c for c in FIELDS_KEEP if c in sub.columns]
        frames.append(sub[keep])
    if not frames:
        print("    !! 无增量数据")
        return
    incr = pd.concat(frames, ignore_index=True)
    # xtdata 返回的日期索引是 YYYYMMDD 整数，需显式转 datetime
    incr["trade_date"] = pd.to_datetime(incr["trade_date"].astype(str), format="%Y%m%d", errors="coerce")
    incr = incr.dropna(subset=["trade_date"])
    for c in incr.columns:
        if c not in ("trade_date", "ts_code"):
            incr[c] = pd.to_numeric(incr[c], errors="coerce")
    print(f"    增量行数: {len(incr):,} | 日期: {incr['trade_date'].min().date()} ~ {incr['trade_date'].max().date()} | 股票: {incr['ts_code'].nunique()}")
    real_start = incr["trade_date"].min().strftime("%Y%m%d")
    real_end = incr["trade_date"].max().strftime("%Y%m%d")

    print("[4/4] 写入临时增量库 ...")
    incr.to_parquet(OUT_INCR, index=False)
    meta = {
        "last_main_date": str(last_date.date()),
        "incremental_range": [real_start, real_end],
        "source": "miniQMT xtdata",
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n_rows": len(incr),
        "n_stocks": int(incr["ts_code"].nunique()),
        "fields": [c for c in FIELDS_KEEP if c in incr.columns],
    }
    with open(OUT_META, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print("    临时库:", OUT_INCR)
    print("    元信息:", OUT_META)
    print("    主数据 D:/astock 未做任何修改 ✅")


if __name__ == "__main__":
    sys.exit(main())
