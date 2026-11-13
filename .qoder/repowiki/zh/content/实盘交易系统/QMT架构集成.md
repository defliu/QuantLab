# QMT架构集成

<cite>
**本文档引用的文件**
- [AGENTS.md](file://AGENTS.md) — QMT 红线与实盘执行红线
- [全局复利与踩坑日志.md](file://全局复利与踩坑日志.md) — 跨项目踩坑经验（60+ 条）
- [broker/qmt_order.py](file://broker/qmt_order.py) — 防坑版委托模块
- [broker/QMT委托买卖防坑指南.md](file://broker/QMT委托买卖防坑指南.md)
- [broker/qmt_builder.py](file://broker/qmt_builder.py) — QMT 单文件策略生成器
- [broker/local_context.py](file://broker/local_context.py) — 本地验证适配器
- [资金分配总表与约束.md](file://资金分配总表与约束.md)
</cite>

## 目录
1. [引言](#引言)
2. [架构总览](#架构总览)
3. [QMT 策略生命周期](#qmt-策略生命周期)
4. [编码与语法红线](#编码与语法红线)
5. [委托下单链路](#委托下单链路)
6. [订单反查与 pending 跟踪](#订单反查与-pending-跟踪)
7. [持仓与状态同步](#持仓与状态同步)
8. [时间与调度](#时间与调度)
9. [数据与接口限制](#数据与接口限制)
10. [多策略共存与资金分配](#多策略共存与资金分配)
11. [本地 miniQMT 验证](#本地-miniqmt-验证)
12. [故障排查决策树](#故障排查决策树)
13. [章节来源](#章节来源)

## 引言

QuantLab 的生产通道是国金 QMT（迅投 QMT），分两条腿：**纯 QMT 端策略**（ATR 低波 / 黄氏 529 / G2 / 融合 / 全天候，账号 `70180771`）与 **miniQMT（xtquant）策略**（Project_16 LightGBM，账号 `67014907`）；**价值小盘 V2 于 2026-10-13 迁至 `67014907`（QMT 端自包含单文件，与 V1.3 共号但账本独立互不纳管）**。两者共用同一套红线纪律。

> ⚠️ **先看这里**：QMT 实盘 90% 的事故不是策略逻辑错，而是**异步接口误用 + 状态同步断链 + 编码/语法不兼容**。本文档把已付过学费的坑全部固化。

**三条铁律**：

1. 一律复用 `broker/qmt_order.py`（防坑版），**禁止裸调 `passorder`**。
2. 所有 QMT 运行产物必须 GBK 编码，首行 `# coding=gbk`，Python 3.6.8 兼容。
3. 持票账本必须内嵌 `account_id` 戳，不匹配则备份旧档并空仓起步。

## 架构总览

```mermaid
graph TB
    subgraph 研究层
        A1["projects/*/src/*.py<br/>明文源码(UTF-8)"]
        A2["backtest/ 回测验证"]
    end
    subgraph 构建层
        B1["broker/qmt_builder.py<br/>build_qmt_strategy()"]
        B2["build/strategy_*.py<br/>GBK 单文件 + BUILD_TAG"]
        B3["validate_build.py<br/>四道验证闸"]
    end
    subgraph QMT运行层
        C1["init(C) 初始化"]
        C2["handlebar(C) 每根K线"]
        C3["exit(C) 退出清理"]
    end
    subgraph 本地验证层
        D1["broker/local_context.py<br/>LocalContext"]
        D2["xtquant 直连本地服务<br/>行情58610/交易58600"]
    end
    A1 --> B1
    A2 --> B1
    B1 --> B2 --> B3
    B3 -->|字节级上传| C1
    C1 --> C2 --> C3
    A1 -->|UTF-8解码后 import| D1 --> D2
```

**构建产物纪律**：

- 每个 QMT 构建产物**必须带 `BUILD_TAG`**（格式 `YYYYmmdd-HHMMSS`），`build.py` 每次构建自动替换时间戳；`init(C)` 与每日日志/日终报告都要输出该标记，用于核对「本地构建版本 = 模拟盘实际运行版本」。缺版本标记的构建视为未完成。
- 修改源模块后通过构建脚本重新生成产物，**不要手工长期维护产物中的重复逻辑**。
- 生产版不得混入 mock 或测试代码。

**验证四道闸**（`validate_build.py` 固化）：

| 闸 | 检查项 |
|---|---|
| 静态 | GBK 可解码、首行 `# coding=gbk`、`ast.parse(..., feature_version=(3,6))`、无 f-string/walrus/`match`/新式类型标注 |
| 关键标记 | 关键字符串全在（策略名、账号、BUILD_TAG、风控阈值） |
| 腐蚀 | `?` 乱码计数（曾出现 4168 个 U+FFFD 导致「沪深A股」→「????A??」） |
| 功能 | 模块整体 exec + 核心函数单测 |

章节来源
- [AGENTS.md:92-105](file://AGENTS.md#L92-L105)
- [broker/qmt_builder.py:33-120](file://broker/qmt_builder.py#L33-L120)

## QMT 策略生命周期

```python
# coding=gbk
def init(C):
    # 1. 加载 config（不得依赖 __file__）
    # 2. 加载持票账本（校验 account_id 戳）
    # 3. 打印 BUILD_TAG + 生效账号
    # 4. 「启动时执行一次」的盘后任务放这里末尾
    pass

def handlebar(C):
    # 每根 K 线触发；15:00 后不再触发
    pass

def exit(C):
    pass
```

**关键约束**：

- **收盘（15:00）后 handlebar 不再触发**，最后一帧是 15:00。把导出/收盘任务绑在 `now >= '1505'` 会**永不触发** → 改 1500。
- 「策略启动时执行一次」的任务放 `init` 末尾，「盘中定时」放 `handlebar`，两者用标志联动防重复。
- 策略代码粘到 QMT 终端运行后会**自动加密成密文** `STRATEGY.py`，本地改代码必须**重新粘**才生效。
- `_load_config()` **不得用 `__file__` 算路径**（QMT exec 环境 `__file__` 指向运行设备）→ 用候选路径 + 完整 `_DEFAULT_CONFIG` fallback，保证自包含。

## 编码与语法红线

| 类别 | 规则 | 原因 |
|---|---|---|
| 编码 | 首行必须 `# coding=gbk` | QMT 内部文件读写默认 GBK，`# coding=utf-8` 报红线 |
| 类型标注 | 禁止 `dict[str,...]` / `list[str]` / `str \| None` | Python 3.6.8 |
| 表达式 | 禁止 `:=` 海象运算符 | 同上 |
| 语法 | 禁止 `match/case`、f-string | 同上 |
| 函数 | `passorder()` 是**全局函数**，不是 `C.passorder()` | 报 `'__PyContext' object has no attribute` |
| 账号 | 硬编码 `ACCOUNT_ID`，`C.accountid` 不存在 | ContextInfo 无该属性 |
| 依赖 | 只依赖 xtquant/pandas/numpy；第三方 import 必须 try/except fallback | 重装后 `import yaml` 直接崩、策略未初始化却无显眼报错（曾导致 600641 当日跌 8.41% 也未触发硬止损） |
| 变量 | 函数内给全局变量赋值必须先 `global` 声明 | 否则 `UnboundLocalError` |

> ⚠️ **编码腐蚀事故（2026-08-19）**：修复脚本用 `open("w")` + GBK 编码异常，把 ATR build 截断为 0 字节 / 或产生 4168 个 `?`。已改为**原子写入** + pyc 校验 + 字节级 identical 校验。任何部署前必须以 git HEAD 为准。

## 委托下单链路

```mermaid
sequenceDiagram
    participant S as "策略"
    participant O as "qmt_order.py"
    participant Q as "QMT 柜台"
    S->>O: place_order(code, direction, price, volume)
    O->>Q: passorder(23, 1101, ACCOUNT_ID, code, 11, price, volume, C)
    Q-->>O: 返回 0/None（**不是订单号**）
    O->>Q: 短轮询 get_trade_detail_data(acct,'STOCK','order')
    Note over O,Q: ~100ms 异步分配延迟，必须重试
    Q-->>O: XtOrder 列表
    O->>O: 五条硬条件 AND 过滤 + remark 打分
    O-->>S: order_id / None
    S->>S: 登记 pending，进入超时跟踪
```

### 参数与返回

`passorder(opType, orderType, accountid, orderCode, prType, modelprice, volume, ContextInfo)`

- 示例：`passorder(23, 1101, ACCOUNT_ID, code, 11, price, volume, C)`
- `prType=5` 为**最新价**（非对手价，2026-08-27 注释修正）
- **异步接口，正常返回 `0` 或 `None`，不是订单号**。把返回值当 order_id → 0 流进跟踪字典 → 孤儿委托。

### pending 超时策略（2026-08-25 修订）

| 阶段 | 行为 |
|---|---|
| 超时阈值 | **300 秒**（原 30 秒，浙能电力 600023 实盘痛点） |
| 重试次数 | 最多 **3 次** |
| 重试动作 | 撤单 → 按最新价重新 passorder → 更新 `pending['time']` + `pending['retry']` → 继续跟踪 |
| 彻底放弃 | 3 次重试（约 15 分钟）仍不成交，打印「pending放弃」 |

> 🔴 **禁止**出现「30 秒超时即撤单删 pending、永不补单」的写法。

## 订单反查与 pending 跟踪

**反查硬条件只保留五条 AND**：`code / volume / status / direction / time`。

> ⚠️ **`remark` 只能作候选优先级信号，不能硬过滤**。QMT 版本/字段格式一变，硬卡 remark 会让全部委托被误判失败。唯一候选即使 remark 空也返回。

### XtOrder 字段速查

| 字段 | 说明 |
|---|---|
| `m_nOrderID` / `m_strInstrumentID` / `m_strExchangeID` | 订单号 / 代码 / 交易所 |
| `m_nOrderVolume` / `m_nVolumeTraded` | 委托量 / 已成交量 |
| `m_strRemark` | 备注（**仅作打分，不硬过滤**） |
| `m_nOrderStatus` | 54/55/57 = 已撤 / 已废 / 已拒；50 = 未申报 |
| `m_strOptName` | **判方向优先用此字段**（含中文「买入」/「卖出」） |
| `m_strInsertTime` | HHMMSS 字符串 |

- **避免主用**：`m_nOffsetFlag` / `m_nDirection` / `m_strOpType`（未实测）。
- 时间换算：`time.time()` epoch → localtime → `hour*10000+min*100+sec`，与 `int(m_strInsertTime[-6:])` 比较，**-1 秒容差**。
- 待报单（status=50、`m_nOrderVolume` 空）**不能**被 `vol != expected_vol` 误 continue。

### 短轮询参数

`SELL_LOOKUP_RETRIES` / `INTERVAL`（初版 4/0.2s 实测不够，已加到 15/3s）。

> 🔗 **静默断链机理**：设计「限价不成交→撤单→市价重试」，但触发前提是首次限价单反查成功并登记 pending。**反查失败断在最前** → 后续撤单/市价重试分支永不触发。表象「限价单不成交也不换市价」的根因不是缺机制，是反查断链。

### 撤单重下机制（2026-10-13 价值小盘V2 修复口径，build TAG 20261013-144730）

模拟端（国金 QMT）实测暴露根因：**订单对象无 `m_nOrderID`** → 旧 `getattr(order,"m_nOrderID",None)` 恒 None → 日志「未反查到可撤订单」刷 1297 次、撤单/重下/回滚各 0 次、pending 静默空转（旧 `_retry_pending` 取不到 id 即 return，不递增重试计数、不重置时间，永不达回滚阈值）。参考 P16 生产范式与 `QMTDoc\QMT撤单重委托方案调研.md`，统一口径如下：

| 环节 | 正确写法 | 关键点 |
|---|---|---|
| order_id 提取 | `_extract_order_id` 多字段兜底：`m_nOrderID`/`m_strOrderID`/`m_strOrderRef`/`m_strOrderSysID`/`m_strSysid`/`m_nOrderRef`/`m_strUserOrderId` | **`m_nOrderID` 在模拟端不存在**，不能主用；撤单优先用柜台合同号 `m_strOrderSysID`（`_extract_sysid`） |
| 撤单 | `can_cancel_order(oid, acct, 'stock')` 预检 → `cancel(oid, acct, 'stock', C)` | **`cancel` 是撤单唯一入口**；`passorder(24,...)` **不是撤单**（24=卖出，已证伪）；`cancel` 返回 True 仅表示指令送达 |
| 撤单确认 | `_confirm_cancelled` 轮询 4×0.5s，状态 ∈ `CONFIRM_DEAD_STATUS=(53 部撤, 54 已撤, 57 废单)` 才算死透 | 未确认死透前**绝不重下** |
| 下单 | 统一入口 `_place_order`：`prType=11` 指定价 + 激进缓冲 0.02（买上浮/卖下探，按涨跌停 clamp），取价失败回退 `prType=5` | `prType=5` 是**最新价限价单**（忽略 price 参数），非市价 |
| 重下 | `_retry_pending`：无 id → 只递增 retries+重置 time，**不重下**；有 id → 撤单→确认死透才以现价重下，未死透延后 60s 复查 | **绝不乐观重下**；安全设计保证 `cancel` 不可用时只延后+最终回滚，不会重复下单 |

> ⚠️ **上线前置**：模拟端 `cancel()`/`can_cancel_order()` 可用性需探针实验验证后再信任撤单路径。
> ⚠️ **P0 双实例教训（2026-10-13 实测，待拍板）**：同一策略日志出现**两个 `[init]`**（10:34:54 实例A 下单 23 只、10:35:39 实例B 下单 41 只，同 build），23 只票被重复下两笔活单。部署后必须核对日志 `BUILD_TAG` **且确认仅一个实例在跑**。

### 账户资金字段映射（国金 QMT）

| 语义 | 字段 |
|---|---|
| 总资产 | **`m_dAssetBalance`**（`m_dTotalAsset`/`totalAsset`/`m_dTotal` 均不存在） |
| 可用资金 | `m_dAvailable` |
| 持仓市值 | `m_dStockValue` / `m_dInstrumentValue` |

> ⚠️ `m_strStatus` 实测显示「登录失败」但通道正常，**不要据此判断通道状态**。fallback 链写错会把可用资金误当总资产。

## 持仓与状态同步

### 孤儿持仓（最危险）

**定义**：账户有票、但持仓文件没记录 → 卖出引擎不评估这只票 → **止损/止盈永不触发**（603283 -7.7% 硬止损当天没卖）。

**修复**：从账户全量持仓纳管（`get_holdings()` 取 volume>0 且不在 `_g_my_codes` 的票，成本取 `m_dOpenPrice`）；卖出评估每轮前补一次 sync（幂等）。

> 坑：init 首帧调 sync 时 QMT 交易通道未就绪可能空返 → 需要后续轮次兜底补纳管。

### 清仓票当天赖在持仓表

**根因**：成交确认后 pop 被 `if pos.volume <= 0` 卡住——`get_position` 读 QMT 端缓存，卖出成交后缓存刷新延迟（秒~分钟级），当天 volume 仍是旧值。

**修复**：pop 改**无条件** + 成交确认后立即写持仓文件 + 缓存仍显量时打 warning。

### 持票账本 account_id 戳（2026-08-23 立红线）

```mermaid
flowchart TD
    L["加载账本"] --> C{"有 account_id 戳?"}
    C -->|无| B["备份 .bak_acct_nostamp_&lt;ts&gt;<br/>空仓起步 + 打 [!] 警告"]
    C -->|有| M{"戳 == 当前 ACCOUNT_ID?"}
    M -->|否| B2["备份 .bak_acct_&lt;旧戳&gt;_&lt;ts&gt;<br/>空仓起步 + 打 [!] 警告"]
    M -->|是| OK["正常加载"]
```

**覆盖范围**：ATR EW build、V2 源+build、P13 源+build、Project_16（2026-08-28 补齐，逻辑集中在 `qmt_config.py` 的 `append_trade_rows` / `load_trade_log_rows` / `load_capital_pool`，7 个调用方接入）。

> 起因：远程 config 里 `account_id` 未随迁号同步 → 八笔买入零成交、账本出现 8 只幻影持仓、季度键被锁死整季不再建仓。

### 账户 position 是唯一真相

QMT 远程 position 可能是 `CPositionDetail` 对象，字段是 `m_strInstrumentID` / `m_strSecurityCode`（**非 `m_strCode`，且无 `.get()` 方法**）。曾出现 `'CPositionDetail' object has no attribute 'get'`。

> 对账纪律：**deal 反查空不再等于未成交**。买入/卖出撤销前查账户 position 兜底（三态：有货保留 / 无货才撤销 / 查询失败保守保留）。

## 时间与调度

| 规则 | 说明 |
|---|---|
| **必须用 `C.get_current_time()`** | 设备 CMOS 电池没电、断电后时钟错乱，`datetime.now()` 会按错时钟触发尾盘 |
| 三级兜底 | 行情时间 year>=2020 → K线末根日期 → 设备时间 + 警告 |
| 相对计时 | 冷却/耗时用 `time.time()`，不受设备时钟影响 |
| 启动日志 | 打 `[时间校验] 行情时间=... 设备时间=...` |
| 15:00 后 | handlebar 不再触发，收盘任务改绑 1500 |

## 数据与接口限制

| 限制 | 事实 | 应对 |
|---|---|---|
| 财务字段 | `C.get_market_data_ex` **不支持** pe_ttm/pb/circ_mv（返回 NaN） | 从 astock parquet 预生成 CSV，策略 `pd.read_csv` |
| parquet | QMT Python 3.6.8 **无 pyarrow** | 数据源用 CSV |
| 换手率 | `C.get_turnover_rate()` **不存在** | 捕获 AttributeError 后跳过换手率过滤（fail-open） |
| 成交/委托 | 模拟端 `get_trade_detail_data` **只保留当日**，隔日查不到 | 每日收盘导出 CSV 到 `D:/QMT_POOL/` 是**刚需不是便利** |
| 分钟线 | 1min/5min 历史深度仅近 1 年（服务器端硬上限，与 start_time 无关） | 日线可到 2010；分钟级任务用 astock（1min 从 2009-01-05） |
| 单位 | `circ_mv` 单位是**万元**，30 亿 = 300000 | 换算时注意 |
| 新设备 | 解释器在 `bin.x64\pythonw.exe`（非 python 目录），自带 numpy/pandas/xtquant，**唯一缺 pyyaml** | 必拷 `strategy_main.py`（GBK，二进制拷）+ config；历史 K 线需补 ≥120 交易日 |

### 导出逻辑独立部署

主策略只做交易 + 日志/对账/SAFEMODE；导出成交/持仓/资金 CSV **独立成可部署文件**（`数据导出.py`，K线1分钟，init 即导出）。Why：导出 bug 会牵连主策略；独立部署可单独更新/重启不影响交易。

### 日志排查

| 项目 | 位置 |
|---|---|
| 业务日志（策略 print） | `XtClient_FormulaOutput_YYYYMMDD.log` |
| 引擎层 INFO | `XtClient_Formula_*.log`（**不含业务 print**） |
| 编码 | FormulaOutput 是 **UTF-8**（源码 GBK 但落盘 UTF-8），用 GBK 解会乱码 |
| 日期可信度 | CMOS 错乱时 `strategy_log_*.txt` 文件名不可信，看内容 `today=`（行情时间） |

> 「卖出只在 10 点触发」是**静默假象**——卖出评估全天有效，`[卖出评估]` 每票每天首次去重打印造成错觉。排查「没卖出」要看心跳行/每个操作点日志。

## 多策略共存与资金分配

### 虚拟子账户模型

同一共享账号下各策略**不是物理隔离**，靠约定 + 代码纪律实现逻辑隔离：

- **各策略只认自己的钱**：买入规模 = `本策略 NAV / n_target`，`NAV = 本策略持仓当前市值（含浮盈）`，与账户里别人占了多少现金无关。
- **账户现金只是结算介质**：买时若账户现金不足（被别的策略用了），订单失败 → 下根 K 线重试，**不抢占别人的钱**。
- **各策略只动自己的票**：再平衡只买目标里自己没有/不足量的票、只卖自己 ledger 里不再在目标中的票（且只卖自己记录的量）。

> ⚠️ **唯一无法靠代码根治的限制**：虚拟子账户能防止本策略去抢别人的钱，但**同一共享账户无法物理阻止别的策略花掉「你的 10 万」**。要真物理隔离必须开子账户/多模拟账号。

### 三条硬规则

1. 每个策略锁定独立 `capital_base`，绝不抢占他人资金、绝不纳管/卖出他人持仓。
2. **`Σ 各策略 capital_base ≤ 账户实际总资产`**（最重要）。超额 = 多策略互相抢现金、买入普遍失败。
3. 改了分配必须跑 `python scripts/check_capital_allocation.py`，**退出码 0 才许部署**。

### 双账号并存（2026-08-25 用户确认）

| 账号 | 用途 | 通道 |
|---|---|---|
| `67014907` | Project_16 V1.3；**G2桥 / 融合桥（2026-10-22 由 70180771 迁入，外部 xtquant 直连下单）**；~~价值小盘V2（2026-10-22 清仓退出，28 只全成、已实现 −1188.08 元 / −4.36%）~~ | miniQMT / xtquant（V1.3 + G2 + ENS）；内置风控 V13/G2风控/ENS风控 |
| `70180771` | ATR低波 / 黄氏529 / 全天候 | 纯 QMT 端文件桥（**未开通 miniQMT**） |

> ⚠️ 此前「67014907 已停用、全策略换号 70180771」的说法**已被推翻**。哪个策略用哪个号必须严格对应，**引用错号会废单**。Project_16 的 build/脚本引用 `67014907` 属正常。

> 🚫 **`70180771` 未开通 miniQMT（xtquant）功能（2026-10-22 用户确认 + 实测）**：外部 Python 用 xtquant 连该号时，`trader.connect()` 返回 `0`（看起来连上了），但 `subscribe()` 返回 **`-1`**、`query_stock_asset()` 返回 **`None`**、持仓/委托/成交全为空。**这不是链路故障、不是 QMT 未启动、不是 session_id 问题**，而是账号本身未授权 miniQMT 通道。该号下所有策略一律走 QMT 客户端内置策略引擎 + `D:/QMT_POOL/` 文件桥。**禁止再用 external Python + xtquant 连 70180771 做「连通性排查」——做了也是白做。**

### 单账号三策略并存（V1.3 / G2 / ENS，2026-10-22 起）

67014907 上三策略同跑，**归属靠各自独立成交账本 + 独立 remark**，绝不交叉纳管：

| 策略 | 成交账本 | 买入 remark | 卖出 remark | 待补价队列 |
|---|---|---|---|---|
| V1.3 | `Project_16/data/qmt_trade_log.csv` | `planA_new_top` | `traework_rebalance` | `data/qmt_pending_fills.jsonl` |
| G2 | `D:/QMT_POOL/g2_bridge/g2_trade_log.csv` | `p16_g2_new` | `p16_g2_risk` | `g2_bridge/g2_pending_fills.jsonl` |
| ENS | `D:/QMT_POOL/p16_ensemble_bridge/ens_trade_log.csv` | `p16_ens_new` | `p16_ens_risk` | `p16_ensemble_bridge/ens_pending_fills.jsonl` |

- **下单**：外部 `rebalance_g2.py` / `rebalance_ens.py` → `xt_exec.execute_orders()` → `order_guard.order_with_guard()`（轮询成交/撤单重试/涨跌停跳过/成交均价回填）。`order_guard.configure(cfg, pending_file)` 注入各策略 config，不调用时 V1.3 行为零变化。
- **持仓推导**：只认本策略账本 BUY-SELL 净额 + FIFO，**绝不读账户全量持仓判定归属**（含他人票）。账本 `account_id` 戳不符 → 自动备份 + 空仓起步。
- **风控**：内置（拍板 A）。内置策略 `SIGNAL_ENABLED=False`（信号由外部算 F1~F6），只保留 tick 级 STOP 7% / TP 15% / TRAIL 8%。内置卖出不回写文件 → 由 `Quant_P16_SyncDeals`（09:00）用 `archive/trades_<date>.csv` 补记。
- **归档**：`archive_daily_orders.py`（15:58）把当日 orders/trades/positions 落 `data/archive/`——QMT 隔日清空，不落盘即永久丢失（301536.SZ 教训）。**注意 `query_stock_trades` 在 67014907 会 HANG，必须走 orders 的 traded_volume/traded_price 口径**。
- **⚠️ 内置风控的归属绑定必须认「外部 remark」（T-20261023-002，集成 P0 修复）**：内置侧原按自身 `ORDER_REMARK_ALL`（`P16G2I桥` / `P16ENS桥` / `P16V13风控`）反查当日 order 建立白名单，而外部下单写的是 `p16_g2_new` / `p16_ens_new` / `planA_new_top` → **白名单永远漏新票 = 新仓零止损覆盖**（T-20261020-005 同型）+ `risk_sold` 重建漏项（重启可能重复卖出）。现三份内置产物统一为：
  1. 声明 `EXTERNAL_REMARK_BUY` / `EXTERNAL_REMARK_SELL` / `ALL_REMARKS = ORDER_REMARK_ALL + EXTERNAL_REMARK_ALL`；
  2. `init` 扫当日 order，凡 remark 命中 `EXTERNAL_REMARK_BUY` 的票**自动并入白名单**；
  3. `_late_bind_whitelist(C)`：被动模式下每 **30s** 重扫当日 order + 重建持仓，一旦账户出现白名单内持仓即**自动解除被动**继续风控（解决 09:00 init 空仓 → 09:50 外部买入 → 内置永远 passive 的死锁）；
  4. `risk_sold` 重建改用 `ALL_REMARKS`（内置 + 外部卖出都计入已卖）。
  > 因此 `*_CODES` 白名单常量不再是唯一来源，只是「无当日委托时的冷启动快照」。**但 QMT 当日 order 隔日即丢**：若持仓已存在且策略隔日重启，仍须人工把持仓代码填回 `*_CODES`。
  > 当前版本：`V13=20261023-110053` / `G2=20261023-105529` / `ENS=20261023-105530`，三者 `*_CODES=()`（67014907 已全清，始于空仓）。

### 特征口径（易混淆，2026-10-22 澄清）

| 口径 | 特征数 | 用途 | 位置 |
|---|---|---|---|
| **现役生产 `g2_strong_real`** | **43** = 27 v3 基础 + 6 enh 慢变量 asof + 10 g2 增强 | **外部信号层实际使用**（G2/ENS 均为此） | `train_g2.py` / `deploy_predict_g2.py` |
| **沙箱内产版（B21）** | **21**（`FEATURE_ORDER`） | QMT 内置 Python 现算，**已随 `SIGNAL_ENABLED=False` 成死代码** | `vendor/g2_features_qmt.py` |

> ⚠️ `vendor/g2_features_qmt.py` 的 21 个**不是** G2 全部特征，是沙箱精简集。误把 21 当现役口径会低估策略能力。

**两版收益对照**（`results/B21_干净对比_生产评分卡口径_20261018.md`，2024-07~2026-09，slip 0.1%，t0_close）：

| 信号层 | 年化 | 夏普 | 回撤 |
|---|---|---|---|
| B21 内产版（21f + prob≥0.60） | +5.84% | 0.44 | −16.6% |
| 现役 43f 简化红线（prob≥0.60） | **+12.26%** | **0.86** | −15.0% |
| 现役 43f 生产评分卡 SC60（F1~F6） | **−3.87%** | −0.19 | −22.5% |

**两条反直觉结论**：①43 特征配简化红线是 21 特征的 2.1 倍收益；②同一 43 特征下，**评分卡 SC60 反而比简化红线差 16.1pp**（本窗内评分卡红线是负 alpha 来源）。当前实盘按拍板 F 用 F1~F6 是为「保持生产口径一致」，非收益最优；是否切简化红线见方案 §8.2 遗留项 J。



## 本地 miniQMT 验证

用 `xtquant` SDK 在外部 Python 直接驱动策略的真实选股/评分函数，免去「改完→部署远程→等交易日」的长周期（远程一天只能验证一次，本地 10 秒一次）。

**三步**：

1. **只读探针**：验证行情/交易链路、账户、样本行情（**绝不下单**）。
2. **本地实跑**：`LocalContext` 适配器把策略 `C.*` 映射到 `xtdata`，UTF-8 解码源文件后 `import`，调策略真实选股函数实跑。
3. **判读**：`筛选完成: X只` 与拒绝统计（数据不足 / ATR过高 / 换手越界 / 换手未知）。

> 🔴 **必踩坑**：源文件头标 `# coding=gbk` 但**实为 UTF-8**（部署时才由构建脚本转 GBK）。本地 import 必须 `_raw.decode('utf-8')` 并改文件头，否则中文 `'沪深A股'` 字面量被改坏 → 返回 0 只，误判成「0 候选」。

**能力边界**：

| 本地能验证 | 必须上远程 |
|---|---|
| 选股/评分管线是否通 | `is_last_bar()` 守卫（依赖历史 K 线回放） |
| 换手率 fail-open 是否生效 | 真实换手率 1–8% 过滤（xtdata 无 `get_turnover_rate`，本地只触发 fail-open） |
| ATR/成交额/数据过滤 | 真实下单 / SAFEMODE |
| 参数调整后候选数量与排序 | 持仓纳管反查、全天调度/心跳节奏 |
| 编码/导入/适配器问题 | — |

**实测（ATR 低波）**：全市场 5206 只实时数据，9.9s 扫完，`筛选完成: 3 只`；换手越界 0、换手未知 3337（本地无换手 API，fail-open 放行）。

## 故障排查决策树

```mermaid
flowchart TD
    Start(["实盘异常"]) --> Q1{"策略在跑吗?"}
    Q1 -->|否| A["看 XtClient_FormulaOutput_*.log<br/>确认 [trade]start trading mode<br/>+ [策略名] 初始化完成<br/>+ cooling-off 三连"]
    Q1 -->|是| Q2{"日志显示下单了吗?"}
    Q2 -->|否| Q3{"日志完全空白?"}
    Q3 -->|是| B["查 volume&lt;100 死区<br/>股价×100 vs per_stock_amount"]
    Q3 -->|否| C["看拒绝统计<br/>停牌/ATR/换手/资金池"]
    Q2 -->|是| Q4{"成交了吗?"}
    Q4 -->|反查失败| D["查轮询次数/间隔<br/>对比主日志 processOrderIDResp 时间差"]
    Q4 -->|pending超时| E["确认重试机制<br/>300s×3次是否生效"]
    Q4 -->|成交但账本无| F["account_id 戳是否匹配<br/>position 三态兜底"]
```

**通用排查顺序（下单类）**：策略没下单 → 先确认策略在跑 → 再看持仓可卖量（老挂单占 `enableAmount=0`）→ 最后看触发逻辑。

**事故模式速查**：

| 表象 | 根因 |
|---|---|
| 「订单号无效(0)，清理」循环挂死 | 把 passorder 返回值当 order_id |
| 买卖反查失败但 QMT 实际成交 | ~100ms 异步延迟，轮询不足 |
| 限价单不成交也不撤单换市价 | 反查断链，pending 无对象 |
| 止损/止盈永不触发 | 孤儿持仓（账户有票、账本无记录） |
| 全天零委托但日志显示「再平衡完成」 | 盘前空 bar 误判停牌 + 季度键死守卫 |
| 账本幻影持仓 | account_id 戳不匹配 / 远程 config 未同步 |
| 中文显示 `????A??` | 编码腐蚀，禁止部署，回退 git HEAD |
| 实盘评分卡 SC_F2/SC_F5 恒值（评分坍缩） | **死代码防线**：A 静态扫描 `scripts/scan_deadcode.py`（P1 建列后判 / P2 passorder 真值）+ build 前置；B 健康监控 `scripts/check_scorecard_health.py`（SC_F2/F5 坍缩→error 告警；2026-10-06 T-20261006-001 起快照新鲜度按**交易日延迟**口径、live 日志 5 交易日窗口、假期预生成副本自动语义标注，国庆 10-01~10-07 不再假阳）；C 快照回放回归 `data/schedules/test_g2_rerun.py`；D deploy_predict_g2.py 落盘前 FAIL-LOUD 断言。调度：B 每日 20:15 / A 周六 09:00 / C 周六 09:10（2026-09-20 落地，事故 T-20260919-002） |
| 当日选股结果异常但落盘产物健康（运行时执行偏差盲区） | **每日复跑对比（T-20260920-001，2026-09-20 晚扩展 ENS/V1.3 三臂覆盖）**：`g2_candidates_night.ps1` 20:05 deploy 后固化 `data_live/snapshot_g2_<runDay>.parquet` + `data_live/snapshot_v13_<runDay>.parquet`；`data/schedules/compare_g2_daily.py` 20:10 备份基准 → 重放对比 G2 臂（ts_code 排序 + SC_F2/SC_F5 逐位）与 ENS 融合臂（`--ensemble --ens-live`，ts_code 排序 + total_new 逐位，Tushare 主源不一致=error / 新浪兜底仅记录 / 未知=warn）；`data/schedules/compare_v13_daily.py` 20:12 重放 `deploy_predict.py --model v3 --top-k 10` 对比 V1.3 臂（model_prob/score_total/SC_F1~6/combo 逐位，纯离线确定性任一不一致=error）。调度：周一~五 20:10 G2 `Quant_P16_G2RerunCompare_Daily` / 20:12 V1.3 `Quant_P16_V13RerunCompare_Daily`（2026-09-20 落地，20260918 历史复跑 G2/V1.3 PASS；ENS/AB 臂抓到并修复 `SC_F2` KeyError，且暴露 09-21 ENS 候选仅 1 只——已用修复版重生成 10 只池）。**F7 防污染（2026-09-28~29 演进，详见 Project_16 知识卡「候选可审计性机制」）**：两个 compare 脚本 + `test_g2_rerun.py` 均在重放前备份基准（`.compare_base`/`.rerun_base`）→ 内存对比 → 恢复原件（copy2 保留原 mtime），原件本不存在而重跑新建则删除；**恢复一律 `try/finally` 兜底 + per-item 异常隔离，打印子进程 stdout 用 `_safe_print` 降级**——子进程输出按 utf-8/replace 解码必含 `\ufffd`，GBK 控制台 `print` 必抛 `UnicodeEncodeError` 且崩点恰在重放后/恢复前（ENS 臂重放还会重写 G2 主目录 csv+md，崩在恢复前 = 次日实盘吃污染候选） |
| 三策略持仓只数是否最优（TOP_N=2 现状） | **持仓只数论证 + 执行落地（T-20260921-003，2026-09-21 拍板，09-22 复核）**：DE 网格 3 臂×7 档 TOP{2,3,4,5,6,8,10}=21 组（官方引擎 fixed 口径红线60/N10/EXIT=fixed，产物 `results/grid_top_n_20260921.csv` + `results/持仓只数最优论证_20260921.md`）+ TRAE 独立审核 + 与 R8（live_trail）两口径交叉——**一致证实 K=2 非最优**：V1.3→TOP6、G2→TOP3、融合→TOP6；公共稳健 K=4~5。**实盘已拍板升级 TOP_N=3/5/5（G2=3 / V1.3=5 / 融合=5）**，仅改 TOP_N 不动 capital_allocation 额度。纸面统计/降级闸/季评脚本按臂实盘 TOP_N 过滤（`paper_forward_downgrade.ARMS` = G2:3/V1.3:5/ENS:5，2026-09-22 参数化）。联动两点仍在案：ENS 欠配 26%、单日换手 30% 红线结构性冲突 |
| TOP_N 上调后 G2/ENS 补仓资金不足（老仓占满资金池、「只补空位」口径 avail≈0 买不进新票） | **G2/融合 动态等权对齐 V1.3（2026-09-22 落地，回报补仓资金从哪来）**：`rebalance_g2.py`/`rebalance_ens.py` 由「只补空位」改为 **每只目标市值 = 资金池×deploy/TOP_N**（G2 用大盘门控 DEPLOY_PCT=0.98、融合用固定 1-RESERVE_CASH_PCT=0.98（2026-10-03 T-20261003-006 由 0.95 上调））；kept 超配（实际>目标）→ SELL 减仓释放资金、新晋→建仓到目标股数，**先卖后买**；无大盘门控的融合顺带修复「预算用资金池总额未扣保留现金」的超敞口 bug（G2 早修 T-20260903-019 未同步）。**口径注意**：此实盘等权与回测引擎 `scan_rotate_cost_real.py`「只补空位」不同，历史回测数字须标注口径前提。保留到期制/降级闸/互斥/低开校验/先卖后买护栏不变 |
| V1.3（miniQMT 67014907）换仓 09-22 全天 0 单（buy=[]/guard_note=[]/executed_live=true，误以为 miniQMT 故障） | **`--top` 参数重载 bug（T-20260922-003，2026-09-22 修复）**：上游（09:45 开盘复核 + 10:05 guard.ps1）把 `--top` 当「T 档」传（T=0 清仓 / T=1 半仓1只 / T=2 满仓），`rebalance_daily.py` 同步把 `args.top` 当「目标持仓数/选股数」。TOP_N=2 时 T=2 传 `--top 2` 恰好相等无碍；TOP_N 上调到 5（T-20260921-003）后 → 选股只取 top2、已持 2 只时新增名额 `slots=2-2=0` → 0 单。**修复**：`rebalance_daily.py` 加 `eff_top = args.top if args.top < 2 else TOP_N`，选股只数/持仓名额用 `eff_top`，`args.top` 保留档位语义（T=0/1 清仓半仓不变）。验证：`--top 2` 复跑 dry-run 产出 2 笔买入 PASS。**MiniQMT 功能无恙**，09-23 起 09:45 `--top 2`→eff 5 正常补足到 TOP_N=5。G2/ENS 两桥直接读 `G.TOP_N` 不受此 bug 影响。教训：参数勿一参两义（档位语义叠加数量语义），改 TOP_N 前须排查所有按旧 TOP_N 硬编码/隐式复用的调用方 | 
| 周更门禁 FAIL 回滚后仍报「模型被改动但未登记」（绑定半吊子回滚） | **绑定同步回滚机制（T-20260922-001 B2，2026-09-22）**：09-21 周更 promote 上线候选 → 策略层门禁 FAIL → `run_scheduled.ps1` 只回滚正式模型文件、未回滚 `model_panel_binding.json` → verify 报绑定不一致。修复：①`promote_model.py` 提升前自动备份绑定（`model_panel_binding.json.bak_<stamp>`）；②`run_scheduled.ps1` 门禁 FAIL 回滚分支同步回滚绑定。**规则：回滚链路必须覆盖该资产登记的全部真相源（模型文件+绑定+指针），只回滚文件=半吊子回滚**。绑定 gap 设计内预警：面板超前绑定 >7 天 verify 会告警「模型待周更 promote」（候选被双门禁拒绝属设计行为，下轮重训过门禁后自愈，不放宽阈值） |
| 09-21 周训「正式模型仍 09-14」被误判为任务执行失败 | **三处证据核实为「门禁有意拒绝，非任务失败」（T-20260923-006，2026-09-23 落盘）**：①计划任务 `quant_weekly_retrain` LastRun=2026-09-21 17:00 **LastResult=0**、NextRun=09-28 17:00（任务成功）；②日志 `data/schedules/retrain_20260921_170003.log` 220 行完整（17:00 启动→19:42 结束，含 train_optuna/auto_promote/gate/g2 全链）；③正式模型 `lgb_model_v3.txt` mtime=09-14、MD5 与 `models/bak/lgb_model_v3_pre_retrain_20260921_170116.txt` 完全一致（回滚成功）。**V1.3**：候选 6617 树 → 模型层 PASS 短暂上线 → **策略层门禁 FAIL**（excess +0.0008 < live +0.0011，差 -0.0003 > 容差 +0.0002）→ 18:41:26 **有意回滚**——设计内 fail-loud。**G2**：enh 面板陈旧（落后 10 天）被 `check_enh_freshness` 硬门禁阻断，亦非任务故障。**防误判记录四处**：`results/周训执行核实报告_20260921.md` / `VERSIONS.md` 0921 批注 / `PROJECT_MEMORY` 核实小节 / 全局控制台 T-20260923-006。**规则：见「正式模型停在旧版」先查 binding 的 `gate_rejected` 与核实报告，勿直接定性周训调度故障** |
| 09-23「V1.3 持仓仍 2 只 + 自动化仍判 TOP2」被读成「TOP_N=5 没生效」 | **T 档 vs 持仓只数语义澄清（T-20260923-007，2026-09-23 落盘）**：①「TOP2」来自 `market_tier.py` 的 `tier/top` 字段与任务 message「tier=2 → --top 2」——**均为 T 档位（0清/1半/2满），非目标持仓只数**；`rebalance_daily.py` 收到 `--top>=2` 后归一 `eff_top=TOP_N=5`（T-20260922-003 修复），实际持仓上限看 JSON 的 **`eff_top` 字段**（09-21/22 dry 复跑实测 tier=2/eff_top=5 PASS）。②持仓仍 2 只主因：09-23 过红线58 票数=0（max total=51）→ 宁缺毋滥 early return 连到期持仓保留；09-21 曾 6 票过线但受当时未修 `--top` bug 截断为 2。③防误读三处同步：`market_tier.py` docstring+JSON `semantics` 字段+`--top` 建议行加「T 档位非持仓只数」；`rebalance_daily.py` dry/live JSON 均增记 **`tier`+`eff_top`**（tier=档位、eff_top=归一后持仓上限）；`定时任务迁移配置明细_WorkBuddy.md` §三-1 步骤2/3 加语义澄清。**规则：读到 tier/top=2 一律先查同 JSON `eff_top` 与 `TOP_N`，禁止直接当持仓只数解读** |
| B2「模型-面板同步」反复 FAIL（门禁每次拒绝 → gap>7 → 每天 FAIL 直到下次周更，结构性循环） | **门禁拒绝感知 + 策略层 BEFORE promote（T-20260923-005，2026-09-23 彻底修复）**：①`verify_model_panel_sync.py` 读 binding 的 `gate_rejected{at,layer,candidate,reason,next_retrain}` —— gap>7 但拒绝在期望重训窗口内（`next_retrain>=今天`）→ **WARN/exit 0**（设计内等待，非故障）；超期未 promote → 恢复 FAIL（真·周更失败）；树数/mtime 不一致仍硬 FAIL。②`run_scheduled.ps1` V1.3 **策略层门禁 BEFORE auto_promote**（PASS 才进模型层；FAIL=从未 promote，只写 `gate_rejected`，无需回滚任何文件，消除「半吊子回滚」窗口）。③G2 门禁补传 `--live $g2LiveBak --live-meta $g2OldMeta` + `gate_strategy_layer.py` 缺省解析防御（candidate==指针时回退 `trial.prev_model`，否则 exit 1）——修复 P1「promote 后自比较恒 PASS，`--rollback` 死代码」。④`nightly_check.py` B2 解析输出含 `WARN` → 状态记 WARN 不记 FAIL。⑤`promote_model.py` 成功 promote 重写全新 binding → `gate_rejected` 自动清除。**回溯**：09-21 拒绝已补写，`next_retrain=2026-09-28`。**验证**：verify exit=0 WARN、nightly check_b FAIL=0 WARN=1、4 文件 py_compile OK、ps1 BOM EF BB BF + PARSE_OK。**规则：告警系统必须区分「系统故障」与「设计内等待」，否则结构性循环会被误报为反复事故** |
| enh 面板重刷被「turnover_rank 精确复现 <99%」误拦（数据 vintage 升级 vs 口径漂移不分） | **门禁分级放行（T-20260922-001 B5，2026-09-22）**：09-14 E 盘离线包全量替换主库后，旧面板末日由「增量反推（float_share 旧 vintage ffill）」变「主库原生 turnover_rate」→ 精确复现崩但每日 Spearman 0.997+。`refresh_panel_enh.py` 门禁改为：4 事件特征仍要求 ≥99% 精确复现；turnover_rank <99% 时查 Spearman，**≥0.98 判「数据源 vintage 升级」放行、<0.98 仍 FAIL**。规则：数据 vintage 升级表现为「精确复现崩、秩相关仍极高」，门禁必须区分两者，否则每次数据升级日必误拦 |
| G2 评分卡 SC_F1/F3/F6 唯一值数=1（20260924_g2_top10.csv） | **三根因分立（T-20260924-001，2026-09-24 收口；方案 A+C 已于 2026-09-25 执行）**：①**SC_F6=主库数据源失效**：`MAIN_DAILY` max=2026-09-11 滞后 12 天 → est reindex 全 NaN → `score_f6` nan→5.0；`scorecard_real` est 非 None 即整列用 est、不按行回退快照 pe_ttm（快照 pe 67% 非空本可兜底）；Updatedata 最新仅 8.31-9.4。**✅ 已修（2026-09-25）**：`deploy_predict_g2.py` est 构建后加命中率自检——`est["pe_ttm"]` 非空率 <50% 判主库滞后 → `est=None` 走快照 `pe_ttm`/`turn_ma5` 兜底（build_g2_daily EPS 反推 T 日口径，误差 0.00%）；AB/ENS 臂同判定；**不动回测共用的 scorecard_real，回测口径零影响**；验证 Top100 SC_F6 恒 5.0 → 5 档分布、均值仍 5.0 无方向偏移；主库新鲜（≥50%）时行为不变。②**SC_F3=面板宇宙覆盖断裂**：`feature_panel_v3_enh` 09-23 仅 2791 只（v2 dropna BASE_FEATURES 收缩），快照 5839 只 map 后 52.2% 事件列 NaN，**top10 全部 0/10 不在面板** → `_score_f3` 恒 4.0；面板内事件列本身 0% NaN。**✅ 已修（2026-09-25）**：`deploy_predict_g2.py` `_fill_f3_events` 评分池副本 fail-safe（predict 后填、模型输入/输出零变化，PIT 口径同 build_features_v2；重放 F3 nunique 1→4、红线穿越 0→7）。**首跑核对 PASS（20:05）**：夜志 `[F6]`/`[F3]` 双行 + 产物 n=7 与干跑逐位一致；附带：①假日夜脚本次日副本按 $runDay 找源必跳过（产物按 target 命名）→ 已手工补 0928 四副本、ps1 根因待拍板；②health 按文件名最大者选文件假日会查到旧副本；③schtasks LastResult 经 `powershell -Command` 包装 exit 2(warn)→1 与 error 不可区分，判定须复跑 `--no-send` 或看飞书卡级别。③**SC_F1=分档桶效应非数据源（不修）**：pos_250 健康，top10 全落 <0.72 档 → 恒 8.0。F2/F5 主源健康（Tushare+sina，FAIL-LOUD 未触发）。**规则：SC_F6 恒 5.0 先查 MAIN_DAILY max 与 est（修复后应触发兜底日志 `[F6] 主库 est 命中率 x% → est=None`）；SC_F3 恒 4.0 先查候选是否在 enh 面板宇宙内；F1/F3/F6 warn≠F2/F5 error 事故复发** |

## 章节来源

- [AGENTS.md:92-160](file://AGENTS.md#L92-L160)
- [全局复利与踩坑日志.md:9-167](file://全局复利与踩坑日志.md#L9-L167)
- [broker/QMT委托买卖防坑指南.md](file://broker/QMT委托买卖防坑指南.md)
- [资金分配总表与约束.md:1-45](file://资金分配总表与约束.md#L1-L45)

## 2026-11-13 更新：引用报告已归位 docs/reports/（P2，T-20261112-004）

**引用报告归位（P2，T-20261112-004，commit `9634a3a`）**：本卡引用的 `定时任务迁移配置明细_WorkBuddy.md`（§三-1 步骤2/3 T 档语义澄清）已随根目录报告批量归位移至 `docs/reports/`；引用以 `docs/reports/` 新路径为准，内容不变。

## 2026-11-13 更新：AGENTS/看板行号引用漂移统一说明

<!-- prov
口径: 工程计数（文件数/行数/规则数）与路径映射，非收益口径数字
来源: 2026-11-13 当前 `git status`、`.gitignore`、`AGENTS.md`、`全局控制台.md`、`docs/board/`、`docs/rules/` 与本批次验证脚本输出
复算: `git status --short`、`git check-ignore --no-index`、`scripts/workspace_hygiene_check.py --json`、`scripts/repowiki_provenance.py lint/check` 的 rc 与产物；本批次 append 后再跑 provenance `check`
校验: VERIFIED
-->

- 2026-11-13 行号漂移统一说明：本卡历史正文中的 `AGENTS.md:L..`、`全局控制台.md:L..`、`file://...#L..-L..` 等硬编码行引用按撰写时快照保留，**禁止编辑器直改**。
- 当前定位一律用章节标题 / 任务 ID / 文件名锚点：`全局控制台.md`「三、当前任务看板」是当前活跃看板，历史 DONE 在 `docs/board/`；`AGENTS.md` 当前红线在仓库根主文件，长事故与历史正文在 `docs/rules/`。
- 活跃工具与源码注释已改章节锚点；封存卡旧链接通过本 provenance append 注记说明漂移，结论仍以当前代码、`AGENTS.md`、主看板与审计报告复核为准。
