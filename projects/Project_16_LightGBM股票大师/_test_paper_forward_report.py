# coding: utf-8
"""p16_paper_forward_report 回归：解析口径 / 卡片结构 / 缺报告退出码。

只读 data/real 下 2026-10-30 的真实产物，不推送、不写生产文件。
运行：python _test_paper_forward_report.py
"""
import contextlib
import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import p16_paper_forward_report as R  # noqa: E402

PASS = []
FAIL = []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print("%s %s%s" % ("PASS" if cond else "FAIL", name, (" | " + detail) if detail else ""))


def near(a, b, tol=1e-9):
    return a is not None and abs(a - b) <= tol


# ---------------------------------------------------------------- rc=2 fail-loud 夹具
# 原有 40 项只覆盖 rc=0 / rc=4。下面用「临时目录 + 模块级 REAL/SCHED/CAL 重定向」构造坏产物，
# 验证脚本注释里的 rc=2 契约：产物存在但字段解析失败 / 当日缺失时，仍须推卡、退出码为 2。
# 铁律：不读不写 data/real/；日期由 R._today 注入，不依赖系统时钟；推送打桩，不发真卡。
FIX_DATE = "2026-10-30"
FIX_COMPACT = "20261030"
FIX_PREV = "2026-10-29"
FIX_PREV_COMPACT = "20261029"

# build_body 的四段标题；正文末尾恒有一行「口径」，所以「正文非空」是恒真断言，
# 判别力必须落在段标是否齐全 / 是否缺席上。
_SECTION_MARKERS = (
    "**① 43f G2 纸面主臂**",
    "**② 21f 影子臂（B21 k1500）**",
    "**③ 出场规则前向验证**",
    "**④ 纸面自动降级闸**",
)


class _Clock(object):
    """假时钟：让 select_date 的 wait 循环不真 sleep 60 秒，同时可断言「确实等过」。"""

    def __init__(self, now=1000.0, stamp="2026-10-30 17:05:00"):
        self.now = now
        self.stamp = stamp

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def strftime(self, fmt):
        return self.stamp


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _fx_forward_stats():
    return (
        "# g2 前向纸面验证统计 · 2026-10-30 16:55\n"
        "主库最新 2026-10-30 | 增量最新 2026-10-29 | 持有期 10 日\n"
        "已回填 224 笔 / 待回填 12 笔 / 候选累计 236 笔\n"
        "\n"
        "| 全部 | 224 | +1.234% | +0.500% | +0.734% | 55.0% | 60.0% | +1.20 |\n"
        "| TOP3(实盘口径) | 91 | +2.000% | +0.500% | +1.500% | 58.0% | 62.0% | +2.10 |\n"
    )


def _fx_exit():
    return (
        "# P16 出场规则前向验证（paper_forward_exit）· 2026-10-30 16:55\n"
        "已到期 91 笔 / 未到期 10 笔 / 无入场价 0 笔 / 候选累计 101 笔\n"
        "\n"
        "| 无止损(纯alpha上界) | 91 | +1.000% | 55.0% |\n"
        "| 固定-7%/+15%(回测原口径) | 91 | -1.662% | 30.8% |\n"
        "| 实盘口径:-7%+8%追盈+15% | 91 | -1.419% | 33.0% |\n"
        "| ATR自适应 2.0/2.0 | 91 | +0.500% | 51.0% |\n"
        "\n"
        "## 判定\n"
        "维持现规则。\n"
    )


def _fx_shadow():
    return (
        "# 21f 纸面影子臂（B21 k1500）· 2026-10-30 16:55\n"
        "数据截止：`20261029`\n"
        "**样本**：forward 0 笔 / backfill 102 笔\n"
        "\n"
        "| 全部候选 | n=102 | ret5 均值 +0.10% / 中位 +0.05% / 胜率 51% (n=102) | "
        "ret10 均值 +0.60% / 中位 +0.30% / 胜率 55% (n=102) | "
        "ret15 均值 +0.80% / 中位 +0.40% / 胜率 57% (n=102) |\n"
        "| 21f 影子（本脚本） | 102 | +0.60% | +0.80% | 57% |\n"
        "| 43f live 纸面（同引擎重算） | 100 | +0.50% | +0.70% | 56% |\n"
        "重叠信号日 10 个\n"
        "名字重合 **0 / 66**（0%）\n"
    )


