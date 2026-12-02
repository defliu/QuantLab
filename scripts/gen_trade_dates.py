# coding: utf-8
"""A股交易日历：未来段预生成 + 过期 fail-fast 校验（T-20261130-008 ②）。

【现有口径（先查清再动手）】
`projects/Project_16_LightGBM股票大师/data/ashare_trade_dates.txt` 全文由
`is_trade_day._gen_calendar()` 产出：它取主库 `MAIN_DAILY` 索引（trade_date 层级）
+ 增量库 `incremental_daily.parquet` 的 trade_date，排序去重后整文件重写：

    f.write("\\n".join(sorted(dates)))        # data/ashare_trade_dates.txt

因此该文件是「历史真实交易日快照」，天然不含未来日期，也没有任何脚本会往里写未来段。
`refresh_panel_v3.py:156-161` 每天 16:30 的链会调 `_gen_calendar()` 重建它。

【本脚本的做法】
不改变历史口径，只补未来段：
  历史段 = 现有文件逐字节保留（严格 append，不含重写、不排序历史）
  未来段 = 周一至周五 − 该年法定休市日
  休市日来源 = 沪深北交易所《XX年部分节假日休市安排》/ 国务院办公厅节假日安排通知

【同源同口径门禁（默认必跑，不通过即拒绝写入）】
用「工作日 − 休市日」这套规则重算文件已覆盖、且休市表也覆盖的年头，要求：
  a) 文件里不存在任何被规则判为休市日的日期（假阳性 = 0）；
  b) 规则判为交易日、但文件缺失的日期，必须全部晚于文件末行（仅代表「还没发生」）；
否则说明规则与主库口径不一致，脚本退出 3 并如实列出差异，宁可不写。

【⚠️ 已知口径冲突（必须知道，否则以为追加成功了其实是白干）】
`is_trade_day._gen_calendar()` 在每日 16:30 链里会**整文件重写**，本脚本追加的未来段
会在下一次 16:30 被抹掉。本脚本可重复执行（幂等），但要让未来段长期留在文件里，
必须让 `_gen_calendar()` 写完后同样追加未来段 —— 该改动落在 `is_trade_day.py`
（本任务硬边界之外），需拍板后单独做。当前只有 `--check` 这套 fail-fast 能在
末行过期时把问题喊出来。

【用法】
  python scripts/gen_trade_dates.py                      # 演练：只报差异，不写
  python scripts/gen_trade_dates.py --write \\
      --backup-dir data/schedules/bak_20261203           # 落盘（先备份）
  python scripts/gen_trade_dates.py --check               # 过期校验，过期 exit 1
  python scripts/gen_trade_dates.py --verify-only         # 只跑门禁，不生成

【退出码】
  0 正常 / 1 日历已过期（--check） / 2 日历文件缺失 / 3 门禁不一致 /
  4 目标日期超出休市表覆盖范围 / 5 日历文件格式异常 / 6 备份失败
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import sys
import tempfile
from typing import Iterable, List, Sequence, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CAL_FILE = os.path.join(
    REPO_ROOT, "projects", "Project_16_LightGBM股票大师", "data", "ashare_trade_dates.txt"
)
# 默认预生成到 2027-03-31（任务要求末行不早于该日；2027-01-01 起为下一年度）
DEFAULT_TARGET_END = "2027-03-31"

EXIT_OK = 0
EXIT_EXPIRED = 1
EXIT_NO_FILE = 2
EXIT_INCONSISTENT = 3
EXIT_OUT_OF_COVERAGE = 4
EXIT_BAD_FORMAT = 5
EXIT_BACKUP_FAIL = 6

# ---------------------------------------------------------------------------
# 法定休市日表（只登记休市日，周末本身已休市，不在此重复）
# 2026：与 is_trade_day.HOLIDAYS["2026"] 完全同源同值（沪深北交易所《2026年部分节假日休市安排》）
# 2027：国务院办公厅《关于2027年部分节假日安排的通知》（2026-11-05 发布）
#       元旦 1/1-1/3；春节 2/5-2/13（1/31、2/14 调休上班，A股周末仍休市）；
#       清明 4/3-4/5；劳动节 5/1-5/5（5/8 调休上班）；端午 6/9；中秋 9/15；
#       国庆 10/1-10/7（9/26、10/9 调休上班）
# 新增年份时：整年一块补进来，未覆盖年份会被 business_days 拒绝（宁可不生成也不瞎猜）
# ---------------------------------------------------------------------------
HOLIDAYS_BY_YEAR = {
    2026: frozenset({
        "2026-01-01", "2026-01-02", "2026-01-03",
        "2026-02-15", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19",
        "2026-02-20", "2026-02-21", "2026-02-22", "2026-02-23",
        "2026-04-04", "2026-04-05", "2026-04-06",
        "2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", "2026-05-05",
        "2026-06-19", "2026-06-20", "2026-06-21",
        "2026-09-25", "2026-09-26", "2026-09-27",
        "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05",
        "2026-10-06", "2026-10-07",
    }),
    2027: frozenset({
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
    }),
}


class CalendarError(Exception):
    """日历相关错误的基类。"""


class CalendarFormatError(CalendarError):
    """日历文件格式不合规（无法解析 / 未排序 / 有重复 / 含周末）。"""


class CalendarCoverageError(CalendarError):
    """目标日期超出休市日表覆盖的年份范围。"""


class CalendarExpiredError(CalendarError):
    """日历末行早于今天 —— 必须 fail-loud，不能静默当成非交易日。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _parse(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def holidays_for(year: int) -> frozenset:
    try:
        return HOLIDAYS_BY_YEAR[year]
    except KeyError:
        raise CalendarCoverageError(
            "休市日表未覆盖 %d 年：请先补 HOLIDAYS_BY_YEAR[%d]（来源=交易所《%d年部分节假日休市安排》）"
            % (year, year, year)
        )


def covered_years() -> List[int]:
    return sorted(HOLIDAYS_BY_YEAR)


def max_covered_date() -> dt.date:
    return dt.date(max(covered_years()), 12, 31)


def business_days(start: dt.date, end: dt.date) -> List[dt.date]:
    """[start, end] 内的周一至周五，剔除该年休市日。年份缺表即抛 CalendarCoverageError。"""
    if end < start:
        return []
    for y in range(start.year, end.year + 1):
        holidays_for(y)  # 提前暴露覆盖缺口，避免生成半截结果
    out: List[dt.date] = []
    d = start
    step = dt.timedelta(days=1)
    while d <= end:
        if d.weekday() < 5 and d.isoformat() not in HOLIDAYS_BY_YEAR[d.year]:
            out.append(d)
        d += step
    return out


# ---------------------------------------------------------------------------
# 读取与结构校验
# ---------------------------------------------------------------------------
def read_calendar(path: str) -> List[dt.date]:
    """读取日历并做结构校验：可解析、严格递增、无重复、无周末。

    日历里出现周末 = 口径被污染（A股周末必休，调休补班也不开市），直接拒绝。
    """
    if not os.path.exists(path):
        raise FileNotFoundError("日历文件不存在：%s" % path)
    raw = open(path, "rb").read().decode("utf-8")
    lines = [x.strip() for x in raw.splitlines() if x.strip()]
    if not lines:
        raise CalendarFormatError("日历文件为空：%s" % path)
    dates: List[dt.date] = []
    for i, ln in enumerate(lines, 1):
        try:
            dates.append(_parse(ln))
        except ValueError:
            raise CalendarFormatError("第 %d 行不是 YYYY-MM-DD：%r" % (i, ln))
    for i in range(1, len(dates)):
        if dates[i] <= dates[i - 1]:
            raise CalendarFormatError(
                "第 %d 行未严格递增（%s <= %s）" % (i + 1, dates[i], dates[i - 1])
            )
    weekend = [d for d in dates if d.weekday() >= 5]
    if weekend:
        raise CalendarFormatError(
            "日历含 %d 个周末日期（首个 %s）：口径异常，拒绝继续" % (len(weekend), weekend[0])
        )
    return dates


# ---------------------------------------------------------------------------
# 同源同口径门禁
# ---------------------------------------------------------------------------
def verify_rule_matches_history(dates: Sequence[dt.date]) -> dict:
    """用同一套规则重算「文件与休市表都覆盖」的年份，和文件逐日比对。

    判据：
      false_positive     文件有、规则判休市 → 口径不一致（任何一条都算失败）
      unexplained_missing 规则判交易日、文件缺失、且不晚于文件末行 → 历史有断点（失败）
      future_missing     规则判交易日、文件缺失、但晚于文件末行 → 只是还没发生（通过）
    """
    last = dates[-1]
    file_set = set(dates)
    report = {
        "ok": True,
        "checked_years": [],
        "false_positive": [],
        "unexplained_missing": [],
        "future_missing": [],
    }
    hist_years = sorted({d.year for d in dates})
    for y in covered_years():
        if y not in hist_years:
            continue  # 休市表覆盖但历史文件还没到这一年
        rule = set(business_days(dt.date(y, 1, 1), dt.date(y, 12, 31)))
        fs = {d for d in file_set if d.year == y}
        report["checked_years"].append(y)
        report["false_positive"].extend(sorted(fs - rule))
        for d in sorted(rule - fs):
            if d > last:
                report["future_missing"].append(d)
            else:
                report["unexplained_missing"].append(d)
    report["ok"] = not report["false_positive"] and not report["unexplained_missing"]
    return report


# ---------------------------------------------------------------------------
# 过期 fail-fast
# ---------------------------------------------------------------------------
def calendar_status(path: str, today: dt.date | None = None) -> dict:
    """返回 {'path','last','today','expired','stale_days'}；文件缺失/格式坏时抛异常。"""
    today = today or dt.date.today()
    dates = read_calendar(path)
    last = dates[-1]
    return {
        "path": path,
        "last": last,
        "today": today,
        "expired": today > last,
        "stale_days": (today - last).days,
        "count": len(dates),
    }


def assert_calendar_fresh(path: str, today: dt.date | None = None) -> dict:
    """日历末行早于今天就抛 CalendarExpiredError（绝不静默返回 False）。

    调用方拿到 False / 空值就当成「今天非交易日」是这个项目最容易踩的坑
    （is_trade_day 的 T-20261009-005 事故就是这个形态），所以这里只认异常。
    """
    st = calendar_status(path, today=today)
    if st["expired"]:
        raise CalendarExpiredError(
            "交易日历已过期：末行 %s，今天 %s，滞后 %d 天。请先跑 "
            "`python scripts/gen_trade_dates.py --write` 补齐未来段再判交易日；"
            "在此之前任何「今天不是交易日」的结论都不可信。"
            % (st["last"], st["today"], st["stale_days"])
        )
    return st


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------
def plan_extension(dates: Sequence[dt.date], target_end: dt.date) -> List[dt.date]:
    """历史段之后、target_end 之前的合法交易日（首日必须紧接末行，无空档无重叠）。"""
    last = dates[-1]
    if target_end <= last:
        return []
    if target_end > max_covered_date():
        raise CalendarCoverageError(
            "目标 %s 超出休市日表覆盖范围（最多到 %s）：请先补下一年度休市安排"
            % (target_end, max_covered_date())
        )
    start = last + dt.timedelta(days=1)
    new = business_days(start, target_end)
    # 自检：新段首日必须紧跟历史末行，且与历史段无交集
    if new and new[0] <= last:
        raise CalendarError("内部错误：新段首日 %s 未晚于历史末行 %s" % (new[0], last))
    if new and new[0] != start:
        # start 落在周末/休市日属正常（例如末行是周五、次日周六），保留提示不算错
        pass
    return new


def append_days(path: str, new: Sequence[dt.date], backup_dir: str | None = None) -> dict:
    """严格 append：原文件字节必须是新文件字节的前缀（历史段一个字节都不动）。"""
    raw = open(path, "rb").read()
    old_text = raw.decode("utf-8")
    body = old_text if old_text.endswith("\n") else old_text + "\n"
    payload = "".join(d.isoformat() + "\n" for d in new)
    new_bytes = (body + payload).encode("utf-8")
    if not new_bytes.startswith(raw):
        raise CalendarError("内部错误：写入内容不是原文件的前缀，拒绝覆盖 %s" % path)

    backup_path = None
    if backup_dir:
        try:
            os.makedirs(backup_dir, exist_ok=True)
            backup_path = os.path.join(backup_dir, os.path.basename(path))
            shutil.copy2(path, backup_path)
            if open(backup_path, "rb").read() != raw:
                raise OSError("备份校验失败")
        except OSError as e:
            raise CalendarError("备份失败，已中止写入：%s" % e)

    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".trade_dates_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new_bytes)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {
        "backup": backup_path,
        "added": len(new),
        "old_last": _parse(old_text.strip().splitlines()[-1]),
        "new_last": new[-1],
        "old_bytes": len(raw),
        "new_bytes": len(new_bytes),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print_gate(report: dict) -> None:
    print("[门禁] 同源同口径比对年份：%s" % (report["checked_years"] or "无"))
    print("       假阳性(文件有/规则判休市)：%d" % len(report["false_positive"]))
    print("       历史断点(规则判交易/文件缺)：%d" % len(report["unexplained_missing"]))
    print("       未来缺失(晚于末行，正常)：%d" % len(report["future_missing"]))
    for d in report["false_positive"][:10]:
        print("       [假阳性] %s" % d)
    for d in report["unexplained_missing"][:10]:
        print("       [断点] %s" % d)
    print("       结论：%s" % ("PASS" if report["ok"] else "FAIL"))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A股交易日历未来段预生成 / 过期校验")
    ap.add_argument("--file", default=DEFAULT_CAL_FILE, help="日历文件路径")
    ap.add_argument("--end", default=DEFAULT_TARGET_END, help="预生成到的目标日（含），默认 %s" % DEFAULT_TARGET_END)
    ap.add_argument("--write", action="store_true", help="真正写入（默认演练不写）")
    ap.add_argument("--check", action="store_true", help="只做过期校验")
    ap.add_argument("--verify-only", action="store_true", help="只跑同源同口径门禁")
    ap.add_argument("--backup-dir", default=None, help="写入前把原文件备份到该目录")
    args = ap.parse_args(argv)

    path = args.file
    try:
        if args.check:
            st = assert_calendar_fresh(path)
            print("[校验] PASS 末行 %s，今天 %s，共 %d 行" % (st["last"], st["today"], st["count"]))
            return EXIT_OK

        dates = read_calendar(path)
        print("[读取] %s" % path)
        print("       行数 %d，首行 %s，末行 %s" % (len(dates), dates[0], dates[-1]))

        gate = verify_rule_matches_history(dates)
        _print_gate(gate)
        if not gate["ok"]:
            print("[中止] 规则与历史文件不一致，未做任何写入（exit %d）" % EXIT_INCONSISTENT)
            return EXIT_INCONSISTENT
        if args.verify_only:
            return EXIT_OK

        target_end = _parse(args.end)
        new = plan_extension(dates, target_end)
        print("[计划] 目标日 %s，新增 %d 个交易日" % (target_end, len(new)))
        if not new:
            print("[完成] 日历已覆盖到 %s，无需追加" % dates[-1])
            return EXIT_OK
        print("       接续处：%s -> %s" % (dates[-1], new[0]))
        print("       新增末行：%s" % new[-1])
        print("       新增前 5：%s" % ", ".join(d.isoformat() for d in new[:5]))
        print("       新增后 5：%s" % ", ".join(d.isoformat() for d in new[-5:]))
        if not args.write:
            print("[演练] 未写入。确认无误后加 --write 落盘")
            return EXIT_OK

        res = append_days(path, new, backup_dir=args.backup_dir)
        print("[写入] 完成：%s" % path)
        print("       备份：%s" % (res["backup"] or "(未指定 --backup-dir，未备份)"))
        print("       末行：%s -> %s，行数 +%d，字节 %d -> %d"
              % (res["old_last"], res["new_last"], res["added"], res["old_bytes"], res["new_bytes"]))
        after = read_calendar(path)
        print("[复核] 重读行数 %d，末行 %s，排序/去重/无周末 均通过" % (len(after), after[-1]))
        return EXIT_OK

    except FileNotFoundError as e:
        print("[错误] 日历文件缺失：%s" % e)
        return EXIT_NO_FILE
    except CalendarExpiredError as e:
        print("[错误] %s" % e)
        return EXIT_EXPIRED
    except CalendarCoverageError as e:
        print("[错误] %s" % e)
        return EXIT_OUT_OF_COVERAGE
    except CalendarFormatError as e:
        print("[错误] 日历格式异常：%s" % e)
        return EXIT_BAD_FORMAT
    except CalendarError as e:
        print("[错误] %s" % e)
        return EXIT_BACKUP_FAIL


if __name__ == "__main__":
    sys.exit(main())