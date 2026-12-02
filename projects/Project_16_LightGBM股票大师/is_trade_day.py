# coding: utf-8
"""A股交易日判断（锁死交易时间，防止周末/法定节假日误触发交易、预判、盯盘）。

判断优先级：
  1) 周六/周日 -> 非交易日（A股周末必休；调休补班的周末同样休市）
  2) 日期在 data/ashare_trade_dates.txt（主库真实交易日快照，含增量）-> 交易日
  3) 不在快照（主库周更滞后或未来日期）-> 查法定节假日休市表 HOLIDAYS：是休市日则非交易日，否则视为交易日
     ⚠️ HOLIDAYS 按年硬编码（已登记 2026 / 2027），**每年 12 月前必须补下一年度休市安排**；
     年份缺表时第 3 步无法判定，函数会 fail-loud（stderr 提示 + reason 标注）但保持
     「按交易日处理」——详见 _warn_missing_holiday_year。
  4) 快照文件里的未来段（真实数据末日之后的日期）由 scripts/gen_trade_dates.py 预生成，
     _gen_calendar() 重建时会做并集保留（T-20261203-002），不再当晚被抹掉。

用法：
  python is_trade_day.py              # 判断今天
  python is_trade_day.py 2026-10-05   # 判断指定日期
  python is_trade_day.py --json       # JSON 输出
退出码: 0=交易日, 1=非交易日（供脚本/计划任务判断）

注：交易日历快照由主库生成，主库周更。未来日期依赖节假日表，每年需更新（附录）。
"""
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CAL_FILE = os.path.join(HERE, "data", "ashare_trade_dates.txt")

# 2026 年 A 股法定节假日休市日（来源：沪深北交易所《2026年部分节假日休市安排》）
# 元旦 1/1-1/3；春节 2/15-2/23；清明 4/4-4/6；劳动节 5/1-5/5；端午 6/19-6/21；
# 中秋 9/25-9/27；国庆 10/1-10/7。（周末均休市，不在此重复）
#
# 2027 年（来源：国务院办公厅《关于2027年部分节假日安排的通知》，2026-11-05）
# 元旦 1/1-1/3；春节 2/5-2/13；清明 4/3-4/5；劳动节 5/1-5/5；端午 6/9；
# 中秋 9/15；国庆 10/1-10/7。调休上班日 1/31、2/14、5/8、9/26、10/9 均为周末，
# A股周末照旧休市，故不单列。
HOLIDAYS = {
    "2026": {
        "2026-01-01", "2026-01-02", "2026-01-03",
        "2026-02-15", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19",
        "2026-02-20", "2026-02-21", "2026-02-22", "2026-02-23",
        "2026-04-04", "2026-04-05", "2026-04-06",
        "2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", "2026-05-05",
        "2026-06-19", "2026-06-20", "2026-06-21",
        "2026-09-25", "2026-09-26", "2026-09-27",
        "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05",
        "2026-10-06", "2026-10-07",
    },
    "2027": {
        # 元旦
        "2027-01-01", "2027-01-02", "2027-01-03",
        # 春节（9 天）
        "2027-02-05", "2027-02-06", "2027-02-07", "2027-02-08", "2027-02-09",
        "2027-02-10", "2027-02-11", "2027-02-12", "2027-02-13",
        # 清明
        "2027-04-03", "2027-04-04", "2027-04-05",
        # 劳动节（5 天）
        "2027-05-01", "2027-05-02", "2027-05-03", "2027-05-04", "2027-05-05",
        # 端午 / 中秋
        "2027-06-09", "2027-09-15",
        # 国庆（7 天）
        "2027-10-01", "2027-10-02", "2027-10-03", "2027-10-04", "2027-10-05",
        "2027-10-06", "2027-10-07",
    },
}


def _norm_date(s):
    """归一日期为 YYYY-MM-DD（剥 T00:00:00 等时间后缀）。"""
    return str(s).strip()[:10]


