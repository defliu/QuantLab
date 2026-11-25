# scripts/ 目录索引

> P3 探针分层后（2026-11-13，T-20261112-004）的权威导航。本目录混放生产脚本、回归测试与历史探针，
> 经 P3 整理后**根目录只保留生产脚本 / 回归测试 / 有引用的探针**，零引用一次性探针已归档到 `oneoff/`。
> 改任何脚本前先读本文件确认它是不是生产链路——**生产脚本路径不可随意移动**（schtasks + 包装器硬编码引用）。

## 目录布局

| 位置 | 内容 | 能不能动 |
|---|---|---|
| `scripts/`（根） | 生产脚本 + 回归测试 + 有引用探针（124 文件，含本 README） | 生产/测试**原位保留**；移动需改任务注册并回读校验 |
| `scripts/oneoff/` | 零引用一次性探针归档（144 文件，含 11 个 gitignore 的 `_qk_*`） | 已归档，只读参考；新探针**默认进这里** |
| `scripts/feishu_bridge/` | 飞书互通桥（收发/监听/守护） | 生产，见该目录 README |

## 一、生产脚本（任务直连，路径不可移）

下列脚本被 Windows 计划任务**直接**调用（2026-11-13 `Get-ScheduledTask` 实测核对）：

| 脚本 | 用途 | 调用任务 |
|---|---|---|
| `run_hidden.py` | 零窗口启动器（pythonw + CREATE_NO_WINDOW，退出码透传） | QMT_Prod/Sandbox_LogonStart、QMT_WatchLogin_10min、Quant_P16_PaperForward_Report、QMT_P16_QMT_NightlyDeploy/Retry、Shadow21f_1750 |
| `qmt_autostart.ps1` | 两台客户端自启（带 reboot，已在跑则跳过） | QMT_Prod_BootStart/LogonStart、QMT_Sandbox_BootStart/LogonStart |
| `qmt_watch_login.ps1` | 每 10 分钟登录守护（查部署锁后拉起客户端） | QMT_WatchLogin_10min |
| `qmt_signal_hub.ps1` | 信号 hub 启停（单实例 58610，三路由） | Quant_P16_SignalHub_Start / _Stop |
| `refresh_daily_tushare.py` | 主库 D:/astock 日频 Tushare 补数（--apply） | Quant_Astock_DailyTushare_1740 |
| `run_astock_kit_update.ps1` | astock kit 更新包装 → `update_astock_kit.py` | Quant_AstockKit_Update |
| `run_market_phase_nightly.ps1` | 市场阶段夜间更新 → `daily_market_phase.py` | Quant_MarketPhase_Daily |
| `run_quark_backup.ps1` | 夸克网盘备份 → `quark_backup.py` | Quant_QuarkBackup_Daily |
| `run_quark_share_update.ps1` | 夸克分享更新 → `quark_share_update.py` | Quant_QuarkShare_Update |
| `scan_deadcode.py` | 死代码周扫 | Quant_P16_DeadcodeScan_Weekly |
| `workspace_hygiene_check.py` | 工作区卫生巡检（P5 防复发，只读：根散落/探针堆积/P16 _tmp_/bak 磁盘） | Quant_Workspace_Hygiene_Monthly（每 4 周周六 09:00，S4U） |
| `check_capital_base_consistency.py` | **G2 预算基数四处一致性（T-20261115-002，只读）**：S1 分配表仓库副本 / S2 池副本 / S3 计划层资金池 / S4 执行壳 `CAPITAL_BASE` 必须同为 100000；GBK 产物按 gbk 读、yaml 行级解析只取 `g2_bridge` 段（沙箱 2 万不误判）；rc 0=一致 / 1=FAIL-LOUD / 2=输入错误 | **手动跑**（接任务待拍板）；回归 `_test_capital_base_consistency.py` 18 项 |
| `metric_provenance_check.py` | **指标口径守卫（T-20261115-001，只读）**：17 项指标登记簿＝时点+来源+tier+生产者·刷新；P1~P6 按类别 FAIL-LOUD（含 **P6 资金池漂移**：G2 冻结值 CRITICAL / V1.3 合法滚动 WARN，基线内置、`--rebaseline` 显式才写）；资金四值对照；旧形态残留清点。默认不落盘，`--out` 才写；rc 0=无告警 / 1=有告警（仅报告） / 2=输入错误 | **手动跑**（接定时任务待拍板）；回归 `_test_metric_provenance_check.py` 34 项 |
| `check_scorecard_health.py` | 评分卡健康巡检（三道防线·B） | Quant_P16_ScorecardHealth_Daily |
| `check_v13_health.py` | V1.3 健康巡检 | Quant_P16_V13Health_Daily |
| `check_ens_health.py` | ENS 健康巡检（任务当前 Disabled） | Quant_P16_ENSHealth_Daily |
| `feishu_bridge/start_feishu_listen.ps1` | 飞书监听守护 | QuantLab_FeishuListen_Boot / _Guard |

