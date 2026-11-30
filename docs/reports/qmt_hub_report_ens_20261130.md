# qmt_signal_hub 补 `/report/ens` 路由（2026-11-30）

## 结论

- **仅代码与测试，PR 交付**：未部署、未重启 hub、未启动/重启任何 QMT 客户端、未下单、未合并。
- `POST /report/ens` 由 **404 `unknown_route:ens`** 变为 **200 `{"ok":true,"appended":1,"hold_dates_added":1}`**，成交只写 ENS 自己的账本与 `g2_ens_hold_dates.json`。
- `g2` / `g2sbx` / `v13` 三条既有路由的响应体、账本列序、账本落点与信号 envelope 均与改动前一致（见下方回归表）。
- ENS 的 `SIGNAL_ENABLED` 保持 `False`，`strategy_p16_ens_selfcontained_src.py` 未改动。

## 路由设计

`_State.routes` 的 key 仍按 URL 路径选择，新增的 `ens` 与既有三条并列；每条路由独立绑定
`(plan_dir, account_id, strategy_prefix, ledger, ledger_style, hold_dates[, plan_file_prefix])`。
第 7 位仅 ENS 使用，因为 ENS 的策略前缀是 `ens`，产物文件名却是 `rebalance_g2_ens_<date>.json`。

| key | 计划目录 / 文件名 | 账号 | 成交账本 | 账本列序 | 建仓日 |
|---|---|---|---|---|---|
| `g2` | `data/rebalance_g2/rebalance_g2_<date>[.plan].json` | `67014907` | `D:/QMT_POOL/g2_bridge/g2_trade_log.csv` | `g2` 9 列 | `data/rebalance_g2/g2_hold_dates.json` |
| `g2sbx` | `data/rebalance_g2/sbx/rebalance_g2_<date>[.plan].json` | `70180771` | `data/rebalance_g2/sbx/sbx_trade_log.csv` | `g2` 9 列 | 未接入（现役 ps1 未传 `--sbx-hold-dates`） |
| `v13` | `data/rebalance_v13/rebalance_v13_<date>[.plan].json` | `67014907` | `data/qmt_trade_log.csv` | `v13` 8 列 | 无 |
| `ens`（新增） | `data/rebalance_g2_ens/rebalance_g2_ens_<date>[.plan].json` | `67014907`（`--ens-account` 可覆盖） | `D:/QMT_POOL/p16_ensemble_bridge/ens_trade_log.csv` | `g2` 9 列（与 `g2_ens_config.TRADE_LOG_FIELDS` 完全一致） | `data/rebalance_g2_ens/g2_ens_hold_dates.json` |

注册条件与启动接线：

- `ens` 仅在 `--ens-plan-dir` 非空时注册，避免未配置 ENS 的旧调用方凭空多出一条可写路由。
- `scripts/qmt_signal_hub.ps1` 的现役实例已追加
  `--ens-plan-dir ...\data\rebalance_g2_ens --ens-account 67014907
  --ens-ledger D:\QMT_POOL\p16_ensemble_bridge\ens_trade_log.csv
  --ens-hold-dates ...\g2_ens_hold_dates.json`；脚本仍恰好 1 个 UTF-8 BOM。
- `_route(key)` 对未注册 key 返回空账本（`ledger=""`），**不再回退到 `g2`**。`do_GET` / `do_POST`
  本来就先做 `key not in state.routes` 的 404 检查；这次把内部回退也改成空路由，防止今后任何
  新增调用点把未知策略的成交写进 G2 账本。

## 改动前后：`/report/ens`

用 HEAD blob（26188 B）与新文件分别起临时 hub（临时目录 + 随机回环端口，不碰 58610、不碰生产账本）：

| 项目 | 改动前（HEAD） | 改动后 |
|---|---|---|
| 已注册路由 | `[g2, g2sbx, v13]` | `[ens, g2, g2sbx, v13]` |
| `POST /report/ens` | **404** `{"ok":false,"reason":"unknown_route:ens"}` | **200** `{"ok":true,"appended":1,"hold_dates_added":1}` |
| ENS 账本 | 未创建 | 创建；表头 `time,account_id,code,side,vol,price,order_id,remark,reason` |
| ENS 首行 | — | `account_id=67014907, code=000001.SZ, side=BUY, vol=100, price=10.5, remark=exec:ens-20261130-evi00001` |
| ENS 建仓日 | 未创建 | `{"account_id":"67014907","hold_dates":{"000001.SZ":"20261130"},"strategy":"Project_16_ens"}` |
| 其他账本被 ENS 回报写入 | — | `[]`（g2 / g2sbx / v13 账本均未创建或未变化） |
| `POST /report/nope` | 404 | 404 `{"ok":false,"reason":"unknown_route:nope"}` |

## 既有三条路由回归

同一临时脚本对每条路由分别向 HEAD 与新实现投递同一笔成交（时间列除外逐字段比较）：

| 路由 | POST 响应一致 | 账本表头一致 | 账本行一致（去 time） | `/signal/<key>` 一致（去 served_at/served_ts） | 是否写 ENS 账本 |
|---|---|---|---|---|---|
| `g2` | ✅ 200 `{ok:true,appended:1,hold_dates_added:1}` | ✅ | ✅ | ✅ | ❌ 否 |
| `g2sbx` | ✅ 200，响应体与旧实现逐字一致* | ✅ | ✅ | ✅ | ❌ 否 |
| `v13` | ✅ 200 `{ok:true,appended:1,hold_dates_added:0}` | ✅ | ✅ | ✅ | ❌ 否 |

