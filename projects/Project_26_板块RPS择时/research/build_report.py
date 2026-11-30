# coding=utf-8
"""根据 results/ 下的机器产物生成中文回测报告（v2）。"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Iterable

import pandas as pd

import config as cfg


VARIANT_LABELS = {
    "buy_and_hold": "买入持有",
    "gate_only": "仅大盘门控",
    "S1": "S1 强度（top-5 原始 N 日收益）",
    "S1_AND_gate": "S1 强度 + 大盘门控",
    "S2": "S2 广度（原始 N 日收益 > 0 占比）",
    "S2_AND_gate": "S2 广度 + 大盘门控",
    "S3": "S3 动量（S1 强度 5 日变化）",
    "S3_AND_gate": "S3 动量 + 大盘门控",
}

BENCH_LABELS = {"CSI300": "沪深300", "CSI500": "中证500"}
SAMPLE_LABELS = {"long": "长段", "short": "短段"}


def _load(results_dir: Path, name: str) -> dict:
    with (results_dir / name).open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _g(payload: dict, *keys, default=None):
    current = payload
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def _is_missing(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return True
    return False


def _pct(value, digits: int = 2) -> str:
    if _is_missing(value):
        return "n/a"
    return f"{float(value) * 100:.{digits}f}%"


def _num(value, digits: int = 3) -> str:
    if _is_missing(value):
        return "n/a"
    return f"{float(value):.{digits}f}"


def _int(value) -> str:
    if _is_missing(value):
        return "n/a"
    return f"{int(value)}"


def _table(headers: Iterable[str], rows: Iterable[Iterable[object]]) -> str:
    header = list(headers)
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "|".join(["---"] * len(header)) + "|",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(item) for item in row) + " |")
    return "\n".join(lines)


def _lookup(
    summary: pd.DataFrame,
    sample: str,
    benchmark: str,
    variant: str,
    window: int = 0,
) -> pd.Series:
    hit = summary.loc[
        (summary["sample"] == sample)
        & (summary["benchmark"] == benchmark)
        & (summary["variant"] == variant)
        & (summary["window"] == window)
    ]
    if len(hit) != 1:
        raise KeyError(
            f"汇总行不唯一/缺失: {sample}/{benchmark}/{variant}/{window} -> {len(hit)}"
        )
    return hit.iloc[0]


METRIC_HEADERS = [
    "累计收益",
    "年化",
    "最大回撤",
    "Sharpe",
    "日胜率",
    "月胜率",
    "持仓占比",
    "买入次数",
    "卖出次数",
    "平均持有天数",
]


def _metric_cells(row: pd.Series) -> list[str]:
    return [
        _pct(row["cumulative_return"]),
        _pct(row["annualized_return"]),
        _pct(row["max_drawdown"]),
        _num(row["sharpe"]),
        _pct(row["daily_win_rate"]),
        _pct(row["monthly_win_rate"]),
        _pct(row["exposure"]),
        _int(row["buy_count"]),
        _int(row["sell_count"]),
        _num(row["avg_hold_days"], 1),
    ]


def _control_table(summary: pd.DataFrame, sample: str, benchmark: str) -> str:
    rows = [
        ("① 买入持有", "buy_and_hold", 0),
        ("② 仅大盘门控", "gate_only", 0),
        ("③ 仅板块 RPS（S1/RPS20）", "S1", 20),
        ("④ 板块 RPS + 大盘门控（S1/RPS20）", "S1_AND_gate", 20),
    ]
    body = []
    for label, variant, window in rows:
        row = _lookup(summary, sample, benchmark, variant, window)
        body.append([label] + _metric_cells(row))
    return _table(["组别"] + METRIC_HEADERS, body)


def _full_variant_table(
    summary: pd.DataFrame, sample: str, benchmark: str
) -> str:
    body = []
    variants = (
        "S1",
        "S1_AND_gate",
        "S2",
        "S2_AND_gate",
        "S3",
        "S3_AND_gate",
    )
    for window in cfg.SECTOR_WINDOWS:
        for variant in variants:
            row = _lookup(summary, sample, benchmark, variant, window)
            mark = ""
            if (
                sample == "long"
                and benchmark == "CSI300"
                and variant == "S1_AND_gate"
                and window == cfg.PRIMARY_WINDOW
            ):
                mark = " ← 主检验"
            body.append(
                [
                    f"RPS{window}",
                    VARIANT_LABELS[variant] + mark,
                    *_metric_cells(row),
                ]
            )
    return _table(["窗口", "变体"] + METRIC_HEADERS, body)


def _source_table(audit: dict) -> str:
    stock = _g(audit, "stock_daily", "range", default={}) or {}
    sw = _g(audit, "sw_l1", default={}) or {}
    csi300 = _g(audit, "benchmarks", "CSI300", default={}) or {}
    csi500 = _g(audit, "benchmarks", "CSI500", default={}) or {}
    rows = [
        [
            "个股日线",
            "`D:/astock/daily/stock_daily.parquet`",
            f"{stock.get('min', 'n/a')} ~ {stock.get('max', 'n/a')}",
            f"{stock.get('n_dates', 'n/a')} 个交易日；仅用于日历与质量核查",
        ],
        [
            "申万一级行业指数",
            "`D:/astock/index/sw_l1_daily.parquet`",
            f"{_g(sw, 'range', 'min', default='n/a')} ~ {_g(sw, 'range', 'max', default='n/a')}",
            "31 个一级行业；主口径；2026-08-11 缺行，2026-10-01 起断档",
        ],
        [
            "沪深300",
            "`D:/astock/index/index_daily/000300.SH.parquet`",
            f"{_g(csi300, 'range', 'min', default='n/a')} ~ {_g(csi300, 'range', 'max', default='n/a')}",
            f"{_g(csi300, 'range', 'n_dates', default='n/a')} 个交易日；持仓基准 + 门控",
        ],
        [
            "中证500",
            "`D:/astock/index/index_daily/000905.SH.parquet`",
            f"{_g(csi500, 'range', 'min', default='n/a')} ~ {_g(csi500, 'range', 'max', default='n/a')}",
            f"{_g(csi500, 'range', 'n_dates', default='n/a')} 个交易日；持仓基准",
        ],
    ]
    return _table(["用途", "路径", "覆盖", "说明"], rows)


def _segment_table(meta: dict) -> str:
    short = meta.get("short", {})
    rows = [
        [
            "长段 2019-01-01~2025-12-31",
            "官方申万一级指数",
            "官方 000300 / 000905",
            "官方 000300 收盘 > MA60",
            "无断档",
        ],
        [
            "短段 2026-07-03~2026-09-30",
            "官方申万一级指数",
            "官方 000300 / 000905",
            "官方 000300 收盘 > MA60",
            "2026-08-11 申万缺行；布尔信号沿用 08-10",
        ],
        [
            "2026-10-01~2026-11-30",
            "无官方行业指数",
            "无官方基准指数",
            "无官方 000300",
            "标注为数据缺口，不纳入统计，不做代理",
        ],
    ]
    if short.get("signal_carry_forward_rule"):
        rows[1][4] = short["signal_carry_forward_rule"]
    return _table(
        ["区间", "板块行情", "持仓基准", "大盘门控", "缺口处理"],
        rows,
    )


def _l1_identification_section(audit: dict) -> str:
    ident = audit.get("l1_identification", {}) or {}
    whitelist = ident.get("whitelist", []) or []
    basic = ident.get("index_basic", {}) or {}
    counts = basic.get("sw_category_counts", {}) or {}
    count_text = "、".join(
        f"{key} {value}" for key, value in sorted(counts.items())
    )
    rows = [
        [
            index + 1,
            item.get("ts_code", "n/a"),
            item.get("name", "n/a"),
            item.get("category", "n/a"),
        ]
        for index, item in enumerate(whitelist)
    ]
    whitelist_table = _table(
        ["序号", "代码", "名称", "`index_basic.category`"], rows
    )

    union_rows = []
    for item in ident.get("union_checks", []) or []:
        union_rows.append(
            [
                item.get("date", "n/a"),
                "是" if item.get("available") else "否",
                _int(item.get("n_rows")),
                _int(item.get("n_l1_rows")),
                _int(item.get("all_codes_union")),
                _int(item.get("l1_union")),
                "是" if item.get("unions_equal") else "否",
                _int(item.get("non_l1_not_subset_count")),
            ]
        )

    return f"""### 2.4 申万一级 31 个代码的确定方法

