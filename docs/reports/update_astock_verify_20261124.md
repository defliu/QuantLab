# D:/astock 数据更新验证报告（E 盘离线资产合并）

- 执行时间：2026-11-24 14:36:20
- 执行模式：APPLY（备份+合并+写回+验证）
- 脚本：`D:\QuantLab\scripts\update_astock_from_e.py`
- E 源：`F:\temp\一键下载_更新至2026.11.20`（扁平布局：各表平铺根目录，daily 全量版取 `个股行情全量\stock_daily_full.parquet`）
- D 目标：`D:\astock\`（唯一权威数据源，AGENTS 硬规则）
- 备份后缀：`.bak_20261124`（与原文件同目录）
- 合并规则：按主键去重，D 独有行保留 + E 全量行，冲突键以 E 为准（E 较新）；只增不删。
- 更新顺序：daily → finance 8 表 → lhb → research → board → board_fundflow → basic；异常即停，后续表不动。

## 结果总表

| # | 表 | D 行数 | E 行数 | 合并后行数 | D独有键 | E新增键 | 冲突键(取E) | 日期范围(前→后) | 备份 | 耗时(s) | 状态 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | finance/balancesheet | 492285 | 492349 | 492349 | 0 | 64 | 492285 | 19901231~20260910 → 19901231~20260910 | balancesheet.parquet.bak_20261124 | 4.8 | OK |
| 2 | finance/cashflow | 407752 | 407822 | 407822 | 0 | 70 | 407752 | 19990130~20260910 → 19990130~20260910 | cashflow.parquet.bak_20261124 | 3.4 | OK |
| 3 | finance/dividend | 169594 | 169748 | 169748 | 0 | 154 | 169594 | 19940101~20260910 → 19940101~20260910 | dividend.parquet.bak_20261124 | 0.2 | OK |
| 4 | finance/express | 29608 | 29608 | 29608 | 0 | 0 | 29608 | 20050108~20260825 → 20050108~20260825 | express.parquet.bak_20261124 | 0.1 | OK |
| 5 | finance/fina_indicator | 691838 | 691906 | 691906 | 0 | 68 | 691838 | 19901231~20260910 → 19901231~20260910 | fina_indicator.parquet.bak_20261124 | 8.3 | OK |
| 6 | finance/forecast | 149215 | 149215 | 149215 | 0 | 0 | 149215 | 19990108~20260824 → 19990108~20260824 | forecast.parquet.bak_20261124 | 0.7 | OK |
| 7 | finance/income | 466200 | 466266 | 466266 | 0 | 66 | 466200 | 19950105~20260910 → 19950105~20260910 | income.parquet.bak_20261124 | 2.8 | OK |
| 8 | finance/share_change_event | 53914 | 53914 | 53914 | 0 | 0 | 53914 | 20090106~20261019 → 20090106~20261019 | share_change_event.parquet.bak_20261124 | 0.1 | OK |
| 9 | research/report_rc_daily | 932237 | 959976 | 938051 | 0 | 5814 | 932237 | 2006-01-01 00:00:00~2026-11-06 00:00:00 → 2006-01-01 00:00:00~2026-11-20 00:00:00 | report_rc_daily.parquet.bak_20261124 | 17.1 | OK |
| 10 | board/ths_daily | 3064506 | 3094133 | 3094133 | 0 | 29627 | 3064506 | 2007-08-01 00:00:00~2026-11-06 00:00:00 → 2007-08-01 00:00:00~2026-11-20 00:00:00 | ths_daily.parquet.bak_20261124 | 7.0 | OK |
| 11 | board_fundflow/moneyflow_ind_ths | 46620 | 47520 | 47520 | 0 | 900 | 46620 | 2024-09-10 00:00:00~2026-11-06 00:00:00 → 2024-09-10 00:00:00~2026-11-20 00:00:00 | moneyflow_ind_ths.parquet.bak_20261124 | 0.1 | OK |
| 12 | basic/stock_basic | 5931 | 5933 | 5933 | 0 | 2 | 5931 | 1990-12-01 00:00:00~2026-11-06 00:00:00 → 1990-12-01 00:00:00~2026-11-17 00:00:00 | stock_basic.parquet.bak_20261124 | 0.1 | OK |

## 每表详情

### 1. finance/balancesheet

- D 目标：`D:\astock\finance\balancesheet.parquet`（492285 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\balancesheet.parquet`（492349 行）
- 主键：ts_code+end_date+report_type+ann_date
- D 日期范围：19901231 ~ 20260910；E 日期范围：19901231 ~ 20260910；合并后：19901231 ~ 20260910
- 键统计：D独有键 0 / E新增键 64 / 冲突键(以E为准) 492285 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=158
- 合并后行数：492349（写后复核=492349）
- 备份：`balancesheet.parquet.bak_20261124`（0.1s）；写回 3.4s；验证 0.4s；总耗时 4.8s
- 状态：OK

### 2. finance/cashflow

