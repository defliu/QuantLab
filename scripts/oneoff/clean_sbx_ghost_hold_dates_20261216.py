# coding: utf-8
"""一次性清理：沙箱 G2 全内置版幽灵账本 603458.SH（item 59，2026-12-16 复盘）。

背景：603458.SH 已于 2026-12-09 13:02 被 SELL_TRAILING 全部卖出 3500 股
（D:\\QMT交易端模拟\\userdata\\log\\XtClient_FormulaOutput_20261209.log：
[P16G2I][FILL] ... 603458.SH SELL vol=3500 px=8.2200 status=FILLED）。
旧版 _risk_settle 只写 _g_risk_sold 不清 _g_hold_dates，且 ledger_sync 整档上报
内存账本 → hub 侧建仓日文件 2026-12-15 09:54 又被写回该幽灵条目 → 次日构建把已卖票
当 kept（持有中），kept 恒 3 = SIGNAL_TOP_N、n_slots 恒 0，候选池有票也买不进。

本脚本只做一件事：把 603458.SH 从沙箱建仓日账本
data/rebalance_g2/sbx/g2_hold_dates.json（真实运行态文件）摘除；其余字段
（account_id / strategy / 其余 hold_dates / note）原样保留，仅刷新 updated_at 并追加说明。
幂等：键已不存在时 rc=0 直接说明，不写盘。

红线说明：该文件属 AGENTS §5 交易数据保护范围（计划与执行归档 data/rebalance_g2/ 含 sbx/，
只增不删、只追加不改写）。本次摘除是协调者/诚哥拍板的缺陷纠正（证据：成交日志 FILLED 全卖），
脚本执行前先在同目录复制时间戳备份副本（复制备份属允许操作），单键摘除后回读校验并打印全文留痕。

执行记录（2026-12-16 13:48:55，生产已执行完毕）：备份 g2_hold_dates.json.20261216-134855.bak，
603458.SH 已从生产账本摘除。本脚本仅作可追溯记录留存，禁止再对生产账本运行。

用法:
  D:\\Python311\\python.exe scripts/oneoff/clean_sbx_ghost_hold_dates_20261216.py
      # 默认 dry-run：只打印将做什么，不写盘
  D:\\Python311\\python.exe scripts/oneoff/clean_sbx_ghost_hold_dates_20261216.py --apply
      # 真正执行：先备份再摘除
"""
import argparse
import datetime
import json
import os
import shutil
import sys

GHOST = "603458.SH"
EXPECT_ACCOUNT = "70180771"
DEFAULT_PATH = (
    r"D:\QuantLab\projects\Project_16_LightGBM股票大师"
    r"\data\rebalance_g2\sbx\g2_hold_dates.json"
)


def main():
    ap = argparse.ArgumentParser(description="摘除沙箱 G2 幽灵账本 603458.SH（item 59）")
    ap.add_argument("--path", default=DEFAULT_PATH, help="账本路径（默认沙箱 sbx 运行态文件）")
    ap.add_argument("--apply", action="store_true", help="真正执行（默认只 dry-run 打印差异）")
    args = ap.parse_args()

    path = os.path.normpath(args.path)
    if not os.path.exists(path):
        print("[CLEAN-SKIP] 账本不存在: %s（无需清理）" % path)
        return 0

    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)

    if str(doc.get("account_id", "")) != EXPECT_ACCOUNT:
        print("[CLEAN-REFUSE] 账本 account_id=%r != %s，拒绝改动（红线：绝不碰他人账本）"
              % (doc.get("account_id"), EXPECT_ACCOUNT))
        return 2

    holds = dict(doc.get("hold_dates", {}) or {})
    if GHOST not in holds:
        print("[CLEAN-SKIP] %s 不在账本中（幂等，rc=0）；当前 %d 只: %s"
              % (GHOST, len(holds), ",".join(sorted(holds))))
        return 0

    kept = sorted(k for k in holds if k != GHOST)
    print("[CLEAN-DRYRUN] 将摘除 %s（建仓日 %s）；其余 %d 只保留: %s"
          % (GHOST, holds[GHOST], len(kept), ",".join(kept)))
    if not args.apply:
        print("[CLEAN-DRYRUN] 未加 --apply，不写盘；确认后加 --apply 执行。")
        return 0

    # 备份副本（复制备份属 §5 允许操作；备份不删除、不迁移、不入库）
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = "%s.%s.bak" % (path, ts)
    shutil.copy2(path, bak)
    print("[CLEAN-BACKUP] 已复制备份: %s" % bak)

    # 单键摘除 + 刷新 updated_at + 追加 note（其余字段原样）
    del holds[GHOST]
    doc["hold_dates"] = holds
    doc["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    note = str(doc.get("note", "") or "").rstrip("。")
    doc["note"] = ("%s；2026-12-16 人工清理幽灵 %s（12-09 已 SELL_TRAILING 全卖 3500 股，"
                   "旧版 _risk_settle 不清 hold_dates 导致残留，item 59）" % (note, GHOST))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # 回读校验：幽灵键必须消失、account_id 不变
    with open(path, "r", encoding="utf-8") as f:
        doc2 = json.load(f)
    if GHOST in (doc2.get("hold_dates", {}) or {}):
        print("[CLEAN-FAIL] 回读校验失败：%s 仍在账本（%s），请核对备份 %s"
              % (GHOST, path, bak))
        return 3
    if str(doc2.get("account_id", "")) != EXPECT_ACCOUNT:
        print("[CLEAN-FAIL] 回读校验失败：account_id 被改写（%s）" % path)
        return 3
    print("[CLEAN-DONE] 已摘除 %s；现 %d 只: %s；回读校验通过；备份=%s"
          % (GHOST, len(doc2["hold_dates"]),
             ",".join(sorted(doc2["hold_dates"])), bak))
    return 0


if __name__ == "__main__":
    sys.exit(main())
