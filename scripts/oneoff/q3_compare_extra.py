# coding=utf-8
"""W51 第 4 步补充：抽样并排 + 列对齐检查（只读，不写生产表）。"""
import os
import sys

import pandas as pd
import pyarrow.parquet as pq

FIN = r"D:/astock/finance"
RAW = r"D:\QuantLab_wt\q3backfill\data\cache\q3_raw"
PERIOD = "20260930"
TABLES = ("income", "balancesheet", "cashflow", "fina_indicator")


def norm(s):
    return s.astype(str).str[:10].str.replace("-", "", regex=False)


def dedup_latest(df):
    """与 q3_backfill_tushare.dedup_latest / q3_backfill_merge.dedup_latest 同口径。

    2026-12-06 修：初版抽样直接取 `iloc[0]`（原始返回第一行），但合并走的是
    dedup_latest（update_flag → 非空字段数 → ann_date → 返回顺序 全降序取首行）。
    fina_indicator 无 update_flag 列，同一 ts_code+end_date 的两行往往一行
    roe_waa/roe_dt 为 NaN、另一行有值；取 iloc[0] 会把「有值那版」丢掉，
    抽样展示与最终入库不一致。对照脚本必须与合并脚本同口径，否则对照失去意义。
    """
    d = df.copy()
    if "end_date" not in d.columns:
        d["end_date"] = PERIOD
    if "ann_date" not in d.columns:
        d["ann_date"] = ""
    d["_uf"] = pd.to_numeric(d["update_flag"], errors="coerce").fillna(0) if "update_flag" in d.columns else 0
    d["_nn"] = d.notna().sum(axis=1)
    d["_ann"] = d["ann_date"].astype(str)
    d["_ord"] = range(len(d))
    d = d.sort_values(["ts_code", "end_date", "_uf", "_nn", "_ann", "_ord"],
                      ascending=[True, True, False, False, False, False])
    return d.drop_duplicates(subset=["ts_code", "end_date"], keep="first").drop(
        columns=["_uf", "_nn", "_ann", "_ord"])


print("=" * 78)
print("[A] 列对齐检查（生产表 schema 为权威）")
print("=" * 78)
for t in TABLES:
    prod = pq.read_table(os.path.join(FIN, t + ".parquet"))
    new = pq.read_table(os.path.join(RAW, t + ".parquet"))
    pc = list(prod.column_names)
    nc = list(new.column_names)
    missing = [c for c in pc if c not in nc]
    extra = [c for c in nc if c not in pc]
    print("\n%-16s 生产 %d 列 / 新 %d 列" % (t, len(pc), len(nc)))
    print("  新数据缺列 %d：%s" % (len(missing), missing if missing else "-"))
    print("  新数据多列 %d：%s" % (len(extra), extra if extra else "-"))
    # 类型差异（同名列）
    pt = {f.name: str(f.type) for f in prod.schema}
    nt = {f.name: str(f.type) for f in new.schema}
    dif = [(c, pt[c], nt[c]) for c in pc if c in nt and pt[c] != nt[c]]
    print("  同名列类型差异 %d：%s" % (len(dif), dif[:10] if dif else "-"))

print("\n" + "=" * 78)
print("[B] 抽样 5 只并排（本地 2026H1 行 vs 新拉 2026Q3 行，关键字段）")
print("=" * 78)

SAMPLE_KEYS = {
    "income": ["total_revenue", "revenue", "oper_cost", "operate_profit", "n_income", "n_income_attr_p"],
    "balancesheet": ["total_assets", "total_liab", "total_hldr_eqy_exc_min_int", "total_cur_assets", "total_cur_liab"],
    "cashflow": ["n_cashflow_act", "n_cashflow_inv_act", "n_cash_flows_fnc_act", "free_cashflow", "c_fr_sale_sg"],
    "fina_indicator": ["roe", "roe_waa", "roe_dt", "grossprofit_margin", "netprofit_margin", "revenue", "netprofit"],
}

for t in TABLES:
    new = pq.read_table(os.path.join(RAW, t + ".parquet")).to_pandas(ignore_metadata=True)
    n_raw = len(new)
    new = dedup_latest(new)
    print("\n" + "-" * 78)
    print("[%s] 原始 %d 行 -> 去重后 %d 行（与合并脚本同口径）" % (t, n_raw, len(new)))
    new["_k"] = new["ts_code"].astype(str)
    codes = list(new["_k"].drop_duplicates().head(5))
    prod = pq.read_table(os.path.join(FIN, t + ".parquet")).to_pandas(ignore_metadata=True)
    prod["_nd"] = norm(prod["end_date"])
    fields = [c for c in SAMPLE_KEYS[t] if c in new.columns and c in prod.columns]
    for c in codes:
        nq = new[new["_k"] == c]
        ph = prod[(prod["ts_code"].astype(str) == c) & (prod["_nd"] == "20260630")]
        print("  --- %s" % c)
        for f in fields:
            v_new = nq[f].iloc[0] if len(nq) else None
            v_h1 = ph[f].iloc[0] if len(ph) else None
            print("      %-32s Q3=%-18s H1=%s" % (f, v_new, v_h1))
        print("      %-32s Q3=%-18s H1=%s" % ("ann_date",
                                             nq["ann_date"].iloc[0] if len(nq) else None,
                                             ph["ann_date"].iloc[0] if len(ph) else None))

print("\n" + "=" * 78)
print("[C] 新拉数据 ann_date 分布（确认 10-28 / 10-30 两批已补上）")
print("=" * 78)
for t in TABLES:
    new = pq.read_table(os.path.join(RAW, t + ".parquet")).to_pandas(ignore_metadata=True)
    ad = new["ann_date"].astype(str).str[:8]
    vc = ad.value_counts().sort_index()
    print("\n%-16s ann_date 分布（共 %d 行）" % (t, len(new)))
    for d, n in vc.items():
        mark = "  <== 缺的那两批" if d in ("20261028", "20261030") else ""
        print("    %s  %5d%s" % (d, n, mark))
