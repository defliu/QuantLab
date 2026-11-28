# PR · B4 日线增量完整性校验

- Base：`master`
- Branch：`fix/b4-data-validation`
- Scope：仅收紧 `data_config.read_main_daily` 的只读校验；不改数据文件、
  不重建 `build/`、不部署、不写客户端目录 / 账本。

## 改动

- `data_config.py`：
  - 新增 `DataValidationError(RuntimeError)` 与校验开关
    `P16_DATA_VALIDATION`（默认开启；仅排障时显式 `=0` 绕过，并打印
    `[DATA-VALIDATION][BYPASS]`）。
  - `read_main_daily()` 新增可选参数 `main_path` / `update_dir` /
    `min_main_rows` / `min_main_dates` / `min_increment_rows` /
    `min_increment_dates` / `today` / `max_future_days`；生产调用保持零参数
    兼容。
  - 主仓与每个增量现在统一校验：
    - parquet 可读、必需键列 `trade_date` / `ts_code` 与调用方请求列齐全；
    - 键列非空，`trade_date` 可解析；
    - `(trade_date, ts_code)` 无重复键（主仓与单个增量内部）；
    - 行数不低于阈值（主仓 1000 / 增量 100）；
    - 有效交易日覆盖不低于阈值（主仓 20 天 / 增量 1 天）；
    - 不含未来日期（默认 `today` 为运行日）。
  - 删除增量读取失败 / 缺键列时的静默 `continue`：默认直接抛
    `DataValidationError`，错误信息带文件路径与原因。
  - 保留原合并语义：主仓 + 各周增量，增量优先，按 `(trade_date, ts_code)`
    去重后按索引排序；有重复时打印丢弃行数。
  - 不要求增量晚于主仓最大日期——历史周增量可以重叠且更旧（真实
    `D:/astock/Updatedata` 两个周增量均为 2026-08/09，主仓已到 2026-11-27）。
- 新增 `_test_data_config_validation.py`：临时 parquet 覆盖正常合并 / 增量
  覆盖 / 历史增量、损坏 parquet、缺键列、缺请求列、主仓与增量重复键、
  空增量、行数阈值、空日期、未来日期、交易日覆盖、显式绕过与只读副作用。

## 验证

```powershell
cd projects/Project_16_LightGBM股票大师
D:\Python311\python.exe -m py_compile data_config.py _test_data_config_validation.py
D:\Python311\python.exe _test_data_config_validation.py
D:\Python311\python.exe -c "import data_config as DC; df=DC.read_main_daily(columns=['close']); print(len(df))"
```

- 编译：rc=0。
- 离线回归：`ALL PASS`（22 项检查）。
- 真实数据只读复核：`14,929,700` 行，列 `close`，日期范围
  `2009-01-05` ~ `2026-11-27`；两个历史周增量正常合并，去重丢弃 55,485 行。

## 风险 / 副作用

- 主仓 / 增量若出现真实重复键，本改动会中止读取而不是静默保留最后一条；
  这是有意的 fail-fast，需先修数据再回测。
- 增量文件缺调用方请求的列（如旧周增量没有新字段）会显式失败；以前同样会在
  `read_parquet(columns=...)` 抛错，只是错误信息不够直白。
- 默认阈值按当前全量资产设定（主仓 1000 行 / 20 天、增量 100 行 / 1 天），
  小样本测试需显式传入更低阈值；真实周增量约 2.7 万行，远高于阈值。
- `P16_DATA_VALIDATION=0` 会恢复旧的「损坏增量跳过」行为，仅供排障，
  不可用于正式回测 / 生产。
- 本分支未重建 / 覆盖 `build/` 下 `20261130` 产物、未部署、未改
  `D:/QMT交易端模拟`、未合并 B1 账本分支。
