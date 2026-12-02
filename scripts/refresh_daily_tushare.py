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
    suspend_d    → 停牌首日补行（vol=0、close=pre_close）、复牌日 suspend_type='R'
    （is_st/listed_days 由 stock_basic 现算）

停复牌口径（2026-11-24 起，与离线包/回测一致）：pro.daily 不返回停牌日，离线包则给
停牌首日保留一行（open/high/low=0、close=pre_close=前收、vol/amount=0、daily_basic 估值列空、
涨跌停与 adj_factor 照常、suspend_type='S'），连续停牌后续日不落行，复牌日保留正常行并置
suspend_type='R'。回测按 suspend_timing/vol=0 判停牌（scan_rotate_cost.py），在线补的交易日
若缺这些行，回测口径就与实盘不一致。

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
import gc
import io
import json
import os
import shutil
import sys
import time

import numpy as np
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


def _empty_value(dtype):
    """按目标 dtype 返回「空值」，避免 None 把整列打成 object（2026-12-01 P0）。"""
    if pd.api.types.is_bool_dtype(dtype):
        return False
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return pd.NaT
    if pd.api.types.is_object_dtype(dtype):
        return np.nan
    if pd.api.types.is_string_dtype(dtype):
        return ""
    return np.nan


def _coerce_column(col, target):
    """把一列转成 target dtype；顺序上先判 bool / datetime / object / string 再判数值。"""
    if col.dtype == target:
        return col
    if pd.api.types.is_bool_dtype(target):
        return col.fillna(False).astype(bool)
    if pd.api.types.is_datetime64_any_dtype(target):
        return pd.to_datetime(col, errors="coerce").astype(target)
    if pd.api.types.is_object_dtype(target):
        return col.astype(object)
    if pd.api.types.is_string_dtype(target):
        return col.fillna("").astype(target)
    return col.astype(target)


def _align_new_to_old_dtypes(old, new):
    """把 new 的列 dtype 对齐到 old，缺列按 old dtype 补空值（2026-12-01 P0）。

    背景：`pd.concat([old, new])` 遇到同名列一边 float64 一边 object 时，会把 old 的整列
    升格成 object。主库 1494 万行 × 33 列，15 个被升格的列 × 1494 万 × 8 字节指针
    ≈ 1.67 GiB，正是 11-25 / 11-27 / 12-01 三次 ArrayMemoryError 的那一笔临时分配。
    这里在 concat 前一次性对齐，new 只有当日几千行，转换代价可忽略。
    """
    out = new.copy()
    fixed = []
    for c in old.columns:
        target = old[c].dtype
        if c not in out.columns:
            out[c] = _empty_value(target)
            try:
                out[c] = _coerce_column(out[c], target)
                fixed.append(str(c))
            except (ValueError, TypeError) as e:
                log("WARN 列 %s 无法补齐 dtype（old=%s）：%r" % (c, target, e))
            continue
        if out[c].dtype == target:
            continue
        try:
            out[c] = _coerce_column(out[c], target)
            fixed.append(str(c))
        except (ValueError, TypeError) as e:
            log("WARN 列 %s 无法对齐 dtype（old=%s），保持原样：%r" % (c, target, e))
    extra = [str(c) for c in out.columns if c not in set(old.columns)]
    if extra:
        log("丢弃 old 中不存在的列：%s" % ",".join(extra))
    out = out.loc[:, list(old.columns)]
    log("dtype 对齐：%d 列被转换（new 行数=%d）%s"
        % (len(fixed), len(out), ("[" + ",".join(fixed) + "]") if len(fixed) <= 6 else ""))
    return out


def _assert_dtypes_match(old, new, stage="concat 前"):
    """concat 前硬校验：任何一列 dtype 与 old 不一致就 exit 3，绝不静默升格。"""
    bad = []
    for c in old.columns:
        if c not in new.columns:
            bad.append((c, str(old[c].dtype), "<缺列>"))
        elif new[c].dtype != old[c].dtype:
            bad.append((c, str(old[c].dtype), str(new[c].dtype)))
    if bad:
        for c, o, n in bad:
            log("FAIL dtype 不一致（%s）列 %s: old=%s new=%s" % (stage, c, o, n))
        log("FAIL %s dtype 校验不通过（%d 列），拒绝 concat 静默升格，exit 3" % (stage, len(bad)))
        raise SystemExit(3)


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


