# QuantLab Agent 开发指南

本文件适用于 `D:\QuantLab` 下全部文件。参与本项目开发时，必须优先遵守以下规则。

> **权威源**：本文件与代码是权威源；`.qoder/repowiki/` 是知识沉淀，若冲突以代码和本文件为准并更新知识库。长事故 / 证据 / 历史正文下沉到 `docs/rules/`；当前任务看板是 `全局控制台.md`，历史 DONE 在 `docs/board/`。`docs/rules/AGENTS历史正文_20261113.md` 是瘦身前快照，不替代本文件。旧文档中的硬编码行号按撰写时快照处理，详见 `docs/rules/文档引用口径.md`。

## 0. 接手必读与入口

- 接手项目或开展新任务前，先查知识中心 `.qoder/repowiki/`：先读 `zh/content/知识库导航.md` 与 `zh/content/快速开始.md`，再读模块卡 `knowledge/zh/`；新增模块建五张固定卡和 `_module.yaml`，并在 `_index.yaml` 登记。知识卡正文不会自动沉淀，需收尾时人工写入。
- `全局控制台.md`「三、当前任务看板」是当前唯一活跃任务看板（TODO / DOING / 当前完成项 / 陈旧待裁决）。开工前先读；任务新建 / 完成 / 阻塞 / 拍板必须当场更新，不更新=工作没做完。历史 DONE 与已关闭陈旧项按季度归档在 `docs/board/`，主看板保留归档指针；策略级状态同步更新 `全局控制台.md`「二、策略项目总表」。
- `研究总览与路线图.md` 看研究脉络；`全局复利与踩坑日志.md` 看事故史；`CLAUDE.md` 是只读审计入口；项目级记忆先读 `PROJECT_MEMORY.md`。
- 查「当时为什么拍板 / 某坑结论 / 参数来历」走 `python scripts/trae_memory_search.py -q "<关键词>"`，再用 `--id` 展开；TRAE 会话资产是历史快照，不是权威结论，数字 / 状态必须复核。
- engram 持久记忆按 Memory Protocol 使用：会话开始 `mem_current_project` + `mem_search`，做出决策 / 修 bug / 发现约定立即 `mem_save`，压缩 / 结束用 `mem_context` / 会话摘要恢复。中文检索必须用英文锚点标题，禁止 CLI 裸存。

## 0A. 开工前检索清单（硬动作，2026-12-06 立）

> 先把已有结论找出来，再动手。本清单是可勾选项，不是「注意 / 重视」；每条都给了命令或路径。凡涉及**外部服务 / 第三方工具 / 数据源 / 定时任务**的任务，五处必须全部实际查一遍并把命中结果记进开工记录，不许凭印象说「查过了」。2026-12-06 夸克 50MB 事故就是四处 0 命中判错后从零验证两小时，事后发现看板与 TRAE 早有记录，工具本身是好的、是没调用。

- [ ] **① 看板**：`Select-String -Path 全局控制台.md -Pattern "<关键词>"`（POSIX shell 用 `grep -n "<关键词>" 全局控制台.md`）。命中行号即读上下文，别只看命中行。
- [ ] **② 踩坑索引**：`Select-String -Path docs\rules\踩坑总索引.md -Pattern "<关键词>"`（另一 Bot 在建，路径先按此写；文件不存在记为「索引尚未建立」，不算跳过）。
- [ ] **③ TRAE 记忆**：`D:\Python311\python.exe scripts/trae_memory_search.py -q "<关键词>"`，有命中用 `--id <session_id>` 展开全文。中文查不到改英文锚点（quark / 50MB / download / TOP_N / xtquant 等）。实测例：`-q "夸克 50MB 下载"` 返回 2 条（session `6ade51c6…`）。
- [ ] **④ engram**：`mem_search` 传**单个英文锚点词**逐个查（如 `Quark`、`ghost`、`passorder`、`STOP_LOSS`），不要传多词长串。**2026-12-06 实测**：`Quark`→2 条、`ghost`→1 条、`夸克`→1 条；而 `Quark 50MB download limit`→0、`夸克 下载`→0、`夸克 quark 下载 50MB 上限`→0。故 FTS5 是按查询词 AND 匹配，长串只要一个 token 不匹配就全 0；单中文词并非必 miss，但召回不稳。落库标题嵌 ASCII 单词锚点、检索用单词，两条一起才算闭环。会话开始先 `mem_current_project` 确认项目。
- [ ] **⑤ repowiki 与 PROJECT_MEMORY**：读 `.qoder\repowiki\zh\content\知识库导航.md` 找主题文档 / 知识卡；再读目标项目 `PROJECT_MEMORY.md`（如 `projects\Project_16_LightGBM股票大师\PROJECT_MEMORY.md`）。
- [ ] **判断标准（硬）**：如果这次要动手的事涉及外部服务 / 第三方工具 / 数据源 / 定时任务，**且上述五处全部 0 命中**，才允许从零验证；只要任一处有命中，必须先读已有记录再决定是否动手，禁止跳过。其余类型任务至少完成 ① ③ ⑤。

