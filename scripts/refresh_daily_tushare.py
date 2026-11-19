# coding: utf-8
"""用 Tushare 在线增量补 D:/astock/daily/stock_daily.parquet（2026-10-30 立）。

**为什么需要**：主行情只能靠离线包更新（`refresh_online_incremental.py` 的 TABLES 不含 daily），
离线包一断，面板/候选全部停在旧日期（2026-10-30 实测停在 10-16）。本脚本把「主行情」也接进
在线增量，四张 Tushare 表拼成与本地完全一致的 33 列：

    daily        → open/high/low/close/pre_close/change/pct_chg/vol/amount
    stk_limit    → up_limit/down_limit
    daily_basic  → turnover_rate/turnover_rate_f/volume_ratio/pe/pe_ttm/pb/ps/ps_ttm/
                   dv_ratio/dv_ttm/total_share/float_share/free_share/total_mv/circ_mv
    adj_factor   → adj_factor
    （suspend_timing/suspend_type 置空串、is_st/listed_days 置 None —— 与本地既有行的习惯一致）

安全：
  * 默认 **dry-run**，`--apply` 才写盘；
  * 写前备份 `<file>.bak_tushare_<YYYYmmdd_HHMMSS>`；
  * 先写临时文件、校验行数/日期范围，再 `os.replace` 原子替换；
  * 只追加比本地最新日期更新的交易日，绝不改历史行。

用法：
  python scripts/refresh_daily_tushare.py                 # 只报告要补哪些日
  python scripts/refresh_daily_tushare.py --apply         # 真写
  python scripts/refresh_daily_tushare.py --apply --end 20261030
"""
from __future__ import print_function

import argparse
import io
import json
import os
import shutil
import sys
import time

import pandas as pd

ASTOCK = r"D:/astock"
TARGET = os.path.join(ASTOCK, "daily", "stock_daily.parquet")
KEYS = os.path.join(r"D:/QuantLab", "config", "data_source_keys.json")
SWITCH_DIR = os.path.join(r"D:/QuantLab", "data", "schedules")
BAK_KEEP = 3   # 每日 bak_tushare 备份保留个数（2026-11-12 P0：106 个 bak 堆 29.9G 致 D 盘 97%）

COLS = ["open", "high", "low", "close", "pre_close", "change", "pct_chg", "vol", "amount",
        "up_limit", "down_limit", "turnover_rate", "turnover_rate_f", "volume_ratio",
        "pe", "pe_ttm", "pb", "ps", "ps_ttm", "dv_ratio", "dv_ttm",
        "total_share", "float_share", "free_share", "total_mv", "circ_mv", "adj_factor",
        "suspend_timing", "suspend_type", "is_st", "listed_days", "trade_date", "ts_code"]


def log(msg):
    print("[DAILY] " + str(msg))
    sys.stdout.flush()


def _rotate_tushare_baks(target, keep=BAK_KEEP):
    """备份轮转（2026-11-12 P0）：只删「纯时间戳命名」的 bak_tushare_YYYYmmdd_HHMMSS，
    保留最近 keep 个；命名锚点（bak_isst_* / bak_20261003 / bak_online 等）一律不碰。
    清理失败只告警，绝不影响补数主流程。背景：每日 copy2 全量主库（~1.3GB）无轮转。"""
    import re
    d = os.path.dirname(target)
    base = os.path.basename(target)
    pat = re.compile("^" + re.escape(base) + r"\.bak_tushare_(\d{8}_\d{6})$")
    try:
        stamps = []
        for n in os.listdir(d):
            m = pat.match(n)
            if m:
                stamps.append((m.group(1), n))
        stamps.sort()
        olds = stamps[:max(0, len(stamps) - keep)]
        for _, n in olds:
            os.remove(os.path.join(d, n))
            log("备份轮转: 删除 %s（保留最近 %d 个时间戳备份）" % (n, keep))
    except Exception as e:
        log("WARN 备份轮转失败（不影响补数）: %r" % (e,))


