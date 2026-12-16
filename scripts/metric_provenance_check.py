# coding: utf-8
"""G2/V1.3 指标口径守卫（只读, 2026-11-15 立, T-20261115-001）。

把 docs/reports/G2_V13_指标真相源映射表_20261115.md 从「一次性文档」变成
「可反复运行的机器检查」：每个数字必须带 时点 + 来源文件 + 口径标签，
没带的一律按 UNVERIFIED 处理，不进决策（诚哥 2026-11-15 拍板「按建议来整改」）。

设计红线（与本次整改边界一致）：
  * 只读。绝不修改任何被检查文件、绝不写账本、绝不下单、绝不推飞书。
  * 默认不落盘报告（--out 才写），stdout 输出；扫描本身零副作用。
  * 不改任何数值、不改任何下单逻辑、不替换任何读取端。
  * 告警正文按「类别」枚举，不写死单一归因。

登记簿 tier：
  VERIFIED    唯一真相源，可作决策
  DERIVED     派生快照，须回溯到 VERIFIED 源
  STALE       已冻结/已知滞后，只读
  UNVERIFIED  口径未独立复算或已诊断未拍板，不进决策
  DEPRECATED  旧形态残留，应下线（需拍板，本脚本只报告不删除）

检测项（全部只读）：
  P1 文件缺失 / 不可读           -> MISSING / UNREADABLE（CRITICAL）
  P2 时点滞后超过阈值             -> STALE（WARN）
  P3 已登记口径债仍在             -> DEBT（WARN，按类别枚举，不写死归因）
  P4 同一指标多值对照             -> INFO（资金四个合法值，各自标 tier）
  P5 旧形态残留（*.mark / 旧桥）  -> INFO（需拍板才能下线，不告警）
  P6 资金池漂移                   -> DRIFT（WARN/CRITICAL）：与 2026-11-15 登记基线比对，
     G2 100000 固定预算基数 / V13 82903.97；任一变化即告警（含 reconcile 合法滚动），
     因为 capital 是买入预算的直接输入（rebalance_g2.py:687 target_value =
     capital * deploy_pct / TOP_N），「悄悄变了」必须可发现。

基线：内置常量 CAPITAL_BASELINE（随本脚本提交）；--rebaseline 才写覆盖文件
（默认 data/schedules/metric_provenance_baseline.json，gitignored）。
默认扫描绝不写任何文件。

用法：
  python scripts/metric_provenance_check.py
  python scripts/metric_provenance_check.py --json
  python scripts/metric_provenance_check.py --out docs/reports/xxx.md
  python scripts/metric_provenance_check.py --root <dir> --astock <dir> --pool <dir> --asof 20261113
  python scripts/metric_provenance_check.py --rebaseline   # P0 拍板修好后重新登记基线

退出码：0=无告警（全 VERIFIED/新鲜/无债）；1=发现告警（FAIL-LOUD，仅报告）；
        2=脚本自身无法完成（--root 不存在等）。
注：本机当前状态首跑预期 rc=1 —— 口径债是真实存在的，脚本价值是把它们变成
    可检测、可跟踪、可收敛的条目，而不是假装干净。rc=0 的成功分支由回归测试
    在「全健康 fixture」上强制覆盖（AGENTS 硬规则：成功分支必须真跑一遍）。
"""
import argparse
import datetime
import json
import os
import re
import sys

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DEFAULT = r"D:\QuantLab"
P16 = os.path.join("projects", "Project_16_LightGBM股票大师")
ASTOCK_DEFAULT = r"D:\astock"
POOL_DEFAULT = r"D:\QMT_POOL"

VERIFIED = "VERIFIED"
DERIVED = "DERIVED"
STALE = "STALE"
UNVERIFIED = "UNVERIFIED"
DEPRECATED = "DEPRECATED"

# 自然日阈值（非交易日）；覆盖周末 + 常见节假日，口径在报告里显式标注。
DEFAULT_MAX_AGE = 4

