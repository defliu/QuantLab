# 审计报告：P16 止损上线首日改动（commit 88f9ce8 + ff68b81）

- **审计日期**：2026-11-04
- **审计人**：软件开发专家团·项目经理（Desktop Team 会话 9ac10a50，独立完成 A/B/C/D 四线；不采信看板/repowiki 既有结论，全部以代码/日志/产物/diff/回归输出独立复算为准）
- **委托方代核**：工作区外文件（账本 CSV、主号盘上产物、主号日志）由委托方提取进工作区后再交审计人亲读；C② 与盘上一致性由委托方独立复核，见附录一
- **审计对象**：`88f9ce8`（-7% 止损接入 G2/V1.3 两执行壳）、`ff68b81`（last_sid 拿到信封即落）
- **审计方式**：只读。未改任何生产代码/账本/计划
- **证据清单**（审计人亲读）：源码 `strategy_p16_g2_exec.py`、`qmt_signal_hub.py`、`rebalance_g2.py`、`rebalance_daily.py`、`_test_exec_shell.py`；产物 `build/strategy_p16_g2_exec.py`、`build/strategy_p16_v13_exec.py`；完整 diff（88f9ce8 1256 行 / ff68b81 276 行）；三份回归输出；主号 `XtClient_FormulaOutput_20261104.log` 摘录；`全局控制台.md`；repowiki「特殊配置与命令.md」

## 〇、P0 结论

**无 P0**（无重复下单、无跨策略串账、无漏风控类缺陷）。有一项 P1 运行态窗口风险，见风险表。

## 一、A 线：代码审查（逐条）

**A1. last_sid 提前赋值是否破坏 placed_sids / already_applied / 跨重启去重 —— ✅ 通过**
- diff 亲核：改动仅两处——handlebar 拿到信封后新增 `if sid: _g["last_sid"] = sid`（源码现位 `strategy_p16_g2_exec.py:799-806`）；删除换仓腿下完后的旧赋值。
- 与 `placed_sids` 解耦：`placed_sids` 仅在换仓腿全部下完后 add（:848），不受影响；`applied` 集合由 `already_applied(完整sid)` + `already_applied(<token>-"）` 双形态驱动（:807-809），与 last_sid 互不干扰。
- 生效时序：`_log_new_fills(C, _g.get("last_sid"))` 在 fetch 之前调用（:776），本 tick 设置、下一 tick 生效；止损成交最块也要数秒后回扫，跨 5s tick 足够覆盖。回归 T18a/T18b 在 handlebar 级钉住（0 腿信封 → last_sid 就位 → 止损成交归属上报 SELL）。
- **边界（P2，见漏测#1）**：壳重启后首 tick 内已存在的止损成交，因 `last_sid=None` 被打成 FILL? 且该成交 key 已进 `fills_seen`（`strategy_p16_g2_exec.py:366-368`，所有 deal 无论归属都先 add），次 tick last_sid 就位后也**永远不会补报**——只能靠 hub `/report` 手工回填。生产 09:40 事故不属于此形态（进程未重启，属 0 腿提前退出），修复有效。

**A2. 止损 `<token>ST` vs 换仓 `<token>-N` 互误伤 —— ✅ 通过**
- 止损 uid `<token>ST`（`stop_plan` :611，恰 10 字符）；换仓去重 needle 为 `_tok + "-"`（:808），`<token>ST` 中 token 后是 `S` 不是 `-`，不误拦；止损成交 remark 不含完整 sid，`already_applied(sid,...)` 不命中。
- 反向：换仓腿 `<token>-N` 不含 `ST` 后缀，不会被 `_check_stop` 的跨重启去重（needle `_tok+"ST"`，:642）误判为已止损。
- 跨策略：G2/V13 同账号 67014907，token 为计划内容 sha8，内容不同则 token 不同；`_log_new_fills` 的 mine 判定先试完整 sid 再退短 token（:363-374），止损成交 remark `<token>ST` 含完整 token → 归属正确。T17a/T17i/T18b 三处回归钉住。

**A3. 同 tick 止损 + 换仓竞态 —— ✅ 基本闭环（残余 P2）**
- `_check_stop` 返回实下腿数（DRY 分支也计数，:663-666）；handlebar `if _n_stop: positions = _extract_positions(...)` 刷新（:821-822）后才喂 `plan_legs`。止损先于换仓评估（:811-822），且必须放在换仓早退之前——代码注释明确（:812-813），T17j/T17p 钉住非时段与信封共存。
- 残余：passorder 异步、重查时柜台可卖若未及时扣减且同票同时出现在 stop_watch 与换仓卖腿，理论上重复挂卖；受 `stop_sold` 去重 + plan_legs TRIM 夹整百兜底，后果为废单而非超卖，概率极低。

