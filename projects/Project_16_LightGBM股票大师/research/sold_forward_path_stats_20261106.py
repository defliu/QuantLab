# -*- coding: utf-8 -*-
"""卖出后路径统计（只读）：回答「卖飞是不是系统性现象」（2026-11-06）。

口径来源：track_sold_forward.py（T-20260916-003）——
  * T+N = 卖出日之后的第 N 个交易日（严格 > 卖出日）；
  * 收益率基准 = exit（真实卖出价；price<=0 时回退为卖出日开盘价）；
  * 价格 = D:/astock 原始 open/close（不复权，脚本内做 adj_factor 除权检查）；
  * 去重键 = (time, code, vol, acct)。

边界：
  * 只读 data/real/sold_forward_live.csv 与 D:/astock 日线，只写 results/ 下派生文件；
  * 不改账本/资金池/计划/QMT python 目录/D:/QMT_POOL 状态目录/hub /report；
  * 不部署、不重启、不下单、不 push；不碰 D:/国金证券QMT交易端 与凭据；
  * 不评估复入策略有效性，只回答「卖出后价格往哪走」。

统计工具（scipy 不可用）：
  * 均值 / 中位 / 胜率；
  * t 统计量（描述性，n<30 不据此判定显著）；
  * bootstrap 95%CI（percentile，10000 次，固定种子 20261106）；
  * 胜率对 50% 的精确二项检验（双侧）。
"""
from __future__ import annotations

import json
import math
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("D:/QuantLab")
PROJ = ROOT / "projects" / "Project_16_LightGBM股票大师"
CSV = PROJ / "data" / "real" / "sold_forward_live.csv"
MAIN = Path("D:/astock/daily/stock_daily.parquet")
OUT_MD = PROJ / "results" / "P16卖出后路径统计_20261106.md"
OUT_JSON = PROJ / "results" / "P16卖出后路径统计_20261106.json"

LEGACY_WINDOW = ("2026-08-20", "2026-08-24")   # 初始清算 + 同批交易重复记录区间
LEGACY_STOP_CODES = ("600000.SH", "600528.SH", "600582.SH", "601311.SH", "601390.SH", "601800.SH")
SLIP = 0.003          # 复入代理：买入让价 0.3%
HORIZONS = (1, 3, 5)
OUTLIER = 0.05


def binom_two_sided(k, n, p=0.5):
    if n == 0:
        return 1.0
    probs = [math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(n + 1)]
    obs = probs[k]
    return float(sum(pr for pr in probs if pr <= obs + 1e-12))


def stats(values):
    a = np.array([v for v in values if v is not None and not (isinstance(v, float) and math.isnan(v))], float)
    n = len(a)
    if n == 0:
        return {"n": 0}
    mean = float(a.mean())
    med = float(np.median(a))
    sd = float(a.std(ddof=1)) if n > 1 else 0.0
    t = float(mean / (sd / math.sqrt(n))) if n > 1 and sd > 0 else 0.0
    rng = np.random.default_rng(20261106)
    boots = rng.choice(a, size=(10000, n), replace=True).mean(axis=1)
    lo, hi = np.percentile(boots, [2.5, 97.5])
    wins = int((a > 0).sum())
    return {
        "n": n,
        "mean_pct": round(mean * 100, 3),
        "median_pct": round(med * 100, 3),
        "sd_pct": round(sd * 100, 3),
        "win_rate_pct": round(wins / n * 100, 2),
        "wins": wins,
        "t_stat": round(t, 3),
        "boot_ci95_pct": [round(float(lo) * 100, 3), round(float(hi) * 100, 3)],
        "binom_p_vs_50": round(binom_two_sided(wins, n), 4),
        "min_pct": round(float(a.min()) * 100, 3),
        "max_pct": round(float(a.max()) * 100, 3),
    }