def _fx_downgrade():
    return json.dumps({"G2": {"frozen": False}, "V1.3": {"frozen": False},
                       "ENS": {"frozen": False}}, ensure_ascii=False)


def _valid_files():
    return {
        "forward_stats_%s.md" % FIX_COMPACT: _fx_forward_stats(),
        "paper_forward_exit_%s.md" % FIX_DATE: _fx_exit(),
        "paper_shadow_b21_%s.md" % FIX_COMPACT: _fx_shadow(),
        "paper_forward_downgrade.json": _fx_downgrade(),
    }


def _run_isolated(argv, files, calendar, today, clock=None, send_ok=True, empty_markers=(),
                  unscanned_markers=()):
    """在临时 REAL/SCHED/CAL 下调用 main()。

    返回 (rc, stdout, pushed_cards, sched_files)。sched_files 是退出前抓取的
    SCHED 目录快照（临时目录随后删除），用于断言「正文已落盘」。
    empty_markers: 空仓留痕日期列表（YYYYMMDD），落在隔离的 EMPTY_DIR 下（scanned=true）。
    unscanned_markers: 同上，但 scanned=false（表示该臂当天根本没扫）。
    """
    root = tempfile.mkdtemp(prefix="p16fwd_")
    real = os.path.join(root, "real")
    sched = os.path.join(root, "schedules")
    os.makedirs(real)
    os.makedirs(sched)
    cal = os.path.join(root, "ashare_trade_dates.txt")
    _write(cal, "\n".join(calendar) + "\n")
    for name, content in files.items():
        if content is not None:
            _write(os.path.join(real, name), content)

    pushed = []
    sched_files = {}
    saved_real, saved_sched, saved_cal = R.REAL, R.SCHED, R.CAL
    saved_empty = getattr(R, "EMPTY_DIR", None)
    saved_today, saved_time = R._today, R.time
    saved_send, saved_argv = R.QC.send_lark_card, list(sys.argv)
    saved_src_tag = os.environ.get("LARK_SRC_TAG")  # main() 会 setdefault，退出时还原
    buf = io.StringIO()
    try:
        R.REAL, R.SCHED, R.CAL = real, sched, cal
        # 2026-11-25：空仓留痕目录也必须隔离。否则 empty_marker_date() 会读到**真实生产**
        # data/selections/g2/ 下的 _g2_empty_*.json，一旦生产有空仓留痕，这些用例的
        # 「候选过期」告警措辞就会随生产状态漂移（测试污染）。
        if saved_empty is not None:
            empty = os.path.join(root, "empty")
            os.makedirs(empty)
            for d in empty_markers:
                _write(os.path.join(empty, "_g2_empty_%s.json" % d),
                       '{"date": "%s", "reason": "redline", "scanned": true}\n' % d)
            for d in unscanned_markers:
                _write(os.path.join(empty, "_g2_empty_%s.json" % d),
                       '{"date": "%s", "reason": "main_arm_skipped_ensemble", "scanned": false}\n' % d)
            R.EMPTY_DIR = empty
        R._today = lambda: today
        if clock is not None:
            R.time = clock
        R.QC.send_lark_card = lambda card: (pushed.append(card) or send_ok)
        sys.argv = ["p16_paper_forward_report.py"] + list(argv)
        with contextlib.redirect_stdout(buf):
            rc = R.main()
    finally:
        # 先还原全局，再做快照/清理：快照要读目录，若目录不可读（被外部清理等），
        # 还原绝不能因此被跳过，否则桩会泄漏到后续用例。
        R.REAL, R.SCHED, R.CAL = saved_real, saved_sched, saved_cal
        if saved_empty is not None:
            R.EMPTY_DIR = saved_empty
        R._today, R.time = saved_today, saved_time
        R.QC.send_lark_card = saved_send
        sys.argv = saved_argv
        if saved_src_tag is None:
            os.environ.pop("LARK_SRC_TAG", None)
        else:
            os.environ["LARK_SRC_TAG"] = saved_src_tag
        try:
            for name in os.listdir(sched):
                path = os.path.join(sched, name)
                if os.path.isfile(path):
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        sched_files[name] = f.read()
        except Exception:
            pass
        shutil.rmtree(root, ignore_errors=True)
    return rc, buf.getvalue(), pushed, sched_files


