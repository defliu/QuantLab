# QuantLab Agent 开发指南

本文件适用于 `D:\QuantLab` 下的全部文件。参与本项目开发时，必须优先遵守以下规则。

## 项目定位

- 本项目是 A 股量化研究与实盘框架，覆盖因子研究、回测验证、风控、miniQMT 实盘交易的完整链路。
- `data/` 是数据读取层，采用鸭子类型接口设计（astock parquet / DuckDB 双引擎），财务数据必须 PIT 安全。
- `factors/` 是因子库，因子基类提供 winsorize/zscore/rank_normalize 预处理，引擎负责注册、计算与 IC 评估。
- `strategy/` 是策略库（当前策略逻辑在各项目目录下），未来统一收归此处。
- `broker/` 是券商接口层，含 QMT 单文件策略生成器（`qmt_builder.py`），桥接模块化研究代码与 QMT 单文件需求。
- `projects/` 是策略项目隔离目录，每个策略独立回测、独立配置、独立结果。
- `specs/` 是需求与设计文档目录，可作为需求、设计和验收依据。
- 实盘策略工程资产已收拢至本仓库（评分买入 + 分层卖出风控 + QMT 单文件构建）；`Project_01\research\multi_factor_ic\` 是其 vendored 副本（自包含），QMT 生产部署位为各项目 `build/` 子目录（如 `Project_10\build\strategy_v2.py`、`Project_01\build\strategy_mfic.py`）。

## 知识中心（Knowledge Center）

> 接手本项目或开展任何新任务前，**先查知识中心**：`.qoder/repowiki/` 是本项目的知识沉淀，任何人都可以通过它快速建立全局认知，再进入代码细节。

- **位置**：`.qoder/repowiki/`（Qoder repowiki 自动生成与维护，内容随代码演化）
- **入口**：先读 `zh/content/知识库导航.md`（全库地图），再读 `zh/content/快速开始.md`
- **知识卡**：`knowledge/zh/` 为模块级知识卡（每张固定五篇：概述 / 架构设计 / 技术栈 / 编码规范 / 特殊配置与命令），索引为 `knowledge/zh/_index.yaml`。已覆盖：根项目、数据读取层、因子库与因子引擎、回测引擎、QMT Broker 适配器、策略库、配置集、MCP 服务进程、记忆存储、因子研究与策略审计脚本集，以及 **风控叠加层 `risk/`、LightGBM 模型资产库 `models/`、需求与设计规格 `specs/`、回测框架验证套件 `projects/verification/`、候选策略研究 `research_study/`、Project_04（已淘汰）**；策略项目集 `projects/` 下 Project_01~18 与 ATR 低波各有独立卡
- **内容文档**：`zh/content/` 为体系化文档，含快速开始、术语表、项目概述与系统架构设计（数据层 / 因子框架）、**API 参考（数据层 / 因子与回测 / 配置与券商接口）**、回测引擎核心、**因子研究系统**、实盘交易系统、**风控与资金管理**、**数据源与基础设施**、策略系统、验证与测试、部署与运维、**项目管理**、**最佳实践与案例**
- **使用方式**：人工可直接阅读 Markdown；AI agent 可通过知识检索能力按主题检索，或直接读 `知识库导航.md` + `快速开始.md` 起步
- **维护**：新增模块时在 `knowledge/zh/` 建目录（五张卡 + `_module.yaml`）并在 `_index.yaml` 登记；新增主题文档放 `zh/content/<主题>/` 并在 `知识库导航.md` 登记
- **优先级**：本文件（AGENTS.md）与代码是权威源；知识中心若与代码/本文件冲突，以代码和本文件为准，并更新知识中心或标注差异
- **维护**：开发中如需补充知识，直接在对应模块知识卡或内容文档下编辑（**已封存卡片的增量更新改走 `append`，见下方「证据与口径」条**）；索引文件由 repowiki 自动导出
- **知识库同步收尾（硬规则，2026-09-10 立）**：任务收尾时若涉及 **新模块 / 新定时任务 / 新机制（门禁/回退/部署方式）/ 路径或环境变更 / 策略状态变更**，必须同步更新 `.qoder/repowiki/` 对应知识卡或内容文档（与任务看板硬规则同等地位，不更新=工作没做完）。注意：repowiki 只自动导出 `_index.yaml` 索引，**知识卡正文不会自动沉淀，只能靠收尾时人工写入**——只记 PROJECT_MEMORY 不记 repowiki 会造成「记忆层热、知识库冷」断层（2026-09-10 实测：知识库停在 09-06，四天产出全缺失，含会误导实盘操作的旧机制描述）。
- **证据与口径（硬规则，2026-11-04 立，细则 `specs/repowiki证据与口径规范.md`）**：知识卡里写**口径型数字**（百分比 / 年化 / 夏普 / 回撤 / 胜率 / IC / t 值）必须在同一段落附 `prov` 块（HTML 注释，四字段：`口径`/`来源`/`复算`/`校验`），`校验` 取 `VERIFIED/PARTIAL/UNVERIFIED/STALE` 之一，**默认写 `UNVERIFIED`，独立复算过才升 `VERIFIED`**。改已封存卡片一律走 `D:\Python311\python.exe scripts/repowiki_provenance.py append --card <相对路径> --heading <日期 更新：标题> --body <片段文件>`——**禁止编辑器直改**，工具写入前比 `sha256`，与基线不符即 `[CONFLICT]` 中止且不写任何字节（退出码 3），确需覆盖加 `--allow-drift` 并在 `lock.json` 留 `drift_forced` 痕；生成器新建/大改后先 `seal` 认领再 `append`。收尾自检两条：`lint --cutoff <当天> --strict`（只看新段落，历史段落不追溯）与 `check`（漂移巡检），均退 0 才算知识库收尾完成。**这套机制只保证「有没有交代口径与来源」，不判断数字对不对**——数字正确性仍靠回测复算与审计。
- **全局研究视图**：`研究总览与路线图.md` 一眼看清"以前研究过什么 / 踩过什么坑 / 现在研究什么 / 未来研究什么"；旧项目史料在 `archive/legacy_qmt_strategies/`。
- **未完工作看板（硬规则，2026-08-09 立）**：`全局控制台.md`「三、当前任务看板」是唯一任务看板（TODO/DOING/DONE/陈旧待裁决）。**开工前先读它确认有哪些未完工作；任务新建/完成/阻塞/拍板必须当场更新它，不更新=工作没做完。** 策略级状态同步更新下方「策略项目状态」表。
- **QMT 实盘下单**：一律复用 `broker/qmt_order.py`（防坑版），禁止裸调 `passorder`；规范与踩坑见 `broker/QMT委托买卖防坑指南.md`。
- **项目级记忆（2026-08-25 自 trae_workspace 迁移）**：各策略项目的历史研发记忆（硬约束/工程惯例/经验教训）见项目目录下 `PROJECT_MEMORY.md`，接手项目先读它再读代码。当前已有：`projects/Project_16_LightGBM股票大师/PROJECT_MEMORY.md`；对话级记忆归档见 `archive/_from_trae_workspace_20260825/memory_projects/trae_workspace/`。
- **TRAE 历史会话资产（2026-11-08 立为可检索资产）**：`memory/trae/` 存 2026-08~10 TRAE 时代的会话摘要/主题/经验（本地资产，`memory/` 已 gitignore；`node scripts/export_trae_sessions.mjs` 可重跑归档，TRAE memory 源目录会定期清理，建议定期重跑）。**查「当时为什么这么拍板 / 某坑的结论 / 某参数来历」一律走 `python scripts/trae_memory_search.py -q "<关键词>"`，再用 `--id <session_id>` 展开全文，`--stats` 看资产新鲜度**；禁止把 `index.md` 或 `projects/*.md` 整篇读进上下文（人读纪要达数百 KB）。字段 `--field topic|intent|action|outcome|learned`，`--project/--since/--until/--any/--json/--limit/--width` 可组合；主题摘要由 TRAE 自动生成且多为英文，中文查不到时换英文锚点（TOP_N / F5 / dead code / xtquant / tier ...）。**结论边界（硬）**：这是历史快照不是权威结论，其中数字/口径/状态一律以当前代码、本文件、看板与审计报告为准，引用前必须复核；本资产只补「历史决策上下文」，不替代知识卡与 `PROJECT_MEMORY.md`。**持久化**：`python scripts/trae_memory_digest.py` 重建主题索引（`digest.md`/`digest.json`，机器聚类不是审核结论）；`python scripts/trae_sessions_archive.py --backup` 把整包打成带 sha256 清单的 zip 落到 `archive/trae_sessions/`（不入库），`--verify`/`--restore`/`--freshness` 配套——**换机或 TRAE 源目录清理前必须跑一次 `--backup`**，新机器 `--restore` 即可原样恢复。

## 核心模块认知

- 数据层统一接口：`data/feed.py` 中的 `DataFeed`，分发到 `astock_reader.py` 或 `duckdb_reader.py`。
- 财务数据 PIT 安全：`data/astock_finance_reader.py` 使用 `ann_date`/`f_ann_date` 防止前视偏差。
- 因子基类：`factors/base.py` 中的 `FactorBase`（ABC），因子引擎：`factors/engine.py` 中的 `FactorEngine`。
- 已实现因子：`factors/vwap_volume_corr.py`（GTJA191 因子：-1 * rank(corr(rank(VWAP), rank(volume), 5))）。
- 主力策略评分：`projects/Project_01_多因子IC小盘Alpha/strategy/scoring.py` 中的 `score()`，五因子加权（BP:27%、反转:22.5%、低波:22.5%、ROE:18%、VWAP:10%）。
- QMT 策略生成器：`broker/qmt_builder.py` 中的 `build_qmt_strategy()` 和 `save_strategy()`，输出 GBK 编码单文件。
- 本地验证适配器：`broker/local_context.py` 中的 `LocalContext`，把 C.* 调用映射到本地 xtdata，各项目的 `local_validate.py` import 使用。
- 实盘 Broker（文档级）：`MiniQMTBrokerPro`、`PaperTradingBroker`，含回调、重连、委托监控、状态持久化。
- 验证框架：`projects/verification/` 下 `engine_tests.py`（B-1~B-8）和 `robustness_tests.py`（D-1~D-7）。
- **飞书互通桥（2026-10-09 立）**：`scripts/feishu_bridge/`（`bridge.py` 收发/去重、`listen.py` 常驻监听、`start_feishu_listen.ps1` 守护），让诚哥在飞书里直接和 WorkBuddy AI 双向对话。**调用 lark-cli 一律经 `bridge.py`**（内部清 `OPENCLAW_CLI`/`HERMES_HOME`，否则报 `not bound`，与 P16 `_env_for_cli` 同款）；接收靠 `im.message.receive_v1` **WebSocket 长连接（无需公网 IP）**；守护任务 `QuantLab_FeishuListen_Boot`/`_Guard`；详见该目录 `README.md` 与 repowiki 知识卡。⚠️ `~/.lark-cli/config.json` 与 P16 推送**共用**，任何 `config init`/新建应用前必须先备份。

## 策略项目状态

| 编号 | 名称 | 年化 | 夏普 | 回撤 | 状态 |
|---|---|---|---|---|---|
| 01 | 多因子IC小盘Alpha | 10.1%（全池真实口径） | 0.41 | -24.4% | **已审计（2026-08-01）：幸存者偏差修复后超额仅BP因子+6.1%/年，2024+转负，不建议实盘** |
| 10 | 价值小盘V2（微调版） | **v2.3状态机口径18.0%**（V2a存档16.2%，含风控15.1%；**实盘对齐口径7.5%**） | 0.58 | -29.7% | **模拟盘候选（验证收尾停滞，2026-10-13 复核）**。2026-08-06 v2.3并入：buffer160降换手+退市排雷，超额全期+244.9%、2024+ +50.1%）；CSV管道+计划任务已完成；模拟盘首跑4个P0异常已于2026-08-09全部定性关闭（重复下单3处fix已落地build 20260809-005102+MOCK18/18，额度冲突校验PASS 20万/1000万）；遗留P1：rollback/恢复持仓时未撤活单（下轮修）；MIN_POSITION_PCT=0.6补仓拍板保留；修复版已部署QMT（E:\国金QMT交易端模拟），**2026-08-14 收盘对账 P0 修复**：reconcile 误判已成交买入为「未成交」→撤销持仓→触发补仓尾盘重复建仓，已对齐 6+2「账户 position 唯一真相」加 position 三态兜底 + 对账后补仓保护（build 20260814-151539，MOCK 29/29）；修复版部署 QMT 待 1 交易日模拟盘复跑核对对账日志（核对清单在项目specs/）**。**2026-08-14 实盘执行 P1 修复**：`_rollback_pending` 回滚前先撤 QMT 活单（防次日意外成交）+ 卖出回滚仍跌停/停牌进暂缓队列（build 20260814-210622，MOCK 36/36）**。**2026-08-14 11条优化方向全量实证**（报告 `Project_10\results\优化方向实证结果_20260814.md`）：①修复回测非确定性 bug（risk_state 污染致年化虚高18%→35.7%）；②18.0%是「双月open状态机+双月才查风控」口径，真实每日风控口径约**7.5%**（虚高主因=风控频率-8.3pp，结算频率仅-2.2pp）；③BP因子IC=0.069/ICIR=1.74/胜率81%强因子；④容量上限约1000-2000万（5000万收益减半）；⑤大盘MA200门控回撤-29.7%→-15.8%（代价年化-4.4pp）；⑥证伪：ATR反权/持有期软化/EP混入均负优化；行业cap无影响。**口径链（引用必带标注）**：状态机18.0%（双月open结算+换仓日风控）→ 对照A 15.8%（逐日close）→ **对照B 7.5%（逐日close+每日风控＝实盘真实预期，2024+超额 -44.4%）**；状态机口径 2024+ +50.1% 不可作实盘预期。**2026-08-23 账号迁移**：70180771（旧号 67014907 已废），账号戳 TAG 20260823-223613。**2026-10-13 E1 修复**：生产 QMT 版补齐回测宇宙筛选（30亿流通市值上限/pe_ttm>0/pb>0/质量排雷bps·roe·profit_dedt>0/ST剔除），生产候选池与回测口径对齐率 100%（827/827），构建 TAG 20261013-055319。**复跑核对未留痕**：`specs/模拟盘复跑核对清单_20260817.md` 全框空、仓库无执行结果；本机 D:/QMT_POOL 无 V2 state/log，「运行中」不成立 |
| 02 | 双均线趋势 | — | — | — | 回测中 |
| 03 | PEAD盈余漂移 | -7.8% | — | — | 不推荐 |
| 04 | ML多因子 | -21.4% | — | — | 已淘汰 |
| 05 | 红利低波 | 3.7% | — | -11.3% | 推荐（防御） |
| 06 | 质量小市值 | 4.1% | — | -20.1% | 可选 |
| 07 | 低换手反转 | -6.9% | — | — | 不推荐 |
| 08 | 指数增强 | 0.4% | — | -8.2% | 防御 |
| 09 | 组合策略 | — | — | — | 组合（70%红利+30%小盘） |
| 11 | ETF轮动（均线择时+动量） | +1.19% | 0.16 | -36.8% | **已淘汰（2026-08-09 定论）：7.6年实证跑输基准（仅2020/2025两年盈利），趋势+动量双腿同族已证伪方法，无绝对动量过滤为致命伤；ETF数据管道（astock etf_xtdata）保留复用** |
| 12 | RPS主升浪 | -60.8% | -0.47 | -63.5% | **已证伪归档（2026-08-14 诚哥拍板）：候选池枯竭→持仓集中→单票运气（2020单独跑+95%实为满仓押中002626），全周期PIT -60.8%，与通宵研究一致（趋势选股不可行）；可复用：`strategy/sector_rps.py`板块RPS信号 + 大盘门控 + `candidate_passed_avg_per_day`必检指标；报告 `projects/Project_12_RPS主升浪/results/RPS主升浪回测研究报告_归档结题.md`** |
| 18 | 买卖点信号工具（飞书需求） | — | — | — | **研究结题（2026-08-27）：4 类买点（箱体突破/杯柄/趋势低吸/二次启动）PIT 信号扫描+前向收益评估，均无稳定预测力（命中率<50%、样本外 2015-2018 全转负、gpsj 交叉验证通过）；增强版「信号+大盘门控+板块过滤」16 组合样本外全部转负仍证伪——门控/板块救不活无 alpha 的形态买点；建议仅作"信号提示+人工决策"工具；报告 `projects/Project_18_买卖点信号工具/results/买卖点策略潜力评估报告.md`、`.../买卖点增强版_门控板块_评估报告.md`** |
| 21 | 日内做T（备选T0） | — | — | — | **已归档结题（2026-09-29 诚哥拍板：彻底归档，P12/P18 模式）**：M1 裁决 NO-GO（2026-09-29）——按 `specs\证伪线预注册锁定_20260928.md` + `config\falsification_criteria.yaml`（2026-09-28 锁定，M1 脚本 `research\m1_decision.py` 只读 yaml 判据）聚合 2019-2024 六年 37,686,767 条信号事件 → **0/6 族过线（要求≥3）、合并六族聚类 t=-22.66、扣全成本年化夏普 -9.43、OOS2024 -28.02bps、池级密度 8.47（唯一过线项）**；直接根因 = 判据1全灭（毛期望最高 F2 仅 +11.87bps < 均成本 24.07bps 的一半；**F1 每 stock-day 成对发出 mom/rev×long/short、组内毛收益精确抵消 → 毛 alpha 恒 0**）。低波振幅带（<2.5%，13.7% 事件）净 -1.96bps 无净 alpha → 挂靠拍板已触发。报告 `projects\Project_21_日内做T\results\M1_decision_report_20260929.md`（含证伪归因 §三之二、预注册有效性、单源「仅 astock 分钟线」、静态池 3055 look-ahead 三警示）。**挂靠拍板（2026-09-29 诚哥）：选项②彻底归档**——不挂靠（ATR 低波 / P16 持仓 / 独立底仓三选项关闭）、不再投入；**Phase 2 永不启动**（重开须换口径重新预注册并经诚哥批准）。扫描产物 6 件 parquet 留盘（`*.parquet` 被 gitignore）。方案 `讨论室\立项与研究方案_20260926.md`；编号 19/20 已被占用 |

## 构建与产物

- QMT 策略构建入口：`broker/qmt_builder.py`。
- 产物为 GBK 编码单文件策略，含 `init(C)` → `handlebar(C)` → `exit(C)` 生命周期。
- **每个 QMT 构建产物必须带代码版本标记**：产物内硬编码一个 `BUILD_TAG`（格式 `YYYYmmdd-HHMMSS`），`build.py` 每次构建时自动替换为时间戳，策略初始化 `init(C)` 与每日日志/日终报告里都应输出该标记，便于部署时核对「本地构建版本 = 模拟盘实际运行版本」。缺版本标记的构建视为未完成。
- 研究回测入口：`main.py`，默认运行 Project_01。
- 修改源模块后，应通过构建脚本重新生成产物，不要手工长期维护构建产物中的重复逻辑。

## QMT 红线

- **两台客户端简称（2026-10-28 诚哥定，此后对话/文档/脚本注释统一用这两个词）**：

  | 简称 | 账号 | 客户端目录 | 版本 | 实际加载的策略 | 权限 |
  |---|---|---|---|---|---|
  | **主号** | `67014907`（**模拟账号**） | `D:\国金QMT交易端模拟` | 2.1.33.0（新） | `P16_V13_RISK` + `STRATEGY_P16_G2_SELFCONTAINED` | 可重启/可部署（模拟盘，无真钱风险）；但它是**跑策略的那台**，优先优雅重启、动前先备份 |
  | **沙箱** | `70180771`（**模拟账号**） | `D:\QMT交易端模拟` | 2.1.19.200（旧） | `STRATEGY_P16_G2_SELFCONTAINED`（永远 passive 空转） | **可任意重启/升级/重置**，零介入部署与夜间闭环的验证目标 |
  | **交易版** | （真实交易账号） | `D:\国金证券QMT交易端` | 2.0.8.300（2025-12-29，当前闲置未登录） | 无（不参与本项目任何自动流程） | **★ 绝对禁止触碰**：不启动、不重启、不杀进程、不写/不覆盖其目录下任何文件、不读其配置与凭据、不纳入任何扫描或部署脚本 |

  - 记法：**主号 / 沙箱 都是模拟盘**（诚哥 2026-10-28 明确），怎么动都不涉及真钱；**交易版才是真钱账户，一根手指都别碰**。**不要**按“新旧”称呼账号或客户端，二者方向相反，必混。
  - 动手前的自查：任何脚本的 `--qmt-dir`、任何按 `ExecutablePath` 过滤进程的逻辑，都必须**显式排除** `D:\国金证券QMT交易端`；`qmt_autostart.ps1` 只注册了主号/沙箱两个目录，新增客户端务必先过这一条。
  - 计划任务对应：`QMT_Prod_*` = 主号，`QMT_Sandbox_*` = 沙箱；夜间闭环 `Quant_P16_QMT_NightlyDeploy`（21:10）**只对沙箱**。
  - 凭据在 Windows 凭据管理器：主号 `QMT_PROD_67014907`、沙箱 `QMT_TEST_70180771`（禁写入仓库/文档/日志）。
- 所有 QMT 运行产物必须是 GBK 编码，并且首行必须是 `# coding=gbk`。
- **★★ 2026-10-28 部署方式推翻旧红线：明文文件写入 `<QMT>\python\<模型名>.py` 会被客户端直接加载执行**。旧规则「必须人工经策略编辑器粘贴、python\ 下明文不会被加载」（2026-09-10）**已被实证推翻**——用明文 GBK 探针覆盖已注册模型文件后重启，日志产出 5.6 万行 `[CANARY2]` 输出；且客户端不会把明文重新加密或还原（正常跑完一轮、强杀进程后 md5 均不变）。
  - **默认流程（零介入）**：`build.py` 构建 → `python projects/Project_16_LightGBM股票大师/qmt_autodeploy.py --build <builder> --product <产物> --model <模型名> --qmt-dir <客户端目录>` → 脚本自动校验 GBK/BOM/首行/BUILD_TAG → 备份旧模型到 `_deploy_bak/` → 落盘 → **`CloseMainWindow` 优雅关闭（12s 超时后强杀）** → 以 **`reboot` 参数**重启 `XtItClient.exe` → 轮询 `userdata\log\XtClient_FormulaOutput_<date>.log` 匹配 `BUILD_TAG` → PASS/FAIL。
  - **唯一例外（一次性人工）**：**从未在客户端注册过的新模型名**仍需在界面里创建一次（任意内容的同名策略即可）。注册信息在二进制 `indexConfig\configFormula`（`XTF1`，1.29MB，模型名不以明文编码存放），仅靠往 `config/indexUserConfig.xml` + `indexConfig/formulainitstepsinof` 插入条目**无效**——客户端会打 `configFormula not exist, continue` 后静默跳过，只留一条 `auto run timeout`、零 Python 输出。已注册名字之后所有部署全自动。
  - **必须带 `reboot` 参数启动**：`XtItClient.exe` 不带参数会停在 `Proxy client not logged`，**一个策略都不跑**（10-28 实测）。`auto run timeout` 与 `loadFile [X] parse error` 是每次重启都有的**正常噪声**，不能当失败判据；判定只认 `BUILD_TAG=<期望值>`。
  - **沙箱不拦这条路**：`Foribdden FileIO` 拦的是策略进程内部的 open/read，客户端自身加载器读 `python\*.py` 不经过该拦截——两者必须区分开。
  - **护栏（脚本内置）**：09:00–15:05 拒绝重启（`--force-offhours` 才越过）——**只对非沙箱目标生效**，沙箱 `D:\QMT交易端模拟` 自 2026-10-29 起免闸（见下条「调试与重启口径」）；只杀 `ExecutablePath` 在 `--qmt-dir` 下的进程（绝不误杀另一台客户端）；只接受无 BOM、GBK、首行 `# coding=gbk`、含 `BUILD_TAG` 的产物。**覆盖前必须备份到客户端目录之外**（10-28 事故：探针覆盖后回滚时误删备份，导致该客户端 G2 加密原件丢失）。
  - **夜间全自动闭环（2026-10-28 立，T-20261028-002）**：`projects/Project_16_LightGBM股票大师/qmt_nightly.py`（`loop`=构建→部署→重启→双客户端日志体检→落报告；`scan`=只体检）+ `qmt_nightly_deploy.ps1`（UTF-8 BOM，控制台编码统一，60 天报告清理），由计划任务 **`Quant_P16_QMT_NightlyDeploy`（每日 21:10，**2026-10-29 起 Interactive + Highest**，原 S4U）** 驱动——位置在客户端 20:54 自重启之后、21:20 夸克备份之前。**改 LogonType 的理由**：这条任务会 `CloseMainWindow`/强杀并 `XtItClient.exe reboot` 重启 **GUI 客户端**；S4U 的进程落在 **session 0（无交互桌面）**，而本机两台客户端实测都在 **session 1**——券商登录恢复后若弹登录框/验证码，session 0 里那个客户端没人看得见也点不了。**取舍**：Interactive 要求触发时至少有一个用户登录着桌面（当前 `console Administrator` 常驻），这是「恢复当晚能 PASS」优先于「无人登录也能跑」的自觉选择；21:10 那一轮在 S4U 下 build/落盘/重启本身是成功的（10-28 实测），故这是**预防性**对齐，不是修复已证故障。与 `QMT_Prod_*`/`QMT_Sandbox_*` 自启、`Quant_P16_QMT_NightlyRetry` 的先例一致。报告 `results/qmt_nightly/<戳>.md|json`（已 gitignore）。**演练用 `-Rehearsal`（= `--deploy-dry-run`，只构建+校验，**不落盘、不重启**，报告改名 `REHEARSAL_*` 且不覆盖 `latest.json`），禁用 `--no-restart`**（会把新产物写进 `python\` 却不加载，造成「盘上 TAG ≠ 运行中代码」失真态）。**登录前置闸（2026-10-29 立）**：`qmt_nightly_deploy.ps1` 真实闭环前先问 `scripts/qmt_login_probe.py`，判「未登录」（rc=2）就**整轮跳过**（不 build/不落盘/不重启，退 0 记 `WAIT`）——未登录时 `handlebar` 永不触发，硬跑只会白耗一次客户端重启并产出一条假 FAIL 覆盖 `latest.json`；rc=4（进程不在）不拦，那正是恢复路径。**只重启 `--qmt-dir` 指定客户端，`D:\国金QMT交易端模拟`（67014907）永远只读扫描**；生产端接入部署待拍板。**闭环只部署 G2 一个模型**（2026-10-28 诚哥拍板「Ens 搁置，不部署」，无 ENS 部署腿）。
  - **客户端启动失败判据（2026-10-28 立，T-20261028-004）**：见到 `initPythonEnv failed:[模块错误] 模块 PythonFormula36.dll 未找到，请确认安装包完整` ⇒ **客户端安装不完整**，`bin.x64` 缺文件（当日实测缺 138 个，含 `PythonFormula36.dll`/`python36.dll`/`pythonw.exe`/`icudtl.dat`/`d3dcompiler_47.dll`）。表层症状依次是 `Invalid file descriptor to ICU data received` → `libcef.dll 0x80000003` → `GPU process isn't usable. Goodbye.` → `initPythonEnv failed`，**与沙箱/权限/账号/网络无关，别再往那些方向查**。修复 = 用 7-Zip 解包官方安装包后 `cp -rn <pkg>\bin.x64\. <QMT>\bin.x64\`（只补缺不覆盖），再 `XtItClient.exe reboot` 重启（**单参数即可**，不需要 `--no-sandbox/--disable-gpu`）。**历史错误结论已推翻**：`D:\国金QMT交易端模拟`（2.1.33.0）强杀后起不来**不是**版本特性，重启 OS 也修不好，真因是磁盘文件缺失。健康判据三件套：主窗口标题含账号 + `FormulaOutput` 有新增行 + `initPythonEnv failed` 零命中。**两台客户端自启**由 `scripts/qmt_autostart.ps1` 承担（`QMT_Prod_BootStart` / `QMT_Prod_LogonStart` / `QMT_Sandbox_BootStart` / `QMT_Sandbox_LogonStart`；S4U 开机 + 交互登录两类触发，已在跑则跳过，带 `reboot`）。**⚠️ 2026-10-29 实测：`QMT_Prod_BootStart` / `QMT_Sandbox_BootStart` 两条均为 `Disabled`**（开机不拉起，只有交互登录的 `*_LogonStart` 在生效），是否重开待拍板。凭据存 Windows 凭据管理器（`QMT_PROD_67014907` / `QMT_TEST_70180771`），**禁止写入仓库/文档/日志**。
  - **登录态判据（2026-10-29 立，T-20261029-002；夜间闭环 rc=4 的第一嫌疑）**：部署退出码 **4 = 未出现期望 BUILD_TAG**，最常见根因**不是部署坏了而是客户端没登录券商账号**（未登录时 `handlebar` 永不触发）。**一律用只读探针判定，不要凭日志行数猜**：`python scripts/qmt_login_probe.py [--client <目录>] [--verdict]`（`--verdict` 单行 `LOGGED/EXIT/NODE/TCP/STATE` 供脚本消费；退出码 0 已登录 / 2 未登录 / 4 进程不在 / 5 触碰交易版路径）。日志签名分三种，**处置不同**：①`[LOGIN][RESP] account […] login success` + `[AutoRunStrategy]account:… login success` ⇒ 已登录；②`ErrorID: 200003, ErrorMsg: "超时"`（登录后**正好 120 秒**出现，且 `onSecurityCodeEnabled`/`onDefaultServerParam`/`onGetLoginAdvert`/`onGetPinImage` 四个登录前置 RPC 同时超时）⇒ **TCP 已通、券商 xtservice 应用层不应答**——端口探测会是 `True`，**别把"端口通了"当"服务恢复了"**；③`login status: 1 description: 由于目标计算机积极拒绝` ⇒ 登录节点根本没起。**三条铁律**：(a) 客户端**自己会带已存凭据自动重试**（失败后约 12s 再来一轮），所以「人工去点一次登录」**修不好**这个问题，别再让它当阻塞项；(b) `Proxy client not logged` 每 5 秒刷一条、永远是最新行，只能证明"没登录"，不能用来判"为什么"，也不能当失败判据；(c) 重启过的客户端，上一轮的 `login success` 必须按**本轮进程启动时间**过滤掉，否则会把旧登录态当现状。未登录时**禁止**做 build/落盘/重启（只会白消耗一次重启并产出一条假 FAIL）；自动补跑由 `Quant_P16_QMT_NightlyRetry`（**Interactive + Highest**，需拉 GUI 客户端的任务不能用 S4U，登录窗会藏进 session 0）**两段窗口**（2026-10-29 03:1x 由一段扩成两段，`scripts/fix_qmt_nightly_retry_trigger.ps1` 幂等重建，`-NoDaySlot` 可单独撤掉日间档，实测 `trigCount` 3↔2）：①**夜间 21:30 → 次日 08:45 每 15 分钟**（`-Daily -At 21:30` + `Repetition PT15M/PT11H15M`）；②**日间 08:50 → 20:00 每 30 分钟**（`-Daily -At 08:50` + `PT30M/PT11H10M`；2026-10-29 由 15:15 前移，沙箱免闸后交易日白天恢复登录也能几分钟内出 PASS，不必干等收盘/21:10；20:00 收尾避开客户端 20:54 自重启）。⚠️ 别用 `-Once` 触发器——那样只覆盖注册当天，10-29 00:55 实测踩过），登录一恢复就补跑闭环并落 `qmt_nightly_pass_<date>.mark`；护栏 = 停机开关 `data\schedules\qmt_retry_off` → 当日 PASS mark → 时段闸（**只拦非沙箱目标**，沙箱全天可重启） → **日间槽专属两条**（24h 内已有真实非演练 `deploy=PASS`、日间独立额度 2 次/日走**单独**计数文件 `qmt_nightly_retry_day_<date>.txt`，绝不与夜间 6 次共用，两条都拦在探针之前）→ **夜间每日 ≤6 次重启** → `MultipleInstances=IgnoreNew`（防叠跑二次重启）。**通知只在需要人知道的事件上推飞书卡**（PASS / 单轮补跑 FAIL / 6 次用尽仍 FAIL / 复用已有 OK / 整夜未登录收口卡），`WAIT` 中途不推（防每 15 分钟刷屏）；**补跑 FAIL 卡正文按 `deploy.result` 分级给排障方向**（`拒绝（交易时段）`=等下一槽，不是产物坏；`FAIL（未出 BUILD_TAG）`=疑模型未注册/明文不加载；`FAIL（重启失败）`=缺文件补 `bin.x64`），推送失败只记 `PUSH-FAIL` 不阻断主流程。细节见 spec §10.3/§10.12。
    - **闭环 PASS 判据（硬规则，2026-10-29 立，T-20261029-002）**：夜间闭环成没成**只认 `deploy.result=PASS`（= 本轮重启后回读到期望 `BUILD_TAG`）**，**不认 `verdict=OK`**——`qmt_nightly.py` 的 `verdict` 是三值 `OK/ATTENTION/FAIL`（来自日志体检），`ATTENTION` 时部署其实已成功，按 `verdict=OK` 判会把一轮真成功烧成 6 次白重启 + 假 FAIL 卡。**演练报告绝不参与判定**：`-Rehearsal`/`--deploy-dry-run`/`--no-restart` 走的是「只构建+校验、不落盘不重启」，`deploy.result` 也可能是 `PASS`，因此报告带 `deploy.dry_run=true`、文件名前缀 `REHEARSAL_`、**且不覆盖 `latest.json`**（latest 的语义＝最近一次真实闭环）；补跑侧还要求 `latest.json` 的 `LastWriteTime` 晚于本轮调起时刻（防止闭环中途崩掉时拿上一轮旧报告冒充本轮结论）。回归测试 `projects/Project_16_LightGBM股票大师/_test_nightly_dryrun_guard.py`（11 项）。细节见规格 §10.5③④。
    - **部署互斥锁（硬规则）**：`qmt_nightly_deploy.ps1` 期间写 `data\schedules\qmt_deploy.lock`（结尾删除，被强杀留残锁按 **40 分钟龄期**自动失效）。任何**会 Start-Process 拉起 QMT 客户端**的守护/脚本（现知 `scripts\qmt_watch_login.ps1` 每 10 分钟一次）**必须先查这把锁再动手**——闭环中途本就有几十秒无进程窗口，守护抢在这里拉起就会和闭环自己的 `reboot` 重启撞车，把一次能 PASS 的补跑搞成假失败。细节与证据见 `projects/Project_16_LightGBM股票大师/specs/QMT零介入部署方案_20261028.md` §十。
  - 详细证据与操作手册：`projects/Project_16_LightGBM股票大师/specs/QMT零介入部署方案_20261028.md`（§九 为夜间闭环）。失败方案存档 `deploy_paste_qmt.ps1`（UI 自动化，已被本方案取代）不再使用。
- **调试与重启口径：按客户端分级，不按「模拟/真实」一刀切（2026-10-29 立，主号/沙箱都是模拟账号）**：①**沙箱** `D:\QMT交易端模拟`（70180771）= 纯验证目标（策略永远 passive 空转、不出信号不建仓）⇒ **任何时间可部署/重启**，`qmt_autodeploy.py` 与 `qmt_nightly_retry.ps1` 的 09:00–15:05 闸对它**免闸**（闸只拦非沙箱目标；比较前必须归一路径，`D:/x`、`D:\x`、带尾分隔符必须等价——2026-10-29 回归 `_test_autodeploy_gate.py` G1~G5 就是钉这条，测试先抓到了原样 `-eq` 的失配）；②**主号** `D:\国金QMT交易端模拟`（67014907）虽同样是模拟号，但它跑着 P16 V1.3 / G2 并承担模拟盘复跑与前向验证的**证据链** ⇒ 交易时段重启要显式 `-Force`，且须在日志/报告注明「当日运行连续性被打断」（核对时不能当干净交易日）；③**交易版** `D:\国金证券QMT交易端` 是真钱账户，**永不**进入任何重启选项（helper 内置硬拒绝，路径含该串即 `exit 3`）；④手工调试重启一律走 `scripts/qmt_restart_client.ps1 -Target 沙箱|主号 [-Force] -Reason "..."`：按 `ExecutablePath` 前缀认进程（绝不按名字杀）、先查 `qmt_deploy.lock`（闭环在跑就 SKIP、退 2）、一律带 `reboot` 参数启动、每步落 `data\schedules\qmt_restart_client.log`（退出码 0 已重启 / 2 被锁或需 -Force / 3 路径被拒 / 4 没在跑 / 5 重启失败）。**⚠️ 别把两条规则混起来**：真实下单的时段红线（09:30–11:30 / 13:00–14:57，收盘后一律拒绝下单）与「能不能重启客户端」是**两条独立规则**——免重启闸**不等于**允许在非交易时段下单，也**不等于**收盘后的成交状态可信。
- **★★ 成交回写必须按 remark 归属，绝不整账号扫 deal（2026-10-30 立，串账事故）**：G2 与 V1.3 共用账号 `67014907`、各自 `capital_base` 独立，而 `get_trade_detail_data(acct,'stock','deal')` 返回的是**整个账号当日全部成交**。执行壳早期实现直接把扫到的成交全部 POST 回自己的账本（`FILL?` 分支也上报），于是 **G2 会把 V1.3 的成交写进 `g2_trade_log.csv`，反之亦然** ⇒ 次日计划误以为已建仓/已卖出（正是「次日重复建仓」要防的东西的反面）。**判定口径（照抄自包含版 `_query_deals` 的成熟教训）**：①只认 `remark` 里含**本策略 `signal_id`** 的成交（`remark = "<sid>-<腿号>"`，`sid` 本身带 `g2`/`v13` 前缀）；②当日成交**一条 remark 都没有** ⇒ 无法归属，**一律不上报**（只打一行 WARN），宁可漏记不串账；③有 remark 但不属于本策略 ⇒ 打 `FILL? ...（非本策略，不回写）` 留痕，**绝不回写**；④本轮没拿到信号（`last_sid` 为空，如刚重启）⇒ 只留痕不上报。⑤方向优先取成交对象自带的 `m_strOptName`（含中文"买入"/"卖出"，AGENTS 实盘红线），取不到才退回本轮下过的腿方向。⑥hub 侧还有一道账号校验：`/report` 的 `account_id` 与路由账号不符返回 `403 account_mismatch`——**但同账号两策略过不了这道闸，所以 remark 归属才是唯一防线**。回归 `_test_exec_shell.py` T10a~T10f（含「他人成交不上报」「混合批次只报本策略」「无 remark 不上报」「无 sid 不上报」「重复扫描只报一次」）。**另**：`build_p16_g2_exec.py --route` 早期嵌在 `if port:` 里，单独传 `--route v13` **静默不生效**、产物回落 `/signal`（= G2 计划），而同账号下 `plan_legs` 的账号校验会通过 ⇒ 拿 G2 的计划下 V1.3 的单；已改为 route 与 port 独立生效，回归 `_test_exec_builder_route.py`（13 项，含「三条路由互不相同」）。
- **外部模型 → QMT 内执行：回环 HTTP 信号通道（2026-10-29 立，方案 `projects/Project_16_LightGBM股票大师/specs/外部信号→QMT执行通道方案_20261029.md`）**：内置侧 `get_finance` 不存在、`get_financial_data` 全 nan、`FloatVolume` 18/20 只失真 ⇒ **21f 信号内产在数据面走不通**；而内置策略**文件 IO 全封**（读必拒）⇒ 文件桥不可复活。故定：**模型/特征/组合权重留在外部（3.11 + `D:/astock` + LightGBM），QMT 内置只当执行壳**，信号经 `127.0.0.1` 回环 HTTP 送入（网络位已验证全开，`requests`/urllib 均可用）。落地五件：`qmt_signal_hub.py`（外部只读转发 `rebalance_g2_<date>.json`，绑回环、非当天计划拒发）、`qmt_signal_mirror.py`（主号计划→沙箱计划：换账号/资金并按比例缩放股数，缩成 0 的腿丢弃留因）、`scripts/qmt_signal_hub.ps1`（`-Mode Start|Stop|Status`，两实例 58610 主号 / 58611 沙箱，幂等，`Stop` 只杀命令行含 `qmt_signal_hub.py`+`--port` 的进程，⚠️「进程已不存在」要算成功否则 Stop 恒返 2；**用系统 `D:\Python311\python.exe` 直跑，不用 `envs\miniqmt` 那个 venv**——hub/mirror 只用标准库、与 miniQMT/xtquant 无关（那个名字是历史遗留），且该 venv 的 python 是 wrapper 会再拉子进程；**启动必须用 `Win32_Process.Create` 而不是 `Start-Process`**：后者起的子进程被任务 job 收编，任务会一直「运行中」（`LastTaskResult=0x41301`），30 分钟执行上限一到把 hub 一起杀掉）、`scripts/register_qmt_signal_hub_task.ps1`（`Quant_P16_SignalHub_Start` 09:15 / `_Stop` 15:10，S4U+Highest、`-Unregister` 可撤）、`g2_signal_client.py`（3.6 语法，`fetch/validate/already_applied/describe`，可 vendored 进单文件产物）、`_test_signal_channel.py`（26 项离线回归）。**巡检已按新链路重写（2026-10-29，2026-10-30 改单端口多路由）**：`check_bridge_heartbeat.py`（任务 `Quant_P16_Heartbeat_Alarm`，交易日 09:30–15:10 每 30 分钟）不再读 `D:/QMT_POOL/*/state/heart_*.json`（文件桥 10-15 起作废、那些文件再没人写，旧版每天必报「心跳超时 112 万秒」的结构性假警），改为查：**hub 58610 是否在听且 `/health` 里 g2/g2sbx/v13 三路由各自 ok → 各执行壳今天有无 `[P16SIG][EXEC] INIT` → 09:45 后计划文件是否生成 → 窗口内是否出现 `PLAN` 行**；**ENS 明确标注下线、不当故障报**。告警文案带排障方向（未听→起 hub；路由无信号→看计划日期；无 INIT→策略未启动；无计划→看 09:36/09:42/09:40 任务）。**⚠️ 2026-10-30 修的两个坑**：①**端口漂移**——hub 收成单实例 58610 后，三个报告脚本（心跳/午间/盘后）仍硬编码 58710/58711/58712，**每天固定推三条「hub 未监听」假警**（14:00 实测：三端口全报未监听，而 `/health` 三路由其实全 ok）；现统一走 `HUB_PORT=58610` + `/health` 路由解析，回归 `_test_reports_port.py`（22 项）。②**日志串读**——`XtClient_FormulaOutput_*.log` 是**各策略混写的一个文件**，旧版不按模型过滤 ⇒ 心跳巡检里任一策略起来就全判「已加载」（「策略未启动」永不触发）、午间/盘后里 V13 面板把 G2 的成交算成自己的；现一律按「模型名.py」精确匹配。③**hub 单线程会被半开连接卡死**——`HTTPServer` 只有一个线程，QMT 执行壳每 3 秒轮询，一旦留下 `CLOSE_WAIT`/`FIN_WAIT_2` 半开连接，整个 hub 对**所有**路由失去响应（实测 `/health` 8 秒超时无返回，巡检据此误判「未监听」）；已改 `ThreadingHTTPServer`（`daemon_threads=True`），实测响应 3ms。④**`.ps1` 三重 BOM**——`360f130` 把 `qmt_signal_hub.ps1` 写成 `EF BB BF` × 3，PowerShell 5.1 在 `param(` 处解析崩溃（`CommandNotFoundException: param`），**`Quant_P16_SignalHub_Start` 自 12:37 起每次启动都失败**（当天 hub 是手工起的）。**编辑含中文 .ps1 后必须校验 BOM 恰好 1 个**，见下条。**硬规则**：契约为 `p16.signal.v1`，幂等键 `signal_id=日期+内容 sha8`、跨重启去重以**当日委托 remark** 为真相源；任一校验不过（schema/日期/账号/过期>600s/字段非法/重复腿/**空订单**）一律**整单放弃**，**「没有信号」绝不等于「清仓/空仓」**；hub 不可达 ⇒ 本轮不下单、每轮只打一行 `[P16SIG][REJECT] 原因`，不抛异常不刷屏。执行壳必须在 `handlebar` 内做 ≥5s 轮询节流 + ≤2s 超时，并保留 09:30–11:30 / 13:00–14:57 下单时段闸；**更严的是执行窗口 09:50–09:58**（照抄 G2 既有口径 `SIGNAL_HM`/`SIGNAL_DEADLINE_HM`，回测按开盘价）——盘中任意时刻拿到信号就执行＝与回测脱钩，2026-10-29 已修。**同票双买已拍板允许**（两策略各有 capital_base 与账本，对账按账号+策略分开）；**但 G2 的两条下单腿互斥**：`rebalance_g2.py --live`（xtquant，09:50 TRAE / 10:07 guard）与执行壳 `passorder` 同时开＝同一计划下两遍单 ⇒ `rebalance_g2.py` 的 `--live` 分支已加接管闸（标记文件 `data/schedules/g2_exec_shell_live` 存在即 `[ABORT]`，dry-run 不受影响），切执行壳时先建标记、回退时删标记；卖腿可卖量不足必须打 `TRIM/SKIP` 留痕，**不得静默缩量**（那是账户竞争，不是信号错误）。**双账号拓扑**：主号 67014907 = 生产（V1.3 xtquant 09:45 + G2 执行壳 09:50，各 10 万）；沙箱 70180771 = 执行壳灰度（同一产物、端口 58611、2 万、不计前向业绩）。V1.3 只能放主号（沙箱未开通 miniQMT）；不要为「隔离两个策略」拆账号——隔离已由账本+capital_base 实现，账号只用于生产/灰度分离。**红线已于 2026-10-29 拍板改写**为「下单必须在 QMT 内完成，信号可来自本地回环、不得出公网、不得写策略侧文件、不依赖 xtquant」（见「长期架构红线」条的 10-29 修订）。
- **执行壳已上主号（2026-10-29 10:1x）**：`STRATEGY_P16_G2_EXEC` 以 **live（`DRY_RUN=False`）** 部署在 `D:\国金QMT交易端模拟`，`BUILD_TAG=20261029-101141`，并已建互斥标记 `data/schedules/g2_exec_shell_live` （Qoder 09:50 任务只报计划、`rebalance_g2.py --live` 直接 ABORT）。**执行窗口 09:50–09:58**，故当日起实际下单从下一交易日 09:50 开始。
  - **两个实测坑**：①`C.get_current_time()` 返回的是 **`time.struct_time`**（没有 `.year` 属性），早期实现按字符串切 `[8:12]` 得到 `'uct_'` → `int()` 抛 `ValueError`，**handlebar 每轮异常、永不执行**；现按 `tm_year/tm_mon/tm_mday` 取 QMT 行情时间，脏值退回本机时间并 WARN 一次。②`qmt_autodeploy.wait_for_tag` 曾把 fallback 摘录当命中缓冲跨轮复用 ⇒ **无 TAG 也报 PASS（假 PASS）**，2026-10-29 已修并加回归 `_test_autodeploy_tag.py`；**部署 PASS 必须能在日志里搜到 `BUILD_TAG=<tag>` 才算数**。
  - **下单方式（2026-10-29 实测收敛）**：`prType=5`（最新价）在模拟端**等于按当时价挂限价单**，价格一走就长期「已报」不成交（603529 挂 19.04 不动）。已改为 **`prType=11` + 让价 0.3%**（BUY `计划价×1.003`、SELL `×0.997`），并在每个 tick 扫 `deal` 打 `[P16SIG][EXEC] FILL code vol@px`。**首单成交实证**：11:07 `ORDER prtype=11 px=19.26` → `FILL 603529.SH 300@19.100`（成交价低于计划价，无追高）。
  - **运行模式坑**：客户端的「运行模式（模拟/实盘）」是**启动策略时选的**，**重启客户端会重置回模拟**——所以「重新部署（含重启）」之后必须重新以实盘启动策略，否则订单只在客户端内部模拟、不进柜台（实测 10:46 那笔即如此）。**改代码但不想重置模式**时：用 `qmt_autodeploy.py --no-restart` 只落盘，再在界面停止/以实盘启动策略加载新代码。
  - **★★ 「盘上 TAG ≠ 运行中代码」是 `--no-restart` 的固有失真态，判定运行态一律只认日志 INIT 行（2026-10-30 立，审计误判事故）**：`--no-restart` 把新产物写进 `<QMT>\python\` 但**不加载**，于是盘上 `BUILD_TAG` 是新的、日志里跑的仍是旧的。2026-10-30 一份审计据此把「3 个产物 TAG 一致」判为部署 PASS，而 `FormulaOutput` 的 `INIT BUILD_TAG=` 实际是 `20261029-195335`（G2）/`20261030-094150`（V13）——**策略当天根本没加载新版，且 10:09 后主号策略处于停止态**。**铁律**：①判断「新代码是否生效」只认当天 `XtClient_FormulaOutput_<date>.log` 里**属于该模型**的最后一条 `INIT BUILD_TAG=`；②`python\` 下文件的 `BUILD_TAG`/mtime **只能证明「盘上是什么」，不能证明「正在跑什么」**；③日志是各策略混写的，必须按「模型名.py」精确过滤（`.py` 收尾，防 `_G2_EXEC` 吃掉 `_G2_EXEC_SBX`）。**现成工具** `projects/Project_16_LightGBM股票大师/check_running_tag.py`（逐模型输出 `OK/STALE/NOT_RUNNING/NO_DISK/FORBIDDEN`，退出码 1 = 有不一致；交易版路径硬拒绝），已挂进 `p16_close_report.py` 的「【运行态 TAG】」段，盘后自动报。回归 `_test_running_tag.py`（13 项）。**用 `--no-restart` 落盘后必须显式重载策略**（界面停止→以实盘启动），否则等于没部署。
  - **⚠️ xtquant 通道在 2.1.33 上已不可用**：`bin.x64` 不再自带 `XtMiniQmt.exe`、无 mini 服务进程，`xt_exec.connect()` 返回 `rc=-1（userdata_mini）` ⇒ **V1.3 / G2 的 xtquant 外部腿在 2.1.33 上无法下单**（2026-10-29 两笔换仓 guard 均因此失败、当日零委托）。G2 已改走内置执行壳；**V1.3 已于 2026-10-29 19:47 同样改走执行壳**：`STRATEGY_P16_V13_EXEC`（账号 67014907、10 万、路由 **58610/signal/v13**、窗口 **09:46–09:56**、live），计划由 `v13_plan_daily.py`（工作日 **09:42**：market_tier → `rebalance_daily --plan-only`）产出到 `data/rebalance_v13/<date>.plan.json`。**互斥标记** `data/schedules/v13_exec_shell_live`：存在即 `rebalance_daily.py --live` 打印 `[ABORT] 执行壳已接管…` 并退出、`rebalance_daily_guard.ps1` 整轮跳过、Qoder 09:38 任务只做复核报告不下单。回退：删标记 + 重新部署 DRY/恢复 xtquant 腿。**时序硬约束（2026-10-30 立）**：计划必须在执行壳窗口**打开之前**落盘，否则执行壳每轮只打「非执行窗口/订单为空」⇒ 当日必然零成交。故上游 `Quant_P16_V13_Selection_0936`（09:36）→ `Quant_P16_V13_PlanOnly_0936`（**触发已改 09:42**，名字里的 0936 是历史遗留）→ 窗口 09:46，余量 4 分钟（实测脚本全程 ~6 秒）。`v13_plan_daily.py` 收尾**自检**：落盘时刻 ≥ `EXEC_HM_START` 就返回 **4** 并推告警「本轮必然零成交」，**不静默成功**——2026-10-30 事故形态正是「计划 12:15 落盘、窗口早过」（该任务当天 12:13 才注册，09:36 那次触发根本不存在；`de_health_20261030.md` 把它归因为「被 quant_daily_update 拖延」是错的，已核任务文件 mtime=12:13:28）。回归 `_test_v13_plan_timing.py`（9 项）。
- **盘后复盘同口径改造（2026-10-29）**：`Quant_P16_DE_Report_Close`（每日 16:50）由 DE/LLM 改为 `p16_close_report.py`：链路（hub/INIT）＋**计划 vs 成交**（✘◐✔，只统计到 15:10，之后的窗口外 SKIP 与取信号失败是设计行为不计入）＋**对账**（读当天 `reconcile_g2` / `reconcile_g2_ens` / `reconcile` / `sync_deals` 产物，报 fills/pending/孤儿/issues）＋持仓不推测（以客户端为准）。产物 `data/schedules/p16_close_<date>.md` + `p16_close.log` + 飞书卡 `[QD]`。
- **午间复盘已改为脚本口径（2026-10-29）**：`Quant_P16_DE_Report_Midday`（每日 12:00）不再由 DE/LLM 读一堆作废数据源（文件桥 cfg 账本、`heart_*.json`、10-16 旧持仓快照）拼报告——那些结论长期是「ENS 遗留 -17%、V13 心跳 112 万秒」的陈旧噪声。现改跑 `p16_midday_report.py`：**只报可验证事实**——hub 三端口是否在听（09:15–15:10 之外不判）→ 各执行壳当天 INIT → **计划腿 vs 日志 ORDER/FILL 对齐**（✘/◐/✔ 标记）→ 缺失项进「需关注」；**持仓不做推测**，明写「外部无可用持仓源、以客户端为准」。正文落 `data/schedules/p16_midday_<date>.md`、一行摘要落 `p16_midday.log`、推飞书带 `[QD]`。
- **★★ QMT 客户端有连接白名单监控：策略连不在名单里的回环端口会被主动停掉（2026-10-30 实证）**：客户端内置 `python_anti_plugin_monitor`，策略进程连到白名单外的 IP:PORT 即判 `illegal ip` 并 `try stop` 该策略；**表现就是「策略明明启动了、过一会又变停止」**（`FormulaOutput` 里那句 `KeyboardInterrupt: 策略被手动停止` 是客户端注入的终止信号，不是人点的）。**排查口诀**：`grep "illegal ip" <QMT>\userdata\log\XtClient_<date>.log` —— 命中即监控杀，没命中才是别的原因。**白名单**由客户端启动时自己收集（日志 `[monitor] whitelist fixed, size 79` / `whitelist ip: ...`），只含 lua 配置的服务端口：本机可用的是 **58610**（58600 被 XtItClient 自身占用，58611/58612 **不在名单、实测会被杀**）。**因此信号 hub 一律单实例监听 58610、按路径区分策略**（`/signal/g2`、`/signal/g2sbx`、`/signal/v13`），**禁止**再为「多策略隔离」开 5871x 之类的新回环端口。改端口前先 grep 白名单确认。
  - **★ 2026-10-31 实测订正：白名单不只回环端口，Tushare API 也在名单内**。`[monitor] whitelist ip:` 全量（两台客户端一致；来源是服务端 `updateIPWhitelist ... from server!`，本地 `config/broker.ini` 里没有）含 **`60.205.198.20:80` / `8.140.225.26:80` / `8.140.225.26:443`**——正是 `api.tushare.pro` 的两个 A 记录。内置策略实测（沙箱，借用已注册模型承载）：DNS 解析两 IP、TCP 80/443 全通、`http://api.tushare.pro` 与按 IP 直连（Host 头）及 `https://api.tushare.pro` 三种方式 POST `trade_cal` **全部 `status=200 code=0 rows=31`**，3 秒后策略仍存活，日志零 `illegal ip`。⇒ **Tushare 可以在 QMT 内置 Python 内直连**（`requests 2.24.0` 可用）。但白名单是服务端下发的、IP 会变：**接入任何外部数据源前先 grep 最近一次启动日志 `whitelist ip:` 核对对端 IP:PORT，别假设「外网都通」**（反例：baidu 也不在名单却在 10-26 探针里通了 ⇒ 监控对公网目的地的实际执行强度未定，白名单是加分项不是充分条件）。探针源码 `broker/qmt_tushare_probe.py` + `broker/build_qmt_tushare_probe.py`（token 构建时注入、产物落 `%TEMP%` 不入库）；**未找到 Tushare 专项公告**，结论以客户端日志 + 实测为准。**诚哥 2026-10-31 拍板：先不用、仅作备用数据通道**——不启动 G2 内迁/特征对齐探针，现网 hub + 执行壳不变。
- **含中文的 `.ps1` 脚本（定时任务用）必须带 UTF-8 BOM**：Windows PowerShell 5.1 对无 BOM 文件按 ANSI/GBK 解码 → 中文变乱码 → 字符串引号被吞 → 级联「意外的标记」解析错误；**每次编辑含中文的 .ps1 后必须校验 BOM 仍在**（教训 T-20260903-015：编辑工具改写时丢 BOM，导致 run_scheduled.ps1 在 powershell.exe 下解析崩溃，09-14 周训将依赖此规则）。**⚠️ 2026-10-30 补：判据是「BOM 恰好 1 个」而不是「有 BOM」**——`360f130` 把 `qmt_signal_hub.ps1` 写成 `EF BB BF` × **3**，PowerShell 5.1 在 `param(` 处解析崩溃（`CommandNotFoundException: param`），`Quant_P16_SignalHub_Start` 自 12:37 起每次启动都静默失败（当天 hub 是手工起的，任务日志里看不出异常）。校验代码：`n=0; while d[n:n+3]==b'\xef\xbb\xbf': n+=3`，`n//3` 必须等于 1。
- **★ 测耗时时不得用真实 `--plan-only`/`--live` 入口（2026-10-30 实测踩到）**：为量 `rebalance_daily --plan-only` 的耗时，直接对**当天日期**跑了一次，结果把 `data/rebalance_v13/20261030.plan.json` 从 3 腿覆盖成 `orders: []`（720→313 字节）——盘中/盘后都可能发生，事后要靠 git 才恢复得回来（该文件被 git 跟踪，`git checkout --` 可还原）。**规矩**：①量耗时用 `--date <历史日期>` 或临时目录 + 桩脚本（`_test_v13_plan_timing.py` 就是这么做的）；②确需跑真入口时先备份当天计划；③跑完必须核对 `data/rebalance_*/` 下当天文件未被改写（`git status` 看有没有 M）。
- **互斥锁必须「写锁的人自己也查锁」，且残锁必须能自动失效（2026-10-29 T-20261029-002 ⓘ 立）**：定时任务里 `data/schedules/*.lock` 类部署锁常见写法是「开头无条件写、结尾删」，只给旁路观察者读，写者自己不查 ⇒ 同一脚本被两个触发器（如 21:10 主任务 + 21:30 起每 15 分钟补跑）并发调起时，两边都认为自己持锁，各自执行「关进程→重启/写产物→覆盖 latest」，交接抖动足以把一次本可成功的运行搞成假 FAIL。正确写法：写锁前先判「锁存在 + 龄期 < 失效阈值 + 锁内 PID 仍存活」三条同时成立则整轮跳过（记 SKIP、退 0、**不消耗别人的锁**）；任一不成立则记 `LOCK-STALE` 后接管。**第一约束是「残锁绝不能永久堵死定时链」**（脚本被强杀一定留残锁）——误跳过代价是这一轮没干活，死锁代价是以后每轮都不干。参照实现 `projects/Project_16_LightGBM股票大师/qmt_nightly_deploy.ps1`。
- **判定类脚本的「方向性结论」必须有第二证据，输入路径必须先归一（2026-10-29 T-20261029-002 ⓙ 立）**：探针输出的退出码如果被下游当成**排障方向**（如 QMT 登录探针 `EXIT=2=券商侧 / 4=本机没启动`），就不能只靠一种证据下结论——`ExecutablePath`/注册表/WMI 这类系统接口的路径**永远是反斜杠**，调用方传 `D:/xxx` 时原样 `StartsWith` 会静默匹配不到，把「在跑」报成「进程不在」，一上午就会去查一条根本不存在的故障。两条红线：①外部输入的路径串先 `os.path.normpath` + 去尾分隔符，比较用「目录+尾分隔符」前缀且忽略大小写（防 `D:\X` 吃掉 `D:\X2`）；②宣布「没在跑/没启动」前必须找一个**独立的生命证据**兜底（QMT 用主日志 mtime：90 秒内写过即判「在跑未登录」`rc=2`，真没跑才 `rc=4`）。**误报方向比漏报贵**：漏报只让定时链多等一轮，误报会改变人的动作。另：判定脚本 `print` 中文状态串前先 `sys.stdout.reconfigure(errors="replace")`——一个 GBK 放不下的字符抛 `UnicodeEncodeError` 会让定时任务连日志都拿不到。参照实现 `scripts/qmt_login_probe.py`，回归 `scripts/_test_login_probe_path.py`（8/8）。
- **定时链的「跳过 / 成功」判据必须用事实，不能用痕迹（2026-10-29 T-20261029-002 ⓚ 立）**：`*.mark`、`*.done`、日志里某行是否存在，这类**痕迹**只记录「哪天写过 / 曾经发生过」，不记录「最近一次的结果」。把它们当跳过条件，会出现「昨天 16:xx 手工成功留下标记，昨晚真跑其实 FAIL ⇒ 白天该补的那一轮被永久误拦」这类静默漏修。正确写法是去读**最近一次真实运行的结论**（本项目即 `results/qmt_nightly/latest.json` 的 `deploy.result` + `dry_run` + `LastWriteTime`），并按需带龄期上限。同理：**演练/试跑产生的标记不能算成功**（`dry_run=true` 一律排除）。参照实现 `qmt_nightly_retry.ps1` §1b 护栏，回归 `_test_nightly_retry_branches.py` C18/C19。
- **编辑被计划任务调用的脚本前，先落该任务的停机开关（2026-10-29 实测踩到）**：schtasks 窗口可能正好落在编辑中途——本轮 03:01:32 那一槽就是在 `qmt_nightly_retry.ps1` 改到一半时触发的（走 WAIT 分支零副作用是运气，换个时段就是拿半编辑脚本去真部署）。流程：**建开关文件（本项目 `data/schedules/qmt_retry_off`）→ 改 → 跑回归 → 删开关 → 看一眼日志确认下一槽正常**；没有开关机制的脚本应先给它的第 0 条护栏加上开关。
- **计划任务注册规范（2026-09-21 立，T-20260921-001/002）**：①注册/重建含中文路径的 schtasks 一律用 `Register-ScheduledTask`/`Set-ScheduledTask` + `New-ScheduledTaskAction` 对象方式，**禁止 XML/schtasks 命令行拼接**（中文路径会 UTF-8→Latin-1 乱码写入任务定义，Intraday_Review 因此静默停摆 3 个交易日）；注册后必须回读 `Actions.Arguments` 核对实际存储值。②LogonType 一律 **S4U**（`New-ScheduledTaskPrincipal -LogonType S4U`），禁止 Interactive（每 30 分钟在桌面弹 PowerShell 窗口）；全部 39 个 Quant* 任务已切换，xtquant 在 S4U session 0 连 miniQMT 实测可用。**③例外（2026-10-29 立）：凡「会拉起/重启 GUI 客户端」的任务必须 Interactive + Highest**——S4U 进程落在 session 0，GUI 客户端的登录框/验证码在那个会话里无人可见可点（本机两台 QMT 客户端实测均运行在 session 1）。已按此改的：`QMT_Prod_LogonStart`/`QMT_Sandbox_LogonStart`、`QMT_WatchLogin_10min`、`Quant_P16_QMT_NightlyRetry`、`Quant_P16_QMT_NightlyDeploy`（2026-10-29 由 S4U 改）。**仍为 S4U 的只剩两条开机自启**（`QMT_Prod_BootStart`/`QMT_Sandbox_BootStart`，且当前均 `Disabled`）——开机时还没有交互会话，S4U 是唯一选择；若将来重开这两条，需接受「开机拉起的那份客户端落在 session 0、需人登录桌面后才能处理登录框」，或在 `*_LogonStart` 里补一次重启把客户端挪回 session 1。改后仍要回读 `Principal.LogonType` 与 `Actions.Arguments` 两项。
- **`-WindowStyle Hidden` 在本机是假隐藏，Interactive 任务必须经 `scripts\run_hidden.py` 启动（2026-10-30 立，T-20261030-001）**：Win11 把控制台委派给 Windows Terminal，**它忽略 `powershell.exe -WindowStyle Hidden`**——实测同一条命令加与不加该参数都会弹出一个可见的「管理员: Windows PowerShell」窗口（枚举 `IsWindowVisible` 句柄 1 vs 1）。所以「任务设了 Hidden 就不再弹窗」是错觉，`QMT_WatchLogin_10min` 每 10 分钟、`Quant_P16_QMT_NightlyRetry` 每 15/30 分钟都会在桌面上闪一下。**正确做法**：任务 `Execute` 改为 `D:\Python311\pythonw.exe`，参数 `"D:\QuantLab\scripts\run_hidden.py" --log "<日志>" -- "<真实命令>" "<arg>"...`。原理：`pythonw.exe` 是 GUI 子系统进程、自身不占控制台，子进程用 `CREATE_NO_WINDOW(0x08000000)` 起，全程零可见窗口；且**退出码透传**（任务 `LastTaskResult` 仍等于子脚本的 rc）、**stdout 仍进 `--log`**（5MB 滚动）、**中文路径无需转义**（argv 直传，不经 shell）。**GUI 子进程不受影响**：`CREATE_NO_WINDOW` 只抑制控制台分配，`XtItClient.exe` 这类 GUI 客户端照常出窗（tkinter 探针已验证），因此 `qmt_autostart.ps1` 经它拉起客户端仍然可见。**不要退回 vbs/wscript 方案**（`WshShell.Run(cmd,0)` 虽然也无窗口，但 `wscript` 的 argv 会被 shell 再次切词，带引号/空格的命令会被截断，实测 `cmd.exe /c "python -c print(...)"` 丢参）。落地：`scripts\hide_interactive_tasks.ps1`（幂等重建 5 条 Interactive 任务并回读校验 exec/args/LogonType/RunLevel）、`scripts\run_hidden.py`（启动器）、回归 `scripts/_test_run_hidden.py`（H1~H4 零窗口/退出码/日志/GUI 仍可见 + T0~T4 五条任务确实走启动器、仍是 Interactive+Highest、无 `-WindowStyle` 残留、hub 不再 spawn `cmd.exe`）。**信号 hub 同理**：`qmt_signal_hub.ps1` 曾用 `cmd.exe /c` + `Win32_Process.Create` 起 3 个常驻 hub，等于从 09:15 到 15:10 桌面一直挂 3 个黑窗口；现改经 `pythonw + run_hidden.py` 起（**仍用 `Win32_Process.Create`，不能换 `Start-Process`**——后者起的子进程会被任务 job 收编，任务一直「运行中」直到 30 分钟上限被 TERMINATE）。
- QMT 运行环境按 Python 3.6.8 兼容处理。
- 禁止在 QMT 运行产物或会被合并进产物的代码中使用 Python 3.6 不支持的语法，包括但不限于：
  - `dict[str, ...]`
  - `list[str]`
  - `str | None`
  - `:=`
  - `match/case`
  - f-string
- `passorder()` 是全局函数，不是 `C.passorder()`。
- 账号 ID 必须硬编码，**双账号并存（2026-08-25 用户确认，各跑各的策略，禁止混用）**：
  - `67014907`（旧国金QMT账号，**仍在用**）：① Project_16 LightGBM 策略（V1.3，miniQMT/xtquant 委托，见 `projects/Project_16_LightGBM股票大师/qmt_config.py` 的 `ACCOUNT_ID`）；② Project_10 价值小盘V2（**2026-10 起迁至此号**，QMT 端自包含单文件，账号见 `config/value_smallcap_v2_config.yaml` 的 `account_id='67014907'`）。两策略各有独立 `capital_base` 与持票账本（state 文件内嵌 `account_id`），互不纳管。
  - `70180771`（新国金QMT模拟账号）：纯 QMT 端执行 ATR低波 / 黄氏529 / G2 / 融合 / 全天候等策略，见 `config/*.yaml` 与资金池文件。**此号未开通 miniQMT（xtquant）功能，禁止用 external Python + xtquant 连它**——2026-10-22 实测：`trader.connect()` 返回 0，但 `subscribe()` 返回 -1，`query_stock_asset()` 返回 None，持仓/委托/成交全为空（不是链路故障，是账号未授权 miniQMT 通道）。该号策略一律走 QMT 客户端内置策略引擎 + `D:/QMT_POOL/` 文件桥，不要重复排查或尝试外部 Python 连接。
  - 哪个策略用哪个号必须严格对应；引用错号会废单。此前「67014907 已停用」的说法已推翻，Project_16 的 build/脚本引用 `67014907` 属正常，不是废单。
- **持票账本（holdings/state 文件）必须内嵌 `account_id` 戳**；加载时若 `account_id` 字段缺失或与当前策略 `ACCOUNT_ID` 不匹配，必须自动备份旧档（重命名为 `.bak_acct_<旧戳>_<时间戳>`）并空仓起步（fail-safe），严禁拿错账号的账本交易（T-20260823-004）。
- `C.get_market_data_ex` 缺少财务字段，PE/PB/circ_mv 必须来自预生成 CSV。
- QMT Python 3.6.8 无 pyarrow，不能读 parquet，数据源用 CSV。
- `circ_mv` 单位是万元，30 亿 = 300000（万元单位）。
- 生产版不得混入 mock 或测试代码。
- 涉及真实下单、卖出重试、跌停暂缓队列的改动必须格外保守。

### 实盘执行红线（自实盘工程教训迁移）

- `passorder()` 是异步接口，**正常返回 0/None，不是订单号**；拿真实订单号必须反查 `get_trade_detail_data(acct, 'STOCK', 'order')`。
- 委托后即时反查会撞 QMT 约 100ms 的 order_id 分配延迟 → 必须短轮询（`*_LOOKUP_RETRIES`/`INTERVAL`）等待，反查失败会静默断链：不登记 pending → 成交回写/撤单/市价重试全不触发。
- 订单反查过滤：remark 只能作候选优先级信号，**不能硬过滤**；硬条件只留 code/volume/status/direction/time 五条 AND，唯一候选即使 remark 空也返回。
- 判订单方向用 `m_strOptName`（含中文"买入"/"卖出"），不要用未实测的 `m_nDirection` 等字段。
- 卖出风控评估前必须同步账户全量持仓纳管（孤儿持仓 = 账户有票但持仓文件没记录 → 止损/止盈永不触发）。
- 策略时间必须用 QMT 行情时间（`C.get_current_time()`），**不能读 `datetime.now()`**（设备 CMOS 时钟可能错乱）；相对计时用 `time.time()` 不受影响。
- **真实下单前必须校验「当前是否在 A 股连续竞价时段」**（09:30–11:30 / 13:00–14:57），**收盘后一律拒绝下单**（T-20261023-001，2026-10-23 血的教训）：2026-10-22 **15:18 收盘后**用外部 xtquant 清仓 28 只，QMT 模拟端照样返回 `status=56 / traded_volume=全量`，**看起来全部成交**；但**次日 08:52 账户"复活"了 20 只**（成本价/入场日仍是原值，期间无开盘、无买入委托）→ **收盘后委托的「已成」状态不可信，不等于柜台真实记账**。落地：`projects/Project_10_价值小盘V2/v2_liquidation.py` 新增 `_in_trading_session()` + `--force-offhours` 逃生阀，非时段默认 `exit 2`；所有真实下单脚本（V1.3/G2/ENS 换仓、清仓工具）都应有同类时段闸。
- 收盘（15:00）后 handlebar 不再触发，>15:00 的收盘任务永不执行；"启动时执行一次"的任务放 init 末尾，两者用标志联动防重复。
- QMT 模拟端 `get_trade_detail_data` 只保留当日 deal/order，隔日查不到 → 每日导出 CSV 到 `D:/QMT_POOL/` 是刚需。
- QMT 内置 Python 不保证有第三方包（如 pyyaml），import 必须 try/except fallback；重装/换设备后必看 `XtClient_FormulaOutput_*.log` 确认初始化完成。
- 策略必须自包含：config 读取不得依赖 `__file__`，读不到要有完整 `_DEFAULT_CONFIG` fallback。
- 详细清单见 `全局复利与踩坑日志.md` 的 QMT 相关章节。
- **买入 pending 超时必须重试，不可即刻放弃**：进入 pending 后，超时从 30 秒延长至 300 秒 (5 分钟)，最多重试 3 次（撤单→重新 passorder→更新 pending time/retry→继续跟踪）；3 次重试（约 15 分钟）仍不成交才打印「pending放弃」彻底放弃。禁止出现「30 秒超时即撤单删 pending、永不补单」的写法（2026-08-25 浙能电力案例已证痛点）。
- **「账号不可读」≠「空仓」——xtquant 外部通道下单前必须校验账号可读（2026-10-29 T-20261029-003 立）**：客户端**未登录/登录超时**时 `connect()` 可能仍返回 0，而 `subscribe(account)` 返回 **-1**、`query_stock_asset()` 返回 **None**、持仓/委托/成交查询**全空**（账号 `70180771` 未开通 miniQMT 时实测就是这个签名，未登录时同形）。此时任何「按账户持仓对账/补仓/换仓」的写法都会把「查不到」读成「没有持仓」→ **全量重买 = 重复下单**（与「状态加载失败 + 持仓=0 盲跑」同族）。落地规范：外部下单脚本的连接函数必须对 `subscribe()` 返回码与 `query_stock_asset() is None` **一律 raise 拒绝下单**（不得 `... if asset else 0.0` 兜底继续跑），错误文案明说「属不可读而非空仓」；参照实现 `projects/Project_16_LightGBM股票大师/rebalance_daily.py` 的 `_connect()`。券商登录故障期间这条是每日盘前的第一道闸。**未登录故障期间的盘前排障口径（2026-10-29 02:2x 对明早 09:00–10:15 逐条清点，spec §10.10）**：看到 `[ABORT] 连接失败` / `连接 miniQMT 失败` / exit=1 / 「未下任何单」，那是 fail-safe 在正常工作、账户没被动过，**不要去 debug 脚本**；先跑 `scripts/qmt_login_probe.py --verdict --client <目录>`（**路径必须反斜杠**，见「判定类脚本必须有第二证据」条）读 `EXIT`——`2`=券商侧继续等自动补跑，`4`=客户端真没起（查 `QMT_Prod_LogonStart` / `QMT_Sandbox_LogonStart` 与 `initPythonEnv failed` 判据）。结构性安全的前提是「所有外部 xtquant 腿都先过 `connect()`，未登录时这步就返回非 0」，G2/ENS 另有一层：持仓口径取自成交账本 CSV 而非 `query_stock_positions`。

### ★★★ QMT 策略模式长期架构红线（2026-10-15 诚哥拍板；2026-10-19 修订：xtquant 外部通道解禁，最高优先级）

- **拍板原文**：「QMT 以后只能采用内置 Python、且交易信号完全在 QMT 系统内部产生、不与外部环境进行任何交互的策略模式」。
- **★★ 2026-10-29 修订（诚哥拍板「3 个都跑」，红线改写为「执行内、信号近」）**：把「信号必须在 QMT 内产生」改为 **「下单动作必须在 QMT 内完成；信号可来自本地回环（`127.0.0.1`），但不得访问公网、不得写策略侧文件、不得依赖 xtquant」**。**依据（全部实测）**：①内置侧拿不到干净特征源——`get_finance` 属性不存在、`get_financial_data` 七字段全 `nan`、`FloatVolume` 20 只样本 18 只偏 1.6%~100%、`get_turnover_rate` 返空 → **21f 信号内产在数据面走不通**；②内置 `open()` 一律 `Foribdden FileIO` → 文件桥不可复活；③回环网络全开且已验证（`127.0.0.1`、HTTP、`requests 2.24.0`）。**新口径下的合法形态（两条并存）**：(a) **全内置自闭环**（数据面够用时优先，方案B 不变）；(b) **外部算 → 回环信号 → 内置执行**（数据面不够时使用，落地见 `projects/Project_16_LightGBM股票大师/specs/外部信号→QMT执行通道方案_20261029.md`，实现 `qmt_signal_hub.py` + `strategy_p16_g2_exec.py`）。**仍禁止**：文件桥（`cmd/`+`state/`）、KV 当入口、外部写策略侧文件、公网信号源、以及**任何绕过 QMT 的下单**（原「xtquant 外部进程」解禁仅限 V1.3 存量，见下条）。
- **⚠️ 2026-10-19 修订（诚哥拍板：先不管红线、恢复 V1.3）——「xtquant 外部进程」解禁**：**存量 P16 V1.3 继续走 miniQMT/xtquant 外部下单**（`projects/Project_16_LightGBM股票大师/qmt_config.py`：`QMT_PATH=D:\国金QMT交易端模拟` / `USERDATA=userdata_mini` / `ACCOUNT_ID=67014907`；换仓 `rebalance_daily.py --live`，10:05 兜底 `rebalance_daily_guard.ps1`）。**依据**：①券商收紧的是 **QMT 内置 Python** 的 `m_nPythonOpFile` / `m_nPythonConnectNet` 两位，**xtquant 外部进程跑在 QMT 之外、不受该开关约束**；②2026-10-19 交易日实测外部会话正常（`onConnected quant session ... connected`、`onQueryStockPositions query positions found 30`、`account [67014907] subscribe`）；③V1.3 换仓管道 10-19 实测健康（10:05 兜底正常执行 live、`executed_live=true`）。**边界（仍禁止）**：①**QMT 内置策略**侧红线不变（内置文件IO 仍被沙箱拒 → 内置策略仍须自闭环零文件）；②新策略**不得**以 xtquant 外部进程为默认架构（优先内置自闭环）；③xtquant 通道**仅限 V1.3 现役策略**的换仓/风控使用，不得据此新增其他外部下单策略。
- **背景**：券商 10-08《内置 Python 策略功能调整》通知 + 服务端 10-13 20:53 收紧 `m_nPythonOpFile`（文件IO）/ `m_nPythonConnectNet`（外部网络）两位权限（灰度提前生效，10-23 全量 deadline）；客服确认「行业普遍趋势、无豁免」。自 10-15 起此为**长期架构约束**（非临时故障应对）——即使未来权限位恢复，新策略也不得再走被关闭的路线。
- **⚠️ 实测校正与终局（10-18 初测 → 10-26 定论）：`m_nPythonConnectNet` 从未生效/下发，网络全通**（回环/`127.0.0.1:58600`/外网 DNS 全 OK，10-26 更扩展到 HTTP/HTTPS/`requests`/`ssl`）；**10-15 那份「两位权限同时收紧」的字段级定论已被推翻**——拦截不在权限位层，而在客户端定制 `python36.dll` 的 C 层（详见上条「机制归因修正」）。**10-23 deadline 已过（2026-10-24 复盘）：本机两台国金客户端（2.1.19.200，deadline 后二进制未升级）策略照常运行——STRATEGY_V2 / P16_V13_RISK / G2 信号内产版均 passive=False、委托正常成交、零 Foribdden**。但行业面在收口（华鑫 10-30 关 miniQMT、国金 8-21 已通知存量 miniQMT 移除、迅投社区 10-23 后部分券商网络全断），**网络路线仍不得作为长期方案**；状态通道优先级 = **sqlite（已验证跨重启，首选）> KV（仅小数据）**。10-18 轮各条旧推测的逐项校正见研究报告 §6.1。
- **全部关闭的路线（禁止再投资/再新增）**：
  1. **文件桥模式**（`cmd/`+`state/` 读写，G2/ENS 现役架构）——策略进程读写任何 D:/QMT_POOL 文件均属「与外部环境交互」，`_read_json`/`_atomic_write_json` 消费 cmd、回写 heart/fills/positions/asset 全部废止；
  2. ~~**xtquant 外部进程**（miniQMT 外部 Python 下单，P16 V1.3 现役架构）——交易信号在 QMT 外部进程产生，违反「信号完全在 QMT 内部产生」~~ **← 2026-10-19 已解禁（见上方修订条款）：P16 V1.3 继续使用此通道，不再属禁止路线；但新策略不得以此为默认架构**；
  3. **申请豁免/白名单**（方案A）——客服已确认无豁免，`m_pythonWhiteList` 字段存在但不可用；
  4. **绕过沙箱**（方案C）——不推荐且违反本红线。
- **QMT 内置策略的两种合法模式**：**(B) 全自闭环**（数据面够用时优先，DE 方案 `specs/QMT沙箱自闭环改造方案_20261015.md`）与 **(C) 执行壳**（数据面不够时用，2026-10-29 立，见上方红线修订）。二者共用同一套纪律：策略=QMT 内置 Python 单文件（部署走 `qmt_autodeploy.py` 自动落盘+重启，2026-10-28 起；新模型名需先注册一次），**风控、执行、状态全部留在内置侧**——(B) 行情用 `C.get_market_data_ex`/`C.get_full_tick`（QMT 内部 API，不属外部交互）；(C) 只从 `127.0.0.1` 取「组合结论」，**绝不取原始行情/财务数据自己算**（那等于把数据面难题搬回来）。状态三层模型 L1 会话内存（全局变量）/ L2 账户即账本（`get_trade_detail_data` position/order/deal，唯一跨重启状态源）/ L3 期初账本快照（源码硬编码字面量，粘贴时更新）；跨重启去重=sid+init 扫当日 order 反查 remark 重建水位（(C) 的 remark 即 `signal_id-腿序号`）；监控=策略 `print` → FormulaOutput 日志 → 沙箱外 schtasks 旁路读日志推飞书（**策略进程零外部交互**，旁路在 QMT 外属独立观察者不违规）。
- **改造顺序（四步全部已完成，2026-10-18 复核）**：V13（纯风控自闭环，S）**✅ build 20261016-020830** → V2（快照内嵌+期初账本，M-L）**✅ build 20261016-075943**（另有 10-16 盘中 P0 对账缺陷修复版 20261016-150143）→ G2/ENS 纯风控版（S）**✅ build 20261016-083453 / 085414** → **G2/ENS 信号内产版（L）✅ 已上线**（原「需重训内置可算特征版 LightGBM」已完成：B21 k=1500 dump 纯 Python 树 + 21 特征内置计算模块；产物 **BUILD_TAG=20261017-235317 / 235319**）。**2026-10-18 23:3x 日志实测**：`d:\QMT交易端模拟` 上 G2 与 ENS 均以 `mode=自闭环信号内产(零文件)` 运行、`passive=False`、`pending=0`、positions=1、零 `Foribdden` ⇒ **信号内产版确已人工粘贴部署并在跑**（比 10-17 看板登记的「⏳待人工粘贴」更新一步）。降级预案（维持风控版/换线性评分卡）未启用；**ENS 臂去留仍待拍板**（T-20261017-004 策略级回测：G2 臂年化 +18.8% vs ENS 臂 +5.1%，建议仅上 G2 臂）。
- **遗留处置**：改造完成前，现役文件桥策略（G2/ENS）在沙箱下转被动属**预期行为**（宁可不交易也不违规交互）；`D:/QMT_POOL/` 下存量 cmd/state 文件仅作历史证据与外部监控旁路数据源，策略侧不再读写。

### QMT 文件 IO 沙箱红线（Foribdden FileIO，2026-10-15 立）

- **现象**：QMT 定制 `python36.dll` 在客户端处于受限模式时，策略 Python 打开**已存在**文件（读或写）一律抛 `PermissionError: Foribdden FileIO`（读回为 `ForBidden File Read`；**日志实际拼写为单 b 双 d「Foribdden」，非 Foribidden**，字符串内置于 `bin.x64\python36.dll`）；**新建文件也不可靠**（10-18 上午可写、同日下午起即被拒，读回一律被拒）——见下条 10-20 复测。
- **⚠️ 2026-10-20 探针复测（`d:\QMT交易端模拟` 70180771，08:52:30 跑 `QMT_SANDBOX_PROBE.py` 20261018-01，被客户端重载 `KeyboardInterrupt` 中断）**：`makedirs` / `listdir` / `stat` **OK**；**读任何文件一律 FAIL**（读 `D:/QMT_POOL` 已有文件、读 `C:/Windows/win.ini` 全 `PermissionError: Foribdden FileIO`）；**新建文件+写也 FAIL**；TCP 段 **回环自测 OK + 连 `127.0.0.1:58600` OK**（网络位当天仍未下发；外网 DNS 那项在跑之前被中断，当日未复测）。**结论：内置策略的文件 IO 一律不可依赖（读必拒、写时开时拒）→ 任何文件桥在沙箱内无解**；唯一不占文件位也不占网络位的候选通道仍是 `save_py_key`/`get_py_key`（走券商后台服务），但 **v2 探针（20261018-03，7 项 KV 深测）至今未人工粘贴运行 → KV 生死未定**，未验证前不得当作既定方案。
- **★★★ 2026-10-26 沙箱能力矩阵已摸清，2026-10-27 行情 API 补测收口（探针 v4.6 `20261027-03`，AUTO 全 9 段 **55 OK / 25 FAIL**，多轮一致）——细节全部下沉到研究报告，此处只留结论**：
  - **权威报告（唯一事实源）**：`projects/Project_16_LightGBM股票大师/specs/QMT沙箱能力全量探针研究报告_20261026.md`（能力矩阵 / 踩坑清单 / 跨重启证据 / `C` API 清单 / 复现方法 / 遗留事项）。**引用任何探针数据前先读它，勿凭记忆引用。**
  - **✅ 可用通道（按推荐优先级）**：①**网络全开**（回环/`127.0.0.1:58600`/外网 DNS/HTTP/HTTPS/`requests 2.24.0`/`ssl` 全通）；②**子进程全开**（`subprocess.run`/`os.system`/`os.popen` 均 OK）；③**sqlite 文件库**（走自身 C 层 IO，**绕过 `Forbidden fileIO`，已验跨进程重启持久**，唯一可承担中量状态持久化的通道）；④**KV `save_py_key`/`get_py_key`**（全局函数非 `C` 方法；返回值 `(value, rc, msg)` 首元素才是值；**仅限小数据，1MB 起静默丢**）；⑤win32 层（`winreg`/`ctypes`）；⑥第三方库丰富（requests/numpy/pandas/scipy/sklearn/yaml/zmq/redis/talib，缺 pyarrow/websocket/pymysql/h5py）；⑦**内置行情 API（2026-10-27 11:07 实证收口）**——`get_market_data_ex` + `get_full_tick` 实调均返回真实行情（000001.SZ rows=5 last_close=11.49 / 600000.SH rows=5 last_close=9.78，K 线与 tick 交叉一致）→ **「内置自算信号」前提成立**。
  - **⚠️ 数据面 API 分层结论（2026-10-27 14:11 v4.7 实跑，PROBE_TAG `20261027-04`，国金客户端；权威报告 `specs/QMT沙箱能力全量探针研究报告_20261026.md` §10.10）**：
    - **✅ 可用**：`get_market_data_ex`（`none` / `front_ratio` 均可用，**数据日期到 20261027，比本地 astock 新 2 个交易日**；`volume`=手、`amount`=元）；`get_stock_list_in_sector`（8/8：hs_a 5225 / hs300 300 / zz500 500 / sz50 50 / star 618 / chinext 1412；**只给成分，无行业分类**）。
    - **⚠️ 可调但口径不可信**：`get_instrument_detail.FloatVolume/TotalVolume`、`get_total_share`、`get_float_caps` 三者同源——20 只样本中仅 **2 只**（600036.SH 精确 / 600519.SH 0.49%）在 1% 内，**18 只 FloatVolume 偏差 1.6%~100%（603529.SH/688981.SH 返回 0）**；`get_total_share` 口径是 **A 股股本（不含 H 股）**（如 601318 返 108.33 亿 vs astock 181.08 亿）；**`get_float_caps` 返回的是流通股本(股)，不是流通市值**（与 `FloatVolume` 逐只同值，命名陷阱，不得当 `circ_mv` 用）。价格字段（`PreClose`/`TradingDay`）是当日最新，只有股本陈旧。
    - **❌ 不可用**：`get_finance`（`'__main__.ContextInfo' object has no attribute 'get_finance'`——`_PyContextInfo.py` 包装器有、底层 C context 没有）；`get_turnover_rate`（批量返空表 `[0,0]`）；`get_turn_over_rate`（单票返 `nan`）。
    - **⚠️ API 可用但无数据**：`get_financial_data` 7 个字段全部 `438×1`、值全 `nan`（字段名有效、形状正常）→ 归「**本地财务数据包未下载**」，先去客户端补包再重跑，**不判死**。
    - **对 21f 内产引擎的直接影响**：`float_share` → `true_turnover` → 污染 `turn_ma5` / `turnover_rank` / `log_mv` 三个特征 → 即使打开 `SIGNAL_ENABLED` 信号也带偏。**这是维持 `SIGNAL_ENABLED=False` 的第二条实证理由**（第一条：F2/F5/F6 拿不到）。
    - **复权口径本轮未判定**（3 日窗口内无除权票，两边比值都≈1.0，测试无效）；**探针今后一律盘后跑**（本轮 14:11 盘中执行，当日日线是未收盘值，同日两次调用 volume/close 有微小漂移）。
  - **❌ 不可用**：`open`/`os.open`/pathlib/makedirs/rename/remove/append/相对路径全 `Forbidden fileIO`（**只有 `listdir`/`stat` 可用**）；`tempfile.NamedTemporaryFile` **挂死**；`pickle`/`mmap` 随 open 一起拒。
  - **⚠️ 三条落地约束（不阻断使用，2026-10-27 诚哥拍板「先不降级」）**：①**HTTP(S) 断网时须能按内置行情 API 降级**（网络路线不作单点依赖；**行情 API 已实证可用（2026-10-27），降级路径成立**）；②**`subprocess` 已证「能启动+拿到 stdout」，外部进程写文件待补测**；③**sqlite 证据均在 `_isolate()` daemon 线程内取得，主线程直调待补测**——落地要么补测、要么继续用 `_isolate()` 包一层。**已知缺口（行情 API 两项已于 2026-10-27 11:07 实证收口，剩余按优先级）**：实盘上下文交易 API（`passorder`/`get_trade_detail_data`/`get_current_time`）、HTTP POST/飞书 webhook、sqlite 主线程/并发/崩溃恢复。**行情 API 正确姿势**：`get_market_data_ex` 必须用 `stock_code=` 关键字传股票列表（**首位参数是 `fields`**，位置传参会绑错位 → 返回空 dict 且无异常）；`set_universe` 非必需（返回 None，G2 生产不调用）。
  - **⚠️ 运行时版本（2026-10-28 复核订正：国金 2.1.33.0 内置 Python 仍是 3.6；官方 10-16 公告「内置 Python 升到 3.12，2.1.32 及以上版本支持」在国金这版未兑现）——原写「`bin.x64\python36.dll` ver 3.6.8、全盘只有 `PythonFormula36.dll`」的路径是错的**：那是**老客户端 `D:\QMT交易端模拟`（2.1.19.200）**的布局（`python36.dll` 4,170,240B/2022-12-22 + `pythonw.exe`）；**国金 2.1.33.0 的 `bin.x64\`（236 条目）内没有任何 `python*.dll`**，三台客户端也都已不存在 `PythonFormula36.dll`，国金的解释器宿主未定位（pid 10136 模块表无 python dll 却在跑策略）。**3.6 的可靠证据改这四条**：①`python\__pycache__\_PyContextInfo.cpython-36.pyc`（国金，mtime 10-26 09:33:24 = 该客户端进程启动同刻）；②`config\qsci\api\python\` 只有 `Python-2.7.api`/`Python-3.6.api`；③携带 site-packages 的 wheel ABI **全 cp36**（xtquant 的 pyd 只到 cp311、无 cp312）；④stdlib 无 `dataclasses`/`zoneinfo`/`tomllib`、仍有 `lib2to3`。另 10-26 18:50 探针在 2.1.33 上自报 `py=3.6.8`。**⚠️ 2026-10-29 02:3x 局部订正**：「三台客户端都已不存在 `PythonFormula36.dll`」对**沙箱**已失效——沙箱 10-28 21:05 覆盖安装到 2.1.33.0 后 `bin.x64\` 里 `PythonFormula36.dll`(7,240,056B) 与 `PythonFormula312.dll`(7,043,448B) **同时存在**（mtime 均为 2026-10-24 16:59 = 安装包内时间戳，**不是** 21:05 ⇒ 判断「备份/升级改了什么」不能靠 mtime，只能靠目录集合对比），`python36.dll`(4,170,240B) 也仍在；但 `bin.x64\Lib\site-packages\` **两台同为 236 条目、wheel/egg-info 全 py3.6** ⇒ 3.12 宿主只是随包装了二进制，**没有任何 3.12 包集**，因此**不得**因「沙箱有 PythonFormula312.dll」放松 3.6 语法禁令（产物还要在同账号的国金 2.1.33.0 上跑，红线取交集）。**⑤内置 xtquant（同一公告的另一半）本机已铺未起**：`bin.x64\Lib\site-packages\xtquant\` 存在，但 `broker.ini` 的 `pythonworker=57500`/`pythonbroker=60500` 均未 LISTENING。→ **Python 3.6 语法禁令继续有效**（禁 f-string / 海象 / match / 新式类型注解），别因「QMT 升级了」就放松。
  - **唯一无保留的结论 = 「文件桥彻底出局」**（可直接据此废弃 `_read_json`/`_atomic_write_json`），不受上述不确定性影响。
  - **探针编写铁律**：不得一次跑全量（单项中止会吞掉整轮结果）→ 必须 `SEGMENT` 分段 + 每行 `sys.stdout.flush()` + 高危项 `_isolate()` 隔离并放最后；`print` 是批量 flush 的，崩溃时缓冲区全丢，故高危项执行前必须先打印 `>> about to run: xxx`。
  - **两台客户端强度不同**（`D:\国金QMT交易端模拟` 比 `D:\QMT交易端模拟` 更严：前者连新建都拒、`open.__module__` 已不可见，后者 `module=io` 且新建可写）→ **任何「某通道可行」的结论必须标注是哪台客户端测的**。
- **⚠️ 机制归因修正（2026-10-26 探针实证，重要）：文件 IO 拦截是「客户端本地 C 层拦截」，不是「服务端下发权限位」**。证据：`XtClient_20261026.log` 全天 **13 处** `doRun` 行均 `m_bAllowOpenFile:1`（`:0` 零处）、4 处 `setPyFileIOAccess nAuthValue : 1`（登录侧也判定为允许），同客户端同日的 `open`/`os.open`/pathlib 却全 `Forbidden fileIO`；网络位亦未收紧。→ ①别再把「等服务端权限位下发/恢复」当恢复路径；②沙箱由**本地客户端进程**决定（重装/升级/重启改变行为，两台客户端强度不同即此故）；③恢复只能重启客户端进程。这也解释了 10-23 deadline 已过而策略仍照常运行（服务端从未对模拟端下发收紧）。详见研究报告 §3.6。
- **⚠️ 判定标准修正（2026-10-24，10-23 deadline 后实证）**：`XtClient_Formula_*.log` 的 `python open file: <path>` 行**不再能单独作为沙箱生效标志**——10-20 起两台客户端每天出现 2-4 条该行（全为引擎加载 site-packages：`pyparsing.py`/`matplotlibrc`，开盘与 20:54 自重启后各一对），同期策略运行完全正常（passive=False、委托成交、无任何 Foribdden）。**可靠判定改为**：①看被代理路径是否为策略自身数据文件；②看策略侧是否实际抛 `Foribdden FileIO`；③看 `[init]`/`[hb]` 持仓是否归零回退默认值。三者同时命中才判受限模式。
- **症状识别**：`strategy_log_*.txt` 当日零写入、`[hb] 持仓=0 现金=<本金默认值>`（state 读失败回退默认）、锁/状态/遥测写读全被拒、`[init]` 持仓=0 但账户实际有票——**恢复方法：重启 QMT 客户端并确认交易账号登录成功后重载策略**（不可只重载策略，客户端进程不死沙箱不解除）。
- **代码红线（所有 QMT 策略 init 必须）**：①IO 预检——锁通过后探测「已存在 state 文件可读 + log 文件可追加」，任一被拒即转被动 fail-safe 并大声打印疑似沙箱提示；②状态载入 IO 失败必须转被动，**严禁「活跃实例 + 状态加载失败 + 持仓=0」盲跑**（会误判全空 → 换仓/补仓全量重买 = 重复下单，10-14 白天旧 build 实证形态）；③读路径异常禁止 `except: pass` 静默吞掉（ENOENT 静默、其余显式打印）；④被动实例日志必须标注真实原因（锁竞争/IO 预检失败/状态载入失败），不得一律打「锁被占用」误导诊断。参照实现：`projects/Project_10_价值小盘V2/strategy_v2.py` 的 `_io_preflight()`（build 20261015-085137）。

### 资金分配红线

- 国金QMT账号 `70180771`（新模拟账号）下多策略共存，每个策略锁定独立「虚拟子账户」本金（`capital_base`），只能动自己 ledger 的票和自己的额度，**绝不抢占他人资金、绝不纳管/卖出他人持仓**。另一账号 `67014907`（旧号，miniQMT/自包含）承载 Project_16 V1.3 与 Project_10 价值小盘V2 两个策略（各有独立 `capital_base` 与持票账本，互不纳管），独立管理。
- **账户总额约束（硬）**：`Σ 各策略 capital_base ≤ 账户实际总资产`。仓库内权威副本 `D:/QuantLab/config/capital_allocation.yaml`；**校验器脚本实际读取的是池副本 `D:/QMT_POOL/config/capital_allocation.yaml`，两副本必须保持一致**（改仓库副本后须同步池副本）；改后必须跑 `D:/QuantLab/scripts/check_capital_allocation.py`（退出码 0 才许部署）。
- 账户 `total_capital` 必须在国金QMT客户端查「总资产」填入；未填只警告不报错，但生产环境必填。
- 当前已锁（唯一事实源 `config/capital_allocation.yaml`）：**atr_lowvol_equalweight（ATR低波等权不杠杆）10 万 / huang529_breakout（黄氏529主升浪）10 万 / g2_bridge（G2桥，P16，账号 67014907）10 万 / p16_ensemble_bridge（融合桥，P16，账号 67014907）10 万 / g2_exec_sandbox（G2执行壳灰度，账号 70180771，2026-10-29 加）2 万 / all_weather（全天候底仓V1）10 万，Σ=52 万 ≤ 账户总资产 1000 万**。**2026-10-22 变更**：①`value_smallcap_v2` 已清仓退出（28 只全成、已实现 −1188.08 元 / −4.36%），从分配表移除；②`g2_bridge` / `p16_ensemble_bridge` 由大QMT 70180771 迁至 miniQMT **67014907**，改为 xtquant 直连下单（70180771 未开通 miniQMT）。`dual_band_6plus2`（主升浪6+2）已于 2026-08-05 淘汰。新增/调额先改分配表再跑校验（退出码 0 才许部署）。
- 共享账户无法物理阻止别策略花掉你的额度，真隔离需开子账户/多模拟账号；当前靠约定保证不超额。
- **人读总表（与校验器同源，已同步至 QuantLab 枢纽）**：`D:/QMT_STRATEGIES/资金分配总表与约束.md`（镜像副本：`D:/QuantLab/资金分配总表与约束.md`）。
- **★★ 「计划层」与「执行层」必须共用同一套资金占用校验（2026-11-09 立，同一坑第二次复发）**：换仓一旦拆成「外部出计划 → QMT 执行壳下单」两段，**计划生成侧必须自己重算「保留持仓市值（减仓后）+ 本次买入 ≤ 资金池×deploy_pct」**，不能指望原 `--live` 路径里的校验——`v13_exec_shell_live` / `g2_exec_shell_live` 标记存在时那段代码直接 ABORT、根本不执行。**历史（同族两次）**：①2026-09-07 V1.3 买入侧只算当日新增、不扣存量，总占用冲到资金池 **1.84 倍**（T-20260907-003 在 live 路径补了 retain_value 校验）；②2026-10-29 切执行壳后 plan-only 另起一套定额 `资金池×deploy÷当日候选数`，把校验丢在外面 ⇒ 2026-11-09 V13 持仓 **24.9 万 / 资金池 8.37 万 = 2.4 倍**（600971 单票 8.15 万，当日仅 1 只候选）。**修法（B 方案）**：`target_value = capital×deploy÷eff_top`（固定分母，对齐 `rebalance_g2.py` 与回测 `cash×deploy/top_n`）+ 非 target 但仍在持有期的票等权减仓（只减不卖）+ 总占用闸 + **T=0（deploy=0）不做任何等权减仓**（防 `target_value=0` 把持仓减到 0 的隐性清仓）。**今后新增/改造任何计划路径，验收用例必须包含「存量已超池时不得买入」**（参照 `projects/Project_16_LightGBM股票大师/research/tests/test_rebalance_sell_priority.py` B1~B6）。

## 风控优先级

- 卖出风控优先级高于买入优化。
- 不得为了提高买入频率、评分命中率或回测收益，绕过风控底线。
- 个股止损 8%、组合最大回撤 15%、最长持有 60 天、单日最大换手 30%。
- 涉及清仓、减仓、禁入期、状态持久化、跌停暂缓的逻辑改动，需要补充或更新测试。
- **P16 止损口径例外（2026-09-11 注明）**：Project_16 系（V1.3/G2/融合）回测与实盘统一采用个股止损 **-7%**（`qmt_config.STOP_LOSS_PCT=-0.07`，桥内与回测同口径），比全局底线 8% **更严**，不违反红线；AGENTS 全局「8%」为其他策略/项目的通用底线。G2/融合桥出场顺序 STOP→TP(+15%)→TRAIL(8%激活+保本底线)。
- **★★ T 档门控口径硬规则（2026-11-06 立，P16 V1.3/G2/ENS 通用）**：任何涉及 `tier`（大盘三档门控）的结论、报告、参数评审，**必须标注判定口径**，否则数字不可比——①**`t0_close`** = 用 T 日自身涨跌判 T、T+1 开盘执行（审计 B3 为修正「看到开盘价再以该价成交」的不可实现性引入的**保守替代**）；②**`t1_open`** = 用 T+1 开盘跳空判 T、T+1 开盘执行（**实盘镜像**：`v13_plan_daily.py` 09:42 跑 `market_tier.py` 取的是**当日实时涨跌**、09:46 执行，与 `t1_open` 同刻同语义）。**同一阈值在两口径下结论可完全反转**：现役 **-1.5/-1.0** 在 `t0_close` 下 **+6.40%**（**-10.48pp**，比无门控差），在 `t1_open` 下 **+17.26%**（**+0.37pp**，轻微正贡献）；10-17 B21 报告那句「tier 门控 -12.4pp」是 `t0_close` 产物，**不能拿来否定实盘门控**。⇒ **判「这套门控在实盘有没有用」一律优先用 `t1_open`**，`t0_close` 只作保守压力视角；引用任何 tier 数字必须在**同一段落**写明口径。**语义与阈值三条同时钉死**：(a) **T=0 = 停买，不是清仓**（2026-11-06 诚哥「选 A」拍板；V1.3 旧 `force_liquidate` 已删、`deploy_pct` 在 T=0 显式置 0、`rebalance_daily_guard.ps1` 的「T=0 自动清仓」腿已删；与 `g2_config.TIER_STOP_PCT` 注释「停买线」、G2/ENS 实现、`backtest_b21_strategy.py:490` 只有 `deploy=0.0` 同口径）；(b) **阈值 -1.5/-1.0 无研究依据**（`T-20260904-004` 在 docs/results/specs **零命中**，「大盘破位→全清仓」是 V1.3 代码作者后加的单点解读），但实盘口径下是轻微正贡献 ⇒ **维持不动**；(c) **阈值不宜收紧**（-1.0/-0.5 两口径都变差 5~7pp）。证据：`projects/Project_16_LightGBM股票大师/results/T档阈值验证报告_20261106.md`、复算脚本 `projects/Project_16_LightGBM股票大师/research/tier_gate_threshold_validation.py`、`specs/V13盘中重排裁决与执行架构研究_20260929.md:134`（「回测引擎无 T 档门控，实盘 T 档本身是未验证叠加层」）。

## 配置系统（三级级联）

1. **全局配置** `config/settings.yaml`：项目信息、数据源、回测参数、因子预处理、策略默认股票池、日志。
2. **实盘配置** `config/trading_config.yaml`：账号（70180771，新国金QMT模拟账号，跑 ATR/v2 等纯 QMT 策略）、交易参数、风控阈值、委托管理、调度计划、通知。**Project_16 例外**：账号用 `67014907`（见项目 `qmt_config.py`，miniQMT 委托）。
3. **项目级配置** `projects/Project_XX_*/config/strategy.yaml`：项目独立参数。

## 文件通信

- 策略运行时主要通过 `D:/QMT_POOL/` 交换文件（实盘与 QMT 共用）。
- 常见文件包括：
  - `selected.txt` / `QMTselected.txt`：外部股票池
  - `*_holdings*.txt`：持仓跟踪
  - `*_nav*.txt`：累计盈亏净值
  - `sector_heat.json`：板块热度预计算数据
  - `成交记录_*.txt`：交易记录
  - `*_sell_state_*.json`：卖出状态持久化
  - `strategy_log_*.txt`：每日策略执行日志
- 数据源路径：`D:/astock/`（daily/finance/basic + 分钟线 parquet，唯一权威数据源，2026-08-29 起）。
- QMT 路径：`D:\国金QMT交易端模拟`（本机无 E 盘，2026-08-29 修正）。
- 实盘状态持久化：`data/broker_state.json`。

## 数据层约定

- 所有数据读取器遵循鸭子类型 4 方法接口：`load_window()`、`trading_calendar()`、`coverage()`、`close()`。
- 财务数据必须 PIT 安全：使用 `ann_date`/`f_ann_date` 过滤，禁止使用未来财务数据。
- `filter_func` 模式：市值等过滤条件以 callable 传入评分函数，在函数内部应用（预过滤会降低收益）。
- 数据缓存：`data/cache/` 目录，过期时间 1 天。
- 主数据源 `D:/astock/` 是买断离线资产（2009 起、财务全量、PIT 字段齐）；`adj_factor` 是后复权因子，前复权价 = 原始价 × (adj_factor / 最新 adj_factor)。目录结构：`daily/stock_daily.parquet`（2009-01-05 ~ 2026-09-30，1472 万行 × 33 列，2026-10-05 供应商更新）、`basic/stock_basic.parquet`（5922 只）、`finance/*.parquet`（8 张财务表）、`min_{1,5,15,30,60}min/<ts_code>.parquet`（各 5826 只，含 trade_time）。
- **离线数据升级制度（2026-09-14 立，唯一事实源 `scripts/update_astock_from_e.py`）**：E 盘离线数据包（`E:\temp\行情数据\`）升级 D:/astock 时：
  1. **主行情（daily/stock_daily）**：若有到最新日期的全量版 → **不备份、直接全量替换迁移**（`replace=True`，写临时文件后 `os.replace` 原子替换 = 删除旧文件 + 迁移新全量版）；若只有增量版 → **增量文件放增量目录、不合并进主库**（防口径污染）。
  2. **其他数据（finance/lhb/research/board/board_fundflow/basic）**：可合并（按主键去重，冲突以 E 版为准，只增不删），写前备份为 `<name>.bak_20260913`。
  3. 任何一步异常立即停止，后续表不动；执行后必须写后复核（行数/日期范围）并生成验证报告；**parquet 列选择重写后必须 `replace_schema_metadata(None)` 清洗 pandas 元数据**——`select()` 丢列不清元数据 → 产物被 `pd.read_parquet(path, columns=[...])` 指定列读取即崩（全表读不报错，易漏检），2026-10-05 供应商落库 5 表 P0 已修（根因已补 `D:/astock/_vendor_20261005/` 两个 apply 脚本 3 处 select）。
  4. **在线增量补充（2026-09-14 立，2026-09-26 扩至 daily_basic 日刷，`scripts/refresh_online_incremental.py`）**：离线包未及时下载时，G2 数据源可用 Tushare 在线增量保鲜，TABLES 现含 4 表——lhb/top_list（按 ts_code 去重对齐 D:/astock 口径）、research/report_rc_daily、northbound/hk_hold_full（**保持 RangeIndex 结构**，兼容 `hk["trade_date"]` 列访问）、**daily/daily_basic（2026-09-26 方案A：Tushare 日频估值 pe_ttm/turnover_rate 等 16 列，供 G2 评分卡 F6 当日真实口径；`allow_create=True` 首建模式；消费端 `deploy_predict_g2.py` 优先读 `data_config.DAILY_BASIC`、布局探测失败回退 MAIN_DAILY 快照）**，写前备份 `.bak_online` + 写后复核；**北向 hk_hold 2026 实测已恢复日频**（推翻"2024-08 起季频无当日值"旧结论），不再是断源天花板；ths_daily/moneyflow_ind_ths 需 Tushare 5000 积分档（2000 档无权限），暂靠离线包。接入双挂载：`run_scheduled.ps1` retrain 模式 train_g2 前置全表刷新（best-effort，失败只告警不阻断）+ `g2_candidates_night.ps1` 每晚 20:05 专刷 daily_basic（best-effort，失败不阻断 build_g2_daily，F6 走快照兜底）。moneyflow 已有独立每日 19:30 刷新。
- **备用数据源（回测交叉验证，全局规则）**：`E:/huicexitong/runtime/sj/gpsj.duckdb`（`data/gpsj_reader.py` 鸭子类型 reader，与 astock_reader 同 4 方法接口）。口径与 D:/astock 同源：adj_factor/换手率/市值/成交额/不复权价逐字段一致（已验 2025 全年 ATR MAX5 回测差异 0）。**注意 gpsj `收盘价` 列是前复权价，禁止直接用**，reader 已封装为取 `不复权_*` 列 + `复权因子`；**is_st 已在 reader 层反转归一化**（gpsj 原生 `ST` 列 0=ST/1=正常 与 astock 相反 → reader 输出 astock 口径 1=ST/0=正常，2026-10-05 T-20260827-003，测试 `data/test_gpsj_reader.py`）；全市场覆盖仅 2015-01 起，2015 前非全市场不可用于全市场选股对比。**每个新策略/因子回测定稿后，必须用备用数据源随机抽取 1 个自然年做同区间对比**，两源 CAGR/最大回撤应基本一致（差异 >1pp 需排查数据口径），模板 `research_audit/compare_gpsj_astock_2025.py`。**源不可用时的降级规则（2026-08-29 立，当前即处于此状态）**：先调 `data/gpsj_reader.py` 的 `is_available()`；返回 False 则脚本打印 `[SKIP]` 并 `return 0`，**在报告显著位置标注「单源结论（仅 astock），未经备用源交叉验证」**，既不静默跳过、也不阻断交付。恢复方式：设置环境变量 `GPSJ_DB_PATH` 或改 `gpsj_reader.GPSJ_DB_PATH` 默认路径。
- look-ahead 是回测第一杀手：复权 look-ahead、宇宙选择 look-ahead（静态池套全期）、撮合 look-ahead（盘中取当日 close）都击中过；"盘中 vs 尾盘对照差异 >30pp 且方向反转"是验证 look-ahead 的干净方法。

## 因子层约定

- 新因子必须继承 `FactorBase`，实现 `compute()` 方法。
- 因子预处理顺序：winsorize(1%,99%) → z-score → 方向控制。
- 因子注册到 `FactorEngine` 后可批量计算和 IC 评估。
- 因子权重修改前，需确认 SPEC、研究文档或用户明确要求。

## 策略项目约定

- 每个策略项目独立目录：`projects/Project_XX_名称/`。
- 标准结构：`strategy/`（模块化代码）、`config/`（参数）、`results/`（回测结果）、`specs/`（需求文档）。
- **QMT 构建物自包含**：每个项目的 `build/` 子目录存放 QMT 部署文件（GBK 单文件），不在项目间共享或拷贝到公共目录。开发流程：编辑源码 → `python build.py`（语法检查+GBK转码） → `build/` 下生成部署文件 → **`qmt_autodeploy.py` 自动落盘 + 重启 + 日志核对 BUILD_TAG**（2026-10-28 起，见「QMT 红线」；新模型名需先在客户端注册一次）。
- 新策略项目必须经过回测验证（B 模块）和鲁棒性测试（D 模块）才能进入实盘候选。
- 不推荐的策略（负年化）保留记录但不删除，作为对照参考。

## 验证框架

- 引擎验证（`verification/engine_tests.py`，B-1~B-8）：已知结果校验、成本计算、涨跌停/停牌处理、资金约束、一致性、先卖后买、止损。
- 鲁棒性验证（`verification/robustness_tests.py`，D-1~D-7）：子样本、牛熊分割、压力测试、成本压力、容量、未来函数、幸存者偏差。
- 回测结果必须关注：年化收益、夏普比率、最大回撤、换手率、IC/ICIR。
- 新策略上线前必须通过 B 模块全部测试 + D 模块至少 D-1/D-2/D-6。

## 测试与验证

- 研究环境使用 Python 3.11，QMT 生产必须保持 Python 3.6.8 兼容。
- 优先运行与改动相关的 pytest 测试，再视情况运行更大范围测试。
- **本地 miniQMT 验证（改策略后必跑）**：改完策略逻辑后，用 `broker/local_context.py`（全局共用适配器）连本地 miniQMT 实时数据快速验证，10 秒出结果。流程：
  1. 各项目写 `local_validate.py`，import `broker.local_context` 的 `LocalContext`
  2. 用 miniqmt venv 执行：`C:/Users/Administrator/.workbuddy/binaries/python/envs/miniqmt/Scripts/python.exe local_validate.py`
  3. 验证内容：选股管线通不通、候选数量、排序、fail-open 是否生效
  4. 不能本地验证的（真实下单/涨跌停/持仓管理）再上远程
- QMT 产物构建后，应验证：文件存在、GBK 编码、`# coding=gbk` 文件头、Python 3.6 语法、无 MOCK 残留、无长小数输出。
- MOCK 只测信号逻辑，**测不到 QMT 集成层 BUG**（时序/异步/字段/文件/生命周期，约 8 成 bug 在此）；改代码后除 MOCK+单测外，必须过模拟端验证（部署前跑 1 交易日核对关键日志行）。
- 大量/跨文件修复后必须跑测试并如实汇报失败；测试报告记录 warning 类型与来源分类。
- **「成功分支从未执行过」= 必须在交付前用分支矩阵测试跑一遍，不许等它第一次实战**（2026-10-29 T-20261029-002 立）：外部依赖（券商登录/网络/授权）卡住时，线上每次都只走失败或等待分支，PASS/告警/落标记那段代码在真正到来的那一刻才是首次执行。做法 = 把真实脚本**按行正则改写路径常量**复制进临时目录（时间戳/时钟也用 env 注入以便测时间闸），配齐桩（探针桩 / 产物桩 / 推送桩记文件不推真卡），**任一替换匹配不到就 AssertionError**（防生产脚本漂移把测试变成假绿），跑完必须复核生产目录零副作用。参照实现 `projects/Project_16_LightGBM股票大师/_test_nightly_retry_branches.py`（16 例 / 37 项，含 `dry_run` 不记 PASS、报告陈旧→SKIP 不推卡、收口卡当日去重、按探针 `EXIT=` 分级措辞）。同条教训：告警正文**不得写死单一归因**——`EXIT=4`（客户端进程没跑，本机问题）被写成「券商侧、本地无可修项」会把排障方向带偏一整天。
- **调 `main()` 的测试必须把全部模块级路径常量一起指到临时目录**（2026-11-12 T-20261112-003 立，真实事故）：脚本的路径常量多在 import 时由根路径派生（如 `ENH_PANEL = os.path.join(DATA, ...)`），测试只 patch 根常量（`R.DATA`）时，`main()` 用的派生常量仍指向生产——守卫之后的步骤会**真的重建生产面板/写生产文件**。事故形态：enh 轮转测试只改了 `R.DATA`，首跑即触发一次真实全量面板刷新并按新轮转逻辑删了 18 个旧备份（发生在用户拍板之前）。做法 = 列出脚本全部路径常量逐个 setattr 到临时目录（参照 `_test_panel_bak_rotation.py` 的 `point_to()` 与 `scripts/_test_daily_tushare_rotation.py`），跑完用生产目录前后快照 diff 复核零副作用；涉及外部服务的再配桩模块（`sys.modules` 注入假 tushare 等）。
- 任务完成必须明确汇报：完成状态、commit、验证结果、遗留尾巴，区分"本任务相关"与"无关历史遗留"。
- 连接测试：`test_connection.py`（外部 Python）、`test_connection_qmt.py`（QMT 内 Python）。

## 实盘调度

```
09:15  盘前准备：检查连接、下载数据、查询账户、撤销遗留委托
09:35  策略执行：计算因子 → 目标组合 → 先卖后买执行
10:05+ 风控巡检：每 30 分钟 — 止损(-8%)、回撤检查(-15%)
13:05  午后检查：验证持仓
14:50  日终处理：对账、保存状态、发送日报
```

## 定时任务模型降级规范（2026-09-14 立）

- **问题**：TRAE 定时任务（自动化）执行时若默认模型卡顿/超时，agent 会话停摆 → 任务失败。
- **官方机制**：Auto 模式（自动挑选可用内置模型）最接近"自动跳模型"，仅支持内置模型；模型管理面板可禁用不稳定模型防默认选中；定时任务本身不支持"指定多模型备选池"（官方文档确认）。
- **工程兜底（本项目已落地，11 个活跃任务已带降级条款）**：所有定时任务 message 必须包含「模型降级条款」——①任一步工具调用超时/报错先重试 1 次（间隔 10 秒）；②重试仍失败且已完成步骤可独立交付则跳过未开始步骤直接结束，记录 `[MODEL-DEGRADE] 步骤N未执行`；③绝不因模型异常重复执行已完成动作（不重复下单/推告警/写文件/跑脚本）；④结束前用 `push_alert_card.py` 推「模型降级执行」人工核对卡（推送失败仅记录）。
- **核心原则**：关键任务必须"脚本优先"——核心动作（换仓/对账/刷新/生成候选）全部下沉为纯 Python 脚本（不依赖 LLM），agent 只做"调脚本+核对+报告"。模型卡住只影响报告层，不阻塞脚本已完成的业务动作。**真实下单任务额外约束**：模型异常发生在下单前则宁可不买也绝不冒险下单，发生在下单后绝不重复下单，如实记录并告警人工核对。
- **大盘风控 T 档已脚本化（2026-09-14 立，`market_tier.py`）**：开盘实时复核的 T 值判断（沪深300 → 空仓/半仓/正常）从"agent 读行情手工判断"改为确定性脚本——复用 `rebalance_g2.load_hs300_pct()`（腾讯行情实时取价）+ `_calc_tier()`（三档门控），数据缺失自动 fail-safe T=1 半仓。**agent 只读脚本输出的 tier 字段作为 --top 参数，禁止自行用其他行情源重算 T 值**（消除模型能力导致的仓位误判）。
- **新建定时任务必须带降级条款**（复制上方标准条款到 message 末尾）；核心交易类任务必须引用已就绪脚本而非让模型自主推理。

## 调度层分工（2026-10-29 变更：TRAE → Qoder）

- **TRAE 的自动化是云端调度：本机没有进程也会照跑**（2026-10-29 实证：本机 `Get-Process trae`=0、TRAE 日志目录止于 10-25，但 `data/rebalance_20261028.trae_note.json` 写于 **10-28 09:57**、`session` 字段自称「TRAE 09:50 主任务」，且仓库里没有任何脚本写这个文件）。⇒ **「杀掉本机 TRAE 进程」不等于停掉它的定时任务**，判断是否已停只能看次日 09:38–09:52 有没有新的 `*.trae_note.json`。P16 的 agent 层已迁到 **Qoder 自动化**（`qoder_cron`，cron + Asia/Shanghai，cwd 固定项目目录）。
- **Qoder 侧现行任务**：09:15 候选预生成、09:25 集合竞价预判（只读）、**09:38 V1.3 复核（只生成清单，不下单）**、**09:50 G2 换仓**（受 `g2_exec_shell_live` 接管闸控制）、09:52 融合换仓（`disabled`）；**19:30 moneyflow 刷新在 Qoder 侧是重复登记、必须保持 disabled**——Windows `Quant_Tushare_Moneyflow_Refresh`（19:30，S4U）已稳定跑成功（10-27/28/29 日志均 rc=0、moneyflow.parquet 逐日推进到 T-1），两边同跑会**双写同一个 parquet**（互不知情，后写覆盖）；同理 15:45/15:50 两条对账也保持 disabled（Windows `Quant_P16_Reconcile_1550` 已覆盖）。**排查口径（2026-10-30 立的通用规则）**：同一目的任务出现在两层调度时，**只留一层**——先看 Windows 侧最近 N 天 `LastTaskResult` 与产物 mtime 是否真在推进，真在推进的那条留、另一条 disable；**不要两边都开指望幂等**，parquet/CSV 这类整文件重写没有幂等保证。**2026-10-30 状态：09:15 候选预生成 / 09:25 竞价预判 / 09:38 V1.3 复核 / 09:50 G2 换仓 已 enabled**（TRAE 三条已由诚哥确认停用）；**但这四条 10-30 首跑全部 `lastRunStatus=failed`、`lastError={"type":"session-failed"}`（8–21 秒即挂）**——**Qoder 自动化会话本身起不来，不是任务内容问题**（同日同 prompt 手工执行正常，脚本层全绿）。⇒ **不要据此判断「任务写错了」**：先修会话启动（看 `~/.qoder-cn/logs/` 与 Automations 面板），**在此之前把关键动作全部压到 Windows 脚本层**（09:15/09:36/09:40/09:42/17:40 那几条纯脚本任务），agent 只做报告。
- **关键路径已全部压到 Windows 纯脚本层（2026-10-30）**：因 Qoder 自动化 10-30 四条全部 `session-failed`，V1.3 的候选生成也改为脚本：`v13_selection_daily.py`（任务 **`Quant_P16_V13_Selection_0936`**，工作日 09:36，S4U/Highest）= 交易日判定 → 面板数据日 D → 缺候选则 `deploy_predict` → `review_full --date <今日>` → 校验行数>0（失败推告警不伪造）。**全程无 LLM**：行情走腾讯兜底（xtquant 在 2.1.33 不可用）、F2 走本地 Tushare moneyflow T-1、**F3 缺失回退面板 `SC_F3`**（与 `backtest_b21_strategy.py` 同一公式 `4+3*(fc<=90|ex<=90)+2*(fc_pchg>20)+1*(dv>1)`，上限 10）—— 实时 AI catalyst 只作可选加分（**回测里没有这一项**，拿它当主源会偏离口径），都没有才用中性 5.0。**F3 口径已拍板（2026-10-30 诚哥「按 5 吧」）**：缺失按中性 5.0，不再按 0（按 0 等于系统性砍 20 分，10-30 实测 10 只 F3 全 0 → 最高 54 < 红线 58 → V13 零腿；改后最高 68、过线 3 只、计划 3 腿）。**agent 只做解读**（报告/归因），挂了不影响出数下单。
- **纸面前向日报推送飞书（2026-10-31 立，T-20261031-002）**：`p16_paper_forward_report.py` 只读汇总 `data/real/` 的 `forward_stats_<YYYYMMDD>.md`（43f 主臂）/ `paper_shadow_b21_<YYYYMMDD>.md`（21f 影子臂）/ `paper_forward_exit_<YYYY-MM-DD>.md`（出场规则前向）/ `paper_forward_downgrade.json`（降级闸）→ Card 2.0；任务 **`Quant_P16_PaperForward_Report`**（Mon-Fri **17:05**，S4U+Highest，pythonw+run_hidden 零窗口，`--wait-min 20` 等 16:55 `paper_forward_daily` 落盘）。**卡片必须写明口径**：回填=回测等价、不作 OOS 证据，只有 `source=forward` 才算前向。**fail-loud**：当日文件缺失/字段解析失败 → 仍推卡但退出码 2；完全无报告 → 4 不推送。注册/撤销 `register_paper_forward_report_task.ps1`（ASCII-only，`-Unregister`），回归 `_test_paper_forward_report.py`（97 项，2026-11-01 补 rc=2 fail-loud、--wait-min 超时与文件整份缺失三类分支）。**已知断链（2026-10-31 诊断 + 已修，T-20261031-003）**：`data_live/incremental_daily.parquet` 停在 10-23（`xtdata_update.py` 自 10-26 起连不上行情服务），但**主库 `D:/astock` 由 `Quant_Astock_DailyTushare_1740`（工作日 17:40）每日补到当日**。已修 `build_g2_daily.py`：target 改 `max(主库最新日, 增量库最大日)`、增量库可缺席、`amount` 统一**千元**（训练面板口径；主库千元 vs 增量库元差 1000 倍，旧实现喂元口径使 `amount_ma5` 恒在模型阈值右侧＝实盘失效）、慢变量 asof 目标日、F5 走合并行情；`refresh_panel_v3.py`/`merge_live_features.py` 同口径修正。**训练宇宙必须对齐**：`build_features_v2` 用 `universe_all_a enabled ∩ is_st==0 ∩ 非 688 ∩ 非 4/8`，服务端此前未筛（修复单位后北交所票会直接排第一）。**口径断代**：旧 `paper_forward_live.csv`（224 笔）是失效特征+未筛宇宙口径，不可与修复后直接对比。回归 `_test_build_g2_guards.py`（17 项）。**补跑与口径断代**：10-26~10-30 已补进 `paper_forward_live.csv` 并标 `source=backfill`（`forward_stats` / 降级闸 / 出场规则均排除 backfill）；**21f 影子臂新增任务 `Quant_P16_Shadow21f_1750`（Mon-Fri 17:50，S4U+Highest）**——先重建 `merged_daily_full`（Tushare 17:40 已补当日）再跑 `paper_shadow_b21 --daily`，`data_last==运行日` 才记 forward；16:55 那步保留仅供 17:05 日报。**面板**：`feature_panel_v2/v3` 已备份（`*.bak_20261031`）并按修复口径重建。
- **硬前提**：Qoder 三条下单任务是**唯一下单方**，TRAE 侧同名任务必须保持停用，否则当日双下单。切换前后各跑一次 `Get-Process trae` 与看板三查。
- **时序红线（与 Windows guard 咬合）**：Qoder 必须在 guard 之前落盘——V1.3 10:05 / G2 10:07 / 融合 10:08；临近则宁可不做并推告警，绝不事后下单、绝不伪造产物标记。
- **来源标记**：Qoder 侧推送一律 `LARK_SRC_TAG=[QD]`（TRAE 时代是 `[WB]`），便于在飞书区分是谁推的。
- **两条与其它机制咬合的闸**：①G2 任务先看 `data/schedules/g2_exec_shell_live`，存在即只出 dry-run 不下单（执行壳接管）；②券商未登录时 `--live` 返回 `[ABORT] 连接失败、未下任何单` 属 fail-safe，**如实记录即可，不许重试或换通道**。

## 与实盘策略工程的关系

- 实盘策略工程资产已收拢至 `D:\QuantLab`（原 `D:/QMT_STRATEGIES`，注意真身在 **D:** 不在 E:），侧重实盘策略构建与分层卖出风控。
- **QMT 部署文件不再拷贝到公共目录**：每个项目的 `build/` 子目录自包含 QMT 部署文件（GBK 单文件）；部署由 `qmt_autodeploy.py` 自动写入 `<QMT>\python\<模型名>.py` 并重启客户端核对 BUILD_TAG（见「QMT 红线」，2026-10-28 起明文落盘有效）。
- 实盘与 QMT 共用 `D:/QMT_POOL/` 文件交换目录（预生成 CSV 数据）。
- `SellStrategyEngine` 是核心风控模块，如需复用应通过明确接口调用，不得绕过。
- 修改收拢后的实盘模块前，需遵守本仓库 AGENTS.md 规则。

## 开发原则

- **Git 提交自动化（2026-10-28 诚哥拍板，取代旧的「git 提交前让诚哥确认」）**：改动完成且自测/验证通过后**直接 `git commit`，不必再等拍板**；收尾汇报给出「已提交 + commit hash + 验证结果 + 遗留尾巴」即可。**仍需事先确认的只剩**：`git push`（本项目惯例是本地攒批，master 领先 origin 十几条属常态）、force push / `git reset --hard` / 删分支 / 删生产文件等不可逆动作、真实下单类动作。
- 优先修根因，避免只改构建产物或做表面补丁。
- 保持最小改动，不顺手重构无关模块。
- 修改策略参数、评分权重、风控阈值前，先确认 SPEC、研究文档或用户明确要求。
- 新因子/新策略必须有 IC 分析和回测验证，不能凭直觉上线。
- 数据 PIT 安全不可妥协，任何涉及财务数据的改动必须验证无前视偏差。
- 如需编辑 QMT 生产产物，必须注意编码；默认应改源文件并重新构建。
- 空模块占位（`strategy/`、`backtest/`、`risk/`、`optimization/`、`dashboard/`、`sentiment/`）为规划中功能，填充前先确认架构设计。

## DE（deveco）委派规范

> **★ 2026-11-10 架构变更（T-20261110-003/004）**：DE 的华为 ID 登录态失效（`Sign in with HUAWEI ID to use built-in models.`），
> **现役 LLM 引擎已切到 QD CLI headless + GLM-5.3-Flash**，见下方「QD CLI 引擎口径」条。
> 本节 deveco 内容保留作历史与回退参考（回退开关 `data/schedules/de_engine_deveco`）。
> 旧口径死腿任务 `Quant_P16_DE_Report_Pregenerate` / `_G2_Compare` / `_V13_Compare` 已停用（2026-11-10）。

- **★ QD CLI 引擎口径（2026-11-10 立，硬规则）**：
  - **唯一执行层** `projects/Project_16_LightGBM股票大师/qd_cli_run.ps1`：`-p --no-session-persistence -m "GLM-5.3-Flash" -w 〔cwd〕 --permission-mode accept_edits -o text`，任务书走 UTF-8 文件、消息只传 ASCII 路径。**新任务一律调这一层，不要再直拼 QD CLI 命令行**。唯一例外是 `research_factor_mining/factor_design_weekend.ps1`：它有自建 .NET Process 50 分钟超时/产物/退出码框架（26 项分支回归依赖其锚点），保留直拼但已同步补齐版本钉死、clean_env、模型回退检测与停机开关。
  - **版本钉死 1.1.80**：`qoderclicn-1.1.81` 的 `-p` 返回 `sdk_worker_removed` 且 **rc=0（假成功）**；`qd_cli_run.ps1` 默认 `-CliPath .../qoderclicn-1.1.80.exe -ExpectedVersion 1.1.80`，官方修好 headless 后**只改这两处默认值或调用方传参**即可放开。
  - **模型只有 `-m "GLM-5.3-Flash"` 生效**：displayName「GLM-5.3-Flash Free」、routing key `auto/glm-5.3-flash-free` 会**静默回退 `auto` 且 rc=0** ⇒ 执行层对 stderr 的 `not available right now` 做 fail-loud（rc=4）。
  - **clean_env**：从 Qoder 桌面会话派生的子进程带 `QODER_AGENT_SDK_ENTRYPOINT/DAEMON/...` 等 8 个变量，CLI 会误判 SDK worker（`sdk_invalid_args`）；执行层用 `ProcessStartInfo.Environment.Remove` 显式清理（与 `scripts/feishu_bridge/bridge.py::clean_env`、`_env_for_cli` 同款）。schtasks 独立会话本就没有，手动补跑必踩。
  - **验收看产物不看 rc**：`rc=0` 不等于报告写出来；执行层独立校验产物存在且 >300B，退出码 0/2/3/4/5/6/7（成功/参数/版本/模型/产物/超时/进程异常）。`--tools ""` 在 PowerShell 传空串会 rc=42，用 `--allowed-tools`/`--disallowed-tools` 白名单。
  - **成本口径**：CLI 账号 `nick2934866109`（`personal_standard`，`Auth Source=local`）**消耗 Qoder 额度**，deveco 是华为 oauth 免费（历史 12M tokens $0）；凭据本地持久、无需每次 login，但与桌面账号 `nick3709521370` 不共享。别把没人看的旧口径报告迁过来白烧额度。
  - **覆盖与回退**：`de_guard_runner.ps1` 的 5 个 Mode（health/reconcile/nightly/data/intraday）+ `factor_design_weekend.ps1` 默认走 qdcli；落 `data/schedules/de_engine_deveco` 一键回退 deveco；停机开关 `de_guard_off` / `de_report_off` / `factor_design_off`。`Quant_P16_DE_Report_Close`(16:50 `p16_close_report.py`) 与 `_Midday`(12:00 `p16_midday_report.py`) 是现役 Python 脚本，**不走 LLM 引擎**。

- **DE = DevEco Code CLI**（**2026-11-01 实测订正**：本机版本已是 **v0.2.4**，最干净的启动路径是原生 exe `C:\Users\Administrator\AppData\Roaming\npm\node_modules\@deveco\deveco-code\bin\deveco.exe`（182,575,104 B，**路径无空格**，`--version` → `0.2.4`，rc=0）；npm 的 `...\npm\deveco.cmd` shim 仍可用但**在 PowerShell/计划任务里极易被 cmd.exe 吞引号**，见下方「三个实测坑」；**旧路径 `D:\Program Files\npm-global\` 已不存在，勿再引用**），模型 `deveco/glm-5`，华为 oauth 免费额度（历史 12M tokens 费用 $0）。与 opencode 同架构，工具完整（bash/read/write/edit/task/glob）。
- **用途**: 耗 TOKEN 的重活交给 DE（通读大文件做总结、写分析报告、独立跑脚本、批量重写），opencode 只做审核与落盘。
- **调用**: 0.2.4 的权限参数名是 **`--auto`**，`deveco run "<任务>" --auto --dir D:\QuantLab --format json`；**旧文档写的 `--dangerously-skip-permissions` 仍被 0.2.4 接受**（2026-11-01 双向探针 rc=0 / 12.6s 与 10.3s、JSON 正常、stderr 空），所以历史脚本不必改参，但新写的一律用 `--auto`。长会话用 `deveco serve` + `--attach`（⚠️ 本机无 E 盘，`--dir` 必须用 D:\QuantLab）。
- **委派必须写明**: ①允许读取的文件清单 ②输出文件路径 ③禁止修改任何其他文件/禁止 commit/禁止修改类命令。
- **【三个实测坑，2026-11-01 从 `Quant_FactorMine_Design` 死腿 6.5 周挖出，全部已在 `research_factor_mining/factor_design_weekend.ps1` 修好】**：①**`.cmd` 的引号会被 cmd.exe 吞掉**——`deveco.cmd` 是个批处理转发器，PowerShell 传过去的引号经 cmd 二次解析后被剥，参数被切碎，实证是 `data/schedules/factor_design_de_err.log` 里 129 B 的 GBK 乱码 `'C:\...\deveco.cmd" run "读取任务书' 不是内部或外部命令`；**改用原生 `deveco.exe`（路径无空格）直传 argv 即可根治**。②**`Start-Process -PassThru` 的 `.ExitCode` 恒为 `$null`**（不带 `-Wait` 时即便 `HasExited=True` 也永远拿不到退出码），更阴的是 **`$null -ne 0` 在 PowerShell 里求值为 `$true`** ⇒ 「非零退出码」判断会**把成功当失败**；正确姿势是 .NET `System.Diagnostics.Process` + `ProcessStartInfo`（`RedirectStandardOutput/Error` + `ReadToEndAsync`）。③**`$timedOut = -not $proc.HasExited` 会把成功 run 也判超时丢弃**——轮询循环里进程正常退出的那一刻 `HasExited` 已为 `True`，`-not` 后仍进超时分支；正确写法是把「仍在跑」与「等超时」拆开：`$stillRunning = -not $proc.HasExited` / `$timedOut = $stillRunning -and (-not $done)`，其中 `$done` 只由「读到了期望产物」置位。**回归实现** `research_factor_mining/_test_factor_design_branches.py`（分支矩阵 26 断言 0 失败：L1→127 / L2→0 / L3→0 / L4→2 / L5→3 / L6→124 / L7→1，且生产目录 1222 文件快照前后一致）。
- **DE 产物必须审核**: DE 结论不保证正确（曾把日期标记 bug 的伪差异归因于持仓延续），opencode 需用原始数据独立验证后再落盘，发现错误要纠正 DE 并重写报告。
- **教训**: DE 报告文本引用旧文档时可能把过时结论当结论输出（audit13 报告直接复述了被证伪的归因），审核时以原始数据为准。
- **【强制】DE 工作必须全程盯梢，不得派完就等**: 这是基本流程。派任务后立即确认进程在跑（`deveco.exe` 存活 + 有无审计子进程），并主动向诚哥报告"DE 在跑/空闲"。长时间任务用轮询盯盘（PowerShell 循环查输出文件落盘 + DE CPU 是否增长）。判定卡死的信号：输出文件长时间不落盘 + CPU 墙钟利用率 <5%（如 11 分钟只涨 ~11s CPU）。一旦 2 次轮询确认卡死 → 立即 KillingDE 进程重派，并改用两步委派（第一步只写脚本贴 diff 审核，通过后第二步只运行），不要等 DE 自己超时。DE 进程 `deveco.exe` 从启动 PID 稳定；若 DE 假跑（时间戳变了内容没变）要识破。
- **【经验教训，2026-09-26 P0 enriched 落盘总结】**：DE 委派有明确的适用边界，别把 op 该亲自干的活也甩给 DE。
  - **委派同题失败 2 次即放弃**（硬规则）：本次 P0 四步——`01_design.md`（DE 起草 OK）→ `02_enriched_pipeline.py`（DE 写一次通过）→ `03_refresh_enriched.py`（**DE 连续 2 次委派失败**：假跑/超时/产物不可用，op 放弃委派亲自 322 行）→ `04_tests.py`（未派 DE，op 亲写 470 行 46 项测试）。**同类任务 DE 委派 2 次仍失败就果断放弃**，别在第 3 次浪费 op 的时间（比委派本身更贵）。
  - **DE 擅长的活**：一次性产出 + 单次审核能收敛——设计文档、核心模块骨架、通读大文件做总结、批量重写、独立跑脚本产报告。**产出路径清晰、断言少、跑测回合 ≤ 2 次** 的活。
  - **DE 不擅长的活（op 亲自干更快）**：①「一次写完+多次跑测+逐步收敛」型——测试套件、CLI 驱动脚本、需要看真实报错逐条 debug 的活（本次 `04_tests.py` 首轮 5 项失败定位+修复就是典型，委派出去反而慢）；②「断言密集 + pandas 精算」的活——触板判定/幂等语义/原子写这些口径细节，需要 op 边跑边核对真实行为，DE 委派容易一次写不完且难以二次收敛；③「需要现场交互」的活——文件读取顺序、临时验证小样本、拍板前的探索。
  - **测试环节的分工铁律**：**测试套件必须 op 亲写或本地跑测**，不因 TOKEN 考量委派 DE——本次 `04_tests.py` 首轮 5 项失败里 1 项是**原断言语义错**（误以为「传入不同 df 应触发 rebuilt」，实际幂等语义是「以盘上为准」，传不同 df 仍 skipped 是正确行为），这种「测试意图 vs 代码实际语义」的分歧只有本地跑测能看到，委派出去只会拖 2 轮。
  - **AGENTS.md 委派条款修订原则**：委派规范不是"越委派越好"，而是"在 DE 的能力边界内最大化 TOKEN 效率"——**DE 成功 1 次 / 失败 2 次 = 该放弃**，别硬扛；同类任务连续失败要立刻把经验写回本节，不要重复踩坑。
  - **【两类委派事故，2026-09-29 Project_16 复核实证，均属"任务书本身有缺陷"而非 DE 能力问题】**：
    1. **DE 自行重新界定范围**——第 1 次委派 DE 复核"今天的大修复"，DE 自己改成去审完全无关的 `Project_21_日内做T`，并输出「今天的修复是 P21 Phase 1 整改」的错误结论。**根因：任务书只给了模糊范围（"今天的大修复"）没给可核验的文件清单**。**纪律：委派复核类任务必须写死文件清单（`git diff --stat` 的 6 个文件逐个列出）+ 要求 DE 先回报「我理解的范围是这 N 个文件」再开工**，否则 DE 会自行选题、产出看似专业实则答非所问的报告，且会污染后续所有引用。
    2. **`.cmd` 传参被截断**——第 2 次委派的任务书（含中文长文本）经 `deveco run "<任务>"` 传参被截断，DE 回报"没收到任务内容"。**纪律：含中文或超过约 200 字符的任务书不可用命令行直传，必须写成文件再让 DE 读**（或 `deveco serve` + `--attach` 走长会话）。
    - **共同教训**：这两类失败**都在开工前可预防**（写死文件清单 + 任务书走文件），属于委派前自检缺位，而非 DE 干不了活。**下次委派复核任务前先过这两条**，别用"失败 2 次就放弃"去掩盖本可避免的委派质量问题——"放弃"只应在任务书写对了仍失败时才成立。

## TW（TraeWORK）协作规范

- **TW = TraeWORK**（Trae 工作区，项目隔离 `--project=Traework`），负责策略研究/优化类工作，交付物落在 `D:\Traework\`（HTML 报告 + 对照清单等）。
- **分工**：TW 做研究和扫描（耗 TOKEN 的网格/对比/报告），QuantLab 侧独立审核后落盘——**TW 结论不保证正确，必须以原始数据独立复算验证**（与 DE 审核条款同级；实例：TW 第一批 V1.4 网格漏 `BT_POSFILTER=lite` 误报 +0.029%，复跑修正 +0.157%）。
- **双调度器红线（T-20260910-008 教训）**：TW 有自己的定时任务功能，与 QuantLab 的 schtasks **可能对同一产物文件双注册**（曾发生：V13 成本锚 09:00 双写者，两边同日注册、次日将同时首跑）。**任何一方新建定时任务前，必须互查对方已注册的任务清单**；当前 `D:/QMT_POOL/` 下所有文件的生成调度唯一 owner = QuantLab schtasks。
- **TW 报告的审计方法**：数字逐项独立复算（不引用其输出）、配置声明与实际 env 对照、训练窗口与测试期重叠检查、时间分段复核；审计报告落 `Project_16/results/`。

## 持久记忆（engram MCP）

- **已接入 `engram` 持久记忆**（MCP server：`engram`，二进制 `C:\Users\Administrator\bin\engram.exe` v1.20.0，DB `~/.engram/engram.db`）。WorkBuddy 与 Trae 双客户端均已注册并验证可用。
- **项目隔离**：WorkBuddy 指向 `--project=QuantLab`（大小写归一为 `quantlab`）；Traework 指向 `--project=Traework`。两工作区记忆互不污染。
- **Memory Protocol（agent 必须遵循）**：
  - 会话开始：先 `mem_current_project` 确认项目，再 `mem_search` 检索相关历史，避免重复调查。
  - 做出决策 / 修 bug / 发现约定后：**立即 `mem_save`**（不要等被问）。
  - 会话结束前：`mem_session_summary` 保存目标 / 发现 / 产出 / 下一步。
  - 上下文压缩后：先 `mem_session_summary` 持久化，再 `mem_context` 恢复。
- **中文检索硬约束（实测已验证）**：engram 底层 FTS5 `unicode61` 对中文连续串整体成一个 token，**纯中文查询必然 miss**。所有记忆条目必须采用「**英文锚点标题 + 中文说明正文**」写法（Tushare / moneyflow / Project_16 / QMT / passorder / IC / LightGBM / ATR 等英文锚点天然充足），检索一律用英文锚点。
- **存储铁律（防 MCP 不可见）**：记忆一律经 **MCP 工具**落库（MCP 进程带 `--project` 覆盖，条目正确绑定项目）。**禁止用 CLI 裸 `engram save`**——CLI 裸存不绑定项目（落到 `project=""`），MCP 的 `quantlab` 作用域会把它排除，导致 WorkBuddy 检索不到。已发生一次（id5 游离）并清理。
- engram 是**增量**层，与 WorkBuddy 三层记忆（云 conversation_search / 用户级 MEMORY.md / 工作区日志）并存，不迁移。选型与验证报告见 `docs/reports/Agent记忆工具选型对比_20260904.md`。
