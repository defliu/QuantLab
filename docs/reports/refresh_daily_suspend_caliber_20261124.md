# 夜间链停牌口径对齐 —— 最终报告（2026-11-24）

## 背景

用户要求「交易日总之就是要和回测口径一致」。查实：`pro.daily` 不返回停牌日，
旧版 `scripts/refresh_daily_tushare.py` 追加的交易日缺停牌行、`suspend_type` 全空；
而离线包（回测口径）约定为：

- **停牌首日**保留一行：`open/high/low=0`、`close=pre_close=前收`、`change/pct_chg/vol/amount=0`、
  `daily_basic` 估值列空、涨跌停与 `adj_factor` 照常、`suspend_timing=''`、`suspend_type='S'`；
- **连续停牌的后续日**不落行；
- **复牌日**保留正常交易行并置 `suspend_type='R'`。

回测侧 `scan_rotate_cost.py:20` 按 `suspend_timing` 非空 / `vol=0` 判停牌；缺这些行会让
在线补的交易日与回测口径不一致。

## 代码改动（worktree `suspend-caliber-fix`，未落地主仓）

文件：`scripts/refresh_daily_tushare.py`（+约 150 行）

1. 新增 `_suspend_caliber_rows()`：`pro.suspend_d(trade_date)` → 停牌首日补行（模板同上）、
   返回复牌码集合；只对「前一日有成交（vol>0）」的股票补行（连续停牌不落行）。
2. `_fetch_day(pro, day, prev_close)`：合并后追加补行、复牌码置 `suspend_type='R'`。
3. `main()`：循环前加载旧库，逐日传 `prev_close`（前一日 vol>0 的 close；首日取本地
   `< day` 的最后一个交易日）。
4. 新增 `_name_asof_override()`：按 `namechange` 取「当日名称」纠正 `is_st`。两段逻辑：
   - A：窗口内 `start_date <= day` 的变更直接采用（实测 stock_basic 在改名生效当日仍给旧名，
     2026-11-24 三只新名 17:40 未切换）；
   - B：只有 `start_date > day` 的逐股查历史（现名已切换、当日尚未切换，如 002122.SZ 于
     11-23 撤销 ST，11-20 当日仍应为 ST）。
   窗口按公告日过滤（实测），留 30 天缓冲；常规增量日逐股调用接近 0。
5. 新增回归测试 `scripts/_test_daily_tushare_suspend.py`（桩 pro）：首停补行 / 连续停不落行 /
   复牌 R / `suspend_d` 降级 / `prev_close` 缺失保守不补 / `is_st` 历史名 / 生效日滞后，
   **ALL OK**；`py_compile` 通过。

## 黄金对拍（真实 Tushare vs 离线包 F:\temp\一键下载_更新至2026.11.20）

| 项目 | 2026-11-19 | 2026-11-20 |
|---|---|---|
| 停牌 S 集合 | 包 1 只 / 重算 1 只，完全一致 | 包 1 只 / 重算 1 只，完全一致 |
| 连续停牌（前日无成交） | 6 只，包内均无行 | 7 只，包内均无行 |
| 复牌 R 集合 | 包 1 / 重算 1，一致（605255.SH） | 包 0 / 重算 0 |
| S 行逐列（含估值空值/is_st/listed_days） | 一致 | 一致 |
| `is_st` 全市场 | 5574/5574 一致 | 5573/5573 一致 |

剩余差异（**均为改动前已存在、与本次无关**）：
- `adj_factor`：包侧对**所有行**（含正常交易行）四舍五入到第 3~4 位，Tushare 原值多 1 位
  （例 002122.SZ 包 8.472 / Tushare 8.4723），相对差 ~1e-6；
- `listed_days`：920309.BJ 包为 NaN、本链按 `list_date` 算 2/3 天（两者都过不了
  `listed_days >= 120` 的筛选，功能等价）。

## 数据回补（D:/astock/daily/stock_daily.parquet）

缺口范围：夜间链追加的 **2026-11-09 ~ 2026-11-23** 共 11 个交易日（11-06 及以前为包口径，正常）。
11-23 数据由 11-24 01:00 的另一条链补写（17:40 任务 11-23 那次退出码=1；11-24 17:40 已恢复正常，exit 0）。

- 补停牌首日行 **11 行**：11-10 688053.SH/688798.SH；11-12 600185.SH；11-13 000635.SZ；
  11-16 605255.SH；11-19 600567.SH；11-20 002122.SZ；11-23 000892.SZ/002872.SZ/300500.SZ/603580.SH。
- 复牌 R 标记 **6 行**：11-10 002623.SZ；11-11 688053.SH；11-16 000831.SZ/002129.SZ；
  11-19 605255.SH；11-23 002122.SZ。
- 11-24（17:40 旧脚本写入后补）：**无新增停牌首日**；打 R 标记 **6 行**：
  000635.SZ/000892.SZ/002872.SZ/300500.SZ/603580.SH/688798.SH，与 `suspend_d` R 集合完全一致。
- `is_st` 修正：回补轮次撞上 Tushare `namechange` 限频（200 次/分）降级为现名口径，已修正：
  688053.SH 11-10 → 1（ST思科瑞）、002122.SZ 11-20 → 1（ST汇洲）；
  11-24 三只改名生效股：000892.SZ → 1（ST欢瑞）、002872.SZ → 0（天圣制药）、300500.SZ → 1（ST启设）。
- 最终：行数 **14,912,968**，最大交易日 **2026-11-24**；11-09~11-24 合计 S=11、R=12；
  MultiIndex(trade_date, ts_code)、33 列不变。
- 备份链：`.bak_suspendfix_20261124_170807`（11-09~23 回补前）、`.bak_isstfix_20261124_171023`、
  `.bak_tushare_20261124_174018`（17:40 任务写前）、`.bak_suspendfix_20261124_174125`（11-24 R 前）、
  `.bak_isstfix_20261124_174255`（11-24 is_st 前）。
- 写后复核：S 行模板（开高低零/量零/close=pre_close/suspend_timing 空/估值列 NaN/
  涨跌停与 adj 非空）全部 OK；S 行 vol 全 0、R 行 vol 全 >0；11-19 600567.SH、11-20 002122.SZ
  与包逐列一致。

## 必须由主控落地的事项

1. **代码合并**：把本 worktree 的 `scripts/refresh_daily_tushare.py`、`scripts/_test_daily_tushare_suspend.py`
   落地到主仓。否则 17:40 任务每天仍用旧脚本，每个交易日都会重新产生停牌行缺口。
2. 落地后建议当晚用 `--start <当日> --end <当日>` 演练一次（dry-run 看 S/R 计数），确认 Tushare 权限与限频无异常。
3. `namechange` 限频 200 次/分：常规增量（1~2 天、窗口内通常 0~3 只）远低于限额；大范围回补需分批。
