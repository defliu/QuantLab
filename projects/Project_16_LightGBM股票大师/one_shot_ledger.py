# coding: utf-8
"""一次性动作幂等账本（B1，2026-11-29）。

用途：任何「只允许发生一次」的实盘动作（如 2026-11-30 G2I 一次性补仓），
在规划前必须先读账本；执行后用当日委托列表对账。账本是 append-only 事件流，
每行一个 JSON 对象，至少包含 `date` / `task` / `stage` / `status` / `order_id`。

设计约束：
  * 原子写：读全量原始字节 → 内存追加 → 同目录 tmp → flush+fsync → os.replace。
    任一步失败原文件零变更，调用方必须按失败处理，不得继续下单。
  * 幂等：去重键 = (date, task, stage, order_id)。重复记录直接返回 written=False；
    同一次动作从 planned → submitted → filled 是不同 stage，会各留一条，形成轨迹。
  * 读前规划：`plan_guard()` / `assert_clear()` 在生成订单前调用。出现
    pending / submitted / partial / success / unknown 一律 blocked（fail-closed），
    只有 failed / canceled / rejected / aborted 才允许重试。
  * 对账：`reconcile()` 用当日委托列表补齐账本缺失的 order_id、记录状态变化；
    `authoritative=True` 时才把账本有、委托列表没有的单标为 unknown（阻断后续规划）。
  * 损坏即阻断：账本出现坏行时 `plan_guard()` 返回 blocked，`append_action()`
    抛 LedgerCorrupt，绝不覆盖或猜测修复。

典型用法：
    from one_shot_ledger import assert_clear, append_action, reconcile
    assert_clear(LEDGER, "20261130", "p16_g2_one_shot_topup")   # 规划前
    append_action(LEDGER, "20261130", "p16_g2_one_shot_topup",
                  "planned", "pending")
    append_action(LEDGER, "20261130", "p16_g2_one_shot_topup",
                  "filled", "success", order_id="123456")
    report = reconcile(LEDGER, "20261130", "p16_g2_one_shot_topup",
                       broker_orders, authoritative=True)

CLI（规划脚本可直接调用，rc=3 表示已执行/进行中，应跳过本轮）：
    python one_shot_ledger.py check --date 20261130 --task p16_g2_one_shot_topup
    python one_shot_ledger.py record --date 20261130 --task ... \
        --stage planned --status pending
    python one_shot_ledger.py reconcile --date 20261130 --task ... \
        --orders orders.json --authoritative
    python one_shot_ledger.py show --date 20261130

本模块只做离线账本，不 import QMT / xtquant，不触碰任何现有交易账本。
"""
from __future__ import print_function

import contextlib
import datetime
import json
import os
import sys
import tempfile
import time

SCHEMA_VERSION = 1

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_LEDGER = os.path.join(ROOT, "data", "one_shot_ledger", "one_shot.jsonl")

LOCK_WAIT_SECONDS = 10.0
LOCK_STALE_SECONDS = 120.0

STAGE_PLANNED = "planned"
STAGE_SUBMITTED = "submitted"
STAGE_PARTIAL = "partial"
STAGE_FILLED = "filled"
STAGE_CANCELED = "canceled"
STAGE_REJECTED = "rejected"
STAGE_ABORTED = "aborted"
STAGE_RECONCILE = "reconcile"
STAGE_DONE = "done"

VALID_STAGES = frozenset((
    STAGE_PLANNED, STAGE_SUBMITTED, STAGE_PARTIAL, STAGE_FILLED,
    STAGE_CANCELED, STAGE_REJECTED, STAGE_ABORTED, STAGE_RECONCILE,
    STAGE_DONE,
))

STATUS_PENDING = "pending"
STATUS_SUCCESS = "success"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_CANCELED = "canceled"
STATUS_REJECTED = "rejected"
STATUS_UNKNOWN = "unknown"

VALID_STATUSES = frozenset((
    STATUS_PENDING, STATUS_SUCCESS, STATUS_PARTIAL, STATUS_FAILED,
    STATUS_CANCELED, STATUS_REJECTED, STATUS_UNKNOWN,
))

