# coding=utf-8
"""2026Q3 财务四表 Tushare 补数（W51, T-20261206-005）。

子命令：
  inventory  只读盘点：各表「2026H1 有、2026Q3 无」的票清单 -> data/cache/q3_gap_codes_20261206.json
  trial      小批试拉：缺口清单前 20 只，四表逐票拉 period=20260930，只打印不落盘
  pull       全量拉缺口票 -> data/cache/q3_raw/<table>.parquet（断点续传 + 限流退避）
  compare    原始结果与本地生产表键级比对，只打印不写生产表

设计约束（W51 任务书）：
- 绝不写 D:/astock/finance/*.parquet（merge 单独子命令，需人工确认后才加）
- 不动 D:/astock/daily/stock_daily.parquet、D:/astock/board/ths_daily.parquet
- 不改 config/data_source_keys.json
- 多版本修订必须按 update_flag / ann_date 取最新，禁止直接 concat
"""
import argparse
import json
import os
import sys
import time
import traceback

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIN = r"D:/astock/finance"
BASIC = r"D:/astock/basic/stock_basic.parquet"
CACHE = os.path.join(REPO, "data", "cache")
RAW = os.path.join(CACHE, "q3_raw")
GAP_JSON = os.path.join(CACHE, "q3_gap_codes_20261206.json")
PROGRESS = os.path.join(CACHE, "q3_backfill_progress_20261206.json")
KEYS = os.path.join(REPO, "config", "data_source_keys.json")
# 该文件被 .gitignore 排除，worktree 里没有；回落到主树只读使用（绝不写）。
KEYS_FALLBACK = r"D:\QuantLab\config\data_source_keys.json"

PERIOD = "20260930"
H1 = "20260630"

# 表名 -> tushare 接口名
APIS = {
    "income": "income",
    "balancesheet": "balancesheet",
    "cashflow": "cashflow",
    "fina_indicator": "fina_indicator",
}
TABLES = ("income", "balancesheet", "cashflow", "fina_indicator")


def norm_end_date(s):
    """end_date 三格式归一：'20260930' / '2026-09-30' / '2026-09-30 00:00:00' -> '20260930'。"""
    return s.astype(str).str[:10].str.replace("-", "", regex=False)


def load_local(table):
    p = os.path.join(FIN, table + ".parquet")
    return pq.read_table(p).to_pandas(ignore_metadata=True)


def load_universe():
    sb = pq.read_table(BASIC, columns=["ts_code"]).to_pandas(ignore_metadata=True)
    return sorted(set(sb["ts_code"].astype(str)))


