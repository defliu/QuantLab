# -*- coding: utf-8 -*-
"""追盈峰值快照存储（供 qmt_signal_hub 的 /peak/<key> 端点使用）。

为什么需要它（2026-12-05 / T-20261205-001）：
  G2 自闭环沙箱策略的追盈（trailing take-profit）要跨日存活，必须记住每只票的
  历史最高价。但沙箱里 `m_nPythonOpFile=1`，内置策略的文件写已废止（`_atomic_write_json`
  是空壳，新建可写但读回被拒，方案 §1.1）⇒ 峰值只能落在 hub 侧。

设计约束（与实盘运维 W30 对齐的契约）：
  * 只做**存储与读取**，不做过期判定。过期由策略侧用 `PEAK_STALE_HOURS=24` 判 ——
    放在这里判会让「回补上一交易日」这类合法请求被拒。
  * **按日分文件**保留历史（`<base>/<account_id>/<YYYYMMDD>.json`），不覆盖旧日，
    因为策略可能补报上一交易日。
  * 峰值**只升不降**：同一 account+date+code 重复上报取较大值，同时刷新 asof。
  * 原子写（临时文件 + `os.replace`），杜绝半截 JSON。
  * 纯标准库，Python 3.6+ 可跑（与 hub 一致）。

落盘位置默认 `data/schedules/peak_snapshots/`：`data/schedules/` 已被 `.gitignore`
（`data/schedules/` + `**/data/schedules/` 两行）排除，运行态不会进版本控制。
"""
from __future__ import print_function

import json
import os
import re
import tempfile
import threading

# account_id / date / key 直接来自 HTTP 查询串、请求体与路径段，必须白名单校验后再拼
# 路径，否则 `../` 能写出 base 目录之外。
_ACCOUNT_RE = re.compile(r"^[0-9]{1,16}$")
_DATE_RE = re.compile(r"^[0-9]{8}$")
_KEY_RE = re.compile(r"^[a-z0-9_-]{1,32}$")

# 同一文件的「读 → 合并 → 写」必须串行。峰值请求量极低（每策略每天几次到几十次），
# 单把模块级锁足够；按文件再分锁会引入锁表维护成本而没有实际收益。
_LOCK = threading.Lock()


class BadRequest(ValueError):
    """请求参数非法（调用方应回 400）。"""


def default_dir(p16_dir):
    """P16 项目内的默认落盘根目录（被 .gitignore 排除）。"""
    return os.path.join(p16_dir, "data", "schedules", "peak_snapshots")


def _check_account(account_id):
    s = str(account_id or "").strip()
    if not _ACCOUNT_RE.match(s):
        raise BadRequest("bad_account_id:%s" % str(account_id)[:32])
    return s


def _check_key(key):
    s = str(key or "").strip()
    if not _KEY_RE.match(s):
        raise BadRequest("bad_key:%s" % str(key)[:32])
    return s


def _check_date(date):
    s = str(date or "").strip()
    if not _DATE_RE.match(s):
        raise BadRequest("bad_date:%s" % str(date)[:32])
    return s


def snapshot_path(base_dir, key, account_id, date):
    """`<base>/<key>/<account>/<YYYYMMDD>.json`。参数先过白名单再拼，防目录穿越。

    key 参与隔离（2026-12-15 / T-20261215-00X）：G2_EXEC 与 V13_EXEC 同账号
    67014907 并存，若峰值只按 account 隔离会互写对方快照，必须按 key 再隔一层。
    """
    return os.path.join(base_dir, _check_key(key), _check_account(account_id),
                        _check_date(date) + ".json")


