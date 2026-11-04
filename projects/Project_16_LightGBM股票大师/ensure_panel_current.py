# coding=utf-8
"""确保 feature_panel_v3.parquet 跟到主库最新交易日（2026-11-04，T-20261104-004 B4）。

**根因**：16:30 的 `run_scheduled.ps1 -Mode daily` 把 `refresh_panel_v3.py` 放在
`$fresh`（`xtdata_update.py` 增量更新成功）这个前提闸后面；xtquant 行情服务 10-26 起
连不上（实测 2026-11-04 16:30 链 `Exception: 无法连接行情服务！`），于是整段
merge/deploy/面板重建被跳过。而 17:40 `Quant_Astock_DailyTushare_1740` 走另一条链把
**主库补到当日**（实测 11-04 17:41 主库最新日=2026-11-04），17:50 shadow 又重建了
`merged_daily_full.parquet` 到当日 —— 但没人重建 `feature_panel_v3.parquet`，
它停在 01:10 夜间检修刷的 T-1（2026-11-03）。
结果 20:20 `build_v13_final.py` 要求面板有信号日（=行情最新日）行 ⇒ 连续 3 天
`!! FAIL-LOUD: 快照/面板无 <当日> 行（16:30 链异常）`，final_list / meta / V13 健康检查全断。

**修法**：在 20:20 的 `v13_final_list_night.ps1` 调 build_v13_final **之前**跑本脚本。
本脚本幂等：仅当「面板最新日 < 主库最新日」时才调 `refresh_panel_v3.py`；
已到当日就直接 SKIP（不重建、不触碰 738MB 面板）。失败时**不阻断**后续
build_v13_final（让它照常 FAIL-LOUD 留痕），但记录明确原因。

**边界**：
  · 只读主库 D:/astock（绝不修改）；
  · 只重建项目 data/ 下的 v2/v3 面板与 data_live/merged_daily_full.parquet（派生文件）；
  · 不碰交易、账本、plan、state、QMT 客户端；
  · 重建到当日只会让次日 09:15/09:36 的候选口径**更新**，不会更旧，
    与 run_scheduled.ps1 daily 分支原本的设计意图一致（只是去掉已死的 $fresh 前提）。

退出码：0 = 已到当日或重建成功；3 = 需要重建但失败（调用方据此决定是否继续）。
"""
from __future__ import print_function

import argparse
import datetime
import os
import subprocess
import sys

try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except (AttributeError, ValueError):
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import data_config as DC  # noqa: E402

PANEL = os.path.join(DC.DATA_DIR, "feature_panel_v3.parquet")
REFRESH = os.path.join(HERE, "refresh_panel_v3.py")


def log(msg):
    print("[PANEL] " + msg)
    sys.stdout.flush()


def max_date(path):
    """读 parquet 的 trade_date 最大值（兼容列 / MultiIndex 两种形态）。"""
    import pandas as pd
    d = pd.read_parquet(path, columns=["trade_date"])
    if "trade_date" in d.columns:
        v = d["trade_date"].max()
    else:
        v = d.index.get_level_values("trade_date").max()
    return pd.Timestamp(v).normalize()


def current_state(main_path=None, panel_path=None):
    """返回 (main_max, panel_max, need_refresh, reason)。纯读，不写任何文件。"""
    mp = main_path or DC.MAIN_DAILY
    pp = panel_path or PANEL
    if not os.path.isfile(pp):
        return None, None, True, "面板文件不存在: %s" % pp
    try:
        mm = max_date(mp)
        pm = max_date(pp)
    except Exception as e:
        return None, None, True, "最新日读取失败: %r" % (e,)
    if pm >= mm:
        return mm, pm, False, "面板 %s 已 >= 主库 %s，无需重建" % (pm.date(), mm.date())
    return mm, pm, True, "面板 %s 落后主库 %s（增量链已死，需按主库重建）" % (
        pm.date(), mm.date())


def refresh(dry_run=False, timeout=1800):
    """调 refresh_panel_v3.py 重建 v2/v3 面板。dry_run 只打印不执行。"""
    if dry_run:
        log("[DRY-RUN] 将执行: %s（本次不跑）" % os.path.basename(REFRESH))
        return 0, "dry-run"
    log("执行: %s（合并主库→重建 v2→切片 v3，约数分钟）" % os.path.basename(REFRESH))
    try:
        p = subprocess.run([sys.executable, REFRESH], cwd=HERE,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout)
        out = (p.stdout or b"").decode("utf-8", "replace")
        for line in out.splitlines()[-12:]:
            log("  " + line)
        return p.returncode, out
    except subprocess.TimeoutExpired:
        return 124, "refresh_panel_v3 超时 %ds" % timeout
    except Exception as e:
        return 99, "调用异常: %r" % (e,)


def main(argv=None):
    ap = argparse.ArgumentParser(description="确保 v3 面板跟到主库最新交易日")
    ap.add_argument("--dry-run", action="store_true", help="只判定不重建")
    ap.add_argument("--main", default=None, help="覆盖主库路径（测试用）")
    ap.add_argument("--panel", default=None, help="覆盖面板路径（测试用）")
    ap.add_argument("--force", action="store_true", help="无视判定强制重建")
    args = ap.parse_args(argv)

    mm, pm, need, reason = current_state(args.main, args.panel)
    log("%s | 主库=%s 面板=%s" % (
        datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        mm.date() if mm is not None else "?",
        pm.date() if pm is not None else "?"))
    if args.force:
        need = True
        reason = "--force 强制重建"
    if not need:
        log("SKIP " + reason)
        return 0
    log("需要重建: " + reason)
    rc, out = refresh(dry_run=args.dry_run)
    if rc != 0 and not args.dry_run:
        log("[FAIL] 重建失败 rc=%d：%s" % (rc, out.strip().splitlines()[-1][:200]
                                            if out.strip() else ""))
        return 3
    if not args.dry_run:
        try:
            pm2 = max_date(args.panel or PANEL)
            log("重建后面板最新日: %s" % pm2.date())
        except Exception as e:
            log("[WARN] 复核面板最新日失败: %r" % (e,))
    log("完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
