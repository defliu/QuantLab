# coding: utf-8
"""P16 午间链路复盘（2026-10-29 重写，替代 DE 版「午休持仓复盘」）。

**为什么重写**：旧版由 LLM 读一堆**已作废**的数据源（文件桥 cfg 账本、`heart_*.json` 心跳、
10-16 的旧持仓快照）拼出报告，结论长期是「ENS 遗留 -17%、V13 心跳 112 万秒」这类**陈旧噪声**，
而且持仓数根本无法实测（xtquant 在 2.1.33 不可用）。

**新口径（只报可验证的事实）**：
  1. hub **单实例 58610** 是否在听，以及 `/health` 里 g2 / g2sbx / v13 三条路由各自 ok
     （2026-10-30 改：旧版查 58710/58711/58712，hub 收成单端口多路由后每天固定三条假警）；
  2. 当天**计划腿**（G2 主号 / G2 沙箱 / V13 主号）与执行壳日志里的 **ORDER / FILL** 对齐，
     直接给出「计划 N 腿 → 下单 M 腿 → 成交 K 腿」以及逐腿差异；
  3. **不推测持仓**：外部没有可靠持仓源，报告明写「以客户端为准」。

产物：data/schedules/p16_midday_<date>.md 并推飞书（LARK_SRC_TAG=[QD]）。
退出码：0 正常（含停机开关跳过） / 2 推送失败。
"""
from __future__ import print_function

import io
import json
import os
import re
import socket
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
import is_trade_day as ITD  # noqa: E402

D = time.strftime("%Y%m%d")
SCHED = os.path.join(HERE, "data", "schedules")

SHELLS = [
    # 名字, 计划文件, 客户端日志目录, hub 路由 key, 模型名, 是否 DRY
    ("G2 主号", os.path.join(HERE, "data", "rebalance_g2", "rebalance_g2_%s.plan.json" % D),
     r"D:\国金QMT交易端模拟", "g2", "STRATEGY_P16_G2_EXEC", False),
    # ★ 2026-12-05（T-20261205-005 / W38）：沙箱槽位**已换件**。
    #   `STRATEGY_P16_G2_EXEC_SBX.py` 于 2026-11-27 退役（备份在客户端目录外
    #   `_deploy_bak\STRATEGY_P16_G2_EXEC_SBX.py.retired20261127`），此后该槽位装的是
    #   P19 可转债探针（前缀 `[P19CB]`，脚本内有 `TEST_DATE` 日期门控 ⇒ 非当日永远 return False），
    #   于是午报天天报「G2 沙箱 无 INIT」，纯噪音。
    #   真正在沙箱号 70180771 跑的是自闭环壳 `STRATEGY_P16_G2_SELFCONTAINED.py`
    #   （前缀 `[P16G2I]`；自己算信号、不落计划文件、成交回写 hub `/report/g2sbx`）。
    ("G2 沙箱", os.path.join(HERE, "data", "rebalance_g2", "sbx", "rebalance_g2_%s.json" % D),
     r"D:\QMT交易端模拟", "g2sbx", "STRATEGY_P16_G2_SELFCONTAINED", True),
    ("V13 主号", os.path.join(HERE, "data", "rebalance_v13", "rebalance_v13_%s.plan.json" % D),
     r"D:\国金QMT交易端模拟", "v13", "STRATEGY_P16_V13_EXEC", False),
]

# ★ 2026-12-05（W38）：执行壳日志「方言」映射 —— 为什么不能只换前缀字符串。
#   `[P16SIG][EXEC]` 与 `[P16G2I]` 的**行结构完全不同**：
#     · 旧执行壳：`INIT ... BUILD_TAG=xxx` 同一条 print；ORDER/FILL 是 `BUY 600000.SH 100@9.9`；
#     · 自闭环壳：`INIT` 与 `BUILD BUILD_TAG=xxx` 是**两条独立事件**；
#       `[P16G2I][SIG-PLAN] {...} orders=N` 的 `N` 还落在**下一条续行**
#       （实测 20261204 L162 只到 `orders=`，L164 才是 `0`）；
#       ORDER 是 `SELL <remark> <uid> 600000.SH 200股@3.680`（股数与 `@` 之间可能夹坏字节）；
#       FILL 是 `000863.SZ SELL vol=200 px=3.6800 ... status=FILLED`，
#       另有 `status=ABANDONED` + `vol=0` 的废单**必须剔除**，否则把废单当成交。
#   只换前缀会让 LINE_RE/ORDER_RE/FILL_RE 全部失配，比不改更糟（637 条日志会读成 0 腿）。
SHELL_DIALECT = {
    "STRATEGY_P16_G2_SELFCONTAINED": "p16g2i",
}
SHELL_PREFIX = {
    "STRATEGY_P16_G2_SELFCONTAINED": "[P16G2I]",
}

HUB_PORT = 58610             # 白名单内唯一可用的回环端口