# (key, 中文名, 相对路径, tier, max_age_days, 真相源/口径, 生产者·刷新时刻, 已登记口径债)
# rel 以 root 为基准；ext=astock/pool 的路径走对应覆盖目录。
REGISTRY = [
    dict(key="master_daily", name="主行情日线", rel="daily/stock_daily.parquet", ext="astock",
         tier=VERIFIED, max_age=4, source="D:/astock 买断离线主库（唯一权威）",
         refresh="refresh_daily_tushare.py --apply · Quant_Astock_DailyTushare_1740 工作日17:40", debt=""),
    dict(key="daily_basic", name="日频估值(F6)", rel="daily/daily_basic.parquet", ext="astock",
         tier=VERIFIED, max_age=4, source="Tushare 在线增量（仅 2026-05-21 起有历史）",
         refresh="refresh_online_incremental.py / refresh_daily_tushare.py", debt=""),
    dict(key="panel_v3", name="V1.3 正式面板", rel="data/feature_panel_v3.parquet", ext="p16",
         tier=VERIFIED, max_age=4, source="feature_panel_v3.parquet（v13_selection_daily 取 max trade_date 作 D）",
         refresh="refresh_panel_v3.py / ensure_panel_current.py", debt=""),
    dict(key="panel_v3_enh", name="增强面板(影子臂)", rel="data/feature_panel_v3_enh.parquet", ext="p16",
         tier=DERIVED, max_age=4, source="派生自 v3 + live 特征，滞后 1 日为已知稳态",
         refresh="merge_live_features.py", debt=""),
    dict(key="incremental_daily", name="增量库", rel="data_live/incremental_daily.parquet", ext="p16",
         tier=STALE, max_age=4, source="xtdata_update.py 已断；主库由 Tushare 兜住，禁止用此源判新鲜度",
         refresh="已停更", debt=""),
    dict(key="selection_v13", name="V1.3 候选清单", rel="data/selections", ext="p16",
         tier=VERIFIED, max_age=4, source="当日 <date>_selection_full.csv（latest by mtime）",
         refresh="v13_selection_daily.py → review_full.py · 09:36", debt="", glob="*_selection_full.csv"),
    dict(key="candidate_g2", name="G2 候选清单", rel="data/selections/g2", ext="p16",
         tier=DERIVED, max_age=4, source="夜跑产出 T-1 数据为设计内；fallback loader 与候选枯竭需标注",
         refresh="deploy_predict_g2.py · Quant_P16_G2Candidates_Night 20:05", debt="", glob="*_g2_top10.csv"),
    dict(key="trade_log_v13", name="V1.3 成交账本", rel="data/qmt_trade_log.csv", ext="p16",
         tier=VERIFIED, max_age=4, source="账本口径（非账户权益），执行壳 /report 回写",
         refresh="qmt_config.append_trade_rows / qmt_signal_hub.append_ledger", debt=""),
    dict(key="trade_log_g2", name="G2 成交账本", rel="g2_bridge/g2_trade_log.csv", ext="pool",
         tier=VERIFIED, max_age=4, source="账本口径（非账户权益），FIFO 成本源",
         refresh="g2_config.py / hub 回写", debt=""),
    dict(key="capital_v13", name="V1.3 策略资金", rel="data/strategy_capital.json", ext="p16",
         tier=UNVERIFIED, max_age=4, source="账本口径，非账户权益；realized 可复算，float_pnl 在 xtquant 死通道下被吞成 0",
         refresh="quant_daily_update(工作日16:30) → run_scheduled.ps1 -Mode daily → reconcile_trades.py → strategy_capital.py",
         debt="浮动盈亏降级：calc_position_float() 连不上 QMT 时 except 按 0 计，capital 不含浮动；需 FAIL-LOUD 标注而非静默吞掉"),
    dict(key="capital_g2", name="G2 策略资金", rel="g2_bridge/g2_strategy_capital.json", ext="pool",
         tier=VERIFIED, max_age=0, source="【固定预算基数 capital_base】2026-11-15 按拍板重置为 100000（旧桥 -6499 归档不并入）；不是净值、不滚动",
         refresh="人工拍板；check_capital_base_consistency.py 校验四处一致", debt=""),
    dict(key="capital_alloc", name="资金分配额度", rel="config/capital_allocation.yaml", ext="root",
         tier=VERIFIED, max_age=0, source="唯一事实源（额度，不是盈亏）",
         refresh="人工；check_capital_allocation.py 校验", debt=""),
    dict(key="model_binding", name="V1.3 模型绑定", rel="data/model_panel_binding.json", ext="p16",
         tier=UNVERIFIED, max_age=0,
         source="promote 时的快照元数据：panel_date_at_promote = 提升时训练所用面板的原始最大交易日（旧键 panel_max_date 双写兼容），非当前面板日",
         refresh="promote_model.py / auto_promote.py",
         debt=""),
    dict(key="g2_live_model", name="G2 现役模型指针", rel="data/g2_live_model.json", ext="p16",
         tier=VERIFIED, max_age=0, source="周更重训 promote 指针（test_ic 等数值未独立复算）",
         refresh="train_g2.py --promote", debt=""),
    dict(key="forward_stats", name="G2 纸面前向", rel="data/real", ext="p16",
         tier=UNVERIFIED, max_age=4, source="仅 source=forward；18<30 不作结论；连续 5 日数字相同＝回填停滞",
         refresh="forward_stats.py · 16:59 / 日报 17:05", debt="样本不足 + 回填停滞，不得用于拍板改参数", glob="forward_stats_*.md"),
    dict(key="downgrade", name="降级闸", rel="data/real/paper_forward_downgrade.json", ext="p16",
         tier=UNVERIFIED, max_age=0, source="eval_since 重置后 n=0，闸当前不具备判定能力",
         refresh="paper_forward_downgrade.py", debt=""),
    dict(key="nightly_latest", name="运行态 TAG 判据", rel="results/qmt_nightly/latest.json", ext="p16",
         tier=VERIFIED, max_age=4, source="只认 deploy.result=PASS / dry_run / LastWriteTime，不认 verdict、不认 *.mark",
         refresh="qmt_nightly.py · Quant_P16_QMT_NightlyDeploy 21:10", debt=""),
]