`index_basic.parquet` 共 {_int(basic.get('n_rows'))} 行，其中 `market == "SW"` 为
{_int(basic.get('sw_rows'))} 行；`category` 分布为 {count_text or 'n/a'}。
**不存在「一级行业指数」这一分类值**（`has_first_level_category =
{basic.get('has_first_level_category')}`），因此无法只靠 `category` 区分申万一级 /
二级 / 三级。本项目的筛选条件是：

1. 使用申万一级标准代码固定白名单（31 个，见下表）；
2. 在 `sw_l1_daily.parquet` 中要求样本期每个交易日恰好 31 行；
3. 用 `con_codes` 成分并集做可复核验证：31 个一级代码的成分并集必须等于全部
   申万代码的成分并集，且所有非一级代码的成分必须是该并集的子集。

{whitelist_table}

**并集验证结果：**

{_table(
    ['验证日', '当日有数据', '总行数', '其中一级行数', '全部代码成分并集', '一级代码成分并集', '两者相等', '非一级不是子集的数量'],
    union_rows,
)}

{ident.get('union_conclusion', 'n/a')}

申万一级指数在样本内的每日代码数：最小 {_int(_g(audit, 'sw_l1', 'per_date_counts', 'min'))}、
最大 {_int(_g(audit, 'sw_l1', 'per_date_counts', 'max'))}、
中位数 {_num(_g(audit, 'sw_l1', 'per_date_counts', 'median'), 1)}；
不等于最大值的交易日数 {_int(_g(audit, 'sw_l1', 'per_date_counts', 'n_dates_not_equal_max'))}。
"""


def _defect_day_section(audit: dict) -> str:
    defect = _g(audit, "stock_daily", "defect_days", default={}) or {}
    rows = []
    for item in defect.get("per_date", []) or []:
        rows.append(
            [
                item.get("date", "n/a"),
                _int(item.get("n_rows")),
                _int(item.get("close_nan")),
                _int(item.get("adj_factor_nan")),
                _int(item.get("pct_chg_nan")),
                _int(item.get("listed_days_nan")),
            ]
        )
    return f"""### 2.5 主库 5 个已知缺陷日

台账来源：`{defect.get('source_manifest', 'n/a')}`。

{_table(['日期', '当日行数', 'close 缺失', 'adj_factor 缺失', 'pct_chg 缺失', 'listed_days 缺失'], rows)}

**明确判断：{defect.get('verdict', 'n/a')}**

