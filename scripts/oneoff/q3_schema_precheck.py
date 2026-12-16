# coding=utf-8
"""W51 第 4 步补充：合并后 schema 漂移预检（只读，内存模拟，不写盘）。

为什么需要这一步：q3_backfill_merge.py 的 dry-run 只验证行数与覆盖率，
不验证「合并后写回 parquet 的 schema 是否与生产表一致」。而 Tushare 逐票
接口与生产表存在两类真实差异（2026-12-06 实测）：

  1) 缺列：income 缺 9 / balancesheet 缺 6 / fina_indicator 缺 59
     → 补 NA 后写回，这些列在生产表里变成全空的新段。若该列原本有值，
       等于用 NA 覆盖了历史口径的可比性（不是数据丢失，但下游按该列算
       的因子在 2026Q3 会变成 NaN）。
  2) 类型冲突：end_type 生产 double / 新 large_string；另有 20~30 个同名
     列在新数据里是 null 类型（整列全空）。
     → 若不强制转换，concat 后整列退化成 object，写回 parquet 变 string，
       下游 `end_type == 1`（年报判断）全部失效。

本脚本在内存里完整模拟一次合并，然后逐列比对
「生产表 schema」 vs 「模拟合并后 schema」，输出：
  [A] 列集差异（合并后缺列 / 多列，应全为 0）
  [B] 类型差异（列名、生产类型、合并后类型）
  [C] 原本有值、合并后新增段全空的列（实质退化清单 + 各列原非空率）
不写任何文件。
"""
import os

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

FIN = r"D:/astock/finance"
RAW = r"D:\QuantLab_wt\q3backfill\data\cache\q3_raw"
PERIOD = "20260930"
TABLES = ("income", "balancesheet", "cashflow", "fina_indicator")


def norm_end_date(s):
    return s.astype(str).str[:10].str.replace("-", "", regex=False)


def dedup_latest(df):
    d = df.copy().reset_index(drop=True)
    d["_uf"] = pd.to_numeric(d["update_flag"], errors="coerce").fillna(0) if "update_flag" in d.columns else 0
    d["_ann"] = d["ann_date"].astype(str)
    d["_nn"] = d.notna().sum(axis=1)
    d["_ord"] = range(len(d))
    d = d.sort_values(["ts_code", "end_date", "_uf", "_nn", "_ann", "_ord"],
                      ascending=[True, True, False, False, False, False])
    d = d.drop_duplicates(subset=["ts_code", "end_date"], keep="first")
    return d.drop(columns=["_uf", "_ann", "_nn", "_ord"]).reset_index(drop=True)


def coerce_dtypes(new, old):
    for c in new.columns:
        src = new[c]
        tgt = old[c].dtype
        if pd.api.types.is_numeric_dtype(tgt):
            conv = pd.to_numeric(src, errors="coerce")
            if not conv.notna().any():
                conv = pd.Series(float("nan"), index=new.index, dtype=tgt)
            elif str(conv.dtype) != str(tgt):
                conv = conv.astype(tgt)
            new[c] = conv
        elif pd.api.types.is_string_dtype(tgt) or tgt == object:
            new[c] = src.astype(object).where(src.notna(), pd.NA)
        elif pd.api.types.is_bool_dtype(tgt):
            new[c] = src.astype("boolean")
        else:
            try:
                new[c] = src.astype(tgt)
            except (TypeError, ValueError):
                new[c] = src
    return new


print("=" * 78)
print("[W51] 合并后 schema 漂移预检（内存模拟，不写盘）")
print("=" * 78)

for t in TABLES:
    prod = pq.read_table(os.path.join(FIN, t + ".parquet"))
    old = prod.to_pandas(ignore_metadata=True)
    new = dedup_latest(pq.read_table(os.path.join(RAW, t + ".parquet")).to_pandas(ignore_metadata=True))

    old_cols = list(old.columns)
    for c in [c for c in old_cols if c not in new.columns]:
        new[c] = pd.NA
    new = new[[c for c in new.columns if c in old_cols]]
    new = coerce_dtypes(new, old)
    new = new[old_cols]

    old_k = set(old["ts_code"].astype(str) + "|" + norm_end_date(old["end_date"]))
    new["_k"] = new["ts_code"].astype(str) + "|" + norm_end_date(new["end_date"])
    add = new[~new["_k"].isin(old_k)].drop(columns=["_k"])

    merged = pd.concat([old, add], ignore_index=True)
    mt = pa.Table.from_pandas(merged, preserve_index=False)

    print("\n" + "-" * 78)
    print("[%s] 生产 %d 行 -> 合并 %d 行（+%d）" % (t, len(old), len(merged), len(add)))

    pn = list(prod.column_names)
    mn = list(mt.column_names)
    miss = [c for c in pn if c not in mn]
    ext = [c for c in mn if c not in pn]
    print("  [A] 列集：合并后缺 %d / 多 %d %s" % (len(miss), len(ext), (miss + ext) if (miss or ext) else "（一致）"))

    pt = {f.name: str(f.type) for f in prod.schema}
    mt_map = {f.name: str(f.type) for f in mt.schema}
    dif = [(c, pt[c], mt_map[c]) for c in pn if c in mt_map and pt[c] != mt_map[c]]
    print("  [B] 类型漂移 %d 列" % len(dif))
    for c, a, b in dif[:15]:
        print("        %-32s 生产=%-12s 合并后=%s" % (c, a, b))
    if len(dif) > 15:
        print("        ... 另 %d 列" % (len(dif) - 15))

    # [C] 原本有值、新增段全空的列
    deg = []
    for c in pn:
        if c not in add.columns:
            continue
        old_nn = float(old[c].notna().mean()) if len(old) else 0.0
        add_nn = float(add[c].notna().mean()) if len(add) else 0.0
        if old_nn > 0.5 and add_nn == 0.0:
            deg.append((c, old_nn))
    print("  [C] 生产非空率>50%% 但新增段全空的列：%d" % len(deg))
    for c, r in deg:
        print("        %-32s 生产非空率 %.1f%% -> 新增段 0.0%%" % (c, 100 * r))

print("\n" + "=" * 78)
print("[DONE] 预检结束，未写任何文件")
print("=" * 78)