# 同一指标的多值对照（P4，INFO；每条必须自带 tier，口径不同不得混用）
CAPITAL_VIEWS = [
    dict(key="allocation", name="分配表额度", rel="config/capital_allocation.yaml", ext="root",
         tier=VERIFIED, note="额度（不是盈亏）；由 check_capital_allocation.py 单独校验，本脚本不解析 yaml"),
    dict(key="v13_book", name="V1.3 账本", rel="data/strategy_capital.json", ext="p16",
         tier=UNVERIFIED, json_key="capital", note="账本口径；写入链已定位（quant_daily_update→strategy_capital.py），但 float_pnl 降级为 0；不进决策"),
    dict(key="g2_book", name="G2 预算基数", rel="g2_bridge/g2_strategy_capital.json", ext="pool",
         tier=VERIFIED, json_key="capital", note="固定 budget base（拍板 10 万重新起算），非净值；四处一致性由 check_capital_base_consistency.py 校验"),
    dict(key="p23_paper", name="P23 纸面 G2", rel="results/paper_metrics.json", ext="p23",
         tier=UNVERIFIED, json_key="g2.end_asset", note="纸面链，27 交易日；不进决策"),
]

# P6 资金池漂移基线（T-20261115-001 立；2026-11-15 18:41 按诚哥方案 A 第一批更新）。
# 目的不是「判断涨跌」，而是让「有人/某条链悄悄改了买入预算基数」这件事可发现：
#   rebalance_g2.py:687 target_value = capital * deploy_pct / TOP_N —— capital 直接进预算。
# 两个值的语义不同，告警文案必须区分：
#   g2_book  = 【固定预算基数】2026-11-15 拍板重置为 100000（旧桥 -6499 归档不并入），
#              不应逐日变化；任何变化都是「未拍板改动」→ CRITICAL。
#   v13_book = 每交易日由 quant_daily_update(16:30) 合法滚动 → 变化是预期的，
#              但同样报告（含 reconcile 滚动），因为要能回答「今天变了没有/变成多少」。
CAPITAL_BASELINE = {
    "g2_book": dict(value=100000.0, registered_at="2026-11-15 18:41:05",
                    kind="frozen", note="固定预算基数（拍板 10 万重新起算）；变化＝未拍板改动，需人工确认"),
    "v13_book": dict(value=82903.97, registered_at="2026-11-13 19:49:17",
                     kind="rolling", note="每交易日 16:30 由 reconcile+strategy_capital.py 合法滚动；变化须与当日 reconcile_<date>.md 核对"),
}
BASELINE_REL = os.path.join("data", "schedules", "metric_provenance_baseline.json")