def num(x):
    s = str(x or "").strip()
    if not s or s.lower() == "nan":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load():
    df = pd.read_csv(CSV, encoding="utf-8-sig", dtype=str)
    for c in ("time", "code", "vol", "acct", "src", "reason"):
        df[c] = df[c].fillna("").astype(str)
    df["date"] = df["time"].str[:10]
    df["vol_n"] = pd.to_numeric(df["vol"], errors="coerce").fillna(0).astype(int)
    for c in ["price", "exit"] + ["T%d_%s" % (n, k) for n in HORIZONS for k in ("open", "close", "open_ret", "close_ret")]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def aggregate_events(df):
    """(code, date) 聚合成事件：同票同日多笔成交 = 一次卖出事件。

    exit 用股数加权；路径价格同日同票完全相同，取首个非空。
    stop_* 只统计 reason=SELL_STOP 的成交——同日可能有 RECON_BACKFILL 等其他行，
    不能混入止损事件的股数与加权价（300684.SZ 08-25 即此情形：STOP 5×500 股，
    同日另有 RECON_BACKFILL 7600 股）。
    """
    out = []
    for (code, date), g in df.groupby(["code", "date"], sort=True):
        w = g["vol_n"].clip(lower=1)
        exits = g["exit"].dropna()
        ex = float((g["exit"].fillna(0) * w).sum() / w.sum()) if len(exits) else None
        sg = g[g["reason"] == "SELL_STOP"]
        sw = sg["vol_n"].clip(lower=1)
        sex = (float((sg["exit"].fillna(0) * sw).sum() / sw.sum())
               if len(sg) and len(sg["exit"].dropna()) else None)
        rec = {
            "code": code,
            "date": date,
            "n_fills": int(len(g)),
            "vol": int(g["vol_n"].sum()),
            "exit": round(ex, 4) if ex else None,
            "n_stop_fills": int(len(sg)),
            "stop_vol": int(sg["vol_n"].sum()),
            "stop_exit": round(sex, 4) if sex else None,
            "stop_amount": round(float((sg["exit"].fillna(0) * sg["vol_n"]).sum()), 2),
            "other_reasons_same_day": "/".join(sorted(set([r for r in g["reason"] if r and r != "SELL_STOP"]))) or "",
            "acct": "/".join(sorted(set(g["acct"]))),
            "src": "/".join(sorted(set(g["src"]))),
            "reasons": "/".join(sorted(set([r for r in g["reason"] if r]))) or "(blank)",
            "amount": round(float((g["exit"].fillna(0) * g["vol_n"]).sum()), 2),
        }
        for n in HORIZONS:
            for k in ("open", "close"):
                col = "T%d_%s" % (n, k)
                vals = g[col].dropna()
                rec[col] = float(vals.iloc[0]) if len(vals) else None
            col = "T%d_close_ret" % n
            vals = g[col].dropna()
            rec[col] = float(vals.iloc[0]) if len(vals) else None
        out.append(rec)
    return pd.DataFrame(out)


def adj_check(events):
    d = pd.read_parquet(MAIN, columns=["open", "close", "adj_factor"]).reset_index()
    d["trade_date"] = d["trade_date"].astype(str).str[:10]
    d["ts_code"] = d["ts_code"].astype(str)
    flags = {}
    for _, r in events.iterrows():
        g = d[(d["ts_code"] == r["code"]) & (d["trade_date"] >= r["date"])].sort_values("trade_date").head(7)
        if len(g) < 2:
            continue
        a = np.round(g["adj_factor"].values.astype(float), 8)
        if len(set(a)) > 1:
            flags[(r["code"], r["date"])] = [float(x) for x in a]
    return flags


