# coding: utf-8
"""执行壳「运行态 TAG 核对」+ 在跑策略清单（2026-10-30 立，2026-11-01 扩到全量）。

**为什么需要**：`--no-restart` 落盘会把新产物写进 `<QMT>\\python\\` 但**不加载**，
于是出现「盘上 TAG = 新、运行中 TAG = 旧」的失真态。此时任何「盘上产物已部署」的
结论都不成立——2026-10-30 审计就是把盘上 TAG（20261030-101114）当成了运行证据，
而日志 INIT 行实际是 20261029-195335 / 20261030-094150，策略当天根本没加载新版。

**判据（只认日志里的 BUILD_TAG 行，不认文件 mtime、不认 BUILD_TAG 出现在文件里）**：
  1. 读 `<QMT>\\python\\<模型>.py` 的 BUILD_TAG（盘上）；
  2. 读当天 FormulaOutput 里**属于该模型**的最后一条 BUILD_TAG（运行中）；
  3. 两者不一致 ⇒ `STALE`（盘上比运行中新）；日志里没有 ⇒ `NOT_RUNNING`。

**★ 2026-11-01 扩量（本脚本曾是误判源）**：旧版 TARGETS 只有 3 个模型，漏了
`STRATEGY_P16_G2_SELFCONTAINED`（沙箱在跑）与 `P16_V13_RISK`（主号在跑），
于是「全部一致」的结论对这两个模型**根本没检查**——2026-11-01 就据此把沙箱
盘上的新产物误判成「构建了没部署的孤儿」。现补全 5 个在跑模型。

**★ 两种 BUILD_TAG 打印形态都要认（2026-11-01 实测）**：
  - 执行壳：`[P16SIG][EXEC] INIT BUILD_TAG=20261030-180615`（同行）
  - 自闭环/风控：`[P16G2I][BUILD] BUILD_TAG=20261101-211006`（**续行**，挂在上一行
    `...WARN...` 之后，靠归属态继承）。旧版只匹配 `INIT BUILD_TAG=` ⇒ 这两个模型
    永远判 `NOT_RUNNING`，加进 TARGETS 也会误报。

**为什么要按模型名过滤**：FormulaOutput 是各策略混写的一个文件，
`STRATEGY_P16_G2_EXEC` 的 INIT 行和 `STRATEGY_P16_G2_EXEC_SBX` 的会长得像，
必须用「模型名.py」精确匹配（`.py` 收尾防父串吃掉子串）。

退出码：0 全部一致 / 1 存在 STALE 或 NOT_RUNNING 或 NO_DISK / 3 路径被拒（交易版）。
"""
from __future__ import print_function

import io
import os
import re
import sys
import time
import unicodedata

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

FORBIDDEN_DIR = r"D:\国金证券QMT交易端"

# 模型名 -> 客户端目录（保持 (model, qmt_dir) 二元组，兼容 p16_close_report 与既有回归）
#
# ★ 2026-11-01 诚哥拍板：`P16_V13_RISK` **移出巡检**（将从 QMT 撤下）。
#   理由是它长期 `passive=True`（`V13_CODES 白名单为空且当日无外部买入委托`），
#   实际上什么都没做；且盘上是 QMT 加密形态、TAG 停在 20261023-110053。
#   ⚠️ 撤下后 **V13 持仓不再有止损/止盈**：`STRATEGY_P16_V13_EXEC` 只是执行壳，
#   只按计划腿下 BUY/SELL，没有任何风控判断（已核：全文件无 STOP/TRAIL 逻辑）。
#   若 V13 要真正持仓，风控得另建（或并入执行壳），见看板 T-20261101-005。
TARGETS = [
    ("STRATEGY_P16_G2_EXEC", r"D:\国金QMT交易端模拟"),
    ("STRATEGY_P16_V13_EXEC", r"D:\国金QMT交易端模拟"),
    ("STRATEGY_P16_G2_SELFCONTAINED", r"D:\QMT交易端模拟"),
    # ★ 2026-12-05（W44）：保留此条，双口径。理由见 MODEL_META 里同名的长注释：
    #   历史日志（11-26/11-27）里它是真的 G2 执行壳；12-01 起盘上换成 P19 探针。
    #   删掉会让历史回放丢模型，也会打红 _test_running_tag.py 的 T11。
    ("STRATEGY_P16_G2_EXEC_SBX", r"D:\QMT交易端模拟"),
]