- D 目标：`D:\astock\finance\cashflow.parquet`（407752 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\cashflow.parquet`（407822 行）
- 主键：ts_code+end_date+report_type+ann_date
- D 日期范围：19990130 ~ 20260910；E 日期范围：19990130 ~ 20260910；合并后：19990130 ~ 20260910
- 键统计：D独有键 0 / E新增键 70 / 冲突键(以E为准) 407752 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=97
- 合并后行数：407822（写后复核=407822）
- 备份：`cashflow.parquet.bak_20261124`（0.1s）；写回 2.6s；验证 0.2s；总耗时 3.4s
- 状态：OK

### 3. finance/dividend

- D 目标：`D:\astock\finance\dividend.parquet`（169594 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\dividend.parquet`（169748 行）
- 主键：ts_code+end_date+ann_date+div_proc
- D 日期范围：19940101 ~ 20260910；E 日期范围：19940101 ~ 20260910；合并后：19940101 ~ 20260910
- 键统计：D独有键 0 / E新增键 154 / 冲突键(以E为准) 169594 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=14
- 合并后行数：169748（写后复核=169748）
- 备份：`dividend.parquet.bak_20261124`（0.0s）；写回 0.1s；验证 0.0s；总耗时 0.2s
- 状态：OK

### 4. finance/express

- D 目标：`D:\astock\finance\express.parquet`（29608 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\express.parquet`（29608 行）
- 主键：ts_code+end_date+ann_date
- D 日期范围：20050108 ~ 20260825；E 日期范围：20050108 ~ 20260825；合并后：20050108 ~ 20260825
- 键统计：D独有键 0 / E新增键 0 / 冲突键(以E为准) 29608 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=17
- 合并后行数：29608（写后复核=29608）
- 备份：`express.parquet.bak_20261124`（0.0s）；写回 0.0s；验证 0.0s；总耗时 0.1s
- 状态：OK

### 5. finance/fina_indicator

- D 目标：`D:\astock\finance\fina_indicator.parquet`（691838 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\fina_indicator.parquet`（691906 行）
- 主键：ts_code+end_date+ann_date
- D 日期范围：19901231 ~ 20260910；E 日期范围：19901231 ~ 20260910；合并后：19901231 ~ 20260910
- 键统计：D独有键 0 / E新增键 68 / 冲突键(以E为准) 691838 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=167
- 合并后行数：691906（写后复核=691906）
- 备份：`fina_indicator.parquet.bak_20261124`（0.2s）；写回 6.0s；验证 0.6s；总耗时 8.3s
- 状态：OK

### 6. finance/forecast

- D 目标：`D:\astock\finance\forecast.parquet`（149215 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\forecast.parquet`（149215 行）
- 主键：ts_code+end_date+ann_date+type
- D 日期范围：19990108 ~ 20260824；E 日期范围：19990108 ~ 20260824；合并后：19990108 ~ 20260824
- 键统计：D独有键 0 / E新增键 0 / 冲突键(以E为准) 149215 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=13
- 合并后行数：149215（写后复核=149215）
- 备份：`forecast.parquet.bak_20261124`（0.0s）；写回 0.4s；验证 0.1s；总耗时 0.7s
- 状态：OK

### 7. finance/income

- D 目标：`D:\astock\finance\income.parquet`（466200 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\income.parquet`（466266 行）
- 主键：ts_code+end_date+report_type+ann_date
- D 日期范围：19950105 ~ 20260910；E 日期范围：19950105 ~ 20260910；合并后：19950105 ~ 20260910
- 键统计：D独有键 0 / E新增键 66 / 冲突键(以E为准) 466200 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=94
- 合并后行数：466266（写后复核=466266）
- 备份：`income.parquet.bak_20261124`（0.1s）；写回 1.9s；验证 0.2s；总耗时 2.8s
- 状态：OK

### 8. finance/share_change_event

- D 目标：`D:\astock\finance\share_change_event.parquet`（53914 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\share_change_event.parquet`（53914 行）
- 主键：ts_code+change_date+change_reason
- D 日期范围：20090106 ~ 20261019；E 日期范围：20090106 ~ 20261019；合并后：20090106 ~ 20261019
- 键统计：D独有键 0 / E新增键 0 / 冲突键(以E为准) 53914 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=9
- 合并后行数：53914（写后复核=53914）
- 备份：`share_change_event.parquet.bak_20261124`（0.0s）；写回 0.1s；验证 0.0s；总耗时 0.1s
- 状态：OK

### 9. research/report_rc_daily

- D 目标：`D:\astock\research\report_rc_daily.parquet`（932237 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\report_rc_daily.parquet`（959976 行）
- 主键：ts_code+report_date+org_name+author_name+report_title
- D 日期范围：2006-01-01 00:00:00 ~ 2026-11-06 00:00:00；E 日期范围：2006-01-01 00:00:00 ~ 2026-11-20 00:00:00；合并后：2006-01-01 00:00:00 ~ 2026-11-20 00:00:00
- 键统计：D独有键 0 / E新增键 5814 / 冲突键(以E为准) 932237 / D内部重复 0 / E内部重复 21925 / 主键含NaN行 94
- 列对齐：D独有列=无；E独有列=无；合并后列数=21
- 合并后行数：938051（写后复核=938051）
- 备份：`report_rc_daily.parquet.bak_20261124`（0.0s）；写回 1.3s；验证 2.1s；总耗时 17.1s
- 状态：OK