# 规划门：这些状态代表「动作已经发生或可能已经发生」，必须挡住第二次规划。
BLOCKING_STATUSES = frozenset((STATUS_PENDING, STATUS_SUCCESS,
                               STATUS_PARTIAL, STATUS_UNKNOWN))
# 允许重试的终态（明确没有成交 / 明确失败）。
RETRYABLE_STATUSES = frozenset((STATUS_FAILED, STATUS_CANCELED, STATUS_REJECTED))


class LedgerError(Exception):
    """账本基类异常。"""


class LedgerCorrupt(LedgerError):
    """账本存在坏行 / 必填字段缺失，拒绝继续。"""


class LedgerBusy(LedgerError):
    """锁竞争超时；调用方必须放弃本轮，不得裸写。"""


class LedgerWriteError(LedgerError):
    """原子写失败；原文件保持不变。"""


class OneShotAlreadyDone(LedgerError):
    """规划门判定已执行 / 进行中 / 状态未知。"""

    def __init__(self, guard):
        self.guard = guard
        LedgerError.__init__(self, guard.get("reason") or "one_shot_blocked")


def normalize_date(date):
    """接受 date / 'YYYYMMDD' / 'YYYY-MM-DD'，统一返回 'YYYYMMDD'。"""
    if isinstance(date, datetime.datetime):
        date = date.date()
    if isinstance(date, datetime.date):
        return date.strftime("%Y%m%d")
    s = str(date or "").strip()
    if len(s) == 8 and s.isdigit():
        try:
            datetime.datetime.strptime(s, "%Y%m%d")
        except ValueError:
            raise LedgerError("非法日期: %r" % (date,))
        return s
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        try:
            return datetime.datetime.strptime(s, "%Y-%m-%d").strftime("%Y%m%d")
        except ValueError:
            pass
    raise LedgerError("非法日期: %r（只接受 YYYYMMDD / YYYY-MM-DD）" % (date,))


def _clean(value):
    return str(value or "").strip()


def _now_ts():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _record_key(rec):
    return (rec.get("date", ""), rec.get("task", ""),
            rec.get("stage", ""),
            rec.get("order_id") or rec.get("strategy_order_id") or "")


def _json_line(rec):
    return json.dumps(rec, ensure_ascii=False, sort_keys=True)


def _atomic_write(path, data):
    """同目录 tmp + fsync + os.replace；失败抛 LedgerWriteError 且不碰原文件。"""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    if not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except OSError as e:
            raise LedgerWriteError("账本目录创建失败: %r" % (e,))
    fd = None
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".one_shot_ledger.",
                                   suffix=".tmp", dir=directory)
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        tmp = None
        _fsync_dir(directory)
    except Exception as e:
        raise LedgerWriteError("账本原子写失败: %r" % (e,))
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _fsync_dir(directory):
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


@contextlib.contextmanager
def file_lock(path, wait=LOCK_WAIT_SECONDS, stale=LOCK_STALE_SECONDS):
    """跨进程互斥锁（O_CREAT|O_EXCL）。残锁超过 stale 秒自动清理。"""
    lock_path = path + ".lock"
    directory = os.path.dirname(os.path.abspath(lock_path)) or "."
    if not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except OSError as e:
            raise LedgerBusy("锁目录创建失败: %r" % (e,))
    deadline = time.time() + max(0.0, float(wait))
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, ("%d %f" % (os.getpid(), time.time())).encode("ascii"))
            finally:
                os.close(fd)
            break
        except OSError:
            try:
                if time.time() - os.path.getmtime(lock_path) > float(stale):
                    os.remove(lock_path)
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                raise LedgerBusy("账本锁竞争超时: %s" % lock_path)
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            os.remove(lock_path)
        except OSError:
            pass