def _suspend_caliber_rows(pro, day, lim, adj, prev_close, dtypes=None):
    """停牌口径对齐离线包/回测（2026-11-24 立）。

    离线包规则（2026-11-19/20 黄金样本实测）：
      * 停牌首日保留一行：open/high/low=0、close=pre_close=前收、change/pct_chg/vol/amount=0、
        daily_basic 估值列空、涨跌停与 adj_factor 照常、suspend_timing=''、suspend_type='S'；
      * 连续停牌的后续日不落行；
      * 复牌日（R）保留正常交易行并置 suspend_type='R'。
    Tushare pro.daily 不返回停牌日。若不补，在线补的交易日会缺停牌行、停复牌标记全空，
    与回测口径不一致（scan_rotate_cost.py 按 suspend_timing/vol=0 判定停牌）。
    prev_close 只含「前一日有成交（vol>0）」的股票 → 只有停牌首日会补行。

    2026-12-01 P0：行初值按 `old.dtypes` 生成（缺省 np.nan），不再 `dict((k, None) ...)`。
    旧写法让所有未显式赋值的列变 None/object，concat 时把 old 的 float64 整列升格成
    object（1.67 GiB 临时分配，11-25/11-27/12-01 三次 ArrayMemoryError 的直接原因）。

    返回 (suspended_rows_df or None, resumption_codes_set)。
    """
    try:
        sd = pro.suspend_d(trade_date=day)
    except Exception as e:
        log("WARN suspend_d 取不到（%s），本轮不补停牌/复牌标记" % (str(e)[:80],))
        return None, set()
    if sd is None or len(sd) == 0:
        return None, set()
    sd = sd.drop_duplicates("ts_code")
    r_codes = set(sd.loc[sd["suspend_type"] == "R", "ts_code"])
    start_codes = [c for c in sd.loc[sd["suspend_type"] == "S", "ts_code"].tolist()
                   if prev_close and prev_close.get(c, 0) > 0]
    if not start_codes:
        return None, r_codes
    lim_i = lim.set_index("ts_code") if lim is not None and len(lim) else None
    adj_i = adj.set_index("ts_code") if adj is not None and len(adj) else None
    td_ts = pd.to_datetime(str(day), format="%Y%m%d")
    rows = []
    for c in start_codes:
        px = float(prev_close[c])
        row = dict((k, _empty_value(dtypes[k]) if dtypes is not None and k in dtypes else np.nan)
                   for k in COLS)
        row.update({
            "ts_code": c, "trade_date": td_ts,
            "open": 0.0, "high": 0.0, "low": 0.0,
            "close": px, "pre_close": px, "change": 0.0, "pct_chg": 0.0,
            "vol": 0.0, "amount": 0.0,
            "suspend_timing": "", "suspend_type": "S",
        })
        if lim_i is not None and c in lim_i.index:
            row["up_limit"] = float(lim_i.at[c, "up_limit"])
            row["down_limit"] = float(lim_i.at[c, "down_limit"])
        if adj_i is not None and c in adj_i.index:
            row["adj_factor"] = float(adj_i.at[c, "adj_factor"])
        rows.append(row)
    log("停牌首日补行 %d 只：%s" % (len(rows), ",".join(sorted(start_codes)[:10])))
    out = pd.DataFrame(rows, columns=COLS)
    if dtypes is not None:
        for c in COLS:
            if c not in dtypes:
                continue
            try:
                out[c] = _coerce_column(out[c], dtypes[c])
            except (ValueError, TypeError) as e:
                log("WARN 停牌补行列 %s 无法对齐 dtype（old=%s）：%r" % (c, dtypes[c], e))
    return out, r_codes