# 模型 -> (客户端简称, 账号, 角色, 期望模式)。仅用于人读清单，不参与 OK/STALE 判定。
MODEL_META = {
    "STRATEGY_P16_G2_EXEC": ("主号", "67014907", "G2 执行壳（hub /signal/g2）", "live"),
    "STRATEGY_P16_V13_EXEC": ("主号", "67014907", "V13 执行壳（hub /signal/v13，无风控）", "live"),
    # ★ 2026-11-04 订正：沙箱客户端 D:\QMT交易端模拟 的账号是 70180771，
    #   不是 67014907（那是主号）。此前此处写错，导致凡按本表展示账号的地方
    #   （含盘后报告持仓分组）把主号与沙箱并成同一账号。仅人读元数据，不参与判定。
    "STRATEGY_P16_G2_SELFCONTAINED": ("沙箱", "70180771", "G2 全内置信号版（被动）", "passive"),
    # ★ 2026-12-05（W44，T-20261205-006）角色订正。原写「G2 执行壳灰度（DRY_RUN）」已失真：
    #   - 2026-11-25 起沙箱外部腿执行壳被自闭环信号版顶替（见 SELF_CONTAINED 槽位与
    #     scripts\qmt_signal_hub.ps1 的 /report/g2sbx 说明）；
    #   - 2026-12-01 起 D:\QMT交易端模拟\python\STRATEGY_P16_G2_EXEC_SBX.py 装的是
    #     **P19 可转债探针**（BUILD_TAG=20261201-094043，全文 [P19CB] 标签，W29 已查明）。
    #   该条目仍留在 TARGETS 里，是因为（a）11-26/11-27 的历史日志里这个模型名确实是
    #   G2 执行壳（有 [P16SIG][EXEC] INIT/PLAN），删了会让历史回放丢模型；
    #   （b）_test_running_tag.py 的 T11 断言它必须在 TARGETS 内以防漏检。
    #   ⚠️ 因此它的 status=OK 只代表「盘上 TAG == 日志 TAG」，**不代表 G2 沙箱执行壳在跑**。
    #   要看沙箱真实在跑什么，读同表上一行 STRATEGY_P16_G2_SELFCONTAINED。
    "STRATEGY_P16_G2_EXEC_SBX": ("沙箱", "70180771",
                                 "历史槽位：2026-12-01 起该文件名装 P19 可转债探针（G2 沙箱执行壳已于 11-25 停用）",
                                 "p19_probe"),
}

# 已拍板不纳入管理 / 待撤下的模型：反向扫描时跳过，不报 UNLISTED。
# ★ 2026-11-01 诚哥：「P16_V13_RISK 这个就别管它了，我会从 QMT 撤下来」。
#   它长期 passive（白名单为空、positions=0），撤下后 V13 持仓将无止损/止盈
#   （V13 执行壳只是执行壳，无风控逻辑）——见看板 T-20261101-005。
IGNORED_MODELS = {
    "P16_V13_RISK",
}

TAG_RE = re.compile(r'BUILD_TAG\s*=\s*"([0-9A-Za-z._\-]+)"')          # 盘上源码形态（带引号）
BARE_TAG_RE = re.compile(r"BUILD_TAG\s*=\s*([0-9A-Za-z._\-]+)")         # 日志形态（不带引号）
# 归属标记：reqid 行里的 `...\python\<模型>.py_NNN`。取模型名做等值比较，不用子串
# （子串匹配会让 `_G2_EXEC` 吃掉 `_G2_EXEC_SBX`，且漏掉裸写的续行）。
MODEL_RE = re.compile(r"\\python\\([A-Za-z0-9_]+)\.py_\d+")
PASSIVE_RE = re.compile(r"passive=(True|False)", re.I)
DRYRUN_RE = re.compile(r"dry_run=(True|False)", re.I)
MODETAG_RE = re.compile(r"MODE=(\w+)")



