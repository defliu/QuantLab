# coding: utf-8
"""Read-only 7-leg NAV correlation and capital-efficiency analysis.

Usage:
    D:/Python311/python.exe scripts/analyze_legs_correlation.py
    D:/Python311/python.exe scripts/analyze_legs_correlation.py --json

The script only reads NAV/ledger/config/log files. It never writes to
D:/QMT_POOL, D:/QuantLab/config, live ledgers, or QMT client directories.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

try:
    import yaml
except ImportError:  # pragma: no cover - only used when PyYAML is absent
    yaml = None


AS_OF = date(2026, 12, 1)
LEGS = [
    ("ATR", "ATR低波"),
    ("H529", "黄氏529"),
    ("G2", "G2桥"),
    ("ENS", "融合桥ENS"),
    ("V13", "P16 V1.3"),
    ("G2I", "沙箱全内置G2I"),
    ("AW", "全天候V1"),
]
LEG_LABEL = dict(LEGS)
CONFIG_KEY_TO_LEG = {
    "atr_lowvol_equalweight": "ATR",
    "huang529_breakout": "H529",
    "g2_bridge": "G2",
    "p16_ensemble_bridge": "ENS",
    "p16_v13": "V13",
    "p16_g2_selfcontained_sbx": "G2I",
    "all_weather": "AW",
}


def parse_date(text):
    value = str(text)[:10]
    if len(value) == 8 and value.isdigit():
        return datetime.strptime(value, "%Y%m%d").date()
    return datetime.strptime(value, "%Y-%m-%d").date()


def fmt_date(value):
    return value.isoformat() if value else "-"


def read_nav(path):
    rows = []
    with Path(path).open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            ds = (row.get("date") or "").strip()
            vs = (row.get("total_asset") or "").strip()
            if not ds or not vs:
                continue
            try:
                value = float(vs)
            except ValueError:
                continue
            rows.append((parse_date(ds), value))
    rows.sort()
    return rows


def nav_returns(nav):
    out = OrderedDict()
    for (d0, v0), (d1, v1) in zip(nav, nav[1:]):
        if v0:
            out[d1] = v1 / v0 - 1.0
    return out


def pearson(x, y):
    n = len(x)
    if n < 3:
        return None
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if float(np.std(x, ddof=1)) == 0.0 or float(np.std(y, ddof=1)) == 0.0:
        return None
    return float(np.corrcoef(x, y)[0, 1])


def pair_stats(ra, rb, start=None):
    common = sorted(set(ra) & set(rb))
    if start is not None:
        common = [d for d in common if d >= start]
    x = [ra[d] for d in common]
    y = [rb[d] for d in common]
    r = pearson(x, y)
    t_stat = None
    if r is not None and len(common) > 2 and abs(r) < 1.0:
        t_stat = r * ((len(common) - 2) / (1.0 - r * r)) ** 0.5
    return {
        "n": len(common),
        "start": common[0] if common else None,
        "end": common[-1] if common else None,
        "r": r,
        "t": t_stat,
    }


def weekday_gaps(start, end, observed):
    gaps = []
    day = start
    while day <= end:
        if day.weekday() < 5 and day not in observed:
            gaps.append(day)
        day += timedelta(days=1)
    return gaps


def multi_day_returns(nav, horizon):
    values = dict(nav)
    dates = [d for d, _ in nav]
    out = OrderedDict()
    for idx in range(horizon, len(dates)):
        d0 = dates[idx - horizon]
        d1 = dates[idx]
        if values[d0]:
            out[d1] = values[d1] / values[d0] - 1.0
    return out


def weekly_returns(nav, require_friday):
    weeks = {}
    for day, value in nav:
        iso = day.isocalendar()
        weeks[(iso[0], iso[1])] = (day, value)
    rows = sorted(weeks.values())
    out = OrderedDict()
    for (_, v0), (d1, v1) in zip(rows, rows[1:]):
        if require_friday and d1.weekday() != 4:
            continue
        if v0:
            out[d1] = v1 / v0 - 1.0
    return out


def hhi(weights):
    total = float(sum(weights))
    normalized = [w / total for w in weights]
    value = float(sum(w * w for w in normalized))
    return value, (1.0 / value if value else None), normalized


def scan_g2i(log_dir):
    files = sorted(Path(log_dir).glob("XtClient_FormulaOutput_*.log"))
    pool_days = {}
    latest_hold = None
    latest_hold_day = None
    first_pool_100k = None
    for path in files:
        text = path.read_bytes().decode("gbk", errors="replace")
        last_ts = None
        for line in text.splitlines():
            match = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
            if match:
                last_ts = match.group(1)
            if "[P16G2I][POOL]" in line and "capital=100000" in line and last_ts:
                day = last_ts[:10]
                clock = last_ts[11:19]
                if parse_date(day).weekday() >= 5:
                    continue
                if day not in pool_days or clock < pool_days[day]:
                    pool_days[day] = clock
                if first_pool_100k is None or last_ts < first_pool_100k:
                    first_pool_100k = last_ts
            if "[P16G2I][HOLD]" in line and "n=" in line:
                latest_hold = line.strip()
                latest_hold_day = last_ts
    full_days = []
    for day, clock in sorted(pool_days.items()):
        parsed = parse_date(day)
        if parsed.weekday() < 5 and clock <= "09:30:00":
            full_days.append(day)
    positions = {}
    if latest_hold:
        for code, vol, cost in re.findall(
            r"(\d{6}\.(?:SZ|SH))=(\d+)@([0-9.]+)", latest_hold
        ):
            positions[code] = {"vol": int(vol), "cost": float(cost)}
    return {
        "files": len(files),
        "first_pool_100k": first_pool_100k,
        "pool_days": pool_days,
        "full_days": full_days,
        "latest_hold": latest_hold,
        "latest_hold_day": latest_hold_day,
        "positions": positions,
    }


def scan_main_positions(log_dir, ymd):
    path = Path(log_dir) / ("XtClient_FormulaOutput_%s.log" % ymd)
    if not path.exists():
        return {}
    text = path.read_bytes().decode("gbk", errors="replace")
    current = None
    last_ts = None
    blocks = {"G2": {}, "V13": {}, "ENS": {}}
    for line in text.splitlines():
        match = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
        if match:
            last_ts = match.group(1)
        if "STRATEGY_P16_G2_EXEC.py" in line:
            current = "G2"
        elif "STRATEGY_P16_V13_EXEC.py" in line:
            current = "V13"
        elif "STRATEGY_P16_ENS_EXEC.py" in line:
            current = "ENS"
        if current is None or "POS " not in line:
            continue
        if last_ts and last_ts[11:19] >= "09:30:00":
            continue
        pos = re.search(
            r"POS\s+(?:INIT\s+)?(\d{6}\.(?:SZ|SH))\s+vol=(\d+)", line
        )
        if pos:
            blocks[current].setdefault(pos.group(1), int(pos.group(2)))
    return {key: value for key, value in blocks.items() if value}


def load_capital_config(repo_root):
    path = Path(repo_root) / "config" / "capital_allocation.yaml"
    if yaml is None or not path.exists():
        return None, path
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh), path


def risk_contribution(series, keys, weights):
    common = sorted(set.intersection(*(set(series[k]) for k in keys)))
    matrix = np.column_stack(
        [[series[key][day] for day in common] for key in keys]
    )
    covariance = np.cov(matrix, rowvar=False)
    weight = np.asarray(weights, dtype=float)
    port_var = float(weight @ covariance @ weight)
    rc = weight * (covariance @ weight) / port_var
    vols = np.sqrt(np.diag(covariance)) * np.sqrt(252.0)
    port_vol = float(np.sqrt(port_var) * np.sqrt(252.0))
    weighted_vol = float(np.dot(weight, vols))
    return {
        "n": len(common),
        "start": common[0] if common else None,
        "end": common[-1] if common else None,
        "rc": dict(zip(keys, [float(v) for v in rc])),
        "vols": dict(zip(keys, [float(v) for v in vols])),
        "port_vol": port_vol,
        "weighted_vol": weighted_vol,
        "diversification": (weighted_vol / port_vol if port_vol else None),
    }


def money_market_reference(path):
    path = Path(path)
    if not path.exists():
        return None
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows = sorted(rows, key=lambda item: item["trade_date"])
    if len(rows) < 2:
        return None
    last = rows[-1]
    last_day = datetime.strptime(last["trade_date"], "%Y%m%d").date()

    def closest(target):
        return min(
            rows,
            key=lambda item: abs(
                (
                    datetime.strptime(item["trade_date"], "%Y%m%d").date()
                    - target
                ).days
            ),
        )

    one_year_base = closest(last_day.replace(year=last_day.year - 1))
    month = last_day.month - 3
    year = last_day.year
    if month <= 0:
        month += 12
        year -= 1
    three_month_base = closest(last_day.replace(year=year, month=month))
    one_year = last["close"] / one_year_base["close"] - 1.0
    three_month = last["close"] / three_month_base["close"] - 1.0
    return {
        "path": str(path),
        "last_date": last_day.isoformat(),
        "last_close": last["close"],
        "one_year_return": one_year,
        "one_year_base": one_year_base["trade_date"],
        "three_month_return": three_month,
        "three_month_annualized": (1.0 + three_month) ** 4 - 1.0,
        "three_month_base": three_month_base["trade_date"],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", default=None)
    parser.add_argument("--pool-root", default=None)
    parser.add_argument("--sandbox-log-dir", default=None)
    parser.add_argument("--main-log-dir", default=None)
    parser.add_argument("--min-n", type=int, default=20)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    repo_root = Path(
        args.repo_root
        or os.environ.get("QUANTLAB_ROOT")
        or "D:/QuantLab"
    )
    if not repo_root.exists():
        repo_root = Path(__file__).resolve().parents[1]
    pool_root = Path(args.pool_root or "D:/QMT_POOL")
    sandbox_log_dir = Path(
        args.sandbox_log_dir or "D:/QMT交易端模拟/userdata/log"
    )
    main_log_dir = Path(
        args.main_log_dir or "D:/国金QMT交易端模拟/userdata/log"
    )

    p23 = sorted((repo_root / "projects").glob("Project_23_*"))
    p16 = sorted((repo_root / "projects").glob("Project_16_*"))
    if not p23 or not p16:
        raise SystemExit("cannot locate Project_23 / Project_16 under %s" % repo_root)
    p23_results = p23[0] / "results"
    g2_nav_path = p23_results / "chain_g2_nav.csv"
    v13_nav_path = p23_results / "chain_v13_nav.csv"
    if not g2_nav_path.exists() or not v13_nav_path.exists():
        raise SystemExit("chain NAV files not found under %s" % p23_results)

    g2_nav = read_nav(g2_nav_path)
    v13_nav = read_nav(v13_nav_path)
    g2_ret = nav_returns(g2_nav)
    v13_ret = nav_returns(v13_nav)
    series = {"G2": g2_ret, "V13": v13_ret}

    full_pair = pair_stats(g2_ret, v13_ret)
    active_pair = pair_stats(g2_ret, v13_ret, start=date(2026, 10, 30))

    old_nav_pair = pair_stats(
        nav_returns(read_nav(p23_results / "g2_nav.csv")),
        nav_returns(read_nav(p23_results / "v13_nav.csv")),
    )
    old_live_pair = pair_stats(
        nav_returns(read_nav(p23_results / "g2_live_nav.csv")),
        nav_returns(read_nav(p23_results / "v13_live_nav.csv")),
    )
    weekly_complete = pair_stats(
        weekly_returns(g2_nav, require_friday=True),
        weekly_returns(v13_nav, require_friday=True),
    )
    weekly_partial = pair_stats(
        weekly_returns(g2_nav, require_friday=False),
        weekly_returns(v13_nav, require_friday=False),
    )
    five_day = pair_stats(
        multi_day_returns(g2_nav, 5),
        multi_day_returns(v13_nav, 5),
    )

    cfg, cfg_path = load_capital_config(repo_root)
    capital_rows = []
    total_capital = 10_000_000.0
    if cfg:
        total_capital = float(cfg.get("account", {}).get("total_capital") or total_capital)
        for item in cfg.get("strategies") or []:
            capital_rows.append(
                {
                    "key": item.get("key"),
                    "leg": CONFIG_KEY_TO_LEG.get(item.get("key"), item.get("key")),
                    "name": item.get("name"),
                    "capital": float(item.get("capital_base") or 0.0),
                    "account_id": item.get("account_id"),
                }
            )
    deployed = float(sum(row["capital"] for row in capital_rows))
    cap_weights = [row["capital"] for row in capital_rows]
    cap_hhi, cap_neff, _ = hhi(cap_weights)
    all_weights = cap_weights + [max(total_capital - deployed, 0.0)]
    all_hhi, all_neff, _ = hhi(all_weights)

    family = {"G2", "ENS", "V13", "G2I"}
    family_capital = float(
        sum(row["capital"] for row in capital_rows if row["leg"] in family)
    )
    bucket_weights = [family_capital] + [
        row["capital"] for row in capital_rows if row["leg"] not in family
    ]
    bucket_hhi, bucket_neff, _ = hhi(bucket_weights)
    money_reference = money_market_reference(
        repo_root / "data" / "schedules" / "de_r3_aw_money_h11025.json"
    )

    g2i = scan_g2i(sandbox_log_dir)
    main_positions = scan_main_positions(main_log_dir, "20261130")

    atr_trade_path = pool_root / "atr_ew_trade_log.csv"
    atr_trade_dates = []
    if atr_trade_path.exists():
        with atr_trade_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.reader(fh):
                if row and re.match(r"\d{4}-\d{2}-\d{2}", row[0]):
                    atr_trade_dates.append(parse_date(row[0]))
    atr_nav_path = pool_root / "atr_ew_nav.json"

    ens_assets = sorted((pool_root / "p16_ensemble_bridge" / "state").glob("asset_*.json"))
    ens_latest_asset = None
    if ens_assets:
        ens_latest_asset = json.loads(
            ens_assets[-1].read_text(encoding="utf-8")
        )
    ens_capital_backup = (
        pool_root
        / "p16_ensemble_bridge"
        / "ens_strategy_capital.json.bak_acct_70180771_20261022_235026"
    )
    ens_capital = None
    if ens_capital_backup.exists():
        ens_capital = json.loads(ens_capital_backup.read_text(encoding="utf-8"))

    huang_cfg = pool_root / "config" / "p13_huang529_config.yaml"
    huang_files = {
        "config": huang_cfg.exists(),
        "holdings": (pool_root / "config" / "p13_huang529_holdings.json").exists(),
        "nav": (pool_root / "config" / "p13_huang529_nav.json").exists(),
        "trade_log": (pool_root / "config" / "p13_huang529_trade_log.csv").exists(),
    }
    aw_cfg = p16[0].parent / "Project_20_全天候底仓" / "config" / "strategy.yaml"
    if not aw_cfg.exists():
        candidates = sorted((repo_root / "projects").glob("Project_20_*"))
        if candidates:
            aw_cfg = candidates[0] / "config" / "strategy.yaml"
    aw_files = {
        "config": aw_cfg.exists(),
        "nav": (pool_root / "all_weather_nav.json").exists(),
        "holdings": (pool_root / "all_weather_holdings.json").exists(),
        "trade_log": (pool_root / "all_weather_trade_log.csv").exists(),
    }

    g2_capital_path = pool_root / "g2_bridge" / "g2_strategy_capital.json"
    g2_capital = (
        json.loads(g2_capital_path.read_text(encoding="utf-8"))
        if g2_capital_path.exists()
        else None
    )
    v13_capital_path = p16[0] / "data" / "strategy_capital.json"
    v13_capital = (
        json.loads(v13_capital_path.read_text(encoding="utf-8"))
        if v13_capital_path.exists()
        else None
    )

    g2_dates = {day for day, _ in g2_nav}
    v13_dates = {day for day, _ in v13_nav}
    g2_gaps = weekday_gaps(g2_nav[0][0], g2_nav[-1][0], g2_dates)
    v13_gaps = weekday_gaps(v13_nav[0][0], v13_nav[-1][0], v13_dates)

    coverage = OrderedDict()
    coverage["G2"] = {
        "source": str(g2_nav_path),
        "caliber": "chain重建（账本+astock行情，起点20261029，仅形状/相关性）",
        "start": g2_nav[0][0],
        "end": g2_nav[-1][0],
        "nav_days": len(g2_nav),
        "ret_days": len(g2_ret),
        "missing": len(g2_gaps),
        "status": "可用于相关矩阵（非生产NAV）",
    }
    coverage["V13"] = {
        "source": str(v13_nav_path),
        "caliber": "chain重建（账本+astock行情，起点20261029，仅形状/相关性）",
        "start": v13_nav[0][0],
        "end": v13_nav[-1][0],
        "nav_days": len(v13_nav),
        "ret_days": len(v13_ret),
        "missing": len(v13_gaps),
        "status": "可用于相关矩阵（非生产NAV）",
    }
    coverage["G2I"] = {
        "source": str(sandbox_log_dir),
        "caliber": "客户端FormulaOutput日志，无落盘NAV",
        "start": parse_date(g2i["full_days"][0]) if g2i["full_days"] else None,
        "end": parse_date(g2i["full_days"][-1]) if g2i["full_days"] else None,
        "nav_days": len(g2i["full_days"]),
        "ret_days": 0,
        "missing": "无序列",
        "status": "仅11/30单日快照，不可入矩阵",
    }
    coverage["ENS"] = {
        "source": str(pool_root / "p16_ensemble_bridge"),
        "caliber": "账户级asset快照，不是策略腿NAV",
        "start": parse_date(ens_assets[0].stem.split("_")[-1]) if ens_assets else None,
        "end": parse_date(ens_assets[-1].stem.split("_")[-1]) if ens_assets else None,
        "nav_days": 0,
        "ret_days": 0,
        "missing": "2026-10-17至2026-11-30无腿级NAV",
        "status": "数据缺口（仅10/22陈旧capital）",
    }
    coverage["ATR"] = {
        "source": str(atr_trade_path),
        "caliber": "成交流水，无NAV",
        "start": min(atr_trade_dates) if atr_trade_dates else None,
        "end": max(atr_trade_dates) if atr_trade_dates else None,
        "nav_days": 0,
        "ret_days": 0,
        "missing": "2026-08-31至2026-11-30无日度NAV",
        "status": "数据缺口（末笔成交2026-08-28）",
    }
    coverage["H529"] = {
        "source": str(huang_cfg),
        "caliber": "仅运行配置，无NAV/持仓/成交",
        "start": None,
        "end": None,
        "nav_days": 0,
        "ret_days": 0,
        "missing": "全区间",
        "status": "数据缺口（运行文件缺失）",
    }
    coverage["AW"] = {
        "source": str(aw_cfg),
        "caliber": "仅策略配置，无NAV/持仓/成交",
        "start": None,
        "end": None,
        "nav_days": 0,
        "ret_days": 0,
        "missing": "全区间",
        "status": "数据缺口（运行文件缺失）",
    }

    matrix = OrderedDict()
    for row_key, _ in LEGS:
        matrix[row_key] = OrderedDict()
        for col_key, _ in LEGS:
            if row_key == col_key:
                matrix[row_key][col_key] = 1.0 if row_key in series else None
            elif row_key in series and col_key in series:
                stats = pair_stats(series[row_key], series[col_key])
                matrix[row_key][col_key] = (
                    stats["r"] if stats["n"] >= args.min_n else None
                )
            else:
                matrix[row_key][col_key] = None

    measured_pair_rc = risk_contribution(
        series, ["G2", "V13"], [0.5, 0.5]
    )
    active_series = {
        "G2": OrderedDict(
            (day, value)
            for day, value in g2_ret.items()
            if day >= date(2026, 10, 30)
        ),
        "V13": OrderedDict(
            (day, value)
            for day, value in v13_ret.items()
            if day >= date(2026, 10, 30)
        ),
    }
    active_pair_rc = risk_contribution(
        active_series, ["G2", "V13"], [0.5, 0.5]
    )

    payload = {
        "as_of": AS_OF.isoformat(),
        "repo_root": str(repo_root),
        "pool_root": str(pool_root),
        "coverage": {
            key: {
                **value,
                "start": fmt_date(value["start"]),
                "end": fmt_date(value["end"]),
            }
            for key, value in coverage.items()
        },
        "pairs": {
            "G2_V13_full": full_pair,
            "G2_V13_active": active_pair,
            "old_nav": old_nav_pair,
            "old_live": old_live_pair,
            "weekly_complete": weekly_complete,
            "weekly_partial": weekly_partial,
            "five_day_overlap": five_day,
        },
        "matrix": {
            row: {col: matrix[row][col] for col in matrix[row]}
            for row in matrix
        },
        "hhi": {
            "capital_only": cap_hhi,
            "capital_effective_n": cap_neff,
            "including_cash": all_hhi,
            "all_effective_n": all_neff,
            "deployed": deployed,
            "total_capital": total_capital,
            "deployed_ratio": deployed / total_capital if total_capital else None,
            "family_capital": family_capital,
            "family_share_deployed": family_capital / deployed if deployed else None,
            "family_share_total": family_capital / total_capital if total_capital else None,
            "family_bucket_hhi": bucket_hhi,
            "family_bucket_effective_n": bucket_neff,
        },
        "money_market_reference": money_reference,
        "risk_contribution_full": measured_pair_rc,
        "risk_contribution_active": active_pair_rc,
        "capital_rows": capital_rows,
        "g2i": g2i,
        "main_positions": main_positions,
        "external": {
            "atr_nav_exists": atr_nav_path.exists(),
            "atr_first_trade": fmt_date(min(atr_trade_dates)) if atr_trade_dates else None,
            "atr_last_trade": fmt_date(max(atr_trade_dates)) if atr_trade_dates else None,
            "ens_asset_files": len(ens_assets),
            "ens_latest_asset": ens_latest_asset,
            "ens_capital": ens_capital,
            "huang_files": huang_files,
            "aw_files": aw_files,
            "g2_capital": g2_capital,
            "v13_capital": v13_capital,
            "capital_config": str(cfg_path),
        },
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return

    print("=" * 78)
    print("7-leg NAV correlation / capital efficiency (read-only)")
    print("=" * 78)
    print("repo_root=%s" % repo_root)
    print("as_of=%s" % AS_OF.isoformat())
    print()
    print("## Coverage")
    print(
        "| Leg | Source | Start | End | NAV days | Return n | Missing | Status |"
    )
    print("|---|---|---|---|---:|---:|---|---|")
    for key, _ in LEGS:
        row = coverage[key]
        print(
            "| %s | %s | %s | %s | %s | %s | %s | %s |"
            % (
                LEG_LABEL[key],
                row["source"],
                fmt_date(row["start"]),
                fmt_date(row["end"]),
                row["nav_days"],
                row["ret_days"],
                row["missing"],
                row["status"],
            )
        )
    print()
    print("## Matrix (daily returns, common dates, min_n=%d)" % args.min_n)
    print("| | %s |" % " | ".join(key for key, _ in LEGS))
    print("|---|%s" % ("---|" * len(LEGS)))
    for row_key, _ in LEGS:
        cells = []
        for col_key, _ in LEGS:
            value = matrix[row_key][col_key]
            if value is None:
                cells.append("n/a")
            elif row_key == col_key:
                cells.append("%.3f" % value)
            elif value > 0.7:
                cells.append("**%.3f**" % value)
            else:
                cells.append("%.3f" % value)
        print("| %s | %s |" % (row_key, " | ".join(cells)))
    print()
    print("## Measured pairs")
    for label, stats in [
        ("G2-V13 full", full_pair),
        ("G2-V13 active (>=2026-10-30)", active_pair),
        ("G2-V13 old nav (robustness)", old_nav_pair),
        ("G2-V13 old live (robustness)", old_live_pair),
        ("G2-V13 weekly complete", weekly_complete),
        ("G2-V13 weekly incl partial", weekly_partial),
        ("G2-V13 5-day overlap", five_day),
    ]:
        print(
            "%-32s n=%-3d %s..%s r=%s t=%s"
            % (
                label,
                stats["n"],
                fmt_date(stats["start"]),
                fmt_date(stats["end"]),
                ("%.4f" % stats["r"]) if stats["r"] is not None else "n/a",
                ("%.2f" % stats["t"]) if stats["t"] is not None else "n/a",
            )
        )
    print()
    print("## HHI / capital")
    print("deployed=%.0f total=%.0f ratio=%.2f%%" % (deployed, total_capital, 100 * deployed / total_capital))
    print("capital-only HHI=%.6f effective_N=%.2f" % (cap_hhi, cap_neff))
    print("including-cash HHI=%.6f effective_N=%.2f" % (all_hhi, all_neff))
    print("family-bucket HHI=%.6f effective_N=%.2f" % (bucket_hhi, bucket_neff))
    print(
        "P16 family capital=%.0f share_deployed=%.1f%% share_total=%.1f%%"
        % (family_capital, 100 * family_capital / deployed, 100 * family_capital / total_capital)
    )
    if money_reference:
        print(
            "H11025 last=%s 1y=%.3f%% 3m_ann=%.3f%%"
            % (
                money_reference["last_date"],
                100 * money_reference["one_year_return"],
                100 * money_reference["three_month_annualized"],
            )
        )
    print()
    print("## Measured risk contribution (G2/V13, equal 50/50)")
    for label, stats in [
        ("full", measured_pair_rc),
        ("active", active_pair_rc),
    ]:
        print(
            "%s n=%d %s..%s RC_G2=%.2f%% RC_V13=%.2f%% vol_G2=%.2f%% vol_V13=%.2f%% port=%.2f%% DR=%.3f"
            % (
                label,
                stats["n"],
                fmt_date(stats["start"]),
                fmt_date(stats["end"]),
                100 * stats["rc"]["G2"],
                100 * stats["rc"]["V13"],
                100 * stats["vols"]["G2"],
                100 * stats["vols"]["V13"],
                100 * stats["port_vol"],
                stats["diversification"],
            )
        )
    print()
    print("## P16 family / live evidence")
    print("g2i_first_pool_100k=%s" % g2i["first_pool_100k"])
    print("g2i_pool_days=%s" % g2i["pool_days"])
    print("g2i_clean_full_days=%s" % g2i["full_days"])
    print("g2i_latest_hold=%s" % g2i["latest_hold"])
    print("main_positions_20261130=%s" % json.dumps(main_positions, ensure_ascii=False))
    if main_positions.get("G2") and main_positions.get("V13"):
        print(
            "G2_V13_positions_identical=%s"
            % (main_positions["G2"] == main_positions["V13"])
        )
    print()
    print("## External files")
    print("atr_last_trade=%s atr_nav_exists=%s" % (fmt_date(max(atr_trade_dates)) if atr_trade_dates else "-", atr_nav_path.exists()))
    print("ens_asset_files=%d ens_latest=%s" % (len(ens_assets), json.dumps(ens_latest_asset, ensure_ascii=False)))
    print("ens_capital=%s" % json.dumps(ens_capital, ensure_ascii=False))
    print("huang_files=%s" % huang_files)
    print("aw_files=%s" % aw_files)
    print("g2_capital=%s" % json.dumps(g2_capital, ensure_ascii=False))
    print("v13_capital=%s" % json.dumps(v13_capital, ensure_ascii=False))


if __name__ == "__main__":
    main()