LINE_RE = re.compile(r"\[P16SIG\]\[EXEC\] ([A-Z?\-]+)\s*(.*)$")
# 自闭环壳事件行：`[P16G2I][SIG-PLAN] ...` / `[P16G2I][INIT] ...` / `[P16G2I][FILL] ...`
LINE_RE_G2I = re.compile(r"\[P16G2I\]\[([A-Z?\-]+)\]\s*(.*)$")
# `[P16G2I][SIG-PLAN] {'tier': 2, ...} orders=` ← 数值在下一行，故用「先存 rest、再拼续行」
G2I_SIGPLAN_ORDERS_RE = re.compile(r"orders\s*=\s*(\d+)")
G2I_BUILD_TAG_RE = re.compile(r"BUILD_TAG=([0-9A-Za-z._\-]+)")
# `SELL P16_2LL P16_20261204_0001 000863.SZ 200股@3.680`（`200` 后可能夹 0xEF 类坏字节）
G2I_ORDER_RE = re.compile(r"(BUY|SELL)\s+\S+\s+\S+\s+([0-9]{6}\.[A-Z]{2})\s+(\d+)[^\d@]*@\s*([0-9.]+)")
# `000863.SZ SELL vol=200 px=3.6800 src=ref_price status=FILLED ...`
G2I_FILL_RE = re.compile(r"([0-9]{6}\.[A-Z]{2})\s+(BUY|SELL)\s+vol=(\d+)\s+px=([0-9.]+)")
G2I_STATUS_RE = re.compile(r"status=([A-Z_]+)")
ORDER_RE = re.compile(r"(BUY|SELL)\s+([0-9]{6}\.[A-Z]{2})\s+(\d+)@([0-9.]+)")
# FILL 行有两种格式，必须都吃：
#   旧产物（BUILD_TAG ≤ 20261029-195335）：`FILL 603529.SH 300@19.260`
#   新产物（≥ 20261030-180615）：            `FILL 603529.SH BUY 300@19.266 remark=g2-…`
# ★ 2026-10-31 CC 复核 N1（P0）：新产物自 commit 18be561 起在 FILL 行加了 side，
#   而旧正则要求「代码紧跟 数字@价」，中间夹一个 BUY 就命中失败 ⇒ 部署新产物后
#   **所有成交在午间/盘后报告里读成 0 腿**。方向组设为可选，两种格式都能解析。
FILL_RE = re.compile(r"([0-9]{6}\.[A-Z]{2})(?:\s+(BUY|SELL))?\s+(\d+)@([0-9.]+)")
# ★ 2026-11-04（T-20261104-004 A2）：121808 起执行壳带**止损腿**，它的委托/成交 remark
#   是 `<8位token>ST`（换仓腿是 `<token>-N`），见 build/strategy_p16_g2_exec.py:670/719。
#   止损成交必须从「计划 vs 成交」对齐里分离，否则：
#     · 同 code 恰好也在换仓计划里被 SELL ⇒ 止损成交量叠加导致假 ✔；
#     · 计划 0 腿时报告却显示「成交 1 腿」，读报告的人以为计划漏了。
#   旧版（090931）止损成交因归属缺陷打的是 `FILL? ... remark=xxxST（非本策略，不回写）`，
#   121808 的 fills_seen 归属前置修好后变成正常 `FILL ... remark=xxxST` ⇒ 本分流才生效。
STOP_MARK_RE = re.compile(r"(?:uid|remark)=[0-9A-Za-z]*ST(?![0-9A-Za-z])")
# 归属态判据：reqid 行里 `...\python\<模型>.py_NNN`。取模型名做**等值比较**，
# 不用子串匹配（`_G2_EXEC` 会吃掉 `_G2_EXEC_SBX`）。
MODEL_RE = re.compile(r"\\python\\([A-Za-z0-9_]+)\.py_\d+")
TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")


def _port_open(port):
    s = socket.socket()
    s.settimeout(0.8)
    try:
        s.connect(("127.0.0.1", int(port)))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _hub_health(port, timeout=3.0):
    """GET /health → {route_key: (ok, reason)}；不可达返回 None。"""
    try:
        from urllib.request import urlopen
    except ImportError:
        from urllib2 import urlopen
    try:
        resp = urlopen("http://127.0.0.1:%d/health" % int(port), timeout=timeout)
        body = resp.read()
        resp.close()
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return None
    out = {}
    for r in data.get("routes") or []:
        out[str(r.get("key"))] = (bool(r.get("ok")), str(r.get("reason") or ""))
    return out


def _load_plan(path):
    if not os.path.exists(path):
        return None
    try:
        return json.load(io.open(path, encoding="utf-8"))
    except Exception:
        return None


