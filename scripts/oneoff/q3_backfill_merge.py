# coding=utf-8
"""2026Q3 财务四表合并入库（W51, T-20261206-005）—— **需人工确认后才执行**。

用法：
  python scripts/oneoff/q3_backfill_merge.py --dry-run      # 只打印将做什么（默认）
  python scripts/oneoff/q3_backfill_merge.py --apply        # 真正写生产表

安全设计：
- 默认 --dry-run，不加 --apply 绝不写 D:/astock/finance/
- 写前必须 `*.parquet.bak_q3backfill_20261206` 备份，并校验备份行数 + sha256
- 用 os.replace 原子替换
- 只追加新键；同键已存在则**不覆盖**（生产表可能有 P4 多版本，覆盖会破坏既有口径）
- 合并后立刻校验行数、键唯一性、覆盖率，并提示跑测试

红线（W51 任务书）：
- 不动 D:/astock/daily/stock_daily.parquet
- 不动 D:/astock/board/ths_daily.parquet
- 不改 config/data_source_keys.json
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time

import pandas as pd
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIN = r"D:/astock/finance"
CACHE = os.path.join(REPO, "data", "cache")
RAW = os.path.join(CACHE, "q3_raw")
GAP_JSON = os.path.join(CACHE, "q3_gap_codes_20261206.json")
BASIC = r"D:/astock/basic/stock_basic.parquet"
PERIOD = "20260930"
STAMP = "q3backfill_20261206"

TABLES = ("income", "balancesheet", "cashflow", "fina_indicator")


def norm_end_date(s):
    return s.astype(str).str[:10].str.replace("-", "", regex=False)


def sha256(path, bufsize=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(bufsize)
            if not b:
                break
            h.update(b)
    return h.hexdigest().upper()


def dedup_latest(df):
    """与 q3_backfill_tushare.dedup_latest 完全同口径。"""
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


def align_columns(new, old_cols, table):
    """新数据列集与生产表列集对齐：缺列补 NA，多列丢弃（生产表 schema 是权威）。"""
    missing = [c for c in old_cols if c not in new.columns]
    extra = [c for c in new.columns if c not in old_cols]
    if missing:
        print("  [ALIGN] %s 缺 %d 列，补 NA：%s" % (table, len(missing), missing[:8]))
        for c in missing:
            new[c] = pd.NA
    if extra:
        print("  [ALIGN] %s 多 %d 列，丢弃：%s" % (table, len(extra), extra[:8]))
        new = new.drop(columns=extra)
    return new[old_cols]


def coerce_dtypes(new, old, table):
    """把新数据每列的类型强制对齐到生产表，避免 concat 后 schema 漂移。

    2026-12-06 加。实测两类必须处理的冲突：
      1) end_type：生产是 double（值 1.0/2.0/3.0/4.0），Tushare 逐票接口返
         large_string（值 '3'）→ 不转会让整列退化成 object，写回 parquet 后
         下游按数值比较的代码（end_type==1 判断年报）全部失效。
      2) 其余同名列在新数据里是 null 类型（整列全空，多为保险/银行专用字段，
         逐票接口不返）→ pandas 里是 object 的 NA，直接 concat 会把生产列
         从 double 拖成 object。
    策略：生产列为数值型 → 新列 to_numeric(errors="coerce")；生产列为字符串
    → 新列 astype(str) 但保留 NA（不能把 NA 变成字符串 "nan"）。转换后如果
    新列全空，直接改成与生产列同 dtype 的全 NA 列。
    """
    fixed = []
    for c in new.columns:
        src = new[c]
        tgt = old[c].dtype
        if pd.api.types.is_numeric_dtype(tgt):
            conv = pd.to_numeric(src, errors="coerce")
            if not conv.notna().any():
                # 全空列：直接造同 dtype 的全 NaN（不能用 pd.NA，float dtype 不接受 NAType）
                conv = pd.Series(np.nan, index=new.index, dtype=tgt)
            elif str(conv.dtype) != str(tgt):
                conv = conv.astype(tgt)
            if str(conv.dtype) != str(tgt):
                fixed.append((c, str(src.dtype), str(conv.dtype), str(tgt)))
            new[c] = conv
        elif pd.api.types.is_string_dtype(tgt) or tgt == object:
            conv = src.astype(object).where(src.notna(), pd.NA)
            new[c] = conv
        elif pd.api.types.is_bool_dtype(tgt):
            new[c] = src.astype("boolean")
        else:
            try:
                new[c] = src.astype(tgt)
            except (TypeError, ValueError):
                new[c] = src
    if fixed:
        print("  [DTYPE] %s %d 列强制转换：%s" % (table, len(fixed), fixed[:6]))
    return new


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写生产表（不加则只 dry-run）")
    ap.add_argument("--tables", default="", help="逗号分隔，默认四表全做")
    ap.add_argument("--fin", default=FIN, help="财务表目录，默认 D:/astock/finance；演练时指向临时副本")
    ap.add_argument("--stamp", default=STAMP, help="备份/临时文件后缀戳，默认 q3backfill_20261206")
    args = ap.parse_args(argv)

    fin = args.fin
    stamp = args.stamp

    tables = args.tables.split(",") if args.tables else list(TABLES)
    mode = "APPLY" if args.apply else "DRY-RUN"
    print("=" * 70)
    print("[MODE] %s  tables=%s" % (mode, ",".join(tables)))
    print("[TIME] %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    print("=" * 70)

    univ = pq.read_table(BASIC, columns=["ts_code"]).to_pandas(ignore_metadata=True)["ts_code"].nunique()
    result = {}

    for t in tables:
        rawp = os.path.join(RAW, t + ".parquet")
        prod = os.path.join(fin, t + ".parquet")
        print("\n" + "-" * 70)
        print("[%s]" % t)
        if not os.path.exists(rawp):
            print("  [SKIP] 无原始结果 %s" % rawp)
            continue
        new = pq.read_table(rawp).to_pandas(ignore_metadata=True)
        n_raw = len(new)
        new = dedup_latest(new)
        print("  原始 %d 行 -> 去重后 %d 行" % (n_raw, len(new)))

        old_tbl = pq.read_table(prod)
        old_schema = old_tbl.schema
        old = old_tbl.to_pandas(ignore_metadata=True)
        old_cols = list(old.columns)
        new = align_columns(new, old_cols, t)
        new = coerce_dtypes(new, old, t)

        old_k = set(old["ts_code"].astype(str) + "|" + norm_end_date(old["end_date"]))
        new["_k"] = new["ts_code"].astype(str) + "|" + norm_end_date(new["end_date"])
        add = new[~new["_k"].isin(old_k)].drop(columns=["_k"])
        exist = int(new["_k"].isin(old_k).sum())
        print("  生产表 %d 行 -> 待追加 %d 行（同键已存在 %d 行，按策略不覆盖）" % (len(old), len(add), exist))

        if add.empty:
            print("  [NOOP] 无新增行，跳过")
            result[t] = {"added": 0, "before": len(old), "after": len(old)}
            continue

        merged = pd.concat([old, add], ignore_index=True)
        # 覆盖率
        n_end = norm_end_date(merged["end_date"])
        q3_codes = merged.loc[n_end == PERIOD, "ts_code"].astype(str).nunique()
        print("  合并后 %d 行；2026Q3 覆盖 %d/%d = %.2f%%" % (len(merged), q3_codes, univ, 100.0 * q3_codes / univ))
        # 校验：新增行里不得有重复键
        dup_add = int(add.duplicated(subset=["ts_code", "end_date"]).sum())
        # 校验：合并前后重复键数必须完全相同（纯追加不得改变既有多版本基线）
        dup_before = int(old.duplicated(subset=["ts_code", "end_date"]).sum())
        dup_after = int(merged.duplicated(subset=["ts_code", "end_date"]).sum())
        print("  新增行内重复键 = %d（必须 0）" % dup_add)
        print("  重复键数 before=%d after=%d（必须相同）" % (dup_before, dup_after))
        if dup_add:
            print("  [ABORT] 新增行存在重复键，停止")
            return 3
        if dup_before != dup_after:
            print("  [ABORT] 合并后重复键数变化，停止")
            return 10

        result[t] = {
            "before": len(old),
            "added": len(add),
            "after": len(merged),
            "q3_codes": int(q3_codes),
            "coverage_pct": round(100.0 * q3_codes / univ, 2),
            "dup_before": dup_before,
            "dup_after": dup_after,
        }

        if not args.apply:
            print("  [DRY-RUN] 未写盘")
            continue

        bak = prod + ".bak_" + stamp
        if os.path.exists(bak):
            print("  [ABORT] 备份已存在，拒绝二次覆盖：%s" % bak)
            return 4
        b_before_bytes = os.path.getsize(prod)
        b_before_sha = sha256(prod)
        shutil.copy2(prod, bak)
        if sha256(bak) != b_before_sha:
            print("  [ABORT] 备份 sha256 不一致")
            return 5
        print("  [BACKUP] %s  bytes=%d sha256=%s" % (bak, b_before_bytes, b_before_sha[:16] + "..."))

        tmp = prod + ".tmp_" + stamp
        tbl = pa.Table.from_pandas(merged, preserve_index=False)
        # 用生产表 schema 强制回写，避免 pyarrow 把 large_string 写成 string
        # （2026-12-06 预检实测：pandas string dtype 经 from_pandas 会退成
        #  arrow `string`，而生产表是 `large_string`；两者内容等价但 schema
        #  不一致，下游按 schema 比对或跨表 join 会受影响）。
        try:
            tbl = tbl.cast(old_schema)
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as e:
            print("  [ABORT] schema cast 失败：%s" % e)
            return 7
        # 写盘前硬断言：cast 后必须与生产表 schema 完全一致（W53 任务书要求）
        if not tbl.schema.equals(old_schema):
            print("  [ABORT] schema 与生产表不一致（cast 未生效）")
            for f_old, f_new in zip(old_schema, tbl.schema):
                if not f_old.equals(f_new):
                    print("    %s: %s -> %s" % (f_old.name, f_old.type, f_new.type))
            return 8
        print("  [SCHEMA] cast 生效，schema.equals(old) = True")
        pq.write_table(tbl, tmp)
        chk = pq.ParquetFile(tmp).metadata.num_rows
        if chk != len(merged):
            print("  [ABORT] 临时文件行数 %d != 期望 %d" % (chk, len(merged)))
            os.remove(tmp)
            return 6
        os.replace(tmp, prod)
        after_pf = pq.ParquetFile(prod)
        after = after_pf.metadata.num_rows
        if not after_pf.schema_arrow.equals(old_schema):
            print("  [ABORT] 落盘后 schema 与备份不一致")
            return 9
        print("  [REPLACED] %s rows=%d bytes=%d sha256=%s" % (
            prod, after, os.path.getsize(prod), sha256(prod)))

    out = os.path.join(CACHE, "q3_merge_result_20261206.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"mode": mode, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "tables": result},
                  f, ensure_ascii=False, indent=1)
    print("\n[WROTE] %s" % out)
    if args.apply:
        print("\n[POST] 请立刻执行：")
        print("  D:\\Python311\\python.exe -m pytest tests/test_p16_card_caliber.py -q")
        # ensure_panel_current.py 只有 --dry-run / --main / --panel / --force，
        # 没有 --check（2026-12-06 核实 ensure_panel_current.py:103-108）。
        print("  D:\\Python311\\python.exe projects/Project_16_LightGBM股票大师/ensure_panel_current.py --dry-run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
