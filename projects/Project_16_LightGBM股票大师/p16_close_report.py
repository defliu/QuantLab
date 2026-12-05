# coding: utf-8
"""P16 盘后复盘（2026-10-29 重写，替代 DE 版「盘后持仓复盘」）。

与午间版同一口径（见 p16_midday_report.py 的说明）：**只报可验证事实**，
不再由 LLM 读文件桥 cfg 账本 / `heart_*.json` / 旧快照拼结论。

盘后额外多一节「对账」（2026-11-03 活口径改版，T-20261103-005）：G2 读当天
`reconcile_g2.py` 产物（Qoder 15:45 G2 日终对账）；V1.3 读 hub `/report/v13`
账本 `data/qmt_trade_log.csv` 的当日行数——**不再读** xtquant 死通道的
`reconcile_<D>.json` / `sync_deals_<D>.json`（reconcile_xt.py / sync_intraday_deals.py
自 10-29 起每天只写 connected:false 垃圾，两条任务已于 2026-11-03 停用）；
ENS 已于 2026-10-30 搁置，不对账。

产物：data/schedules/p16_close_<date>.md + 飞书卡（LARK_SRC_TAG=[QD]）。
退出码：0 正常（含停机开关跳过） / 2 推送失败。

★ 2026-11-11（T-20261111-003 A 方案）：曾把【经营指标】段并入本卡正文。
★ 2026-12-01（T-20261201-003）：经营指标已拆回**独立卡**（16:55 工作日单独推，
`push_strategy_metrics_card.py` + `Quant_P16_Metrics_Card`）。本卡不再含经营指标段，
只管计划/成交/对账/持仓/运行态，两张卡字段不重复。`_metrics_section_lines()` 保留
仅供工具/历史参考，main() 不再调用。
"""
from __future__ import print_function

import io
import json
import os
import subprocess
import sys
import time
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import is_trade_day as ITD            # noqa: E402
import p16_midday_report as M         # noqa: E402  复用端口/计划/日志解析

D = time.strftime("%Y%m%d")
SCHED = os.path.join(HERE, "data", "schedules")
REAL = os.path.join(HERE, "data", "real")

RECONCILE = [
    # ★ 2026-11-03（T-20261103-005 D）砍掉三条死口径源：
    #   · ENS：2026-10-30 拍板搁置，不对账；
    #   · V13 的 data/reconcile/reconcile_<D>.json：reconcile_xt.py（xtquant 死通道）
    #     写的 list[2] connected:false 垃圾，15:50 任务已停用，V13 改读 hub 账本（见下）；
    #   · 同步成交 sync_deals_<D>.json：sync_intraday_deals.py 同为 xtquant 死通道，
    #     09:00 任务已停用；G2 成交回写由 hub /report → g2_trade_log.csv 承担，
    #     已被 G2 reconcile 活口径覆盖。
    ("G2", os.path.join(HERE, "data", "reconcile_g2", "reconcile_g2_%s.json" % D)),
]

# V1.3 hub 账本：执行壳成交经 hub /report/v13 落 data/qmt_trade_log.csv（v13 列序）
V13_LEDGER = os.path.join(HERE, "data", "qmt_trade_log.csv")

# 当日夜间链产物：deploy.tag 是当日构建（BUILD_TAG）。运行态 TAG 只和「盘上」比会
# 把「盘上=运行=上个月」判成 OK，故这里再取当日构建做第三列对照（只提示，不部署）。
NIGHTLY_LATEST = os.path.join(HERE, "results", "qmt_nightly", "latest.json")


def _today_build_tag():
    """当日夜间链构建 TAG。返回 (tag, model, 原因)；不可用返回 (None, "", 原因)。

    只认 `results/qmt_nightly/latest.json` 的 `deploy.tag`（本轮重启后回读的期望
    BUILD_TAG），且必须是 `deploy.result=PASS` 的非演练记录——`REHEARSAL_*` /
    `dry_run=true` 不算构建成功（AGENTS §6）。
    """
    if not os.path.exists(NIGHTLY_LATEST):
        return None, "", "当日构建记录缺失"
    try:
        data = json.load(io.open(NIGHTLY_LATEST, encoding="utf-8"))
    except Exception as e:
        return None, "", "构建记录读取失败: %s" % str(e)[:60]
    dep = data.get("deploy") or {}
    tag = (dep.get("tag") or "").strip()
    if not tag:
        return None, "", "构建记录无 deploy.tag"
    if str(dep.get("result") or "").upper() != "PASS":
        return None, "", "构建 deploy.result=%s（非 PASS）" % (dep.get("result") or "-")
    if dep.get("dry_run") or data.get("dry_run"):
        return None, "", "构建为演练（dry_run），不算当日构建"
    return tag, (dep.get("model") or "").strip(), ""