**A4. 壳重载 fills_seen 重置 → hub 去重键兜底 —— ✅ 通过（边界 P2）**
- hub `append_ledger` 去重键 `(日期[:10], code, side, vol, price)`（`qmt_signal_hub.py:126`），`_LEDGER_LOCK` 锁内串行（:80）；`stop_backfill` 与 `exec_shell` 重报同键互斥（键不含 reason）→ 壳 20:54 重载后重扫当日 deal 不双写，回填行不被重报覆盖。
- 边界：同日两笔**完全相同**成交（同 code/side/vol/price）会被误去重漏记一笔。

**A5. 产物合规（3.6 语法 / GBK / 参数一致性） —— ✅ 通过（仓库产物亲核 + 盘上副本委托方代核一致）**
- `build/strategy_p16_g2_exec.py`：`# coding=gbk` 首行、GBK 编码、无 f-string/海象/match、`BUILD_TAG="20261104-095733"`（:28）、`DRY_RUN=False`（:39）、`EXEC_HM_START=950/END=958`（:44-45）、`SIGNAL_URL=.../signal/g2`（:35）。
- `build/strategy_p16_v13_exec.py`：同 TAG `20261104-095733`（:28）、`DRY_RUN=False`（:39）、**窗口 946–956**（:44-45，与看板「V13 live 0946–0956」一致）、`/signal/v13`（:35）、`ACCOUNT_ID=67014907`（:37）。
- diff 亲核：ff68b81 同步改了源码 + 两个 build 产物（G2 090931→095733、V13 090932→095733），无漏改文件。
- 盘上副本（`D:/国金QMT交易端模拟/python/STRATEGY_P16_G2_EXEC.py` / `STRATEGY_P16_V13_EXEC.py`）由委托方代核：两文件 :28 均 `BUILD_TAG = "20261104-095733"`、`ACCOUNT_ID="67014907"`、URL/窗口/DRY_RUN 与仓库 build/ 一致——**盘上已就位，只是未被加载（见 C④）**。

## 二、C 线：事实核查（逐条）

| # | 核查项 | 结论 | 证据 |
|---|---|---|---|
| C① | 止损线数学 | ✅ 通过 | 113.830×0.93=105.8619≈日志 105.862（%.3f）；102.610 ≤ 105.8619 触发成立（主号日志 09:40:05 STOP HIT / STOP-ORDER ret=0 prtype=11 px=102.30=102.610×0.997 让价 ✓） |
| C② | 回填行 vs 成交逐位比对 | ✅ 通过（双端核验：委托方代核 + 审计人终版亲核，见附录二） | `g2_trade_log.csv` 末行 `2026-11-04 09:58:41,67014907,300223.SZ,SELL,100,102.91,,exec:g2-20261104-12d3356e,stop_backfill`，与日志 09:40:11 成交 100@102.910 逐位一致；首买行 10-30 BUY 100@113.83 同源 |
| C③ | 账本净额 vs POS | ✅ 通过 | 日志 09:40:35 `POS 300223.SZ vol=0 can=0 cost=0.0000`；净额 100(BUY)−100(SELL)=0 对齐 |
| C④ | 盘上/运行态 TAG | ✅ 核实（**关键发现**） | 今晨 09:20:31 实际运行 G2 `INIT BUILD_TAG=20261104-090931`、V13 `20261104-090932`——**不是 095733**。095733 修复版 10:00 `--no-restart` 落盘未加载，待今晚 20:54 自重启生效；今晚 check_running_tag 报 STALE 属预期失真态 |
| C⑤ | 看板/repowiki 一致性 | ✅ 通过 | `全局控制台.md` T-20261103-002 与 repowiki「特殊配置与命令.md」2026-11-04 两段：架构、-7%/day-2/uid 三件、TAG 序列（090931/090932→095733）、事故时间线（09:40:05→09:40:11→回填 stop_backfill）、V13 窗口 946-956，与代码/diff/日志独立复算全部一致；repowiki prov 从 UNVERIFIED 升 VERIFIED 有据 |

## 三、B 线：回归结果 + 漏测清单

