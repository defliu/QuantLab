# coding: utf-8
"""统一数据/模型路径配置（部署到服务器时，只需修改本文件）。

集中管理所有脚本的数据源/输出/模型路径，避免散落硬编码。
部署时：修改 ASTOCK_DIR / UNIVERSE / MODEL_DIR 指向服务器路径即可。
"""
import json
import logging
import os

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))

_log = logging.getLogger(__name__)

# ---- 主数据（周更权威快照，只读）----
ASTOCK_DIR = "D:/astock"     # 2026-08-28 服务器部署：原为 D:/astock（原开发机盘符），本机无 E 盘；主库已迁至 D:/astock
MAIN_DAILY = os.path.join(ASTOCK_DIR, "daily", "stock_daily.parquet")
# Tushare daily_basic 日刷估值（2026-09-26 方案A：scripts/refresh_online_incremental.py 每日盘后刷新）
DAILY_BASIC = os.path.join(ASTOCK_DIR, "daily", "daily_basic.parquet")
FINANCE_DIR = os.path.join(ASTOCK_DIR, "finance")
BASIC_DIR = os.path.join(ASTOCK_DIR, "basic")

# ---- 行情增量目录（2026-08-28 新增，研发/回测使用）----
# 用户约定：每周行情增量数据以"周区间"子目录形式放入 D:/astock/Updatedata，
# 每个子目录内为独立 parquet（stock_daily.parquet / stock_1min_data.parquet 等）。
# 读取时按"主仓 + 增量合并"处理：增量目录按日期去重后覆盖/追加到主仓，增量优先。
UPDATE_DATA_DIR = os.path.join(ASTOCK_DIR, "Updatedata")
# 增量目录内周子目录的命名前缀约定（如 "8.17-8.21"），用于扫描识别
UPDATE_SUBDIR_PREFIX_HINT = "."

# B4 日线完整性校验：默认开启；仅排障时可显式 P16_DATA_VALIDATION=0 绕过，
# 绕过会在每次读取时打印 [DATA-VALIDATION][BYPASS] 醒目告警。
DATA_VALIDATION_ENV = "P16_DATA_VALIDATION"
KEY_COLUMNS = ("trade_date", "ts_code")
MIN_MAIN_ROWS = 1000
MIN_MAIN_DATES = 20
MIN_INCREMENT_ROWS = 100
MIN_INCREMENT_DATES = 1


class DataValidationError(RuntimeError):
    """主仓 / 增量日线缺失、损坏或口径不完整。"""

# 股票池
UNIVERSE = "D:/QuantLab/data/universe_all_a.csv"

# ---- 财务表（finance/ 目录下）----
FIN_FINA_INDICATOR = os.path.join(FINANCE_DIR, "fina_indicator.parquet")
FIN_FORECAST = os.path.join(FINANCE_DIR, "forecast.parquet")
FIN_EXPRESS = os.path.join(FINANCE_DIR, "express.parquet")
FIN_DIVIDEND = os.path.join(FINANCE_DIR, "dividend.parquet")
FIN_SHARE_CHANGE = os.path.join(FINANCE_DIR, "share_change_event.parquet")

# ---- 模型输出（LightGBM 需英文路径）----
MODEL_DIR = "D:/QuantLab/models"

# ---- 项目输出目录 ----
DATA_DIR = os.path.join(PROJECT_DIR, "data")
LIVE_DIR = os.path.join(PROJECT_DIR, "data_live")