def _artifact_hint(client_dir, model, prefix):
    """判断「该壳当前装载的是不是 P16 策略」（2026-12-05 W38）。

    **为什么需要**：壳退役换件后，午报只会笼统报「无 INIT（策略未启动/未加载）」，
    读报告的人分不清「策略没起来」和「这个槽位根本不是 P16 策略了」——
    2026-11-27 起沙箱槽位装的是 P19 探针，午报连续一周报噪音就是这么来的。

    做法：直接读客户端 `python\<模型>.py` 部署件，找 P16 的事件前缀字面量。
    前缀是纯 ASCII（`[P16G2I]` / `[P16SIG][EXEC]`），在 GBK/UTF-8 下字节相同，
    所以按 bytes 查即可，不必猜部署件编码。
    返回 ""（部署件没问题）或一句人话（为什么可疑）。
    """
    p = os.path.join(client_dir, "python", model + ".py")
    if not os.path.isfile(p):
        return "部署件不存在：%s —— 请核对是否换过模型名" % p
    try:
        raw = open(p, "rb").read()
    except Exception as e:
        return "部署件读取失败：%s（%s）" % (os.path.basename(p), str(e)[:60])
    if prefix.encode("ascii", "ignore") not in raw:
        return ("该壳当前装载的不是 P16 策略，请核对部署件"
                "（%s 里找不到 %s）" % (os.path.basename(p), prefix))
    return ""


def _scan_log(client_dir, model, dialect=None):
    """按「归属态」扫日志，返回 [(kind, rest, ts)]。

    **为什么不能用 `模型名.py in line`**（2026-10-30 审计，P0）：QMT 的 FormulaOutput 格式是
    「一条 print 的首行带 `reqid = 0<路径>\\python\\<模型>.py_NNN, output = ` 前缀，多行 print
    的后续行裸写」。按子串过滤只能命中每次打印的**第一行**——实测当日 90 条事件行里 14 条是续行，
    而 G2 的 **ORDER 2/2、FILL 3/3 全是续行**，报告因此把「两条腿全部成交」读成「下单 0 腿、成交 1 腿」。

    **状态机口径**：
      · 命中 `...\\python\\<模型>.py_NNN` 的行 ⇒ 切换当前归属模型，并记录该行时间戳；
      · 不命中归属标记的行 ⇒ 视为**上一条 print 的续行**，继承当前归属模型与时间戳；
      · 归属模型 == 本模型 且 命中 `[P16SIG][EXEC]` ⇒ 计入事件；
      · 归属模型 == 本模型 但**不命中** `[P16SIG][EXEC]`、且上一行是 `[P16SIG][EXEC]` 事件
        ⇒ 产出 `("CONT", 原文, ts)` 续行事件（★ 2026-10-31 CC 复核 §3 修：多行 INIT 的
        `BUILD_TAG=` 就落在这种续行里，不产出 CONT 的话 `_summarize_events` 的 pending_init
        永远等不到，那处修复就是死代码）。

    时间戳随归属一起继承，是为了让盘后报告按 `ts[11:16] <= "15:10"` 过滤时，续行也能拿到
    真实时间（旧实现对续行切 `line[:19]` 得到 `[P16SIG][EXEC] FILL`，`[11:16]` 取到 `EC] F`，
    字符串比较恒为 False ⇒ 修好续行后盘后仍会全丢）。

    ★ 2026-12-05（W38）：`dialect` 决定吃哪一套行格式；缺省按 `SHELL_DIALECT[model]` 查表
      （`p16sig` = `[P16SIG][EXEC]` 旧执行壳；`p16g2i` = `[P16G2I]` 沙箱自闭环壳）。
    """
    if dialect is None:
        dialect = SHELL_DIALECT.get(model, "p16sig")
    line_re = LINE_RE_G2I if dialect == "p16g2i" else LINE_RE
    p = os.path.join(client_dir, "userdata", "log", "XtClient_FormulaOutput_%s.log" % D)
    if not os.path.exists(p):
        return []
    try:
        txt = open(p, "rb").read().decode("utf-8", "replace")
    except Exception:
        return []
    out = []
    owner = ""
    ts = ""
    prev_was_event = False        # 本模型块内是否已出现过 [P16SIG][EXEC] 事件
                                  # （CC §3.2：它只在切换模型时重置，不随每条 CONT 复位——
                                  #   所以判据实际是「本模型块内出现过事件之后的任意非空裸行」，
                                  #   不是严格的「紧邻上一行是事件」。行为无害：CONT 只喂 pending_init）
    for line in txt.splitlines():
        m = MODEL_RE.search(line)
        if m:
            owner = m.group(1)
            tm = TS_RE.match(line)
            ts = tm.group(1) if tm else ts
        if owner != model:
            prev_was_event = False
            continue
        em = line_re.search(line)
        if em:
            out.append((em.group(1).strip(), em.group(2).strip(), ts))
            prev_was_event = True
            continue
        if prev_was_event and line.strip():
            # 本模型某条事件的续行（裸写行）。只保留非空行，避免把分隔空行当续行。
            out.append(("CONT", line.strip(), ts))
    return out