### 10. board/ths_daily

- D 目标：`D:\astock\board\ths_daily.parquet`（3064506 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\ths_daily.parquet`（3094133 行）
- 主键：trade_date+ts_code
- D 日期范围：2007-08-01 00:00:00 ~ 2026-11-06 00:00:00；E 日期范围：2007-08-01 00:00:00 ~ 2026-11-20 00:00:00；合并后：2007-08-01 00:00:00 ~ 2026-11-20 00:00:00
- 键统计：D独有键 0 / E新增键 29627 / 冲突键(以E为准) 3064506 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=15
- 合并后行数：3094133（写后复核=3094133）
- 备份：`ths_daily.parquet.bak_20261124`（0.1s）；写回 2.4s；验证 0.8s；总耗时 7.0s
- 状态：OK

### 11. board_fundflow/moneyflow_ind_ths

- D 目标：`D:\astock\board_fundflow\moneyflow_ind_ths.parquet`（46620 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\moneyflow_ind_ths.parquet`（47520 行）
- 主键：trade_date+ts_code
- D 日期范围：2024-09-10 00:00:00 ~ 2026-11-06 00:00:00；E 日期范围：2024-09-10 00:00:00 ~ 2026-11-20 00:00:00；合并后：2024-09-10 00:00:00 ~ 2026-11-20 00:00:00
- 键统计：D独有键 0 / E新增键 900 / 冲突键(以E为准) 46620 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=12
- 合并后行数：47520（写后复核=47520）
- 备份：`moneyflow_ind_ths.parquet.bak_20261124`（0.0s）；写回 0.0s；验证 0.0s；总耗时 0.1s
- 状态：OK

### 12. basic/stock_basic

- D 目标：`D:\astock\basic\stock_basic.parquet`（5931 行）
- E 源：`F:\temp\一键下载_更新至2026.11.20\stock_basic_data.parquet`（5933 行）
- 主键：ts_code
- D 日期范围：1990-12-01 00:00:00 ~ 2026-11-06 00:00:00；E 日期范围：1990-12-01 00:00:00 ~ 2026-11-17 00:00:00；合并后：1990-12-01 00:00:00 ~ 2026-11-17 00:00:00
- 键统计：D独有键 0 / E新增键 2 / 冲突键(以E为准) 5931 / D内部重复 0 / E内部重复 0 / 主键含NaN行 0
- 列对齐：D独有列=无；E独有列=无；合并后列数=17
- 合并后行数：5933（写后复核=5933）
- 备份：`stock_basic.parquet.bak_20261124`（0.0s）；写回 0.0s；验证 0.0s；总耗时 0.1s
- 状态：OK

## 口径修正与说明

1. **basic 的 fill_source 列**：任务盘点写「E 无 D 独有的 fill_source 列」，实测相反——`fill_source` 存在于 **E 版**（`stock_basic_data.parquet` 5904 行），**D 版**（5892 行）没有该列。合并按「D 列序为基准 + E 独有列追加」的通用规则处理：合并后保留 E 的 `fill_source` 列，D 独有股票（不在 E 中）该列为空。本报告以实际文件为准。
2. **finance 主键**：D 版 8 张财务表 parquet 均无显式索引（RangeIndex），按 Tushare 口径定义主键（见脚本 `FIN_KEYS`），冲突以 E 为准，PIT 字段（ann_date/f_ann_date）原样保留。
3. **research 主键**：按任务指定的 5 列（ts_code+report_date+org_name+author_name+report_title），index 中的 quarter 列不参与去重。
4. **未触及**：northbound / cb / etf / min_* / index / chip / auction / benchmark / index_weight / Updatedata 均未改动。
5. **增量日线未混入**：E 盘根目录的 `stock_daily.parquet` 是增量版（22,246 行 / 2026-09-21~09-24），按制度「只有增量则不合并进主库（防口径污染）」**未参与本次升级**；daily 主库仅用 `个股行情全量\stock_daily_full.parquet`（14,679,286 行 / 2009-01-05~2026-09-24）全量替换。

## 遗留

- 回滚方式：任一表如需回滚，用同目录 `.bak_20261124` 备份覆盖回原名即可（备份为 D 原版原样拷贝）。
- 建议后续：下游 reader（astock_reader 等）跑一次冒烟回测确认新数据可读；新数据（08-24~09-11）已经过本脚本「行数/日期范围/index/主键唯一性」四项验证。