def _tag_vs_build_line(running, build_tag):
    """TAG 段第三列文案。返回 (文案, 是否 stale)；只提示，不改 problems。

    ★ 2026-12-01 二轮修正：只比「运行 TAG == 当日构建 TAG」会把**当天更晚部署**的
      沙箱壳误标 STALE（如 SBX 09:40 部署的 `20261201-094043` vs 夜间链 07:33
      构建的 `20261201-073314`，完全正常）。改按 TAG 的日期部分（`-` 前 8 位）比较：
        - 日期相同（TAG 不同）→ 同日构建，正常，不标 STALE；
        - 运行日期晚于构建日期 → 运行更新，正常；
        - 运行日期**早于**构建日期 → `[STALE]`（如 20261117 vs 20261201）。
      日期部分解析不出来时退回「全等比较」并标 `[STALE]`，宁可提示不可静默放过。
    """
    if not build_tag:
        return "vs 当日构建 未知", False
    run = (running or "").strip()
    if not run:
        return "vs 当日构建 %s（运行 TAG 未取到）" % build_tag, False
    if run == build_tag:
        return "vs 当日构建 %s ✔" % build_tag, False
    run_day, build_day = _tag_date_part(run), _tag_date_part(build_tag)
    if run_day and build_day:
        if run_day > build_day:
            return "运行 %s 晚于当日构建 %s（运行更新）" % (run, build_tag), False
        if run_day == build_day:
            return "同日构建 %s（运行 %s）" % (build_tag, run), False
    return "[STALE] 运行 %s / 当日构建 %s" % (run, build_tag), True


def _tag_date_part(tag):
    """从 `YYYYmmdd-HHMMSS` 取日期部分；格式不符返回空串（调用方据此退回全等比较）。"""
    head = (tag or "").strip().split("-", 1)[0]
    return head if len(head) == 8 and head.isdigit() else ""


def _split_reject(evts, plan_mtime):
    """把 REJECT 拆成「计划落盘前等待」与「落盘后取信号失败」。

    ★ 2026-12-01：执行壳在计划文件落盘前会按设计每 ~60s 打
      `[P16SIG][EXEC] REJECT fetch: fetch_error:HTTP Error 404`（hub 无计划即 404）。
      旧卡片把全部 REJECT 渲染成「取信号失败 N」，读起来像故障，实际是设计内等待。
    判定：kind==REJECT、正文含 404、且事件时间 <= 计划文件 mtime 才算等待；
    计划文件缺失（plan_mtime 为空）时无法区分，全部按失败计并留痕。

    返回 (pre_wait, real_fail, kept_evts)；kept_evts 已剔除**全部** REJECT
    （等待与失败都由本函数计数，渲染改用 real_fail），供后续 _summarize_events
    使用——避免 counts["REJECT"] 与 real_fail 两套口径并存漂移。
    """
    pre_wait = 0
    real_fail = 0
    kept = []
    cut = (plan_mtime or "").strip()
    for e in evts:
        kind, rest, ts = e[0], e[1], e[2]
        if kind == "REJECT":
            # 404 且发生在计划落盘前 ⇒ 设计内等待；其余 REJECT（含落盘后 404、
            # schema/日期/字段校验失败）一律算取信号失败。
            if "404" in (rest or "") and cut and (ts or "")[:19] and (ts or "")[:19] <= cut:
                pre_wait += 1
            else:
                real_fail += 1
            continue
        kept.append(e)
    return pre_wait, real_fail, kept


def _plan_mtime(plan_path):
    """计划文件 mtime → 'YYYY-MM-DD HH:MM:SS'；文件缺失返回空串。"""
    try:
        if plan_path and os.path.exists(plan_path):
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(plan_path)))
    except Exception:
        pass
    return ""


def _last_artifact_date(dirpath):
    """该目录下最近一个 YYYYMMDD 命名的产物日期；无则返回 None。"""
    import glob
    import re as _re
    if not os.path.isdir(dirpath):
        return None
    ds = []
    for f in glob.glob(os.path.join(dirpath, "*")):
        m = _re.search(r"(20\d{6})", os.path.basename(f))
        if m:
            ds.append(m.group(1))
    return max(ds) if ds else None


def _natural_days_between(d1, d2):
    """d1→d2 之间的**自然日**数（不是交易日数）。

    ★ CC 复核 §4.6：原名 `_trading_days_between` 名实不符——实现只做日期差，
    不查交易日历。20261022→20261030 渲染成「已断 8 天」，实际是 6 个交易日。
    改名 + 文案统一写「自然日」，避免下一个读代码的人误以为它在数交易日。
    真要数交易日就调 is_trade_day，但这里刻意不查：断档提醒宁可按自然日粗算也不静默。
    """
    try:
        a = datetime.strptime(d1, "%Y%m%d")
        b = datetime.strptime(d2, "%Y%m%d")
        return max(0, (b - a).days)
    except Exception:
        return 0