def _card_body(pushed):
    if not pushed:
        return ""
    return pushed[0]["body"]["elements"][0]["elements"][0]["content"]


def _card_subtitle(pushed):
    if not pushed:
        return ""
    return pushed[0]["header"]["subtitle"]["content"]


def main():
    d = "2026-10-30"
    fs = R.parse_forward_stats(R._read(os.path.join(R.REAL, "forward_stats_20261030.md")))
    ok("fs.filled", fs["filled"] == 224, str(fs.get("filled")))
    ok("fs.pending", fs["pending"] == 12, str(fs.get("pending")))
    ok("fs.total", fs["total"] == 236, str(fs.get("total")))
    ok("fs.hold", fs["hold"] == 10, str(fs.get("hold")))
    ok("fs.all.excess", near(fs["rows"]["all"]["excess"], -0.108), str(fs["rows"]["all"]["excess"]))
    ok("fs.all.t", near(fs["rows"]["all"]["t"], -0.17), str(fs["rows"]["all"]["t"]))
    ok("fs.top3.n", fs["rows"]["top3"]["n"] == 91, str(fs["rows"]["top3"]["n"]))

    ex = R.parse_exit(R._read(os.path.join(R.REAL, "paper_forward_exit_2026-10-30.md")))
    ok("ex.due", ex["due"] == 91, str(ex.get("due")))
    ok("ex.not_due", ex["not_due"] == 10, str(ex.get("not_due")))
    ok("ex.total", ex["total"] == 101, str(ex.get("total")))
    live = ex["rules"].get("实盘口径:-7%+8%追盈+15%")
    fixed = ex["rules"].get("固定-7%/+15%(回测原口径)")
    ok("ex.live_rule", live is not None and near(live["mean"], -1.419),
       str(live))
    ok("ex.fixed_rule", fixed is not None and near(fixed["mean"], -1.662),
       str(fixed))
    ok("ex.verdict", "维持现规则" in ex["verdict"], ex["verdict"][:40])

    sh = R.parse_shadow(R._read(os.path.join(R.REAL, "paper_shadow_b21_20261030.md")))
    ok("sh.forward", sh["forward"] == 0, str(sh.get("forward")))
    ok("sh.backfill", sh["backfill"] == 102, str(sh.get("backfill")))
    ok("sh.asof", sh["asof"] == "20261029", str(sh.get("asof")))
    ok("sh.ret10", near(sh["all"]["ret10"], 0.60), str(sh["all"].get("ret10")))
    ok("sh.win15", near(sh["all"]["win15"], 57), str(sh["all"].get("win15")))
    ok("sh.name_hit", sh.get("name_hit") == 0 and sh.get("name_all") == 66,
       "%s/%s" % (sh.get("name_hit"), sh.get("name_all")))

    mark = R.load_downgrade()
    ok("dg.G2", mark and mark["G2"]["frozen"] is False)
    ok("dg.V13", mark and mark["V1.3"]["frozen"] is True)
    ok("dg.ENS", mark and mark["ENS"]["frozen"] is True)

    body = R.build_body(fs, ex, sh, mark, d, [], [])
    for sec in ("① 43f", "② 21f", "③ 出场规则", "④ 纸面自动降级闸"):
        ok("body.section %s" % sec, sec in body)
    ok("body.no_None", "None" not in body)
    ok("body.frozen_flag", "冻结" in body)

    card = R.build_card("P16 纸面前向日报", "2026-10-31 · 数据日 2026-10-30", body, "warn")
    ok("card.schema", card.get("schema") == "2.0")
    ok("card.template", card["header"]["template"] == "orange")
    ok("card.body", card["body"]["elements"][0]["elements"][0]["content"] == body)

    ok("select_date.explicit", R.select_date("20261030", 0)[0] == d)
    latest, warns = R.select_date("", 0)
    ok("select_date.latest", latest is not None and len(latest) == 10, str(latest))

    ok("calendar.latest", R.latest_trade_date("2026-10-30") == "2026-10-30",
       R.latest_trade_date("2026-10-30"))
    ok("calendar.prev", R.prev_trade_date("2026-10-30") == "2026-10-29",
       R.prev_trade_date("2026-10-30"))
    ok("calendar.sessions", R.count_sessions("2026-10-23", "2026-10-30") == 5,
       str(R.count_sessions("2026-10-23", "2026-10-30")))
    ok("csv.max_date", R.csv_max_date(os.path.join(R.REAL, "paper_forward_live.csv")) == "2026-10-23",
       R.csv_max_date(os.path.join(R.REAL, "paper_forward_live.csv")))
    stale_body = R.build_body(fs, ex, sh, mark, d,
                              ["纸面前向候选停在 2026-10-23，最近交易日 2026-10-30，滞后 5 个交易日"],
                              [])
    ok("body.stale_warning", "滞后 5 个交易日" in stale_body)
    ok("body.cand_cutoff", "候选截止 2026-10-23" in stale_body)

    # 不存在的日期 → 无报告，退出 4，且不推送
    r = subprocess.run([sys.executable, os.path.join(HERE, "p16_paper_forward_report.py"),
                        "--date", "20990101", "--no-send"],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    ok("missing.date_rc4", r.returncode == 4, "rc=%s" % r.returncode)

    # ---------------------------------------------------------------- rc=2 fail-loud
    orig = (R.REAL, R.SCHED, R.CAL)
    orig_send = R.QC.send_lark_card
    orig_today, orig_time = R._today, R.time
    orig_argv = list(sys.argv)
    orig_src_tag = os.environ.get("LARK_SRC_TAG")

    # 对照组：夹具全绿 → rc=0、推 1 张、正文无降级提示（防「什么都报 2」的假绿）
    rc, out, pushed, sched_files = _run_isolated(
        [], _valid_files(), [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    ok("rc2.control_rc0", rc == 0, "rc=%s" % rc)
    ok("rc2.control_pushed_once", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.control_body_clean", "⚠" not in _card_body(pushed))
    ok("rc2.control_all_sections",
       all(m in _card_body(pushed) for m in _SECTION_MARKERS),
       str([m for m in _SECTION_MARKERS if m not in _card_body(pushed)]))
    ok("rc2.control_body_dumped",
       "p16_paper_forward_%s.md" % FIX_COMPACT in sched_files, str(sorted(sched_files)))

    # ① forward_stats 关键字段被破坏（统计表整段缺失）→ rc=2 且仍推卡
    files = _valid_files()
    files["forward_stats_%s.md" % FIX_COMPACT] = (
        "# g2 前向纸面验证统计 · 2026-10-30 16:55\n\n（统计表缺失）\n")
    rc, out, pushed, sched_files = _run_isolated(
        ["--date", FIX_COMPACT], files, [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.fs_broken_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.fs_broken_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.fs_broken_hint", "forward_stats 字段解析失败" in body)
    # 坏的是 ① 臂：其余三段必须仍在、① 的统计行必须缺席（「正文非空」恒真，不能用）
    ok("rc2.fs_broken_sections_kept",
       all(m in body for m in _SECTION_MARKERS[1:]),
       str([m for m in _SECTION_MARKERS[1:] if m not in body]))
    ok("rc2.fs_broken_all_row_gone", "- 全部：" not in body)
    ok("rc2.fs_broken_dumped_body",
       "forward_stats 字段解析失败" in sched_files.get(
           "p16_paper_forward_%s.md" % FIX_COMPACT, ""))

    # ② 出场规则报告只剩标题（必需小节被删）→ rc=2
    files = _valid_files()
    files["paper_forward_exit_%s.md" % FIX_DATE] = (
        "# P16 出场规则前向验证（paper_forward_exit）· 2026-10-30 16:55\n")
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files, [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.exit_broken_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.exit_broken_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.exit_broken_hint", "出场规则前向字段解析失败" in body)

    # ③ 影子臂数字被改成非数字 → rc=2
    files = _valid_files()
    files["paper_shadow_b21_%s.md" % FIX_COMPACT] = _fx_shadow().replace(
        "ret10 均值 +0.60%", "ret10 均值 N/A")
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files, [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.shadow_broken_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.shadow_broken_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.shadow_broken_hint", "21f 影子臂字段解析失败" in body)

    # ④ 降级闸 JSON 损坏 → rc=2
    files = _valid_files()
    files["paper_forward_downgrade.json"] = "{not-json"
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files, [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.mark_broken_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.mark_broken_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.mark_broken_hint", "降级闸标记缺失或损坏" in body)

    # ⑤ 当日出场报告缺失 → 回退上一份，仍推卡且 rc=2
    files = _valid_files()
    del files["paper_forward_exit_%s.md" % FIX_DATE]
    files["paper_forward_exit_%s.md" % FIX_PREV] = _fx_exit()
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files, [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.exit_fallback_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.exit_fallback_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.exit_fallback_hint", "出场规则前向用 2026-10-29 的报告（当日缺失）" in body)

    # ⑤b 候选断更（warnings 分支，L471）→ 仍推卡且 rc=2
    # 日历故意多放一个晚于 expected 的交易日（11-02）：实现若漏掉 upto 上界，
    # 会把 10-30/11-02 也算进滞后天数，断言「滞后 1」才有判别力。
    files = _valid_files()
    files["paper_forward_live.csv"] = "date,source\n2026-10-23,forward\n"
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files,
        [FIX_PREV, FIX_DATE, "2026-11-02"], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.cand_lag_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.cand_lag_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.cand_lag_hint", "纸面前向候选停在 2026-10-23" in body)
    ok("rc2.cand_lag_sessions", "滞后 1 个交易日" in body)

    # ⑤b2 候选落后 + 上一交易日有空仓留痕 ⇒ 措辞改为「G2 空仓至 …（非生成链断更）」
    # 2026-11-25 立：G2 连续空仓（红线全池不通过）不落候选 CSV，下游必须能区分
    # 「扫过了没票」与「根本没扫」，否则每天误报断更。
    files = _valid_files()
    files["paper_forward_live.csv"] = "date,source\n2026-10-23,forward\n"
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files,
        [FIX_PREV, FIX_DATE, "2026-11-02"], datetime.date(2026, 10, 30),
        empty_markers=["20261029"])
    body = _card_body(pushed)
    ok("rc2.empty_marker_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.empty_marker_hint", "G2 空仓至 2026-10-29" in body, body[-300:])
    ok("rc2.empty_marker_not_break", "非生成链断更" in body)
    ok("rc2.empty_marker_no_stale_warn", "纸面前向候选停在" not in body)
    # 设计内滞后仍须如实报出，不能被「合法空仓」抹掉
    ok("rc2.empty_marker_keeps_lag", "滞后 1 个交易日" in body)

    # ⑤b3 留痕早于应到交易日 ⇒ 不能消歧，保持原断更告警
    files = _valid_files()
    files["paper_forward_live.csv"] = "date,source\n2026-10-23,forward\n"
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files,
        [FIX_PREV, FIX_DATE, "2026-11-02"], datetime.date(2026, 10, 30),
        empty_markers=["20261022"])
    body = _card_body(pushed)
    ok("rc2.empty_old_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.empty_old_keeps_stale_warn", "纸面前向候选停在 2026-10-23" in body, body[-300:])
    ok("rc2.empty_old_no_empty_claim", "G2 空仓至" not in body)

    # ⑤b4 scanned=false 的留痕（当天根本没扫）⇒ 不能当成合法空仓，保持断更告警
    files = _valid_files()
    files["paper_forward_live.csv"] = "date,source\n2026-10-23,forward\n"
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files,
        [FIX_PREV, FIX_DATE, "2026-11-02"], datetime.date(2026, 10, 30),
        unscanned_markers=["20261029"])
    body = _card_body(pushed)
    ok("rc2.empty_skip_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.empty_skip_no_claim", "G2 空仓至" not in body, body[-300:])
    ok("rc2.empty_skip_keeps_stale_warn", "纸面前向候选停在 2026-10-23" in body, body[-300:])

    # ⑤c 出场报告整份缺失（无任何历史可回退，impl:477）→ rc=2 且仍推卡
    files = _valid_files()
    del files["paper_forward_exit_%s.md" % FIX_DATE]
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files, [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.exit_missing_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.exit_missing_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.exit_missing_hint", "出场规则前向报告缺失" in body)
    # 与 ⑤（回退）区分：这里不能出现「用 X 的报告（当日缺失）」
    ok("rc2.exit_missing_not_fallback", "（当日缺失）" not in body)

    # ⑤d 影子臂整份缺失（impl:486）→ rc=2 且仍推卡
    files = _valid_files()
    del files["paper_shadow_b21_%s.md" % FIX_COMPACT]
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files, [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.shadow_missing_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.shadow_missing_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.shadow_missing_hint", "21f 影子臂报告缺失" in body)

    # ⑤e 影子臂当日缺失 → 回退上一份（impl:488）
    files = _valid_files()
    del files["paper_shadow_b21_%s.md" % FIX_COMPACT]
    files["paper_shadow_b21_%s.md" % FIX_PREV_COMPACT] = _fx_shadow()
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], files, [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    body = _card_body(pushed)
    ok("rc2.shadow_fallback_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.shadow_fallback_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("rc2.shadow_fallback_hint",
       "21f 影子臂用 %s 的报告（当日缺失）" % FIX_PREV_COMPACT in body, body[:120])

    # ⑥ --no-send 下 rc=2：不推卡，但正文与卡片 JSON 仍要打印出来
    files = _valid_files()
    files["forward_stats_%s.md" % FIX_COMPACT] = (
        "# g2 前向纸面验证统计 · 2026-10-30 16:55\n\n（统计表缺失）\n")
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT, "--no-send"], files,
        [FIX_PREV, FIX_DATE], datetime.date(2026, 10, 30))
    ok("rc2.nosend_rc", rc == 2, "rc=%s" % rc)
    ok("rc2.nosend_not_pushed", len(pushed) == 0, "pushed=%d" % len(pushed))
    ok("rc2.nosend_body_printed", "forward_stats 字段解析失败" in out)
    ok("rc2.nosend_card_json", '"schema": "2.0"' in out)

    # ⑦ --wait-min 超时 + 当天始终没有报告 → rc=4、不推卡
    today_next = datetime.date(2026, 11, 2)
    clock = _Clock()
    rc, out, pushed, _ = _run_isolated(
        ["--wait-min", "1"], {}, [FIX_DATE, "2026-11-02"], today_next, clock=clock)
    ok("wait.timeout_noreport_rc4", rc == 4, "rc=%s" % rc)
    ok("wait.timeout_noreport_not_pushed", len(pushed) == 0, "pushed=%d" % len(pushed))
    ok("wait.timeout_noreport_msg", "无任何 forward_stats 报告，未推送" in out)
    ok("wait.timeout_waited_60s", clock.now == 1060.0, "now=%s" % clock.now)

    # ⑧ --wait-min 超时 + 有旧报告 → 回退旧数据，推卡且 rc=2
    clock = _Clock()
    rc, out, pushed, _ = _run_isolated(
        ["--wait-min", "1"], _valid_files(), [FIX_DATE, "2026-11-02"],
        today_next, clock=clock)
    body = _card_body(pushed)
    ok("wait.timeout_stale_rc2", rc == 2, "rc=%s" % rc)
    ok("wait.timeout_stale_pushed", len(pushed) == 1, "pushed=%d" % len(pushed))
    ok("wait.timeout_stale_warn", "未落盘（管道可能失败）" in body)
    ok("wait.timeout_stale_fallback_date", "数据日 2026-10-30" in _card_subtitle(pushed))
    ok("wait.timeout_stale_waited_60s", clock.now == 1060.0, "now=%s" % clock.now)

    # ⑨ 推送失败 → rc=3（同时证明推送桩确实被调用，避免「未推卡」断言恒真）
    rc, out, pushed, _ = _run_isolated(
        ["--date", FIX_COMPACT], _valid_files(), [FIX_PREV, FIX_DATE],
        datetime.date(2026, 10, 30), send_ok=False)
    ok("rc3.send_fail_rc", rc == 3, "rc=%s" % rc)
    ok("rc3.send_fail_attempted", len(pushed) == 1, "pushed=%d" % len(pushed))

    # ⑩ 隔离收尾：模块级常量、时钟、argv、推送函数、环境变量必须全部还原
    ok("isolation.restored", (R.REAL, R.SCHED, R.CAL) == orig)
    ok("isolation.send_restored", R.QC.send_lark_card is orig_send)
    ok("isolation.clock_restored", (R._today, R.time) == (orig_today, orig_time))
    ok("isolation.argv_restored", sys.argv == orig_argv)
    ok("isolation.env_restored", os.environ.get("LARK_SRC_TAG") == orig_src_tag)

    print("\n%d passed, %d failed" % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