**回归（三份输出审计人亲读，均 ALL PASS）**：
1. `_test_exec_shell.py`：rc=0，覆盖 P0 编译检查（GBK/coding/import）+ T1-T16 既有 + **T17 全套**（固定 0.07、触线/整百/uid 恰 10 字符、未触线、day-1、可卖 0、去重、夹取、脏条目、already_applied 双形态、非时段、live 记 stop_sold、ret≠0 不记重试、跨重启去重、跨日清零、tick 异常、信封共存、G2 生成器、V13 FIFO、hub 透传、mirror 缩放）+ **T18a/T18b**（handlebar 级：0 腿计划也落 last_sid 且不下单；止损成交归属上报 1 笔 SELL、不再误判「非本策略」）。
2. `_test_signal_channel.py`：rc=0，26 项全过（hub 装信封/幂等/账号闸/空计划≠清仓/mirror 资金缩放）。
3. `_test_exec_builder_route.py`：rc=0，13 项全过（三路由互不相同、port、REPORT_URL 派生）。

**漏测清单**（按风险排序，建议下迭代补）：
1. **壳重启窗口的止损成交永久漏记**：重启后首 tick `_log_new_fills` 在 fetch 前跑，`last_sid=None` → 止损成交打 FILL? 且 key 进 `fills_seen`（:366-368 无差别 add），次 tick 起被去重跳过，**永不补报**（A1 边界）。T18 假设成交出现在 last_sid 就位之后，未覆盖此形态。建议：`fills_seen` 只记归属成功的，或 FILL? 留痕的 key 暂存待 last_sid 就位后重扫。
2. **hub /report 不可达时止损成交回写**：`_report_fills` 失败仅打 REPORT-FAIL，无重试队列；hub 重启窗口内成交漏记且无自动恢复。建议 pending 队列 + 下轮重试。
3. **0 腿信封 + 非空 stop_watch 并存**的 handlebar 级测试：T18a 的 stop_watch 为空、T17p 的 orders 非空，两形态交叉未钉（生产 09:40 已实弹验证该路径可用，但无离线回归钉住防回归）。
4. 同日两笔完全相同成交（同 code/side/vol/price）被 hub 去重键误并（A4 边界）。
5. 盘中重发计划（mtime 变 → 新 token）后旧止损 uid 失配，靠 can_use 兜底——已知边界零测试。
6. `_build_stop_watch_v13` FIFO 对含 `stop_backfill` reason 行的消费（应正确，无专项断言）。
7. T18 桩 `_HBC` 未实现 `get_full_tick`——止损触发与成交归属未在同一 handlebar run 内联测（分层已覆盖，组合未覆盖）。

## 四、D 线：风险分级 + 窗口期推演

| 级别 | 风险 | 处置 |
|---|---|---|
| P0 | 无 | — |
| **P1** | **窗口期（2026-11-04 盘中至当晚 20:54 自重启前）运行代码 G2=090931 仍带 last_sid 缺陷**：当日剩余交易时段若再触发止损，成交仍会 FILL? 漏记账本。止损**执行本身**（下单/成交/去重）不受影响，断的只是账本回写 | 收盘后 in_session 闸自然停止；若盘中再触发，立即用 hub `/report/g2` 手工回填（append_ledger 去重键防双写）。**明晨必核**：主号 FormulaOutput 两壳 `INIT BUILD_TAG=20261104-095733`（20:54 自重启自动加载）；注意重启会重置运行模式为模拟的历史坑，INIT 缺失或异常按 AGENTS 重启判据处理 |
| P2 | ①A3 同 tick 竞态残余（废单级，非超卖）②A4 hub 去重键同额成交误并 ③hub down 时止损成交回写无重试 ④重启窗口止损成交永久漏记（漏测#1）⑤盘中重发计划 token 失配 | 记录在案；③④ 建议下迭代给 `_report_fills` 加 pending 重试队列 |

**建议修复 diff（下迭代，非本次）**：
1. `_report_fills` 失败时 `_g["pending_reports"].extend(fills)`，handlebar 每轮先重试 pending（成功才清空）——覆盖漏测#2。
2. `_log_new_fills` 对「sid 为空时的本日疑似止损/换仓成交」不进 `fills_seen`（或暂存 `unattributed` 列表，last_sid 就位后重扫）——覆盖漏测#1。
3. 补 T18c/T18d 回归钉住漏测#1/#3 两形态。

## 附录一：委托方独立复核记录（2026-11-04）

以下工作区外证据由委托方（主会话）提取并独立复核，与审计人结论互为印证：