本项目的主结果使用官方行业指数与官方基准指数，不依赖 `listed_days`，因此这 5 天
对主结果没有影响；缺陷登记仅用于说明个股主库的已知质量边界。按 P22 口径跳过
`listed_days` 并留痕，不改写主库。
"""


def _data_section(audit: dict, meta: dict) -> str:
    cal = audit.get("calendar", {}) or {}
    long_cal = cal.get("long_sample", {}) or {}
    short_cal = cal.get("short_sample", {}) or {}
    gap_cal = cal.get("excluded_gap", {}) or {}
    sw = audit.get("sw_l1", {}) or {}
    csi300 = _g(audit, "benchmarks", "CSI300", default={}) or {}
    csi500 = _g(audit, "benchmarks", "CSI500", default={}) or {}
    short_meta = meta.get("short", {}) or {}
    n_stock_short = short_meta.get("n_sample_days", short_cal.get("n_dates"))
    n_official_short = short_meta.get("n_official_sector_days_in_sample", "n/a")
    missing_short = short_meta.get("missing_sector_days_in_sample", []) or []
    gap_days = gap_cal.get("n_dates", "n/a")
    return f"""## 二、数据与缺口

### 2.1 数据源

{_source_table(audit)}

### 2.2 分段口径

{_segment_table(meta)}

### 2.3 交易日历、覆盖与缺口

- 交易日历以个股主库 `stock_daily.parquet` 的 `trade_date` 为准。
- 长段 2019-01-01~2025-12-31 共 {_int(long_cal.get('n_dates'))} 个交易日；官方申万一级
  指数缺失 {_int(sw.get('missing_long_days'))} 日。
- 短段 2026-07-03~2026-09-30 共 {_int(n_stock_short)} 个个股交易日；官方申万一级指数
  可观测 {_int(n_official_short)} 日，缺 {missing_short if missing_short else '无'}。
- **62 / 63 日口径说明**：v2 预注册正文写「短段取交集，实际 62 个交易日」，
  指的是官方申万行业指数可观测日；回测样本为保留完整交易日收益，取个股主库日历
  **{_int(n_stock_short)} 日**。2026-08-11 官方申万缺行，该日 S1/S2/S3 布尔信号沿用
  2026-08-10 的已知值（只对布尔信号 ffill，不对 strength / breadth 插值），
  000300 门控仍使用该日官方收盘价。短段只作描述性参考，不参与显著性判断。
- 000300 在短段缺失 {_int(csi300.get('missing_short_days'))} 日、000905 缺失
  {_int(csi500.get('missing_short_days'))} 日；2026Q3 两指数均为
{_int(csi300.get('q3_rows'))} 行，`close` 缺失 {_int(csi300.get('q3_close_nan'))} 行。
- 2026-09-25 不在个股主库交易日历中，按休市处理，不计为缺失。
- 2026-10-01~2026-11-30 个股主库仍有 {_int(gap_days)} 个交易日，但 `D:/astock/index/`
  下的行业指数与 000300/000905 全部停在 2026-09-30（mtime 2026-10-05）。该段按
  **方案 (a)：标注为数据缺口、不纳入统计**，不用个股聚合代理进入主结果。

{_l1_identification_section(audit)}

{_defect_day_section(audit)}
"""


def _method_section(meta: dict, overlap: dict, pit: dict) -> str:
    ov25 = overlap.get("overlap_2025", {}) or {}
    ovq3 = overlap.get("overlap_2026q3", {}) or {}
    short_rule = _g(meta, "short", "signal_carry_forward_rule", default="n/a")
    pit_word = "通过" if pit.get("passed") else "失败"
    return f"""## 三、方法与口径

### 3.1 板块收益与 RPS

- **主口径**：`sw_l1_daily.parquet` 中 31 个申万一级行业指数的官方收盘价，
  日收益取官方 `pct_change / 100`；N 日收益为 `close_T / close_(T-N) - 1`。
- **RPS**：31 个行业 N 日收益的横截面百分位，最弱 0、最强 100，平均秩处理并列。
  窗口 N = 20 / 60 / 120 个交易日，主窗口 20。
- **权重口径**：主结果直接使用指数公司编制的官方行业指数，天然按其自由流通市值
  加权规则计算，本项目不再自建权重。个股聚合只在重叠期做交叉校验，使用 T-1 日
  `free_share × close` 作为权重，缺失时退回 T-1 日 `circ_mv`；单日个股收益
  `|ret| > 30%` 的样本在聚合前剔除（分子分母同时剔除）并记录条数。

### 3.2 信号定义（v2）

v2 不再对 RPS 本身取中位数或占比，而是用 RPS 只做 top-K 排序，信号输入改为
**原始 N 日收益**：

{_table(
    ['变体', 'v2 定义', '经济含义'],
    [
        ['S1 强度', '按 RPS_N 排序取前 K=5 个行业，其原始 N 日收益的等权平均 > 0', '最强的一批板块自身在上涨，而不是仅仅排名靠前'],
        ['S2 广度', '原始 N 日收益 > 0 的行业数 / 有效行业数 > 0.5', '多数行业参与上涨，而不是少数板块拉指数'],
        ['S3 动量', 'S1 强度指标的 5 个交易日变化 > 0', '领涨板块的绝对强度仍在改善'],
        ['大盘门控', '官方 000300 收盘价 > 60 日移动平均', '控制系统性下行风险'],
    ],
)}

K=5、广度阈值 0.5、动量回看 5 日均在 v2 预注册文件中冻结；其中 K=5 与 0.5 是
自然默认值，不是从回测结果反推。每个变体分别测试单独使用与 `AND` 大盘门控。