DATE_IN_NAME = re.compile(r"(20\d{6})")
TIME_KEYS = ("updated_at", "generated_at", "promoted_at", "date", "stamp")


def _norm(p):
    """路径归一 + 去尾分隔符（AGENTS 判定类脚本硬规则）。"""
    return os.path.normpath(p).rstrip("\\/") or os.path.normpath(p)


def resolve(rel, ext, root, astock, pool):
    if ext == "astock":
        return _norm(os.path.join(astock, rel))
    if ext == "pool":
        return _norm(os.path.join(pool, rel))
    if ext == "p16":
        return _norm(os.path.join(root, P16, rel))
    if ext == "p23":
        return _norm(os.path.join(root, "projects", "Project_23_每日模拟盘", rel))
    return _norm(os.path.join(root, rel))


def _pick(path, glob_pat=None):
    """返回实际被检查的文件路径。目录 + glob 时取 mtime 最新的一份。"""
    if glob_pat and os.path.isdir(path):
        try:
            import glob as _g
            hits = [p for p in _g.glob(os.path.join(path, glob_pat)) if os.path.isfile(p)]
            if not hits:
                return None
            return max(hits, key=os.path.getmtime)
        except Exception:
            return None
    return path if os.path.isfile(path) else None


def _date_of(path):
    """提取时点：JSON 时间字段 > 文件名 8 位日期 > mtime。返回 (date, 依据)。"""
    if path.lower().endswith(".json"):
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                for k in TIME_KEYS:
                    v = d.get(k)
                    if not v:
                        continue
                    m = DATE_IN_NAME.search(str(v).replace("-", "").replace(":", ""))
                    if m:
                        return datetime.datetime.strptime(m.group(1), "%Y%m%d").date(), "json:" + k
        except Exception:
            pass
    m = DATE_IN_NAME.search(os.path.basename(path))
    if m:
        try:
            return datetime.datetime.strptime(m.group(1), "%Y%m%d").date(), "filename"
        except ValueError:
            pass
    try:
        return datetime.date.fromtimestamp(os.path.getmtime(path)), "mtime(代理,非数据日)"
    except OSError:
        return None, "unavailable"


def _read_view(path, json_key):
    if not json_key or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        cur = d
        for part in json_key.split("."):
            cur = cur[part]
        return cur
    except Exception:
        return None


def load_baseline(root, baseline_path=None):
    """P6 基线：默认内置常量；若覆盖文件存在则读它（--rebaseline 的产物）。只读。"""
    path = _norm(baseline_path) if baseline_path else _norm(os.path.join(root, BASELINE_REL))
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d:
                return d, path, "file"
        except Exception:
            pass
    return dict(CAPITAL_BASELINE), path, "builtin"


