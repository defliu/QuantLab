# coding: utf-8
"""`scripts/gen_trade_dates.py` 单测（T-20261130-008 ②）。

覆盖：
  A. 过期 fail-fast 三态：未过期 / 已过期 / 文件缺失（任务书要求的三种情况）
  B. 同源同口径门禁：用真实日历文件回归，未来段必须只落在末行之后
  C. 2027 未来段规则：春节、元旦确实被剔除，节后首日确实是交易日
  D. 追加语义：严格 append（原字节是新字节前缀）、无重叠、无空档、覆盖上限拦截
"""
import datetime as dt
import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEN_PATH = os.path.join(ROOT, "scripts", "gen_trade_dates.py")
REAL_CAL = os.path.join(
    ROOT, "projects", "Project_16_LightGBM股票大师", "data", "ashare_trade_dates.txt"
)

_spec = importlib.util.spec_from_file_location("gen_trade_dates", GEN_PATH)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


def _write(path, days):
    """days: 已排序 date 列表 -> 写入 YYYY-MM-DD 文本（无尾换行，与 is_trade_day 一致）"""
    path.write_text("\n".join(d.isoformat() for d in days), encoding="utf-8")
    return path


# ---------------------------------------------------------------- A. 三种情况
def test_calendar_not_expired(tmp_path):
    """末行 == 今天：未过期，返回状态且不抛异常。"""
    today = dt.date(2026, 12, 3)
    p = _write(tmp_path / "cal.txt", [dt.date(2026, 12, 1), dt.date(2026, 12, 2), today])
    st = gen.assert_calendar_fresh(str(p), today=today)
    assert st["expired"] is False
    assert st["last"] == today
    assert st["stale_days"] == 0
    assert st["count"] == 3


def test_calendar_expired_raises(tmp_path):
    """末行 < 今天：必须抛 CalendarExpiredError 并给出可执行提示（不得静默返回 False）。"""
    p = _write(tmp_path / "cal.txt", [dt.date(2026, 12, 1), dt.date(2026, 12, 2)])
    with pytest.raises(gen.CalendarExpiredError) as ei:
        gen.assert_calendar_fresh(str(p), today=dt.date(2026, 12, 3))
    msg = str(ei.value)
    assert "2026-12-02" in msg and "2026-12-03" in msg
    assert "gen_trade_dates.py --write" in msg


def test_calendar_missing_raises(tmp_path):
    """文件缺失：抛 FileNotFoundError（CLI 映射 exit 2），不许当成非交易日。"""
    with pytest.raises(FileNotFoundError):
        gen.assert_calendar_fresh(str(tmp_path / "nope.txt"), today=dt.date(2026, 12, 3))


def test_calendar_status_expired_flag(tmp_path):
    """calendar_status 是非抛出版本，只读状态，供调用方自行决定。"""
    p = _write(tmp_path / "cal.txt", [dt.date(2026, 12, 1)])
    st = gen.calendar_status(str(p), today=dt.date(2026, 12, 3))
    assert st["expired"] is True
    assert st["stale_days"] == 2


# ---------------------------------------------------------------- B. 真实文件门禁
@pytest.mark.skipif(not os.path.exists(REAL_CAL), reason="真实交易日历不存在")
def test_rule_matches_real_history():
    """真实日历必须通过同源同口径门禁：假阳性 0、历史断点 0。"""
    dates = gen.read_calendar(REAL_CAL)
    rep = gen.verify_rule_matches_history(dates)
    assert rep["false_positive"] == []
    assert rep["unexplained_missing"] == []
    assert rep["ok"] is True
    assert 2026 in rep["checked_years"]


@pytest.mark.skipif(not os.path.exists(REAL_CAL), reason="真实交易日历不存在")
def test_real_calendar_has_no_weekend():
    """A股周末必休：真实日历里出现周末就说明口径被污染。"""
    dates = gen.read_calendar(REAL_CAL)
    assert [d for d in dates if d.weekday() >= 5] == []
    assert dates == sorted(dates)
    assert len(set(dates)) == len(dates)


# ---------------------------------------------------------------- C. 2027 规则
def test_2027_spring_festival_and_newyear_excluded():
    """2027 官方安排：元旦 1/1-1/3、春节 2/5-2/13 休市；2/15(周一) 正常开市。"""
    days = set(gen.business_days(dt.date(2027, 1, 1), dt.date(2027, 3, 31)))
    for d in (dt.date(2027, 1, 1), dt.date(2027, 2, 5), dt.date(2027, 2, 8), dt.date(2027, 2, 12)):
        assert d not in days, "%s 应休市" % d
    for d in (dt.date(2027, 1, 4), dt.date(2027, 2, 4), dt.date(2027, 2, 15)):
        assert d in days, "%s 应开市" % d
    # 周末永不入列
    assert all(d.weekday() < 5 for d in days)