def _norm(p):
    return os.path.normcase(os.path.normpath(p or "")).rstrip("\\/")


def _is_forbidden(path):
    return _norm(FORBIDDEN_DIR) in _norm(path)


def disk_tag(qmt_dir, model):
    """盘上产物的 BUILD_TAG；文件缺失/读不到返回 (None, 原因)。

    ★ 2026-11-01：QMT 会把**人工在策略编辑器里粘贴过的模型**存成加密形态
    （`MiFBOecYoHXUplIe...` 之类 base64 密文，`P16_V13_RISK.py` 即此形态），
    读不到 BUILD_TAG 字面量属正常。调用方据此判 `ENCRYPTED`（只核对运行态，
    不与盘上比对），**不得**当成 NO_DISK 报警——那会让主号唯一的风控策略
    每天都挂在「不一致」里。
    """
    p = os.path.join(qmt_dir, "python", "%s.py" % model)
    if not os.path.exists(p):
        return None, "盘上产物不存在: %s" % p
    try:
        raw = open(p, "rb").read()
    except Exception as e:
        return None, "读取失败: %s" % str(e)[:60]
    txt = raw.decode("gbk", "replace")
    m = TAG_RE.search(txt)
    if not m:
        # 加密形态识别：无 python 语法特征、整段像 base64
        head = raw[:64].decode("ascii", "ignore")
        looks_b64 = bool(head) and all(
            c.isalnum() or c in "+/=_-" for c in head)
        if looks_b64 or "def init" not in txt:
            return None, "ENCRYPTED:盘上为 QMT 加密形态，无 BUILD_TAG 字面量（正常，仅核对运行态）"
        return None, "盘上产物无 BUILD_TAG 字面量（明文但缺标记，需查构建）"
    return m.group(1), ""


def _model_lines(txt, model):
    """按「归属态」取本模型的日志行（含续行）。

    ★ 2026-10-30 修：旧实现用 `模型名.py in line` 子串过滤，只能命中每次 print 的首行，
    续行全丢；且 `_G2_EXEC` 会吃掉 `_G2_EXEC_SBX`。改为正则取模型名做**等值比较**，
    续行继承上一条归属。今天 INIT 恰好都带前缀所以旧实现"看起来对"，但那是运气。

    ★ 注意：取 tag 时仍用**行序最后一条**（`tags[-1]`），不要改成按时间戳排序——
    日志是追加写，行序 = 真实最后状态；而本机曾发生时钟前跳（2026-10-30 19:22 前跳
    19 小时），按时间戳排序会把更早的老 TAG 当成最新的。
    """
    owner = ""
    out = []
    for ln in txt.splitlines():
        m = MODEL_RE.search(ln)
        if m:
            owner = m.group(1)
        if owner == model:
            out.append(ln)
    return out