def _reconcile_line(name, path):
    """渲染一条对账产物。返回 (文本, 是否异常)。

    ★ 2026-10-30 审计 §3.1/§3.5（P0）：旧实现把两类**失败**渲染成了正常产出：
      · `data/reconcile/reconcile_<date>.json` 是 `list[2]`，两条元素都是
        `{"connected": false, "error": "连接 miniQMT 失败 rc=-1"}`，
        旧实现走 `isinstance(d, list) → "同步 %d 条"`，读成「同步 2 条」（实际是 2 条连接失败）；
      · 产物缺失时只写「产物缺失」，不区分「今天没跑」与「已经断了一周」
        （ENS 实测已断 6 个交易日，每天一行「产物缺失」看起来像单日偶发）。
    """
    if not os.path.exists(path):
        last = _last_artifact_date(os.path.dirname(path))
        if last:
            gap = _natural_days_between(last, D)
            return ("  %s：✘ 产物缺失（最近产物 %s，已断 %d 个自然日）" % (name, last, gap), True)
        return ("  %s：✘ 产物缺失（目录内无任何历史产物）" % name, True)
    try:
        d = json.load(io.open(path, encoding="utf-8"))
    except Exception as e:
        return ("  %s：✘ 读取失败 %s" % (name, str(e)[:60]), True)

    # 列表形态（reconcile / sync_deals 的多策略返回）：先看有没有连接失败
    if isinstance(d, list):
        if not d:
            return ("  %s：✘ 空产物（0 条记录，未实际执行）" % name, True)
        bad = [x for x in d if isinstance(x, dict) and x.get("connected") is False]
        if bad:
            errs = []
            for x in bad:
                errs.append("%s: %s" % (x.get("strategy") or "?", str(x.get("error") or "")[:60]))
            return ("  %s：✘ 连接失败 %d/%d（%s）" % (name, len(bad), len(d), " | ".join(errs)), True)
        return ("  %s：✔ 同步 %d 条" % (name, len(d)), False)

    if d.get("connected") is False:
        return ("  %s：✘ 连接失败（%s）" % (name, str(d.get("error") or "")[:80]), True)

    issues = d.get("issues") or []
    pending = d.get("pending") or []
    orphans = d.get("orphans") or []
    # ★ 2026-11-04（盘后报告口径修正）：`reconcile_g2.py` 已于今日修复「QMT position
    #   的 vol=0 清仓残留行不再判孤儿」（c3d0949），但 15:45 的对账产物可能仍是修复前
    #   生成的**陈旧 json**，里面还留着「孤儿持仓: xxx 账户 0 股…」。报告层做兼容：
    #   vol<=0 的孤儿条目与其 issues 行都不计入（不是真有孤儿），并注明产物时间。
    #   不改产物本身，也不猜空仓——真有量(vol>0)的孤儿照常报。
    stale_zero_orphans = [o for o in orphans
                          if isinstance(o, dict) and int(o.get("vol") or 0) <= 0]
    if stale_zero_orphans:
        zero_codes = set(o.get("code") for o in stale_zero_orphans)
        orphans = [o for o in orphans if not (
            isinstance(o, dict) and int(o.get("vol") or 0) <= 0)]
        issues = [x for x in issues if not (
            "孤儿持仓" in str(x) and "账户 0 股" in str(x)
            and any(c and c in str(x) for c in zero_codes))]
    gen_at = str(d.get("generated_at") or "")
    # ★ 2026-10-30 CC 复核 §4.2：`source_unavailable` 必须**接进渲染**，不能只写不读。
    #   它是产物里明确的「当日快照文件不存在」标记，比 `empty_all` 启发式更准——
    #   后者会把「文件在、positions 真空仓」也误判成「数据源不可读」。
    source_unavail = d.get("source_unavailable")
    empty_all = (not (d.get("fills") or []) and not (d.get("ledger") or {})
                 and not (d.get("account_positions") or {}))
    if source_unavail is True:
        txt = ("  %s：⚠ 数据源不可用（当日快照文件不存在）——本次对账未覆盖成交/持仓"
               "（成交 %s ｜ pending %d ｜ 孤儿 %d ｜ issues %d）"
               % (name, d.get("fills_total", "?"), len(pending), len(orphans), len(issues)))
        return (txt, True)
    if d.get("snapshot_missing") or empty_all:
        txt = ("  %s：⚠ 未做差额判定（成交 %s ｜ pending %d ｜ 孤儿 %d ｜ issues %d）"
               % (name, d.get("fills_total", "?"), len(pending), len(orphans), len(issues)))
        if d.get("snapshot_missing"):
            txt += " ※账户快照缺失"
        if empty_all:
            txt += " ※成交/账本/持仓三者全空"
        return (txt, True)

    suffix = ("（" + "; ".join(str(x)[:40] for x in issues[:3]) + "）") if issues else ""
    if gen_at:
        suffix += " ｜产物 %s" % gen_at
    if stale_zero_orphans:
        suffix += "（已忽略 %d 条 vol=0 清仓残留孤儿，修复后产物不再产生）" % len(stale_zero_orphans)
    return ("  %s：成交 %s ｜ pending %d ｜ 孤儿 %d ｜ issues %d%s" % (
        name, d.get("fills_total", "?"), len(pending), len(orphans), len(issues),
        suffix), bool(issues))