def cmd_inventory(_args):
    univ = load_universe()
    univ_set = set(univ)
    print("[UNIV] stock_basic codes = %d" % len(univ))
    gaps = {}
    summary = []
    for t in TABLES:
        df = load_local(t)
        n = norm_end_date(df["end_date"])
        h1 = set(df.loc[n == H1, "ts_code"].astype(str))
        q3 = set(df.loc[n == PERIOD, "ts_code"].astype(str))
        h1_u = h1 & univ_set
        q3_u = q3 & univ_set
        # 缺口清单用**全量** H1 集合（不限 UNIV）：退市/暂停上市票也可能已发 Q3 报告，
        # 排除它们会让缺口数偏小（实测少 ~478 只），与 W51 任务书的 3059/3074/5083/5082 对不上。
        gap = sorted(h1 - q3)
        gaps[t] = gap
        summary.append(
            {
                "table": t,
                "rows_total": int(len(df)),
                "codes_total": int(df["ts_code"].nunique()),
                "h1_codes_all": len(h1),
                "h1_codes_in_univ": len(h1_u),
                "q3_codes_all": len(q3),
                "q3_codes_in_univ": len(q3_u),
                "gap_codes": len(gap),
                "gap_codes_in_univ": len(set(gap) & univ_set),
                "q3_not_subset_of_h1": len(q3 - h1),
                "coverage_pct": round(100.0 * len(q3_u) / len(univ), 2),
            }
        )
    print(
        "\n%-16s %10s %10s %8s %8s %9s %9s"
        % ("table", "H1_all", "Q3_all", "gap", "gap_univ", "UNIV", "cover%")
    )
    for r in summary:
        print(
            "%-16s %10d %10d %8d %8d %9d %8.2f%%"
            % (
                r["table"],
                r["h1_codes_all"],
                r["q3_codes_all"],
                r["gap_codes"],
                r["gap_codes_in_univ"],
                len(univ),
                r["coverage_pct"],
            )
        )
    os.makedirs(CACHE, exist_ok=True)
    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "period": PERIOD,
        "h1_period": H1,
        "univ_source": BASIC,
        "univ_codes": len(univ),
        "summary": summary,
        "gap_codes": gaps,
    }
    with open(GAP_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print("\n[WROTE] %s (%d bytes)" % (GAP_JSON, os.path.getsize(GAP_JSON)))
    return 0


def get_pro():
    p = KEYS if os.path.exists(KEYS) else KEYS_FALLBACK
    if not os.path.exists(p):
        raise SystemExit("找不到 data_source_keys.json：%s / %s" % (KEYS, KEYS_FALLBACK))
    with open(p, encoding="utf-8") as f:
        cfg = json.load(f)
    token = cfg["sources"]["tushare"]["token"]
    import tushare as ts

    pro = ts.pro_api(token)
    return pro


def call_one(pro, api, code, retries=3):
    """单票拉取，返回 DataFrame（可能为空）。频次异常指数退避。"""
    delay = 1.0
    last = None
    for attempt in range(retries + 1):
        try:
            df = pro.query(api, ts_code=code, period=PERIOD)
            return df
        except Exception as e:  # noqa: BLE001
            last = e
            msg = str(e)
            freq = ("每分钟" in msg) or ("频次" in msg) or ("频率" in msg) or ("limit" in msg.lower())
            if attempt >= retries:
                raise
            if freq:
                print("    [THROTTLE] %s attempt=%d sleep=%.1fs" % (code, attempt + 1, delay))
                time.sleep(delay)
                delay *= 2
            else:
                time.sleep(0.5)
    raise last  # pragma: no cover


def dedup_latest(df):
    """多版本修订去重：同 (ts_code, end_date) 只留一行。

    优先级（W51 实测依据）：
      1. update_flag 大者优先 —— income / balancesheet / cashflow 有该列，
         实测同 ann_date 两行仅 update_flag 与个别字段（ebit / total_share）不同，
         update_flag=1 为修订后版本。
      2. fina_indicator **没有** update_flag，且多版本 ann_date 相同（实测 000001.SZ
         20260930 两行 ann_date 均为 20261024，差异在 roe_waa / bps / profit_dedt 等 10 列，
         其中一行 roe_waa 为 NaN）。此时取「非空字段更多」的一行（修订版通常补齐字段），
         并列则取 API 返回顺序的后者。
    禁止直接 concat：会重蹈 P4 的多版本重复坑。
    """
    if df is None or df.empty:
        return df
    d = df.copy().reset_index(drop=True)
    d["_uf"] = pd.to_numeric(d["update_flag"], errors="coerce").fillna(0) if "update_flag" in d.columns else 0
    d["_ann"] = d["ann_date"].astype(str)
    d["_nn"] = d.notna().sum(axis=1)
    d["_ord"] = range(len(d))
    d = d.sort_values(
        ["ts_code", "end_date", "_uf", "_nn", "_ann", "_ord"],
        ascending=[True, True, False, False, False, False],
    )
    d = d.drop_duplicates(subset=["ts_code", "end_date"], keep="first")
    return d.drop(columns=["_uf", "_ann", "_nn", "_ord"]).reset_index(drop=True)


def cmd_trial(args):
    with open(GAP_JSON, encoding="utf-8") as f:
        gaps = json.load(f)["gap_codes"]
    pro = get_pro()
    n = args.n
    t0 = time.time()
    calls = 0
    for t in TABLES:
        codes = gaps[t][:n]
        hits = 0
        rows = 0
        max_ann = ""
        empties = []
        for c in codes:
            df = call_one(pro, APIS[t], c)
            calls += 1
            if df is None or df.empty:
                empties.append(c)
            else:
                rows += len(df)
                if len(df) > 1:
                    print("    [MULTI] %s %s 返回 %d 行 ann=%s" % (t, c, len(df), df["ann_date"].tolist()))
                hits += 1
                a = str(df["ann_date"].max())
                max_ann = max(max_ann, a)
            time.sleep(0.06)
        pct = 100.0 * hits / len(codes) if codes else 0.0
        print(
            "[%s] 请求 %d 票 -> 命中 %d 票 / 返回 %d 行 / ann_date 最新 %s / 命中率 %.1f%%"
            % (t, len(codes), hits, rows, max_ann, pct)
        )
        if empties:
            print("    空返回：%s" % ",".join(empties))
    print("\n[TRIAL] 调用 %d 次，耗时 %.2fs（%.3fs/次）" % (calls, time.time() - t0, (time.time() - t0) / max(1, calls)))
    return 0


def load_progress():
    if os.path.exists(PROGRESS):
        with open(PROGRESS, encoding="utf-8") as f:
            return json.load(f)
    return {"started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "period": PERIOD, "tables": {}}


def save_progress(p):
    p["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = PROGRESS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PROGRESS)


def cmd_pull(args):
    """全量拉取：四表**轮转**调用。

    Tushare 限额是「每接口 200 次/分钟」（实测报错原文：
    `访问接口(income)频率超限(200次/分钟)`），不是全局限额。四表轮转时
    每表两次调用之间会自然隔开一个轮转周期，因此把**单表最小间隔**设为
    MIN_INTERVAL=0.36s（≈167 次/分，留 16% 余量），整体吞吐约 4/0.36 ≈ 11 次/秒。

    ---- 断点续传的正确口径（2026-12-06 修）----
    第一版把「已调用过」写进 `done` 就当完成，但原始 parquet 只在**全部跑完**
    才落盘。首轮跑到 income 第 534 票触发限流中断，`done` 已记入 1,000+ 票，
    parquet 一行没写；第二轮把这些票当已完成跳过，导致 2,900 票数据永久缺失
    （income 少 1,089 / balancesheet 少 611 / cashflow 少 600 / fina_indicator 少 600）。
    教训：进度必须区分「拿到数据」与「确认空返回」，两者都不能只看调用次数。

    现在的续传口径：
      verified = 原始 parquet 里已有的 ts_code ∪ `empty` 列表（确认空返回的票）
      todo     = 缺口清单里不在 verified 的票
    即使 `done` 记了也不算数 —— 只有数据或空返回记录才作数。

    并且每 CHECKPOINT_EVERY 票把累积结果落盘一次，中途崩溃也不丢已拿到的数据。
    """
    with open(GAP_JSON, encoding="utf-8") as f:
        gaps = json.load(f)["gap_codes"]
    os.makedirs(RAW, exist_ok=True)
    pro = get_pro()
    prog = load_progress()
    tables = args.tables.split(",") if args.tables else list(TABLES)
    t0 = time.time()

    MIN_INTERVAL = 0.36
    CHECKPOINT_EVERY = 100
    state = {}
    for t in tables:
        st = prog["tables"].setdefault(t, {"done": [], "empty": [], "rows": 0, "failed": {}})
        st.setdefault("empty", [])
        frames = []
        rawp = os.path.join(RAW, t + ".parquet")
        have = set()
        if os.path.exists(rawp):
            frames.append(pq.read_table(rawp).to_pandas(ignore_metadata=True))
            have = set(frames[0]["ts_code"].astype(str))
            print("[%s] 续传读回已有原始 %d 行 / %d 票" % (t, len(frames[0]), len(have)))
        verified = have | set(st["empty"])
        todo = [c for c in gaps[t] if c not in verified]
        n_stale = len(set(st["done"]) - verified)
        state[t] = {
            "st": st, "todo": todo, "i": 0, "frames": frames,
            "rawp": rawp, "last": 0.0, "n_new": 0, "n_empty": 0, "written": 0,
        }
        print("[%s] 缺口 %d 票 | 有数据 %d | 确认空 %d | 待拉 %d | 进度里标记完成但无数据（将重拉）%d"
              % (t, len(gaps[t]), len(have), len(st["empty"]), len(todo), n_stale))

    def flush(t):
        s = state[t]
        if not s["frames"]:
            return
        allraw = pd.concat(s["frames"], ignore_index=True).drop_duplicates()
        tmp = s["rawp"] + ".tmp"
        pq.write_table(pa.Table.from_pandas(allraw, preserve_index=False), tmp)
        os.replace(tmp, s["rawp"])
        s["written"] = len(allraw)

    total_todo = sum(len(s["todo"]) for s in state.values())
    done_n = 0
    while True:
        active = [t for t in tables if state[t]["i"] < len(state[t]["todo"])]
        if not active:
            break
        for t in active:
            s = state[t]
            c = s["todo"][s["i"]]
            now = time.time()
            gap = now - s["last"]
            if gap < MIN_INTERVAL:
                time.sleep(MIN_INTERVAL - gap)
            s["last"] = time.time()
            try:
                df = call_one(pro, APIS[t], c)
            except Exception as e:  # noqa: BLE001
                s["st"]["failed"][c] = "%s: %s" % (type(e).__name__, e)
                print("    [FAIL] %s %s %s" % (t, c, str(e)[:80]))
                s["i"] += 1
                done_n += 1
                continue
            if df is not None and not df.empty:
                s["frames"].append(df)
                s["st"]["rows"] += len(df)
                s["n_new"] += 1
                # 有数据才算 verified；不动 done 的语义，另记 data 列表
                s["st"].setdefault("data", [])
                s["st"]["data"].append(c)
            else:
                s["st"]["empty"].append(c)
                s["n_empty"] += 1
            s["i"] += 1
            done_n += 1
            if s["i"] % CHECKPOINT_EVERY == 0:
                flush(t)
                save_progress(prog)
                el = time.time() - t0
                rate = done_n / el if el > 0 else 0
                eta = (total_todo - done_n) / rate / 60 if rate > 0 else 0
                print("    [%s] %d/%d 有数据 %d 空返回 %d | 总进度 %d/%d %.1f/s ETA %.1fmin"
                      % (t, s["i"], len(s["todo"]), s["n_new"], s["n_empty"],
                         done_n, total_todo, rate, eta))
            if done_n % 50 == 0:
                save_progress(prog)
        save_progress(prog)

    for t in tables:
        s = state[t]
        flush(t)
        s["st"]["done"] = sorted(set(s["st"].get("data", [])) | set(s["st"]["empty"]))
        save_progress(prog)
        print("[%s] [WROTE] %s rows=%d | 有数据 %d 票 空返回 %d 票 failed=%d"
              % (t, s["rawp"], s["written"], s["n_new"], s["n_empty"], len(s["st"]["failed"])))
    print("\n[PULL] 总耗时 %.1fs (%.1f min)" % (time.time() - t0, (time.time() - t0) / 60))
    return 0


def cmd_compare(_args):
    with open(GAP_JSON, encoding="utf-8") as f:
        gaps = json.load(f)["gap_codes"]
    report = {}
    for t in TABLES:
        rawp = os.path.join(RAW, t + ".parquet")
        if not os.path.exists(rawp):
            print("[%s] 无原始结果，跳过" % t)
            continue
        raw = pq.read_table(rawp).to_pandas(ignore_metadata=True)
        raw = dedup_latest(raw)
        raw["_k"] = raw["ts_code"].astype(str) + "|" + norm_end_date(raw["end_date"])
        loc = load_local(t)
        loc["_k"] = loc["ts_code"].astype(str) + "|" + norm_end_date(loc["end_date"])
        newk = set(raw["_k"]) - set(loc["_k"])
        bothk = set(raw["_k"]) & set(loc["_k"])
        common_cols = [c for c in raw.columns if c in loc.columns and c != "_k"]
        print("\n" + "=" * 20 + " " + t)
        print("  原始去重后 %d 行 / 本地 %d 行 / 键交集 %d" % (len(raw), len(loc), len(bothk)))
        print("  新增键 %d / 已存在键 %d" % (len(newk), len(bothk)))
        # 同键字段差异
        upd = 0
        if bothk:
            a = raw[raw["_k"].isin(bothk)].set_index("_k")[common_cols]
            b = loc[loc["_k"].isin(bothk)].set_index("_k")[common_cols]
            b = b.loc[a.index]
            diff_mask = (a.astype(str) != b.astype(str)).any(axis=1)
            upd = int(diff_mask.sum())
        print("  更新键（同键字段不同）%d" % upd)
        # 本地内部完全重复（基线，非本次引入）
        dup_full = int(loc.duplicated(subset=["_k"], keep=False).sum())
        print("  本地同键多行（P4 多版本基线）%d" % dup_full)
        # 合并后分布
        merged_k = set(loc["_k"]) | set(raw["_k"])
        allend = pd.concat(
            [norm_end_date(loc["end_date"]).rename("e"), norm_end_date(raw["end_date"]).rename("e")],
            ignore_index=True,
        )
        dist = allend.value_counts().to_dict()
        print("  合并后预计行数 %d（本地 %d + 新增键 %d）" % (len(loc) + len(newk), len(loc), len(newk)))
        for k in ("20251231", "20260331", "20260630", "20260930"):
            print("    end_date %s -> %d 行" % (k, dist.get(k, 0)))
        report[t] = {
            "raw_rows": int(len(raw)),
            "local_rows": int(len(loc)),
            "new_keys": len(newk),
            "both_keys": len(bothk),
            "updated_keys": upd,
            "local_dup_keys": dup_full,
            "merged_rows_est": int(len(loc) + len(newk)),
        }
    out = os.path.join(CACHE, "q3_compare_20261206.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("\n[WROTE] %s" % out)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inventory").set_defaults(func=cmd_inventory)
    p = sub.add_parser("trial")
    p.add_argument("--n", type=int, default=20)
    p.set_defaults(func=cmd_trial)
    p = sub.add_parser("pull")
    p.add_argument("--tables", default="")
    p.set_defaults(func=cmd_pull)
    sub.add_parser("compare").set_defaults(func=cmd_compare)
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