def running_tag(qmt_dir, model, date_str=None):
    """当天日志里该模型最后一条 BUILD_TAG。返回 (tag, 原因)。

    ★ 两种打印形态都认（2026-11-01 实测）：
      · 执行壳同行形态：`[P16SIG][EXEC] INIT BUILD_TAG=20261030-180615`
      · 自闭环/风控续行形态：上一行是 `... WARN ...`，下一行裸写
        `[P16G2I][BUILD] BUILD_TAG=20261101-211006`（靠归属态继承到本模型）。
      旧实现只匹配 `INIT BUILD_TAG=` ⇒ 后两个模型永远 NOT_RUNNING（加入 TARGETS 即误报）。
    ★ 取**行序最后一条**，不按时间戳排序：日志是追加写，行序 = 真实最后状态；
      本机 2026-10-30 19:22 发生过时钟前跳 19 小时，按时间戳排序会把老 TAG 当最新。
    """
    date_str = date_str or time.strftime("%Y%m%d")
    p = os.path.join(qmt_dir, "userdata", "log", "XtClient_FormulaOutput_%s.log" % date_str)
    if not os.path.exists(p):
        return None, "当天日志不存在: %s" % p
    try:
        txt = open(p, "rb").read().decode("utf-8", "replace")
    except Exception as e:
        return None, "日志读取失败: %s" % str(e)[:60]
    tags = []
    for ln in _model_lines(txt, model):
        # 同行 `INIT BUILD_TAG=` 与续行 `[BUILD] BUILD_TAG=` 都走 BARE_TAG_RE：
        # 该正则只要「BUILD_TAG=<值>」，不关心前缀，两种形态天然覆盖。
        # 唯一要排除的是**盘上源码形态**（带引号），日志里不会出现，但保险起见跳过含引号的。
        if '"' in ln:
            continue
        m = BARE_TAG_RE.search(ln)
        if m:
            tags.append(m.group(1))
    if not tags:
        return None, "日志里没有该模型的 BUILD_TAG（策略未启动/未加载）"
    return tags[-1], ""


def running_mode(qmt_dir, model, date_str=None):
    """从当天日志里推断该模型的运行模式（供人读清单，不参与判定）。

    返回 dict：passive / dry_run / mode_tag / last_ts（取不到给 None）。
    """
    date_str = date_str or time.strftime("%Y%m%d")
    p = os.path.join(qmt_dir, "userdata", "log", "XtClient_FormulaOutput_%s.log" % date_str)
    out = {"passive": None, "dry_run": None, "mode_tag": None, "last_ts": None}
    if not os.path.exists(p):
        return out
    try:
        txt = open(p, "rb").read().decode("utf-8", "replace")
    except Exception:
        return out
    for ln in _model_lines(txt, model):
        if ln[:4].isdigit():
            out["last_ts"] = ln[:19]
        m = PASSIVE_RE.search(ln)
        if m:
            out["passive"] = m.group(1).lower() == "true"
        m = DRYRUN_RE.search(ln)
        if m:
            out["dry_run"] = m.group(1).lower() == "true"
        m = MODETAG_RE.search(ln)
        if m:
            out["mode_tag"] = m.group(1)
    return out


def check_one(model, qmt_dir, date_str=None):
    """返回 dict：status ∈ OK / STALE / NOT_RUNNING / ENCRYPTED / NO_DISK / FORBIDDEN。

    ENCRYPTED = 盘上是 QMT 加密形态（无 TAG 可读），只核对「是否在跑」，
    不与盘上比对 ⇒ 不算不一致（`P16_V13_RISK` 常态）。
    """
    if _is_forbidden(qmt_dir):
        return {"model": model, "status": "FORBIDDEN", "note": "交易版路径一律不碰"}
    dt, dnote = disk_tag(qmt_dir, model)
    rt, rnote = running_tag(qmt_dir, model, date_str)
    if dt is None:
        encrypted = dnote.startswith("ENCRYPTED")
        if encrypted:
            # 加密形态：无法比对，只能证明「有没有在跑」
            if rt is None:
                return {"model": model, "status": "NOT_RUNNING", "disk": None,
                        "running": None, "note": rnote}
            return {"model": model, "status": "ENCRYPTED", "disk": None, "running": rt,
                    "note": "盘上为加密形态（无法比对），运行中 TAG=%s" % rt}
        return {"model": model, "status": "NO_DISK", "disk": None, "running": rt,
                "note": dnote}
    if rt is None:
        return {"model": model, "status": "NOT_RUNNING", "disk": dt, "running": None,
                "note": rnote}
    if dt != rt:
        return {"model": model, "status": "STALE", "disk": dt, "running": rt,
                "note": "盘上是 %s，日志里在跑的是 %s（--no-restart 落盘后未加载）" % (dt, rt)}
    return {"model": model, "status": "OK", "disk": dt, "running": rt, "note": ""}