def _v13_ledger_line():
    """V1.3 对账行（2026-11-03 活口径，T-20261103-005 D）。返回 (文本, 是否异常)。

    旧实现读 data/reconcile/reconcile_<D>.json——那是已死的 xtquant 通道
    （reconcile_xt.py，15:50 任务已停用）写的 list[2] connected:false 垃圾。
    V1.3 现走执行壳 + hub /report/v13，成交由 hub 落 V13_LEDGER（v13 列序），
    故本行改报「hub 账本当日行数」。
    ⚠️ 口径边界：行数=0 无法区分「当日计划本就 0 腿」与「/report 链断了」——
    计划腿 vs ORDER/FILL 的对齐在【计划 vs 成交】节已有独立判定，这里不重复
    报警（否则 V13 常态空仓日天天进 problems）；差额级对账目前只有 G2 有
    （reconcile_g2.py 活口径），V1.3 持仓以执行壳 POS 自报与 hold_dates 为准。
    """
    if not os.path.exists(V13_LEDGER):
        return ("  V1.3：✘ hub 账本缺失（%s 不存在）" % os.path.basename(V13_LEDGER), True)
    n = buy = sell = 0
    try:
        # ★ 2026-11-04（盘后报告持仓/对账口径修正）：账本 time 列是
        #   `2026-11-04 09:46:11`（带连字符），而 D 是 `20261104`。
        #   旧实现 `parts[0].startswith(D)` 永远不匹配 ⇒ 当日 2 笔 BUY 恒读成 0 行，
        #   报告天天显示「V1.3 hub 账本当日 0 行」并吊一句「需查 /report 链」。
        #   用去连字符后前 8 位比较，两种写法都认。
        import csv as _csv
        with io.open(V13_LEDGER, encoding="utf-8-sig", errors="replace", newline="") as f:
            for r in _csv.DictReader(f):
                t = (r.get("time") or "").strip().replace("-", "")
                if not t.startswith(D):
                    continue
                n += 1
                side = (r.get("side") or "").strip().upper()
                if side == "BUY":
                    buy += 1
                elif side == "SELL":
                    sell += 1
    except Exception as e:
        return ("  V1.3：✘ hub 账本读取失败 %s" % str(e)[:60], True)
    txt = "  V1.3：hub 账本当日 %d 行（BUY %d / SELL %d）" % (n, buy, sell)
    if n == 0:
        txt += " ※若当日计划有腿而账本 0 行，需查执行壳 /report 链"
    return (txt, False)


def _metrics_section_lines():
    """【经营指标】段：把经营指标卡的资金/收益口径并进盘后复盘正文。

    ★★ 2026-12-01（T-20261201-003）：**已迁出，main() 不再调用本函数。**
    经营指标已恢复为独立卡（`push_strategy_metrics_card.py`，16:55 工作日
    `Quant_P16_Metrics_Card`）。本卡只管计划/成交/对账/持仓/运行态，两张卡
    字段不重复。保留本函数仅供工具/历史参考，禁止再在 main() 里调用。

    ★ 2026-11-11（T-20261111-003 A 方案）：诚哥要的是「经营指标数据回来」，
    不是「再推一张卡」。故这里只产出正文的文本行，由 main() 拼进唯一的
    盘后复盘卡（push_alert_card.py --body-file），不新增飞书消息、不新建/恢复
    定时任务、不恢复独立「各策略经营指标 ·」旧卡（策略层 A-盘后旧卡仍静默之）。

    单一事实源：复用 push_strategy_metrics_card.collect_strategies + 同一套
    metrics_text_lines 口径；绝不另写一套读文件/算资金池的逻辑。

    只读护栏：显式传当日留档 QAM.load(D)（不现采 xtquant、不写留档），留档
    缺失就传 {} 让各 loader 回退旧文件源；整段 try/except，经营指标取数失败
    只留一行 WARN，绝不拖垮盘后复盘主卡（计划/成交/对账/持仓/运行态照常出）。
    返回 list[str]（含节标题与末尾空行），任一步异常也返回可渲染的兜底行。
    """
    lines = ["【经营指标】（已迁出至独立卡 16:55，本卡不再渲染）"]
    try:
        import push_strategy_metrics_card as PM
        try:
            m = PM.QAM.load(D) or {}
        except Exception:
            m = {}
        # 只读当日账户留档/旧文件源，asof 明写：避免把陈旧归档当成 16:50 现采数据。
        # ★ 2026-11-12 方案2：现役两个执行壳的资金池/浮动改由各自真实账本反推
        #   （G2=g2_trade_log.csv、V1.3=qmt_trade_log.csv），不再是 capital 文件口径；
        #   留档只补充 build/心跳/成交等日志派生字段，且只用于现役执行壳。
        gen = (m.get("generated_at") or "") if isinstance(m, dict) else ""
        gen_day = gen[:10].replace("-", "")   # "2026-11-11 16:41:42" -> "20261111"
        if gen_day == D:
            lines.append("  数据源：当日账户留档 %s（现役执行壳资金池由各自账本反推）" % gen)
        else:
            lines.append("  数据源：旧文件源（当日账户留档缺失或非当日%s，现役执行壳资金池由各自账本反推，留档仅补日志派生字段）"
                         % (("，最近 %s" % gen) if gen else ""))
        strategies = PM.collect_strategies(D, m)
        lines.extend(PM.metrics_text_lines(strategies))
    except Exception as e:
        lines.append("  [WARN] 经营指标取数失败（不影响本卡其余复盘段）：%s" % (str(e)[:100],))
    lines.append("")
    return lines