### 3.3 执行与成本

- 信号在 T 日收盘确认，T+1 日收盘执行；回测持仓 `position = signal.shift(2)`，
  即 T 日信号从 T+2 日起才吃到收益。
- 信号开 → 满仓固定基准；信号关 → 空仓，现金收益 0。
- 单边交易成本 5bps，按实际开关次数计；买入持有计一次期初买入成本，期末不强制平仓。
- 短段 2026-08-11 的板块信号沿用规则：{short_rule}

### 3.4 回测框架

- 持仓标的固定，不做任何个股选择：分别使用官方沪深300（000300）与官方中证500
  （000905）收盘价的日收益。
- 日胜率 = 收益为正的交易日 / 全部交易日；月胜率 = 收益为正的自然月 / 全部自然月；
  空仓日按 0 收益计入分母。
- 持仓天数占比 = 持仓为 1 的交易日 / 全部交易日；买入/卖出次数按 0→1、1→0 计；
  平均每次持有天数 = 持仓天数 / 买入次数。

### 3.5 重叠期交叉校验口径

官方申万一级指数 vs 个股聚合：2025 全年 {_int(ov25.get('n_days'))} 日，31 个行业
日收益相关性中位数 {_num(_g(ov25, 'daily_return_corr', 'median'), 4)}；
2026Q3 {_int(ovq3.get('n_days'))} 日，相关性中位数
{_num(_g(ovq3, 'daily_return_corr', 'median'), 4)}。聚合口径只用于校验，不进入
任何主结果收益或信号。

### 3.6 PIT 自检

`research/test_pit.py` 对官方 RPS、v2 信号、000300 门控与个股聚合分别做截断重算：
删除 T 日之后的所有输入，重新计算 T 日指标，要求逐位相等。结果：**{pit_word}**，
共 {_int(pit.get('n_checks'))} 项检查、失败 {_int(pit.get('n_failed'))} 项。
详见 `results/pit_check.json`。
"""


def _prereg_section(prereg: dict, meta: dict) -> str:
    v1 = prereg.get("v1", {}) or {}
    short_days = _g(meta, "short", "n_sample_days", default=None)
    return f"""## 四、预注册判据

### 4.1 双版本指纹

{_table(
    ['版本', '文件', '冻结 commit', 'sha256', '状态'],
    [
        ['v1', f"`{v1.get('path', 'n/a')}`", f"`{v1.get('commit', 'n/a')}`", f"`{v1.get('sha256', 'n/a')}`", '保留不改；数学退化，不可检验'],
        ['v2', f"`{prereg.get('path', 'n/a')}`", f"`{prereg.get('commit', 'n/a')}`", f"`{prereg.get('sha256', 'n/a')}`", '唯一正式判据；先冻结后跑回测'],
    ],
)}

v2 冻结值与代码内校验值一致：**{prereg.get('sha256_match')}**。

### 4.2 为什么有 v2

v1 的 S1/S2/S3 直接对横截面百分位（RPS）再做统计。31 个行业的平均秩百分位是
固定均匀刻度，横截面中位数恒等于 50，`RPS >= 80` 的行业恒为 7 个（7/31 =
22.58%），中位数的 5 日变化恒为 0；因此 v1 的 S1（中位数 > 60）、S2（占比 >
0.25）、S3（5 日变化 > 0）在数学上不可能触发。**这是定义缺陷，不是策略被证伪。**

{_table(
    ['项目', 'v1', 'v2'],
    [
        ['S1 强度', 'RPS 横截面中位数 > 60', 'top-K（K=5）RPS 行业的等权原始 N 日收益 > 0'],
        ['S2 广度', 'RPS >= 80 的行业占比 > 0.25', '原始 N 日收益 > 0 的行业占比 > 0.5'],
        ['S3 动量', 'RPS 中位数的 5 日变化 > 0', 'S1 强度指标的 5 日变化 > 0'],
        ['短段终点', '2026-11-30', '2026-09-30（官方指数覆盖止点）'],
    ],
)}

以下与 v1 **逐项一致，未改动**：长段样本、基准、000300 > MA60 门控、T+1 执行、
现金收益 0、单边 5bps 成本、四个评估格、A/B 判据阈值、主检验格、三态判定规则。
v2 是最后一次定义修订，**不设 v3**；若 v2 未达到成立标准，按冻结规则照实结题。

### 4.3 判定规则

四个评估格：长段×沪深300、长段×中证500、短段×沪深300、短段×中证500。
每个格子必须同时通过：

- **A 相对买入持有**：Sharpe 至少高 0.10；最大回撤绝对值至少降低 30%；年化收益
  不低于买入持有的 80%。
- **B 相对仅大盘门控**：Sharpe 至少高 0.10；最大回撤不高于仅门控；年化收益
  不低于仅门控的 90%。

- **成立**：四格 A+B 全部通过。
- **不成立**：主检验格（长段×沪深300×S1_AND_gate×RPS20）A 或 B 任一失败。
- **证据不足**：主检验格通过，但四格未全部通过。

短段只有 {_int(short_days)} 个交易日级别的样本量，
报告明确标注为**描述性参考，不参与显著性判断**；冻结规则不改。
"""


def _pit_section(pit: dict) -> str:
    rows = []
    for name, label in (
        ("official", "官方申万 RPS + v2 信号"),
        ("gate", "官方 000300 门控（MA60）"),
        ("alignment", "2026-08-11 缺日对齐"),
        ("aggregated", "个股聚合（仅交叉校验）"),
    ):
        section = pit.get(name, {}) or {}
        rows.append(
            [
                label,
                _int(section.get("n_checks")),
                _int(section.get("n_failed")),
                "通过" if section.get("n_failed") == 0 else "失败",
            ]
        )
    return f"""## 五、PIT 自检结果