def inventory(date_str=None):
    """在跑策略清单（人读）。返回 [dict]，每项含 client/account/role/mode/tag/status。

    只对**当天日志里出现过**的模型出条目；TARGETS 之外的在跑模型也会被列出来
    （标 `unlisted`），防止再出现「漏检却报全部一致」。
    """
    date_str = date_str or time.strftime("%Y%m%d")
    rows = []
    for model, qmt_dir in TARGETS:
        r = check_one(model, qmt_dir, date_str)
        meta = MODEL_META.get(model, ("?", "?", "未登记", "?"))
        mode = running_mode(qmt_dir, model, date_str)
        rows.append({
            "model": model, "client": meta[0], "account": meta[1], "role": meta[2],
            "expect": meta[3], "status": r["status"], "disk": r.get("disk"),
            "running": r.get("running"), "note": r.get("note") or "",
            "passive": mode["passive"], "dry_run": mode["dry_run"],
            "mode_tag": mode["mode_tag"], "last_ts": mode["last_ts"],
        })

    # 反向扫描：当天日志里出现、但不在 TARGETS 里的模型（防漏检）
    # ★ 2026-11-01：`IGNORED_MODELS` 里的模型跳过（诚哥已拍板撤下/不纳入管理），
    #   否则每天都会被标 UNLISTED 刷屏。
    listed = set(m for m, _ in TARGETS)
    seen = {}
    for qdir in sorted(set(d for _, d in TARGETS)):
        if _is_forbidden(qdir):
            continue
        p = os.path.join(qdir, "userdata", "log", "XtClient_FormulaOutput_%s.log" % date_str)
        if not os.path.exists(p):
            continue
        try:
            txt = open(p, "rb").read().decode("utf-8", "replace")
        except Exception:
            continue
        for ln in txt.splitlines():
            m = MODEL_RE.search(ln)
            if m and m.group(1) not in listed and m.group(1) not in IGNORED_MODELS:
                seen.setdefault(m.group(1), set()).add(qdir)
    for model, dirs in sorted(seen.items()):
        rows.append({
            "model": model, "client": "?", "account": "?", "role": "未登记（日志里出现）",
            "expect": "?", "status": "UNLISTED", "disk": None, "running": None,
            "note": "不在 TARGETS 里，建议登记以免漏检", "passive": None, "dry_run": None,
            "last_ts": None,
        })
    return rows


def ledger_holdings(ledger_csv):
    """从策略账本 CSV 反推净持仓 {code: vol}（只保留 >0）。

    ★ 2026-11-04（盘后报告持仓口径修正）：执行壳 POS 自报是**整个账号**的持仓，
      G2 与 V1.3 共用 67014907，不能按模型切分。要回答「各策略持仓」必须用各自
      账本的 BUY-SELL 净额反推（与 push_strategy_metrics_card._ledger_positions
      同口径，但这里只取数量，不算成本，避免报告层依赖浮动盈亏）。

    兼容两种列序：
      G2  g2_trade_log.csv : time,account_id,code,side,vol,price,order_id,remark,reason
      V13 qmt_trade_log.csv: time,code,side,vol,price,score,order_id,account_id
    只读文件；缺失/解析失败返回 {}（调用方据此标「账本不可用」，不猜空仓）。
    """
    import csv as _csv
    import io as _io
    if not ledger_csv or not os.path.isfile(ledger_csv):
        return {}
    vols = {}
    try:
        with _io.open(ledger_csv, encoding="utf-8-sig", errors="replace", newline="") as f:
            for r in _csv.DictReader(f):
                code = (r.get("code") or "").strip()
                side = (r.get("side") or "").strip().upper()
                try:
                    vol = int(float(r.get("vol") or 0))
                except (TypeError, ValueError):
                    continue
                if not code or vol <= 0 or side not in ("BUY", "SELL"):
                    continue
                vols[code] = vols.get(code, 0) + (vol if side == "BUY" else -vol)
    except Exception:
        return {}
    return {k: v for k, v in vols.items() if v > 0}