# ---- G2 生产模型 live 指针（2026-09-01 补：g2_strong_real 周更重训落地）----
# g2_live_model.json 由 train_g2.py --promote 写入；缺失/损坏时先尝试从随 git 跟踪的
# 审计基线快照（docs/baseline/runtime_state_20261203/）自愈恢复，恢复失败才回退 08-25
# 初始 live 模型，并且一定打 WARNING —— 2026-12-04 修复静默回退缺口（W22 摘跟踪后无自愈）。
G2_LIVE_POINTER = os.path.join(DATA_DIR, "g2_live_model.json")
G2_MODEL_FALLBACK = os.path.join(MODEL_DIR, "lgb_model_v3_g2_strong_real_20260825_1964t.txt")
G2_META_FALLBACK = os.path.join(DATA_DIR, "features_v3_g2_strong_real_20260825.json")
# 审计基线快照（只读；由 W22 逐字节采集并随 git 跟踪）
G2_LIVE_BASELINE = os.path.normpath(os.path.join(
    PROJECT_DIR, "..", "..", "docs", "baseline", "runtime_state_20261203",
    "P16_g2_live_model.json"))


def _load_g2_pointer(path):
    """读指针文件并校验指向的文件存在。成功返回 dict，否则 None。"""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    mp, mt = d.get("model_path"), d.get("meta_path")
    if mp and mt and os.path.exists(mp) and os.path.exists(mt):
        return d
    return None


def _write_pointer_atomic(path, d):
    """原子落盘指针（tmp + os.replace），避免半截文件。"""
    tmp = path + ".tmp_selfheal"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def g2_live_source():
    """诊断用：返回 (model_path, meta_path, source)。

    source 取值：
      pointer  正常读到运行时指针
      selfheal 运行时指针缺失/损坏，已从审计基线恢复并落盘
      fallback 指针与基线都不可用，回退 08-25 初始模型（已打 WARNING）
    """
    d = _load_g2_pointer(G2_LIVE_POINTER)
    if d is not None:
        return d["model_path"], d["meta_path"], "pointer"

    reason = "不存在" if not os.path.exists(G2_LIVE_POINTER) else "损坏或指向的文件缺失"
    base = _load_g2_pointer(G2_LIVE_BASELINE)
    if base is not None:
        try:
            _write_pointer_atomic(G2_LIVE_POINTER, base)
            _log.warning(
                "g2_live_model.json %s；已从审计基线 %s 自愈恢复并落盘（model=%s）",
                reason, os.path.basename(G2_LIVE_BASELINE), os.path.basename(base["model_path"]))
            return base["model_path"], base["meta_path"], "selfheal"
        except OSError as e:
            _log.warning("g2_live_model.json %s；从审计基线恢复失败（%r）", reason, e)

    _log.warning(
        "g2_live_model.json %s 且审计基线不可用 —— 已回退 20260825 初始模型 %s；"
        "G2 信号可能使用 3 个月前旧模型，需人工核查",
        reason, os.path.basename(G2_MODEL_FALLBACK))
    return G2_MODEL_FALLBACK, G2_META_FALLBACK, "fallback"


def g2_live():
    """返回 (model_path, meta_path)：读取 G2 live 指针，缺失/损坏时自愈或告警回退。"""
    mp, mt, _src = g2_live_source()
    return mp, mt