{_table(['检查层', '检查项', '失败项', '结果'], rows)}

定义：{pit.get('definition', 'n/a')}

官方申万检查日期：{', '.join(pit.get('official', {}).get('dates', []) or [])}；
聚合抽查日期：{', '.join(pit.get('aggregated', {}).get('dates', []) or [])}。
2026-08-11 的布尔信号沿用 2026-08-10 已知值，数值列保持缺省、不插值。
"""


def _signal_diagnostics(
    summary: pd.DataFrame, daily: pd.DataFrame | None
) -> str:
    rows = []
    identity_rows = []
    for sample in ("long", "short"):
        for benchmark in ("CSI300", "CSI500"):
            s1 = _lookup(summary, sample, benchmark, "S1", 20)
            rows.append(
                [
                    SAMPLE_LABELS[sample],
                    BENCH_LABELS[benchmark],
                    _pct(s1["exposure"]),
                    _int(s1["buy_count"]),
                    _num(s1["avg_hold_days"], 1),
                    _num(s1["sharpe"]),
                    _pct(s1["max_drawdown"]),
                ]
            )
            if daily is not None:
                gate = daily.loc[
                    (daily["sample"] == sample)
                    & (daily["benchmark"] == benchmark)
                    & (daily["variant"] == "gate_only")
                ].sort_values("trade_date")
                both = daily.loc[
                    (daily["sample"] == sample)
                    & (daily["benchmark"] == benchmark)
                    & (daily["variant"] == "S1_AND_gate")
                    & (daily["window"] == cfg.PRIMARY_WINDOW)
                ].sort_values("trade_date")
                merged = gate.loc[:, ["trade_date", "position"]].merge(
                    both.loc[:, ["trade_date", "position"]],
                    on="trade_date",
                    suffixes=("_gate", "_both"),
                )
                same = int(
                    (
                        merged["position_gate"]
                        == merged["position_both"]
                    ).sum()
                )
                identity_rows.append(
                    [
                        SAMPLE_LABELS[sample],
                        BENCH_LABELS[benchmark],
                        f"{same}/{len(merged)}",
                        "是" if same == len(merged) else "否",
                    ]
                )

    identity_text = ""
    if identity_rows:
        identity_text = (
            "\n\n**S1_AND_gate 与仅大盘门控的逐日持仓对比：**\n\n"
            + _table(
                ["样本", "基准", "持仓相同天数", "完全相同"],
                identity_rows,
            )
        )
    return f"""### 6.3 信号诊断

S1 单独使用时的持仓特征：

{_table(['样本', '基准', '持仓占比', '买入次数', '平均持有天数', 'Sharpe', '最大回撤'], rows)}
{identity_text}

