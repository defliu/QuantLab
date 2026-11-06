<!-- prov
口径: P16 固定 -7% 止损后复入三组只读验证；按 2026-11-05 预注册门槛核对 5 年 OOS、分池分臂 R0~R4、buffer 网格 0/0.02/0.05、source=forward 复入事件 0/30、gpsj 单源 caveat、11-05 生产链 ABORT/503 证据与 20:45 chain_* 数值；口径型数字为预注册门槛或只读审计计数，不是收益结论
来源: D:/QuantLab/projects/Project_16_LightGBM股票大师/specs/P16止损后复入规则冻结配置_20261105.json；specs/止损后复入验证任务书_20261105.md；research/reentry_oos_validate_20261105.py；results/P16止损后复入三组验证_36902729_20261105.md；results/P16止损后复入三组验证_36902729_20261105.evidence.json；D:/QuantLab/全局控制台.md T-20261105-003
复算: D:/Python311/python.exe -X utf8 -m py_compile research/reentry_oos_validate_20261105.py；实跑只读验收脚本并以 json.loads 独立解析 evidence JSON；配置文件 UTF-8 字节 sha256 前 8 位复算为 36902729；report/evidence 文件名、正文与冻结配置引用同一 hash；ABORT/503 计数按 QMT FormulaOutput 与 hub 日志 token 只读复核
校验: UNVERIFIED（冻结 hash、JSON 字段与日志计数已只读复算；5 年 OOS、复入绩效与 gpsj 交叉验证未生成或未执行；未部署、未重启、未下单，GO 只交诚哥拍板）
-->

- 冻结规则配置 `P16止损后复入规则冻结配置_20261105.json` 的 UTF-8 字节 sha8 为 `36902729`，配置内无自引用 hash；`qmt_config.STOP_LOSS_PCT` 保持 `-0.07`。报告文件名、正文与 evidence JSON 使用同一 hash，运行后未改参。
- 第一组按预注册门槛审计 5 年 OOS、分池分臂 R0~R4 与 buffer `[0, 0.02, 0.05]`：`3×5×3=45` 个单元全部 `INSUFFICIENT_NOT_RUN`；冻结 OOS 窗口 `2024-01-01~数据实际最新日` 仅约 `2.84` 年，且没有 5 年逐日 `source=forward` 信号/复入事件档案。主源 `D:/astock` 价格库覆盖 `2009-01-05~2026-11-05` 只说明价格覆盖，不说明前向事件覆盖。
- `source=forward` STOP 后复入事件审计结果为 `0/30`：`data/real/` 下 25 个 CSV、260 个 `source=forward` 行均为候选纸面台账行，没有一个具备复入事件必要字段；`backfill`、`stop_backfill`、`STOP_FIRST_DAY_LEGACY` 排除或单列，不伪造前向事件。gpsj 因 `duckdb` 模块和 DB 均不可用而 `[SKIP]`，显著标注 `单源结论（仅 astock），未经备用源交叉验证`。
- 第二组只读核对 11-05 `*.executed.json`、G2/V13 账本、hub/QMT `FormulaOutput` 日志和 20:45 `chain_*` 数值。硬 ABORT / HTTP 503 指示 / retry token 均为 0；原始 `503` 命中是 `09:50:08,503` 毫秒尾数，不是 HTTP 503。结论严格写为「未观察到生产 ABORT/503 事件，离线回归已过」；外推成「生产验证通过」属于禁用措辞。
- 20:45 六个 `chain_*` 文件 mtime 均为 `2026-11-05T20:45:04.* +08:00`；生成器为 `run_paper_daily.ps1 → run_paper.py --mode step → PaperEngine(run_key=chain)`，`tools/derive_chain_nav.py` 只写 `results/derived/derived_*_nav.csv`，不是 `chain_*` 生成器。NAV 末行按报告/evidence JSON 为准。
- 第三组证据链：冻结 hash / 零改参为 PASS；5 年 OOS、`source=forward ≥30` 事件和 gpsj 交叉验证均不足或跳过；11-05 ABORT/503 证据为 `OBSERVED_NONE`。按预注册门槛，证据链为 `INSUFFICIENT / NO-GO`（无法支持 GO），固定 -7% 不变；GO/NO-GO 最终只交诚哥拍板，本助手不替拍板、不自动改参、不部署、不重启、不下单、不 push。
- 交付物：`research/reentry_oos_validate_20261105.py`、冻结配置、带 hash 的报告与 evidence JSON、看板 DONE、知识卡 append 与 provenance `lint/check`。报告/evidence 里 `COMMIT_HASH_PENDING` 是后置提交占位符，最终交付说明映射到窄范围 commit hash，不写自引用 hash、不 amend/reset/force-backfill。
- 边界：本轮只写 `results/` 下带日期与 hash 的只读派生文件，以及看板/知识卡/脚本/配置等文档收尾；未写生产账本、资金池、计划、QMT `python/` 目录、`D:/QMT_POOL/` 状态目录、hub `/report`；交易版 `D:/国金证券QMT交易端` 与凭据全程不碰。工作树中既有 tracked M / 外部生产账本变化属外部现链或历史 dirty tree，不 stage、不回滚、不提交，因此不能声称「生产目录零副作用复核通过」。
