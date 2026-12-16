# coding: utf-8
"""验证 Quant_Astock_DailyTushare_1740 定时槽是否真的自愈（T-20261127-003）。

用法（只读）：
  D:/Python311/python.exe scripts/oneoff/_verify_daily_slot_20261130.py

判据（两条同时满足才算 PASS）：
  1. Windows 计划任务 LastTaskResult == 0 且 LastRunTime 落在目标槽当天；
  2. D:/astock/daily/stock_daily.parquet 的最大 trade_date >= 目标交易日。

目标默认 2026-11-30；可用命令行参数覆盖：
  python ... 20261201 20261201
第一个是任务运行日（YYYYMMDD），第二个是期望主库最大日期（YYYYMMDD）。
"""
from __future__ import print_function

import json
import re
import subprocess
import sys
from datetime import datetime, timezone

import pandas as pd

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

TASK = "Quant_Astock_DailyTushare_1740"
TARGET = "D:/astock/daily/stock_daily.parquet"


def main():
    run_day = sys.argv[1] if len(sys.argv) > 1 else "20261130"
    expect_day = sys.argv[2] if len(sys.argv) > 2 else run_day
    cmd = (
        "powershell -NoProfile -Command "
        "\"Get-ScheduledTask -TaskName '%s' | Get-ScheduledTaskInfo | "
        "Select-Object LastRunTime,LastTaskResult | "
        "ConvertTo-Json -Compress\"" % TASK
    )
    p = subprocess.run(cmd, capture_output=True)
    txt = p.stdout.decode("utf-8", "replace").strip()
    if not txt:
        print("FAIL 任务状态读不到：stderr=%s" % p.stderr.decode("utf-8", "replace")[:200])
        return 2
    info = json.loads(txt)
    rc = info.get("LastTaskResult")
    last_raw = str(info.get("LastRunTime"))
    # ConvertTo-Json 把 datetime 序列化为 /Date(1795772440000)/（UTC 毫秒）
    m = re.search(r"/Date\((\d+)\)/", last_raw)
    if m:
        last_dt = datetime.fromtimestamp(int(m.group(1)) / 1000.0, timezone.utc).astimezone()
        last = last_dt.strftime("%Y-%m-%d %H:%M:%S %z")
        last_day = last_dt.strftime("%Y%m%d")
    else:
        # 兜底：兼容 "2026/11/30/星期一 17:40:40" / "2026-11-30 17:40:40" 等本地字符串，
        # 统一归一成 YYYYMMDD，否则与 run_day(YYYYMMDD) 永不相等 → 恒 FAIL。
        last = last_raw
        digits = re.sub(r"\D", "", last_raw)
        last_day = digits[:8] if len(digits) >= 8 else ""
    print("任务 %s：LastRunTime=%s LastTaskResult=%s" % (TASK, last, rc))

    df = pd.read_parquet(TARGET, columns=["close"])
    mx = pd.to_datetime(df.index.get_level_values("trade_date")).max().strftime("%Y%m%d")
    print("主库 %s：max trade_date=%s" % (TARGET, mx))

    # LastRunTime 转成 YYYYMMDD 后与目标槽日期比
    ok_task = (rc == 0 and last_day == run_day)
    ok_data = (mx >= expect_day)
    if ok_task and ok_data:
        print("PASS：定时槽已自愈（任务 rc=0 + 主库日期推进）")
        return 0
    print("FAIL：任务%s / 数据%s" % (
        "OK" if ok_task else "未通过(rc!=0或非目标日运行)",
        "OK" if ok_data else "未推进(期望>=%s)" % expect_day))
    return 1


if __name__ == "__main__":
    sys.exit(main())