def check_drift(views, baseline, baseline_source):
    """P6 资金池漂移：只读比对，返回 (记录, 告警)。

    只对「已登记且有数值」的 view 比对；未登记/不可读不在这里重复告警
    （MISSING/UNREADABLE 由 P1 负责），避免双计。
    frozen 类型变化 = CRITICAL（预算基数被未拍板改动）；rolling 类型 = WARN（合法滚动也报告）。
    """
    by_key = {v["key"]: v for v in views}
    records, alerts = [], []
    for key in sorted(baseline):
        b = baseline[key]
        if not isinstance(b, dict):
            continue
        v = by_key.get(key)
        cur = v.get("value") if v else None
        rec = dict(key=key, baseline=b.get("value"), current=cur,
                   kind=b.get("kind", "unknown"), note=b.get("note", ""),
                   baseline_source=baseline_source, status="OK")
        if v is None:
            rec["status"] = "NOT_REGISTERED"
        elif cur is None:
            rec["status"] = "UNAVAILABLE"
        else:
            try:
                delta = round(float(cur) - float(b["value"]), 2)
            except (TypeError, ValueError, KeyError):
                rec["status"] = "UNCOMPARABLE"
            else:
                rec["delta"] = delta
                if abs(delta) > 1e-6:
                    rec["status"] = "DRIFT"
                    sev = "CRITICAL" if b.get("kind") == "frozen" else "WARN"
                    alerts.append(dict(
                        key="drift:" + key, category="DRIFT", severity=sev,
                        detail="%s 资金池 %s → %s（Δ%+.2f）｜类型=%s｜%s" %
                               (key, b.get("value"), cur, delta, b.get("kind", "unknown"),
                                b.get("note", ""))))
        records.append(rec)
    return records, alerts


def write_baseline(path, baseline):
    """--rebaseline 显式调用：把当前登记值写成新基线。默认扫描绝不调用。"""
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(baseline, f, ensure_ascii=False, indent=2)


def scan(root, astock, pool, asof, registry=None, baseline=None, baseline_path=None):
    """只读扫描，返回结构化结果。registry/baseline 可由测试注入（成功分支覆盖）。"""
    reg = REGISTRY if registry is None else registry
    items, alerts = [], []
    for e in reg:
        path = resolve(e["rel"], e.get("ext", "root"), root, astock, pool)
        picked = _pick(path, e.get("glob"))
        rec = dict(key=e["key"], name=e["name"], tier=e["tier"], source=e["source"],
                   refresh=e["refresh"], path=path, picked=picked, debt=e.get("debt", ""),
                   date=None, date_basis=None, age_days=None, status="OK")
        if picked is None:
            rec["status"] = "MISSING"
            alerts.append(dict(key=e["key"], category="MISSING", severity="CRITICAL",
                               detail="文件/目录不存在或无匹配产物: %s" % path))
        else:
            d, basis = _date_of(picked)
            rec["date"] = d.isoformat() if d else None
            rec["date_basis"] = basis
            if d is None:
                rec["status"] = "UNREADABLE"
                alerts.append(dict(key=e["key"], category="UNREADABLE", severity="CRITICAL",
                                   detail="时点不可判定: %s" % picked))
            else:
                age = (asof - d).days
                rec["age_days"] = age
                mx = e.get("max_age", DEFAULT_MAX_AGE)
                rec["age_exempt"] = not bool(mx)
                if mx and age > mx:
                    rec["status"] = "STALE"
                    alerts.append(dict(key=e["key"], category="STALE", severity="WARN",
                                       detail="滞后 %d 自然日 > 阈值 %d（依据 %s，%s）" % (age, mx, basis, picked)))
            if e.get("debt"):
                rec["status"] = rec["status"] if rec["status"] != "OK" else "DEBT"
                alerts.append(dict(key=e["key"], category="DEBT", severity="WARN",
                                   detail="已登记口径债: %s" % e["debt"]))
        items.append(rec)

    # P4 资金多值对照（INFO，不告警；每条自带 tier，口径不同不得混用）
    views = []
    for v in CAPITAL_VIEWS:
        p = resolve(v["rel"], v.get("ext", "root"), root, astock, pool)
        views.append(dict(key=v["key"], name=v["name"], path=p, tier=v.get("tier", UNVERIFIED),
                          value=_read_view(p, v.get("json_key")),
                          note=v.get("note", "未标注口径，按 UNVERIFIED 处理，不进决策")))

    # P5 旧形态残留（INFO，不告警；需拍板才能下线）
    deprecated = []
    try:
        marks = []
        for base, _dirs, files in os.walk(os.path.join(root, P16)):
            if "__pycache__" in base:
                continue
            marks += [os.path.join(base, f) for f in files if f.endswith(".mark")]
        deprecated.append(dict(key="mark_files", name="成功判据痕迹 *.mark", count=len(marks),
                               note="AGENTS §6 明令不得作成功判据；下线需拍板"))
    except OSError:
        pass
    old_bridge = _norm(os.path.join(pool, "g2_bridge"))
    deprecated.append(dict(key="old_bridge", name="旧桥目录", count=1 if os.path.isdir(old_bridge) else 0,
                           note="g2_strategy_capital.json 仍被 5+ 现役脚本读取；已按拍板重置为固定预算基数，下线需另行拍板"))

    # P6 资金池漂移（只读比对；基线默认内置常量，--rebaseline 覆盖文件存在时读文件）
    use_base, base_path, base_kind = (baseline, baseline_path or _norm(os.path.join(root, BASELINE_REL)), "injected") \
        if baseline is not None else load_baseline(root, baseline_path)
    drift, drift_alerts = check_drift(views, use_base, base_path)
    alerts.extend(drift_alerts)

    return dict(root=_norm(root), asof=asof.isoformat(), time_basis="自然日（非交易日）",
                tiers={t: sum(1 for i in items if i["tier"] == t)
                       for t in (VERIFIED, DERIVED, STALE, UNVERIFIED, DEPRECATED)},
                items=items, alerts=alerts, capital_views=views, deprecated=deprecated,
                capital_drift=drift, baseline_source=base_path, baseline_kind=base_kind,
                clean=len(alerts) == 0)


