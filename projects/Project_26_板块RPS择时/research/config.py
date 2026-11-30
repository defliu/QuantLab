# coding=utf-8
"""Project 26 全局配置：路径、样本、行业代码、数据读取工具。"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

import pandas as pd


PROJECT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_DIR.parents[1]
RESEARCH_DIR = PROJECT_DIR / "research"
RESULTS_DIR = PROJECT_DIR / "results"
CONFIG_DIR = PROJECT_DIR / "config"
PREREG_PATH = CONFIG_DIR / "falsification_criteria_v2.yaml"
PREREG_V1_PATH = CONFIG_DIR / "falsification_criteria.yaml"
DOCS_REPORTS_DIR = REPO_ROOT / "docs" / "reports"

ASTOCK_ROOT = Path("D:/astock")
STOCK_DAILY = ASTOCK_ROOT / "daily" / "stock_daily.parquet"
SW_L1_DAILY = ASTOCK_ROOT / "index" / "sw_l1_daily.parquet"
CI_L1_DAILY = ASTOCK_ROOT / "index" / "ci_l1_daily.parquet"
INDEX_BASIC = ASTOCK_ROOT / "index" / "index_basic.parquet"
INDEX_DAILY_DIR = ASTOCK_ROOT / "index" / "index_daily"

# 申万一级 31 个行业。index_basic.category 无法可靠区分一级/多级，
# 因此使用固定白名单 + 每日 31 行的数量校验（见 data_audit.py）。
SW_L1_CODES: tuple[str, ...] = (
    "801010.SI", "801030.SI", "801040.SI", "801050.SI", "801080.SI",
    "801110.SI", "801120.SI", "801130.SI", "801140.SI", "801150.SI",
    "801160.SI", "801170.SI", "801180.SI", "801200.SI", "801210.SI",
    "801230.SI", "801710.SI", "801720.SI", "801730.SI", "801740.SI",
    "801750.SI", "801760.SI", "801770.SI", "801780.SI", "801790.SI",
    "801880.SI", "801890.SI", "801950.SI", "801960.SI", "801970.SI",
    "801980.SI",
)

# 中信一级 30 个行业（CI005001~CI005030）。仅用于数据可用性核查。
CI_L1_CODES: tuple[str, ...] = tuple(f"CI005{i:03d}.CI" for i in range(1, 31))

BENCHMARKS: dict[str, str] = {
    "CSI300": "000300.SH",
    "CSI500": "000905.SH",
}

SAMPLES: dict[str, tuple[str, str]] = {
    "long": ("2019-01-01", "2025-12-31"),
    "short": ("2026-07-03", "2026-09-30"),
}

SECTOR_WINDOWS: tuple[int, ...] = (20, 60, 120)
PRIMARY_WINDOW = 20
PRIMARY_VARIANT = "S1_AND_gate"
PRIMARY_SAMPLE = "long"
PRIMARY_BENCHMARK = "CSI300"

COST_BPS = 5.0
TRADING_DAYS = 252

# v2 信号参数（在 v2 预注册文件中冻结，先冻结后回测）。
TOP_K = 5
BREADTH_THRESHOLD = 0.5
MOMENTUM_LOOKBACK = 5

# 个股聚合只用于重叠期交叉校验；单日极端收益先剔除再聚合。
EXTREME_RETURN_CLIP = 0.30

# 2026-09-30 之后官方行业指数断档；短段在 09-30 截止。
SHORT_SECTOR_FREEZE_DATE = "2026-09-30"

EXPECTED_PREREG_SHA256 = (
    "04A99D5445CD7843ECBBF420C5238F4257217E5216041C5E1EB6F10B8BEE75CB"
)


def ensure_dirs() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    DOCS_REPORTS_DIR.mkdir(parents=True, exist_ok=True)


def setup_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def read_stock_daily(
    start: str | pd.Timestamp,
    end: str | pd.Timestamp,
    columns: Sequence[str],
) -> pd.DataFrame:
    """只读指定日期区间与列；索引 MultiIndex 统一 reset 成普通列。"""
    # pyarrow 只有本地研究环境需要；延迟导入，避免 CI 单元测试被迫安装。
    import pyarrow.dataset as ds

    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    table = ds.dataset(str(STOCK_DAILY), format="parquet").to_table(
        columns=list(columns),
        filter=(ds.field("trade_date") >= start_ts)
        & (ds.field("trade_date") <= end_ts),
    )
    df = table.to_pandas().reset_index()
    if "trade_date" not in df.columns:
        raise RuntimeError("stock_daily 读取后缺少 trade_date 列")
    return df


def read_stock_calendar(start: str, end: str) -> pd.DatetimeIndex:
    df = read_stock_daily(start, end, ["trade_date"])
    cal = pd.DatetimeIndex(sorted(pd.to_datetime(df["trade_date"].unique())))
    return cal


def load_index_daily(
    code: str,
    columns: Sequence[str] | None = None,
) -> pd.DataFrame:
    path = INDEX_DAILY_DIR / f"{code}.parquet"
    if not path.exists():
        raise FileNotFoundError(path)
    df = pd.read_parquet(path, columns=list(columns) if columns else None)
    if isinstance(df.index, pd.MultiIndex):
        df = df.reset_index()
    elif "trade_date" not in df.columns:
        df = df.reset_index()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    return df.sort_values("trade_date").reset_index(drop=True)


def load_sw_l1_daily(columns: Sequence[str] | None = None) -> pd.DataFrame:
    df = pd.read_parquet(
        SW_L1_DAILY, columns=list(columns) if columns else None
    )
    if isinstance(df.index, pd.MultiIndex):
        df = df.reset_index()
    elif "trade_date" not in df.columns:
        df = df.reset_index()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    return df


def load_ci_l1_daily(columns: Sequence[str] | None = None) -> pd.DataFrame:
    df = pd.read_parquet(
        CI_L1_DAILY, columns=list(columns) if columns else None
    )
    if isinstance(df.index, pd.MultiIndex):
        df = df.reset_index()
    elif "trade_date" not in df.columns:
        df = df.reset_index()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    return df


def percentile_rank_cs(frame: pd.DataFrame) -> pd.DataFrame:
    """横截面百分位：最弱 0、最强 100，忽略 NaN。"""
    ranks = frame.rank(axis=1, method="average")
    counts = frame.notna().sum(axis=1)
    denom = (counts - 1).where(counts > 1, 1)
    out = ranks.sub(1.0, axis=0).div(denom, axis=0) * 100.0
    out = out.where(frame.notna())
    return out


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def git_commit_for(path: Path) -> str | None:
    try:
        out = subprocess.check_output(
            ["git", "log", "-1", "--format=%H", "--", str(path)],
            cwd=str(REPO_ROOT),
            stderr=subprocess.DEVNULL,
        )
        commit = out.decode("utf-8", errors="replace").strip()
        return commit or None
    except Exception:
        return None


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (pd.Timestamp,)):
        return obj.strftime("%Y-%m-%d")
    if isinstance(obj, (pd.Timedelta,)):
        return str(obj)
    if hasattr(obj, "item"):
        return obj.item()
    if isinstance(obj, (set, tuple)):
        return list(obj)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return None
    raise TypeError(f"无法序列化类型: {type(obj)!r}")


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(
            payload,
            fh,
            ensure_ascii=False,
            indent=2,
            default=_json_default,
        )


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def fmt_pct(value: float, digits: int = 2) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "n/a"
    return f"{value * 100:.{digits}f}%"


def fmt_num(value: float, digits: int = 3) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "n/a"
    return f"{value:.{digits}f}"


def reindex_columns(frame: pd.DataFrame, columns: Iterable[str]) -> pd.DataFrame:
    cols = list(columns)
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        for c in missing:
            frame[c] = float("nan")
    return frame.loc[:, cols]