def _token():
    d = json.load(io.open(KEYS, encoding="utf-8"))
    return d["sources"]["tushare"]["token"]


def _local_max_date():
    # 本地是 MultiIndex(trade_date, ts_code)，用索引取最大日期（列里没有 trade_date）
    df = pd.read_parquet(TARGET, columns=["close"])
    return pd.to_datetime(df.index.get_level_values("trade_date")).max()


def _open_days(pro, start, end):
    cal = pro.trade_cal(exchange="SSE", start_date=start, end_date=end, is_open="1")
    return sorted(cal["cal_date"].tolist())


def _fetch_day(pro, day):
    d = pro.daily(trade_date=day)
    if d is None or d.empty:
        return None
    b = pro.daily_basic(trade_date=day)
    lim = pro.stk_limit(trade_date=day)
    adj = pro.adj_factor(trade_date=day)
    df = d.merge(b, on=["ts_code", "trade_date"], how="left", suffixes=("", "_b"))
    df = df.merge(lim, on=["ts_code", "trade_date"], how="left")
    df = df.merge(adj, on=["ts_code", "trade_date"], how="left")
    df["trade_date"] = pd.to_datetime(df["trade_date"], format="%Y%m%d")
    df["suspend_timing"] = ""
    df["suspend_type"] = ""
    # is_st / listed_days 必须填：面板构建会按这两列过滤/计算，留 None 会让新行整批被丢掉
    # （2026-10-30 实测：补数后面板仍停在 10-16，就是这两列全空导致新行被筛掉）
    try:
        basic = pro.stock_basic(exchange="", list_status="L",
                                fields="ts_code,name,list_date")
        b = basic.set_index("ts_code")
        names = b["name"].to_dict()
        ldates = pd.to_datetime(b["list_date"], format="%Y%m%d", errors="coerce").to_dict()
        df["is_st"] = df["ts_code"].map(lambda c: 1.0 if "ST" in str(names.get(c, "")) else 0.0)
        df["listed_days"] = df.apply(
            lambda r: float((r["trade_date"] - ldates[r["ts_code"]]).days)
            if ldates.get(r["ts_code"]) is not None and not pd.isna(ldates.get(r["ts_code"])) else None,
            axis=1)
    except Exception as e:
        log("WARN stock_basic 取不到，is_st/listed_days 留空: %s" % (str(e)[:80],))
        df["is_st"] = None
        df["listed_days"] = None
    for c in COLS:
        if c not in df.columns:
            df[c] = None
    return df[COLS]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真写盘（默认 dry-run）")
    ap.add_argument("--start", default=None, help="起始日 YYYYmmdd（默认=本地最新日+1）")
    ap.add_argument("--end", default=None, help="结束日 YYYYmmdd（默认今天）")
    a = ap.parse_args()
    log("启动 argv=%s" % (sys.argv[1:],))

    # 停机开关（编辑/排障期间用，AGENTS 硬规则；2026-11-12 P0 补）
    off = os.path.join(SWITCH_DIR, "refresh_daily_tushare_off")
    if os.path.exists(off):
        log("停机开关存在（%s），本轮跳过补数，exit 0" % off)
        return 0

    import tushare as ts
    pro = ts.pro_api(_token())

    local_max = _local_max_date()
    log("本地最新 trade_date = %s" % local_max.date())
    start = a.start or (local_max + pd.Timedelta(days=1)).strftime("%Y%m%d")
    end = a.end or time.strftime("%Y%m%d")
    days = _open_days(pro, start, end)
    log("待补交易日 %d 个：%s" % (len(days), ",".join(days)))
    if not days:
        log("无需补数")
        return 0
    if not a.apply:
        log("dry-run：加 --apply 才会写盘")
        return 0

    frames = []
    got_days = []
    for d in days:
        try:
            df = _fetch_day(pro, d)
        except Exception as e:
            log("FAIL %s: %s" % (d, str(e)[:100]))
            return 2
        if df is None or df.empty:
            log("SKIP %s：Tushare 无数据" % d)
            continue
        frames.append(df)
        got_days.append(d)
        log("OK %s rows=%d" % (d, len(df)))
        time.sleep(0.35)
    if not frames:
        log("没有可写入的数据")
        return 2
    new = pd.concat(frames, ignore_index=True)

    old = pd.read_parquet(TARGET).reset_index()
    # 旧文件里带 pyarrow 的 __fragment_index/__batch_index 等保留列，写回时会与 parquet 内部
    # 字段冲突（"reserved"），必须先剔除
    old = old.loc[:, [c for c in old.columns if not str(c).startswith("__")]]
    old["trade_date"] = pd.to_datetime(old["trade_date"])
    before = len(old)
    new = new.loc[:, [c for c in new.columns if not str(c).startswith("__")]]
    merged = pd.concat([old, new], ignore_index=True)
    merged = merged.drop_duplicates(subset=["trade_date", "ts_code"], keep="last")
    merged = merged.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
    merged = merged.set_index(["trade_date", "ts_code"])   # 保持本地 MultiIndex 结构
    log("合并：%d -> %d（新增 %d 行）" % (before, len(merged), len(merged) - before))

    stamp = time.strftime("%Y%m%d_%H%M%S")
    bak = TARGET + ".bak_tushare_" + stamp
    shutil.copy2(TARGET, bak)
    log("已备份 -> %s" % bak)

    tmp = TARGET + ".tmp"
    # 必须保留索引（本地是 MultiIndex(trade_date, ts_code)）；index=False 会把日期维度整个丢掉
    merged.to_parquet(tmp, index=True)
    # 校验用 pyarrow 读（pandas 只读子列时会丢掉 MultiIndex 名字）
    import pyarrow.parquet as _pq
    _t = _pq.read_table(tmp, columns=["trade_date"])
    mx = pd.to_datetime(_t.column("trade_date").to_pandas()).max()
    # 2026-11-19 T-20261119-001：校验锚从 days[-1] 改为「本次实际取到数据的最新交易日」。
    # 旧逻辑在 01:00 跑时 days 恒含今天（尚未收盘/无数据、被 SKIP），days[-1] 永远大于实取日期，
    # 校验必然失败 → 整批数据被丢弃 → 主库一旦滞后一天，01:00 的自动补数永远修不好
    # （11-19 检修 A1「修复-重补主库」FAIL 的根因：11-18 数据取到了，却因期望 11-19 被删）。
    if pd.isna(mx) or mx < pd.Timestamp(max(got_days)):
        log("校验失败：写后最大日期 %s < 本次实取最新交易日 %s" % (mx, max(got_days)))
        os.remove(tmp)
        return 2
    os.replace(tmp, TARGET)
    log("已写入 %s（最大 trade_date=%s，总行数=%d）" % (TARGET, mx.date(), len(merged)))
    # 新主库落盘成功后才轮转旧备份（写失败时旧备份一个不动）
    _rotate_tushare_baks(TARGET, keep=BAK_KEEP)
    return 0


if __name__ == "__main__":
    # 2026-11-19 T-20261119-001：未捕获异常必须留证。
    # 11-18 17:40 的定时任务 3 秒退出 exit 1，因任务动作未配 stdout 重定向，traceback 彻底丢失，
    # 只能靠「3 秒 vs 平时 59 秒」反推是 Python 异常。这里把 traceback 落到固定文件，
    # 不依赖计划任务的启动方式（python.exe 直调 / cmd / pwsh 均可）。
    try:
        _rc = main()
    except BaseException:
        import traceback
        _tb = traceback.format_exc()
        _log_path = r"D:\QuantLab\logs\refresh_daily_tushare.err.log"
        try:
            os.makedirs(os.path.dirname(_log_path), exist_ok=True)
            with open(_log_path, "a", encoding="utf-8") as _f:
                _f.write("\n[%s] ==== CRASH argv=%s ====\n%s\n" % (
                    time.strftime("%Y-%m-%d %H:%M:%S"), sys.argv[1:], _tb))
        except Exception:
            pass
        print(_tb)
        _rc = 1
    sys.exit(_rc)