def _summarize_events(evts, dialect=None):
    """返回 (init_tag, orders, fills, counts, foreign_fills)。

    ★ `FILL?` **绝不并入 fills**（2026-10-30 审计，P0）：执行壳里 `FILL?` 的语义是
    「这条成交不是我的，绝不回写账本」（`strategy_p16_g2_exec.py` 的归属判定）。
    旧实现用 `kind.startswith("FILL")` 把它当自有成交累计，于是
      · V13 面板把 G2 的 2 笔成交算成自己的（纯串账）；
      · G2 沙箱（DRY）把 `FILL? 300@19.100` 当成自己的成交，还因 300>100 判「超额完成 ✔」。
    `FILL?` 单独计数，报告里渲染成「他人成交留痕 N 条」，只作排障线索。

    ★ fills 现在带**方向**（2026-10-30 CC 复核 §3.3）：执行壳的 FILL 行本身不写方向
    （`FILL 603529.SH 300@19.260`），方向只能从同批 ORDER 行推断（`BUY 603529.SH 800@19.23`）。
    旧实现不带方向，导致「计划 SELL 100 / 成交 BUY 800」被判成 ✔ 完成——
    而今天 G2 计划恰好被 19:22 补跑覆盖成了 1 腿 SELL，报告就渲染出一个假 ✔。
    方向推断规则：同一 code 在本模型事件流里最近一条 ORDER 的 action；推断不到记 "?"。

    ★ 2026-11-04（T-20261104-004 A2）：**止损腿与换仓腿分流**。返回签名保持 5 元组不变
      （`p16_close_report.py` 与 `_test_reports_port.py` 共 5 处解包，改签名会全线崩），
      止损信息塞进 `counts` 的下划线内部键：
        · `_STOP_FILL`          正常 `FILL` 但 remark 带 ST（121808 起）→ 不进 fills，避免污染对齐；
        · `_STOP_FILL_FOREIGN`  旧版缺陷的 `FILL? ...ST（非本策略，不回写）`→ 仍计入 foreign_fills
                                （保持既有「他人成交留痕」口径），另外单独计数供报告提示需回填。
      事件类计数（`STOP`=HIT / `STOP-ORDER` / `STOP-EXC` / `STOP-RETRY-NEXT-TICK`）由
      `counts[kind] += 1` 天然产生，之前只是渲染层没用，不是「静默丢弃」。

    ★ 2026-12-05（W38）：加 `dialect` 参数分派。`p16g2i`（沙箱自闭环壳）走
      `_summarize_g2i` —— 它的 INIT/BUILD 分离、FILL 是 `vol=/px=/status=` 形态、
      计划腿数来自 `SIG-PLAN`，与旧执行壳不是同一套语法。返回签名保持 5 元组不变
      （`p16_close_report.py` 与 `_test_reports_port.py` 共 8 处解包）。
    """
    if dialect == "p16g2i":
        return _summarize_g2i(evts)
    orders, fills, counts = [], [], {}
    init_tag = ""
    foreign_fills = 0
    stop_fills = 0
    stop_fills_foreign = 0
    side_by_code = {}
    pending_init = False      # 上一事件是「INIT 但未带 TAG」⇒ 等后续 CONT 续行里的 BUILD_TAG
    pending_skipped = 0       # 已跳过多少条未命中 TAG 的 CONT（上限 3，防无限悬置）
    for kind, rest, ts in evts:
        if kind == "CONT":
            # 续行：只服务 pending_init，不计入 counts（它不是独立事件）
            # ★ 2026-10-31 CC 复核 §3.1：`pending_init` 不能在「第一条 CONT 没命中」时清掉——
            #   另一模型的裸续行不带 reqid，owner 不切换，会被当成本模型的 CONT 插进来；
            #   若它恰好夹在 INIT 与 BUILD_TAG= 之间，提前清标志就会丢 TAG（报告误报「无 INIT」）。
            #   现改为：只有**命中 TAG** 才清；未命中就继续等后续 CONT。
            #   容忍 2 条干扰续行，第 3 条仍未命中即放弃（`>= 3`），防 TAG 永久悬置到后面的无关行。
            if pending_init:
                m2 = re.search(r"BUILD_TAG\s*=\s*([0-9A-Za-z._\-]+)", rest)
                if m2:
                    init_tag = m2.group(1)
                    pending_init = False
                else:
                    pending_skipped += 1
                    if pending_skipped >= 3:
                        pending_init = False
                        pending_skipped = 0
            continue
        counts[kind] = counts.get(kind, 0) + 1
        if kind == "INIT":
            m = re.search(r"BUILD_TAG=([0-9A-Za-z._\-]+)", rest)
            if m:
                init_tag = m.group(1)
            else:
                # ★ CC 复核 §4.1：INIT 可能打印成多行（首行 `... INIT`、次行 `  BUILD_TAG=xxx`）。
                #   旧实现只在单行里找 `INIT BUILD_TAG=`，多行时 tag 恒空 ⇒ 报告误报「无 INIT」。
                #   TAG 落在下一条 CONT 事件里（由 `_scan_log` 产出）。
                pending_init = True
                pending_skipped = 0     # 新一轮等待重新计数，别继承上一个 INIT 的余数
            continue
        if kind == "ORDER":
            m = ORDER_RE.search(rest)
            if m:
                act, code = m.group(1), m.group(2)
                orders.append((act, code, int(m.group(3)), float(m.group(4))))
                side_by_code[code] = act
        elif kind == "FILL":
            m = FILL_RE.search(rest)
            if m:
                # ★ 2026-11-04 A2：止损成交（remark 带 `<token>ST`）**不并入换仓 fills**。
                #   它不是当日计划腿，并进去会撑高「成交 N 腿」、并可能把同 code 的
                #   SELL 计划腿误判 ✔。单独计数，报告里以「止损成交」呈现。
                if STOP_MARK_RE.search(rest):
                    stop_fills += 1
                    continue
                code = m.group(1)
                # 方向优先级（2026-10-31 CC 复核 N1）：
                #   ① 新产物在 FILL 行自带 side（最可靠，单笔成交的真实方向）
                #   ② 旧产物没带 ⇒ 退回「同 code 最近一条 ORDER 的方向」
                #   ③ 都没有 ⇒ "?"（让比对判 ✘ 并留痕，不猜）
                side = (m.group(2) or "").upper() or side_by_code.get(code, "?")
                fills.append((code, int(m.group(3)), float(m.group(4)), side))
        elif kind == "FILL?":
            # 旧版（090931）止损成交因 last_sid 未绑定被判「非本策略，不回写」：
            # 仍算 foreign_fills（保持既有口径），另单列提示「需 stop_backfill 回填」。
            if STOP_MARK_RE.search(rest):
                stop_fills_foreign += 1
            foreign_fills += 1
    counts["_STOP_FILL"] = stop_fills
    counts["_STOP_FILL_FOREIGN"] = stop_fills_foreign
    return init_tag, orders, fills, counts, foreign_fills


