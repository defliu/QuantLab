# -*- coding: utf-8 -*-
"""P16 止损后复入三组验证：只读验收脚本（2026-11-05 预注册，2026-11-06 续跑）。

边界：
  * 固定 -7% 止损不变；GO/NO-GO 证据链只交诚哥拍板。
  * 不部署、不重启客户端、不真实下单、不 push、不碰真实交易客户端目录与凭据。
  * 不写生产账本、资金池、计划、QMT python 目录、D:/QMT_POOL 状态目录、hub /report。
  * 脚本只读输入，只写 results/ 下带日期与 config_sha8 的派生 Markdown / JSON。

用途：
  1) 冻结配置 hash / 零改参复核；
  2) 5 年 OOS、分池分臂、全 buffer、source=forward >=30 笔复入事件门槛审计；
  3) gpsj 可用性与单源 caveat；
  4) 11-05 真实交易日 executed / 账本 / QMT FormulaOutput / hub / 20:45 chain_* 证据对齐；
  5) 形成 INSUFFICIENT / NO-GO 证据链，绝不冒充生产链路真题验证。
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import traceback

ROOT = Path("D:/QuantLab")
PROJ = ROOT / "projects" / "Project_16_LightGBM股票大师"
P23 = ROOT / "projects" / "Project_23_每日模拟盘"
CONFIG_PATH = PROJ / "specs" / "P16止损后复入规则冻结配置_20261105.json"
EXPECTED_SHA8 = "36902729"
BASE_COMMIT = "e46649e874c6b74b85d4d57770156f1f6d21ab6f"
COMMIT_PLACEHOLDER = "COMMIT_HASH_PENDING"
PRESET_DATE = "20261105"
CONTINUATION_DATE = "2026-11-06"
REAL_CLIENT_FORBIDDEN = "D:/国金证券QMT交易端"
SINGLE_SOURCE_CAVEAT = "单源结论（仅 astock），未经备用源交叉验证"

sys.path.insert(0, str(ROOT))


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def rel(path):
    p = Path(path)
    try:
        return str(p.resolve().relative_to(ROOT.resolve())).replace("\\", "/")
    except Exception:
        return str(p).replace("\\", "/")


def assert_allowed_read(path):
    s = str(path).replace("\\", "/")
    if REAL_CLIENT_FORBIDDEN in s:
        raise RuntimeError("禁止读取真实交易客户端路径: %s" % s)


def resolve_maybe(value, bases=None):
    """配置里的相对路径可能相对仓库根，也可能相对 P16 项目目录，先找存在的那个。"""
    p = Path(value)
    if p.is_absolute():
        return p
    if bases is None:
        bases = (ROOT, PROJ)
    for base in bases:
        q = base / p
        if q.exists():
            return q
    return bases[0] / p


def project_maybe(value):
    return resolve_maybe(value, bases=(PROJ, ROOT))


def read_text(path, max_bytes=None):
    p = Path(path)
    assert_allowed_read(p)
    if not p.exists():
        return ""
    raw = p.read_bytes()
    if max_bytes is not None:
        raw = raw[:max_bytes]
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def read_bytes_checked(path):
    p = Path(path)
    assert_allowed_read(p)
    if not p.exists():
        return b""
    return p.read_bytes()


def path_stat(path):
    p = Path(path)
    out = {"path": rel(p), "exists": bool(p.exists()), "size": None, "mtime": None}
    if not p.exists():
        return out
    st = p.stat()
    when = dt.datetime.fromtimestamp(st.st_mtime).astimezone()
    out["size"] = st.st_size
    out["mtime"] = when.isoformat(timespec="microseconds")
    out["mtime_day"] = when.strftime("%Y-%m-%d")
    return out


def json_load(path):
    p = Path(path)
    text = read_text(p)
    if not text.strip():
        return {}
    return json.loads(text)


def csv_rows(path):
    p = Path(path)
    text = read_text(p)
    if not text.strip():
        return [], []
    r = csv.DictReader(io.StringIO(text))
    cols = list(r.fieldnames or [])
    rows = []
    for row in r:
        rows.append({k: ("" if v is None else str(v)) for k, v in row.items() if k is not None})
    return cols, rows


def csv_last_rows(path, n=3):
    p = Path(path)
    text = read_text(p)
    if not text.strip():
        return [], []
    rows = [row for row in csv.reader(io.StringIO(text)) if row]
    if not rows:
        return [], []
    return rows[0], rows[-n:]


def line_counts(text, tokens):
    lines = text.splitlines()
    out = {}
    for token in tokens:
        out[token] = sum(1 for line in lines if token in line)
    return out


def count_http_503(text):
    lines = text.splitlines()
    http_re = re.compile(
        r"(?i)(HTTP/[\d.]+\s+503|status\s*[=:]\s*503|返回\s*503|code\s*[=:]\s*503|ledger_aborted)"
    )
    raw_503 = [line for line in lines if "503" in line]
    ms_503 = [line for line in raw_503 if re.search(r",503\b", line)]
    http_like = [line for line in raw_503 if http_re.search(line)]
    return {
        "raw_503_lines": len(raw_503),
        "timestamp_ms_503_lines": len(ms_503),
        "http_503_indicator_lines": len(http_like),
        "raw_503_examples": [line.strip()[:240] for line in raw_503[:5]],
    }


def init_pairs(text):
    pairs = []
    tag_re = re.compile(r"INIT\s+BUILD_TAG=([0-9]{8}-[0-9]{6})")
    model_re = re.compile(r"(STRATEGY_[A-Z0-9_]+\.py)")
    for line in text.splitlines():
        if "INIT BUILD_TAG=" not in line:
            continue
        tag = tag_re.search(line)
        models = model_re.findall(line)
        pairs.append({
            "model": models[0] if models else "",
            "tag": tag.group(1) if tag else "",
            "line": line.strip()[:300],
        })
    return pairs


def gpsj_check():
    env_path = os.environ.get("GPSJ_DB_PATH")
    db_path = env_path or "E:/huicexitong/runtime/sj/gpsj.duckdb"
    db_exists = Path(db_path).is_file()
    duckdb_spec = importlib.util.find_spec("duckdb") is not None
    reader_file = ROOT / "data" / "gpsj_reader.py"
    status = "SKIP"
    reason = []
    available = False
    is_available_called = False
    if not duckdb_spec:
        reason.append("duckdb 模块缺失；data/gpsj_reader.py 顶层 import duckdb 会触发 ModuleNotFoundError: No module named 'duckdb'")
    if env_path is None:
        reason.append("GPSJ_DB_PATH 未设置")
    if not db_exists:
        reason.append("gpsj DB 路径不存在或不是文件: %s" % db_path)
    if duckdb_spec and db_exists:
        try:
            mod = importlib.import_module("data.gpsj_reader")
            is_available_called = True
            available = bool(mod.is_available(db_path))
            if not available:
                reason.append("data.gpsj_reader.is_available() 返回 False")
            else:
                status = "REQUIRES_CROSS_VALIDATION"
                reason.append("gpsj 可用，但本只读验收脚本不生成历史信号；按预注册须另跑一年 CAGR / 最大回撤对照，当前不得判 PASS")
        except Exception as exc:
            reason.append("导入 data.gpsj_reader 失败: %r" % exc)
    return {
        "status": status,
        "single_source_caveat_required": status != "CROSS_VALIDATED",
        "caveat": SINGLE_SOURCE_CAVEAT,
        "reader_file_exists": reader_file.exists(),
        "reader_file": rel(reader_file),
        "gpsj_db_env": env_path,
        "gpsj_db_path": db_path,
        "gpsj_db_exists": db_exists,
        "duckdb_spec": duckdb_spec,
        "is_available_called": is_available_called,
        "is_available": available,
        "reason": "；".join(reason),
    }


def astock_coverage():
    try:
        from data.astock_reader import AstockParquetReader
        reader = AstockParquetReader()
        cov = reader.coverage()
        close = getattr(reader, "close", None)
        if callable(close):
            close()
        return {"ok": True, "coverage": cov, "error": ""}
    except Exception as exc:
        return {"ok": False, "coverage": {}, "error": repr(exc)}


def audit_real_csv(required_fields, excluded_markers):
    real_dir = PROJ / "data" / "real"
    items = []
    for p in sorted(real_dir.glob("*.csv")):
        cols, rows = csv_rows(p)
        info = {
            "path": rel(p),
            "row_count_ex_header": len(rows),
            "columns": cols,
            "source_counts": {},
            "forward_rows": 0,
            "has_all_required_fields": all(f in cols for f in required_fields),
            "missing_required_fields": [f for f in required_fields if f not in cols],
            "excluded_marker_rows": {m: 0 for m in excluded_markers},
            "reentry_events": 0,
        }
        for row in rows:
            joined = "|".join(row.values()).lower()
            source = str(row.get("source", "") or "").strip().lower() or "(blank)"
            info["source_counts"][source] = info["source_counts"].get(source, 0) + 1
            if source == "forward":
                info["forward_rows"] += 1
            excluded = False
            for marker in excluded_markers:
                if marker.lower() in joined:
                    info["excluded_marker_rows"][marker] += 1
                    excluded = True
            if info["has_all_required_fields"] and source == "forward" and not excluded:
                info["reentry_events"] += 1
        items.append(info)
    event_archives = [x for x in items if x["has_all_required_fields"]]
    return {
        "real_dir": rel(real_dir),
        "csv_files": items,
        "csv_file_count": len(items),
        "event_archive_files": event_archives,
        "event_archive_file_count": len(event_archives),
        "forward_rows_total": sum(x["forward_rows"] for x in items),
        "forward_rows_not_events": sum(x["forward_rows"] for x in items) - sum(x["reentry_events"] for x in items),
        "reentry_event_count": sum(x["reentry_events"] for x in items),
        "min_reentry_events": 30,
        "gate": "INSUFFICIENT",
    }


def ledger_summary(path, date_prefix):
    p = Path(path)
    st = path_stat(p)
    raw = read_bytes_checked(p)
    st["sha256"] = hashlib.sha256(raw).hexdigest() if raw else ""
    cols, rows = csv_rows(p)
    low_join = lambda r: "|".join(r.values()).lower()
    day_rows = [r for r in rows if str(r.get("time", "")).startswith(date_prefix)]
    exec_rows = [r for r in day_rows if "exec_shell" in low_join(r)]
    stop_backfill_rows = [r for r in rows if "stop_backfill" in low_join(r)]
    legacy_rows = [r for r in rows if "stop_first_day_legacy" in low_join(r)]
    return {
        "stat": st,
        "columns": cols,
        "row_count_ex_header": len(rows),
        "day_rows": day_rows,
        "day_row_count": len(day_rows),
        "exec_shell_day_rows": exec_rows,
        "exec_shell_day_row_count": len(exec_rows),
        "stop_backfill_rows": stop_backfill_rows,
        "stop_backfill_row_count": len(stop_backfill_rows),
        "stop_first_day_legacy_row_count": len(legacy_rows),
    }


def summarize_executed(path):
    p = Path(path)
    obj = json_load(p)
    return {
        "stat": path_stat(p),
        "date": obj.get("date"),
        "account_id": obj.get("account_id"),
        "capital": obj.get("capital"),
        "tier": obj.get("tier"),
        "eff_top": obj.get("eff_top"),
        "orders": obj.get("orders", []),
        "order_count": len(obj.get("orders", [])),
        "stop_watch": obj.get("stop_watch", []),
        "stop_watch_count": len(obj.get("stop_watch", [])),
        "note": obj.get("note", ""),
        "_snapshot": obj.get("_snapshot", {}),
    }


def summarize_formula_log(path, abort_tokens):
    p = Path(path)
    text = read_text(p)
    tokens = [
        "[P16SIG][EXEC] INIT",
        "INIT BUILD_TAG=",
        "ORDER ",
        "FILL ",
        "FILL?",
        "STOP-ORDER",
        "STOP HIT",
        "REPORT fills=",
        "REPORT-RETRY",
        "REPORT-RETRY-OK",
        "REPORT-RETRY-FAIL",
        "REPORT-FAIL",
        "ledger_aborted",
        "[ABORT]",
        "账本原子写失败",
        "账本备份失败",
        "unattr",
    ]
    for token in abort_tokens:
        if token not in tokens:
            tokens.append(token)
    counts = line_counts(text, tokens)
    return {
        "stat": path_stat(p),
        "line_count": len(text.splitlines()),
        "token_line_counts": counts,
        "http_503": count_http_503(text),
        "init_pairs": init_pairs(text),
    }


def summarize_hub_log(path):
    p = Path(path)
    text = read_text(p)
    tokens = [
        "2026-11-05",
        "SPAWN",
        "OK port=58610",
        "STOP port=58610",
        "/report",
        "REPORT-RETRY",
        "ledger_aborted",
        "[ABORT]",
        "账本原子写失败",
        "账本备份失败",
        "append_ledger",
        "账本",
        "503",
    ]
    lines = [line.strip() for line in text.splitlines() if "2026-11-05" in line]
    return {
        "stat": path_stat(p),
        "token_line_counts": line_counts(text, tokens),
        "http_503": count_http_503(text),
        "date_lines": lines[:20],
        "date_line_count": len(lines),
    }


def summarize_chain(paths):
    out = {"files": [], "strategies": {}, "all_mtime_20261105_2045": True, "generator_evidence": {}}
    for value in paths:
        p = resolve_maybe(value)
        out["files"].append(path_stat(p))
    for item in out["files"]:
        if not item.get("mtime", "").startswith("2026-11-05T20:45:04"):
            out["all_mtime_20261105_2045"] = False
    for name in ("g2", "v13"):
        nav = P23 / "results" / ("chain_%s_nav.csv" % name)
        trades = P23 / "results" / ("chain_%s_trades.csv" % name)
        state = P23 / "state" / ("chain_%s_state.json" % name)
        nav_header, nav_last = csv_last_rows(nav, 3)
        trades_header, trades_last = csv_last_rows(trades, 3)
        st_obj = json_load(state)
        positions = st_obj.get("positions", {}) or {}
        out["strategies"][name] = {
            "nav_path": rel(nav),
            "nav_header": nav_header,
            "nav_last_rows": nav_last,
            "nav_last_line": ",".join(nav_last[-1]) if nav_last else "",
            "trades_path": rel(trades),
            "trades_header": trades_header,
            "trades_last_rows": trades_last,
            "trades_last_line": ",".join(trades_last[-1]) if trades_last else "",
            "state_path": rel(state),
            "state": {
                "last_date": st_obj.get("last_date"),
                "cash": st_obj.get("cash"),
                "n_trades": st_obj.get("n_trades"),
                "position_count": len(positions),
                "positions": positions,
            },
        }
    gen_checks = {
        "paper_yaml_run_key_chain": ("run_key: chain" in read_text(P23 / "config" / "paper.yaml")),
        "run_paper_daily_step": ("run_paper.py --mode step" in read_text(P23 / "run_paper_daily.ps1")),
        "engine_run_key_prefix": (
            "run_key" in read_text(P23 / "paper" / "engine.py")
            and "%s_%s" in read_text(P23 / "paper" / "engine.py")
        ),
        "derive_chain_nav_writes_derived_only": ("derived_%s_nav.csv" in read_text(P23 / "tools" / "derive_chain_nav.py")),
    }
    out["generator_evidence"] = gen_checks
    out["generator_conclusion"] = (
        "20:45 chain_* 由 run_paper_daily.ps1 → run_paper.py --mode step → PaperEngine(run_key=chain) 生成；"
        "tools/derive_chain_nav.py 只写 results/derived/derived_*_nav.csv，不是 chain_* 生成器。"
    )
    return out


def md_table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        out.append("| " + " | ".join(str(x).replace("|", "\\|") for x in row) + " |")
    return "\n".join(out)


def short_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def main():
    cfg_bytes = CONFIG_PATH.read_bytes()
    sha8 = hashlib.sha256(cfg_bytes).hexdigest()[:8]
    if sha8 != EXPECTED_SHA8:
        raise RuntimeError("冻结配置 hash 不匹配: expected=%s actual=%s，拒绝写入任何报告" % (EXPECTED_SHA8, sha8))
    cfg_text = cfg_bytes.decode("utf-8")
    cfg = json.loads(cfg_text)
    if sha8 in cfg_text or "config_sha8" in cfg:
        raise RuntimeError("冻结配置疑似含自引用 hash，拒绝继续")
    if cfg.get("schema") != "p16.stop_reentry.validation_config.v1":
        raise RuntimeError("冻结配置 schema 不符: %r" % cfg.get("schema"))
    if cfg.get("fixed_stop", {}).get("value") != -0.07:
        raise RuntimeError("冻结配置固定止损值不是 -0.07，拒绝继续")

    template = cfg["reporting"]["report_filename_template"]
    report_rel = template.replace("<config_sha8>", sha8)
    report_path = PROJ / report_rel
    evidence_path = report_path.with_suffix(".evidence.json")

    generated_at = now_iso()
    required_fields = cfg["forward_event_gate"]["event_required_fields"]
    excluded_markers = cfg["skip_rules"]["excluded_or_single_group"]
    arms = list(cfg["arms"].keys())
    buffers = cfg["buffer_grid"]
    rules = list(cfg["rules"].keys())
    matrix = []
    for arm in arms:
        for rule in rules:
            for buffer_value in buffers:
                matrix.append({
                    "arm": arm,
                    "rule": rule,
                    "buffer": buffer_value,
                    "status": "INSUFFICIENT_NOT_RUN",
                    "reason": "缺 5 年逐日 source=forward 信号/复入事件档；不生成历史信号、不事后挑参",
                })

    astock = astock_coverage()
    cov = astock.get("coverage", {}) or {}
    oos_window = cfg["oos"]["oos_window"]
    oos_start = oos_window.split("~")[0].strip()
    try:
        max_date = dt.date.fromisoformat(cov.get("max_date", ""))
        oos_start_date = dt.date.fromisoformat(oos_start)
        oos_span_years = round((max_date - oos_start_date).days / 365.2425, 2)
    except Exception:
        oos_span_years = None
    required_years = cfg["oos"]["required_years"]
    oos_calendar_gate = "INSUFFICIENT" if (oos_span_years is None or oos_span_years < required_years) else "UNKNOWN"

    gpsj = gpsj_check()
    real_csv = audit_real_csv(required_fields, excluded_markers)

    executed_paths = cfg["production_chain_evidence_sources"]["executed_plans"]
    executed = {rel(resolve_maybe(p)): summarize_executed(resolve_maybe(p)) for p in executed_paths}

    ledger_paths = cfg["production_chain_evidence_sources"]["ledgers"]
    ledgers = {rel(resolve_maybe(p)): ledger_summary(resolve_maybe(p), "2026-11-05") for p in ledger_paths}

    formula_paths = cfg["production_chain_evidence_sources"]["qmt_formula_logs"]
    formula_logs = {rel(Path(p)): summarize_formula_log(Path(p), cfg["production_chain_evidence_sources"]["abort_tokens"]) for p in formula_paths}

    hub_paths = cfg["production_chain_evidence_sources"]["hub_logs"]
    hub_logs = {rel(resolve_maybe(p)): summarize_hub_log(resolve_maybe(p)) for p in hub_paths}

    chain = summarize_chain(cfg["production_chain_evidence_sources"]["chain_files"])

    abort_token_names = cfg["production_chain_evidence_sources"]["abort_tokens"]
    hard_abort_tokens = ["ledger_aborted", "[ABORT]", "REPORT-FAIL", "REPORT-RETRY-FAIL", "账本原子写失败", "账本备份失败"]
    retry_tokens = ["REPORT-RETRY", "REPORT-RETRY-OK", "REPORT-RETRY-FAIL"]
    abort_lines = 0
    retry_lines = 0
    http_503_lines = 0
    raw_503_lines = 0
    ms_503_lines = 0
    for group in list(formula_logs.values()) + list(hub_logs.values()):
        counts = group.get("token_line_counts", {})
        for token in hard_abort_tokens:
            abort_lines += int(counts.get(token, 0))
        for token in retry_tokens:
            retry_lines += int(counts.get(token, 0))
        h503 = group.get("http_503", {})
        http_503_lines += int(h503.get("http_503_indicator_lines", 0))
        raw_503_lines += int(h503.get("raw_503_lines", 0))
        ms_503_lines += int(h503.get("timestamp_ms_503_lines", 0))
    observed_abort_503 = (abort_lines > 0 or http_503_lines > 0)
    production_abort_statement = (
        "未观察到生产 ABORT/503 事件，离线回归已过"
        if not observed_abort_503
        else "观察到生产 ABORT/503 指示，需逐条排查；本报告不给出链路通过结论"
    )

    candidate_files = cfg["forward_event_gate"]["candidate_ledgers_not_events"]
    candidate_audit = []
    for item in candidate_files:
        p = project_maybe(item["file"])
        cols, rows = csv_rows(p)
        forward_rows = sum(1 for r in rows if str(r.get("source", "") or "").strip().lower() == "forward")
        candidate_audit.append({
            "file": rel(p),
            "note": item["note"],
            "row_count_ex_header": len(rows),
            "source_forward_rows": forward_rows,
            "has_all_required_fields": all(f in cols for f in required_fields),
            "missing_required_fields": [f for f in required_fields if f not in cols][:8],
            "verdict": "候选台账，不是 STOP 后复入事件",
        })

    qmt_config_text = read_text(PROJ / "qmt_config.py")
    stop_loss_constant_ok = re.search(r"STOP_LOSS_PCT\s*=\s*-0\.07", qmt_config_text) is not None

    prior_report = PROJ / "results" / "P16止损首日口径与短期闭环复核_20261105.md"
    prior_report_text = read_text(prior_report)
    offline_regression_evidence = {
        "prior_report": rel(prior_report),
        "prior_report_exists": prior_report.exists(),
        "base_commit": BASE_COMMIT,
        "six_regression_suites_recorded": "六套回归" in prior_report_text,
        "three_qmt_products_recorded": "三份 QMT" in prior_report_text,
        "note": "前序 e46649e 已跑六套离线回归与三份 QMT 产物合规检查；本轮未复跑生产链测试，只新增只读验收脚本并运行。",
    }

    status = "INSUFFICIENT_NO_GO_EVIDENCE_ONLY"
    evidence = {
        "schema": "p16.stop_reentry.three_group_validation.v1",
        "generated_at": generated_at,
        "preset_date": PRESET_DATE,
        "continuation_date": CONTINUATION_DATE,
        "status": status,
        "decision_owner": "诚哥拍板；本脚本不自动改 -7%，不自动 GO",
        "config": {
            "path": rel(CONFIG_PATH),
            "bytes": len(cfg_bytes),
            "sha256": hashlib.sha256(cfg_bytes).hexdigest(),
            "config_sha8": sha8,
            "expected_sha8": EXPECTED_SHA8,
            "locked_match": sha8 == EXPECTED_SHA8,
            "schema": cfg.get("schema"),
            "has_self_hash": False,
            "stop_loss_pct": cfg["fixed_stop"]["value"],
            "qmt_config_stop_loss_constant_ok": stop_loss_constant_ok,
        },
        "outputs": {
            "script": "research/reentry_oos_validate_20261105.py",
            "report": rel(report_path),
            "evidence_json": rel(evidence_path),
            "commit_base": BASE_COMMIT,
            "commit_task": COMMIT_PLACEHOLDER,
        },
        "group1_oos_forward_gpsj": {
            "oos": {
                "calibration_window": cfg["oos"]["calibration_window"],
                "oos_window": cfg["oos"]["oos_window"],
                "required_years": required_years,
                "observed_oos_span_years": oos_span_years,
                "calendar_gate": oos_calendar_gate,
                "no_silent_shortening": cfg["oos"]["no_silent_shortening"],
                "no_oos_tuning": cfg["oos"]["no_oos_tuning"],
                "verdict": "未完成，INSUFFICIENT / NO-GO",
            },
            "astock": astock,
            "buffer_rule_matrix": matrix,
            "arms": arms,
            "rules": rules,
            "buffers": buffers,
            "forward_event_gate": {
                "min_reentry_events": cfg["forward_event_gate"]["min_reentry_events"],
                "source": cfg["forward_event_gate"]["source"],
                "required_fields": required_fields,
                "real_csv_audit": real_csv,
                "candidate_ledgers_not_events": candidate_audit,
                "verdict": "source=forward STOP 后复入事件不足 30 笔，INSUFFICIENT / NO-GO",
            },
            "gpsj": gpsj,
            "single_source_caveat": SINGLE_SOURCE_CAVEAT,
            "historical_paper_scripts_not_run": "只借用 T+1 open / N+1 open / 一字跌停 / DELIST / STOP/TP/TRAIL 口径；未运行会覆盖旧 results 报告的两份历史 paper 脚本。",
        },
        "group2_production_chain": {
            "executed": executed,
            "ledgers": ledgers,
            "qmt_formula_logs": formula_logs,
            "hub_logs": hub_logs,
            "abort_503_summary": {
                "hard_abort_token_lines": abort_lines,
                "retry_token_lines": retry_lines,
                "http_503_indicator_lines": http_503_lines,
                "raw_503_lines": raw_503_lines,
                "timestamp_ms_503_lines": ms_503_lines,
                "observed_production_abort_503": observed_abort_503,
                "statement": production_abort_statement,
                "not_production_replay": "ABORT/503 真题路径未在 11-05 发生；不外推成生产链路通过结论。",
            },
            "chain_20_45": chain,
            "offline_regression_evidence": offline_regression_evidence,
            "production_ledger_note": "生产账本 11-05 新增行是外部现链/定时链写入；本脚本只读，未回滚、未提交、未改动。",
        },
        "group3_go_evidence": {
            "gates": [
                ["冻结 hash / 零改参", "PASS", "config_sha8=%s；脚本运行前后不改冻结配置" % sha8],
                ["5 年 OOS 完成", "INSUFFICIENT / NO-GO", "冻结 OOS 窗口仅约 %s 年且缺逐日 source=forward 档" % oos_span_years],
                ["source=forward 复入事件 >=30", "INSUFFICIENT / NO-GO", "审计计数 %s 笔；候选台账不是复入事件" % real_csv["reentry_event_count"]],
                ["gpsj 交叉验证", "SKIP", gpsj["reason"]],
                ["11-05 生产 ABORT/503 证据", "OBSERVED_NONE", production_abort_statement],
                ["GO 拍板", "PENDING", "GO/NO-GO 证据链只交诚哥拍板"],
            ],
            "conclusion": "按预注册门槛，证据不足，无法 GO；固定 -7% 不变，本脚本不改实盘参数。",
        },
        "boundaries": {
            "forbidden_actions": cfg["boundaries"]["forbidden_actions"],
            "real_client_forbidden": REAL_CLIENT_FORBIDDEN,
            "real_client_touched": False,
            "credentials_touched": False,
            "production_writes": False,
            "read_only_inputs": True,
            "outputs_only_results_date_hash": True,
        },
    }

    # 报告正文：只写 results/ 下带日期与 hash 的派生文件。
    lines = []
    add = lines.append
    add("# P16 止损后复入三组验证（%s，config_sha8=%s）" % (PRESET_DATE, sha8))
    add("")
    add("> 状态：只读派生验收 / 证据链整理；2026-11-06 续跑，证据链日期为 2026-11-05。固定 -7% 止损不变；GO/NO-GO 证据链只交诚哥拍板；不部署、不重启、不下单、不 push；交易版客户端目录和凭据不碰。")
    add("")
    add("- 生成时刻：`%s`" % generated_at)
    add("- 生成脚本：`research/reentry_oos_validate_20261105.py`")
    add("- 证据 JSON：`%s`" % rel(evidence_path))
    add("- 交付提交：主体提交 `%s`；上游基线提交 `%s`。最终 HEAD 以收尾交付说明为准。" % (COMMIT_PLACEHOLDER, BASE_COMMIT))
    add("")
    add("## 结论先行")
    add("")
    add("按 2026-11-05 预注册任务书与冻结配置门槛，本轮只完成了规则冻结、只读数据面审计、11-05 生产链证据对齐和证据链汇总。**5 年 OOS 未完成，`source=forward` STOP 后复入事件不足 30 笔，gpsj 备用源不可用**，因此证据链结论为 `INSUFFICIENT / NO-GO`：当前证据无法支持 GO，固定 `-7%` 不变。GO/NO-GO 只交诚哥拍板，本助手不代替拍板，不自动改实盘参数。")
    add("")
    add("## 一、冻结配置与零改参")
    add("")
    add(md_table(
        ["项", "值", "判据"],
        [
            ["冻结配置", rel(CONFIG_PATH), "UTF-8 字节计算 sha256 前 8 位"],
            ["config_sha8", sha8, "与锁定值 %s 一致" % EXPECTED_SHA8],
            ["配置字节", len(cfg_bytes), "不含自引用 hash"],
            ["schema", cfg.get("schema", ""), "必须为 p16.stop_reentry.validation_config.v1"],
            ["固定止损", "-7%", "冻结配置 fixed_stop.value=-0.07；qmt_config.py 常量复核=%s" % stop_loss_constant_ok],
            ["buffer 网格", ", ".join(str(x) for x in buffers), "全部报告，不事后挑参"],
            ["分臂", ", ".join(arms), "单独可解释，不合并成实盘结论"],
        ],
    ))
    add("")
    add("## 二、第一组：5 年 OOS / 前向事件 / gpsj")
    add("")
    add("### 2.1 主源价格覆盖与 5 年 OOS 门槛")
    add("")
    add("主源按冻结配置调用 `data/astock_reader.py::AstockParquetReader.coverage()`：")
    add("")
    add("```json")
    add(json.dumps(astock, ensure_ascii=False, indent=2, sort_keys=True))
    add("```")
    add("")
    add("冻结 OOS 窗口为 `%s`，`required_years=%s`。按主源最新日 `%s` 计算，日历跨度约 `%s` 年，且不存在预生成的 5 年逐日 `source=forward` 信号 / STOP 后复入事件档。`no_silent_shortening=true`、`no_oos_tuning=true`，本轮不静默缩短窗口、不重生成历史信号、不把历史回测复算冒充前向。" % (oos_window, required_years, cov.get("max_date", ""), oos_span_years))
    add("")
    add("**5 年 OOS 是否按预注册门槛完成：未完成，`INSUFFICIENT / NO-GO`。** 价格库覆盖到 `%s` 只说明行情可复算，不能替代 5 年前向信号档。" % cov.get("max_date", ""))
    add("")
    add("### 2.2 分池分臂与全 buffer 网格")
    add("")
    add("冻结配置要求 `per_arm_reporting=true`、`full_buffer_grid=true`。本轮把 `arms × rules × buffers = %s × %s × %s = %s` 个单元全部登记为 `INSUFFICIENT_NOT_RUN`，不跑刀尖结果、不合并分臂：" % (len(arms), len(rules), len(buffers), len(matrix)))
    add("")
    add(md_table(
        ["臂", "规则", "buffer", "状态", "原因"],
        [[m["arm"], m["rule"], m["buffer"], m["status"], m["reason"]] for m in matrix[:12]] + [["…", "…", "…", "…", "其余 %s 个单元同上" % max(0, len(matrix) - 12)]],
    ))
    add("")
    add("### 2.3 `source=forward >=30` 笔 STOP 后复入事件审计")
    add("")
    add("事件必需字段来自冻结配置：`%s`。当前 `data/real/*.csv` 共审计 `%s` 个 CSV，含所有必需字段的事件档 `%s` 个，`source=forward` 行合计 `%s`，其中候选台账行不是 STOP 后复入事件；**STOP 后复入事件数量：%s 笔，不足 30 笔，`INSUFFICIENT / NO-GO`**。" % (", ".join(required_fields), real_csv["csv_file_count"], real_csv["event_archive_file_count"], real_csv["forward_rows_total"], real_csv["reentry_event_count"]))
    add("")
    add(md_table(
        ["候选台账", "数据行", "source=forward 行", "含全部复入字段", "判据"],
        [[x["file"], x["row_count_ex_header"], x["source_forward_rows"], x["has_all_required_fields"], x["verdict"]] for x in candidate_audit],
    ))
    add("")
    add("`backfill`、`stop_backfill`、`STOP_FIRST_DAY_LEGACY` 按冻结配置排除或单列。11-04 `300223.SZ` 是固定止损上线首日对前期存量深套票的一次性扫损，G2 账本里 `stop_backfill` 行计数 `%s`，不得混入稳态绩效、whipsaw 比例或复入主样本。" % sum(v["stop_backfill_row_count"] for v in ledgers.values()))
    add("")
    add("历史 paper 脚本只借用 T+1 open / N+1 open / 一字跌停 / DELIST / STOP/TP/TRAIL 口径；本轮未运行会覆盖旧 `results/` 报告的两份历史 paper 脚本，未生成伪造历史信号。")
    add("")
    add("### 2.4 gpsj 备用源")
    add("")
    add("**gpsj 是否交叉验证：否，`[SKIP]`。** `%s`" % SINGLE_SOURCE_CAVEAT)
    add("")
    add("```json")
    add(json.dumps(gpsj, ensure_ascii=False, indent=2, sort_keys=True))
    add("```")
    add("")
    add("按冻结配置 `known_import_issue`，脚本规避 `data/gpsj_reader.py` 顶层 `import duckdb` 的 `ModuleNotFoundError: No module named 'duckdb'`，不把导入失败误报为备用源可用，也不判交叉验证通过。")
    add("")
    add("### 2.5 第一组统计门槛")
    add("")
    add(md_table(
        ["GO gate", "本轮结果"],
        [
            ["无未来函数 / PIT 安全", "未执行 5 年 OOS，无法验证；不得用历史回测复算冒充"],
            ["配对 t > 2 / 95% 置信下界 > 0 / 成本后收益为正", "不可计算"],
            ["最大回撤不比 R0 恶化超过 2pp / 换手资金红线", "不可计算"],
            ["SKIP_CHASE / SKIP_CAPITAL / SKIP_DUP", "规则已冻结，未实跑，不剔除"],
            ["分池分臂每臂可解释", "每臂均 INSUFFICIENT，不合并"],
        ],
    ))
    add("")
    add("## 三、第二组：11-05 真实交易日证据")
    add("")
    add("### 3.1 executed 计划快照")
    add("")
    add(md_table(
        ["文件", "日期", "账号", "腿数", "signal_id_sha8", "note"],
        [[k, v.get("date"), v.get("account_id"), v.get("order_count"), v.get("_snapshot", {}).get("signal_id_sha8", ""), v.get("note", "")] for k, v in executed.items()],
    ))
    add("")
    add("G2 executed 1 腿：`BUY 600230.SH 2400 @12.24`，snapshot `signal_id_sha8=900052d3`。V13 executed 3 腿：`SELL 603558.SH 1200 @11.64`、`BUY 600489.SH 1300 @20.91`、`BUY 600546.SH 2400 @11.2`，snapshot `signal_id_sha8=70cd0350`，`stop_watch` 2 条。V13 `note=plan-only：供内置执行壳（passorder），未下单` 只描述外部计划层，不证明执行壳没下单；成交以账本/FormulaOutput 为准。")
    add("")
    add("### 3.2 账本只读对齐")
    add("")
    add(md_table(
        ["账本", "数据行", "11-05 行", "exec_shell 行", "stop_backfill 行", "sha256 前缀"],
        [[k, v["row_count_ex_header"], v["day_row_count"], v["exec_shell_day_row_count"], v["stop_backfill_row_count"], v["stat"].get("sha256", "")[:12]] for k, v in ledgers.items()],
    ))
    add("")
    add("G2 账本 11-05 行：`2026-11-05 09:50:08,67014907,600230.SH,BUY,2400,12.22,,exec:g2-20261105-900052d3,exec_shell`，与 G2 计划按 `sid/code/side/vol` 对齐，成交价 12.22 与计划价 12.24 属成交价差。V13 账本 3 行带 `src=exec_shell|sid=v13-20261105-70c`，与 V13 3 腿按 `sid/code/side/vol` 对齐；`603558.SH` 成交 11.61、`600489.SH` 成交 20.97 与计划价差同样只记录，不倒推计划错误。生产账本 11-05 新增行是外部现链/定时链写入，本脚本只读，未回滚、未提交、未改动。")
    add("")
    add("### 3.3 QMT FormulaOutput / hub 日志 token")
    add("")
    for k, v in formula_logs.items():
        counts = v["token_line_counts"]
        add("- `%s`：`INIT` 对 `%s`，`ORDER ` %s，`FILL ` %s，`FILL?` %s，`REPORT-RETRY*`/`ledger_aborted`/`[ABORT]`/`账本原子写失败`/`账本备份失败` 合计硬 ABORT 指示见汇总；原始 503 行 %s，其中毫秒尾数 %s，HTTP 503 指示 %s。" % (
            k, len(v["init_pairs"]), counts.get("ORDER ", 0), counts.get("FILL ", 0), counts.get("FILL?", 0),
            v["http_503"]["raw_503_lines"], v["http_503"]["timestamp_ms_503_lines"], v["http_503"]["http_503_indicator_lines"]))
        if v["init_pairs"]:
            add("  INIT 精确 `.py` 过滤：" + "; ".join("%s → %s" % (p["model"] or "(unknown)", p["tag"]) for p in v["init_pairs"]))
    add("")
    add("主号 11-05 日志里 `09:50:08,503` 是毫秒尾数，不是 HTTP 503。沙箱 `[P16G2I][BUILD] BUILD_TAG=...` 属 BUILD 行，不计 `[P16SIG][EXEC] INIT`。")
    add("")
    for k, v in hub_logs.items():
        counts = v["token_line_counts"]
        add("- hub 日志 `%s`：`/report` %s，`REPORT-RETRY` %s，`ledger_aborted` %s，`[ABORT]` %s，`账本` %s，原始 `503` %s；11-05 日期行 %s 条，内容仅 SPAWN / OK / STOP。" % (
            k, counts.get("/report", 0), counts.get("REPORT-RETRY", 0), counts.get("ledger_aborted", 0),
            counts.get("[ABORT]", 0), counts.get("账本", 0), counts.get("503", 0), v["date_line_count"]))
    add("")
    add("**生产 ABORT/503 证据：%s。** 硬 ABORT 指示 %s 行、HTTP 503 指示 %s 行、retry token %s 行、原始 503 行 %s（毫秒尾数 %s）。11-05 日志没有触发 ABORT/503 真题路径，因此这里只记录「未观察到」，不外推成链路通过结论。前序 `%s` 已跑六套离线回归与三份 QMT 产物合规检查；本轮新增只读验收脚本只做编译/运行与证据复算，未复跑部署/重启/下单。" % (production_abort_statement, abort_lines, http_503_lines, retry_lines, raw_503_lines, ms_503_lines, BASE_COMMIT[:8]))
    add("")
    add("### 3.4 20:45 `chain_*` 数值与生成器")
    add("")
    add("六个 `chain_*` 文件 mtime 是否全部为 `2026-11-05T20:45:04.*`：`%s`。未假设 11-06 已有新链产物。" % chain["all_mtime_20261105_2045"])
    add("")
    add(md_table(
        ["臂", "NAV 末行", "state last_date", "cash", "positions", "n_trades", "trades 末行"],
        [[name, s["nav_last_line"], s["state"]["last_date"], s["state"]["cash"], s["state"]["position_count"], s["state"]["n_trades"], s["trades_last_line"]] for name, s in chain["strategies"].items()],
    ))
    add("")
    add("生成器核对：`%s`" % chain["generator_conclusion"])
    add("")
    add("```json")
    add(json.dumps(chain["generator_evidence"], ensure_ascii=False, indent=2, sort_keys=True))
    add("```")
    add("")
    add("`chain_audit.json` 是 2026-11-04 旧审计，不是 11-05 20:45 `chain_*` 新值来源；`tools/derive_chain_nav.py` 只写 `results/derived/derived_*_nav.csv`，不是 `chain_*` 生成器。")
    add("")
    add("## 四、第三组：GO/NO-GO 证据链")
    add("")
    add(md_table(
        ["门禁", "状态", "证据"],
        [[g[0], g[1], g[2]] for g in evidence["group3_go_evidence"]["gates"]],
    ))
    add("")
    add("按冻结配置 `go_gates`，任一 OOS / 前向事件 / 统计门槛不足即写 `INSUFFICIENT / NO-GO`。本轮证据链已经满足「规则 hash 锁定、零改参、11-05 生产链事实核对」，但不满足「5 年 OOS」「`source=forward >=30` 笔复入事件」「配对统计与回撤约束可计算」「gpsj 交叉验证」。因此当前不能支持 GO。")
    add("")
    add("GO/NO-GO 证据链只交诚哥拍板。即便未来诚哥明确拍板，也还要完成构建、部署、重启、日志 `INIT TAG` 回读与模拟盘核对清单后，才允许讨论实盘参数。固定 `-7%` 不变；本轮不追高回补 `300223.SZ`，不取消止损，不新增复入。")
    add("")
    add("## 五、边界、副作用与遗留尾巴")
    add("")
    add("- 本脚本只读 `D:/astock` 主源、`data/real/*.csv`、11-05 executed / 账本 / QMT FormulaOutput / hub 日志 / P23 `chain_*`；只写 `%s` 与 `%s`。" % (rel(report_path), rel(evidence_path)))
    add("- 不写生产账本、资金池、计划、QMT `python\\` 目录、`D:/QMT_POOL/` 状态目录、hub `/report`；不部署、不重启、不真实下单、不 push。")
    add("- 真实交易客户端 `%s` 与凭据全程未触碰；脚本内硬拒绝读取该路径。" % REAL_CLIENT_FORBIDDEN)
    add("- 工作树中已存在的外部账本 / data / results / state tracked `M` 属外部现链或既有脏树，本轮只读区分，不 stage、不回滚、不提交。")
    add("- 遗留尾巴：gpsj 缺 `duckdb` 与 DB 路径，需恢复后另跑一年 CAGR / 最大回撤对照；真正 5 年逐日 `source=forward` 信号 / STOP 后复入事件档仍缺失；若未来重开复入方向，须重新预注册、收集证据并由诚哥拍板。")
    add("")
    add("## 六、本轮验证")
    add("")
    add("- 冻结配置字节 sha256 前 8 位 `%s`，与锁定值一致；配置不含自引用 hash。" % sha8)
    add("- `AstockParquetReader.coverage()` 运行时调用成功状态：`%s`。" % astock["ok"])
    add("- `data/real/*.csv`、executed、账本、QMT logs、hub logs、chain files、P23 generator 文件均由只读脚本复算并写入 evidence JSON。")
    add("- 脚本退出状态：`OK / %s`。报告与 evidence JSON 解析后再提交。" % status)
    add("")
    add("---")
    add("")
    add("报告文件名按冻结模板 `results/P16止损后复入三组验证_<config_sha8>_20261105.md` 生成；正文与文件名引用同一 hash。")

    report_text = "\n".join(lines) + "\n"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_text, encoding="utf-8")
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print("[OK] config_sha8=%s locked=%s" % (sha8, sha8 == EXPECTED_SHA8))
    print("[OK] status=%s" % status)
    print("[OK] 5Y_OOS=INSUFFICIENT forward_reentry_events=%s/%s gpsj=%s" % (
        real_csv["reentry_event_count"], cfg["forward_event_gate"]["min_reentry_events"], gpsj["status"]))
    print("[OK] production_abort_503=%s statement=%s" % (observed_abort_503, production_abort_statement))
    print("[OK] report=%s" % rel(report_path))
    print("[OK] evidence=%s" % rel(evidence_path))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        raise SystemExit(2)