如果上表显示「完全相同」，说明 S1 在大盘门控为开的日子里恒为开；此时
S1_AND_gate 在逐日层面退化为「仅大盘门控」，板块 RPS 强度信号没有提供增量。
这不是实现错误，而是信号本身在这段样本上的实际行为，报告照实披露。
"""


def _results_section(
    summary: pd.DataFrame, daily: pd.DataFrame | None
) -> str:
    control_sections = []
    full_sections = []
    for sample in ("long", "short"):
        for benchmark in ("CSI300", "CSI500"):
            title = f"{SAMPLE_LABELS[sample]} × {BENCH_LABELS[benchmark]}"
            control_sections.append(
                f"#### {title}\n\n"
                + _control_table(summary, sample, benchmark)
            )
            full_sections.append(
                f"#### {title}\n\n"
                + _full_variant_table(summary, sample, benchmark)
            )
    return (
        "## 六、回测结果\n\n"
        "### 6.1 四组对照\n\n"
        "四组统一使用 S1/RPS20 作为板块 RPS 代表，便于和主检验对齐。\n\n"
        + "\n\n".join(control_sections)
        + "\n\n### 6.2 全部变体结果\n\n"
        + "以下为全部预注册变体，不挑选、不隐藏。标「主检验」的行是确认性检验，"
        + "其余均为探索性结果。\n\n"
        + "\n\n".join(full_sections)
        + "\n\n"
        + _signal_diagnostics(summary, daily)
        + "\n"
    )


def _criteria_table(criteria: dict) -> str:
    body = []
    for cell in criteria.get("cells", []) or []:
        body.append(
            [
                SAMPLE_LABELS.get(cell["sample"], cell["sample"]),
                BENCH_LABELS.get(cell["benchmark"], cell["benchmark"]),
                _num(_g(cell, "primary", "sharpe")),
                _num(_g(cell, "buy_and_hold", "sharpe")),
                f"{cell.get('sharpe_improvement_vs_bh', float('nan')):+.3f}"
                if not _is_missing(cell.get("sharpe_improvement_vs_bh"))
                else "n/a",
                _pct((cell.get("mdd_reduction_vs_bh_pct") or 0.0) / 100.0),
                _num(cell.get("annual_return_ratio_vs_bh"), 2),
                _num(_g(cell, "gate_only", "sharpe")),
                f"{cell.get('sharpe_improvement_vs_gate', float('nan')):+.3f}"
                if not _is_missing(cell.get("sharpe_improvement_vs_gate"))
                else "n/a",
                _pct(_g(cell, "primary", "max_drawdown")),
                _pct(_g(cell, "gate_only", "max_drawdown")),
                _num(cell.get("annual_return_ratio_vs_gate"), 2),
                "是" if cell.get("passed") else "否",
            ]
        )
    return _table(
        [
            "样本",
            "基准",
            "主检验 Sharpe",
            "买入持有 Sharpe",
            "ΔSharpe vs BH",
            "MDD 降幅",
            "年化/BH",
            "仅门控 Sharpe",
            "ΔSharpe vs 门控",
            "主检验 MDD",
            "门控 MDD",
            "年化/门控",
            "通过",
        ],
        body,
    )


def _check_detail_table(criteria: dict) -> str:
    body = []
    for cell in criteria.get("cells", []) or []:
        primary = cell.get("primary", {}) or {}
        bh = cell.get("buy_and_hold", {}) or {}
        gate = cell.get("gate_only", {}) or {}
        checks = cell.get("checks", {}) or {}
        sample = SAMPLE_LABELS.get(cell["sample"], cell["sample"])
        benchmark = BENCH_LABELS.get(cell["benchmark"], cell["benchmark"])
        items = [
            (
                "A1 Sharpe ≥ BH+0.10",
                f"{float(primary.get('sharpe', 0.0)) - float(bh.get('sharpe', 0.0)):+.3f}",
                "≥ +0.100",
                "vs_buy_and_hold_sharpe",
            ),
            (
                "A2 MDD 降幅 ≥30%",
                _pct((cell.get("mdd_reduction_vs_bh_pct") or 0.0) / 100.0),
                "≥ 30.00%",
                "vs_buy_and_hold_mdd",
            ),
            (
                "A3 年化 ≥80%×BH",
                _num(cell.get("annual_return_ratio_vs_bh"), 2),
                "≥ 0.80",
                "vs_buy_and_hold_annual_return",
            ),
            (
                "B1 Sharpe ≥ 门控+0.10",
                f"{float(primary.get('sharpe', 0.0)) - float(gate.get('sharpe', 0.0)):+.3f}",
                "≥ +0.100",
                "vs_gate_only_sharpe",
            ),
            (
                "B2 MDD 不劣于门控",
                _pct(primary.get("max_drawdown")),
                f"≥ {_pct(gate.get('max_drawdown'))}",
                "vs_gate_only_mdd",
            ),
            (
                "B3 年化 ≥90%×门控",
                _num(cell.get("annual_return_ratio_vs_gate"), 2),
                "≥ 0.90",
                "vs_gate_only_annual_return",
            ),
        ]
        for label, actual, threshold, key in items:
            body.append(
                [
                    sample,
                    benchmark,
                    label,
                    actual,
                    threshold,
                    "通过" if checks.get(key) else "失败",
                ]
            )
    return _table(
        ["样本", "基准", "检查项", "实际", "门槛", "结果"], body
    )


def _criteria_section(criteria: dict) -> str:
    return f"""## 七、预注册判据逐项评估

{_criteria_table(criteria)}

### 7.1 逐项检查

{_check_detail_table(criteria)}

**最终判定：{criteria.get('verdict', 'n/a')}。**
主检验格通过：{criteria.get('primary_cell_passed')}；
四格全部通过：{criteria.get('all_cells_passed')}。
"""


def _overlap_section(overlap: dict) -> str:
    ov25 = overlap.get("overlap_2025", {}) or {}
    ovq3 = overlap.get("overlap_2026q3", {}) or {}
    rows = []
    for label, item in (
        ("2025 全年", ov25),
        ("2026Q3", ovq3),
    ):
        meta = item.get("aggregation_metadata", {}) or {}
        rows.append(
            [
                label,
                _int(item.get("n_days")),
                _num(_g(item, "daily_return_corr", "median"), 4),
                _num(_g(item, "daily_return_corr", "min"), 4),
                _num(_g(item, "cumulative_diff_bps", "max_abs"), 1),
                _num(_g(item, "rps20_rank_corr", "median"), 4),
                _int(meta.get("n_extreme_return_rows")),
            ]
        )
    return f"""## 八、重叠期交叉校验

官方申万一级指数 vs 个股聚合（个股聚合只作校验，不进入主结果）：

{_table(['区间', '交易日数', '日收益相关性中位数', '最差相关性', '累计差绝对值最大(bps)', 'RPS20 秩相关中位数', '剔除的极端收益条数'], rows)}

极端收益处理：聚合前剔除 `|单日收益| > 30%` 的样本（分子分母同时剔除），
用于避免新股、复牌、除权等异常值把行业收益放大。该处理只影响交叉校验口径，
不影响官方指数主结果。
"""


def _limitations_section(
    audit: dict, criteria: dict, overlap: dict
) -> str:
    short_meta = _g(audit, "calendar", "short_sample", default={}) or {}
    n_short = short_meta.get("n_dates", "n/a")
    return f"""## 九、局限

1. **v1 不可检验，不是被证伪**：v1 的 S1/S2/S3 在 31 个行业的平均秩百分位上
   数学恒为 0 次触发；因此不能用 v1 的结果评价板块 RPS。v1 文件原样保留，v2 是
   唯一正式判据。
2. **短段样本很短**：2026-07-03~2026-09-30 仅 {_int(n_short)} 个个股交易日，
   年化与 Sharpe 的抽样误差很大；短段只作**描述性参考，不参与显著性判断**。
3. **62 / 63 日口径差异**：预注册正文的 62 指官方申万可观测日；回测为保留完整
   交易日收益取 63 日，2026-08-11 的板块信号沿用 08-10。该差异只影响短段描述性
   数字，不改变任何判据阈值，也不改变主检验格（长段）的结论。