def main():
    # 停机开关（AGENTS 硬规则：编辑被计划任务调用的脚本前先落开关）。
    # 本任务 Quant_P16_DE_Report_Close 直接跑本 .py（无 ps1 包装），护栏落在这里：
    # data/schedules/p16_close_report_off 存在即整轮跳过（退 0，不推卡、不写档）。
    off_switch = os.path.join(SCHED, "p16_close_report_off")
    if os.path.exists(off_switch):
        print("[CLOSE] 停机开关存在（%s）——本轮跳过" % off_switch)
        return 0
    no_push = "--no-push" in sys.argv
    try:
        _cal = ITD.load_calendar()
        r = ITD.is_trade_day(datetime.now().date(), _cal)
        is_td = bool(r.get("is_trade_day")) if isinstance(r, dict) else bool(r)
    except Exception:
        is_td = True
    if not is_td:
        print("[CLOSE] 非交易日，跳过")
        return 0

    hh = time.strftime("%H%M")
    lines = ["P16 盘后复盘 %s %s" % (D, time.strftime("%H:%M")), ""]
    if hh > "1510":
        lines.append("【hub】尾盘后已停（正常）")
    elif M._port_open(M.HUB_PORT):
        health = M._hub_health(M.HUB_PORT)
        if health is None:
            lines.append("【hub】%d 在听但 /health 无响应" % M.HUB_PORT)
        else:
            lines.append("【hub】%d " % M.HUB_PORT + " / ".join(
                "%s%s" % (k, "✔" if health[k][0] else "✘") for k in sorted(health.keys())))
    else:
        lines.append("【hub】%d ✘ 未监听" % M.HUB_PORT)
    lines.append("")

    # ★ 2026-12-01（T-20261201-003）：经营指标已迁出本卡，改由独立卡 16:55 推送
    #   （push_strategy_metrics_card.py + Quant_P16_Metrics_Card）。本卡只保留
    #   计划/成交/对账/持仓/运行态，禁止再调用 _metrics_section_lines()。

    problems = []
    _to_seen = set()   # 同客户端两壳共用日志，超时按客户端去重
    for name, plan_path, log_dir, route_key, model, dry in M.SHELLS:
        _dialect = M.SHELL_DIALECT.get(model, "p16sig")
        plan = M._load_plan(plan_path)
        # 只统计到 15:10 为止：hub 15:10 定时停，之后执行壳的 fetch 失败/窗口外 SKIP
        # 是设计行为，不该算进当日故障口径。
        # ★ `_scan_log` 已按归属态给**每条事件**配上真实时间戳（续行继承首行），
        #   所以这里的 `e[2][11:16]` 就是 HH:MM。旧实现对续行切 `line[:19]` 得到
        #   `[P16SIG][EXEC] FILL`，`[11:16]` 取到 `EC] F`，字符串比较恒 False ⇒ 续行全丢。
        _evts = [e for e in M._scan_log(log_dir, model, _dialect) if e[2][11:16] <= "15:10"]
        # ★ 2026-12-01：计划落盘前的 `REJECT fetch ... 404` 是执行壳设计内等待
        #   （hub 尚无当日计划 → 404），不是故障。单独计「计划前等待」，
        #   只有落盘后仍取不到信号才叫「取信号失败」。
        _cut = _plan_mtime(plan_path)
        _pre_wait, _sig_fail, _evts = _split_reject(_evts, _cut)
        tag, orders, fills, counts, foreign = M._summarize_events(_evts, _dialect)
        # 自闭环壳（`[P16G2I]`）：腿数来自 SIG-PLAN，INIT 与 BUILD 是两条独立事件
        _sig_orders = counts.get("_SIG_ORDERS")
        _init_ok = bool(tag) or bool(counts.get("_INIT_SEEN"))
        _wait_txt = (" ｜ 计划前等待 %d" % _pre_wait) if _pre_wait else ""
        lines.append("【%s】%s计划 %s ｜ %s%s ｜ 成交 %d 腿 ｜ 窗口外SKIP %d / TRIM %d / 取信号失败 %d%s%s%s" % (
            name, ("INIT %s " % tag) if tag else ("INIT " if _init_ok else "**无 INIT** "),
            M._fmt_plan(plan, _sig_orders),
            "DRY " if dry else "", M._fmt_orders(counts, len(orders)), len(fills),
            counts.get("SKIP", 0), counts.get("TRIM", 0), _sig_fail, _wait_txt,
            (" ｜ 他人成交留痕 %d 条" % foreign) if foreign else "",
            M._fmt_stop(counts)))
        for _p in M._order_problems(name, counts, dry):
            problems.append(_p)
        _n_to = M._client_order_timeouts(log_dir, D)
        if _n_to:
            lines.append("  ⚠ 柜台委托回报超时 %d 笔（ErrorID 200003，委托可能未受理）" % _n_to)
            _dirkey = os.path.normcase(os.path.abspath(log_dir))
            if not dry and _dirkey not in _to_seen:
                _to_seen.add(_dirkey)
                problems.append("%s 柜台委托回报超时 %d 笔（ErrorID 200003，委托可能未受理、"
                                "风险敞口未关闭，需核对客户端委托与持仓）" % (name, _n_to))
        if plan and plan.get("orders"):
            filled = {}
            for code, vol, px, side in fills:
                filled[(side, code)] = filled.get((side, code), 0) + vol
            for leg in plan["orders"]:
                code = leg.get("code")
                act = str(leg.get("action") or "").upper()
                pv = int(leg.get("vol") or 0)
                fv = filled.get((act, code), 0)
                mark = "✔" if fv >= pv and pv > 0 else ("◐" if fv > 0 else "✘")
                lines.append("  %s %s %s 计划 %d / 成交 %d" % (mark, act, code, pv, fv))
                if not dry and fv < pv:
                    rev = filled.get(("SELL" if act == "BUY" else "BUY", code), 0)
                    extra = ("（另有反向成交 %d 股，方向不匹配不计入）" % rev) if rev else ""
                    problems.append("%s %s %s 未完成（计划 %d / 成交 %d）%s"
                                    % (name, act, code, pv, fv, extra))
        elif plan is None and not dry:
            problems.append("%s 计划文件缺失" % name)
        elif not dry:
            problems.append("%s 计划为 0 腿（文件存在但 orders 为空）" % name)
        if not _init_ok:
            _hint = M._artifact_hint(log_dir, model, M.SHELL_PREFIX.get(model, "[P16SIG][EXEC]"))
            if _hint:
                problems.append("%s %s" % (name, _hint))
            else:
                problems.append("%s 无 INIT（策略未启动/未加载）" % name)
        lines.append("")

    lines.append("【对账】")
    for name, path in RECONCILE:
        txt, bad = _reconcile_line(name, path)
        lines.append(txt)
        if bad:
            # 剥掉行首缩进与「名字：」前缀，避免 problems 里出现「对账 V13：V13：…」
            detail = txt.strip()
            if detail.startswith(name + "："):
                detail = detail[len(name) + 1:]
            problems.append("对账 %s %s" % (name, detail))
    # 2026-11-03（T-20261103-005 D）：V13 改活口径 hub 账本，ENS 搁置后明写不对账
    txt, bad = _v13_ledger_line()
    lines.append(txt)
    if bad:
        detail = txt.strip()
        if detail.startswith("V1.3："):
            detail = detail[len("V1.3："):]
        problems.append("对账 V1.3 %s" % detail)
    lines.append("  ENS：2026-10-30 已拍板搁置，不对账（残留定时任务已于 2026-11-03 停用）")
    lines.append("")

    # ★ 运行态 TAG（2026-10-30 立）：盘上产物 ≠ 正在跑的代码时，「已部署」这个结论不成立。
    #   --no-restart 落盘会把新产物写进 python\ 但不加载，必须靠日志 BUILD_TAG 行判运行态。
    #   2026-11-01 扩充：TARGETS 从 3 个补到 5 个（新增 SELFCONTAINED / P16_V13_RISK）。
    #   注意 P16_V13_RISK 盘上是 QMT 加密形态（读不到 TAG），判 ENCRYPTED —— 只核对
    #   「有没有在跑」，**不进 problems**（否则主号唯一风控策略每天误报）。
    lines.append("【运行态 TAG】")
    try:
        import check_running_tag as TC
        _build_tag, _build_model, _build_err = _today_build_tag()
        for r in TC.inventory(D):
            _vs_txt, _vs_stale = _tag_vs_build_line(r.get("running"), _build_tag)
            lines.append("  [%s] %s(%s) 盘上 %s / 运行 %s 模式 %s ｜ %s" % (
                r["status"], r["model"], r["client"], r.get("disk") or "-",
                r.get("running") or "-", r.get("mode_tag") or "-", _vs_txt))
            if r["status"] == "STALE":
                problems.append("%s 盘上 %s ≠ 运行 %s（--no-restart 落盘后未加载）" % (
                    r["model"], r.get("disk"), r.get("running")))
            elif r["status"] in ("NOT_RUNNING", "NO_DISK", "UNLISTED"):
                problems.append("%s %s" % (r["model"], r.get("note") or r["status"]))
            # ENCRYPTED 不进 problems：盘上为 QMT 加密形态，无法比对属正常
            # ★ 2026-12-01：运行 ≠ 当日构建 只做提示（[STALE] 已在行内标注），
            #   **不进 problems、不触发重启/部署**——当日构建可能属别的模型
            #   （如夜间链只部署沙箱 SELFCONTAINED），自动判故障会天天误报。
        if _build_err:
            lines.append("  当日构建：%s" % _build_err)
        elif _build_model:
            lines.append("  当日构建 %s 来自 %s（夜间链产物；仅对照，不自动部署）"
                         % (_build_tag, _build_model))
    except Exception as e:
        lines.append("  [WARN] 运行态核对失败：%s" % (str(e)[:80],))
    lines.append("")

    # ★ 持仓（2026-11-02 新增，2026-11-04 口径修正）：xtquant 在 2.1.33 已死，
    #   外部拿不到持仓；执行壳内置侧每轮打 `POS <code> vol= can= cost=`。
    #   **关键口径**：执行壳源码自己写明「返回的是整个账号的持仓（G2 与 V13 共用
    #   67014907），不是本策略的账本」。旧实现按 TC.TARGETS 的 4 个模型各解析一遍
    #   同一份日志，于是主号 G2/V13 都显示同一份 5 只、沙箱两个壳都显示同一份 3 只
    #   ⇒ 看起来像「各策略持仓」，其实是把账户级快照重复冠了 4 次。
    #   现改为：**按账号分组、每个账号只报一次**（账户级真相），并另列
    #   「各策略账本净持仓」（用各自账本 BUY-SELL 反推）回答真正的问题。
    #   **查询失败 ≠ 空仓**：found=False 时必须报「查不到」，不能报「0 持仓」。
    lines.append("【持仓（按账号；执行壳 POS 自报为账户级快照）】")
    # ★ 2026-11-02：**落盘存档**。POS 行只打在 FormulaOutput（按日滚动、会被清理），
    #   持仓是账本核对/次日规划的输入，必须独立留档：
    #     data/real/positions_qmt_<date>.json —— 当日最后一次快照 + 来源与失败标记。
    #   解析失败（POS-ERR）时也要落盘并标 err，**不能写成一个空持仓**。
    _pos_archive = {}
    _accounts_view = {}
    _strategies_view = {}
    try:
        import check_running_tag as TC
        # (账号, 客户端目录, 该账号下的模型列表) —— **按客户端目录去重**，不再逐模型重复。
        # ★ 不能用 MODEL_META 的账号字段做分组键：那里 SELFCONTAINED 仍写着 67014907
        #   （历史遗留，实际沙箱是 70180771），会把主号与沙箱并成一组。账号只用于展示，
        #   分组与存档键一律用 qmt_dir（唯一且真实）。
        _groups = []
        for model, qmt_dir in TC.TARGETS:
            g = next((x for x in _groups if x[1] == qmt_dir), None)
            if g is None:
                g = [qmt_dir, qmt_dir, []]
                _groups.append(g)
            g[2].append(model)

        # 各策略账本净持仓（回答「各策略持仓」的真正来源）
        _ledgers = [
            ("G2", os.path.join(r"D:\QMT_POOL\g2_bridge", "g2_trade_log.csv")),
            ("V1.3", os.path.join(HERE, "data", "qmt_trade_log.csv")),
        ]
        _owner = {}
        for sname, lpath in _ledgers:
            holds = TC.ledger_holdings(lpath)
            _strategies_view[sname] = {"ledger": lpath, "ok": bool(holds) or os.path.isfile(lpath),
                                       "positions": holds}
            for code in holds:
                _owner.setdefault(code, []).append(sname)

        _pos_seen = False
        for _key, qmt_dir, models in _groups:
            is_prod = "国金QMT" in qmt_dir
            # 账号仅用于展示：MODEL_META 里沙箱 SELFCONTAINED 仍写 67014907（历史遗留），
            # 按客户端目录给出正确的账号标注。
            acct = "67014907" if is_prod else "70180771"
            label = "主号" if is_prod else "沙箱"
            pos, meta = TC.latest_positions(qmt_dir, D)
            if not meta["found"]:
                # 存档保留「查不到」标记，绝不写成空持仓
                _pos_archive[models[0]] = {
                    "client": qmt_dir, "ts": None, "n": 0, "positions": {},
                    "err": meta.get("err") or "当日无 POS 自报行", "account": acct,
                    "scope": "account_level", "models": models,
                }
                continue
            _pos_seen = True
            # 排除 vol=0 清仓残留行：QMT position 对已清仓票仍留一行 vol=0，
            # 它不是持仓，旧报告把它算进「5 只」。
            eff = {c: v for c, v in pos.items() if int(v.get("vol") or 0) > 0}
            zero = sorted(c for c, v in pos.items() if int(v.get("vol") or 0) <= 0)
            _accounts_view[qmt_dir] = {
                "account": acct, "label": label, "client": qmt_dir,
                "ts": meta["ts"], "n": len(eff), "positions": eff,
                "vol0_excluded": zero, "models": models,
            }
            # 存档：models 键保持向后兼容（每个模型一份同账号快照），但标注 scope
            for model in models:
                _pos_archive[model] = {
                    "client": qmt_dir, "ts": meta["ts"], "n": len(eff),
                    "positions": eff, "err": meta.get("err") or "",
                    "account": acct, "scope": "account_level",
                    "shared_with": [m for m in models if m != model],
                }
            lines.append("  账号 %s（%s；%s 共用）：有效持仓 %d 只（自报 %s）" % (
                acct, label, " / ".join(models), len(eff), meta["ts"] or "-"))
            if not eff:
                lines.append("    空仓（账户级）")
            for code in sorted(eff):
                v = eff[code]
                # ★ 账本归属只对**主号**账户生效：G2/V1.3 账本是 67014907 的。
                #   沙箱 70180771 是灰度/被动账户，同代码（如 603529.SH）是另一份持仓，
                #   拿主号账本去标会张冠李戴。
                if not is_prod:
                    own = "沙箱灰度/被动（不计入主号策略账本）"
                else:
                    own = "/".join(_owner.get(code, [])) or "无账本归属（待裁决）"
                lines.append("    %s vol=%d can=%d cost=%.4f → %s" % (
                    code, v["vol"], v["can"], v["cost"], own))
            if zero:
                lines.append("    （忽略 %d 条 vol=0 清仓残留：%s）" % (
                    len(zero), ", ".join(zero)))
        if not _pos_seen:
            lines.append("  ⚠ 当日日志无 POS 自报行（执行壳 < 20261102-084035 或未启动）；"
                         "仓位请以 QMT 客户端为准，本报告不推测。")
        lines.append("")
        lines.append("【各策略账本净持仓】（仅主号 67014907；沙箱灰度不计业绩）")
        for sname, info in _strategies_view.items():
            if not info["ok"]:
                lines.append("  %s：账本不可读（%s）" % (sname, info["ledger"]))
                continue
            h = info["positions"]
            lines.append("  %s：%d 只%s" % (
                sname, len(h),
                ("（" + " / ".join("%s %d" % (c, v) for c, v in sorted(h.items())) + "）") if h else "（空仓）"))
        lines.append("  ⚠ 上两节口径不同：账号级=客户端真实持仓（策略共用）；账本级=各自成交净额反推。")
    except Exception as e:
        lines.append("  [WARN] 持仓解析失败：%s" % (str(e)[:80],))
    lines.append("")

    # 持仓存档（原子写）：无 POS 行时写 found=false，**不写空持仓**，避免下游把「查不到」当「空仓」
    try:
        import json as _json
        _pos_path = os.path.join(REAL, "positions_qmt_%s.json" % D)
        _payload = TC.positions_payload(D, _pos_archive)   # 键 date/source/found/models 不变
        # ★ 追加两个只读视图（不改既有键，下游按 models 读取仍兼容）：
        #   accounts  = 按账号去重的账户级快照（推荐下游改读这个）
        #   strategies= 各策略账本净持仓
        _payload["accounts"] = _accounts_view
        _payload["strategies"] = _strategies_view
        _payload["scope_note"] = ("models 为账户级快照按模型名的兼容副本，"
                                  "同账号模型内容相同；请以 accounts / strategies 为准")
        _tmp = _pos_path + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            _json.dump(_payload, _f, ensure_ascii=False, indent=2, default=str)
        os.replace(_tmp, _pos_path)
        lines.append("【持仓存档】%s（found=%s，%d 个账号 / %d 个模型兼容副本 / %d 个策略）" % (
            os.path.basename(_pos_path), bool(_accounts_view), len(_accounts_view),
            len(_pos_archive), len(_strategies_view)))
    except Exception as e:
        lines.append("【持仓存档】写入失败：%s" % (str(e)[:80],))
    lines.append("")
    lines.append("【口径】经营指标已拆回独立卡（16:55 工作日单独推，本卡不含资金池/累计/已实现·浮动）；计划=09:42/09:40 纯脚本任务（V13/G2）；成交=客户端 FormulaOutput 的 [P16SIG][EXEC] 行；「计划前等待」=计划文件 mtime 之前的设计内 REJECT 404，不计故障，「取信号失败」=落盘后仍取不到信号（2026-12-01）；对账=G2 reconcile 活口径产物 + V1.3 hub 账本（xtquant 死通道源已于 2026-11-03 停用）；持仓=账号级 POS 自报（策略共用，非各策略独立账本）+ 各策略账本净额反推（2026-11-04 修正）；运行态 TAG 的「vs 当日构建」只提示不部署（2026-12-01）。")
    if problems:
        lines.append("")
        lines.append("【需关注】")
        for p in problems:
            lines.append("- " + p)

    body = "\n".join(lines)
    if not os.path.isdir(SCHED):
        os.makedirs(SCHED)
    out = os.path.join(SCHED, "p16_close_%s.md" % D)
    io.open(out, "w", encoding="utf-8").write(body + "\n")
    print(body)
    print("\n[CLOSE] 正文已落盘 %s" % out)
    try:
        with io.open(os.path.join(SCHED, "p16_close.log"), "a", encoding="utf-8") as f:
            f.write(u"[%s] problems=%d | %s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), len(problems), body.splitlines()[0]))
    except Exception:
        pass

    if no_push:
        print("[CLOSE] --no-push：跳过推送")
        return 0
    try:
        env = dict(os.environ)
        env["LARK_SRC_TAG"] = "[QD]"
        rc = subprocess.call([sys.executable, os.path.join(HERE, "push_alert_card.py"),
                              "--title", "P16 盘后复盘", "--body-file", out,
                              "--level", "warn" if problems else "info"],
                             cwd=HERE, env=env, timeout=90)
        if rc != 0:
            print("[CLOSE] 推送返回 %d" % rc)
            return 2
    except Exception as e:
        print("[CLOSE] 推送异常 %s" % (str(e)[:120],))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