def validation_enabled():
    """P16_DATA_VALIDATION=0/false/no/off 时才关闭校验（默认开启）。"""
    raw = os.environ.get(DATA_VALIDATION_ENV, "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def list_update_weeks(update_dir=None):
    """扫描 Updatedata 下的周增量子目录，按名称排序返回目录路径列表。

    返回每个包含 stock_daily.parquet 的周子目录路径；目录不存在或为空时返回 []。
    调用方无需感知目录命名规则，只需对返回列表逐个读取并合并。
    update_dir 仅用于测试 / 指定替代目录，默认取 UPDATE_DATA_DIR。
    """
    root = UPDATE_DATA_DIR if update_dir is None else update_dir
    if not os.path.isdir(root):
        return []
    weeks = []
    for name in sorted(os.listdir(root)):
        sub = os.path.join(root, name)
        if os.path.isdir(sub) and os.path.isfile(os.path.join(sub, "stock_daily.parquet")):
            weeks.append(sub)
    return weeks


def _resolve_today(today):
    import pandas as pd

    if today is None:
        return pd.Timestamp.now().normalize()
    if isinstance(today, (int, float)) and not isinstance(today, bool):
        text = str(int(today))
        if len(text) == 8:
            return pd.Timestamp(text)
    return pd.Timestamp(today).normalize()


def _normalise_trade_dates(series, label):
    """把 trade_date 归一成 datetime；无法解析或为空直接判损坏。"""
    import pandas as pd

    raw = series
    if pd.api.types.is_datetime64_any_dtype(raw):
        out = pd.to_datetime(raw, errors="coerce")
    elif pd.api.types.is_numeric_dtype(raw):
        out = pd.to_datetime(raw.astype("int64").astype(str), format="%Y%m%d", errors="coerce")
    else:
        text = raw.astype(str).str.strip()
        out = pd.to_datetime(text, format="%Y%m%d", errors="coerce")
        if out.isna().all():
            out = pd.to_datetime(text, errors="coerce")
    bad = int(out.isna().sum())
    if bad:
        raise DataValidationError(
            "%s: trade_date 有 %d 行为空或无法解析（样例 %r）"
            % (label, bad, raw[out.isna()].head(3).tolist()))
    return out


def _ensure_key_index(df, label):
    """统一成 (trade_date, ts_code) MultiIndex；缺列 / 索引名不符即判损坏。"""
    import pandas as pd

    if isinstance(df.index, pd.MultiIndex):
        names = tuple(df.index.names)
        if names != KEY_COLUMNS:
            raise DataValidationError(
                "%s: MultiIndex 名称 %r，期望 %r" % (label, names, KEY_COLUMNS))
        return df
    missing = [c for c in KEY_COLUMNS if c not in df.columns]
    if missing:
        raise DataValidationError("%s: 缺少必需键列 %s" % (label, missing))
    out = df.set_index(list(KEY_COLUMNS))
    out.index.names = list(KEY_COLUMNS)
    return out


def _validate_key_columns(df, label):
    import pandas as pd

    if len(df) == 0:
        raise DataValidationError("%s: 数据为空" % label)
    for col in KEY_COLUMNS:
        values = df.index.get_level_values(col)
        nulls = int(pd.isna(values).sum())
        if nulls:
            raise DataValidationError("%s: %s 有 %d 行为空" % (label, col, nulls))


def _validate_daily_frame(
    df,
    label,
    min_rows,
    min_dates,
    today,
    max_future_days,
    check_duplicates=True,
):
    """校验单个日线帧：行数 / 日期覆盖 / 键唯 / 未来日期。"""
    import pandas as pd

    df = _ensure_key_index(df, label)
    _validate_key_columns(df, label)
    rows = int(len(df))
    if min_rows is not None and rows < int(min_rows):
        raise DataValidationError(
            "%s: 行数 %d 低于阈值 %d，疑似截断或空文件" % (label, rows, int(min_rows)))
    dates = _normalise_trade_dates(df.index.get_level_values("trade_date"), label)
    date_count = int(dates.nunique())
    if min_dates is not None and date_count < int(min_dates):
        raise DataValidationError(
            "%s: 交易日覆盖 %d 天低于阈值 %d" % (label, date_count, int(min_dates)))
    if check_duplicates:
        dup = int(df.index.duplicated(keep=False).sum())
        if dup:
            sample = df.index[df.index.duplicated(keep=False)][:3].tolist()
            raise DataValidationError(
                "%s: 存在 %d 行重复 (trade_date, ts_code) 键（样例 %r）"
                % (label, dup, sample))
    limit = _resolve_today(today) + pd.Timedelta(days=int(max_future_days))
    future = dates[dates > limit]
    if len(future):
        raise DataValidationError(
            "%s: trade_date 含 %d 行未来日期（> %s，样例 %r）"
            % (label, len(future), limit.date(), sorted(future.unique())[:3]))
    return {
        "rows": rows,
        "dates": date_count,
        "min_date": dates.min(),
        "max_date": dates.max(),
    }


def read_main_daily(
    columns=None,
    main_path=None,
    update_dir=None,
    min_main_rows=None,
    min_main_dates=None,
    min_increment_rows=None,
    min_increment_dates=None,
    today=None,
    max_future_days=0,
):
    """读取研发/回测用日线行情：主仓 + Updatedata 增量合并，增量优先。

    参数 columns：需要读取的列名列表（不含 trade_date/ts_code 也自动保留二者）；
    不传（或传空列表）时只保留键列，沿用原实现行为，需要行情列请显式传入。
    返回 MultiIndex (trade_date, ts_code) 的 DataFrame，与主仓原始格式一致，
    供 build_features / build_panel 等直接消费。

    合并规则：主仓 + 各周增量按 (trade_date, ts_code) 去重，增量优先
    （同一天同一只股票以增量目录中的值为准，增量用于补充主仓缺失的新日期）。

    校验（默认开启）：主仓 / 增量读取失败、缺键列或请求列、空值键、重复键、
    行数低于阈值、有效交易日不足、未来日期，一律抛 DataValidationError。
    增量不要求晚于主仓最大日期（历史周增量可以重叠且更旧）。
    测试可传 main_path / update_dir / today 及阈值；生产调用保持零参数。
    """
    import pandas as pd

    if not validation_enabled():
        print("[DATA-VALIDATION][BYPASS] %s=0，跳过日线完整性校验" % DATA_VALIDATION_ENV)

    need = list(KEY_COLUMNS)
    if columns:
        need += [c for c in columns if c not in need]

    main_path = MAIN_DAILY if main_path is None else main_path
    try:
        df = pd.read_parquet(main_path, columns=need)
    except Exception as e:
        raise DataValidationError(
            "主仓日线读取失败或缺少请求列 %s: %s" % (need, e)) from e
    df = _ensure_key_index(df, main_path)
    if validation_enabled():
        _validate_daily_frame(
            df,
            "主仓 %s" % main_path,
            MIN_MAIN_ROWS if min_main_rows is None else min_main_rows,
            MIN_MAIN_DATES if min_main_dates is None else min_main_dates,
            today,
            max_future_days,
        )

    weeks = list_update_weeks(update_dir)
    if not weeks:
        return df

    parts = [df]
    for week_dir in weeks:
        fp = os.path.join(week_dir, "stock_daily.parquet")
        try:
            inc = pd.read_parquet(fp, columns=need)
            inc = _ensure_key_index(inc, fp)
        except Exception as e:
            if not validation_enabled():
                print("[DATA-VALIDATION][BYPASS] 增量读取/结构失败仍跳过 %s: %s" % (fp, e))
                continue
            raise DataValidationError(
                "增量日线读取失败或缺少请求列 %s: %s" % (need, e)) from e
        if validation_enabled():
            _validate_daily_frame(
                inc,
                "增量 %s" % fp,
                MIN_INCREMENT_ROWS if min_increment_rows is None else min_increment_rows,
                MIN_INCREMENT_DATES if min_increment_dates is None else min_increment_dates,
                today,
                max_future_days,
            )
        parts.append(inc)

    combined = pd.concat(parts)
    dedupe = int(combined.index.duplicated(keep="last").sum())
    if dedupe:
        combined = combined[~combined.index.duplicated(keep="last")]
        print("[data_config] 主仓 + %d 个增量合并，去重丢弃 %d 行（增量优先）"
              % (len(weeks), dedupe))
    combined = combined.sort_index()
    return combined


def model_file(suffix=""):
    """返回模型文件路径，如 model_file() / model_file('_v2') / model_file('_v3')。"""
    return os.path.join(MODEL_DIR, f"lgb_model{suffix}.txt")