## 1. 项目定位与目录分层

- 本项目是 A 股量化研究与实盘框架，覆盖因子研究、回测验证、风控、miniQMT 实盘交易完整链路。
- `data/` 是鸭子类型数据读取层（astock parquet / DuckDB 双引擎），财务数据必须 PIT 安全；`factors/` 是因子库；`strategy/` 是策略库规划位；`broker/` 是券商接口与 QMT 单文件生成器；`projects/` 是策略项目隔离目录；`specs/` 是需求 / 设计 / 验收依据。
- 实盘策略工程资产已收拢至本仓库；`Project_01\research\multi_factor_ic\` 是 vendored 自包含副本，QMT 部署位是各项目 `build/` 子目录。
- 公开策略审计目录已改为 `projects/Project_25_公开策略审计/`；`projects/Project_16_LightGBM股票大师/` 仍是 P16 主项目。历史任务书 / 报告 / 机器产物中的旧编号作为证据链保留，知识中心稳定 slug / 卡 ID / 封存卡目录名沿用历史键。
- 核心入口：`data/feed.py::DataFeed`、`data/astock_finance_reader.py` PIT、`factors/base.py::FactorBase`、`factors/engine.py::FactorEngine`、`broker/qmt_builder.py`、`broker/local_context.py::LocalContext`、`projects/verification/`。主力评分见 `projects/Project_01_多因子IC小盘Alpha/strategy/scoring.py::score()`；飞书桥在 `scripts/feishu_bridge/`，调用 lark-cli 必须经 `bridge.py` clean_env。

## 2. 知识中心、证据口径与收尾

- 任务收尾若涉及新模块 / 新定时任务 / 新机制（门禁 / 回退 / 部署方式）/ 路径或环境变更 / 策略状态变更，必须同步 `.qoder/repowiki/` 对应知识卡或内容文档，与看板硬规则同等地位。
- 知识卡写口径型数字（百分比 / 年化 / 夏普 / 回撤 / 胜率 / IC / t 值）必须在同段附 `prov` 块四字段 `口径` / `来源` / `复算` / `校验`，默认 `UNVERIFIED`，独立复算过才升 `VERIFIED`。
- 改已封存卡片一律走 `D:\Python311\python.exe scripts/repowiki_provenance.py append --card <相对路径> --heading <日期 更新：标题> --body <片段文件>`；禁止编辑器直改。工具写入前比 `sha256`，不符即 `[CONFLICT]` 中止；`--allow-drift` 只在必要时用，会在 `lock.json` 留痕。生成器新建 / 大改先 `seal` 认领再 `append`。收尾必须 `lint --cutoff <YYYY-MM-DD> --strict` 与 `check` 双 rc=0。该机制只保证口径与来源交代，不替代回测复算与审计。
- `.qoder/repowiki/.provenance/lock.json` 不得手改，只能由真实卡 append 工具刷新。封存卡中的旧行号引用用 append 注记说明漂移，不直接改旧链接。
- 任务完成必须明确汇报完成状态、commit、验证结果、遗留尾巴，并区分本任务相关与无关历史遗留。
- 任务收尾三条硬勾选（2026-12-06 立，把「收尾同步」从原则变成动作）：
  - [ ] **新坑入库**：本次是否产生了新的坑 / 新结论？有则必须写进 `全局复利与踩坑日志.md`（含触发条件、现象、根因、规避），不得留在会话里。
  - [ ] **踩坑索引**：本次结论是否需要进 `docs\rules\踩坑总索引.md`？需要则在收尾时把条目（关键词 + 一句话 + 日志锚点）登记进去，索引文件不存在就建，别让检索落空。
  - [ ] **可复用产物**：本次是否产生了可复用的命令 / 脚本？有则说明落在哪个路径（一次性探针进 `scripts\oneoff\`，规则长文进 `docs\rules\`，报告进 `docs\reports\`），没落盘等于没产出。

## 3. 当前看板、Git 与工作区治理

- 改动完成且自测 / 验证通过后直接 `git commit`，不必再等拍板；收尾给出「已提交 + commit hash + 验证结果 + 遗留尾巴」。仍需事先确认的只剩 `git push`、force push / `git reset --hard` / 删分支 / 删生产文件等不可逆动作、真实下单类动作。
- 最终提交只 stage 本批次自己的文件；其他会话的 P16 / P23 / P22 runtime churn 不得 stage 或回滚。
- `.gitignore` 根目录 `/*.md` 与 `/*.py` 白名单只拦未来未跟踪散落；现存 8 个根 `.md` 与 6 个根 `.py` 用 `!` 例外放行。规则不影响已跟踪文件；禁止 `git rm --cached` 批量去追踪证据链。
- 根目录新报告进 `docs/reports/`，一次性探针进 `scripts/oneoff/`，规则长文进 `docs/rules/`，看板历史进 `docs/board/`。`!docs/reports/` 必须保留，否则既有 `reports/` 通配会误伤。
- 防复发扫描器 `scripts/workspace_hygiene_check.py` 是标准库只读脚本，退出码 0 clean / 1 alert；`--push` 必须显式传才推飞书，`--json` 是布尔 flag。月度任务 `Quant_Workspace_Hygiene_Monthly`（每 4 周周六 09:00，S4U + Highest，pythonw + `run_hidden.py` 零窗口）已实跑 rc=0；阈值 `TH_ROOT_STRAY=0` / `TH_P16_TMP=5` / `TH_BAK_BYTES=10GiB`。**H4 只统计红线外备份**（`is_redline()` 排除 §5 交易数据路径，红线内单列 H4b 永不清理，2026-11-25 加）；`qmt_nightly_deploy.ps1` 的 60 天报告清理腿已按 §5 拆除，`results/qmt_nightly/` 永不删除。
- P16 `data/` 运行态 ignore 只允许精确拦未来未跟踪 churn；不忽略整目录，不 broad wildcard，不 untrack 已跟踪证据，不 stage / rollback 其他会话文件。

## 4. 数据、因子、回测与验证

- 主数据源 `D:/astock/` 是买断离线资产；`adj_factor` 为后复权因子；财务用 `ann_date` / `f_ann_date` 防前视偏差。备用源 `E:/huicexitong/runtime/sj/gpsj.duckdb` 用于回测交叉验证，不可用时必须显式标注「单源结论（仅 astock）」，不能静默跳过。
- 每个数据读取器遵循鸭子类型四方法 `load_window()` / `trading_calendar()` / `coverage()` / `close()`。gpsj `收盘价` 是前复权价，禁止直接用；`is_st` 已在 reader 层归一。
- 离线包升级制度见 `docs/rules/数据因子回测与测试.md`：主行情有全量新版才直接原子替换，其他表按主键合并，写前备份；parquet 丢列后必须 `replace_schema_metadata(None)` 清 pandas 元数据。
- 新因子必须继承 `FactorBase` 并实现 `compute()`；预处理顺序 winsorize(1%,99%) → z-score → 方向控制；权重 / 参数修改先确认 SPEC、研究文档或用户明确要求。
- 回测关注年化、夏普、最大回撤、换手率、IC / ICIR；look-ahead 是第一杀手（复权、静态宇宙、盘中取当日 close 都击中过）。新策略上线前通过 B 模块全部测试 + D 模块至少 D-1 / D-2 / D-6。
- 研究环境 Python 3.11；QMT 策略宿主自 2026-11-03 起已是 **Python 3.12.10**（2026-11-28 实证：两台客户端 `python\__pycache__\_PyContextInfo.cpython-312.pyc` 的 mtime 分别是 2026-11-03 13:24 / 2026-11-21 15:46，均新于同目录 `cpython-36` 副本），产物按 3.12 编写。优先运行改动相关 pytest；本地 miniQMT 验证走 `broker/local_context.py`，不能本地验证的真实下单 / 涨跌停 / 持仓管理再上模拟端。
- QMT 产物构建后验证：文件存在、GBK 编码、首行 `# coding=gbk`、Python 3.12 语法、无 MOCK 残留、无长小数输出；MOCK 只测信号逻辑，测不到集成层 bug。大量 / 跨文件修复后必须跑测试并如实汇报失败。
- 调 `main()` 的测试必须把全部模块级路径常量一起指到临时目录，不能只 patch 根常量；跑完用生产目录前后快照复核零副作用。外部服务用桩模块注入。
- 「成功分支从未执行过」必须在交付前用分支矩阵测试跑一遍；任一替换匹配不到就 AssertionError；告警正文不得写死单一归因。

## 5. QMT 红线 / 下单方式

- **★★★ 交易数据永久保存（最高红线，任何人不得触碰，2026-11-22 诚哥立）**：交易数据是策略证据链与对账的真相源，**只增不删、只追加不改写**。
  - **范围（含但不限于）**：V13 账本 `projects/Project_16_LightGBM股票大师/data/qmt_trade_log.csv`；G2 账本 `D:/QMT_POOL/g2_bridge/g2_trade_log.csv`；G2 成交明细 `D:/QMT_POOL/g2_bridge/state/fills_*.json`；沙箱自闭环账本 `D:/QMT_POOL/g2_sbx_selfcontained/`；计划与执行归档 `data/rebalance_v13/`、`data/rebalance_g2/`（含 `sbx/`）；`data/real/` 下的成交 / 持仓 / 对账 / 前向产物（`paper_forward_*.csv`、`positions_qmt_*.json`、`reconcile_*`、`sold_forward_*` 等）；资金账本 `data/strategy_capital.json`、`D:/QMT_POOL/g2_bridge/g2_strategy_capital.json`；客户端 `userdata/log/` 下的委托回报与成交日志（`XtClient_<date>.log`、`XtClient_FormulaOutput_<date>.log`）；夜间闭环报告 `results/qmt_nightly/`。
  - **禁止**：删除、truncate、覆盖重写、用新文件替换旧文件、`git rm --cached` 取消跟踪、加入 `.gitignore` 排除、批量清理或归档出库、任何以腾空间为由的迁移删除。清理类任务（`workspace_hygiene_check.py`、备份轮转、E 盘/网盘清理等）必须先在代码里显式排除上述路径并加回归。
  - **允许**：只读访问、追加写、复制备份。确需迁移只准「复制 → 校验（行数 + sha256）→ 原件保留在原路径」，禁止先移后删；迁移后旧路径必须仍可读。
  - **事故处置**：误删 / 覆盖 / 损坏按 P0 处理——立即停手并上报诚哥，从备份恢复后核对行数与 sha256；恢复核对通过前不得继续任何写账本动作，也不得让定时链继续跑批。
- 两台模拟客户端简称固定：**主号** `67014907` / `D:\国金QMT交易端模拟` / 跑 P16 V1.3 与 G2，优先优雅重启、动前备份；**沙箱** `70180771` / `D:\QMT交易端模拟` / 纯验证目标，可任意重启 / 升级 / 重置。**主号 / 沙箱都是模拟盘**；**交易版** `D:\国金证券QMT交易端` 是真钱账户。
- **miniQMT 已永久停服务（2026-11-30 诚哥立）**：miniQMT / xtquant 外部通道不再恢复，今后任何工作不得在 miniQMT 的接入、修复、调试、部署、兼容上投入时间；涉及 xtquant 的任务与告警一律按「已知停用」处理，只保留历史证据，不再补跑。
- **交易版绝对禁止触碰**：不启动、不重启、不杀进程、不写 / 不覆盖其目录下任何文件、不读其配置与凭据、不纳入任何扫描或部署脚本。记法：交易版才是真钱账户，一根手指都别碰。任何 `--qmt-dir`、任何按 `ExecutablePath` 过滤进程的脚本都必须显式排除该路径。
- 凭据在 Windows 凭据管理器（主号 `QMT_PROD_67014907`、沙箱 `QMT_TEST_70180771`），禁止写入仓库 / 文档 / 日志。
- 所有 QMT 运行产物必须 GBK 编码、无 BOM、首行 `# coding=gbk`；每个产物硬编码 `BUILD_TAG=YYYYmmdd-HHMMSS`，`init(C)` 与日志输出该标记；改源文件后重新构建，不手工长期维护产物重复逻辑。
- QMT 运行环境为 **Python 3.12.10**（2026-11-28 实证校正，旧的 3.6.8 禁令作废）。f-string、`:=`、`match/case`、`dict[str, ...]`、`str | None` 在 3.12 下均可使用，**不再禁止**。真实风险已从语法层转到内置包层：策略宿主 `bin.x64/python312/Lib/site-packages` 自带 **pandas 3.0.2 / numpy 2.4.4 / pyarrow 23.0.1**，而旧的 `bin.x64/Lib/site-packages` 仍是 py3.6 老包（pandas 0.22 / numpy 1.19，ABI 全 cp36、3.12 无法加载）。产物里凡 `import pandas` / `import numpy` 的写法，必须先确认落在哪一套包上，pandas 3 与 numpy 2 的破坏性改动（`inplace`、`DataFrame.append`、`np.float_` 等）按新版本实测为准。**✅ 构建闸已同步（2026-11-28，`fa10b53`）**：`validate_build.py:31`、`projects/Project_ATR_lowvol/validate_build.py:31`、`projects/Project_20_全天候底仓/build.py:26,47` 的 `ast.parse(..., feature_version=...)` 已全部改为 `(3, 12)`，f-string / 海象 / 新式注解不再被构建期 AssertionError 打回。仅剩 `data/cache/do18.py:329`（缓存脚本）与 `projects/Project_13_529主升浪/research/_py36_compat_scan.py:36`（历史扫描工具）仍写 3.6，二者不在构建链上。
- `passorder()` 是全局函数，不是 `C.passorder()`。账号 ID 必须硬编码；`67014907` 承载 P16 V1.3 / P10 V2，`70180771` 未开通 miniQMT，禁止用外部 xtquant 连它。持票账本必须内嵌 `account_id`，缺失或 mismatch 时自动备份旧档并空仓起步。`circ_mv` 单位万元，30 亿 = 300000；QMT 3.12 宿主自带 `pyarrow 23.0.1`（`bin.x64/python312/Lib/site-packages`），「3.6 无 pyarrow 只能用 CSV」的旧结论作废，但策略进程内 `import pyarrow` 尚未实测，首次改用 parquet 前先跑探针；生产版不得混入 mock / 测试代码。
- QMT 实盘下单一律复用 `broker/qmt_order.py` 防坑版，禁止裸调 `passorder`；委托后必须短轮询反查 order_id，方向用 `m_strOptName`，remark 只作候选优先级不硬过滤。买入 pending 超时必须 300 秒、最多撤单重挂 3 次，不能 30 秒即放弃。卖出风控评估前同步账户全量持仓纳管。
- 策略时间必须用 QMT 行情时间 `C.get_current_time()`，不能读 `datetime.now()`；`C.get_current_time()` 返回 `time.struct_time`。真实下单前必须校验 A 股连续竞价时段 09:30–11:30 / 13:00–14:57，收盘后一律拒绝下单；收盘后「已成」状态不可信。收盘后 handlebar 不再触发，>15:00 的收盘任务永不执行。
- 「账号不可读」不等于「空仓」：xtquant 外部通道 `subscribe()` 非 0 或 `query_stock_asset() is None` 一律 raise 拒绝下单。未登录故障期间外部腿 `[ABORT]` 是 fail-safe，不重试、不换通道。
- 内置策略 `open()` / `os.open` / pathlib / makedirs / rename / remove / append 等文件 IO 在沙箱内一律不可依赖；init 必须做 IO 预检，状态载入 IO 失败必须转被动，严禁「活跃实例 + 状态加载失败 + 持仓=0」盲跑；被动日志标注真实原因，不得一律打「锁被占用」。唯一无保留结论是文件桥彻底出局。
- 内置行情 `get_market_data_ex` 必须用 `stock_code=` 关键字传列表；`get_full_tick` 可用。财务 / 股本口径不可信：`get_finance` 属性不存在，`get_financial_data` 可能全 nan，`FloatVolume` / `get_total_share` / `get_float_caps` 同源且大比例失真，`get_turnover_rate` 返空。接入外部数据源前必须 grep 最近启动日志 `whitelist ip:` 核对对端 IP:PORT；Tushare 虽实测在白名单内，但 2026-10-31 拍板「先不用、仅作备用」。

## 6. QMT 部署、登录与运行态判定

- 明文 GBK 文件写入 `<QMT>\python\<模型名>.py` 会被客户端直接加载执行；默认流程是 `build.py` 构建 → `projects/Project_16_LightGBM股票大师/qmt_autodeploy.py --build <builder> --product <产物> --model <模型名> --qmt-dir <客户端目录>`：校验 GBK / BOM / 首行 / BUILD_TAG → 备份旧模型到客户端目录外 `_deploy_bak/` → 落盘 → `CloseMainWindow` 优雅关闭 → 以 `reboot` 参数重启 `XtItClient.exe` → 轮询 `FormulaOutput` 日志匹配 BUILD_TAG。新模型名仅在客户端界面注册一次；`reboot` 参数必须带；判定只认 `BUILD_TAG=<期望值>`。
- 09:00–15:05 重启闸只拦非沙箱目标；沙箱 `D:\QMT交易端模拟` 全天免闸。路径归一后比较，避免 `D:/x` 与 `D:\x` 失配。只杀 `ExecutablePath` 在 `--qmt-dir` 下的进程。覆盖前必须备份到客户端目录之外。
- 客户端启动失败若见 `initPythonEnv failed:[模块错误] 模块 PythonFormula36.dll 未找到`，判安装不完整，`bin.x64` 缺文件；用官方安装包只补缺不覆盖，再 `XtItClient.exe reboot`。与沙箱 / 权限 / 账号 / 网络无关。
- 登录态一律用 `python scripts/qmt_login_probe.py --verdict --client <目录>` 判定：`EXIT=2` 券商侧未登录、整轮跳过；`EXIT=4` 本机进程不在；`EXIT=5` 触碰交易版路径硬拒绝。端口通不等于服务恢复；重启后旧登录 success 必须按本轮进程启动时间过滤。
- 夜间闭环 PASS 只认 `deploy.result=PASS`（本轮重启后回读期望 `BUILD_TAG`），不认 `verdict=OK`。演练 / `--deploy-dry-run` / `--no-restart` 报告 `dry_run=true`、文件名 `REHEARSAL_*`，不覆盖 `latest.json`。`--no-restart` 只落盘不加载，会造成「盘上 TAG ≠ 运行中代码」；判断新代码是否生效只认当天 `FormulaOutput` 中属于该模型的最后一条 `INIT BUILD_TAG=`，按「模型名.py」精确过滤。现成工具 `check_running_tag.py`。
- 部署互斥锁 `data\schedules\qmt_deploy.lock` 期间，任何会 `Start-Process` 拉起 QMT 客户端的守护 / 脚本必须先查锁；写锁的人自己也查锁，残锁按 40 分钟龄期自动失效。
- 判定类脚本输入路径先 `os.path.normpath` + 去尾分隔符，比较用「目录+尾分隔符」前缀且忽略大小写；宣布「没在跑 / 没启动」前必须有第二生命证据。判定脚本中文输出前 `sys.stdout.reconfigure(errors="replace")`。
- 定时链的「跳过 / 成功」判据必须用最近一次真实运行结论（如 `results/qmt_nightly/latest.json` 的 `deploy.result` / `dry_run` / LastWriteTime），不能用 `*.mark` / `*.done` 等痕迹；演练标记不算成功。

## 7. 实盘执行红线与信号通道

- 长期架构红线（2026-10-29 改写）：下单动作必须在 QMT 内完成；信号可来自本地回环 `127.0.0.1`，不得访问公网、不得写策略侧文件、不得依赖 xtquant。合法形态是全内置自闭环或「外部算 → 回环信号 → 内置执行壳」；文件桥、KV 当入口、外部写策略侧文件、公网信号源、任何绕过 QMT 的下单仍禁止。xtquant 外部进程仅限 P16 V1.3 存量，不作为新策略默认架构。
- 信号 hub 一律单实例监听 58610，按 `/signal/g2`、`/signal/g2sbx`、`/signal/v13` 区分路由，禁止再开 5871x 等新回环端口；客户端连接白名单来自服务端下发，改端口前先 grep 启动日志。hub 必须 `ThreadingHTTPServer(daemon_threads=True)`，避免半开连接卡死所有路由。
- 契约为 `p16.signal.v1`，幂等键 `signal_id=日期+内容 sha8`，跨重启去重以当日委托 remark 为真相源；schema / 日期 / 账号 / 过期 / 字段 / 重复腿 / 空订单任一校验不过一律整单放弃。「没有信号」绝不等于「清仓 / 空仓」。hub 不可达时本轮不下单，每轮只打一行 `[P16SIG][REJECT] 原因`。
- 成交回写必须按 remark 归属：只认 remark 含本策略 `signal_id` 的成交；当日无 remark 一律不上报；有 remark 但不属于本策略只留痕不回写；本轮没拿到信号只留痕不上报。方向优先取 `m_strOptName`。同账号两策略靠 remark 隔离，账号校验挡不住串账。
- 执行壳保留 09:30–11:30 / 13:00–14:57 下单时段闸与各自更严执行窗口（G2 09:50–09:58、V13 09:46–09:56）；盘中任意时刻拿到信号就执行等于与回测脱钩。计划必须在窗口打开前落盘；`v13_plan_daily.py` 落盘时刻晚于窗口起点返回 4 并告警，不静默成功。
- 下单方式：`prType=11` + 让价 0.3%（BUY 基准 ×1.003、SELL ×0.997），实时价优先、计划价兜底，脏 tick / 除权 / 串码偏离护栏回退；`prType=5` 在模拟端等于按当时价挂限价，会挂而不成。重启客户端会重置运行模式，重新部署后必须确认以实盘模式启动策略。
- G2 与 V1.3 的 `--live` 外部腿与执行壳互斥标记分别是 `data/schedules/g2_exec_shell_live` / `v13_exec_shell_live`；标记存在即 external live ABORT。卖腿可卖量不足必须 `TRIM/SKIP` 留痕，不得静默缩量。

## 8. 风控、资金与口径

- 卖出风控优先级高于买入优化；不得为收益 / 命中率绕过风控。全局底线：个股止损 8%、组合最大回撤 15%、最长持有 60 天、单日最大换手 30%。P16 系 V1.3 / G2 / ENS 用更严的 -7% 止损（`qmt_config.STOP_LOSS_PCT=-0.07`），出场顺序 STOP → TP(+15%) → TRAIL(8% 激活 + 保本底线)。
- T 档门控口径必须标注：`t0_close` = 用 T 日自身涨跌判 T、T+1 开盘执行；`t1_open` = 用 T+1 开盘跳空判 T、T+1 开盘执行（实盘镜像）。判门控在实盘有没有用优先 `t1_open`，同一阈值两口径结论可反转。T=0 = 停买，不是清仓；阈值 -1.5 / -1.0 无研究依据但实盘口径轻微正贡献，维持不动，不宜收紧。
- 账户总额约束：各策略 `capital_base` 之和 ≤ 账户实际总资产。仓库权威副本 `D:/QuantLab/config/capital_allocation.yaml` 与校验器实际读取的池副本 `D:/QMT_POOL/config/capital_allocation.yaml` 必须一致；改后跑 `D:/QuantLab/scripts/check_capital_allocation.py` rc=0 才许部署。当前锁定 ATR 低波 10 万 / 黄氏529 10 万 / G2 桥 10 万 / ENS 桥 10 万 / **P16 V1.3 10 万（2026-11-15 补登记）** / **沙箱全内置 G2I 10 万（`p16_g2_selfcontained_sbx`，2026-11-27 补登记，单列计入沙箱前向业绩）** / 全天候 10 万，合计 **70 万** ≤ 1000 万（原 `g2_exec_sandbox` 2 万灰度位于 2026-11-27 退役、整段注释留痕不删）；不释放额度、不抢占他人资金、不纳管他人持仓。同一账号下存在多个可用池时，快照生成器与构建器必须 `--pool` 显式指定（禁止猜池，未指定即 SystemExit 列候选）；构建期由 `_check_pool_capital` 校验 `CAPITAL_SNAP` 与池 `capital_base` 一致，额度错配属红线、中止构建。V1.3 资金池为每日滚动权益、直接作买入预算基数（诚哥 2026-11-15 拍板「预算口径选 A：维持现状」），G2 桥预算基数为固定 10 万（同日 T-20261115-002 重置），两者口径不同、各自独立，详见 `config/capital_allocation.yaml` 与 `docs/reports/G2_预算基数重置_第一批_20261115.md`。
- 计划层与执行层必须共用同一套资金占用校验：生成计划时重算「保留持仓市值（减仓后）+ 本次买入 ≤ 资金池 × deploy_pct」；新增 / 改造任何计划路径，验收用例必须含「存量已超池时不得买入」。T=0（deploy=0）不得做隐性等权清仓。

## 9. 调度、脚本与测试硬规则

- 含中文 `.ps1` 脚本（定时任务用）必须恰好 1 个 UTF-8 BOM；编辑后校验 `n=0; while d[n:n+3]==b'\xef\xbb\xbf': n+=3`，`n//3 == 1`。PowerShell 5.1 对无 BOM 按 ANSI / GBK 解码会吞引号；多重 BOM 也会在 `param(` 处解析崩溃。
- 计划任务注册 / 重建含中文路径用 `Register-ScheduledTask` / `Set-ScheduledTask` + `New-ScheduledTaskAction` 对象方式，禁止 XML / schtasks 拼接；注册后回读 `Actions.Arguments`、`Principal.LogonType`、`RunLevel`。默认 S4U；凡会拉起 / 重启 GUI 客户端的任务必须 Interactive + Highest。`-WindowStyle Hidden` 在本机是假隐藏，Interactive 任务必须经 `D:\Python311\pythonw.exe scripts\run_hidden.py` 启动，退出码透传、stdout 仍进日志、GUI 子进程照常出窗。
- 同一目的任务出现在两层调度时只留一层：先看 Windows 侧最近 N 天 `LastTaskResult` 与产物 mtime 是否真在推进，真在推进的那条留，另一条 disable；不要两边都开指望 parquet / CSV 整文件重写幂等。
- 定时任务 message 必须带模型降级条款：工具超时 / 报错先重试 1 次；重试仍失败且已完成步骤可独立交付则跳过未开始步骤并记 `[MODEL-DEGRADE]`；不重复已完成动作；结束前推人工核对卡。关键任务脚本优先，真实下单任务模型异常发生在下单前宁可不买也不冒险。
- 编辑被计划任务调用的脚本前，先落该任务停机开关，再改、跑回归、删开关、看下一槽日志；没有开关机制的脚本先补第 0 条护栏。
- 大盘风控 T 档已脚本化为 `market_tier.py`，agent 只读脚本输出 tier 作为 `--top` 参数，禁止用其他行情源自行重算 T 值。Qoder 自动化会话 `session-failed` 不等同任务内容错误；关键路径全部压到 Windows 纯脚本层，agent 只做解读 / 报告。
- 研究结论量化报数必须带「模型 + 信号层 / 指标 + 口径」，禁止裸报特征数或年化；上游日志 / CSV / JSON 格式变更必须同步下游解析与 fixture，同时覆盖新旧格式。

## 10. 外部协作与委派

- DE 现役引擎已切到 QD CLI headless + `GLM-5.3-Flash`：唯一执行层 `projects/Project_16_LightGBM股票大师/qd_cli_run.ps1`，版本钉死 `qoderclicn-1.1.80.exe`（1.1.81 `-p` 会 rc=0 假成功）；模型只有 `-m "GLM-5.3-Flash"` 生效；clean_env 清 8 个 QODER_AGENT_SDK_* 变量；验收看产物存在且 >300B，不看 rc。CLI 消耗 Qoder 额度；回退开关 `data/schedules/de_engine_deveco`。
- DE 委派任务书写死允许读取文件清单、输出路径、禁止修改其他文件 / commit / 修改类命令；复核类任务先回报范围。中文 / 长任务书走 UTF-8 文件，不直接命令行传参。同类任务连续失败 2 次即放弃，测试套件必须主控亲写或本地跑测。
- TW 做研究扫描和 HTML 报告，QuantLab 侧独立审核后落盘；TW 结论不保证正确，数字逐项独立复算。双调度器红线：TW 新建定时任务前互查对方已注册清单，`D:/QMT_POOL/` 下文件生成调度唯一 owner = QuantLab schtasks。
- Qoder Desktop Team 监督批准通道已知不稳定；涉及桌面 Agent / 团队模型配置由用户在界面点，助手给对照表即可。

## 11. 文档索引与维护

- 当前权威规则：本文件 + 代码。长事故 / 证据 / 历史正文：`docs/rules/README.md`、`docs/rules/AGENTS历史正文_20261113.md`、`docs/rules/QMT与实盘红线.md`、`docs/rules/项目治理与知识库.md`、`docs/rules/数据因子回测与测试.md`、`docs/rules/文档引用口径.md`。
- 当前看板：`全局控制台.md`；历史归档：`docs/board/DONE_2026Q4.md`、`docs/board/DONE_2026Q3.md`、`docs/board/DONE_陈旧关闭.md`。
- 内容文档与知识卡按主题维护；`_index.yaml` / `_module.yaml` 是索引 / 模块元数据，封存卡目录名与稳定 slug 不因目录改名而改。
- 新模块 / 新主题文档同步登记知识库导航；开工前先查知识中心，收尾时同步 repowiki、看板、commit 与验证结果。
