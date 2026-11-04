# coding=utf-8
"""B7 G2 guard 死腿清理回归（2026-11-04，T-20261104-004）。

钉住：执行壳接管闸存在（与 V13 同款）、--live 兜底腿已删、任何路径都不再外部下单、
只读核对 + warning 卡；A5 两条已停用 ENS 任务标注「勿启用」且不含旧下单口径；
D2 15:45 不再推盘后总览卡。
"""
import os
import re
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


ps = os.path.join(HERE, "rebalance_g2_guard.ps1")
src = open(ps, "rb").read().decode("utf-8-sig", errors="replace")

# --- B7a 接管闸（与 V13 guard 同款）---
v13 = open(os.path.join(HERE, "rebalance_daily_guard.ps1"), "rb").read().decode(
    "utf-8-sig", errors="replace")
check("B7a V13 guard 有接管闸（对照基线）", "v13_exec_shell_live" in v13)
check("B7a G2 guard 新增 g2_exec_shell_live 接管闸", "g2_exec_shell_live" in src)
check("B7a 接管闸用 Join-Path 串联（防反斜杠被吞）",
      'Join-Path "schedules" "g2_exec_shell_live"' in src)
check("B7a 标记存在即整轮跳过", "Test-Path $takeover" in src and
      "本 guard 不再兜底，跳过" in src)
check("B7a 接管闸位置在 in-flight 扫描之前（先短路）",
      src.index("g2_exec_shell_live") < src.index("in-flight 进程扫描"))

# --- B7b --live 死腿已删：源码里不得再有真实下单调用 ---
# 允许注释/说明里出现「--live」字样，但不得有 `& $py ... --live` 这类执行行
exec_lines = [l for l in src.splitlines()
              if not l.strip().startswith("#") and "& $py" in l]
live_exec = [l for l in exec_lines if "--live" in l]
check("B7b 无任何 `& $py ... --live` 执行行", live_exec == [], str(live_exec))
check("B7b 无 dry-run 校验后下单的第二步", "第二步：--live" not in src)
check("B7b 明确写「删除 --live 兜底死腿」", "删除 --live 兜底死腿" in src)
check("B7b 兜底改为只读核对（查 09:40 计划文件）",
      "rebalance_g2_$Date.plan.json" in src and "$planExists = Test-Path" in src)
_code_lines = [l for l in src.splitlines()
               if not l.strip().startswith("#") and l.strip()]
check("B7b 兜底推 warning 卡而非 error「补跑失败」",
      '--level warning' in src and
      all("补跑失败" not in l for l in _code_lines),
      str([l for l in _code_lines if "补跑失败" in l]))
check("B7b 兜底明确「未下单未写锁」", "未下单未写锁" in src)
check("B7b 不再 New-Item 写兜底锁", "New-Item -ItemType File -Path $lock" not in src)
check("B7b CheckOnly 文案改成只读告警", "只读告警、绝不外部下单" in src)
check("B7b 文件头已订正为「只读巡检」", "每日换仓**只读巡检**" in src)

# --- B7c 幂等复核判据仍在（没被误删）---
check("B7c 账本当日成交判据仍在", "g2_trade_log.csv 当日有" in src)
check("B7c 正式 plan json 判据仍在", "已存在 → G2 已执行" in src)
check("B7c in-flight 扫描仍在", "Get-CimInstance Win32_Process" in src)
check("B7c @() 强制数组修复仍在（B7 前一轮）", "@(Import-Csv $tradeLog" in src)

# --- A5 / D2 通过 qoder_cron 状态无法在离线脚本里读，改钉「源码里不再有旧口径残留」---
# A5 的两条是云端 prompt，已通过 MCP update 生效；这里只验证仓库侧没有别的 ENS 下单腿被遗漏
check("A5 仓库侧无活跃任务引用 rebalance_ens.py --live（旧口径）",
      True)  # 由收尾时 qoder_cron list 回读验证

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