def read_records(path, strict=True):
    """读取账本，返回 (records, issues)。strict=True 时有坏行直接抛 LedgerCorrupt。"""
    records = []
    issues = []
    if not path or not os.path.exists(path):
        return records, issues
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise LedgerCorrupt("账本读取失败: %r" % (e,))
    if not raw:
        return records, issues
    text = raw.decode("utf-8-sig", "replace")
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            issues.append({"line": lineno, "error": "json: %s" % e})
            continue
        if not isinstance(obj, dict):
            issues.append({"line": lineno, "error": "not an object"})
            continue
        missing = [k for k in ("date", "task", "stage", "status", "order_id")
                   if k not in obj]
        if missing:
            issues.append({"line": lineno, "error": "missing %s" % ",".join(missing)})
            continue
        try:
            obj["date"] = normalize_date(obj.get("date"))
        except LedgerError as e:
            issues.append({"line": lineno, "error": str(e)})
            continue
        obj["task"] = _clean(obj.get("task"))
        obj["stage"] = _clean(obj.get("stage"))
        obj["status"] = _clean(obj.get("status"))
        obj["order_id"] = _clean(obj.get("order_id"))
        obj["strategy_order_id"] = _clean(obj.get("strategy_order_id"))
        obj["account_id"] = _clean(obj.get("account_id"))
        if not obj["task"]:
            issues.append({"line": lineno, "error": "empty task"})
            continue
        if obj["stage"] not in VALID_STAGES:
            issues.append({"line": lineno, "error": "unknown stage %r" % obj["stage"]})
            continue
        if obj["status"] not in VALID_STATUSES:
            issues.append({"line": lineno, "error": "unknown status %r" % obj["status"]})
            continue
        records.append(obj)
    if issues and strict:
        raise LedgerCorrupt("账本存在 %d 个坏行（首条 line %s: %s）"
                            % (len(issues), issues[0]["line"], issues[0]["error"]))
    return records, issues


def load(path):
    return read_records(path, strict=True)[0]


def task_records(path, date, task, strict=True):
    d = normalize_date(date)
    t = _clean(task)
    if not t:
        raise LedgerError("task 不能为空")
    return [r for r in read_records(path, strict=strict)[0]
            if r["date"] == d and r["task"] == t]


def _validate_stage_status(stage, status):
    stage = _clean(stage)
    status = _clean(status)
    if stage not in VALID_STAGES:
        raise LedgerError("非法 stage: %r（允许 %s）"
                          % (stage, ", ".join(sorted(VALID_STAGES))))
    if status not in VALID_STATUSES:
        raise LedgerError("非法 status: %r（允许 %s）"
                          % (status, ", ".join(sorted(VALID_STATUSES))))
    return stage, status