4. **官方指数断档**：2026-10-01~2026-11-30 没有官方行业指数与 000300/000905，
   按方案 (a) 剔除，没有用个股聚合硬拼。短段因此止于 2026-09-30。
5. **S1 几乎恒开，AND 门控退化为门控本身**：S1 单独使用时持仓占比很高，且在
   大盘门控为开的日子里恒为开，导致 S1_AND_gate 与仅大盘门控逐日持仓完全相同；
   板块 RPS 强度信号没有提供增量。这是本轮最重要的负面发现之一，不能把
   「AND 门控后回撤下降」误读为板块 RPS 的贡献。
6. **成本与执行偏乐观**：单边 5bps 未含冲击成本、滑点、停牌无法成交、涨跌停
   无法成交；全进全出的开关策略在真实市场中的成本会更高。
7. **多重检验**：确认性检验只有一格（长段×沪深300×S1_AND_gate×RPS20），其余
   3 个评估格、60/120 日窗口、S2/S3 与单独板块信号均为探索性；报告不因探索性
   结果好看而改变主结论。
8. **个股聚合只作校验**：聚合口径依赖 `free_share` / `circ_mv` 与 `con_codes`，
   存在权重口径差异；重叠期相关性虽高，但不是官方指数本身，不能替代主口径。
9. **P22 缺陷日口径可能偏保守**：5 个缺陷日的 `close` / `adj_factor` /
   `pct_chg` 完全可用，只有 `listed_days` 损坏；P22 当时「整日跳过」损失了 5 天
   可用样本。这只是观察，**不回头修改 P22**，也不属于本项目范围；对本项目主结果
   无影响。
10. **P12 同类退化信号核查**：P12 的板块 RPS 用法是「取前 5 个板块」作为个股
    筛选漏斗，未使用「RPS 横截面中位数 > 60」或「RPS >= 80 占比」这类阈值，
    因此未发现 v1 同类退化定义；本轮只做关键词层面的核对，未逐行复核 P12 全部
    代码。
"""


def _conclusion_text(criteria: dict) -> tuple[str, str]:
    cell = (criteria.get("cells") or [{}])[0]
    primary = cell.get("primary", {}) or {}
    bh = cell.get("buy_and_hold", {}) or {}
    gate = cell.get("gate_only", {}) or {}
    failed = ", ".join(cell.get("failed_checks", []) or []) or "无"
    summary = (
        f"**结论：{criteria.get('verdict', 'n/a')}。** 主检验格（长段 × 沪深300 × "
        f"S1_AND_gate × RPS20）Sharpe {_num(primary.get('sharpe'))}，"
        f"买入持有 {_num(bh.get('sharpe'))}，仅大盘门控 {_num(gate.get('sharpe'))}；"
        f"最大回撤 {_pct(primary.get('max_drawdown'))} vs 买入持有 "
        f"{_pct(bh.get('max_drawdown'))}（降幅 "
        f"{_pct((cell.get('mdd_reduction_vs_bh_pct') or 0.0) / 100.0)}）；"
        f"年化 {_pct(primary.get('annualized_return'))} vs 买入持有 "
        f"{_pct(bh.get('annualized_return'))}。未通过项：{failed}。"
    )
    if criteria.get("verdict") == "不成立":
        detail = (
            "主检验格未同时满足「相对买入持有」与「相对仅大盘门控」的预注册门槛，"
            "按冻结规则判定为**不成立**。板块级 RPS 择时没有达到替代或增强既有"
            "「000300 > MA60」大盘门控的标准；本项目不进入实盘化流程，也不设 v3"
            "改定义重跑。"
        )
    elif criteria.get("verdict") == "成立":
        detail = (
            "四个评估格均通过预注册门槛，判定为**成立**。这只说明在本样本、本口径"
            "下有效；仍需独立样本外验证与交易成本压力测试，不能直接上线。"
        )
    else:
        detail = (
            "主检验格通过，但四个评估格未全部通过，按冻结规则只能判定为"
            "**证据不足**；不得把主检验格的通过单独解读为策略成立。"
        )
    return summary, detail


def _report_header(
    meta: dict, prereg: dict, conclusion: str, detail: str
) -> str:
    v1 = prereg.get("v1", {}) or {}
    return f"""# 板块级 RPS 择时/大盘门控回测验证（Project 26）

> **判定口径（原文）**：v1 = 不可检验（数学退化，0 次触发），不是「策略被证伪」；
> v2 = 真正的检验结果；v1→v2 是定义性修复（因为原定义无意义），不是事后择优。

- 生成时间：{meta.get('generated_at', 'n/a')}
- 运行环境：Python {meta.get('python', 'n/a')} / pandas {meta.get('pandas', 'n/a')} / numpy {meta.get('numpy', 'n/a')}
- v2 预注册：`{prereg.get('path', 'n/a')}`，commit `{prereg.get('commit', 'n/a')}`，sha256 `{prereg.get('sha256', 'n/a')}`
- v1 预注册（保留，不作为判据）：`{v1.get('path', 'n/a')}`，commit `{v1.get('commit', 'n/a')}`，sha256 `{v1.get('sha256', 'n/a')}`
- 长段样本：2019-01-01 ~ 2025-12-31（{_g(meta, 'long', 'n_sample_days', default='n/a')} 个交易日）
- 短段样本：2026-07-03 ~ 2026-09-30（{_g(meta, 'short', 'n_sample_days', default='n/a')} 个个股交易日；官方申万可观测 {_g(meta, 'short', 'n_official_sector_days_in_sample', default='n/a')} 日）
- 主检验：S1_AND_gate / RPS20 / 沪深300 / 长段

