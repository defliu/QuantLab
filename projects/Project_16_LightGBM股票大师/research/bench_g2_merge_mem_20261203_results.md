# G2 合并行情段内存重构基准（T-20261020-001，2026-12-03）

## 结论

`build_g2_daily.py` `[1/6]` 段由「全量合并后截断」改为「流式读取 + 每股最近 300 行运行缓冲」，
**段内峰值 5.247 GB → 1.924 GB（-63.3%）**，处理时间 17.2s → 12.5s；
合并结果与基线**逐字节等价**（行数/列序/dtype/内容哈希四项一致）。
全流程进程峰值 10.011 GB → 8.324 GB（-16.9%），新的峰值瓶颈移到 `[4/6]` 的
moneyflow 全表读取（14,885,017 行 × 20 列，1.16 GB parquet）。

## 实测（每模式 2 次，独立进程，psapi PeakWorkingSetSize）

| 路径 | run1 | run2 | 最大值 | 耗时 |
|---|---|---|---|---|
| old（853f2f9 [1/6] 原实现） | 5.245 GB | 5.247 GB | **5.247 GB** | 16.8 / 17.2 s |
| new（流式 + 300 行缓冲） | 1.924 GB | 1.880 GB | **1.924 GB** | 12.5 / 11.6 s |

全流程（整脚本，含 [2/6]~[6/6]）：

| 版本 | 进程峰值 | 耗时 |
|---|---|---|
| old（853f2f9） | 10.011 GB | 43.0 s |
| new（本分支） | 8.324 GB | 37.6 s |

new 全流程分段累计峰值：before [1/6] 0.079 → before [2/6] 1.899 → before [3/6] 1.899
→ before [4/6] 2.951 → before [5/6] **8.219** → after save 8.219 GB。

## 输出等价性

- 四次 bench 输出（old×2 / new×2）：rows=1,452,509；cols=15（顺序一致）；
  dtypes 一致（trade_date datetime64[ns] / ts_code str / 其余 float64）；
  content_md5 = `8543c60981364282f27661649a6ea3f5`（排序后逐列 hash_pandas_object → md5）。
- 端到端：用重构后的整脚本 + **刷新前**的 enh 面板备份（`feature_panel_v3_enh.parquet.bak_20261203_012247`，
  asof 2026-11-20）重建 `g2_latest_features.parquet`，与 2026-12-03 00:41 现网快照
  **bitwise 完全一致（4405 × 45）**。
  首次端到端对比中 12 个基础面板列有差异，根因是 enh 面板在 01:22 被刷新到 12-02（B5 修复），
  与本次重构无关；20 个量价特征列（合并段直接产物）全程逐字节一致。

## 路径对比

- A 先筛后并：全量读（约 2.7 GB 常驻）→ 单次过滤（约 2.4 GB 复制）→ 截断；峰值约 5 GB，收益有限。
- B 按 ts_code 哈希分片：每片仍需全表扫描，I/O × N，收益不抵复杂度。
- C（本实现）流式按 trade_date 顺序读取，每批过滤后并入每股 300 行缓冲，常驻约 150 万行；
  单遍 I/O，顺序守卫失败时回退全量路径（`_MainDailyUnsorted`）。

## 下一步（不在本次范围）

`[4/6]` 的 `moneyflow.parquet` 全列读取（14,885,017 行 × 20 列）是当前全流程峰值（8.2 GB）；
只取 `trade_date/ts_code/buy_sm_amount/buy_md_amount/buy_lg_amount/buy_elg_amount/sell_lg_amount/sell_elg_amount`
即可，属纯列裁剪。`[3/6]` 的 enh 面板全列读取（4,899,496 行）同样可裁剪到 base_ev 所需列。

## 边界声明

未改业务口径（窗口 300、因子定义、日期对齐规则均未动）；未合并、未 push；未改计划任务；
未改 `stock_daily.parquet` / `g2_latest_features.parquet`；所有测试输出在 `D:\Workspace\tmp\g2_build_test\`。
