# coding: utf-8
"""Tushare moneyflow 每日增量刷新 -> D:/astock/moneyflow/moneyflow.parquet（P16 F2 主数据源）。

对齐规则（关键）：
  - Tushare moneyflow 原生 amount 字段单位即「万元」（实测核对：600519.SH 2026-09-02 RAW buy_lg_amount=81094.1、net_mf_amount=-1879.33，均为万元），
    本仓库 parquet 同样以「万元」存储（与 g2 训练口径一致），故 amount 列直接映射、无需换算。
  - 字段名与 Tushare 原生完全一致（buy_lg_amount / buy_elg_amount / net_mf_amount 等），直接映射。
  - index 固定为 ['ts_code', 'trade_date'] 多级索引（与现有 parquet 一致）。

增量策略：
  - 读现有 parquet 最新 trade_date，从次日刷到 T-1（freshness 目标 T+1）。
  - 按 trade_date 拉全市场（分页 limit=5000），合并去重（keep=last），备份旧档后原子写回。

依赖：tushare/pandas/pyarrow（缺失自动 pip 安装到当前 python，T-20260903-003）。
用法：python refresh_tushare_moneyflow.py [--days N] [--dry-run]
"""
import argparse
import json
import os
import sys
import shutil
import subprocess
import time
import importlib

try:
    import pandas as pd
except ImportError:  # pandas 缺失自动安装到当前 python（T-20260903-003）
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pandas"], check=True)
    import pandas as pd

KEY_FILE = "D:/QuantLab/config/data_source_keys.json"
PARQUET = "D:/astock/moneyflow/moneyflow.parquet"
AMOUNT_COLS = ["buy_sm_amount", "sell_sm_amount", "buy_md_amount", "sell_md_amount",
               "buy_lg_amount", "sell_lg_amount", "buy_elg_amount", "sell_elg_amount",
               "net_mf_amount"]
IDX = ["ts_code", "trade_date"]

# 备份轮转（2026-12-02）：每个数据集只留最近 N 份时间戳备份，与
# scripts/migrate_astock_full_v2.py / refresh_daily_tushare.py 同口径。
BAK_KEEP = 3


def _rotate_baks(d_path, new_bak, keep=BAK_KEEP):
    """删同数据集的旧时间戳备份，只留最近 keep 份（含本次新建的）。

    只删 `<file>.bak_<时间戳>` 这种本脚本自己生成的命名；命名锚点
    （如 `moneyflow.parquet.bad_div_20260903`）一律不碰。失败只告警。
    """
    import re
    d = os.path.dirname(d_path)
    base = os.path.basename(d_path)
    pat = re.compile("^" + re.escape(base) + r"\.bak_\d{8}_\d{6}$")
    try:
        olds = [n for n in os.listdir(d) if pat.match(n) and n != os.path.basename(new_bak)]
        olds.sort()
        for n in olds[:max(0, len(olds) - max(0, keep - 1))]:
            os.remove(os.path.join(d, n))
            print("[MF] 备份轮转: 删除 %s（保留最近 %d 份）" % (n, keep))
    except Exception as e:
        print("[MF] WARN 备份轮转失败（不影响写盘）: %r" % (e,))


def ensure_deps():
    """tushare/pyarrow 缺失则自动 pip 安装到当前 python（pandas 已在顶部守卫导入；T-20260903-003）。"""
    for pkg in ("tushare", "pyarrow"):
        try:
            importlib.import_module(pkg)
        except ImportError:
            print("  缺少 %s，自动 pip 安装..." % pkg)
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", pkg], check=True)
            importlib.import_module(pkg)
    import tushare
    return tushare


def load_token():
    with open(KEY_FILE, encoding="utf-8") as f:
        cfg = json.load(f)
    s = cfg.get("sources", {}).get("tushare", {})
    tk = s.get("token")
    if not tk or tk == "待填":
        raise SystemExit("tushare.token 未配置：请在 config/data_source_keys.json 的 sources.tushare.token 填入后重试")
    return tk