def _summarize_g2i(evts):
    """`[P16G2I]` 方言的事件归约（2026-12-05 W38）。返回签名与 `_summarize_events` 一致。

    与旧执行壳的三处结构性差异（都有 20261204 实测原文佐证）：
      1. **INIT 与 BUILD 是两条独立事件**：`[P16G2I][INIT] date=... passive=...` 不带 TAG，
         `[P16G2I][BUILD] BUILD_TAG=20261204-211053 account=...` 才有 TAG。
         所以 `init_tag` 从 BUILD 取，另用 `counts["_INIT_SEEN"]` 记「INIT 出现过」——
         否则 BUILD 缺失时会把「已启动」误报成「无 INIT」。
      2. **计划腿数在 `SIG-PLAN` 的续行上**：实测 L162 是 `... orders=`、L164 才是 `0`。
         故先把 rest 存进 `sig_buf`，再用后续 CONT 拼上去重试匹配。
         结果塞进 `counts["_SIG_ORDERS"]`（-1 = 当日没打 SIG-PLAN）。
      3. **FILL 有废单**：`status=ABANDONED` + `vol=0`（20261204 L81 的 RSK0001 就是），
         绝不能当成交；非 FILLED 的中间态也只计数不进 fills。
         `[P16G2I][FILLED]`（deal 确认）映射成 `ORDER-CONFIRM`，让「确认 N」有意义。
    """
    orders, fills, counts = [], [], {}
    init_tag = ""
    sig_orders = None
    sig_buf = ""
    side_by_code = {}
    for kind, rest, ts in evts:
        if kind == "CONT":
            if sig_orders is None and sig_buf:
                sig_buf += " " + rest
                m = G2I_SIGPLAN_ORDERS_RE.search(sig_buf)
                if m:
                    sig_orders = int(m.group(1))
            continue
        counts[kind] = counts.get(kind, 0) + 1
        if kind == "INIT":
            counts["_INIT_SEEN"] = counts.get("_INIT_SEEN", 0) + 1
        elif kind == "BUILD":
            m = G2I_BUILD_TAG_RE.search(rest)
            if m:
                init_tag = m.group(1)
        elif kind == "SIG-PLAN":
            sig_buf = rest
            m = G2I_SIGPLAN_ORDERS_RE.search(sig_buf)
            if m:
                sig_orders = int(m.group(1))
        elif kind == "ORDER":
            m = G2I_ORDER_RE.search(rest)
            if m:
                act, code = m.group(1), m.group(2)
                orders.append((act, code, int(m.group(3)), float(m.group(4))))
                side_by_code[code] = act
        elif kind == "FILL":
            sm = G2I_STATUS_RE.search(rest)
            status = (sm.group(1) if sm else "").upper()
            m = G2I_FILL_RE.search(rest)
            if not m:
                continue
            code, side = m.group(1), m.group(2).upper()
            vol, px = int(m.group(3)), float(m.group(4))
            if status == "ABANDONED" or vol <= 0:
                counts["_ABANDONED"] = counts.get("_ABANDONED", 0) + 1
                continue
            if status and status != "FILLED":
                counts["_FILL_NONFINAL"] = counts.get("_FILL_NONFINAL", 0) + 1
                continue
            fills.append((code, vol, px, side or side_by_code.get(code, "?")))
        elif kind == "FILLED":
            counts["ORDER-CONFIRM"] = counts.get("ORDER-CONFIRM", 0) + 1
    counts["_SIG_ORDERS"] = -1 if sig_orders is None else sig_orders
    counts["_STOP_FILL"] = 0
    counts["_STOP_FILL_FOREIGN"] = 0
    return init_tag, orders, fills, counts, 0