## 二、生产脚本（包装器/链路间接调用）

| 脚本 | 用途 | 上游 |
|---|---|---|
| `update_astock_kit.py` | astock kit 更新执行体 | run_astock_kit_update.ps1 |
| `daily_market_phase.py` | 市场阶段计算执行体 | run_market_phase_nightly.ps1 |
| `quark_backup.py` | 夸克备份执行体 | run_quark_backup.ps1 |
| `quark_share_update.py` | 夸克分享更新执行体 | run_quark_share_update.ps1 |
| `qmt_login_probe.py` | 只读登录态探针（rc 0/2/4/5，路径归一+第二证据） | qmt_watch_login.ps1、P16 qmt_nightly_deploy.ps1 |
| `refresh_online_incremental.py` | 在线增量补充（lhb/research/northbound/daily_basic） | P16 run_scheduled.ps1 retrain、g2_candidates_night.ps1 |
| `refresh_tushare_moneyflow.py` | moneyflow 日刷 | P16 refresh_tushare_moneyflow_daily.ps1（Quant_Tushare_Moneyflow_Refresh） |
| `check_capital_allocation.py` | 资金分配校验（Σcapital_base ≤ 总资产，退 0 才许部署） | 部署前手动 / 改分配表后 |
| `gen_qmt_csv.py` | QMT 预生成 CSV（PE/PB/circ_mv） | 数据管道 |

## 三、QMT 运维 / 任务注册与维护工具

| 脚本 | 用途 |
|---|---|
| `qmt_restart_client.ps1` | 手工调试重启（-Target 沙箱\|主号，按 ExecutablePath 认进程，查部署锁，带 reboot） |
| `register_qmt_signal_hub_task.ps1` | 注册/撤销 SignalHub 启停任务（-Unregister） |
| `register_workspace_hygiene_task.ps1` | 注册/撤销工作区卫生巡检任务（-Unregister，ASCII-only，4 周周六触发） |
| `register_creditdaddy_autostart.ps1` | 注册 CreditDaddy 自启 |
| `fix_qmt_nightly_retry_trigger.ps1` | 幂等重建 NightlyRetry 两段触发器（-NoDaySlot 撤日间档） |
| `hide_interactive_tasks.ps1` | 幂等重建 5 条 Interactive 任务为零窗口启动器 |
| `p16_schedule_stagger.ps1` | P16 任务错峰 |
| `audit_scheduled_tasks.ps1` | 计划任务审计 |
| `check_bom_scheduled_ps1.ps1` | 校验含中文 .ps1 的 UTF-8 BOM 恰好 1 个 |
| `restore_configs_ai.ps1` | AI 目录配置恢复 |
| `claude_audit.ps1` | Claude 审计辅助 |
| `_ps1_health_check.ps1` | .ps1 健康检查 |

## 四、数据更新 / 迁移 / 夸克

| 脚本 | 用途 |
|---|---|
| `update_astock.py` / `update_astock_from_e.py` / `update_data.py` | astock 主库更新（from_e 为离线包升级唯一事实源） |
| `migrate_astock_full.py` / `migrate_astock_full_v2.py` | astock 全量迁移 |
| `backfill_market_phase.py` | 市场阶段历史回填 |
| `quark_dispatch_download.py` | 夸克分发下载 |
| `data_quality_check.py` / `check_fields.py` / `check_factor_lib.py` / `check_n12.py` / `check_order_status.py` | 数据/字段/因子库/委托状态检查 |
| `t0_data_precheck.py` | T0 数据盘前预检 |

## 五、因子 / 回测 / 模拟入口

| 脚本 | 用途 |
|---|---|
| `run_backtest.py` | 回测入口 |
| `batch_ic_test.py` | 批量 IC 测试（alpha101 + gtja191）；快捷入口 `run_batch_ic_test.bat`（⚠️ bat 内 cd 路径仍为历史 E:\QuantLab，已失效，跑用 `python scripts/batch_ic_test.py`） |
| `alpha158_killtest.py` / `a1a2_kill_test.py` | 因子 kill test |
| `strategy_mfic_sim.py` / `strategy_mfic_sim_gbk.py` | MFIC 策略模拟 |
| `run_factor_health.bat` | 因子健康检查快捷入口 |
| `web_search.py` | 联网检索工具 |

