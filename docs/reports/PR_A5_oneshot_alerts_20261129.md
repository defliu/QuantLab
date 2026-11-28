# PR · A5 一次性动作完成 / 失败告警

- Base：`master`
- Branch：`feat/a5-oneshot-alerts`
- Scope：仅新增只读告警脚本与离线回归；不改构建产物、不部署、不写客户端 / 账本。

## 改动

- 新增 `projects/Project_16_LightGBM股票大师/oneshot_alert.py`：
  - 支持 `topup` 一次性补仓与 `signal` 一次性信号两类动作。
  - 按 FormulaOutput 日志中的模型归属过滤，续行继承上一条模型归属。
  - 补仓完成只认 `[P16G2I][TOPUP]` 的最新计划只数，以及 `[P16G2I][FILL]`
    行尾原因含 `一次性补仓` 的成交；不再用「TOPUP 后前 N 条 BUY」归属，
    避免把同日新开仓买入误算成补仓。
  - 同一 sid 多次回报以最后状态定案；`REJECTED` / `ABANDONED` /
    `CANCELED` / `UNCONFIRMED` 判失败，部分成交在截止前待定、截止后失败。
  - 信号 `SIG-DONE` 优先于同日收盘后补打的 `SIG-EXPIRED`；`SIG-ERR` /
    仅 `SIG-EXPIRED` 判失败，`SIG-SKIP` 判待确认。
  - 完成 / 失败 / 待确认卡片使用独立标题 `P16 一次性动作…`，不修改也不复用
    `Quant_P16_Heartbeat_Alarm` 的通用心跳语义。
  - `--self-test` 是人工测试触发器；`--self-test --no-send` 只打印卡片 JSON，
    不推飞书。
- 新增 `projects/Project_16_LightGBM股票大师/_test_oneshot_alert.py`：覆盖缺失、
  超时、成功、废单、部分成交、少成交、零计划、重复下单、信号各分支、模型过滤、
  续行归属、自测卡片与临时日志读取。

## 验证

```powershell
cd projects/Project_16_LightGBM股票大师
D:\Python311\python.exe -m py_compile oneshot_alert.py _test_oneshot_alert.py
D:\Python311\python.exe _test_oneshot_alert.py
D:\Python311\python.exe oneshot_alert.py --action signal --date 20261127 ^
  --client D:\QMT交易端模拟 --no-send
```

- 编译：PASS。
- 离线回归：`PASS=31 FAIL=0`。
- 真实沙箱日志只读回放：`signal OK: 信号已完成 SIG-DONE`，`RC=0`。

## 风险 / 副作用

- 依赖 FormulaOutput 现有文本格式；策略日志格式若改字段，需要同步本脚本与 fixture。
- 补仓归属依赖 FILL 行尾原因保留 `一次性补仓` 字样；移除该原因会使成交无法归属，
  在截止后显式报失败。
- 同一日存在多次 TOPUP 时以最后一条计划为准；这符合重启后按剩余缺口重算的语义。
- 本分支未重建 / 覆盖 `build/`、未部署、未改 `D:/QMT交易端模拟`、未合并 B1 账本分支。