def positions_payload(date_str, models):
    """构造持仓存档 payload。

    ★ 语义：`found` 只由「是否解析到任何 POS 自报」决定，**与持仓数无关**。
      没有 POS 行（旧版执行壳/未启动）时 `found=False` 且 `models={}` ——
      下游必须据此判「查不到」，绝不能当成「空仓」（AGENTS 红线）。
    """
    return {
        "date": str(date_str),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "exec_shell POS self-report（FormulaOutput）",
        "found": bool(models),
        "models": models or {},
    }


def _fmt_mode(r):
    """把 passive/dry_run/mode 拼成人读串。

    ★ 2026-12-06（W48-B）：`expect=p19_probe` 的槽位日志里既没有 passive= 也没有
    dry_run=（P19 探针打的是 `[P19CB]` 方言），旧实现因此只剩 `-`，人读表看不出
    「这一行装的是探针，不是执行壳」。判据优先于被动/主动推断：探针不交易，
    标 passive/active 反而误导。

    ⚠️ 但**不能无条件按 expect 覆盖**：11-26/11-27 的历史日志里该槽位是真 G2
    执行壳（打 `dry_run=True` + `MODE=DRY_RUN`），若一律标 `P19探针` 就把历史
    回放改失真了（W46 的回归基准正是那两天的逐字输出）。因此顺序是：
    「日志里读得到 dry_run/passive」→ 按日志；「一条都没有且 expect=p19_probe」
    → 才是探针。
    """
    parts = []
    if r.get("dry_run") is True:
        parts.append("DRY_RUN")
    elif r.get("dry_run") is False:
        parts.append("live")
    if r.get("passive") is True:
        parts.append("passive")
    elif r.get("passive") is False:
        parts.append("active")
    if not parts and r.get("expect") == "p19_probe":
        return "P19探针"
    return "/".join(parts) if parts else "-"


