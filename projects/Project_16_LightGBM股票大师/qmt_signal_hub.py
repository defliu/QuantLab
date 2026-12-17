# -*- coding: utf-8 -*-
"""外部模型 → QMT 内置执行：信号出口（hub）。

为什么是 HTTP 而不是文件/sqlite/KV：
  * 文件桥已死 —— 两台客户端的内置策略 open() 一律 `Foribdden FileIO`（2026-10-20/26 实测，
    读必拒；写时开时拒），所以 `_read_json`/`_atomic_write_json` 那套不能再用来喂信号；
  * KV `save_py_key` 只能存小数据且写入端必须是策略进程自己（1MB 起静默丢），外部写不进去；
  * sqlite 在沙箱里可用（走自身 C 层 IO），但「外部写库 + 内置主线程读」未实测，且排障不直观；
  * 回环网络**全开且已验证**（127.0.0.1 连通、`requests 2.24.0` 可用）⇒ 选它做主线。

职责边界（很关键）：
  * 信号侧 = **只读转发**。它不做任何交易决策、不下单；输入是外部算好的换仓计划 JSON
    （`rebalance_g2.py` 的产物），输出是带信封的只读 HTTP 响应。
  * 回报侧 = POST `/report[/key]`：把执行壳的成交**原子**追加到对应策略账本
    （2026-11-05 改造，见 `append_ledger`）；这是唯一写盘口，账本即真相源，
    `g2_hold_dates.json` 由它幂等派生。
  * 因此 hub 挂掉 = 内置策略拿不到信号 = 不下单（fail-safe），不会产生半截指令。

用法：
  python qmt_signal_hub.py --plan D:\\QuantLab\\data\\rebalance_g2\\rebalance_g2_20261029.json \
      --account 67014907 --port 58610
  不带 --plan 时按 `--plan-dir` 里当天日期自动找 `rebalance_g2_<YYYYMMDD>.json`。

只监听 127.0.0.1，不接受外部连接（信号通道不该暴露在局域网上）。
纯标准库，Python 3.6+ 可跑。
"""
from __future__ import print_function

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import threading
try:
    from urllib.parse import urlparse, parse_qs
except ImportError:                                    # pragma: no cover
    from urlparse import urlparse, parse_qs
try:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
except ImportError:                                    # pragma: no cover
    BaseHTTPRequestHandler = None
    ThreadingHTTPServer = None
    from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer

SCHEMA = "p16.signal.v1"

# ★ 2026-12-05（T-20261205-001 / W31）：追盈峰值快照。
#   沙箱内置策略的文件写已废止（m_nPythonOpFile=1，_atomic_write_json 是空壳），
#   峰值无处落盘 ⇒ 追盈每天从成本重置，只有当日涨过 8% 才可能触发。
#   改由 hub 侧存储：GET/POST /peak/<key>，只做存取、不做过期判定
#   （过期由策略侧 PEAK_STALE_HOURS=24 判，否则「回补上一交易日」会被误拒）。
_PEAK_STORE = None          # 延迟导入，缺失时端点回 503 而不是让 hub 起不来


def _peak_store():
    """按文件路径加载 peak_store.py。

    不能用裸 `import peak_store`：测试用 `spec_from_file_location` 加载本模块时，
    脚本目录不在 sys.path 上，裸 import 会 ModuleNotFoundError。
    """
    global _PEAK_STORE
    if _PEAK_STORE is None:
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(here, "peak_store.py")
        spec = importlib.util.spec_from_file_location("p16_peak_store", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _PEAK_STORE = mod
    return _PEAK_STORE


def _peak_base_dir(state=None):
    """峰值快照根目录：优先 --peak-dir，否则 P16/data/schedules/peak_snapshots。

    默认路径落在 `data/schedules/` 下，该目录已被 .gitignore 排除（运行态不进版本控制）。
    """
    a = getattr(state, "args", None) if state is not None else None
    d = getattr(a, "peak_dir", "") if a is not None else ""
    if d:
        return d
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "data", "schedules", "peak_snapshots")

# ★ 2026-10-30：QMT 客户端只把 **58610** 放进连接白名单（python_anti_plugin_monitor 会停掉
# 连其他回环端口的策略，日志 "illegal ip"）。所以改成「一个 hub 服务多策略，用路径区分」：
#   /signal/g2       → G2 主号
#   /signal/g2sbx    → G2 沙箱
#   /signal/v13      → V1.3
#   /signal/ens      → ENS 融合桥（2026-11-30 补；成交回报走 /report/ens）
# 旧路径 /signal 保留为兼容别名（默认 g2）。
# 每条路由的成交回报独立落账本：/report/ens 只写 ENS 账本 + ENS hold_dates，
# 与 /report/g2sbx 完全分离（同账号并存时靠路由隔离，hub 本身不解析 remark）。
ROUTES = {
    "g2": "rebalance_g2_%s.plan.json",
    "g2sbx": None,          # 由 --sbx-plan-dir 决定
    "v13": "rebalance_v13_%s.plan.json",
    "ens": "rebalance_g2_ens_%s.json",   # ENS 产物前缀是 g2_ens，不是 ens
}