def render(res):
    out = []
    out.append("# G2/V1.3 指标口径守卫报告")
    out.append("")
    out.append("- 基准日: %s（%s）｜根: %s" % (res["asof"], res["time_basis"], res["root"]))
    out.append("- 结论: **%s**；告警 %d 条；tier 分布 %s" %
               ("CLEAN" if res["clean"] else "ALERT(FAIL-LOUD，仅报告，未改任何文件)",
                len(res["alerts"]), json.dumps(res["tiers"], ensure_ascii=False)))
    out.append("")
    out.append("## 指标登记簿（时点 + 来源 + 标签）")
    out.append("")
    out.append("| 指标 | tier | 时点 | 依据 | 滞后(自然日) | 状态 | 口径/真相源 | 生产者·刷新 |")
    out.append("|---|---|---|---|---|---|---|---|")
    for i in res["items"]:
        age_col = ("豁免(人工维护)" if i.get("age_exempt")
                   else ("-" if i["age_days"] is None else i["age_days"]))
        out.append("| %s | %s | %s | %s | %s | %s | %s | %s |" %
                   (i["name"], i["tier"], i["date"] or "-", i["date_basis"] or "-",
                    age_col, i["status"],
                    i["source"].replace("|", "/"), i["refresh"].replace("|", "/")))
    out.append("")
    out.append("## 告警（按类别枚举，不写死单一归因）")
    out.append("")
    if res["alerts"]:
        cats = {}
        for a in res["alerts"]:
            cats[a["category"]] = cats.get(a["category"], 0) + 1
        out.append("类别计数: %s" % json.dumps(cats, ensure_ascii=False))
        out.append("")
        for a in res["alerts"]:
            out.append("- **[%s/%s] %s** — %s" % (a["category"], a["severity"], a["key"], a["detail"]))
    else:
        out.append("无告警（全 VERIFIED / 新鲜 / 无已登记口径债）。")
    out.append("")
    out.append("## 同一指标多值对照（各自标口径；UNVERIFIED 项不进决策）")
    out.append("")
    for v in res["capital_views"]:
        val = v["value"] if v["value"] is not None else "(本脚本不解析)"
        out.append("- %s [%s]: `%s` ｜ %s ｜ %s" %
                   (v["name"], v["tier"], val, v["path"], v["note"]))
    out.append("")
    out.append("## 资金池漂移（P6；基线 %s，来源 %s）" %
               (res.get("baseline_kind", "builtin"), res.get("baseline_source", "-")))
    out.append("")
    out.append("| 账本 | 类型 | 基线值 | 当前值 | Δ | 状态 | 说明 |")
    out.append("|---|---|---|---|---|---|---|")
    for d in res.get("capital_drift", []):
        out.append("| %s | %s | %s | %s | %s | %s | %s |" %
                   (d["key"], d["kind"], d["baseline"],
                    "-" if d["current"] is None else d["current"],
                    "-" if d.get("delta") is None else "%+.2f" % d["delta"],
                    d["status"], d["note"].replace("|", "/")))
    out.append("")
    out.append("> capital 是买入预算直接输入（`rebalance_g2.py:687`），变化必须可发现；")
    out.append("> `frozen` 变化＝未拍板改动（CRITICAL），`rolling` 合法滚动也报告（WARN，须与当日 reconcile 核对）。")
    out.append("")
    out.append("## 旧形态残留（INFO，下线需拍板）")
    out.append("")
    for d in res["deprecated"]:
        out.append("- %s: %s ｜ %s" % (d["name"], d["count"], d["note"]))
    out.append("")
    out.append("> 本脚本只读：未修改任何被检查文件、未写账本、未下单、未推飞书。")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="G2/V1.3 指标口径守卫（只读）")
    ap.add_argument("--root", default=ROOT_DEFAULT)
    ap.add_argument("--astock", default=ASTOCK_DEFAULT)
    ap.add_argument("--pool", default=POOL_DEFAULT)
    ap.add_argument("--asof", default=None, help="基准日 YYYYMMDD，默认本地今天")
    ap.add_argument("--json", action="store_true", dest="as_json")
    ap.add_argument("--out", default=None, help="显式指定才落报告（默认不写）")
    ap.add_argument("--baseline", default=None, help="基线覆盖文件路径（默认 data/schedules/metric_provenance_baseline.json）")
    ap.add_argument("--rebaseline", action="store_true",
                    help="【显式】P0 拍板修好后，把当前资金池值重新登记为基线（写覆盖文件）")
    a = ap.parse_args(argv)
    root, astock, pool = _norm(a.root), _norm(a.astock), _norm(a.pool)
    if not os.path.isdir(root):
        print("[ERROR] --root 不存在: %s" % root, file=sys.stderr)
        return 2
    try:
        asof = (datetime.datetime.strptime(a.asof, "%Y%m%d").date() if a.asof
                else datetime.date.today())
    except ValueError:
        print("[ERROR] --asof 必须是 YYYYMMDD", file=sys.stderr)
        return 2
    base_path = _norm(a.baseline) if a.baseline else _norm(os.path.join(root, BASELINE_REL))
    explicit_base = None
    if a.rebaseline:
        # 显式动作：把「当前登记值」写成新基线。只在 --rebaseline 时写，默认扫描零写入。
        cur, cur_path, _ = load_baseline(root, base_path)
        new_base = {}
        for key, b in cur.items():
            if not isinstance(b, dict):
                continue
            view = next((v for v in CAPITAL_VIEWS if v["key"] == key), None)
            val = _read_view(resolve(view["rel"], view.get("ext", "root"), root, astock, pool),
                             view.get("json_key")) if view else None
            if val is None:
                print("[ERROR] --rebaseline 失败：%s 当前值不可读，拒绝写基线" % key, file=sys.stderr)
                return 2
            nb = dict(b)
            nb["value"] = val
            nb["registered_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            nb["note"] = "P0 拍板后重新登记（%s）" % nb["registered_at"]
            new_base[key] = nb
        try:
            write_baseline(cur_path, new_base)
        except OSError as exc:
            print("[ERROR] 基线写入失败: %s" % exc, file=sys.stderr)
            return 2
        print("[REBASELINE] 已写入新基线: %s" % cur_path)
        explicit_base = new_base
    try:
        # 未显式传基线时让 scan 自己 load_baseline（才能正确标注 builtin/file 来源）
        res = scan(root, astock, pool, asof,
                   baseline=explicit_base,
                   baseline_path=(base_path if explicit_base is not None else a.baseline))
    except Exception as exc:
        print("[ERROR] 扫描失败: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    if a.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render(res), end="")
    if a.out:
        try:
            with open(a.out, "w", encoding="utf-8") as f:
                f.write(render(res))
        except OSError as exc:
            print("[ERROR] 报告写入失败: %s" % exc, file=sys.stderr)
            return 2
    return 0 if res["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