def test_business_days_unknown_year_raises():
    """休市表没覆盖的年份必须报错，不许瞎猜（宁可不生成）。"""
    with pytest.raises(gen.CalendarCoverageError):
        gen.business_days(dt.date(2031, 1, 1), dt.date(2031, 1, 5))


# ---------------------------------------------------------------- D. 追加语义
def test_plan_extension_contiguous(tmp_path):
    """新段必须紧接末行，且与历史段零重叠。"""
    hist = [dt.date(2026, 12, 1), dt.date(2026, 12, 2)]
    new = gen.plan_extension(hist, dt.date(2027, 3, 31))
    assert new[0] == dt.date(2026, 12, 3)
    assert new[-1] == dt.date(2027, 3, 31)
    assert set(new) & set(hist) == set()
    assert new == sorted(new)
    assert (new[1] - new[0]).days >= 1


def test_plan_extension_beyond_coverage_raises():
    hist = [dt.date(2027, 12, 30)]
    with pytest.raises(gen.CalendarCoverageError):
        gen.plan_extension(hist, dt.date(2028, 1, 10))


def test_append_days_is_strict_prefix(tmp_path):
    """严格 append：写入后原文件字节必须是新文件字节的前缀（历史一个字节都不动）。"""
    p = _write(tmp_path / "cal.txt", [dt.date(2026, 12, 1), dt.date(2026, 12, 2)])
    before = p.read_bytes()
    res = gen.append_days(str(p), [dt.date(2026, 12, 3), dt.date(2026, 12, 4)])
    after = p.read_bytes()
    assert after.startswith(before)
    assert res["added"] == 2
    assert res["old_last"] == dt.date(2026, 12, 2)
    assert res["new_last"] == dt.date(2026, 12, 4)
    assert gen.read_calendar(str(p))[-1] == dt.date(2026, 12, 4)


def test_append_days_backup_written(tmp_path):
    """指定 --backup-dir 时必须落一份与原文一致的备份。"""
    p = _write(tmp_path / "cal.txt", [dt.date(2026, 12, 1)])
    before = p.read_bytes()
    bak = tmp_path / "bak"
    res = gen.append_days(str(p), [dt.date(2026, 12, 2)], backup_dir=str(bak))
    assert res["backup"] and os.path.exists(res["backup"])
    assert open(res["backup"], "rb").read() == before


def test_read_calendar_rejects_weekend_and_disorder(tmp_path):
    """格式门禁：周末日期、乱序都必须被拒。"""
    p1 = tmp_path / "a.txt"
    p1.write_text("2026-12-01\n2026-12-05\n", encoding="utf-8")  # 12-05 是周六
    with pytest.raises(gen.CalendarFormatError):
        gen.read_calendar(str(p1))
    p2 = tmp_path / "b.txt"
    p2.write_text("2026-12-02\n2026-12-01\n", encoding="utf-8")
    with pytest.raises(gen.CalendarFormatError):
        gen.read_calendar(str(p2))


def test_main_dry_run_does_not_write(tmp_path, capsys):
    """默认演练模式：退出码 0 且文件末行不变（用规则自洽的 2026 全年段过门禁）。"""
    hist = gen.business_days(dt.date(2026, 1, 1), dt.date(2026, 12, 2))
    p = _write(tmp_path / "cal.txt", hist)
    before = p.read_bytes()
    rc = gen.main(["--file", str(p), "--end", "2027-03-31"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert p.read_bytes() == before
    assert "[演练] 未写入" in out
    assert "[门禁] 同源同口径比对年份：[2026]" in out


def test_main_check_expired_exit_code(tmp_path):
    """--check 过期返回 1（供计划任务/脚本判定）。"""
    p = _write(tmp_path / "cal.txt", [dt.date(2026, 12, 1)])
    rc = gen.main(["--file", str(p), "--check"])
    assert rc in (0, 1)  # 依赖今天的真实日期：过期=1，未过期=0
    if rc == 0:
        assert gen.read_calendar(str(p))[-1] >= dt.date.today()
    else:
        assert gen.read_calendar(str(p))[-1] < dt.date.today()