\* 证据脚本为了覆盖 `hold_dates` 分支给 `g2sbx` 配了临时 `sbx_hold_dates`，故该轮
`hold_dates_added=1`；现役 `scripts/qmt_signal_hub.ps1` 未传 `--sbx-hold-dates`，生产实际为 0。
新旧实现在两种配置下的响应均逐字一致。

## 同账号隔离：靠什么保证不串号

- **hub 侧按「URL key → 路由元组 → 账本/建仓日」隔离**：`/report/ens` 只能用 `ens` 路由解析出的
  账本与 `hold_dates`；未注册 key 不会回退到 `g2`。hub 本身**不解析委托 remark**（源码中 remark
  仅作为账本字段写入 `exec:<signal_id>`），所以不存在「按备注前缀抢认」的 hub 逻辑。
- **账号校验**：回报体 `account_id` 必须等于该路由绑定的账号，否则 403 且不落任何文件。
  `--ens-account` 可独立配置，默认取 schema `ens` profile 的 `67014907`。
- **同账号演练**：单测把 `ens_account` 覆盖为 `70180771`（与 `g2sbx` 同账号）后，把同一份
  `account_id=70180771` 的回报分别 POST 到 `/report/ens` 与 `/report/g2sbx`：
  - 两次都各自 200，但 ENS 只写 `ens_trade_log.csv`，g2sbx 只写自己的账本；
  - ENS 回放不会改变 g2sbx 账本字节，反之亦然；
  - 两个 `hold_dates` JSON 各自只包含本路由 BUY 的代码。
- **策略侧备注隔离未被本 PR 削弱**：ENS 源仅有 `p16_ens_new` / `p16_ens_risk`，G2 源仅有
  `p16_g2_new` / `p16_g2_risk`；`gen_ens_bridge_src.py` 已显式做整词替换。测试钉住这四条断言。
  真正按 remark 反推白名单、`risk_sold` 重建的逻辑仍在各自策略执行壳内，本 PR 未改动策略源。

## 账号口径差异（需 owner 确认）

任务背景写「ENS 与 G2 沙箱同跑 `70180771`」，但当前仓库权威源一致指向 **ENS = `67014907`（主号）**：

- `p16_param_schema.py:78-79`：`PROFILES["ens"]["account_id"] == "67014907"`。
- `g2_ens_config.py:20-25`：`_P = validate_all()["ens"]`、`ACCOUNT_ID = _P["account_id"]`（即 67014907）；
  同文件 `QMT_PATH = D:\国金QMT交易端模拟`（主号客户端）。
- `strategy/strategy_p16_ens_selfcontained_src.py:31`：`ACCOUNT_ID = "67014907"`。
- G2 沙箱才是 `70180771`（`--sbx-account` 默认值、`strategy_p16_g2_selfcontained_src.py` 的沙箱产物）。

实现因此默认 `67014907`，同时保留 `--ens-account` 一处覆盖。**若生产真实绑定是 `70180771`，
只需改启动参数，不需要改代码**；但开启 ENS 信号前必须由 owner 拍板确认，不能靠猜。

## 验证

- `pytest -q tests/test_qmt_signal_hub_report_ens.py`：**12 passed**。
- 仓库根 `pytest -q`：**17 passed, 48 deselected**。
- P16 既有独立回归（`D:\Python311\python.exe`，P16 cwd）：`_test_hub_atomic.py`（34 PASS / 0 FAIL）、
  `_test_hub_hold_dates.py`、`_test_signal_channel.py`、`_test_reports_port.py` 全部 **rc=0 / ALL PASS**。
- `python -m py_compile`（hub + 新测试）rc=0；`git diff --check` rc=0。
- 所有验证均使用临时目录与随机回环端口；未监听/占用 58610，未读写生产账本，未触碰 QMT。

## 未做与遗留

- 未部署、未重启 hub、未合并 PR；`SIGNAL_ENABLED` 保持 `False`。
- `gen_ens_bridge_src.py` 约 47 / 76 / 188 / 224 行仍写着「hub 目前没有 /report/ens 路由」，本 PR 后
  这些注释已过时；该脚本 `--check` 目前仍 rc=1（ENS 源被手工维护、缺 G2 的成交回报函数，属既有漂移），
  本 PR 未改生成器与策略源。
- `detect_intraday_anomaly.py:30` 的 `HUB_ROUTES` 仍只有 `g2/g2sbx/v13`；
  `check_bridge_heartbeat.py` 与午间/盘后报告也未纳入 `ens`。本 PR 只保证接口可用，未扩监控面。
- hub 当前不消费回报体里的 `hold_dates` 字段（只按 BUY 成交回补），该行为 `g2sbx` 既有；生成的 ENS
  `_sync_ledger_report` 会发送全量 `hold_dates`。开启 ENS 信号前建议 owner 决定是否补这条全量同步。
- `.qoder/repowiki/` 中没有 qmt_signal_hub 的模块卡，本 PR 未新建知识卡；按流程可由 owner 决定是否补建。