def _name_asof_override(pro, day, current):
    """回补历史日时纠正 is_st：stock_basic 只给「现名」，名称变更会让当日口径失真。

    实测 002122.SZ 于 2026-11-23 撤销 ST（namechange：ST汇洲 20251031-20261122），
    但 11-20 当日仍应是 ST；用现名算会得到 is_st=0，与离线包/回测不一致。
    另实测 stock_basic 在改名生效当日仍给旧名（2026-11-24 三只生效新名，17:40 未切换），
    所以「当日已生效」的变更也必须以 namechange 为准。
    做法：查 namechange 的公告窗口（实测 start_date/end_date 过滤公告日而非生效日，留 30 天
    缓冲）——
      A. 窗口内 start_date <= day 的，取该股最新一条名称直接覆盖（修 stock_basic 滞后）；
      B. 只有 start_date > day 的，逐股查历史取「start_date <= day 的最后一条」（现名已切换、
         当日尚未切换的场景）。
    返回 {ts_code: 当日名称}（仅当与现名不同）。"""
    base = pd.to_datetime(str(day), format="%Y%m%d")
    lo = (base - pd.Timedelta(days=29)).strftime("%Y%m%d")
    try:
        ch = pro.namechange(start_date=lo, end_date=time.strftime("%Y%m%d"),
                            fields="ts_code,name,start_date")
    except Exception as e:
        log("WARN namechange 取不到（%s），is_st 按现名口径" % (str(e)[:80],))
        return {}
    if ch is None or len(ch) == 0:
        return {}
    ch = ch.assign(_sd=pd.to_datetime(ch["start_date"], errors="coerce")).dropna(subset=["_sd"])
    if len(ch) == 0:
        return {}
    out = {}
    # A. 当日已生效的窗口内变更：直接采用窗口内最新名称
    cur = ch[ch["_sd"] <= base].sort_values("_sd").groupby("ts_code").tail(1)
    for _, r in cur.iterrows():
        code, nm = r["ts_code"], r["name"]
        if nm and nm != current.get(code):
            out[code] = nm
            log("is_st 口径纠正 %s：现名→当日名「%s」" % (code, nm))
    # B. 生效日在 day 之后的：查历史名（现名已变、当日还没变）
    for code in sorted(set(ch["ts_code"]) - set(cur["ts_code"])):
        try:
            h = pro.namechange(ts_code=code, fields="ts_code,name,start_date")
        except Exception:
            continue
        if h is None or len(h) == 0:
            continue
        h = h.assign(_sd=pd.to_datetime(h["start_date"], errors="coerce")).dropna(subset=["_sd"])
        h = h[h["_sd"] <= base].sort_values("_sd")
        if len(h):
            nm = h.iloc[-1]["name"]
            if nm and nm != current.get(code):
                out[code] = nm
                log("is_st 口径纠正 %s：现名→当日名「%s」" % (code, nm))
    return out


