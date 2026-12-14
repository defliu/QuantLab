# -*- coding: utf-8 -*-
"""Project_19 可转债双低 - 模拟盘数据刷新。

把离线包 D:/astock/cb 与 Tushare 日增量合并成 paper/data 下的可复算快照：

  cb_daily.parquet    转债日线（含官方 cb_over_rate）
  cb_basic.parquet    转债基础信息（评级/转股价/到期日/上市退市）
  stock_daily.parquet 正股不复权收盘 + is_st（仅覆盖转债正股）
  events.parquet      强赎/到期赎回实施公告（ts_code, notice_date, event_type）
  trade_cal.parquet   SSE 交易日历
  meta.json           本次刷新口径、缺口与来源统计

数据口径：
  - 强赎事件只取“公告实施强赎 / 公告到期赎回”，不含“公告不强赎/提示/已满足”；
  - 本地 cb_call / 强赎表覆盖到 2026-08-21，之后由东财 RPT_BOND_CB_LIST 补；
  - cb_over_rate 直接取 Tushare 官方字段，不用自算溢价率替代。

用法：
  python paper/data_refresh.py --end 20261201
  python paper/data_refresh.py --end 20261201 --start 20260925 --skip-em
  python paper/data_refresh.py --end 20261130 --stock-start 20190101   # 全历史复算
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

import pandas as pd

PAPER_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(PAPER_DIR)
DATA_DIR = os.path.join(PAPER_DIR, "data")

ASTOCK_CB_DIR = r"D:\astock\cb"
ASTOCK_STOCK = r"D:\astock\daily\stock_daily.parquet"
TOKEN_FILE = r"D:\QuantLab\config\data_source_keys.json"

TUSHARE_API = "https://api.tushare.pro"

CALENDAR_START = "20190101"
EM_LIST_API = "https://datacenter-web.eastmoney.com/api/data/v1/get"

CB_DAILY_FIELDS = (
    "ts_code,trade_date,pre_close,open,high,low,close,change,pct_chg,"
    "vol,amount,cb_over_rate,bond_value,cb_value"
)
CB_BASIC_FIELDS = (
    "ts_code,bond_full_name,bond_short_name,cb_type,cb_code,stk_code,"
    "stk_short_name,maturity,par,issue_price,issue_size,remain_size,"
    "value_date,maturity_date,rate_type,coupon_rate,add_rate,pay_per_year,"
    "list_date,delist_date,exchange,conv_start_date,conv_end_date,"
    "conv_stop_date,first_conv_price,conv_price,issue_rating,newest_rating"
)
STOCK_DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,vol,amount"


def calendar_end_for(end: str) -> str:
    """交易日历必须比数据截止日多留至少一个完整年度。

    月末信号在信号日收盘生成、次日开盘执行（`PaperData.next_trading_day`）。
    若日历恰好停在 `end`，年末信号（如 20261231）永远找不到 exec_date，
    引擎只会记一条 `signal_no_next_day` 就静默跳过整个换仓周期
    （2026-12-01 实测：日历写死 20261231 时 `next_trading_day('20261231')` 返回空）。
    """
    year = int(str(end)[:4])
    return "%d1231" % (year + 1)


def check_calendar_covers_next_day(calendar: list[str], end: str) -> None:
    """fail-fast：日历里必须存在晚于数据截止日的交易日。"""
    if end not in calendar:
        raise RuntimeError("%s is not an SSE trading day" % end)
    if not any(day > end for day in calendar):
        raise RuntimeError(
            "交易日历最后一天 %s 不晚于数据日 %s，下一个月末信号将无法生成 exec_date"
            % (max(calendar), end)
        )


def _d8(value) -> str:
    """任意日期表示 -> YYYYMMDD；空值返回空串。"""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    if not text or text.lower() in ("nan", "nat", "none"):
        return ""
    if " " in text:
        text = text.split(" ")[0]
    if "." in text:
        text = text.split(".")[0]
    return text.replace("-", "").replace("/", "")


def load_token() -> str:
    """Token 只从环境变量或本地密钥文件读取，绝不写日志/产物。"""
    for key in ("P19_TUSHARE_TOKEN", "TUSHARE_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    with open(TOKEN_FILE, "r", encoding="utf-8") as handle:
        config = json.load(handle)
    return config["sources"]["tushare"]["token"]


def ts_request(api_name: str, params: dict, fields: str = "", token: str = "") -> pd.DataFrame:
    """Tushare POST 封装；失败抛 RuntimeError（调用方决定是否降级）。"""
    body = {"api_name": api_name, "token": token or load_token(), "params": params}
    if fields:
        body["fields"] = fields
    request = urllib.request.Request(
        TUSHARE_API,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("code") != 0:
                raise RuntimeError("%s: %s" % (api_name, payload.get("message")))
            data = payload["data"]
            return pd.DataFrame(data["items"], columns=data["fields"])
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("%s failed: %s" % (api_name, last_error))


def fetch_trade_cal(start: str = "20190101", end: str = "20261231") -> pd.DataFrame:
    frame = ts_request(
        "trade_cal",
        {"exchange": "SSE", "start_date": start, "end_date": end, "is_open": "1"},
        "cal_date",
    )
    frame["cal_date"] = frame["cal_date"].map(_d8)
    return frame.sort_values("cal_date").reset_index(drop=True)


def fetch_cb_basic() -> pd.DataFrame:
    return ts_request("cb_basic", {}, CB_BASIC_FIELDS)


def fetch_cb_daily_day(trade_date: str) -> pd.DataFrame:
    return ts_request("cb_daily", {"trade_date": trade_date}, CB_DAILY_FIELDS)


def fetch_stock_daily_day(trade_date: str) -> pd.DataFrame:
    return ts_request("daily", {"trade_date": trade_date}, STOCK_DAILY_FIELDS)


def fetch_em_list(page_size: int = 500, max_pages: int = 20) -> pd.DataFrame:
    """东财转债列表全量快照（含强赎/到期赎回公告日）。

    2026-12-14 实测：RPT_BOND_CB_LIST 会忽略 pageIndex，第 1/2/3 页均返回
    相同首 500 行。改用 SECURITY_CODE 升序游标翻页；任一页不推进、
    空页早停或总行数与 count 不一致都直接失败，禁止静默退回旧快照。
    """
    frames = []
    page = 1
    cursor = ""
    first_total = None
    seen_first: set[str] = set()
    while True:
        if page > max_pages:
            raise RuntimeError(
                "eastmoney RPT_BOND_CB_LIST 超过 %d 页仍未结束（分页未推进？）" % max_pages
            )
        query = urllib.parse.urlencode(
            {
                "reportName": "RPT_BOND_CB_LIST",
                "columns": "ALL",
                "pageSize": page_size,
                "pageIndex": "1",
                "sortColumns": "SECURITY_CODE",
                "sortTypes": "1",
                "filter": '(SECURITY_CODE > "%s")' % cursor if cursor else "",
                "source": "WEB",
                "client": "WEB",
            }
        )
        with urllib.request.urlopen(EM_LIST_API + "?" + query, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
        result = payload.get("result") or {}
        rows = result.get("data") or []
        total = int(result.get("count") or 0)
        collected = sum(len(frame.index) for frame in frames)
        if first_total is None:
            first_total = total
        elif total != first_total - collected:
            raise RuntimeError(
                "eastmoney RPT_BOND_CB_LIST 第 %d 页剩余条数不匹配："
                "接口 count=%d，预期 %d"
                % (page, total, first_total - collected)
            )
        if not rows:
            if len(frames) and collected < first_total:
                raise RuntimeError(
                    "eastmoney RPT_BOND_CB_LIST 第 %d 页为空但仍有 %d 条未返回"
                    % (page, first_total - collected)
                )
            break
        security_code = str(rows[0].get("SECURITY_CODE") or "")
        if not security_code:
            raise RuntimeError(
                "eastmoney RPT_BOND_CB_LIST 第 %d 页缺少 SECURITY_CODE" % page
            )
        if cursor and security_code <= cursor:
            raise RuntimeError(
                "eastmoney RPT_BOND_CB_LIST 第 %d 页游标未推进（%s <= %s）"
                % (page, security_code, cursor)
            )
        first_key = str(
            rows[0].get("SECUCODE") or security_code or rows[0]
        )
        if first_key in seen_first:
            raise RuntimeError(
                "eastmoney RPT_BOND_CB_LIST 第 %d 页首行与历史页重复（分页未推进）" % page
            )
        seen_first.add(first_key)
        frames.append(pd.DataFrame(rows))
        if len(rows) < page_size:
            break
        cursor = str(rows[-1].get("SECURITY_CODE") or "")
        if not cursor:
            raise RuntimeError(
                "eastmoney RPT_BOND_CB_LIST 第 %d 页末行缺少 SECURITY_CODE" % page
            )
        page += 1
        time.sleep(0.2)
    if not frames:
        raise RuntimeError("eastmoney RPT_BOND_CB_LIST returned no rows")
    frame = pd.concat(frames, ignore_index=True)
    if len(frame.index) != first_total:
        raise RuntimeError(
            "eastmoney RPT_BOND_CB_LIST 行数不匹配：返回 %d，首页 count=%d"
            % (len(frame.index), first_total)
        )
    return frame


def load_local_cb_daily() -> pd.DataFrame:
    path = os.path.join(ASTOCK_CB_DIR, "cb_daily.parquet")
    frame = pd.read_parquet(path)
    if isinstance(frame.index, pd.MultiIndex) or "trade_date" not in frame.columns:
        frame = frame.reset_index()
    frame["trade_date"] = frame["trade_date"].map(_d8)
    return frame


def load_local_stock(codes: list[str], start: str = "20250101") -> pd.DataFrame:
    frame = pd.read_parquet(
        ASTOCK_STOCK,
        columns=["close", "is_st"],
        filters=[("ts_code", "in", codes)],
    )
    frame = frame.reset_index()
    frame["trade_date"] = frame["trade_date"].map(_d8)
    return frame[frame["trade_date"] >= start].copy()


def build_event_map(
    cb_call: pd.DataFrame,
    strong_redeem: pd.DataFrame,
    em_list: pd.DataFrame,
) -> pd.DataFrame:
    """合并三路强赎事件，返回每券实施公告日。

    只认“实施强赎 / 到期赎回”；东财 EXECUTE_REASON_SH 4=到期赎回、5=提前赎回，
    6=不赎回/其他，必须排除。

    ★ 源优先级（2026-12-01 校准，实验见报告）：**tushare_cb_call 为主**，
    astock 强赎 / 东财只补 cb_call 未覆盖的券。
    原因：定稿回测 `research/cb_double_low.py::load_all` 的 notice_map 只来自
    cb_call。而 `强赎.parquet` 的“公告日期”对 209/762 只券比 cb_call 的实施公告
    早 1~56 天（均值 -12.8 天），若混用会把规避起点整体提前，破坏与定稿的口径
    对齐。故 cb_call 有记录就以 cb_call 为准，其余源只做覆盖补全。
    """
    frames: list[pd.DataFrame] = []

    call = cb_call.copy()
    call["ann_date"] = call["ann_date"].map(_d8)
    mask = call["is_call"].astype(str).map(
        lambda text: ("实施强赎" in text or "到期赎回" in text) and "不强赎" not in text
    )
    call = call[mask & call["ann_date"].ne("")]
    if len(call):
        frames.append(
            pd.DataFrame(
                {
                    "ts_code": call["ts_code"].astype(str),
                    "notice_date": call["ann_date"],
                    "event_type": call["is_call"].astype(str).map(
                        lambda text: "maturity_call" if "到期赎回" in text else "early_call"
                    ),
                    "source": "tushare_cb_call",
                }
            )
        )

    strong = strong_redeem.copy()
    strong["code"] = strong["转债代码"].astype(str)
    strong["notice"] = strong["公告日期"].map(_d8)
    mask = strong["是否赎回"].astype(str).isin(["公告实施强赎", "公告到期赎回"])
    strong = strong[mask & strong["notice"].ne("")]
    if len(strong):
        frames.append(
            pd.DataFrame(
                {
                    "ts_code": strong["code"],
                    "notice_date": strong["notice"],
                    "event_type": strong["是否赎回"].astype(str).map(
                        lambda text: "maturity_call" if "到期赎回" in text else "early_call"
                    ),
                    "source": "astock_strong_redeem",
                }
            )
        )

    if em_list is not None and len(em_list):
        em = em_list.copy()
        if "SECUCODE" in em.columns:
            em["code"] = em["SECUCODE"].astype(str)
        else:
            prefix = em["SECURITY_CODE"].astype(str).str.zfill(6).str[:2]
            suffix = prefix.isin(["11", "13"]).map({True: ".SH", False: ".SZ"})
            em["code"] = em["SECURITY_CODE"].astype(str).str.zfill(6) + suffix
        em["reason"] = pd.to_numeric(em.get("EXECUTE_REASON_SH"), errors="coerce")
        em["notice"] = em.get("NOTICE_DATE_SH", pd.Series(dtype=object)).map(_d8)
        em = em[em["reason"].isin([4, 5]) & em["notice"].ne("")]
        if len(em):
            frames.append(
                pd.DataFrame(
                    {
                        "ts_code": em["code"],
                        "notice_date": em["notice"],
                        "event_type": em["reason"].astype(int).map(
                            {4: "maturity_call", 5: "early_call"}
                        ),
                        "source": "eastmoney_cb_list",
                    }
                )
            )

    if not frames:
        return pd.DataFrame(columns=["ts_code", "notice_date", "event_type", "source"])

    events = pd.concat(frames, ignore_index=True)
    # 每券每源取最早一条，再按源优先级取第一：cb_call > astock > eastmoney。
    events = events.sort_values(["ts_code", "notice_date"]).drop_duplicates(
        ["ts_code", "source"], keep="first"
    )
    priority = {"tushare_cb_call": 0, "astock_strong_redeem": 1, "eastmoney_cb_list": 2}
    events["_pri"] = events["source"].map(priority).fillna(9).astype(int)
    events = events.sort_values(["ts_code", "_pri"]).drop_duplicates(
        ["ts_code"], keep="first"
    )
    events = events.drop(columns=["_pri"]).sort_values("notice_date")
    return events.reset_index(drop=True)


def _latest_em_file() -> str:
    candidates = sorted(
        glob.glob(os.path.join(PROJECT_DIR, "data", "em_cb_list_*.parquet"))
    )
    return candidates[-1] if candidates else ""


def _load_em_cache(path: str = "") -> pd.DataFrame | None:
    if not path:
        path = _latest_em_file()
    if path:
        return pd.read_parquet(path)
    path = os.path.join(PROJECT_DIR, "data", "em_cb_list.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as handle:
        records = json.load(handle)
    return pd.DataFrame(records)


def _missing_trade_dates(
    daily: pd.DataFrame, calendar: list[str], start: str, end: str
) -> list[str]:
    complete = set(
        daily.loc[daily["cb_over_rate"].notna(), "trade_date"].astype(str).tolist()
    )
    return [d for d in calendar if start <= d <= end and d not in complete]


def refresh(
    end: str,
    start: str = "20260925",
    skip_em: bool = False,
    data_dir: str = DATA_DIR,
    stock_start: str = "20250101",
) -> dict:
    os.makedirs(data_dir, exist_ok=True)
    warnings: list[str] = []
    meta: dict = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "requested_start": start,
        "requested_end": end,
        "stock_start": stock_start,
        "warnings": warnings,
    }

    print("[refresh] trade calendar", flush=True)
    cal_end = calendar_end_for(end)
    cal = fetch_trade_cal(CALENDAR_START, cal_end)
    cal.to_parquet(os.path.join(data_dir, "trade_cal.parquet"), index=False)
    calendar = cal["cal_date"].tolist()
    check_calendar_covers_next_day(calendar, end)
    meta["calendar_start"] = CALENDAR_START
    meta["calendar_end"] = cal_end

    print("[refresh] cb_basic", flush=True)
    basic = fetch_cb_basic()
    basic.to_parquet(os.path.join(data_dir, "cb_basic.parquet"), index=False)
    meta["cb_basic_rows"] = int(len(basic))

    print("[refresh] local cb_daily", flush=True)
    daily = load_local_cb_daily()
    # 增量合并：离线包 D:/astock/cb 只到 2026-09-30，若只从离线包起算，
    # 每次刷新都会把 09-25 之后的 41 个交易日重新拉一遍（2026-12-01 实测）。
    # 这里先把上一次落地的 paper 快照并进来，让增量只补真正缺失的日期。
    snapshot_path = os.path.join(data_dir, "cb_daily.parquet")
    if os.path.exists(snapshot_path):
        previous = pd.read_parquet(snapshot_path)
        if isinstance(previous.index, pd.MultiIndex) or "trade_date" not in previous.columns:
            previous = previous.reset_index()
        previous["trade_date"] = previous["trade_date"].map(_d8)
        daily = pd.concat([daily, previous], ignore_index=True)
        daily = daily.drop_duplicates(["ts_code", "trade_date"], keep="last")
        meta["cb_daily_merged_from_snapshot"] = int(len(previous))
    need = _missing_trade_dates(daily, calendar, start, end)
    print("[refresh] cb_daily missing premium dates=%d" % len(need), flush=True)
    frames = []
    failed_dates = []
    for index, trade_date in enumerate(need, 1):
        try:
            part = fetch_cb_daily_day(trade_date)
        except Exception as exc:  # noqa: BLE001
            warnings.append("cb_daily %s failed: %s" % (trade_date, exc))
            failed_dates.append(trade_date)
            continue
        if part.empty:
            warnings.append("cb_daily %s empty (data not published yet?)" % trade_date)
            failed_dates.append(trade_date)
            continue
        frames.append(part)
        if index % 10 == 0 or index == len(need):
            print("[refresh] cb_daily %d/%d" % (index, len(need)), flush=True)
        time.sleep(0.12)

    if frames:
        fresh = pd.concat(frames, ignore_index=True)
        fresh["trade_date"] = fresh["trade_date"].map(_d8)
        daily = pd.concat([daily, fresh], ignore_index=True)
        daily = daily.drop_duplicates(["ts_code", "trade_date"], keep="last")
        daily = daily.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
    daily.to_parquet(os.path.join(data_dir, "cb_daily.parquet"), index=False)
    meta["cb_daily_rows"] = int(len(daily))
    meta["cb_daily_max"] = str(daily["trade_date"].max())
    meta["cb_daily_failed_dates"] = failed_dates

    print("[refresh] stock daily", flush=True)
    codes = sorted({str(code) for code in basic["stk_code"].dropna() if str(code)})
    stock = load_local_stock(codes, start=stock_start)
    stock_max = str(stock["trade_date"].max()) if len(stock) else ""
    missing_stock_dates = [d for d in calendar if stock_max and stock_max < d <= end]
    if missing_stock_dates:
        last_st = stock.sort_values("trade_date").groupby("ts_code")["is_st"].last()
        stock_frames = []
        for trade_date in missing_stock_dates:
            try:
                part = fetch_stock_daily_day(trade_date)
            except Exception as exc:  # noqa: BLE001
                warnings.append("stock daily %s failed: %s" % (trade_date, exc))
                continue
            if part.empty:
                warnings.append("stock daily %s empty" % trade_date)
                continue
            part = part[part["ts_code"].isin(codes)].copy()
            part["trade_date"] = part["trade_date"].map(_d8)
            part["is_st"] = part["ts_code"].map(last_st)
            # 无历史 ST 标记的新券按 0 处理；该假设在 meta 中显式声明。
            part["is_st"] = part["is_st"].fillna(0).astype(float)
            stock_frames.append(part)
            time.sleep(0.12)
        if stock_frames:
            stock = pd.concat([stock] + stock_frames, ignore_index=True)
            stock = stock.drop_duplicates(["ts_code", "trade_date"], keep="last")
            stock = stock.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
        meta["stock_is_st_carry_forward"] = True
    stock.to_parquet(os.path.join(data_dir, "stock_daily.parquet"), index=False)
    meta["stock_rows"] = int(len(stock))
    meta["stock_max"] = str(stock["trade_date"].max()) if len(stock) else ""
    meta["stock_codes"] = int(stock["ts_code"].nunique()) if len(stock) else 0

    print("[refresh] strong-redeem events", flush=True)
    cb_call = pd.read_parquet(os.path.join(ASTOCK_CB_DIR, "cb_call.parquet"))
    strong = pd.read_parquet(os.path.join(ASTOCK_CB_DIR, "强赎.parquet"))
    em_list = None
    if not skip_em:
        try:
            em_list = fetch_em_list()
            cache_path = os.path.join(
                PROJECT_DIR, "data", "em_cb_list_%s.parquet" % end
            )
            em_list.to_parquet(cache_path, index=False)
            meta["em_fetch_ok"] = True
        except Exception as exc:  # noqa: BLE001
            warnings.append("eastmoney list fetch failed, fallback local: %s" % exc)
    if em_list is None:
        em_cache_path = _latest_em_file()
        em_list = _load_em_cache(em_cache_path)
        meta["em_fetch_ok"] = False
        if em_list is not None:
            meta["em_source"] = os.path.basename(
                em_cache_path or "em_cb_list.json"
            )
    events = build_event_map(cb_call, strong, em_list)
    events.to_parquet(os.path.join(data_dir, "events.parquet"), index=False)
    meta["event_rows"] = int(len(events))
    meta["event_max"] = str(events["notice_date"].max()) if len(events) else ""
    if len(events):
        meta["event_sources"] = events["source"].value_counts().to_dict()
        meta["recent_events_2026"] = (
            events[events["notice_date"] >= "20260101"]
            .tail(15)[["ts_code", "notice_date", "event_type", "source"]]
            .to_dict(orient="records")
        )

    with open(os.path.join(data_dir, "meta.json"), "w", encoding="utf-8") as handle:
        json.dump(meta, handle, ensure_ascii=False, indent=2)
    print(json.dumps(meta, ensure_ascii=False, indent=2), flush=True)
    return meta


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--end", required=True, help="数据截止交易日 YYYYMMDD")
    parser.add_argument("--start", default="20260925", help="缺失补数起点 YYYYMMDD")
    parser.add_argument("--stock-start", default="20250101",
                        help="正股日线载入起点 YYYYMMDD（回放对口径用 20190101）")
    parser.add_argument("--skip-em", action="store_true", help="不拉东财列表，用本地快照")
    args = parser.parse_args()
    try:
        refresh(args.end, args.start, args.skip_em, stock_start=args.stock_start)
    except Exception as exc:  # noqa: BLE001
        print("[refresh][FATAL] %s" % exc, file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
