# -*- coding: utf-8 -*-
"""一次性：把 2026-12-04 的落地事实写进 全局控制台.md（只改看板，不动代码）。

安全约束：
  * 以 newline="" 读原文，逐条子串替换，保持 CRLF 不被改写；
  * 每个替换目标先断言出现次数，命中数不符即 abort，不写盘；
  * 不触碰他人已有的 12+/8- 未提交改动。
"""
import io
import sys

PATH = r"D:\QuantLab\全局控制台.md"

T1_HEAD_OLD = "**🚧 已拍板「合」：`feature_panel_v3_enh` 日更挂载（B5 FAIL 根因，一行改动）—— 执行中 #W13**"
T1_HEAD_NEW = "**✅ 已完成：`feature_panel_v3_enh` 日更挂载（B5 FAIL 根因，一行改动）**"

T1_PRI_OLD = "**P1（YG 2026-12-03 03:09 拍板；数据工程执行中；面板已手工刷到 2026-12-02）**"
T1_PRI_NEW = "**P1（✅ 已合入 master `47538d2`；2026-12-04 16:30 daily 实跑 exit=0）**"

T1_TAIL_OLD = "**待 YG 拍板后执行**；另 `Quant_Astock_DailyTushare_1740` 12-02 LastTaskResult=1 但主库已到 12-02，属另一条待查线。"
T1_TAIL_NEW = (
    "**✅ 已落地（2026-12-04 实测）**：`run_scheduled.ps1` daily 分支 `:191` `Run-Py \"ensure_panel_current.py\"` → "
    "`:205` `Run-Py \"refresh_panel_enh.py\"` → `:207` fail-soft `[enh面板]` 告警（仅告警不中断主链）；`:315` 那条是 retrain 分支原有调用，未重复插入。"
    "当轮 `data/schedules/daily_20261204_163000.log`：L10 `>> python refresh_panel_enh.py` → L18 `面板 4,923,982 行 | 2019-01-10 ~ 2026-12-03` → "
    "L22-27 六项重叠期门禁全过（5 项复现率 100.00%、industry_mom20 相关 1.0000）→ L30 `[enh] 完成` → L31 `>> exit=0`；"
    "面板 mtime `2026-12-04 16:30:45`、788,731,113 B；旧面板备份 `feature_panel_v3_enh.parquet.bak_20261204_163033`，轮转删的是 `bak_20261123_174439`（保留最近 3 份）。"
    "另 `Quant_Astock_DailyTushare_1740` 12-02 LastTaskResult=1 但主库已到 12-02，属另一条待查线。"
)