def _fetch_day(pro, day, prev_close=None, dtypes=None):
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
    # 2026-11-24：停牌首日补行 + 复牌日打 R 标记，对齐离线包/回测口径
    susp_df, r_codes = _suspend_caliber_rows(pro, day, lim, adj, prev_close, dtypes=dtypes)
    if susp_df is not None and len(susp_df):
        df = pd.concat([df, susp_df], ignore_index=True)
    if r_codes:
        df.loc[df["ts_code"].isin(r_codes), "suspend_type"] = "R"
    # is_st / listed_days 必须填：面板构建会按这两列过滤/计算，留 None 会让新行整批被丢掉
    # （2026-10-30 实测：补数后面板仍停在 10-16，就是这两列全空导致新行被筛掉）
    try:
        basic = pro.stock_basic(exchange="", list_status="L",
                                fields="ts_code,name,list_date")
        b = basic.set_index("ts_code")
        names = b["name"].to_dict()
        # 2026-11-24：回补历史日时用「当日名称」纠正 is_st（现名可能已撤销/新增 ST）
        names.update(_name_asof_override(pro, day, names))
        ldates = pd.to_datetime(b["list_date"], format="%Y%m%d", errors="coerce").to_dict()
        df["is_st"] = df["ts_code"].map(lambda c: 1.0 if "ST" in str(names.get(c, "")) else 0.0)
        df["listed_days"] = df.apply(
            lambda r: float((r["trade_date"] - ldates[r["ts_code"]]).days)
            if ldates.get(r["ts_code"]) is not None and not pd.isna(ldates.get(r["ts_code"])) else None,
            axis=1)
    except Exception as e:
        log("WARN stock_basic 取不到，is_st/listed_days 留空: %s" % (str(e)[:80],))
        df["is_st"] = np.nan
        df["listed_days"] = np.nan
    for c in COLS:
        if c not in df.columns:
            df[c] = (_empty_value(dtypes[c]) if dtypes is not None and c in dtypes else np.nan)
    df = df.loc[:, COLS]
    if dtypes is not None:
        for c in COLS:
            if c not in dtypes:
                continue
            try:
                df[c] = _coerce_column(df[c], dtypes[c])
            except (ValueError, TypeError) as e:
                log("WARN 列 %s 无法对齐 dtype（old=%s），保持原样：%r" % (c, dtypes[c], e))
    return df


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

    # 2026-11-24：停牌首日补行需要「前一日有成交的收盘价」→ 循环前先读旧库
    old = pd.read_parquet(TARGET).reset_index()
    # 旧文件里带 pyarrow 的 __fragment_index/__batch_index 等保留列，写回时会与 parquet 内部
    # 字段冲突（"reserved"），必须先剔除
    old = old.loc[:, [c for c in old.columns if not str(c).startswith("__")]]
    old["trade_date"] = pd.to_datetime(old["trade_date"])
    before = len(old)
    old_dtypes = old.dtypes.to_dict()

    frames = []
    got_days = []
    for d in days:
        if frames:
            pv = frames[-1]
        else:
            prior = old.loc[old["trade_date"] < pd.Timestamp(d), ["ts_code", "trade_date", "close", "vol"]]
            if len(prior):
                pv = prior[prior["trade_date"] == prior["trade_date"].max()]
            else:
                pv = None
        prev_close = {}
        if pv is not None and len(pv):
            pv = pv[pv["vol"].fillna(0) > 0]
            prev_close = dict(zip(pv["ts_code"], pv["close"].astype(float)))
        del pv
        try:
            df = _fetch_day(pro, d, prev_close, dtypes=old_dtypes)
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
    del frames
    gc.collect()
    new = new.loc[:, [c for c in new.columns if not str(c).startswith("__")]]
    new["trade_date"] = pd.to_datetime(new["trade_date"])
    new = new.drop_duplicates(subset=["trade_date", "ts_code"], keep="last")
    # 2026-12-01 P0：concat 前把 new 的 dtype 对齐 old，并硬校验，禁止 object 升格。
    new = _align_new_to_old_dtypes(old, new)
    _assert_dtypes_match(old, new)
    # 2026-11-27 T-20261127-003：全量 sort_values 内存峰值修复。
    # 旧实现无条件对 ~1493 万行做 sort + drop_duplicates，17:40 定时任务连续两次
    # ArrayMemoryError（1.67GiB object 数组）崩溃、主库停在 11-26。
    # 常规增量下新增日全部晚于本地最新日、old 已按 key 有序，new 排序后直接
    # concat 即全局有序，无需全量 sort/dedup；历史回补（--start 指定旧日）
    # 仍走原路径，低频且不影响日常链路。
    local_max_ts = pd.Timestamp(old["trade_date"].max())
    incremental_only = (len(new) > 0
                        and new["trade_date"].min() > local_max_ts
                        and bool(old["trade_date"].is_monotonic_increasing))
    if incremental_only:
        new = new.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
        _assert_dtypes_match(old, new, stage="concat 前（增量路径）")
        merged = pd.concat([old, new], ignore_index=True)
        del old, new
        log("增量追加：新增日全部晚于本地最新日，跳过全量 sort/dedup")
    else:
        merged = pd.concat([old, new], ignore_index=True)
        del old, new
        gc.collect()
        merged = merged.drop_duplicates(subset=["trade_date", "ts_code"], keep="last")
        merged = merged.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
        log("历史回补：全量 sort/dedup（低频路径，内存占用较高）")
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
    except SystemExit as _se:
        # 2026-12-01 P0：dtype 硬校验用 exit 3 表达「拒绝静默升格」，不能被下面的
        # BaseException 兜底改写成 1，否则计划任务只能看到笼统失败、定位不到原因。
        _rc = _se.code if isinstance(_se.code, int) else (0 if _se.code is None else 1)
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