def main():
    df = load()
    events = aggregate_events(df)
    events["is_legacy_window"] = events["date"].between(*LEGACY_WINDOW)
    events["is_legacy_stop"] = events["reasons"].str.contains("SELL_STOP") & (
        events["code"].isin(LEGACY_STOP_CODES) & events["date"].between("2026-08-20", "2026-08-24")
    )

    stop = events[events["reasons"].str.contains("SELL_STOP", na=False)].copy()
    stop_all = stop.copy()
    stop_steady = stop[~stop["is_legacy_window"] & ~stop["is_legacy_stop"]].copy()

    def metrics(frame, horizons=HORIZONS):
        out = {}
        for n in horizons:
            col = "T%d_close_ret" % n
            out["T+%d_close" % n] = stats(frame[col].tolist())
        return out

    def reentry_proxy(frame):
        out = {}
        for n in (3, 5):
            gross, net = [], []
            for _, r in frame.iterrows():
                o = r.get("T1_open")
                c = r.get("T%d_close" % n)
                if o and c and o > 0:
                    gross.append(c / o - 1.0)
                    net.append((c * (1 - SLIP)) / (o * (1 + SLIP)) - 1.0)
            out["hold_to_T+%d" % n] = {"gross": stats(gross), "net_of_slip": stats(net)}
        return out

    cohorts = {
        "ALL_EVENTS": events,
        "NON_STOP": events[~events["reasons"].str.contains("SELL_STOP", na=False)],
        "NON_STOP_STEADY": events[(~events["reasons"].str.contains("SELL_STOP", na=False))
                                  & (~events["is_legacy_window"])],
        "STOP_ALL": stop_all,
        "STOP_STEADY": stop_steady,
    }

    result = {
        "schema": "p16.sold_forward.path_stats.v1",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_csv": str(CSV).replace("\\", "/"),
        "row_count": int(len(df)),
        "event_count": int(len(events)),
        "data_quality": {
            "legacy_window": list(LEGACY_WINDOW),
            "legacy_window_rows": int(len(df[df["date"].between(*LEGACY_WINDOW)])),
            "legacy_window_events": int(len(events[events["is_legacy_window"]])),
            "dup_codes_repeated_3_dates": ["600528.SH", "600582.SH", "601311.SH", "601390.SH", "601800.SH"],
            "price_zero_rows": int((df["price"].fillna(0) <= 0).sum()),
            "price_zero_note": "price<=0 时 exit 回退为卖出日开盘价，收益率存在口径误差",
            "blank_reason_rows": int((df["reason"] == "").sum()),
            "blank_reason_note": "2026-08 旧约定前无归因，禁止猜测",
            "300223_in_csv": bool((df["code"] == "300223.SZ").any()),
            "300223_note": "11-04 止损是人工 stop_backfill 记入 g2_trade_log.csv，未进 state/fills_*.json，故不在本表",
        },
        "cohorts": {},
        "stop_steady_events": [],
        "adj_factor_flags": {},
        "boundaries": {
            "read_only": True,
            "production_writes": False,
            "real_client_touched": False,
            "deploy_restart_order_push": False,
        },
    }

    for name, frame in cohorts.items():
        result["cohorts"][name] = {
            "n_events": int(len(frame)),
            "horizons": metrics(frame),
            "reentry_proxy": reentry_proxy(frame) if "STOP" in name else {},
        }

    flags = adj_check(events)
    result["adj_factor_flags"] = {"%s|%s" % k: v for k, v in flags.items()}

    for _, r in stop_steady.sort_values(["date", "code"]).iterrows():
        result["stop_steady_events"].append({
            "date": r["date"], "code": r["code"],
            "n_fills": r["n_stop_fills"], "vol": r["stop_vol"],
            "exit": r["stop_exit"], "acct": r["acct"], "src": r["src"], "amount": r["stop_amount"],
            "other_reasons_same_day": r["other_reasons_same_day"],
            "T1_close_ret": None if pd.isna(r["T1_close_ret"]) else round(r["T1_close_ret"] * 100, 2),
            "T3_close_ret": None if pd.isna(r["T3_close_ret"]) else round(r["T3_close_ret"] * 100, 2),
            "T5_close_ret": None if pd.isna(r["T5_close_ret"]) else round(r["T5_close_ret"] * 100, 2),
            "adj_flag": ("%s|%s" % (r["code"], r["date"])) in result["adj_factor_flags"],
        })

    OUT_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # ---------------- Markdown ----------------
    L = []
    A = L.append
    A("# P16 卖出后路径统计（2026-11-06，只读）")
    A("")
    A("> 目的：回答「卖飞是不是系统性现象」。只读派生，不评估复入策略有效性，不改任何实盘参数。")
    A("> 口径：T+N = 卖出日之后的第 N 个交易日；收益率相对真实卖出价 `exit`；价格用 D:/astock 原始价（不复权，已做除权检查）。")
    A("")
    A("- 生成时刻：`%s`" % result["generated_at"])
    A("- 数据源：`data/real/sold_forward_live.csv`（%d 行 / %d 个 code-date 事件）" % (len(df), len(events)))
    A("- 生成脚本：`research/sold_forward_path_stats_20261106.py`")
    A("")
    A("## 一、先看数据质量（三条硬缺陷，直接决定样本口径）")
    A("")
    A("| 缺陷 | 事实 | 处置 |")
    A("|---|---|---|")
    A("| 初始清算期 | `2026-08-20~08-24` 共 %d 行，其中 08-20 单日 52 行同一时间戳批量卖出 | 整段排除出主口径 |" % result["data_quality"]["legacy_window_rows"])
    A("| 同批交易重复记录 | 600528/600582/601311/601390/601800 这 5 只票在 08-20、08-21、08-24 **各记一次**（同代码同股数）；08-21 `07:58` 的「成交」在 A 股不可能发生 | 判为重复记录，不按独立事件计 |")
    A("| 卖出价缺失 | %d 行 `price<=0`，`exit` 回退为卖出日开盘价 | 保留但标注口径误差 |" % result["data_quality"]["price_zero_rows"])
    A("")
    A("**最痛的那笔不在样本里**：11-04 `300223.SZ` 止损是人工 `stop_backfill` 写进 `D:/QMT_POOL/g2_bridge/g2_trade_log.csv`，没有进 `state/fills_*.json`，所以 `sold_forward_live.csv` 里查不到它（`300223_in_csv=%s`）。" % result["data_quality"]["300223_in_csv"])
    A("")
    A("## 二、止损事件样本（剔除初始清算期后，%d 个事件）" % len(stop_steady))
    A("")
    A("> 同一票同日多笔成交按一个事件聚合（例：`300684.SZ` 08-25 的 5 笔 × 500 股 = 1 次止损）。")
    A("")
    A("| 卖出日 | 代码 | 成交笔数 | 股数 | 卖出价 | 账号 | 额(元) | T+1 | T+3 | T+5 | 除权 |")
    A("|---|---|---|---|---|---|---|---|---|---|---|")
    for e in result["stop_steady_events"]:
        def pct(v):
            return "—" if v is None else "%+.2f%%" % v
        A("| %s | %s | %d | %d | %.3f | %s | %.0f | %s | %s | %s | %s |" % (
            e["date"], e["code"], e["n_fills"], e["vol"], e["exit"] or 0, e["acct"], e["amount"] or 0,
            pct(e["T1_close_ret"]), pct(e["T3_close_ret"]), pct(e["T5_close_ret"]),
            "⚠" if e["adj_flag"] else ""))
    same_day = [e for e in result["stop_steady_events"] if e.get("other_reasons_same_day")]
    if same_day:
        A("")
        A("> 同日另有非止损成交（不计入本行股数）：%s。" % "；".join(
            "%s %s 另有 %s" % (e["date"], e["code"], e["other_reasons_same_day"]) for e in same_day))
    A("")

    def block(name, label):
        A("### %s（n=%d）" % (label, result["cohorts"][name]["n_events"]))
        A("")
        A("| 窗口 | 均值 | 中位 | 胜率 | 95%CI(bootstrap) | t | 二项p | 最小 | 最大 |")
        A("|---|---|---|---|---|---|---|---|---|")
        for h, s in result["cohorts"][name]["horizons"].items():
            if s.get("n", 0) == 0:
                A("| %s | — | — | — | — | — | — | — | — |" % h)
                continue
            A("| %s | %+.2f%% | %+.2f%% | %.0f%% (%d/%d) | [%+.2f%%, %+.2f%%] | %.2f | %.3f | %+.2f%% | %+.2f%% |" % (
                h, s["mean_pct"], s["median_pct"], s["win_rate_pct"], s["wins"], s["n"],
                s["boot_ci95_pct"][0], s["boot_ci95_pct"][1], s["t_stat"], s["binom_p_vs_50"],
                s["min_pct"], s["max_pct"]))
        A("")

    A("## 三、分窗口统计")
    A("")
    block("STOP_STEADY", "止损事件（主口径）")
    block("STOP_ALL", "止损事件（含初始清算期，仅供参考）")
    block("NON_STOP_STEADY", "非止损卖出（主口径对照组：到期/换仓/止盈等，已剔除初始清算期）")
    block("NON_STOP", "非止损卖出（含初始清算期，仅供参考）")

    A("### 复入代理收益（止损事件，T+1 开盘买入）")
    A("")
    A("> `gross` = T+N 收盘 / T+1 开盘 − 1；`net_of_slip` 再按买入让价 0.3%、卖出让价 0.3% 折算。**未扣佣金/印花税**，且是短窗代理，不等于 R1 规则（原持有到期）。")
    A("")
    A("| 持有到 | 毛均值 | 毛胜率 | 净均值 | 净胜率 |")
    A("|---|---|---|---|---|")
    for k, v in result["cohorts"]["STOP_STEADY"]["reentry_proxy"].items():
        g, nn = v["gross"], v["net_of_slip"]
        A("| %s | %+.2f%% | %.0f%% (%d/%d) | %+.2f%% | %.0f%% (%d/%d) |" % (
            k, g["mean_pct"], g["win_rate_pct"], g["wins"], g["n"], nn["mean_pct"], nn["win_rate_pct"], nn["wins"], nn["n"]))
    A("")

    s5 = result["cohorts"]["STOP_STEADY"]["horizons"]["T+5_close"]
    s1 = result["cohorts"]["STOP_STEADY"]["horizons"]["T+1_close"]
    s3 = result["cohorts"]["STOP_STEADY"]["horizons"]["T+3_close"]
    ns = result["cohorts"]["NON_STOP_STEADY"]["horizons"]
    rp = result["cohorts"]["STOP_STEADY"]["reentry_proxy"]
    A("## 四、结论（只回答「卖飞是否系统性」）")
    A("")
    A("1. **T+1 确实常反弹，但统计上和噪声分不开**：均值 %+.2f%%，胜率 %.0f%%（%d/%d），二项检验 p=%.3f，bootstrap 95%%CI 跨 0。单笔「卖完就涨」很常见，但不能因此说止损卖早了。" % (
        s1["mean_pct"], s1["win_rate_pct"], s1["wins"], s1["n"], s1["binom_p_vs_50"]))
    A("2. **T+3/T+5 转为下跌，但不能全归因于止损**：止损组 T+3 %+.2f%%、T+5 %+.2f%%（胜率 %.0f%%，p=%.3f）；**同期干净对照组（非止损卖出，n=%d）也是 %+.2f%% / %+.2f%%、T+5 胜率仅 %.0f%%** ——说明这段窗口卖出后整体偏弱，存在市场/时段效应，两组差异不足以证明「止损信号挑出了更差的票」。" % (
        s3["mean_pct"], s5["mean_pct"], s5["win_rate_pct"], s5["binom_p_vs_50"],
        result["cohorts"]["NON_STOP_STEADY"]["n_events"],
        ns["T+3_close"]["mean_pct"], ns["T+5_close"]["mean_pct"], ns["T+5_close"]["win_rate_pct"]))
    A("3. **最关键的一条：按 T+1 开盘买回，在这 13 个事件上是亏的**——持有到 T+3 毛收益 %+.2f%%（胜率 %.0f%%，bootstrap 95%%CI [%+.2f%%, %+.2f%%] **不含 0**，二项 p=%.3f）、到 T+5 毛收益 %+.2f%%（胜率 %.0f%%，CI [%+.2f%%, %+.2f%%]），扣双边 0.3%% 让价后更差。**即使「卖飞」的个案存在，机械式 T+1 复入也不是解**。注：未做多重比较校正，且样本落在同一个偏弱窗口内，不能据此推断其他市况。" % (
        rp["hold_to_T+3"]["gross"]["mean_pct"], rp["hold_to_T+3"]["gross"]["win_rate_pct"],
        rp["hold_to_T+3"]["gross"]["boot_ci95_pct"][0], rp["hold_to_T+3"]["gross"]["boot_ci95_pct"][1],
        rp["hold_to_T+3"]["gross"]["binom_p_vs_50"],
        rp["hold_to_T+5"]["gross"]["mean_pct"], rp["hold_to_T+5"]["gross"]["win_rate_pct"],
        rp["hold_to_T+5"]["gross"]["boot_ci95_pct"][0], rp["hold_to_T+5"]["gross"]["boot_ci95_pct"][1]))
    A("4. **本统计能证明与不能证明的**：能证明「止损系统性卖早」这个前提在本样本上不成立；**不能**证明复入永远无效（n=%d、仅 9 个交易日、无 5 年事件档），也**不能**证明当前 -7%% 就是最优。" % len(stop_steady))
    A("5. **因此不建议据此改任何参数**：要谈复入，先造 5 年 STOP 事件档（回测复算，标 `caliber=backtest`）；在只有 13 个事件的情况下调规则，等于对着噪声拟合。")
    A("")
    A("## 五、边界与遗留")
    A("")
    A("- 只读：未写生产账本/资金池/计划/QMT `python/` 目录/`D:/QMT_POOL/` 状态目录/hub `/report`；未部署/重启/下单/push；未碰交易版 `D:/国金证券QMT交易端` 与凭据。")
    A("- 样本外推限制：%d 个事件分布在 %d 个交易日、跨 2 个账号，且不含 11-04 `300223.SZ`；不能当作 5 年 OOS 证据。" % (len(stop_steady), stop_steady["date"].nunique()))
    A("- 价格不复权：已对每笔检查卖出后 5 个交易日内 `adj_factor` 是否变化，命中 %d 笔（见表中「除权」列）。" % len(result["adj_factor_flags"]))
    A("- 若要把这条线继续推进，下一步是造 5 年 STOP 事件档（回测复算，标 `caliber=backtest`），而不是在这 13 个事件上继续调参。")
    A("")
    OUT_MD.write_text("\n".join(L) + "\n", encoding="utf-8")

    print("[OK] rows=%d events=%d stop_steady=%d" % (len(df), len(events), len(stop_steady)))
    print("[OK] T+1 %s" % json.dumps(result["cohorts"]["STOP_STEADY"]["horizons"]["T+1_close"], ensure_ascii=False))
    print("[OK] T+5 %s" % json.dumps(result["cohorts"]["STOP_STEADY"]["horizons"]["T+5_close"], ensure_ascii=False))
    print("[OK] adj_flags=%d" % len(result["adj_factor_flags"]))
    print("[OK] md=%s" % OUT_MD)
    print("[OK] json=%s" % OUT_JSON)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