## 六、记忆 / 知识工具

| 脚本 | 用途 |
|---|---|
| `trae_memory_search.py` | TRAE 历史会话检索（英文锚点，--id 展开全文） |
| `trae_memory_digest.py` | 重建主题索引 digest.md/json |
| `trae_sessions_archive.py` | TRAE 会话整包备份/校验/恢复（--backup/--verify/--restore） |
| `export_trae_sessions.mjs` | 导出 TRAE 会话归档（node 运行） |
| `repowiki_provenance.py` | 知识卡封存/追加（seal/append/lint/check，sha256 防漂移） |

## 七、回归测试（17 个，原位保留）

`_test_colcmp.py`、`_test_daily_tushare_rotation.py`、`_test_login_probe_path.py`、`_test_proj.py`、
`_test_quark_one_click.py`、`_test_repowiki_provenance.py`、`_test_run_hidden.py`、`_test_task_bugs_20261104.py`、
`_test_trae_memory_digest.py`、`_test_trae_memory_search.py`、`_test_trae_sessions_archive.py`、`_test_version_flag.py`、
`_test_workspace_hygiene.py`、`test_passorder.py`、`test_passorder_with_monitor.py`、`test_qmt_financial.py`、`test_qmt_pe.py`

> 测试套件必须本地跑测验证（AGENTS 铁律），不因 TOKEN 考量委派 DE。

## 八、有引用而保留原位的探针（约 36 个）

下列 `_probe_* / _audit_* / _diag_*` 虽属一次性探针，但**被其他脚本 import/调用或在活跃文档中被引用**，
按 P3「只移零引用」原则保留原位（移动会断链）：

- 互相引用的审计簇：`_audit_batch2_calc.py`、`_audit_date_dtype.py`、`_audit_date_exact.py`、`_audit_version_match.py`、`_diag_fin2.py`、`_diag_fin3.py`、`_diag_q_fields.py`（配套数据 `_audit_batch2.json`、`_audit_f10_rep.csv`、`_audit_f13_rep.csv`）
- daily/b2 探针簇：`_probe_b2_coverage/dup/gap/pit.py`、`_probe_daily_*`（10 个）、`_probe_donly_truth.py`、`_probe_fina_contract.py`、`_probe_payload_diff.py`、`_probe_safe_dedup.py`
- **stem-import 簇（被回归测试/根探针 `import`，P3 曾误移后已移回）**：`_colcmp.py`、`_keynorm.py`、`_audit_version_flag.py`、`_audit_dedup_safety.py`、`_probe_fina_contract_all.py`、`_probe_fina_drilldown.py`、`_probe_fina_typegap.py`、`_probe_flag_text.py`（`_test_colcmp.py`/`_test_version_flag.py`/`_probe_fina_contract.py` 依赖它们，必须同目录共存）
- 文档引用：`_probe_drill.py`/`drill2`/`drill3`、`_probe_dtype_pit.py`、`_qmt_node_scan.py`、`_structure.py`、`_verify_b1.py`、`_probe_share_l3.ps1`
- 验证留痕：`update_astock_verify_20260913.md`、`update_astock_verify_20261109.md`

## 九、oneoff/ 归档区（144 个零引用探针）

P3 经全仓引用索引（4095 个追踪文本文件扫描）+ 计划任务核对 + 运行态脚本核对 + **stem-import 复核**，确认**零功能引用**后归档：
`_probe_*` 67 / 其他下划线一次性脚本 45 / `_audit_*` 18 / `_diag_*` 7 / 非 py 探针 7。
其中 11 个 `_qk_*`（夸克探针，含本地凭据）保持 gitignore（`.gitignore` 已同步指向 `scripts/oneoff/_qk_*`）。
**这些是历史取证快照，只读参考，不是权威结论**；数字/口径以当前代码与审计报告为准。

> ⚠️ 教训：判「零引用」不能只 grep `basename.py`，还必须查 **`import <stem>` / `from <stem>`**（无扩展名）。
> P3 首轮按 basename 扫描漏掉 8 个被回归测试 import 的探针，跑测试才暴露，已整簇移回（见第八节）。

## 十、工作区卫生巡检（P5 防复发，T-20261112-004）

`workspace_hygiene_check.py` 是**只读**扫描器（纯标准库），把 P0–P4 的「一次性清理」变成**持续监控**。
每次扫描落报告 `data/schedules/workspace_hygiene_latest.md`，超阈值经 `push_alert_card.py` 推飞书卡（`--level warn`，`LARK_SRC_TAG=[QD]`）。