def _atomic_write_json(path, obj):
    """临时文件 + os.replace：任何时刻磁盘上要么是旧版、要么是新版，不会是半截。"""
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    fd, tmp = tempfile.mkstemp(prefix=".peak-", suffix=".tmp", dir=d or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _as_positive_float(value):
    """返回正浮点数，否则 None。bool 是 int 的子类，必须显式排除。"""
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    if x != x or x in (float("inf"), float("-inf")):   # NaN / ±inf
        return None
    if x <= 0:
        return None
    return x


def load(base_dir, key, account_id, date):
    """读某 key+账户某日的峰值表。文件不存在或损坏一律返回 None（调用方回 no_data）。"""
    path = snapshot_path(base_dir, key, account_id, date)
    obj = _read_json(path)
    if not isinstance(obj, dict):
        return None
    peaks = obj.get("peaks")
    if not isinstance(peaks, dict) or not peaks:
        return None
    out = {}
    for code, item in peaks.items():
        if not isinstance(item, dict):
            continue
        peak = _as_positive_float(item.get("peak"))
        if peak is None:
            continue
        out[str(code)] = {"peak": peak, "asof": str(item.get("asof") or "")}
    if not out:
        return None
    buy_dates = {}
    raw_bd = obj.get("buy_dates")
    if isinstance(raw_bd, dict):
        for code, bd in raw_bd.items():
            try:
                buy_dates[str(code)] = _check_date(bd)
            except BadRequest:
                continue
    return {"account_id": str(obj.get("account_id") or account_id),
            "date": str(obj.get("date") or date),
            "peaks": out,
            "buy_dates": buy_dates}


def _latest_snap_date(base_dir, key, account_id):
    """返回该 key+账户下最新一个快照日期（YYYYMMDD），无则 None。"""
    d = os.path.join(base_dir, _check_key(key), _check_account(account_id))
    try:
        names = [n for n in os.listdir(d)
                 if n.endswith(".json") and _DATE_RE.match(n[:-5])]
    except OSError:
        return None
    if not names:
        return None
    return max(n[:-5] for n in names)


def latest(base_dir, key, account_id):
    """读该 key+账户最新的按日快照（客户端重启后恢复源 = 上一交易日快照）。"""
    date = _latest_snap_date(base_dir, key, account_id)
    if date is None:
        return None
    return load(base_dir, key, account_id, date)


def merge(base_dir, key, account_id, date, peaks, asof, strategy="", buy_dates=None):
    """把一批峰值与 buy_date 元数据并入当日快照，返回 (stored, rejected)。

    * 同一持仓期内只升不降：已有峰值更大时保留旧值（但 asof 仍刷新，因为本次确实观测到了）。
    * buy_date 变化 = 新持仓期：该 code 峰值改用本次值；若本次没带峰值则删除旧峰，
      防同日卖出后重新买入时把上一持仓期高点挂到新 buy_date 上。
    * 非法值（非数字 / bool / NaN / inf / <=0）直接丢弃并计入 rejected。
    * buy_dates：{code: YYYYMMDD} 逐条校验，合法才并入（last write wins）；非法计入 rejected。
    * 返回值 stored 只数**本次真正写入**的条目数，rejected 只数被丢弃的。
    """
    if not isinstance(peaks, dict):
        raise BadRequest("bad_peaks")

    clean = {}
    rejected = 0
    clean_bd = {}
    for code, value in peaks.items():
        c = str(code or "").strip()
        x = _as_positive_float(value)
        if not c or x is None:
            rejected += 1
            continue
        clean[c] = x
    if buy_dates is not None:
        if not isinstance(buy_dates, dict):
            rejected += 1
            buy_dates = {}
        for code, bd in buy_dates.items():
            c = str(code or "").strip()
            if not c:
                rejected += 1
                continue
            try:
                clean_bd[c] = _check_date(bd)
            except BadRequest:
                rejected += 1

    path = snapshot_path(base_dir, key, account_id, date)
    with _LOCK:
        obj = _read_json(path)
        if not isinstance(obj, dict):
            obj = {}
        cur = obj.get("peaks")
        if not isinstance(cur, dict):
            cur = {}
        cur_bd = obj.get("buy_dates")
        if not isinstance(cur_bd, dict):
            cur_bd = {}

        reset_codes = set()
        for code, bd in clean_bd.items():
            old_bd = cur_bd.get(code)
            if old_bd and str(old_bd) != bd:
                reset_codes.add(code)
            cur_bd[code] = bd

        stored = 0
        for code, x in clean.items():
            item = cur.get(code)
            old = None
            if isinstance(item, dict):
                old = _as_positive_float(item.get("peak"))
            if code in reset_codes:
                cur[code] = {"peak": x, "asof": asof}
                stored += 1
            elif old is not None and old >= x:
                # 峰值只升不降：保留旧值，仅刷新 asof
                cur[code] = {"peak": old, "asof": asof}
            else:
                cur[code] = {"peak": x, "asof": asof}
                stored += 1
        for code in reset_codes:
            if code not in clean:
                cur.pop(code, None)

        obj["account_id"] = _check_account(account_id)
        obj["date"] = _check_date(date)
        obj["updated_at"] = asof
        if strategy:
            obj["strategy"] = str(strategy)[:64]
        obj["peaks"] = cur
        if cur_bd:
            obj["buy_dates"] = cur_bd
        _atomic_write_json(path, obj)

    return stored, rejected