def _fmt_plan(plan, sig_orders=None):
    """计划腿数。`sig_orders` 非 None 即自闭环壳（不落计划文件，腿数在 SIG-PLAN 里）。

    ★ 2026-12-05（W38）：自闭环壳必须**三态**，不能用「计划文件缺失」兜底——
      它按设计就不写计划文件（`_atomic_write_json` 在沙箱 m_nPythonOpFile=1 下是空壳），
      当日没打 SIG-PLAN（被动模式 / 信号前就退出）时若渲染成「计划文件缺失」，
      读报告的人会去查一个永远不存在的文件。
        · `sig_orders >= 0` → 「N 腿（自闭环信号）」
        · `sig_orders == -1` → 「无 SIG-PLAN（信号未产出）」
        · `sig_orders is None` → 旧执行壳，走计划文件
    """
    if sig_orders is not None:
        if sig_orders >= 0:
            return "%d 腿（自闭环信号）" % sig_orders
        return "无 SIG-PLAN（信号未产出）"
    if not plan:
        return "计划文件缺失"
    legs = plan.get("orders") or []
    return "%d 腿" % len(legs)


def _fmt_stop(counts):
    """止损腿摘要（2026-11-04 A2）。无止损事件时返回空串，报告不额外占行。

    `counts` 里 `STOP`=HIT 触线、`STOP-ORDER`=委托、`STOP-EXC`=异常、
    `STOP-RETRY-NEXT-TICK`=下单失败下轮重试；下划线键由 `_summarize_events` 分流产生。
    """
    hit = counts.get("STOP", 0)
    placed = counts.get("STOP-ORDER", 0)
    filled = counts.get("_STOP_FILL", 0)
    foreign = counts.get("_STOP_FILL_FOREIGN", 0)
    exc = counts.get("STOP-EXC", 0)
    retry = counts.get("STOP-RETRY-NEXT-TICK", 0)
    if not (hit or placed or filled or foreign or exc or retry):
        return ""
    parts = ["止损 触线%d/委托%d/成交%d" % (hit, placed, filled)]
    # 只有「本模型自己发出过止损委托/触线」时，`FILL? ...ST 不回写` 才是账本漏记需回填。
    # 反例（2026-11-04 实测）：V13 执行壳也会扫到 G2 的止损成交（同账号 67014907 当日
    # 全部 deal），因 remark 带别人的 tokenST 判成「非本策略」——那是**他人成交留痕**，
    # 不是 V13 漏记，不能提示回填（会误导去补 V13 账本）。该情形已计入 foreign_fills。
    if foreign and (placed or hit):
        parts.append("未回写%d（旧版归属缺陷，需回填）" % foreign)
    if exc or retry:
        parts.append("异常%d/重试%d" % (exc, retry))
    return " ｜ " + " ｜ ".join(parts)


def _fmt_orders(counts, n_submit):
    """委托口径：提交/确认/丢失（2026-11-06，柜台 200003 超时事故）。

    `passorder` 返回 0 只代表函数调用成功，**不代表柜台受理**。执行壳新打三类事件：
      ORDER-CONFIRM = 委托已进账户委托列表；ORDER-UNSEEN = 12 秒未见；ORDER-LOST = 150 秒确认丢失。
    旧报告把 `ORDER` 行直接写成「下单 N 腿」，会把"函数调用"误读成"已下单"。
    """
    conf = counts.get("ORDER-CONFIRM", 0)
    lost = counts.get("ORDER-LOST", 0)
    unseen = counts.get("ORDER-UNSEEN", 0)
    txt = "委托提交 %d 笔 ｜ 确认 %d" % (n_submit, conf)
    # ★ 2026-12-05（W38）：自闭环壳的废单。`[P16G2I][ABANDON]` 是柜台拒单后重试放弃
    #   （20261204 RSK0001 `status=57废单 retry=3 filled=0`）。旧执行壳没有这个事件，
    #   所以只在 counts 里出现时才渲染，p16sig 方言的输出一个字节都不变。
    _bad = counts.get("ABANDON", 0)
    if _bad:
        txt += " ｜ 废单 %d" % _bad
    if lost:
        txt += " ｜ 丢失 %d" % lost
    elif unseen and not conf:
        txt += " ｜ 未见回报 %d" % unseen
    return txt