def read_existing_future_days(real_max, cal_file=None):
    """读出日历文件里「晚于真实数据末日」的未来段，供 _gen_calendar 原样保留。

    T-20261203-002 背景：_gen_calendar() 原本只用真实行情日期整文件重写，
    `scripts/gen_trade_dates.py` 预生成的未来段当晚 16:30 就被抹掉。
    这里把未来段读回来做并集；同时做三层过滤，避免把脏数据一起继承：

      · 晚于 real_max 才留（历史段一律由真实数据决定，不允许外部注入）
      · 周末一律丢弃（A股周末必休，含调休补班的周末）
      · 落在 HOLIDAYS 里的丢弃（防上一次把节假日误写成交易日）
      · 年份未登记 HOLIDAYS 时无法校验，保留并 fail-loud 提示补表

    返回 (kept:set[str], dropped:list[(str, reason)])。
    """
    path = cal_file or CAL_FILE
    kept, dropped = set(), []
    if not os.path.exists(path):
        return kept, dropped
    try:
        lines = [_norm_date(l) for l in open(path, encoding="utf-8") if l.strip()]
    except OSError as e:
        print(f"[warn] 读取既有日历失败，未来段不保留: {e}", file=sys.stderr)
        return kept, dropped
    for s in lines:
        if len(s) != 10:
            dropped.append((s, "长度非法"))
            continue
        try:
            d = datetime.date.fromisoformat(s)
        except ValueError:
            dropped.append((s, "格式非法"))
            continue
        if d <= real_max:
            continue  # 历史段交给真实数据，不继承
        if d.weekday() >= 5:
            dropped.append((s, "周末休市"))
            continue
        hol = HOLIDAYS.get(str(d.year))
        if hol is None:
            kept.add(s)
            _warn_missing_holiday_year(d)
        elif s in hol:
            dropped.append((s, "法定节假日"))
        else:
            kept.add(s)
    return kept, dropped


def _gen_calendar():
    """从主库 daily + 增量数据重建交易日历（缺日历文件时自动生成）。

    T-20261203-002：真实日期 ∪ 既有未来段（见 read_existing_future_days），
    否则每天 16:30 由 refresh_panel_v3 调用时会把预生成的未来段抹掉。
    并集结果排序去重后整文件重写，连跑两次结果一致（幂等）。

    所有日期统一截断为 YYYY-MM-DD（防 pandas Timestamp isoformat 带 T00:00:00）。
    """
    import pandas as pd
    import data_config as DC
    main = pd.read_parquet(DC.MAIN_DAILY, columns=[])
    dates = set()
    for d in main.index.get_level_values("trade_date"):
        dates.add(str(d)[:10] if not hasattr(d, "strftime") else d.strftime("%Y-%m-%d"))
    incr_path = os.path.join(DC.LIVE_DIR, "incremental_daily.parquet")
    if os.path.exists(incr_path):
        incr = pd.read_parquet(incr_path, columns=["trade_date"])
        for d in incr["trade_date"]:
            dates.add(str(d)[:10] if not hasattr(d, "strftime") else d.strftime("%Y-%m-%d"))
    dates = {x for x in dates if len(x) == 10}

    # ---- 保留既有未来段（T-20261203-002）----
    if dates:
        real_max = datetime.date.fromisoformat(max(dates))
        future, dropped = read_existing_future_days(real_max)
        if future:
            dates |= future
            print(f"[info] 保留既有未来段 {len(future)} 日（末 {max(future)}）", file=sys.stderr)
        if dropped:
            head = ", ".join(f"{s}({why})" for s, why in dropped[:10])
            print(f"[info] 未来段丢弃 {len(dropped)} 条非交易日: {head}", file=sys.stderr)

    os.makedirs(os.path.dirname(CAL_FILE), exist_ok=True)
    # 末尾补一个换行：与 scripts/gen_trade_dates.py 的 append_days 写入口径一致，
    # 否则两个 writer 在「有无尾换行」上互相翻转，git 每次 16:30 都出现无意义 diff。
    with open(CAL_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(sorted(dates)) + "\n")
    return dates


