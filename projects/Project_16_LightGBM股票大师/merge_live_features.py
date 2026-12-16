# coding: utf-8
"""latest_features.parquet 生产器：feature_panel_v3 末行镜像。

历史沿革（2026-12-07 YG 拍板「方案一：保留文件，改成面板末行镜像」）：
  旧版本本脚本是「主库全历史 + xtdata 增量库 → 重算最新日量价特征」的合并视图。
  但 xtdata 增量链已于 2026-10-23 因 miniQMT 行情服务不可用而断供，2026-11-30
  的 commit 009f3a5 已把 xtdata_update / merge_live_features 从 run_scheduled.ps1
  永久拆除（miniQMT 永久停服属红线，不恢复）。

  断供后的实际状况（2026-12-07 诊断，证据见 docs/reports/）：
    - latest_features.parquet 停在 2026-10-23，5854 行（主库全域，不筛股票域）
    - 与 feature_panel_v3 同日行比对，rsi6 / macd_hist / rel_mom_20 / above_ma60
      一致率 0.00% —— 因为旧版读主库全历史不筛股票域，而面板筛了
      universe ∩ is_st==0 ∩ 非 688 ∩ 非 4/8，长窗口特征对序列里的洞极敏感

  现口径（本版本）：直接取 feature_panel_v3.parquet 最大 trade_date 的那一行集，
  原样写出。不重算、不 fill、不做 asof —— 输出与面板末行逐值一致。

数据分层：
  主数据 D:/astock（周更权威快照）→ 只读，绝不修改
  面板 data/feature_panel_v3.parquet（build_features_v2 产出）→ 只读
  本脚本输出 data_live/latest_features.parquet（面板末行镜像）

口径声明：
  - 逐值 = 面板末行，无任何派生计算
  - 输出列 = 历史 latest_features.parquet 的列集（ts_code + trade_date + 27 特征）
  - label / fwd_ret / entry_blocked 是训练标签与统计列，不属于特征，输出时剔除
  - 当历史输出文件存在且列集一致时，按其 arrow schema 做无损 cast（保持下游 dtype 不变）

用法：
  python merge_live_features.py                    # 输出面板最大日期那一行集（默认）
  python merge_live_features.py --date 2026-12-04  # 输出指定交易日那一行集
  python merge_live_features.py --out /tmp/x.parquet  # 改写到别处（演练/验收用）
"""
import argparse
import json
import os
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pandas as pd

import data_config as DC

HERE = DC.PROJECT_DIR
LIVE_DIR = DC.LIVE_DIR
PANEL_V3 = os.path.join(DC.DATA_DIR, "feature_panel_v3.parquet")
META_V3 = os.path.join(DC.DATA_DIR, "features_v3.json")
OUT = os.path.join(LIVE_DIR, "latest_features.parquet")

# 训练标签 / 前向收益 / 入池标记：面板里有，但不属于特征快照的列集
NON_FEATURE_COLS = ("label", "fwd_ret", "entry_blocked")


