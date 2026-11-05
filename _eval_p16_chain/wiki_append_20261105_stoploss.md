<!-- prov
口径: 结构性复核、回归计数与口径标记，非收益结论；P16 当前固定 -7% 止损口径为 FIFO 成本 × 0.93、QMT 执行壳盘中最价触线、当日去重、0.3% 让价；11-04 止损首日样本仅 300223.SZ 单笔，历史复入证据为 P16 纸面前向 rank≤3 / N=10 / 2026-08-17~09-14 / 单源 astock / 单 regime；5 年 OOS 与 ≥30 笔纸面前向均未执行
来源: results/audit_last_sid_止损首日_20261104.md；results/P16止损首日口径与短期闭环复核_20261105.md；specs/止损后复入验证任务书_20261105.md；strategy_p16_g2_exec.py；build/strategy_p16_g2_exec.py / build/strategy_p16_v13_exec.py；qmt_signal_hub.py::append_ledger；track_sold_forward.py；D:/QMT_POOL/g2_bridge/g2_trade_log.csv；全局控制台.md T-20261104-003 / T-20261008-013 / T-20261009-003
复算: D:/Python311/python.exe -X utf8 _test_exec_shell.py ALL PASS；_test_signal_channel.py ALL PASS；_test_exec_builder_route.py ALL PASS；_test_hub_atomic.py 34 PASS / 0 FAIL；_test_plan_snapshot.py 49 PASS / 0 FAIL；research/tests/test_track_sold_forward_reason.py PASS=25 FAIL=0；三份 build 产物 GBK/BOM/BUILD_TAG/Python 3.6 AST/禁用语法检查全绿；D:/Python311/python.exe scripts/repowiki_provenance.py check 返回 [OK] 233 篇卡片与基线一致；生产账本/累计台账/配置只读 sha256 基线已记录，提交前复核
校验: UNVERIFIED（代码、离线回归、产物合规与零副作用已核，但未部署/未重启/未下单；真实交易日 executed 快照、hub 原子写与 503 重试、现链 chain_* 数值、复入 5 年 OOS 与纸面前向均未验证；单源结论仅 astock，gpsj 缺 duckdb 未交叉验证）
-->

- **短期账本闭环复核**：11-04 止损首日审计提出的三项修复已在当前源码和主号 G2/V13 执行壳产物 `BUILD_TAG=20261104-121808` 中核到：`pending_reports` 失败重试队列与 `_retry_pending()` 每轮先重发；`unattr_seen` 只在 `last_sid` 未就位时留痕，`fills_seen` 仅在归属已定后占位；T18c（重启首 tick 成交次 tick 补报）与 T18d（0 腿信封 + 非空 `stop_watch` 仍触发止损）回归均已覆盖。hub `append_ledger()` 原子写 ABORT 时 `/report` 回 503 `ledger_aborted`，执行壳保留 pending 重发，hub 去重键 `(日期, code, side, vol, price)` 防双写，契约闭环成立。

- **运行态订正**：看板旧文字里 `095733` 待 20:54 生效、`121808` 未部署属历史快照；`T-20261104-003` 已记录 20:54 自重启后两壳日志 `INIT BUILD_TAG=20261104-121808` 且 `check_running_tag.py` RC=0。后续判定「新代码是否生效」只认当天 `XtClient_FormulaOutput_<date>.log` 里属于该模型的最后一条 `INIT BUILD_TAG=`，不拿盘上文件 TAG 冒充运行中代码。

- **首日存量票口径**：11-04 `300223.SZ` 现链只在 `D:/QMT_POOL/g2_bridge/g2_trade_log.csv` 有 1 行 `2026-11-04 09:58:41,67014907,300223.SZ,SELL,100,102.91,,exec:g2-20261104-12d3356e,stop_backfill`。本轮把它标为 `STOP_FIRST_DAY_LEGACY`：固定 -7% 止损上线首日对前期存量深套票的一次性扫损，不是新信号建仓后被洗出；不得混入未来止损绩效、whipsaw 比例、复入验证正向样本，也不得追高回补。`track_sold_forward.py` 当前不直接读 G2 ledger，`sold_forward_live.csv` 125 行 / 20 列且没有这笔行；按最小改动不扩展数据源、不重写生产累计台账，只在报告/看板/知识卡登记排除规则。

- **复入验证预注册**：`specs/止损后复入验证任务书_20261105.md` 只锁定验证设计，不代表 5 年 OOS 或纸面前向已跑。方向是「止损后按规则复入/再入场」，不是放宽 -7%、收盘确认、取消止损或 ATR 替代。任务书预注册 R0 对照组与 R1/R2 开盘复入规则、buffer 网格、5% 高开 `SKIP_CHASE`、资金不足 `SKIP_CAPITAL`、去重 `SKIP_DUP`；要求分池分臂 G2 N15 / ENS N10 / V1.x N5、5 年 OOS、纸面/影子前向 `source=forward` 合计 ≥30 笔、配对 t > 2、95% 置信下界 > 0、最大回撤不恶化超过 2pp、buffer 平台化、单臂样本不足标 `INSUFFICIENT`。当前仓库没有现成 5 年 OOS/复入脚本，只可复用 `paper_hold_exit_diag_20261008.py` 与 `paper_stop_scan_verify_20261009.py` 做历史证据复现；诚哥拍板前不得实盘。

- **旧沙箱产物判定**：`build/strategy_p16_g2_exec_70180771.py` 仍是 `BUILD_TAG=20261103-155705` 旧版，无 `unattr_seen` / `pending_reports` / `_retry_pending()`；它属于旧沙箱 70180771，不是当前主号 67014907 运行链。本轮保持旧产物不动，不构建、不部署、不重启；合规检查只证明 GBK / 首行 / BUILD_TAG / Python 3.6 语法，不证明功能已同步。

- **边界**：本轮为只读复核 + 文档/看板/知识卡收口，未改代码逻辑，未改止损参数，未改账本/资金池/计划/累计台账，未写 `results/derived/` 或 `chain_*`，未调用 hub `/report` 写账本，未部署 QMT、未重启客户端、未下单；交易版客户端目录 `D:\国金证券QMT交易端` 全程未触碰。真实交易日里的 `*.executed.json` 首次落盘、hub 原子写与 `/report` 503 重试、20:45 现链 `chain_*` 数值，仍待收盘后按实际日志核对；补完 ≥30 笔纸面前向前不谈收益率。