def _order_problems(name, counts, dry):
    """委托未受理/丢失/始终未见回报 => 进【需关注】P0（2026-11-06）。"""
    out = []
    # ★ 2026-12-05（W38）：废单**不受 dry 抑制**。dry 的语义原本是「不比对计划 vs 成交」，
    #   而废单是「单子发出去被柜台拒了、敞口没关」，沙箱壳也是真发单，压掉就是漏报。
    _bad = counts.get("ABANDON", 0)
    if _bad:
        out.append("%s 委托被柜台拒单后放弃 %d 笔（废单，敞口未关闭，需人工核对客户端委托与持仓）"
                   % (name, _bad))
    if dry:
        return out
    lost = counts.get("ORDER-LOST", 0)
    if lost:
        out.append("%s 委托未受理/超时消失 %d 笔（柜台未确认、无成交，风险敞口未关闭，"
                   "需人工核对客户端委托与持仓）" % (name, lost))
    unseen = counts.get("ORDER-UNSEEN", 0)
    if unseen and not counts.get("ORDER-CONFIRM", 0):
        out.append("%s 委托提交后始终未见回报 %d 笔（疑似「模拟」运行模式或柜台未接收，"
                   "需人工核对）" % (name, unseen))
    return out


_CLIENT_TIMEOUT_CACHE = {}


def _client_order_timeouts(client_dir, date):
    """从客户端主日志数「委托回报超时（ErrorID 200003）」笔数（2026-11-06）。

    **为什么报告要独立读**：执行壳的 ORDER-LOST 是新壳才有的日志；旧壳（如 121808）
    在 200003 事故当天只打了 `ORDER ret=0`，报告若只看 FormulaOutput 就看不见。
    客户端主日志的 `[on_order error] ... ErrorID: 200003` 是柜台侧的直接证据，
    与执行壳版本无关，故两处都查（口径互补）。
    """
    key = (os.path.normcase(os.path.abspath(client_dir)), str(date))
    if key in _CLIENT_TIMEOUT_CACHE:
        return _CLIENT_TIMEOUT_CACHE[key]
    n = 0
    p = os.path.join(client_dir, "userdata", "log", "XtClient_%s.log" % date)
    try:
        if os.path.isfile(p):
            for ln in open(p, "rb").read().decode("utf-8", "replace").splitlines():
                if "on_order error" in ln and "200003" in ln:
                    n += 1
    except Exception:
        n = 0
    _CLIENT_TIMEOUT_CACHE[key] = n
    return n


def _hhmm():
    return time.strftime("%H%M")