def _disp_w(s):
    """终端显示宽度（中日韩全角算 2 列）。Python 的 %-Ns 只数字符，中文会错位。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


_BREAK_AFTER = "，；。、）)："


def _wrap_disp(s, width):
    """按**显示宽度**折行，优先断在中文标点后。

    role 是给人读的长句（最长 80+ 字），直接按字符数折会把「11-25」这种词劈开，
    也会因为中文占 2 列而把表撑爆。先按标点切成小块再贪心装箱，单块超宽才硬折。
    """
    chunks, cur = [], ""
    for ch in s:
        cur += ch
        if ch in _BREAK_AFTER:
            chunks.append(cur)
            cur = ""
    if cur:
        chunks.append(cur)

    out, line, line_w = [], "", 0
    for ck in chunks:
        ck_w = _disp_w(ck)
        if ck_w > width:                      # 单块超宽：硬折
            if line:
                out.append(line)
                line, line_w = "", 0
            buf = ""
            for ch in ck:
                w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
                if buf and line_w + w > width:
                    out.append(buf)
                    buf, line_w = "", 0
                buf += ch
                line_w += w
            line = buf
            continue
        if line and line_w + ck_w > width:
            out.append(line)
            line, line_w = "", 0
        line += ck
        line_w += ck_w
    if line:
        out.append(line)
    return out or ["-"]


POS_RE = re.compile(r"POS(?:\s+(\w+))?\s+(\d{6}\.(?:SH|SZ|BJ))\s+vol=(\d+)\s+can=(\d+)\s+cost=([\d.]+)")
POS_EMPTY_RE = re.compile(r"POS(?:\s+(\w+))?\s+n=0\b")


def latest_positions(qmt_dir, date_str=None):
    """从当天 FormulaOutput 里解析**最后一次** POS 自报，返回账户持仓。

    ★ 为什么需要（2026-11-02）：xtquant 在 QMT 2.1.33 已死，外部 reconcile/sync_deals
      全部失败 ⇒ 盘后报告只能写「以客户端为准」。执行壳内置侧每轮打 `POS <code> vol=
      can= cost=`（见 strategy_p16_g2_exec._dump_positions），这里把它解析回来，
      让报告能给出**真实持仓**而不是「请自行查看客户端」。

    返回 (positions, meta)：
      positions = {code: {"vol": int, "can": int, "cost": float}}
      meta      = {"ts": 最后一条 POS 的时间戳, "n": 票数, "found": 是否找到 POS 行,
                   "err": 最后一条 POS-ERR（若该次查询失败）}
    **查询失败 ≠ 空仓**：若最后一次是 POS-ERR，`found=False` 且 `err` 非空，
    调用方必须报「查不到」而不是「0 持仓」。
    """
    date_str = date_str or time.strftime("%Y%m%d")
    p = os.path.join(qmt_dir, "userdata", "log", "XtClient_FormulaOutput_%s.log" % date_str)
    meta = {"ts": None, "n": 0, "found": False, "err": ""}
    if not os.path.exists(p):
        return {}, meta
    try:
        txt = open(p, "rb").read().decode("utf-8", "replace")
    except Exception:
        return {}, meta

    cur = {}
    cur_ts = None
    started = False
    for ln in txt.splitlines():
        if "POS-ERR" in ln:
            meta["err"] = ln.split("output = ")[-1][:120]
            continue
        if "POS " not in ln and "POS\tn" not in ln:
            continue
        m = POS_EMPTY_RE.search(ln)
        if m:
            cur = {}
            started = True
            cur_ts = ln[:19] if ln[:4].isdigit() else cur_ts
            continue
        m = POS_RE.search(ln)
        if m:
            # 带时间戳前缀 = 新一次自报的第一行；无时间戳 = 同一次自报的续行
            if ln[:4].isdigit():
                cur = {}
                cur_ts = ln[:19]
            started = True
            cur[m.group(2)] = {"vol": int(m.group(3)), "can": int(m.group(4)),
                               "cost": float(m.group(5))}
    meta["found"] = started
    meta["n"] = len(cur)
    meta["ts"] = cur_ts
    return cur, meta


def main(argv):
    date_str = None
    for a in argv[1:]:
        if a.startswith("--date="):
            date_str = a.split("=", 1)[1].strip()
    bad = 0
    print("[TAGCHECK] %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    print("")
    print("【在跑策略清单】")
    print("  %-9s %-32s %-17s %-16s %-10s %s" % (
        "客户端", "策略", "运行TAG", "盘上TAG", "模式", "状态"))
    rows = inventory(date_str)
    for r in rows:
        tag_disp = r["running"] or "-"
        disk_disp = r["disk"] or "-"
        if r["status"] == "UNLISTED":
            tag_disp = "-"
        print("  %-9s %-32s %-17s %-16s %-10s %s" % (
            r["client"], r["model"], tag_disp, disk_disp, _fmt_mode(r), r["status"]))
        if r["note"]:
            print("           └ %s" % r["note"])
    print("")

    # ★ 2026-12-06（W48-C）：`MODEL_META` 的 role 此前全仓库无打印点，W44 订正的
    #   角色文字只在源码里可见。role 最长 80 列（显示宽度），塞进 6 列表会把表撑爆，
    #   改为表下独立小节、按 96 显示列折行（当前最长 80 + 9 缩进 = 89 列，单行不折）。
    #   仅人读，不参与 OK/STALE 判定。
    print("【角色口径】（MODEL_META.role，人读；不参与判定）")
    for r in rows:
        print("  [%s] %s" % (r["client"], r["model"]))
        for ln in _wrap_disp(r["role"] or "-", 96):
            print("         " + ln)
    print("")

    print("【逐项核对】")
    for model, qmt_dir in TARGETS:
        r = check_one(model, qmt_dir, date_str)
        print("  [%-11s] %-32s disk=%-16s running=%-16s %s" % (
            r["status"], model, r.get("disk") or "-", r.get("running") or "-",
            r.get("note") or ""))
        if r["status"] in ("STALE", "NOT_RUNNING", "NO_DISK", "FORBIDDEN"):  # ENCRYPTED 不算不一致
            bad += 1
    if bad:
        print("[TAGCHECK] %d 项不一致：盘上产物不等于正在运行的代码" % bad)
        return 1
    print("[TAGCHECK] 全部一致")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