def _out_order_and_schema(cols, out_path):
    """返回 (历史 arrow schema 或 None, 输出列序)。

    参照文件是「本次要覆盖的那个文件」(out_path) 而非模块常量 OUT：worktree 里
    data_live/ 无 parquet，用常量会永远读不到历史 schema。
    面板的列序是 trade_date ... ts_code（ts_code 在末位），而历史输出是
    ts_code 打头。列集相同就按历史列序重排，并沿用历史 arrow schema，
    避免下游 dtype 漂移（trade_date us->ns、volume_ratio f64->f32、
    sc_days_since/fc_days_since f64->i32 这三处会改变下游行为）。
    """
    if not os.path.exists(out_path):
        return None, list(cols)
    try:
        old = pq.read_schema(out_path)
    except Exception as e:  # 历史文件损坏不影响本次重建
        print("    !! 读取历史输出 schema 失败，改用面板原生类型: %s" % e)
        return None, list(cols)
    if set(old.names) != set(cols):
        print("    !! 历史输出列集与本次不一致（多 %s / 少 %s），改用面板原生类型"
              % (sorted(set(old.names) - set(cols)), sorted(set(cols) - set(old.names))))
        return None, list(cols)
    return old, list(old.names)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None,
                    help="输出哪一天的面板行（YYYY-MM-DD）；默认 = 面板最大 trade_date")
    ap.add_argument("--panel", default=PANEL_V3, help="面板路径（默认 feature_panel_v3.parquet）")
    ap.add_argument("--out", default=OUT, help="输出路径（默认 data_live/latest_features.parquet）")
    args = ap.parse_args(argv)

    if not os.path.exists(args.panel):
        print("[FAIL] 面板不存在: %s" % args.panel)
        return 2

    print("[1/4] 读取面板 %s ..." % os.path.basename(args.panel))
    tbl = pq.read_table(args.panel)
    panel_max = tbl.column("trade_date").to_pandas().max()
    print("    面板 %s 行 | 最大 trade_date %s" % (format(tbl.num_rows, ","), panel_max.date()))

    # 目标日：显式指定优先，否则取面板最大日期
    if args.date:
        try:
            target_date = pd.Timestamp(args.date).date()
        except Exception:
            print("[FAIL] --date 无法解析为日期: %s" % args.date)
            return 3
        if pd.Timestamp(target_date) > panel_max:
            print("[FAIL] 指定日期 %s 晚于面板最大日期 %s，面板里没有这一天的行"
                  % (target_date, panel_max.date()))
            return 3
    else:
        target_date = panel_max.date()

    print("[2/4] 切出 trade_date == %s 的行集 ..." % target_date)
    # 用 numpy 布尔掩码过滤，避免 pyarrow 标量在 timestamp 单位上的坑
    mask = (tbl.column("trade_date").to_pandas().dt.date == target_date).to_numpy()
    day = tbl.filter(pa.array(mask))
    if day.num_rows == 0:
        print("[FAIL] 面板里没有 trade_date == %s 的行（非交易日或面板未覆盖）" % target_date)
        return 3
    print("    命中 %s 行 / %s 票" % (format(day.num_rows, ","),
                                    format(len(set(day.column("ts_code").to_pylist())), ",")))

    print("[3/4] 组装输出列 ...")
    cols = [c for c in day.column_names if c not in NON_FEATURE_COLS]
    missing = [c for c in ("ts_code", "trade_date") if c not in cols]
    if missing:
        print("[FAIL] 面板缺必需列: %s" % missing)
        return 4
    schema, order = _out_order_and_schema(cols, args.out)
    if order != cols:
        print("    按历史输出列序重排（面板 ts_code 在末位，历史输出 ts_code 在首位）")
    day = day.select(order)
    cols = order

    # 特征列必须覆盖 features_v3.json 的 feature_cols（防止面板换口径后静默少列）
    feat_cols = json.load(open(META_V3, encoding="utf-8"))["feature_cols"]
    lost = [c for c in feat_cols if c not in cols]
    if lost:
        print("[FAIL] 面板缺 %d 个特征列: %s" % (len(lost), lost))
        return 4
    print("    列数 %d（ts_code + trade_date + %d 特征）" % (len(cols), len(cols) - 2))

    if schema is not None:
        try:
            day = day.cast(schema)
            print("    [SCHEMA] 按历史输出 schema 无损 cast（%d 列）" % len(schema.names))
        except Exception as e:
            print("    !! cast 到历史 schema 失败，保留面板原生类型: %s" % e)

    print("[4/4] 写出 %s ..." % args.out)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    tmp = args.out + ".tmp"
    pq.write_table(day, tmp)
    os.replace(tmp, args.out)

    back = pq.read_table(args.out)
    print("    行数 %s | 列数 %d | max(trade_date) %s"
          % (format(back.num_rows, ","), back.num_columns,
             back.column("trade_date").to_pandas().max().date()))
    print("[DONE] 主数据 D:/astock 未修改（只读引用），本文件 = 面板末行镜像")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    sys.exit(main())