## 一、一句话结论

{conclusion}

{detail}
"""


def _repro_section() -> str:
    return """## 十一、复现命令

```powershell
cd D:/Workspace/orca/QuantLab/merman

# 全流水线：数据核查 -> 板块 RPS -> 信号 -> 回测 -> 判据 -> 本报告
D:/venvs/p16_chain/Scripts/python.exe projects/Project_26_板块RPS择时/research/run_all.py

# 仅 PIT 自检
D:/venvs/p16_chain/Scripts/python.exe projects/Project_26_板块RPS择时/research/test_pit.py

# 仅数据可用性核查 / 重叠期校验
D:/venvs/p16_chain/Scripts/python.exe projects/Project_26_板块RPS择时/research/data_audit.py
D:/venvs/p16_chain/Scripts/python.exe projects/Project_26_板块RPS择时/research/overlap_check.py

# 合成单测（不依赖 D:/astock）
D:/venvs/p16_chain/Scripts/python.exe -m pytest tests/test_p26_units.py -q
```

所有报告数字均由 `results/` 下的 CSV/JSON 生成；`run_all.py` 会重建这些产物并
重写本报告。报告中的逐日持仓诊断来自 `results/backtest_daily.csv.gz`。

## 十二、产物清单

| 文件 | 内容 |
|---|---|
| `results/data_audit.json` | 数据覆盖、缺口、31 个一级代码、并集验证、缺陷日核查 |
| `results/v1_degenerate_check.json` | v1 数学退化审计（0 次触发） |
| `results/summary.csv` | 全部样本 × 基准 × 变体 × 窗口的指标汇总 |
| `results/backtest_daily.csv.gz` | 逐日净值、持仓、成本、交易明细 |
| `results/overlap_check.json` | 官方申万 vs 个股聚合的重叠期校验 |
| `results/benchmark_check.json` | 官方基准覆盖与收益核查 |
| `results/pit_check.json` | 截断重算 PIT 自检 |
| `results/criteria_eval.json` | 预注册判据四格评估与最终判定 |
| `results/preregistration.json` | v1/v2 判据 commit / sha256 / 冻结日 |
| `results/pipeline_meta.json` | 运行环境、样本日历与产物索引 |
"""


def _load_daily(results_dir: Path) -> pd.DataFrame | None:
    path = results_dir / "backtest_daily.csv.gz"
    if not path.exists():
        return None
    frame = pd.read_csv(
        path,
        usecols=[
            "trade_date",
            "sample",
            "benchmark",
            "variant",
            "window",
            "position",
        ],
        parse_dates=["trade_date"],
    )
    frame["window"] = frame["window"].astype(int)
    return frame


def build_report(results_dir: Path, report_path: Path) -> Path:
    summary = pd.read_csv(
        results_dir / "summary.csv", encoding="utf-8-sig"
    )
    summary["window"] = summary["window"].astype(int)
    audit = _load(results_dir, "data_audit.json")
    overlap = _load(results_dir, "overlap_check.json")
    pit = _load(results_dir, "pit_check.json")
    criteria = _load(results_dir, "criteria_eval.json")
    prereg = _load(results_dir, "preregistration.json")
    meta = _load(results_dir, "pipeline_meta.json")
    daily = _load_daily(results_dir)

    conclusion, detail = _conclusion_text(criteria)
    parts = [
        _report_header(meta, prereg, conclusion, detail),
        _data_section(audit, meta),
        _method_section(meta, overlap, pit),
        _prereg_section(prereg, meta),
        _pit_section(pit),
        _results_section(summary, daily),
        _criteria_section(criteria),
        _overlap_section(overlap),
        _limitations_section(audit, criteria, overlap),
        _conclusion_text_section(criteria, detail),
        _repro_section(),
    ]
    text = "\n".join(parts)
    if re.search(r"\bnan\b", text, flags=re.IGNORECASE):
        raise ValueError("报告正文出现 NaN/nan 文本，请改用 n/a")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(text, encoding="utf-8")
    return report_path


def _conclusion_text_section(criteria: dict, detail: str) -> str:
    verdict = criteria.get("verdict", "n/a")
    if verdict == "成立":
        next_step = "仍需独立样本外验证后再讨论实盘化，不得直接上线。"
    else:
        next_step = "不进入实盘化，不建议替代现有 000300 > MA60 门控。"
    return f"""## 十、结论

{detail}

结合 P12 的个股 RPS 证伪与本次板块级 RPS 择时验证：

- 个股级 RPS 选股：已双重证伪，不再投入。
- 板块级 RPS 择时：本轮判定为 **{verdict}**；{next_step}
- 既有「000300 > MA60」大盘门控：本轮仅作为对照，没有否定其历史结论；
  短段因官方指数断档无法给出等价的官方门控结论。

本轮是板块级 RPS 的第一次正式检验。无论结论好坏，v2 定义不再修改；
若后续要重启该方向，应作为新项目重新预注册，不能在本项目上做 v3 式重跑。
"""


def main() -> None:
    cfg.setup_stdout()
    report_path = cfg.DOCS_REPORTS_DIR / "板块RPS择时回测_20261130.md"
    build_report(cfg.RESULTS_DIR, report_path)
    print("[build_report] written:", report_path)


if __name__ == "__main__":
    main()