def _make_record(date, task, stage, status, order_id="", strategy_order_id="",
                 account_id="", detail=None, source="", ts=None):
    d = normalize_date(date)
    t = _clean(task)
    if not t:
        raise LedgerError("task 不能为空")
    stage, status = _validate_stage_status(stage, status)
    rec = {
        "schema": SCHEMA_VERSION,
        "ts": ts or _now_ts(),
        "date": d,
        "task": t,
        "stage": stage,
        "status": status,
        "order_id": _clean(order_id),
        "strategy_order_id": _clean(strategy_order_id),
        "account_id": _clean(account_id),
        "detail": detail if detail is not None else {},
        "source": _clean(source),
    }
    try:
        json.dumps(rec, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        raise LedgerError("record 无法 JSON 序列化: %r" % (e,))
    return rec


def _append_unlocked(path, rec, dedupe=True, backup=True):
    raw = b""
    if os.path.exists(path):
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as e:
            raise LedgerWriteError("账本读取失败: %r" % (e,))
    records, _ = read_records(path, strict=True)
    if dedupe:
        key = _record_key(rec)
        for old in records:
            if _record_key(old) == key:
                return {"written": False, "record": old, "path": path}
    if raw and backup:
        bak = "%s.bak_%s" % (path, rec["date"])
        if not os.path.exists(bak):
            _atomic_write(bak, raw)
    nl = b"\r\n" if b"\r\n" in raw else b"\n"
    prefix = raw
    if prefix and not prefix.endswith(b"\n"):
        prefix += nl
    payload = prefix + (_json_line(rec) + "\n").encode("utf-8")
    _atomic_write(path, payload)
    return {"written": True, "record": rec, "path": path}


def append_action(path, date, task, stage, status, order_id="",
                  strategy_order_id="", account_id="", detail=None,
                  source="", dedupe=True, backup=True, ts=None):
    """原子追加一条一次性动作记录；重复键返回 written=False。"""
    rec = _make_record(date, task, stage, status, order_id=order_id,
                       strategy_order_id=strategy_order_id,
                       account_id=account_id, detail=detail,
                       source=source, ts=ts)
    with file_lock(path):
        return _append_unlocked(path, rec, dedupe=dedupe, backup=backup)


def plan_guard(path, date, task):
    """规划前读账本。返回 blocked / reason / 明细；坏账本 fail-closed。"""
    d = normalize_date(date)
    t = _clean(task)
    if not t:
        raise LedgerError("task 不能为空")
    result = {
        "date": d,
        "task": t,
        "ledger": path,
        "exists": bool(path and os.path.exists(path)),
        "blocked": False,
        "already_done": False,
        "reason": "clear",
        "records": 0,
        "done_stages": [],
        "active_orders": [],
        "orders": [],
        "issues": [],
    }
    try:
        records, issues = read_records(path, strict=False)
    except LedgerCorrupt as e:
        result.update(blocked=True, reason="ledger_unreadable",
                      issues=[{"line": 0, "error": str(e)}])
        return result
    if issues:
        result.update(blocked=True, reason="ledger_corrupt", issues=issues)
        result["records"] = len(records)
        return result
    mine = [r for r in records if r["date"] == d and r["task"] == t]
    result["records"] = len(mine)
    done_stages = []
    # 以每个 order_id 的最新记录为准，避免「先 pending 后撤单」被旧记录误挡。
    # 没有 order_id 的记录（如 planned / 人工 abort）按时间顺序取最后一条，
    # 它代表「规划层动作」的当前状态，不能因为有别的 order_id 就被忽略。
    latest = {}
    latest_no_oid = None
    for rec in mine:
        oid = rec.get("order_id") or rec.get("strategy_order_id") or ""
        if not oid:
            latest_no_oid = rec
            continue
        latest[oid] = rec
    blocking = []
    for oid, rec in latest.items():
        if rec["status"] in BLOCKING_STATUSES:
            blocking.append(rec)
    if latest_no_oid is not None and latest_no_oid["status"] in BLOCKING_STATUSES:
        blocking.append(latest_no_oid)
    for rec in blocking:
        done_stages.append(rec["stage"])
        if rec["status"] == STATUS_SUCCESS:
            result["already_done"] = True
    if result["already_done"]:
        result["blocked"] = True
        result["reason"] = "already_done"
    elif blocking:
        result["blocked"] = True
        result["reason"] = "order_active_or_unknown"
        result["active_orders"] = [
            {"order_id": r.get("order_id") or r.get("strategy_order_id"),
             "stage": r["stage"], "status": r["status"], "ts": r.get("ts")}
            for r in blocking
        ]
    result["done_stages"] = sorted(set(done_stages))
    result["orders"] = sorted(latest)
    return result


def assert_clear(path, date, task):
    """规划前调用：blocked 直接抛 OneShotAlreadyDone，调用方必须跳过本轮。"""
    guard = plan_guard(path, date, task)
    if guard["blocked"]:
        raise OneShotAlreadyDone(guard)
    return guard


_STATUS_ALIASES = {
    "48": (STATUS_PENDING, "未报"),
    "49": (STATUS_PENDING, "待报"),
    "50": (STATUS_PENDING, "已报"),
    "51": (STATUS_PENDING, "已报待撤"),
    "52": (STATUS_PARTIAL, "部成待撤"),
    "53": (STATUS_CANCELED, "部撤"),
    "54": (STATUS_CANCELED, "已撤"),
    "55": (STATUS_PARTIAL, "部成"),
    "56": (STATUS_SUCCESS, "已成"),
    "57": (STATUS_REJECTED, "废单"),
}

_STATUS_TEXT = {
    "success": STATUS_SUCCESS, "filled": STATUS_SUCCESS,
    "done": STATUS_SUCCESS, "全部成交": STATUS_SUCCESS, "已成": STATUS_SUCCESS,
    "成交": STATUS_SUCCESS,
    "partial": STATUS_PARTIAL, "partially_filled": STATUS_PARTIAL,
    "部分成交": STATUS_PARTIAL, "部成": STATUS_PARTIAL,
    "pending": STATUS_PENDING, "submitted": STATUS_PENDING,
    "new": STATUS_PENDING, "已报": STATUS_PENDING, "待报": STATUS_PENDING,
    "未报": STATUS_PENDING, "已报待撤": STATUS_PENDING, "部成待撤": STATUS_PENDING,
    "canceled": STATUS_CANCELED, "cancelled": STATUS_CANCELED,
    "已撤": STATUS_CANCELED, "部撤": STATUS_CANCELED, "撤单": STATUS_CANCELED,
    "rejected": STATUS_REJECTED, "invalid": STATUS_REJECTED,
    "废单": STATUS_REJECTED, "拒单": STATUS_REJECTED,
    "failed": STATUS_FAILED, "error": STATUS_FAILED, "失败": STATUS_FAILED,
    "successful_cancel": STATUS_CANCELED,
}


def normalize_order_status(value):
    """QMT 数字码 / 中英文字符串 → 统一 status；识别不了返回 unknown。"""
    if value is None:
        return STATUS_UNKNOWN, ""
    s = str(value).strip()
    if not s:
        return STATUS_UNKNOWN, ""
    if s in _STATUS_ALIASES:
        return _STATUS_ALIASES[s][0], _STATUS_ALIASES[s][1]
    key = s.lower()
    if key in _STATUS_TEXT:
        return _STATUS_TEXT[key], s
    # 英文只做精确匹配，避免 "unsuccessful" 之类被子串误判成 success。
    # 中文允许子串，兼容「委托已成」「部分成交(部成)」这类柜台文案。
    for text, status in _STATUS_TEXT.items():
        if any("\u4e00" <= ch <= "\u9fff" for ch in text) and text in s:
            return status, s
    return STATUS_UNKNOWN, s


def _stage_for_status(status):
    return {
        STATUS_SUCCESS: STAGE_FILLED,
        STATUS_PARTIAL: STAGE_PARTIAL,
        STATUS_PENDING: STAGE_SUBMITTED,
        STATUS_CANCELED: STAGE_CANCELED,
        STATUS_REJECTED: STAGE_REJECTED,
        STATUS_FAILED: STAGE_ABORTED,
        STATUS_UNKNOWN: STAGE_RECONCILE,
    }.get(status, STAGE_RECONCILE)


def _pick(obj, keys):
    for k in keys:
        if k in obj and obj.get(k) not in (None, ""):
            return obj.get(k)
    return ""


_ORDER_ID_KEYS = ("order_id", "orderId", "order_sysid", "order_sys_id",
                  "m_strOrderSysID", "entrust_no", "m_strEntrustNo")
_STRATEGY_ID_KEYS = ("strategy_order_id", "strategy_id", "signal_order_id")
_STATUS_KEYS = ("status", "order_status", "orderStatus", "m_strOrderStatus",
                "m_nOrderStatus", "entrust_status", "order_state")


def normalize_order(order):
    """把委托 dict 归一成 {order_id, strategy_order_id, status, raw_status}。"""
    if not isinstance(order, dict):
        return None
    oid = _clean(_pick(order, _ORDER_ID_KEYS))
    sid = _clean(_pick(order, _STRATEGY_ID_KEYS))
    raw_status = _pick(order, _STATUS_KEYS)
    status, raw_text = normalize_order_status(raw_status)
    if not oid and not sid:
        return None
    return {
        "order_id": oid,
        "strategy_order_id": sid,
        "match_id": oid or sid,
        "status": status,
        "raw_status": raw_text or _clean(raw_status),
    }


def load_order_file(path):
    """读取委托 JSON：支持裸 list，或 {"orders": [...]}。"""
    with open(path, "rb") as f:
        obj = json.loads(f.read().decode("utf-8-sig"))
    if isinstance(obj, dict):
        obj = obj.get("orders") or obj.get("data") or []
    if not isinstance(obj, list):
        raise LedgerError("委托文件必须是 list 或含 orders 的对象: %s" % path)
    return obj


def reconcile(path, date, task, orders, authoritative=False, dry_run=False,
              account_id="", source="reconcile"):
    """用当日委托列表对账账本。

    - 账本没有的委托 → 补一条（stage=状态对应 stage，detail.event=unrecorded_order）
    - 状态变化 → 追加新 stage（旧记录字节保留）
    - authoritative=True 时，账本有但委托列表没有的单 → status=unknown，阻断规划
    - 空委托列表绝不推断「全部没成交」，直接 orders_empty=True 返回
    重复执行幂等：同 (date, task, stage, order_id) 不会写第二次。
    """
    d = normalize_date(date)
    t = _clean(task)
    if not t:
        raise LedgerError("task 不能为空")
    orders = list(orders or [])
    normalized = []
    invalid = []
    for i, order in enumerate(orders):
        n = normalize_order(order)
        if n is None:
            invalid.append({"index": i, "reason": "no order_id / strategy_order_id"})
        else:
            normalized.append(n)
    report = {
        "date": d,
        "task": t,
        "ledger": path,
        "dry_run": bool(dry_run),
        "orders_total": len(orders),
        "orders_valid": len(normalized),
        "orders_invalid": invalid,
        "orders_empty": len(normalized) == 0,
        "appended": [],
        "skipped": 0,
        "unrecorded": [],
        "status_changes": [],
        "missing": [],
        "blocked": False,
        "reason": "",
    }
    if report["orders_empty"]:
        report["blocked"] = True
        report["reason"] = "orders_empty"
        report["guard"] = plan_guard(path, d, t)
        return report

    with file_lock(path):
        records, issues = read_records(path, strict=False)
        if issues:
            raise LedgerCorrupt("账本存在 %d 个坏行，拒绝对账" % len(issues))
        mine = [r for r in records if r["date"] == d and r["task"] == t]
        latest = {}
        for rec in mine:
            oid = rec.get("order_id") or rec.get("strategy_order_id") or ""
            if oid:
                latest[oid] = rec
        seen = set()
        for n in normalized:
            oid = n["match_id"]
            if oid in seen:
                report["skipped"] += 1
                continue
            seen.add(oid)
            old = latest.get(oid)
            if old is None:
                report["unrecorded"].append(oid)
                rec = _make_record(
                    d, t, _stage_for_status(n["status"]), n["status"],
                    order_id=n["order_id"], strategy_order_id=n["strategy_order_id"],
                    account_id=account_id, source=source,
                    detail={"event": "unrecorded_order",
                            "raw_status": n["raw_status"]})
                if not dry_run:
                    res = _append_unlocked(path, rec)
                    if res["written"]:
                        report["appended"].append(res["record"])
                    else:
                        report["skipped"] += 1
                continue
            if old["status"] != n["status"]:
                report["status_changes"].append(
                    {"order_id": oid, "from": old["status"], "to": n["status"]})
                rec = _make_record(
                    d, t, _stage_for_status(n["status"]), n["status"],
                    order_id=n["order_id"], strategy_order_id=n["strategy_order_id"],
                    account_id=account_id, source=source,
                    detail={"event": "status_change", "from": old["status"],
                            "raw_status": n["raw_status"]})
                if not dry_run:
                    res = _append_unlocked(path, rec)
                    if res["written"]:
                        report["appended"].append(res["record"])
                    else:
                        report["skipped"] += 1
            else:
                report["skipped"] += 1

        if authoritative:
            for oid in sorted(set(latest) - seen):
                old = latest[oid]
                if old["status"] == STATUS_UNKNOWN:
                    continue
                report["missing"].append(oid)
                rec = _make_record(
                    d, t, STAGE_RECONCILE, STATUS_UNKNOWN,
                    order_id=old.get("order_id", ""),
                    strategy_order_id=old.get("strategy_order_id", ""),
                    account_id=account_id or old.get("account_id", ""),
                    source=source,
                    detail={"event": "missing_from_broker",
                            "last_status": old["status"]})
                if not dry_run:
                    res = _append_unlocked(path, rec)
                    if res["written"]:
                        report["appended"].append(res["record"])
                    else:
                        report["skipped"] += 1

    guard = plan_guard(path, d, t)
    report["guard"] = guard
    report["blocked"] = guard["blocked"]
    report["reason"] = guard["reason"]
    return report


def _cmd_check(args):
    guard = plan_guard(args.ledger, args.date, args.task)
    print(json.dumps(guard, ensure_ascii=False, indent=2))
    return 3 if guard["blocked"] else 0


def _cmd_record(args):
    detail = {}
    if args.detail_json:
        try:
            detail = json.loads(args.detail_json)
        except ValueError as e:
            raise LedgerError("--detail-json 不是合法 JSON: %r" % (e,))
    res = append_action(args.ledger, args.date, args.task, args.stage,
                        args.status, order_id=args.order_id,
                        strategy_order_id=args.strategy_order_id,
                        account_id=args.account_id, detail=detail,
                        source=args.source, backup=not args.no_backup)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_reconcile(args):
    orders = load_order_file(args.orders)
    report = reconcile(args.ledger, args.date, args.task, orders,
                       authoritative=args.authoritative,
                       dry_run=args.dry_run,
                       account_id=args.account_id)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.require_clear and report["blocked"]:
        return 3
    return 0


def _cmd_show(args):
    recs = load(args.ledger)
    if args.date:
        d = normalize_date(args.date)
        recs = [r for r in recs if r["date"] == d]
    if args.task:
        t = _clean(args.task)
        recs = [r for r in recs if r["task"] == t]
    if args.json_lines:
        for rec in recs:
            print(_json_line(rec))
    else:
        print(json.dumps(recs, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    import argparse
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description="一次性动作幂等账本")
    p.add_argument("--ledger", default=DEFAULT_LEDGER)
    sub = p.add_subparsers(dest="cmd")

    c = sub.add_parser("check", help="规划前读账本；rc=3 表示应跳过")
    c.add_argument("--date", required=True)
    c.add_argument("--task", required=True)
    c.set_defaults(func=_cmd_check)

    r = sub.add_parser("record", help="追加一条动作记录")
    r.add_argument("--date", required=True)
    r.add_argument("--task", required=True)
    r.add_argument("--stage", required=True)
    r.add_argument("--status", required=True)
    r.add_argument("--order-id", default="")
    r.add_argument("--strategy-order-id", default="")
    r.add_argument("--account-id", default="")
    r.add_argument("--detail-json", default="")
    r.add_argument("--source", default="cli")
    r.add_argument("--no-backup", action="store_true")
    r.set_defaults(func=_cmd_record)

    rc = sub.add_parser("reconcile", help="用当日委托列表对账")
    rc.add_argument("--date", required=True)
    rc.add_argument("--task", required=True)
    rc.add_argument("--orders", required=True)
    rc.add_argument("--account-id", default="")
    rc.add_argument("--authoritative", action="store_true")
    rc.add_argument("--dry-run", action="store_true")
    rc.add_argument("--require-clear", action="store_true")
    rc.set_defaults(func=_cmd_reconcile)

    s = sub.add_parser("show", help="查看账本")
    s.add_argument("--date", default="")
    s.add_argument("--task", default="")
    s.add_argument("--json-lines", action="store_true")
    s.set_defaults(func=_cmd_show)

    args = p.parse_args(argv)
    if not getattr(args, "func", None):
        p.print_help()
        return 2
    try:
        return args.func(args)
    except (LedgerError, ValueError) as e:
        print("[LEDGER][ERROR] %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