def main():
    # 停机开关（AGENTS 硬规则：编辑被计划任务调用的脚本前先落开关）。
    # 本任务 Quant_P16_DE_Report_Midday 2026-12-03 起改由 p16_report_timeout.ps1 包装，
    # 护栏仍落在脚本自身：data/schedules/p16_midday_report_off 存在即整轮跳过
    # （退 0，不推卡、不写档）。
    off_switch = os.path.join(SCHED, "p16_midday_report_off")
    if os.path.exists(off_switch):
        print("[MIDDAY] 停机开关存在（%s）——本轮跳过" % off_switch)
        return 0
    no_push = "--no-push" in sys.argv
    in_hub_window = "0915" <= _hhmm() <= "1510"
    try:
        _cal = ITD.load_calendar()
        r = ITD.is_trade_day(datetime.now().date(), _cal)
        is_td = bool(r.get("is_trade_day")) if isinstance(r, dict) else bool(r)
    except Exception:
        is_td = True
    if not is_td:
        print("[MIDDAY] 非交易日，跳过")
        return 0

    lines = ["P16 午间链路复盘 %s %s" % (D, time.strftime("%H:%M")), ""]
    health = None
    if in_hub_window:
        if _port_open(HUB_PORT):
            health = _hub_health(HUB_PORT)
            if health is None:
                lines.append("【hub】%d 在听但 /health 无响应" % HUB_PORT)
            else:
                lines.append("【hub】%d " % HUB_PORT + " / ".join(
                    "%s%s" % (k, "✔" if health[k][0] else "✘")
                    for k in sorted(health.keys())))
        else:
            lines.append("【hub】%d ✘ 未监听" % HUB_PORT)
    else:
        lines.append("【hub】窗口外（09:15–15:10 之外不判）")
    lines.append("")

    problems = []
    _to_seen = set()   # 同客户端两壳共用日志，超时按客户端去重
    for name, plan_path, log_dir, route_key, model, dry in SHELLS:
        _dialect = SHELL_DIALECT.get(model, "p16sig")
        plan = _load_plan(plan_path)
        evts = _scan_log(log_dir, model, _dialect)
        tag, orders, fills, counts, foreign = _summarize_events(evts, _dialect)
        # 自闭环壳没有计划文件，腿数来自 `[P16G2I][SIG-PLAN] ... orders=N`（N 在续行上）
        _sig_orders = counts.get("_SIG_ORDERS")
        # 自闭环壳的 INIT 与 BUILD 是两条独立事件，任一出现即算「已启动」
        _init_ok = bool(tag) or bool(counts.get("_INIT_SEEN"))
        lines.append("【%s】%s计划 %s ｜ %s%s ｜ 成交 %d 腿%s%s" % (
            name,
            ("INIT %s " % tag) if tag else ("INIT " if _init_ok else "**无 INIT** "),
            _fmt_plan(plan, _sig_orders),
            "DRY " if dry else "",
            _fmt_orders(counts, len(orders)), len(fills),
            (" ｜ 他人成交留痕 %d 条" % foreign) if foreign else "",
            _fmt_stop(counts)))
        for _p in _order_problems(name, counts, dry):
            problems.append(_p)
        _n_to = _client_order_timeouts(log_dir, D)
        if _n_to:
            lines.append("  ⚠ 柜台委托回报超时 %d 笔（ErrorID 200003，委托可能未受理）" % _n_to)
            _dirkey = os.path.normcase(os.path.abspath(log_dir))
            if not dry and _dirkey not in _to_seen:
                _to_seen.add(_dirkey)
                problems.append("%s 柜台委托回报超时 %d 笔（ErrorID 200003，委托可能未受理、"
                                "风险敞口未关闭，需核对客户端委托与持仓）" % (name, _n_to))
        # 计划 vs 成交（★ 必须带方向：SELL 计划的成交不能拿 BUY 成交来抵）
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
                    # 反向成交存在时要说清，避免「成交了但方向反了」被当成单纯未完成
                    rev = filled.get(("SELL" if act == "BUY" else "BUY", code), 0)
                    extra = ("（另有反向成交 %d 股，方向不匹配不计入）" % rev) if rev else ""
                    problems.append("%s %s %s 未完成（计划 %d / 成交 %d）%s"
                                    % (name, act, code, pv, fv, extra))
        elif plan is None and not dry:
            problems.append("%s 计划文件缺失：%s" % (name, os.path.basename(plan_path)))
        elif not dry:
            # 文件在、但 orders 为空 = 当日算出 0 腿（与「文件没生成」是两件事，别混报）
            problems.append("%s 计划为 0 腿（文件存在但 orders 为空）" % name)
        if not _init_ok:
            # 0 命中时先看部署件装的是不是 P16 策略（2026-12-05 W38）：
            # 槽位换件后笼统报「无 INIT」会让人以为策略挂了，实际是壳根本不是 P16。
            _hint = _artifact_hint(log_dir, model, SHELL_PREFIX.get(model, "[P16SIG][EXEC]"))
            if _hint:
                problems.append("%s %s" % (name, _hint))
            else:
                problems.append("%s 无 INIT（策略未启动/未加载）" % name)
        if in_hub_window:
            if health is None:
                problems.append("%s hub %d 未监听/不可达" % (name, HUB_PORT))
            elif route_key not in health:
                problems.append("%s hub 缺路由 %s" % (name, route_key))
            elif not health[route_key][0]:
                problems.append("%s hub 路由 %s 无信号（%s）" % (
                    name, route_key, health[route_key][1] or "原因未给"))
        lines.append("")

    lines.append("【持仓】外部无可用持仓源（xtquant 在 2.1.33 不可用）；仓位请以 QMT 客户端为准，本报告不推测。")
    lines.append("【口径】计划来自 09:36（V13）/09:40（G2）纯脚本任务；成交来自客户端 FormulaOutput 的 "
                 "[P16SIG][EXEC] 行（G2 主号 / V13 主号）与 [P16G2I] 行（G2 沙箱自闭环壳，"
                 "腿数取其 SIG-PLAN，无计划文件）。")
    if problems:
        lines.append("")
        lines.append("【需关注】")
        for p in problems:
            lines.append("- " + p)

    body = "\n".join(lines)
    if not os.path.isdir(SCHED):
        os.makedirs(SCHED)
    out = os.path.join(SCHED, "p16_midday_%s.md" % D)
    io.open(out, "w", encoding="utf-8").write(body + "\n")
    print(body)
    print("\n[MIDDAY] 正文已落盘 %s" % out)
    # 计划任务无控制台：落一行摘要便于事后核对
    try:
        with io.open(os.path.join(SCHED, "p16_midday.log"), "a", encoding="utf-8") as f:
            f.write(u"[%s] problems=%d | %s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), len(problems), body.splitlines()[0]))
    except Exception:
        pass

    if no_push:
        print("[MIDDAY] --no-push：跳过推送")
        return 0
    try:
        env = dict(os.environ)
        env["LARK_SRC_TAG"] = "[QD]"
        rc = subprocess.call([sys.executable, os.path.join(HERE, "push_alert_card.py"),
                              "--title", "P16 午间链路复盘", "--body-file", out,
                              "--level", "warn" if problems else "info"],
                             cwd=HERE, env=env, timeout=90)
        if rc != 0:
            print("[MIDDAY] 推送返回 %d" % rc)
            return 2
    except Exception as e:
        print("[MIDDAY] 推送异常 %s" % (str(e)[:120],))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