def fetch_day(pro, date_str, limit=5000):
    frames = []
    offset = 0
    while True:
        df = pro.moneyflow(trade_date=date_str, limit=limit, offset=offset)
        if df is None or df.empty:
            break
        frames.append(df)
        if len(df) < limit:
            break
        offset += limit
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def trade_cal(pro, start, end):
    try:
        cal = pro.trade_cal(exchange="SSE", start_date=start, end_date=end,
                            is_open="1", fields="cal_date")
        return cal["cal_date"].tolist()
    except Exception:
        # fallback：工作日近似交易日（非交易日 Tushare 返空，自动跳过）
        bds = pd.bdate_range(start, end).strftime("%Y%m%d").tolist()
        return bds


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=15, help="回溯补刷最近 N 个交易日（默认 15）")
    ap.add_argument("--dry-run", action="store_true", help="只打印待刷日期，不写盘")
    args = ap.parse_args()

    ts = ensure_deps()
    token = load_token()
    pro = ts.pro_api(token)

    if os.path.exists(PARQUET):
        exist = pd.read_parquet(PARQUET, columns=["net_mf_amount"])
        latest = pd.Timestamp(exist.index.get_level_values("trade_date").max())
    else:
        latest = pd.Timestamp("2007-01-01")
    start = (latest + pd.Timedelta(days=1)).strftime("%Y%m%d")
    # 2026-09-14 修复：原 end=now-1 天把"今天"排除在区间外，19:30 刷新永远拉不到当日 moneyflow
    #（连续多日 moneyflow 停在 T-1 → 候选/快照失真）。改为当天；当日数据未出则由 L120 空帧容错跳过，次日再补。
    end = pd.Timestamp.now().normalize().strftime("%Y%m%d")
    if start > end:
        print("已是最新（latest=%s），无需刷新" % latest.date())
        return
    dates = trade_cal(pro, start, end)
    dates = dates[-args.days:]
    if not dates:
        print("区间内无交易日，无需刷新")
        return
    print("待刷 %d 个交易日：%s ... %s" % (len(dates), dates[0], dates[-1]))
    if args.dry_run:
        return

    new_frames = []
    for d in dates:
        df = fetch_day(pro, d)
        if df.empty:
            print("  %s 空，跳过" % d)
            continue
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        # 单位已是万元（Tushare moneyflow 原生 amount=万元，与 parquet/训练口径一致），无需换算
        df = df.set_index(IDX)
        new_frames.append(df)
        print("  %s 拉取 %d 行" % (d, len(df)))
    if not new_frames:
        print("无新数据写入")
        return
    new = pd.concat(new_frames)

    if os.path.exists(PARQUET):
        old = pd.read_parquet(PARQUET)
        merged = pd.concat([old, new])
        merged = merged[~merged.index.duplicated(keep="last")]
    else:
        merged = new
    merged = merged.sort_index()

    # 备份改为带时间戳命名 + 轮转（2026-12-02）：此前固定用 `PARQUET + ".bak"`
    # 无日期后缀，每次覆盖同一份，既无法追溯、也不随时间累积。改为
    # `<file>.bak_YYYYmmdd_HHMMSS` 后按 BAK_KEEP 只留最近 N 份，
    # 与 scripts/migrate_astock_full_v2.py / refresh_daily_tushare.py 同口径。
    if os.path.exists(PARQUET):
        bak = PARQUET + ".bak_" + time.strftime("%Y%m%d_%H%M%S")
        shutil.copy2(PARQUET, bak)
        _rotate_baks(PARQUET, bak, keep=BAK_KEEP)
    merged.to_parquet(PARQUET)
    new_latest = merged.index.get_level_values("trade_date").max().date()
    print("写入 %s（%d 行，最新 %s）" % (PARQUET, len(merged), new_latest))


if __name__ == "__main__":
    main()
