# PR · B3 参数单一事实源

- Base：`master`
- Branch：`refactor/b3-single-param-schema`
- Scope：仅收敛参数定义与启动校验；不改交易逻辑、不重建 `build/`、不部署、
  不写客户端目录 / 账本。

## 改动

- 新增 `projects/Project_16_LightGBM股票大师/p16_param_schema.py`：
  - 声明式 `PROFILES` 保存 `g2` / `ens` / `v13` 三个 profile 的默认值，
    以及各 profile 内置策略源码使用的 `SIGNAL_*` 字面量。
  - 环境变量覆盖走白名单：`PF_MODE_G2` / `PF_MODE_V13`、`GAP_HARD_PCT` /
    `GAP_OPEN_PCT` / `GAP_VR`、`G2_TIER_STOP` / `G2_TIER_HALF`；未列入的
    变量即使设置也不生效，避免参数被环境悄悄改写。
  - `validate_all()` 在导入时校验：
    - 三 profile 账号一致且等于 `67014907`；
    - `DEPLOY_PCT ≈ 1 - RESERVE_CASH_PCT`、`HALF_DEPLOY_PCT < DEPLOY_PCT`；
    - `TOP_N <= SELECT_TOP`、`HOLD_DAYS > 0`、`MIN_ORDER_VOL % 100 == 0`；
    - G2/ENS 共享参数与内置 `SIGNAL_*` 共享参数一致；
    - `TIER_STOP_PCT < TIER_HALF_PCT < 0` 且 `GAP_HARD_PCT < GAP_OPEN_PCT < 0`；
    - 信号 `HM < DEADLINE_HM`、`REDLINE_PROB * 100 == REDLINE`。
  - `validate_builtin_sources()` / `validate_builtin_source_text()` 用 AST
    复核两个内置策略源码的 `SIGNAL_*` 字面量，防止「配置改了但产物源没同步」。
  - `G2_TIER_*` 环境变量覆盖会同步写入 `signal.tier_*`，避免外部计划层与
    内置执行层口径分叉。
  - 只读 CLI：`--profile` / `--check-builtin` / `--json`。
- 改造 `g2_config.py`、`g2_ens_config.py`、`qmt_config.py`：账号、资金、
  交易参数、费用、风控、低开与门控参数全部从 schema 读取，并在导入时调用
  `validate_all()`；任一冲突直接抛 `ParamSchemaError`，不带病启动。
- 改造 `rebalance_ens.py`：门控阈值 / 部署比例使用本模块 `G.TIER_*` /
  `G.DEPLOY_PCT` / `G.HALF_DEPLOY_PCT`，不再跨模块读 `g2_config`；
  行情取数与档位计算仍复用 `rebalance_g2.load_hs300_pct/_calc_tier`。
- 改造 `gen_ens_bridge_src.py`：替换清单中的 `SIGNAL_*` 字面量由 schema
  派生，写盘前用 AST 复核 G2 源与生成的 ENS 文本，参数漂移时中止生成。
- 新增 `_test_p16_param_schema.py`：覆盖默认值、环境变量覆盖、非法覆盖、
  单 profile / 跨 profile 一致性、内置源码 AST 对齐、三配置文件不再各自
  硬编码 `GAP_*` / `TIER_*`、`rebalance_ens` 不再读 `g2_config` 门控参数。

## 验证

```powershell
cd projects/Project_16_LightGBM股票大师
D:\Python311\python.exe -m py_compile p16_param_schema.py g2_config.py g2_ens_config.py `
  qmt_config.py rebalance_ens.py gen_ens_bridge_src.py
D:\Python311\python.exe _test_p16_param_schema.py
D:\Python311\python.exe p16_param_schema.py --check-builtin
git diff --check
```

- 编译：rc=0。
- schema 回归：`PASS: all checks`（默认值 / 覆盖 / 一致性 / AST 对齐 / 无重复定义）。
- 内置源码复核：`[PARAM-SCHEMA] OK`。
- 相邻既有测试：`_test_candidate_fresh.py` ALL PASS、
  `_test_plan_snapshot.py` 49 PASS / 0 FAIL、`_test_signal_channel.py` ALL PASS、
  `_test_v13_plan_timing.py` ALL PASS、`_test_build_g2_guards.py` 17 passed。

## 风险 / 副作用

- 三个配置模块现在导入即校验；若环境变量写错（如 `GAP_VR=abc`）会在导入时
  直接失败，这是有意的 fail-fast，但调用方需按启动失败处理，不可吞异常。
- 参数默认值仍与改造前逐项一致；本分支只改来源，不改任何数值。
- 内置策略产物本身保持自包含，不在 QMT 沙箱内 import schema；一致性由
  生成 / 构建阶段的 AST 复核保证。
- 本分支未重建 / 覆盖 `build/` 下 `20261130` 产物、未部署、未改
  `D:/QMT交易端模拟`、未合并 B1 账本分支。