def load_calendar():
    if os.path.exists(CAL_FILE):
        # 陈旧检测：文件里最后一个交易日距今 > 7 自然日，则自动用主库+增量重建（T-20260910-004）
        # 背景：主库周更滞后，日历快照曾停在 08-20；虽 is_trade_day 有兜底（工作日非节假日即交易日），
        # 但保持日历新鲜可让"主库交易日历"命中更准，避免依赖兜底。
        try:
            lines = [_norm_date(l) for l in open(CAL_FILE, encoding="utf-8") if l.strip()]
            lines = [x for x in lines if len(x) == 10]
            if lines:
                last = datetime.date.fromisoformat(lines[-1])
                if (datetime.date.today() - last).days > 7:
                    print(f"[info] 日历快照陈旧（末日 {last}），用主库+增量自动重建 ...", file=sys.stderr)
                    return _gen_calendar()
            return set(lines)
        except Exception as e:
            print(f"[warn] 日历读取异常，重建: {e}", file=sys.stderr)
            try:
                return _gen_calendar()
            except Exception as e2:
                print(f"[warn] 无法生成交易日历: {e2}", file=sys.stderr)
                return set()
    try:
        return _gen_calendar()
    except Exception as e:  # 主库不可用
        print(f"[warn] 无法生成交易日历: {e}", file=sys.stderr)
        return set()


_WARNED_YEARS = set()


def _warn_missing_holiday_year(d):
    """年份未登记在 HOLIDAYS 时 fail-loud（每年只提示一次）。

    风险：HOLIDAYS 需按年硬编码（当前已登记 2026 / 2027）。未登记的年份，长假会被判成
    「默认交易日」→ ①交易日门禁在休市日误跑；②持有期把长假计成交易日 → MATURE 提前触发
    （与 2026-10-08 事故同型，见 T-20261009-005）。

    这里**保持「按交易日处理」不改行为**——改成非交易日会让全部定时任务停摆，
    是更糟的静默故障；改为响亮提示，让运维在每年 12 月前补下一年度休市安排。
    """
    y = str(d.year)
    if y in HOLIDAYS or y in _WARNED_YEARS:
        return
    _WARNED_YEARS.add(y)
    print("[warn] HOLIDAYS 未登记 %s 年休市安排 → 该年法定节假日会被判为交易日"
          "（门禁可能误跑、持有期可能提前到期）。请补 is_trade_day.HOLIDAYS。"
          % y, file=sys.stderr)


def is_trade_day(d: datetime.date, cal) -> dict:
    ds = d.isoformat()
    if d.weekday() >= 5:
        return {"is_trade_day": False, "reason": "周末休市", "date": ds}
    # 日历成员比较用归一后的 10 位日期（防 T00:00:00 后缀导致恒 miss）
    if ds in cal or any(_norm_date(x) == ds for x in cal if not isinstance(x, str) or len(x) != 10):
        return {"is_trade_day": True, "reason": "主库交易日历", "date": ds}
    # 二次防护：对可能未归一的 set 直接归一扫描（cal 小时 O(n) 可接受）
    if cal and ds not in cal:
        # 若 cal 元素已全是 10 位则上面已命中；仍 miss 说明确实不在日历
        pass
    holidays = HOLIDAYS.get(str(d.year), set())
    if ds in holidays:
        return {"is_trade_day": False, "reason": "法定节假日休市", "date": ds}
    if str(d.year) not in HOLIDAYS:
        # 年份无休市表：无法判定是否为节假日，fail-loud 但保持原行为（见函数注释）
        _warn_missing_holiday_year(d)
        return {"is_trade_day": True,
                "reason": "默认交易日(主库未覆盖且非节假日；⚠️%s年休市表未登记)" % d.year,
                "date": ds}
    return {"is_trade_day": True, "reason": "默认交易日(主库未覆盖且非节假日)", "date": ds}


def main():
    cal = load_calendar()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if args:
        d = datetime.date.fromisoformat(args[0])
    else:
        d = datetime.date.today()
    res = is_trade_day(d, cal)
    if "--json" in sys.argv:
        print(json.dumps(res, ensure_ascii=False))
    else:
        tag = "是" if res["is_trade_day"] else "否"
        print(f"{res['date']} A股交易日: {tag}（{res['reason']}）")
    sys.exit(0 if res["is_trade_day"] else 1)


if __name__ == "__main__":
    main()