# 成交回写账本的列定义（两套账本列序不同，必须按样式落）
LEDGER_COLS = {
    "g2": ["time", "account_id", "code", "side", "vol", "price", "order_id", "remark", "reason"],
    "v13": ["time", "code", "side", "vol", "price", "score", "order_id", "account_id"],
}


def log(msg):
    print("[HUB] " + msg)
    sys.stdout.flush()


def _today():
    return datetime.datetime.now().strftime("%Y%m%d")


def _sha8(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


# ★ 2026-11-02：/report 是并发入口（ThreadingHTTPServer），append_ledger 的
#   「读已有 → 判断去重 → 追加」不是原子操作。11-02 11:19 实测同一笔 603986 被
#   并发写入两次（两行时间戳相同、remark 都是空的 `exec:`），账本虚增 100 股。
#   加把进程内锁，把「读+判重+写」串行化。
_LEDGER_LOCK = threading.Lock()


_FILL_ID_RE = re.compile(r"^[0-9a-f]{64}$")


def _ledger_signature(rec):
    return (str(rec.get("time", ""))[:10], str(rec.get("code", "")),
            str(rec.get("side", "")), str(rec.get("vol", "")),
            str(rec.get("price", "")))


def _order_id_fill_id(order_id):
    """只认显式 fid=<sha256>；历史数字/来源串永远不当成交号。"""
    has_fid = False
    for part in str(order_id or "").split("|"):
        if not part.strip().startswith("fid="):
            continue
        has_fid = True
        fid = part.strip()[4:].strip().lower()
        if _FILL_ID_RE.match(fid):
            return fid
    if has_fid:
        raise ValueError("malformed fid")
    return ""


def _fill_claims_path(ledger_path):
    return ledger_path + ".fill_ids.json"


def _load_fill_claims(path, legacy_counts, existing_ids):
    """读取历史无 fid 行的一次性认领表；损坏或越界一律拒绝记账。"""
    if not os.path.exists(path):
        return {}
    with open(path, "rb") as f:
        doc = json.loads(f.read().decode("utf-8"))
    if doc.get("version") != 1 or not isinstance(doc.get("claims"), list):
        raise ValueError("bad claims schema")
    claims = {}
    all_ids = set()
    for item in doc.get("claims"):
        key_raw = item.get("key") if isinstance(item, dict) else None
        ids_raw = item.get("fill_ids") if isinstance(item, dict) else None
        if not isinstance(key_raw, list) or len(key_raw) != 5 or not isinstance(ids_raw, list):
            raise ValueError("bad claim item")
        key = tuple(str(v) for v in key_raw)
        if key in claims:
            raise ValueError("duplicate claim key")
        ids = []
        for raw in ids_raw:
            fid = str(raw or "").lower()
            if not _FILL_ID_RE.match(fid) or fid in all_ids or fid in existing_ids:
                raise ValueError("bad or duplicate claimed fid")
            all_ids.add(fid)
            ids.append(fid)
        if len(ids) > legacy_counts.get(key, 0):
            raise ValueError("claim exceeds legacy rows")
        claims[key] = ids
    return claims


def _save_fill_claims(path, claims):
    items = []
    for key in sorted(claims):
        ids = sorted(claims[key])
        if ids:
            items.append({"key": list(key), "fill_ids": ids})
    payload = json.dumps({"version": 1, "claims": items},
                         ensure_ascii=False, sort_keys=True).encode("utf-8")
    tmp = path + ".tmp_hub_ids"
    try:
        with open(tmp, "wb") as f:
            f.write(payload)
        os.replace(tmp, path)
        return True
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        log("成交号认领表原子写失败 %r -> ABORT" % (e,))
        return False


def append_ledger(ledger_path, style, account_id, fills, sid, reason="exec_shell"):
    """原子追加成交到账本（2026-11-05 改造）。

    原实现 `open(..., "a")` 逐行追加且 `except: return n` 吞异常：写一半时账本成为
    半拉子态，回报却仍被当成成功 —— 现链 G2 账本 5 行全靠人工 `*_backfill` 的根因之一。

    新实现：读全量原始字节 → 内存拼新行 → tmp → os.replace。
      * 一批要么全写要么全不写；任何失败删 tmp、原文件字节零变更、返回 -1（ABORT）。
      * 历史行**字节级保留**（含 BOM / CRLF），不重新格式化，避免污染旧链 FIFO 解析。
      * 新回报按显式 fid=<sha256> 去重，允许同价同量的多笔真实成交各落一行。
        执行壳自 2026-12-17 起以 m_strTradeID 生成 v3 主键（仍是 64 位 sha256）。
      * 无 fid 的旧客户端仍按 (日期, code, side, vol, price) 去重。
      * 历史无 fid 行只通过旁路认领表与新 fid 一对一认领，绝不改写历史行。
        remark 归属仍由执行壳负责（hub 不复验）。

    返回：>0 新写入行数 / 0 无新增（fills 空或全重复，正常）/ <0 ABORT。
    """
    if not ledger_path or not fills:
        return 0
    cols = LEDGER_COLS.get(style or "g2") or LEDGER_COLS["g2"]
    d = os.path.dirname(ledger_path)
    if d and not os.path.isdir(d):
        try:
            os.makedirs(d)
        except Exception as e:
            log("账本目录创建失败 %r → ABORT" % (e,))
            return -1

    raw = b""
    if os.path.exists(ledger_path):
        try:
            with open(ledger_path, "rb") as f:
                raw = f.read()
        except Exception as e:
            log("账本读取失败 %r → ABORT，不写任何字节" % (e,))
            return -1
    nl = "\r\n" if b"\r\n" in raw else "\n"
    lines = raw.decode("utf-8-sig").splitlines() if raw else []
    hdr = [x.strip() for x in lines[0].split(",")] if lines else list(cols)
    if lines and hdr != cols:
        log("[ABORT] 账本表头 %s 与预期 %s 不一致 → 不写任何字节" % (hdr, cols))
        return -1

    existing_ids = set()
    existing_sigs = set()
    legacy_counts = {}
    for line in lines[1:]:
        if not line.strip():
            continue
        # 容忍历史行列数与表头不等（用 zip 能取到的字段建键，缺列不丢整行）
        rec = dict(zip(hdr, line.split(",")))
        sig = _ledger_signature(rec)
        existing_sigs.add(sig)
        try:
            fid = _order_id_fill_id(rec.get("order_id", ""))
        except Exception as e:
            log("账本成交号损坏 %r -> ABORT，不写任何字节" % (e,))
            return -1
        if fid:
            existing_ids.add(fid)
        else:
            legacy_counts[sig] = legacy_counts.get(sig, 0) + 1

    claims_path = _fill_claims_path(ledger_path)
    try:
        claims = _load_fill_claims(claims_path, legacy_counts, existing_ids)
    except Exception as e:
        log("成交号认领表校验失败 %r -> ABORT，不写任何字节" % (e,))
        return -1
    seen_ids = set(existing_ids)
    for ids in claims.values():
        seen_ids.update(ids)

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_lines = []
    claims_changed = False
    for x in fills:
        try:
            code = str(x.get("code") or "")
            side = str(x.get("side") or "BUY").upper()
            vol = int(x.get("vol") or 0)
            px = float(x.get("price") or 0)
        except Exception:
            continue
        # price<=0 属历史缺口（AGENTS「如实留空、禁止猜测回填」），不得当成交记账
        if not code or vol <= 0 or px <= 0:
            continue
        sig = (now[:10], code, side, str(vol), str(px))
        fid = str(x.get("fill_id") or "").strip().lower()
        if fid and not _FILL_ID_RE.match(fid):
            log("成交号格式非法 code=%s fid=%r -> ABORT" % (code, fid))
            return -1
        if not fid:
            # 旧客户端无 fid：完全保持原签名去重，不承诺找回其历史撞键成交。
            if sig in existing_sigs:
                continue
        else:
            if fid in seen_ids:
                continue
            claimed = claims.get(sig) or []
            legacy_left = legacy_counts.get(sig, 0) - len(claimed)
            if legacy_left > 0:
                # 历史上无 fid 的同一笔：只认领一个槽位，不改写任何历史行。
                claims.setdefault(sig, []).append(fid)
                seen_ids.add(fid)
                claims_changed = True
                continue
            seen_ids.add(fid)
        row = {
            "time": now, "account_id": str(account_id or ""), "code": code,
            "side": side, "vol": vol, "price": px, "order_id": "",
            "remark": ("exec:%s" % (sid or ""))[:60], "reason": reason,
            "score": "",
        }
        if style == "v13":
            # ★ 2026-11-05：V13 账本被 12+ 消费方按固定 8 列解析（xt_exec.py 的
            #   DictWriter(fieldnames=TRADE_LOG_FIELDS)、test_track_sold_forward_reason
            #   固定 8 列 fixture、各 FIFO 解析器），新增 reason 列会破坏旧链。
            #   现链 hub 写的行 order_id 本就为空 ⇒ 复用该列承载来源戳，零结构变更：
            #   src=exec_shell（自动回写）/ src=backfill（人工补记）可区分。
            row["order_id"] = "src=%s|sid=%s" % (
                str(reason or "exec_shell"), str(sid or "")[:16])
            if fid:
                row["order_id"] += "|fid=%s" % fid
        elif fid:
            row["order_id"] = "fid=%s" % fid
        new_lines.append(",".join(str(row.get(c, "")) for c in cols))
        existing_sigs.add(sig)
        if fid:
            seen_ids.add(fid)
    if not new_lines and not claims_changed:
        return 0

    # 历史槽位只对应账本里已经存在的行；先固化认领，再追加新行。这样认领写失败时
    # 账本零变更；若后续账本写失败，已固化的认领仍有效，重试会幂等跳过旧槽位并补新行。
    if claims_changed and not _save_fill_claims(claims_path, claims):
        return -1

    # 同日只留一份备份（存在则绝不覆盖）：后续多次 /report 也能回滚到当日首份原始档。
    if new_lines:
        bak = "%s.bak_hub_%s" % (ledger_path, now[:10].replace("-", ""))
        if raw and not os.path.exists(bak):
            try:
                shutil.copy2(ledger_path, bak)
            except Exception as e:
                log("账本备份失败 %r → ABORT，不在裸奔状态下重写账本" % (e,))
                return -1
        if not raw:
            prefix = (",".join(cols) + nl).encode("utf-8")
        elif raw.endswith(nl.encode("utf-8")):
            prefix = raw
        else:
            prefix = raw + nl.encode("utf-8")
        new_bytes = (nl.join(new_lines) + nl).encode("utf-8")
        tmp = ledger_path + ".tmp_hub"
        try:
            with open(tmp, "wb") as f:
                f.write(prefix + new_bytes)
            os.replace(tmp, ledger_path)
        except Exception as e:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            log("账本原子写失败 %r → 原文件零变更（执行壳应重试）" % (e,))
            return -1
    return len(new_lines)


# ★ 2026-11-03（P1-3，20261103 对账告警）：执行壳回报 BUY 落了账本（append_ledger），
#   但建仓日 g2_hold_dates.json 没人写——执行壳跑在 QMT 沙箱内、文件 IO 全封（open 必拒），
#   603986.SH 11-02 BUY 100 落了账本却缺建仓日，持有期出场（HOLD_DAYS=15）无从起算。
#   hub 是成交回报的唯一外部落点，顺势补一道：新 code 首次 BUY ⇒ hold_dates[code]=当日。
#   只补缺失，绝不覆盖已有建仓日；账号戳不符（异账号档）→ 不消费不写（fail-safe）；
#   幂等：重复回报同一笔成交不会改写已有日期。
def _sync_hold_dates(path, account_id, strategy, fills, today=None):
    """回报成交里的新 code BUY → 回补建仓日。返回回补条数（-1=校验失败/写失败，0=无需补）。"""
    if not path or not fills:
        return 0
    buys = []
    for x in fills:
        try:
            code = str(x.get("code") or "")
            side = str(x.get("side") or "BUY").upper()
            vol = int(x.get("vol") or 0)
        except Exception:
            continue
        if code and side == "BUY" and vol > 0:
            buys.append(code)
    if not buys:
        return 0
    today = today or _today()
    data = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                wrapped = "hold_dates" in d
                hd = d.get("hold_dates") if wrapped else d
                if wrapped:
                    acct = str(d.get("account_id", "") or "")
                    if acct and str(account_id) and acct != str(account_id):
                        log("hold_dates 账号戳不符（档=%s 回报=%s）→ 不消费不写"
                            % (acct, account_id))
                        return -1
                if isinstance(hd, dict):
                    data = {str(k): str(v) for k, v in hd.items()}
        except Exception as e:
            log("hold_dates 读取失败 %r（按空档起步回补，不阻断回报）" % (e,))
            data = {}
    added = {}
    for code in buys:
        cur = data.get(code, "")
        if not (len(cur) == 8 and cur.isdigit()):
            added[code] = today
    if not added:
        return 0
    data.update(added)
    payload = {
        "account_id": str(account_id or ""),
        "strategy": strategy or "Project_16_g2",
        "hold_dates": data,
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": "hub /report 建仓日回补: +%s" % ",".join(sorted(added)),
    }
    tmp = path + ".tmp_hub"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        log("hold_dates 写回失败 %r（不阻断回报，需人工补）" % (e,))
        return -1
    log("hold_dates 回补 %d 条: %s" % (len(added), ",".join(sorted(added))))
    return len(added)


def sync_hold_dates_snapshot(path, account_id, holds, strategy="Project_16_g2", note=""):
    """用策略上报的**权威持仓账本**整档覆盖建仓日（2026-11-25 自闭环信号版）。

    为什么不能只靠 _sync_hold_dates 回补：那只加不删。到期/止损卖出后账本仍留着该票，
    次日构建把旧票当 kept（持有中）→ 目标仓位少配、且该票永不再买。
    自闭环版每个信号日结束会 POST 全量 {code: 建仓日}，这里整档覆盖即真相。

    安全：账号戳不符 / 结构非法 → 不写；写失败保留原档并返回 -1。
    返回写入条数（>=0）或 -1。
    """
    if not path:
        return 0
    if not isinstance(holds, dict):
        return -1
    clean = {}
    for k, v in holds.items():
        k = str(k or "").strip()
        v = str(v or "").strip()
        if len(k) == 9 and k[6] == "." and len(v) == 8 and v.isdigit():
            clean[k] = v
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        try:
            os.makedirs(d)
        except Exception as e:
            log("hold_dates 目录创建失败 %r → 不写" % (e,))
            return -1
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                old = json.load(f)
            oacct = str(old.get("account_id", "") or "") if isinstance(old, dict) else ""
            if oacct and str(account_id) and oacct != str(account_id):
                log("hold_dates 账号戳不符（档=%s 上报=%s）→ 拒绝整档覆盖" % (oacct, account_id))
                return -1
        except Exception:
            pass
    payload = {
        "account_id": str(account_id or ""),
        "strategy": strategy or "Project_16_g2",
        "hold_dates": clean,
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": note or ("策略上报权威账本 %d 只（整档覆盖）" % len(clean)),
    }
    tmp = path + ".tmp_hub"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        log("hold_dates 整档覆盖写失败 %r（原档保留）" % (e,))
        return -1
    log("hold_dates 整档覆盖 %d 只: %s" % (len(clean), ",".join(sorted(clean))))
    return len(clean)


def load_plan(plan_path):
    """读外部计划文件；返回 (plan_dict, raw_text) 或 (None, None)。"""
    try:
        with open(plan_path, "rb") as f:
            raw = f.read()
    except IOError:
        return None, None
    try:
        plan = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None, None
    return plan, raw.decode("utf-8", "replace")


def build_envelope(plan, raw_text, account_id, plan_path, now=None, strategy="g2"):
    """把外部 plan 包装成可校验、可去重的信号信封。

    幂等键 signal_id = 日期 + 计划内容哈希：同一份计划重复发布得到同一个 id，
    内置侧据此天然去重（重启后重放也不会重复下单）。
    """
    now = now or datetime.datetime.now()
    trade_date = str(plan.get("date") or _today())
    digest = _sha8(raw_text)
    orders = []
    for o in plan.get("orders") or []:
        orders.append({
            "action": str(o.get("action", "")).upper(),
            "code": str(o.get("code", "")),
            "vol": int(o.get("vol") or 0),
            "price": float(o.get("price") or 0.0),
            "reason": str(o.get("reason", "")),
            "strategy_order_id": str(o.get("strategy_order_id", "")),
        })
    # ★ 2026-11-04（T-20261103-002 止损腿）：透传计划里的 stop_watch（外部按各自
    #   账本算好的成本/持有天数/armed），hub 只做**归一转发**、不做任何计算——
    #   归属判定留在生成计划的一侧，壳侧零推断。字段缺失/非法的条目直接丢弃
    #   （fail-safe：宁可不监控，不拿脏成本误触发）。
    stop_watch = []
    for w in plan.get("stop_watch") or []:
        try:
            stop_watch.append({
                "code": str(w.get("code") or ""),
                "vol": int(w.get("vol") or 0),
                "cost": float(w.get("cost") or 0.0),
                "buy_date": str(w.get("buy_date") or ""),
                "held_days": int(w.get("held_days") or 0),
                "armed": bool(w.get("armed")),
            })
        except Exception:
            continue
    env = {
        "schema": SCHEMA,
        "signal_id": "%s-%s-%s" % (strategy, trade_date, digest),
        "trade_date": trade_date,
        "account_id": str(plan.get("account_id") or account_id or ""),
        "strategy": strategy,
        "capital": float(plan.get("capital") or 0.0),
        "generated_at": str(plan.get("generated_at") or plan.get("ts") or ""),
        "served_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "served_ts": int(now.timestamp()),
        "source": os.path.basename(plan_path),
        "orders": orders,
        "stop_watch": stop_watch,
        "meta": {
            "n_orders": len(orders),
            "n_sells": len(plan.get("sells") or []),
            "n_buys": len(plan.get("buys") or []),
            "n_stop_watch": len(stop_watch),
            "written": bool(plan.get("written")),
            "note": str(plan.get("note", "")),
        },
    }
    return env


class _State(object):
    """单 hub 多策略：按路径 key（g2/g2sbx/v13）分别解析计划与账号。

    为什么不用三个端口：QMT 客户端只把 58610 放进连接白名单（其他回环端口会被
    python_anti_plugin_monitor 判 illegal ip 并停掉策略，2026-10-30 实测）。
    """

    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.cache = {}            # key -> (plan_path, mtime, envelope)
        self.last_error = ""
        # key -> (plan_dir, account_id, strategy_prefix, ledger, ledger_style,
        #         hold_dates[, plan_file_prefix])
        # 第 7 位可选：计划文件名前缀。ENS 的产物是 rebalance_g2_ens_<date>.json，
        # 与策略前缀 "ens" 不同；旧三条路由保持 6 元组，缺省等于 strategy_prefix。
        self.routes = {}
        if getattr(args, "plan_dir", None):
            self.routes["g2"] = (args.plan_dir, args.account, "g2",
                                 getattr(args, "ledger", "") or "", getattr(args, "ledger_style", "g2"),
                                 getattr(args, "hold_dates", "") or "")
        if getattr(args, "sbx_plan_dir", None):
            self.routes["g2sbx"] = (args.sbx_plan_dir, args.sbx_account, "g2",
                                    getattr(args, "sbx_ledger", "") or "", "g2",
                                    getattr(args, "sbx_hold_dates", "") or "")
        if getattr(args, "v13_plan_dir", None):
            self.routes["v13"] = (args.v13_plan_dir, args.v13_account, "v13",
                                  getattr(args, "v13_ledger", "") or "", "v13", "")
        if getattr(args, "ens_plan_dir", ""):
            # ENS 融合桥：独立路由 + 独立账本 + 独立 hold_dates。ENS 与 G2 沙箱
            # 若同账号，只有路由（以及执行壳的 remark 前缀）能把两者分开；
            # hub 绝不把未注册 key 的回报回退写进 G2 账本。
            self.routes["ens"] = (
                args.ens_plan_dir,
                getattr(args, "ens_account", "") or "67014907",
                "ens",
                getattr(args, "ens_ledger", "") or "",
                "g2",
                getattr(args, "ens_hold_dates", "") or "",
                "g2_ens",
            )
        if not self.routes:
            self.routes["g2"] = (args.plan_dir, args.account, "g2",
                                 getattr(args, "ledger", "") or "", getattr(args, "ledger_style", "g2"),
                                 getattr(args, "hold_dates", "") or "")

    def _route(self, key):
        """返回 7 元路由；未注册 key 绝不回退到 g2 账本（防串写别人账本）。"""
        route = self.routes.get(key)
        if route is None:
            return ("", "", str(key), "", "g2", "", str(key))
        route = tuple(route)
        if len(route) < 7:
            route = route + ("",) * (7 - len(route))
        return route

    def resolve_plan_path(self, key="g2"):
        route = self._route(key)
        plan_dir, prefix = route[0], route[2]
        file_prefix = route[6] or prefix
        a = self.args
        if getattr(a, "plan", "") and key == "g2":
            return a.plan
        date = _today()
        # 优先 .plan.json（09:40/09:45 纯脚本任务产出，不下单）；没有才回退 live 产物
        plan_only = os.path.join(plan_dir, "rebalance_%s_%s.plan.json" % (file_prefix, date))
        if os.path.exists(plan_only):
            return plan_only
        return os.path.join(plan_dir, "rebalance_%s_%s.json" % (file_prefix, date))

    def current(self, key="g2"):
        """返回 (envelope|None, reason)。按 mtime 缓存，避免每 3 秒重算哈希。"""
        route = self._route(key)
        plan_dir, acct, prefix = route[0], route[1], route[2]
        path = self.resolve_plan_path(key)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return None, "plan_file_missing:%s" % path
        with self.lock:
            hit = self.cache.get(key)
            if hit and hit[0] == path and hit[1] == mtime:
                return hit[2], ""
            plan, raw = load_plan(path)
            if plan is None:
                return None, "plan_file_unreadable:%s" % path
            env = build_envelope(plan, raw, acct, path, strategy=prefix)
            if env["trade_date"] != _today() and not getattr(self.args, "allow_stale_date", False):
                return None, "plan_date_not_today:%s" % env["trade_date"]
            self.cache[key] = (path, mtime, env)
            return env, ""

def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        server_version = "P16SignalHub/1.0"

        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def _drain_body(self):
            # 回 404 前先把请求体读掉：Windows 下带着未读 body 关连接会触发 RST，
            # 客户端拿不到 404 响应体（验收用例偶发 ConnectionAbortedError）。
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
            except Exception:
                pass

        def _peak_base(self):
            return _peak_base_dir(state)

        def _handle_peak_get(self, key):
            """GET /peak/<key>?account_id=..&date=YYYYMMDD|latest → 峰值表。

            只读，不判过期：过期由策略侧 PEAK_STALE_HOURS=24 判，
            这里判会让「回补上一交易日」被误拒。

            2026-12-15（T-20261215-00X）扩展：
              * date=latest → 该 key+账户最新的按日快照（客户端重启后恢复源）；
              * key 参与隔离（G2_EXEC 与 V13_EXEC 同账号 67014907 并存）。
            """
            q = parse_qs(urlparse(self.path).query or "")
            account_id = (q.get("account_id") or [""])[0].strip()
            date = (q.get("date") or [""])[0].strip()
            if not account_id or not date:
                self._send(400, {"ok": False, "reason": "bad_request"})
                return
            try:
                ps = _peak_store()
                if date == "latest":
                    snap = ps.latest(self._peak_base(), key, account_id)
                else:
                    snap = ps.load(self._peak_base(), key, account_id, date)
            except ValueError as e:                 # BadRequest（非法 account/date）
                self._send(400, {"ok": False, "reason": "bad_request", "detail": str(e)[:80]})
                return
            except Exception as e:                  # 存储不可用不能拖垮 hub
                log("[PEAK] GET 失败 route=%s err=%s" % (key, str(e)[:120]))
                self._send(503, {"ok": False, "reason": "store_unavailable"})
                return
            if snap is None:
                self._send(200, {"ok": False, "reason": "no_data"})
                return
            self._send(200, {"ok": True, "date": snap["date"],
                             "peaks": snap["peaks"], "buy_dates": snap["buy_dates"]})

        def _handle_peak_post(self, key):
            """POST /peak/<key> → 合并峰值（只升不降）。"""
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception as e:
                self._send(400, {"ok": False, "reason": "bad_json:%s" % str(e)[:60]})
                return
            if not isinstance(body, dict):
                self._send(400, {"ok": False, "reason": "bad_request"})
                return
            account_id = str(body.get("account_id") or "").strip()
            date = str(body.get("date") or "").strip()
            peaks = body.get("peaks")
            if not account_id or not date or not isinstance(peaks, dict):
                self._send(400, {"ok": False, "reason": "bad_request"})
                return
            asof = datetime.datetime.now().strftime("%Y%m%d %H:%M:%S")
            try:
                ps = _peak_store()
                stored, rejected = ps.merge(self._peak_base(), key, account_id, date, peaks,
                                            asof, strategy=str(body.get("strategy") or ""),
                                            buy_dates=body.get("buy_dates"))
            except ValueError as e:
                self._send(400, {"ok": False, "reason": "bad_request", "detail": str(e)[:80]})
                return
            except Exception as e:
                log("[PEAK] POST 失败 route=%s err=%s" % (key, str(e)[:120]))
                self._send(503, {"ok": False, "reason": "store_unavailable"})
                return
            self._send(200, {"ok": True, "stored": stored, "rejected": rejected})

        def do_GET(self):
            raw = self.path.split("?")[0].rstrip("/")
            if raw in ("/health", "/ping"):
                out = []
                for k in state.routes:
                    env, reason = state.current(k)
                    out.append({"key": k, "ok": env is not None,
                                "plan": state.resolve_plan_path(k), "reason": reason})
                self._send(200, {"ok": any(x["ok"] for x in out), "schema": SCHEMA, "routes": out})
                return
            # /peak/<key>：追盈峰值快照读取（2026-12-05）
            if raw.startswith("/peak/"):
                self._handle_peak_get(raw[len("/peak/"):])
                return
            # /signal 或 /signal/<key>
            if raw in ("/signal", "/"):
                key = "g2"
            elif raw.startswith("/signal/"):
                key = raw[len("/signal/"):]
            else:
                self._send(404, {"ok": False, "reason": "unknown_path"})
                return
            if key not in state.routes:
                self._send(404, {"ok": False, "reason": "unknown_route:%s" % key,
                                 "routes": sorted(state.routes.keys())})
                return
            env, reason = state.current(key)
            if env is None:
                # 没有可用信号 = 明确拒绝，而不是给一个空计划（空计划会被误当"清仓"）
                self._send(404, {"ok": False, "schema": SCHEMA, "reason": reason})
                return
            self._send(200, env)

        def do_POST(self):
            raw = self.path.split("?")[0].rstrip("/")
            # /peak/<key>：追盈峰值快照上报（2026-12-05）
            if raw.startswith("/peak/"):
                self._handle_peak_post(raw[len("/peak/"):])
                return
            if raw == "/report":
                key = "g2"
            elif raw.startswith("/report/"):
                key = raw[len("/report/"):]
            else:
                self._drain_body()
                self._send(404, {"ok": False, "reason": "unknown_path"})
                return
            if key not in state.routes:
                self._drain_body()
                self._send(404, {"ok": False, "reason": "unknown_route:%s" % key})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(raw.decode("utf-8"))
            except Exception as e:
                self._send(400, {"ok": False, "reason": "bad_json:%s" % str(e)[:60]})
                return
            _pd, route_acct, _pfx, ledger, style, hold_dates = state._route(key)[:6]
            fills = body.get("fills") or []
            acct = body.get("account_id") or route_acct
            if str(acct) != str(route_acct):
                # 账号不符一律拒收（防串号回写别人的账本）
                self._send(403, {"ok": False, "reason": "account_mismatch",
                                 "expect": route_acct, "got": acct})
                return
            holds_full = body.get("hold_dates")
            with _LEDGER_LOCK:
                n_snap = 0
                if isinstance(holds_full, dict):
                    # 策略上报权威账本（自闭环信号版每信号日结束一次）：整档覆盖，先于回补
                    n_snap = sync_hold_dates_snapshot(hold_dates, acct, holds_full,
                                                      body.get("strategy") or "Project_16_g2")
                n = append_ledger(ledger, style, acct,
                                  fills, body.get("signal_id"), body.get("reason") or "exec_shell")
                if n < 0:
                    # ★ 2026-11-05：原子写 ABORT 时绝不能回 200，否则执行壳把成交当成
                    #   已上报、清掉 pending_reports ⇒ 成交永久丢失。503 触发重试。
                    log("[ABORT] /report/%s 账本写入失败，返回 503 待重试" % key)
                    self._send(503, {"ok": False, "reason": "ledger_aborted", "schema": SCHEMA})
                    return
                # P1-3（2026-11-03）：BUY 回报顺手回补建仓日（幂等、只补缺；在账本锁内串行化）
                n_hold = _sync_hold_dates(hold_dates, acct,
                                          body.get("strategy") or _pfx, fills)
            resp = {"ok": True, "appended": n, "hold_dates_added": max(n_hold, 0)}
            if hold_dates and "hold_dates" in body:
                # 只有请求显式携带 hold_dates 且该路由配了目标文件时才回执新字段；
                # 旧客户端与未接线路由的响应体保持逐字不变。
                resp["hold_dates_synced"] = max(n_snap, 0)
            self._send(200, resp)

        def log_message(self, fmt, *args):
            # 客户端每 3 秒轮询一次，不逐条刷日志；只在启动与异常时说话
            return

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", default="", help="明确的计划文件路径")
    ap.add_argument("--plan-dir", default=r"D:\\QuantLab\\data\\rebalance_g2")
    ap.add_argument("--account", default="67014907")
    ap.add_argument("--port", type=int, default=58610)
    ap.add_argument("--strategy", default=None,
                    help="signal_id 前缀（g2 / v13 / ...，缺省按计划目录推断）")
    ap.add_argument("--ledger", default="", help="成交回写的账本 CSV 路径（空=不回写）")
    ap.add_argument("--ledger-style", default="g2", choices=["g2", "v13"], help="账本列序样式")
    ap.add_argument("--hold-dates", default="",
                    help="建仓日 JSON 路径（/report BUY 回补 hold_dates，空=不回补；P1-3）")
    # 多策略路由（单端口 58610 服务三个策略；QMT 只放行这一个回环端口）
    ap.add_argument("--sbx-plan-dir", default="", help="G2 沙箱计划目录（/signal/g2sbx）")
    ap.add_argument("--sbx-account", default="70180771", help="G2 沙箱账号")
    ap.add_argument("--sbx-ledger", default="", help="G2 沙箱账本")
    ap.add_argument("--sbx-hold-dates", default="",
                    help="G2 沙箱建仓日 JSON（/report/g2sbx BUY 回补；2026-11-25 自闭环信号版开启）")
    ap.add_argument("--v13-plan-dir", default="", help="V1.3 计划目录（/signal/v13）")
    ap.add_argument("--v13-account", default="67014907", help="V1.3 账号")
    ap.add_argument("--v13-ledger", default="", help="V1.3 账本")
    # ENS 融合桥（2026-11-30）：独立账本/建仓日，默认账号取 schema ens profile。
    # 若生产实际绑定别的账号（如沙箱 70180771），只改 --ens-account 一处。
    ap.add_argument("--ens-plan-dir", default="", help="ENS 计划目录（/signal/ens、/report/ens）")
    ap.add_argument("--ens-account", default="67014907",
                    help="ENS 账号（schema ens profile 权威值 67014907）")
    ap.add_argument("--ens-ledger", default="",
                    help="ENS 账本 CSV（D:\\QMT_POOL\\p16_ensemble_bridge\\ens_trade_log.csv）")
    ap.add_argument("--ens-hold-dates", default="",
                    help="ENS 建仓日 JSON（data/rebalance_g2_ens/g2_ens_hold_dates.json）")
    ap.add_argument("--allow-stale-date", action="store_true",
                    help="允许发布非当天计划（仅调试；生产必须关闭）")
    ap.add_argument("--peak-dir", default="",
                    help="追盈峰值快照根目录（空=项目 data/schedules/peak_snapshots，已被 .gitignore 排除）")
    args = ap.parse_args()

    if not args.strategy:
        args.strategy = "v13" if "v13" in os.path.basename(os.path.normpath(args.plan_dir)) else "g2"
    state = _State(args)
    for k in state.routes:
        env, reason = state.current(k)
        if env is None:
            log("WARN route=%s 启动时没有可用信号：%s（服务照常起，等计划落盘后自动生效）" % (k, reason))
        else:
            log("READY route=%s signal_id=%s orders=%d source=%s"
                % (k, env["signal_id"], len(env["orders"]), env["source"]))

    # ★ 2026-10-30 修：必须用 ThreadingHTTPServer。
    #   早期用单线程 HTTPServer，QMT 执行壳每 3 秒轮询一次；一旦客户端留下半开连接
    #   （实测 18:0x 堆积 CLOSE_WAIT/FIN_WAIT_2），唯一线程就卡在 readline 上，
    #   整个 hub 对**所有**路由失去响应（/health 8 秒超时无返回）——巡检据此误判「hub 未监听」。
    #   线程化后单个慢连接只占自己的线程；daemon_threads 让 Ctrl-C/Stop 能立刻退出。
    srv = _make_server(args.port, state)
    log("LISTEN http://127.0.0.1:%d  routes=%s（只绑回环）" % (args.port, ",".join(sorted(state.routes))))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("bye")
    finally:
        srv.server_close()
    return 0


def _make_server(port, state):
    if ThreadingHTTPServer is not None:
        class _Srv(ThreadingHTTPServer):
            daemon_threads = True
            # 半开连接不应无限期占着线程：读超时 + 允许地址复用（重启后立刻可再绑）
            allow_reuse_address = True

            def handle_timeout(self):
                pass
        return _Srv(("127.0.0.1", int(port)), make_handler(state))
    return HTTPServer(("127.0.0.1", int(port)), make_handler(state))


if __name__ == "__main__":
    sys.exit(main())