NEW_ROW = (
    "| **T-20261204-001** | **✅ 已完成：运行分支追平 master + 6 个非零 RC 全部定性（未改任何脚本/任务）** | "
    "**P1（✅ FF 追平 `11b62fe`；6 个 RC 已定性待拍板；零下单 / 零部署 / 零改任务）** | "
    "**①运行分支追平 master**：主工作树 `fix/runtime-state-untrack-20261203` 原在 `c6acaca`，落后 master 两个提交；"
    "前置核查 4 个目标文件 `git status --porcelain` 全空、无 `Quant*` 任务 Running、无 P16 链 python 进程，"
    "`git merge --ff-only master` → `Updating c6acaca..11b62fe`，4 文件 +350/−12、零冲突。"
    "验证：`data_config.py` 含 `G2_LIVE_BASELINE`(L69/111/117)、`_write_pointer_atomic`(L89/114)、`g2_live_source`(L98/131)；"
    "`scripts/nightly_check.py` 含 `B8`(L362/371/373/376/380)；`pytest tests/test_p16_g2_live_selfheal.py -q` → **9 passed in 0.19s**。"
    "**②DE 三任务 RC=5 = Qoder CLI 额度耗尽**：`Quant_P16_DE_Health_Weekly`(12-04 17:00)、`Quant_P16_DE_Intraday_Review`(15:00)、"
    "`Quant_P16_DE_Reconcile_Review`(16:40) 三者 `LastTaskResult` 均 5。`qd_cli_run.ps1:149/151` 只在「产物缺失」或「产物 ≤ MinOutputBytes」时 `exit 5`；"
    "实测 `data/schedules/de_health_20261204.qd.out.txt` / `de_reconcile_20261204.qd.out.txt` 均仅 **131 B**，正文原文 "
    "`You've reached your credit usage limit. Please upgrade your subscription plan to get more resources.`；"
    "全仓 25 个 `*.qd.out.txt` 中 **10 个**命中该句（最早 2026-12-01）。回退开关 `data/schedules/de_engine_deveco` `Test-Path=False`。"
    "**③`Quant_MarketPhase_Daily` RC=2 = 飞书推送失败，标签已落盘**：`daily_market_phase.py:291-293` `ok = QC.send_lark_card(...)` → `return 0 if ok else 2`；"
    "`D:/QMT_POOL/market_phase.csv` 81 行（含表头）、mtime `2026-12-04 20:30:17`，末日 `2026-12-04 ... state=weak phase=repair`，数据侧正常。"
    "飞书侧 `data/schedules/factor_design_20261204_203000.log:10-11` 原文 `\"subtype\": \"invalid_client\"` / `\"code\": 20140`（同日 20:15-20:30 三个任务同因）。"
    "**④`Quant_QuarkBackup_Daily` RC=2 = 夸克 CLI 路径漂移**：`scripts/quark_backup.py:67` `SKILL_DIR = os.path.expanduser(\"~/.trae-cn/skills/quarkclouddrive\")`、`:68` 拼 `scripts/quark-drive.cjs`；"
    "实测 `.trae-cn` 路径 `False`，实际文件在 `C:\\Users\\Administrator\\.zcode\\skills\\quarkclouddrive\\scripts\\quark-drive.cjs`（`True`，633,578 B）；"
    "`data/quark_backup/backup.log` 自 **2026-11-30 起连续 5 天**同一行 `SKIP：夸克 CLI 未找到 .../.trae-cn/...`，即备份自 11-27 后未再推进。"
    "**⑤两个健康任务 RC=1 = 调度器退出码传递缺陷（非脚本错）**：`Quant_P16_ScorecardHealth_Daily`(20:15)、`Quant_P16_V13Health_Daily`(20:25) 的 Action 为 "
    "`powershell.exe -NoProfile -ExecutionPolicy Bypass -Command \"& \"D:\\venvs\\p16_chain\\Scripts\\python.exe\" \"D:\\QuantLab\\scripts\\check_*.py\"\"`。"
    "两个脚本 `_finish()` 只在「有 error」时 `sys.exit(1)`、仅 WARN 时 `sys.exit(2)`；"
    "本机实测（`--no-send` 只读跑）`check_scorecard_health.py` → **RC=2**（1 条 WARN：G2 候选池仅 3 行）、`check_v13_health.py` → **RC=2**（3 条 WARN、0 ERROR）。"
    "根因实测复现：`powershell -Command \"& python.exe script.py\"` **不会把原生命令的退出码传出**，脚本 `sys.exit(2)` 到任务层被压成 **1**（`exit 0` 仍是 0，`exit 3` 也是 1）；"
    "在 `-Command` 末尾追加 `; exit $LASTEXITCODE` 可原样传 3。故这两个 RC=1 不代表脚本失败，也不代表有 ERROR。"
    "**⑥夜间链未受上述影响**：`results/qmt_nightly/latest.json` stamp `20261204-211003`、`verdict=OK`、`deploy.result=PASS`，mtime `2026-12-04 21:11:37`（不走 DE CLI）。"
    "**未做**：未改任何脚本 / 计划任务 / 凭据，未充值、未切 DE 引擎、未 push。"
)


def main():
    text = io.open(PATH, encoding="utf-8", newline="").read()

    for label, needle in (
        ("T1_HEAD", T1_HEAD_OLD),
        ("T1_PRI", T1_PRI_OLD),
        ("T1_TAIL", T1_TAIL_OLD),
        ("ANCHOR", "| **T-20261130-011** |"),
        ("NEWROW_ABSENT", NEW_ROW),
    ):
        n = text.count(needle)
        expect = 0 if label == "NEWROW_ABSENT" else 1
        if n != expect:
            print("[ABORT] %s count=%d expect=%d" % (label, n, expect))
            return 2

    out = text.replace(T1_HEAD_OLD, T1_HEAD_NEW, 1)
    out = out.replace(T1_PRI_OLD, T1_PRI_NEW, 1)
    out = out.replace(T1_TAIL_OLD, T1_TAIL_NEW, 1)
    out = out.replace("| **T-20261130-011** |", NEW_ROW + "\r\n" + "| **T-20261130-011** |", 1)

    if out.count("\r\n") != text.count("\r\n") + 1:
        print("[ABORT] line ending changed unexpectedly")
        return 3
    if out.count("\n") != out.count("\r\n"):
        print("[ABORT] bare LF introduced")
        return 4

    io.open(PATH, "w", encoding="utf-8", newline="").write(out)
    print("[OK] written bytes=%d lines=%d" % (len(out.encode("utf-8")), out.count("\r\n") + 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