| 指标 | 含义 | 阈值 | 说明 |
|---|---|---|---|
| H1 | 仓库根散落的 `.md`/`.py`（不在白名单） | `TH_ROOT_STRAY=0` | 根白名单见脚本 `ROOT_MD_WHITELIST`/`ROOT_PY_WHITELIST`；新报告应进 `docs/reports/`，新脚本进对应目录 |
| H2 | `scripts/` 根 `_probe_*`/`_audit_*`/`_diag_*` | 仅信息项 | 有引用探针按第八节保留原位，不报警；新探针进 `oneoff/` |
| H3 | P16 根 `_tmp_*` 临时脚本 | `TH_P16_TMP=5` | 超 5 个提醒清理（零引用者删，有引用者留） |
| H4 | 全仓 `*.bak_*` 备份总字节（**仅红线外**） | `TH_BAK_BYTES=10 GiB` | 稳态≈5.4 GiB（3 个 enh 轮转备份 + 4 个命名锚点），P0 事故=16.6 GB；10 GiB 卡在两者之间。**红线内交易数据备份不计入**（2026-11-25 起） |
| H4b | 红线内交易数据备份（信息项） | 永不清理 | `data/rebalance_v13` / `data/rebalance_g2` / `data/real` / `results/qmt_nightly` / `qmt_trade_log.csv*` / `strategy_capital.json*`；依据 `AGENTS.md` §5 最高红线 |
| H5 | `scripts/oneoff/` 归档探针数 | 仅信息项 | 增长趋势参考，不报警 |

> **★ 红线约束（AGENTS.md §5，2026-11-22 立）**：交易数据永久保存。H4 只对**红线外**备份告警；
> 红线内 `.bak_*` 单列 H4b 且永不进「可清理量」。改本脚本前必读 `is_redline()` 与 `_scan_baks()`，
> 任何新增清理 / 轮转 / 归档逻辑都必须先排除红线路径并补回归（`_test_workspace_hygiene.py::t_h4_redline`）。
> 2026-11-25 实测：红线外 70 个 / 5.38 GiB，红线内 34 个 / 0.31 MiB。

- **任务**：`Quant_Workspace_Hygiene_Monthly`（每 4 周周六 09:00，S4U+Highest，周末零交易并发）。
  注册/撤销：`register_workspace_hygiene_task.ps1`（ASCII-only，`-Unregister` 撤销，`-WeeksInterval`/`-DayOfWeek`/`-At` 可调）。
  ⚠️ 本机 `New-ScheduledTaskTrigger` **无 `-Monthly` 参数**，CIM `MSFT_TaskMonthlyTrigger` 的 `MonthOfYear` 转换脆弱，故用 `-Weekly -WeeksInterval 4` 近似月度。
- **退出码**：0=干净；1=有告警（H1>0 / H3>5 / H4>10 GiB 任一）。`--push` 仅在非干净时推卡。
- **手动跑**：`python scripts/workspace_hygiene_check.py --out data/cache/hygiene_now.md`（不加 `--push` 即只扫不推）。
- **回归**：`_test_workspace_hygiene.py`（67 项，含只读性 before/after 快照比对、推送桩不推真卡、真实退出码、红线排除矩阵）。
- **未落地（待拍板）**：根白名单写进 `.gitignore`（属「git 追踪策略」变更，计划标注需诚哥确认）；当前白名单只在扫描器内生效，不阻止 git 追踪新散落文件。

## 移动规则（防复发）

1. **新一次性探针默认进 `scripts/oneoff/`**，不要平铺到根目录。
2. **新报告默认进 `docs/reports/`**，不要平铺到仓库根（根 `.md` 白名单见第十节 H1；`reports/` 已 gitignore，`docs/reports/` 是白名单例外）。
3. 移动任何脚本前：`grep` 全仓引用（**basename.py + `import <stem>`/`from <stem>` 两种**）+ 查 `Get-ScheduledTask` 任务 wiring + 查 `data/schedules/` 运行态脚本，三者全零才可移；移完**必须跑相关回归测试**验证（import 断链只有跑测试才暴露）。
4. **生产脚本（第一、二节）与回归测试（第七节）一律原位保留**——移动 = 改任务注册并回读校验，风险远大于收益。
5. 含中文的 `.ps1` 编辑后必须校验 UTF-8 BOM 恰好 1 个（`check_bom_scheduled_ps1.ps1`）。