1. **C② 账本侧**：`g2_trade_log.csv` 末行 `2026-11-04 09:58:41 ... 300223.SZ,SELL,100,102.91 ... reason=stop_backfill` 与主号日志 09:40:11 `FILL 300223.SZ 100@102.910` 逐位一致（vol=100、price=102.91、side=SELL）。
2. **A5 盘上一致性**：主号 `python/STRATEGY_P16_G2_EXEC.py` / `STRATEGY_P16_V13_EXEC.py` 两文件 `BUILD_TAG = "20261104-095733"`、`ACCOUNT_ID = "67014907"`、URL/执行窗口/`DRY_RUN` 均与仓库 `build/` 一致。
3. **A1 边界复核**：亲读 `strategy_p16_g2_exec.py:366-368`，`fills_seen.add(key)` 确在归属判定（`mine = bool(sid) and ...`）之前对所有 deal 无差别执行——漏测#1 的新边界发现属实。
4. **回归复跑**：三回归由委托方同日复跑（rc=0 ×3，ALL PASS），与审计人亲读的输出一致。
5. **审计纪律**：审计人不采信看板/repowiki 结论、委托方不采信审计人结论，双方独立复算后交叉比对，四线（A 代码/B 回归/C 事实/D 风险）全部收口。

## 附录二：终版补记（审计人第 5 回合，证据包齐备后 C 线全关闭，2026-11-04 03:21）

审计人拿到委托方提取的完整证据包（主号日志摘录 72 行带原行号、账本末 5 行、hold_dates、双产物参数）后重核，C 线四项从「代核」升为**亲自核验关闭**：

- **C② 账本侧亲核关闭**：回填行 `2026-11-04 09:58:41,67014907,300223.SZ,SELL,100,102.91,,exec:g2-20261104-12d3356e,stop_backfill` vs 日志 09:40:11 成交 100@102.910，side/vol/price/date 逐位一致，token `12d3356e` 与止损 uid `12d3356eST` 匹配。注记：time 字段（09:58:41）是回填写入时刻而非成交时刻（09:40:11），无副作用（SELL 时间不参与 armed/hold_dates 计算），记录在案。
- **C③ 双端闭环**：账本 300223.SZ BUY 100（10-30）− SELL 100（11-04）= 0，与日志 09:40:35/09:46:17/10:16/10:47 四次 POS 扫描 vol=0 对齐。
- **C④ 补充证据**：08:52:25 INIT 为 TAG=20261103-155657/155701（前次重启前产物），09:20:31 才是 090931/090932（当日实跑版本），时间线完整。
- **A2 实弹互斥证据补强**：09:46:11 G2 壳对 V13 两腿成交打 `FILL? …（非本策略，不回写）`，同账号双策略归属互斥实弹验证通过。
- **A5 盘上产物亲核**：`python/STRATEGY_P16_G2_EXEC.py` / `STRATEGY_P16_V13_EXEC.py` 的 `BUILD_TAG="20261104-095733"`、`ACCOUNT_ID="67014907"` 亲核确认（DRY_RUN/窗口值未入证据包，以仓库 build/ 为准 + 日后 INIT 行校验）。
- **新口径注记（记录在案，无实害）**：止损参考成本取账本成交成本 113.830，与持仓快照含费成本 113.9919 差约 0.14%，不影响触发判断；hold_dates 中 300223.SZ=20261030 正确。

终版全文见 `results/_tmp_audit_leader_reply3.txt`（本地存档；gitignore）。

---

## 摘要（≤300 字）

**无 P0。**止损首日改动（88f9ce8+ff68b81）审计通过：①last_sid 提前落地语义安全，与 placed_sids/already_applied/跨重启去重解耦，未引入重复下单或误拦（T18a/T18b 钉住）；②`<token>ST` vs `<token>-N` 归属/去重三件互不误伤，hub 去重键+锁兜住壳重载重报双写；③三回归 ALL PASS（T17 全套+T18+26 项信号通道+13 项路由），产物 3.6/GBK/参数合规、盘上与仓库一致。**最重要发现：今晨实弹跑的是 TAG=20261104-090931（带缺陷版），095733 修复版已落盘未加载**——今晚 20:54 前若再触发止损，成交仍会漏记，需 hub /report 手工回填（P1）；明晨必核两壳 INIT BUILD_TAG=20261104-095733。P2 五项，漏测 7 项已列，建议下迭代补 `_report_fills` 重试队列与 `fills_seen` 归属前置修正。
