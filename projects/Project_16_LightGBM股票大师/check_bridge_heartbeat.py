# coding: utf-8
"""P16 链路健康巡检（原「桥心跳超时告警」，2026-10-29 重写；2026-10-30 改单端口多路由）。

**为什么重写**：旧版盯 `D:/QMT_POOL/*/state/heart_*.json`——文件桥 2026-10-15 起作废、
心跳文件再没人写（ENS/V13 的停在 10-16），于是每次巡检必报「心跳超时 112 万秒」这种
**结构性假警**（2026-10-29 15:00 实测）。现在的下单链路是「外部计划 → 回环 hub → 内置执行壳
passorder」，心跳该看的东西全变了。

**为什么改端口（2026-10-30 实测）**：QMT 客户端 `python_anti_plugin_monitor` 只放行白名单里的
回环端口，本机可用端口只有 **58610**；连 5871x 会被判 `illegal ip` 并 `try stop` 策略。
所以 hub 收成**单实例 58610 + 路径路由**（`/signal/g2`、`/signal/g2sbx`、`/signal/v13`）。
旧版这里硬编码 58710/58711/58712，在 hub 改端口后**每天固定推三条假警**
（2026-10-30 14:00 实测：三个端口全报未监听，而 `/health` 三路由其实全 ok）。

**现在检查什么（交易日 09:30–15:10 窗口内）**：
  1. 回环 hub 58610 是否在听，且 `/health` 里 g2 / g2sbx / v13 三条路由各自 ok；
  2. 各执行壳今天是否有 `[P16SIG][EXEC] INIT BUILD_TAG=`（**按模型名过滤**——日志是各策略
     混写的，不过滤则任一策略起来就全判「已加载」）；
  3. 09:45 之后是否已生成当天计划文件（hub 的输入）；
  4. 执行窗口内是否出现过 `[P16SIG][EXEC] PLAN`（= 真拿到了信号，不是空转）。
  5. 自闭环策略的 `[P16xxx][HEART]`（2026-12-03 新增，T-20261017-001）：`passive=True`、
     HEART 停更 >5 分钟、`risk_sold` 近 35 分钟正增量，任一出现即告警。EXEC 壳（外部腿）
     不打 HEART，按「无 HEART 源」SKIP，不误报。
  6. 自闭环壳 `[P16G2I][REPORT] fills=N -> {"ok": false}`（2026-12-06 新增，W48-A）：
     `/report/g2sbx` 是沙箱账本的**唯一持久化通道**，回写失败意味着 hold_dates 没落盘，
     下次重启会退回构建期快照。当日出现 ok:false（或未恢复的 REPORT-FAIL）即告警。

**ENS 不再监控**：它的 xtquant 外部腿在 2.1.33 上已不可用（`XtMiniQmt.exe` 不再自带），
本条只留一行 SKIP 说明，不当故障报。

退出码：0 正常 / 2 发现异常（已告警）。
"""
from __future__ import print_function

import argparse
import json
import os
import re
import socket
import sys
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import is_trade_day as ITD  # noqa: E402

MAX_PLAN_WAIT_SEC = 900      # 09:45 之后 15 分钟内计划应就绪
PROJ = HERE
HUB_PORT = 58610             # 白名单内唯一可用的回环端口（改前先 grep 客户端日志 whitelist）

# 归属标记：reqid 行里的 `...\python\<模型>.py_NNN`。取模型名做等值比较，不用子串。
MODEL_RE = re.compile(r"\\python\\([A-Za-z0-9_]+)\.py_\d+")

# 逻辑名 -> (客户端目录, 模型名, hub 路由 key, 计划目录, 计划文件名模板)
#
# ★ 2026-12-05（W44，T-20261205-006）移除 "G2-sbx" 槽位。
#   原槽位登记的是 (D:\QMT交易端模拟, STRATEGY_P16_G2_EXEC_SBX, g2sbx, ...\sbx, ...)，
#   即「沙箱外部腿执行壳」。该壳已于 2026-11-25 被自闭环信号版顶替，且
#   D:\QMT交易端模拟\python\STRATEGY_P16_G2_EXEC_SBX.py 自 2026-12-01 起装的是
#   P19 可转债探针（BUILD_TAG=20261201-094043，全文 [P19CB] 标签）。
#   check_shell() 的判据是 [P16SIG][EXEC] 方言 + 计划文件闸，喂给它自闭环壳只会
#   产出「永远无 INIT + 永远计划未生成」的结构性假警，故整条移出而非改模型名。
#   沙箱壳的存活改由下方 SELF_CONTAINED["G2I-sbx"] 的 HEART 巡检覆盖（它能证明
#   客户端活着、内置风控在跑）；hub 的 g2sbx 路由仍由 /report/g2sbx 成交回报使用，
#   路由是否注册由 main() 打印的 [HUB] 路由=... 一行体现。
SHELLS = {
    "G2-main": (r"D:\国金QMT交易端模拟", "STRATEGY_P16_G2_EXEC", "g2",
                os.path.join(PROJ, "data", "rebalance_g2"), "rebalance_g2_%s.plan.json"),
    "V13-main": (r"D:\国金QMT交易端模拟", "STRATEGY_P16_V13_EXEC", "v13",
                 os.path.join(PROJ, "data", "rebalance_v13"), "rebalance_v13_%s.plan.json"),
}

# ---- 自闭环 HEART / 内置风控巡检（2026-12-03，T-20261017-001）----------------
# 背景：6 个盘中盯盘任务删除后，外部止损预警通道归零。自闭环产物每 60 秒打一条
#   [P16G2I][HEART] ... risk_sold=N risk_count=N ... passive=False
# 是当前唯一能反映「内置风控是否还活着」的数据源；EXEC 壳（外部腿）没有这条输出。
#
# 逻辑名 -> (客户端目录, 模型名, HEART 标签, hub 路由 key)
#
# ★ 2026-12-05（W44）：SHELLS 移除 "G2-sbx" 后，hub 的 g2sbx 路由不再由 check_shell
#   做存活判定。该路由现在的唯一用途是承接自闭环壳的 POST /report/g2sbx（沙箱账本
#   落盘 + 回补建仓日），不参与信号分发；它是否注册由 main() 打印的
#   [HUB] <port> 路由={...} 一行体现（缺 g2sbx 会在该行直接看出来）。
#   /report 失败本身由壳自己打 [P16G2I][REPORT] fills=N -> {"ok": false, ...} 并下轮
#   重试。★ 2026-12-06（W48-A）：该失败已由下方 check_report_fills() 判，见 SELF_CONTAINED
#   之后的新增巡检段——账本没落盘属真风险，不再只留日志。
SELF_CONTAINED = {
    "G2I-sbx": (r"D:\QMT交易端模拟", "STRATEGY_P16_G2_SELFCONTAINED", "P16G2I", "g2sbx"),
}

HEART_STALE_MIN = 5          # HEART 每 60s 一条；>5 分钟视为停更
HEART_GRACE_HHMM = "0940"    # 09:40 前允许客户端刚启动、HEART 尚未出现
RISK_WINDOW_MIN = 35         # 巡检 30 分钟一轮 + 抖动余量；窗口内 risk_sold 正增量即告警
HEART_STATE_FILE = os.path.join(PROJ, "data", "schedules", "heartbeat_state.json")

HEART_RE = re.compile(
    r"\[(?P<tag>P16[A-Z0-9]+)\]\[HEART\] (?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})"
    r".*?risk_sold=(?P<risk_sold>\d+).*?passive=(?P<passive>True|False)"
)

# /report 回执行：`[P16G2I][REPORT] fills=1 -> {"ok": true, "appended": 1, ...}`
# 注意 hub 的失败回执也是 HTTP 200 + body ok:false（503 才会抛异常走 REPORT-FAIL），
# 所以只判 HTTP 状态码不够，必须读 body。
REPORT_RE = re.compile(
    r"\[(?P<tag>P16[A-Z0-9]+)\]\[REPORT\] fills=(?P<fills>\d+) -> (?P<body>.*)$")
REPORT_OK_RE = re.compile(r'"ok"\s*:\s*(true|false)', re.I)

# 干跑钩子：--now / --date 只改本进程的取值，不改变默认调度行为。
_NOW_OVERRIDE = None
_DATE_OVERRIDE = None


def _now():
    return _NOW_OVERRIDE or datetime.now()


def _today():
    if _DATE_OVERRIDE:
        return _DATE_OVERRIDE
    return _now().strftime("%Y%m%d")


def _hhmm():
    return _now().strftime("%H%M")


def _port_open(port, timeout=1.0):
    s = socket.socket()
    s.settimeout(timeout)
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
    """GET /health → {"ok":bool, "routes":{key:(ok,reason,plan)}}。

    只用标准库；任何异常返回 None（调用方据此报「hub 未听/不可达」）。
    """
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
    routes = {}
    for r in data.get("routes") or []:
        routes[str(r.get("key"))] = (bool(r.get("ok")), str(r.get("reason") or ""),
                                     str(r.get("plan") or ""))
    return {"ok": bool(data.get("ok")), "routes": routes}


def _read_log(client_dir, date):
    p = os.path.join(client_dir, "userdata", "log", "XtClient_FormulaOutput_%s.log" % date)
    if not os.path.exists(p):
        return "", p
    try:
        return open(p, "rb").read().decode("utf-8", "replace"), p
    except Exception:
        return "", p


# ★ 2026-11-06（柜台 200003 超时事故）：客户端主日志里的委托回报超时是**独立于策略日志**
#   的致命信号——当天 5 笔委托（G2 止损 + V13 清仓）全在下单后 120 秒收到
#   `[on_order error] ... ErrorID: 200003` 并 `doExceptionStop`，委托从未进客户端委托列表、
#   全天零成交；而执行壳只打 ORDER ret=0，巡检与报告此前都看不见。
#   按 (目录, 日期) 缓存，避免同一客户端两个模型重复读几 MB 日志。
_ORDER_TIMEOUT_CACHE = {}


def _order_timeouts(client_dir, date):
    """当日「委托回报超时（200003）」笔数。只读客户端主日志，失败返回 0 不误报。"""
    key = (os.path.normcase(os.path.abspath(client_dir)), str(date))
    if key in _ORDER_TIMEOUT_CACHE:
        return _ORDER_TIMEOUT_CACHE[key]
    n = 0
    p = os.path.join(client_dir, "userdata", "log", "XtClient_%s.log" % date)
    try:
        if os.path.isfile(p):
            for ln in open(p, "rb").read().decode("utf-8", "replace").splitlines():
                if "on_order error" in ln and "200003" in ln:
                    n += 1
    except Exception:
        n = 0
    _ORDER_TIMEOUT_CACHE[key] = n
    return n


def _model_lines(txt, model):
    """按「归属态」取属于本模型的日志行（含续行）。

    日志是**各策略混写**在同一个 FormulaOutput 文件里，格式为「一条 print 的首行带
    `reqid = 0<路径>\\python\\<模型>.py_NNN, output = ` 前缀，多行 print 的后续行裸写」。

    ★ 2026-10-30 修（审计 §2.5）：旧实现用 `模型名.py in line` 子串过滤，有两个毛病：
      ① 只能命中每次打印的首行 —— 续行（裸写）全丢；
      ② `_G2_EXEC` 会吃掉 `_G2_EXEC_SBX`（子串匹配没有边界）。
    现改为：用正则取模型名做**等值比较**，并让续行继承上一条归属。
    今天 INIT 恰好都带前缀所以旧实现"看起来对"，但那是运气——INIT 一旦打印成多行就会误判 NOT_RUNNING。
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


def _has_init(lines):
    """是否出现过 INIT。

    ★ 2026-10-31 CC 复核 §7.1：早期版本写了三个分支（本行有 TAG / 下一行有 TAG / 都没有）
    但**三条路径全返回 True**，等价于 `any("[P16SIG][EXEC] INIT" in ln)`。前两条是装饰性的，
    会让读者以为多行 INIT 真的做了判断。压成一行并说明取舍：
      · 这里只判「INIT 是否出现过」——多行 INIT（首行 `INIT`、次行 `BUILD_TAG=`）两种形态
        都会命中 `INIT`，因此不需要分支；
      · TAG 的**具体取值**核对交给 `check_running_tag.py`（那边按归属态解析、支持多行）。
    """
    return any("[P16SIG][EXEC] INIT" in ln for ln in lines)


def check_shell(name, client_dir, model, route_key, plan_dir, plan_tpl, health):
    """返回 (level, 说明)；level: OK / ALERT / WARN。"""
    date = _today()
    txt, logp = _read_log(client_dir, date)
    lines = _model_lines(txt, model)
    inited = _has_init(lines)
    planned = any("[P16SIG][EXEC] PLAN" in ln for ln in lines)

    problems = []
    if health is None:
        problems.append("hub %d 未监听或 /health 不可达" % HUB_PORT)
    elif route_key not in health["routes"]:
        problems.append("hub /health 缺路由 %s" % route_key)
    else:
        ok, reason, _plan = health["routes"][route_key]
        if not ok:
            # ★ 2026-11-02 修（每天 09:30 必现的假警）：计划由 09:40（G2）/09:42（V13）生成，
            #   而本巡检从 09:30 起每 30 分钟跑一次 ⇒ 09:30 那一轮必然 `plan_file_missing`，
            #   每天固定推一条「hub 路由无信号」假警。**09:45 之前不判**（与下方计划文件闸同口径）。
            if _hhmm() >= "0945":
                problems.append("hub 路由 %s 无信号（%s）" % (route_key, reason or "原因未给"))
    if not inited:
        problems.append("策略 %s 今天没有 INIT（未启动/未加载）" % model)

    # 计划文件：09:45 之后必须有（G2 09:40 / V13 09:36 出计划）
    plan_path = os.path.join(plan_dir, plan_tpl % date)
    if _hhmm() >= "0945" and not os.path.exists(plan_path):
        try:
            late = int(_hhmm()[:2]) * 3600 + int(_hhmm()[2:]) * 60 - (9 * 3600 + 45 * 60)
        except Exception:
            late = 0
        if late > MAX_PLAN_WAIT_SEC:
            problems.append("计划未生成 %s（09:40/09:36 任务失败？）" % os.path.basename(plan_path))

    # 窗口内应见过 PLAN 行（09:50 起；只在窗口内提示，不当硬故障）
    # ★ 2026-11-02：**计划为空是合法状态**（降级闸冻结只卖不买 / 红线空仓 / 镜像缩到 0 股），
    #   此时执行壳打的是 `SKIP 订单为空`，不会产生 PLAN 行。旧实现一律判 ALERT，
    #   于是 V13 冻结期每天 10:00 固定推一条「窗口内未见 PLAN 行」假警（11-02 实测）。
    empty_plan = any("订单为空" in ln for ln in lines)
    if "0950" <= _hhmm() <= "1000" and inited and not planned and not empty_plan:
        problems.append("执行窗口内未见 PLAN 行（hub 无信号或校验被拒）")

    # ★ 2026-11-04（T-20261104-004 A2）：121808 起执行壳带 -7% 止损腿。
    #   `STOP-EXC` = 止损腿抛异常（该轮完全没评估止损）⇒ 属真实风控缺口，必须告警；
    #   `STOP-RETRY-NEXT-TICK` 是 passorder 失败后的设计内下轮重试，不当故障。
    #   止损本身成交/触线不在这里报（由午间/盘后报告的「止损」段呈现）。
    n_stop_exc = sum(1 for ln in lines if "[P16SIG][EXEC] STOP-EXC" in ln)
    if n_stop_exc:
        problems.append("止损腿异常 %d 次（STOP-EXC，该轮未评估止损，查执行壳日志）" % n_stop_exc)

    # ★ 2026-11-06：柜台委托回报超时（200003）。执行壳的 ORDER ret=0 只代表函数调用成功，
    #   200003 = 柜台应用层不应答，委托可能压根没受理；这是比"未成交"更严重的状态，
    #   必须在盘中被巡检抓到（当天直到 12:00 报告才间接暴露）。
    n_order_timeout = _order_timeouts(client_dir, date)
    if n_order_timeout:
        problems.append("委托回报超时 %d 笔（柜台 ErrorID 200003，委托可能未受理、风险敞口未关闭，"
                        "请核对客户端委托与持仓）" % n_order_timeout)

    if problems:
        return "ALERT", " | ".join(problems)
    if inited and planned:
        return "OK", "已加载并拿到信号"
    if inited:
        return "OK", "已加载（窗口外/尚未到窗口）"
    return "WARN", "未加载"


def _parse_ts(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def _load_heart_state(path):
    """跨轮状态：每个自闭环模型上一轮的 risk_sold 与时间，用于算增量。

    坏文件按空状态处理（宁可少一次增量告警，也不能让巡检自身崩掉）；
    状态文件只由本脚本写，不碰任何交易数据。
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("models"), dict):
            return data
    except Exception:
        pass
    return {"version": 1, "models": {}}


def _save_heart_state(path, data):
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except Exception as e:
        print("  [WARN] HEART 状态写入失败(%s)" % (str(e)[:80],))


def check_heartbeat(name, client_dir, model, tag, now, state, persist=True):
    """自闭环 HEART 巡检。返回 (level, msg)；level: OK / ALERT / SKIP。

    判据（2026-12-03 设计，阈值都可在文件头常量调整）：
      · passive=True                      → ALERT（内置风控被动，不评估不下单）；
      · 当日 HEART 龄期 > HEART_STALE_MIN → ALERT（风控心跳停更）；
      · risk_sold 在 RISK_WINDOW_MIN 内正增量 → ALERT（内置风控触发卖出）。

    为什么「没有该模型日志」只 SKIP 不 ALERT：EXEC 壳本来就不打 HEART，沙箱客户端
    也可能按需停机；若把「无 HEART 源」当故障，会每 30 分钟推一条结构性假警。
    真正要抓的是「有日志、却不再打 HEART」——这一定意味着策略或内置风控出了事。
    """
    date = now.strftime("%Y%m%d")
    txt, logp = _read_log(client_dir, date)
    lines = _model_lines(txt, model)
    if not lines:
        return "SKIP", "今日无该模型日志（未加载或无 HEART 源）: %s" % os.path.basename(logp)
    hearts = []
    for ln in lines:
        m = HEART_RE.search(ln)
        if not m or m.group("tag") != tag:
            continue
        ts = _parse_ts(m.group("ts"))
        # 只认「截至 now 已发生」的 HEART：干跑回放历史日期时，日志里可能有
        # 收盘后重启产生的更晚记录，不能拿它把盘中的停更掩盖掉。
        if ts is not None and ts <= now:
            hearts.append((ts, m))
    if not hearts:
        if now.strftime("%H%M") < HEART_GRACE_HHMM:
            return "SKIP", "HEART 尚未出现（%s 前为启动宽限）" % HEART_GRACE_HHMM
        return "ALERT", "策略有日志但今日无 [%s][HEART]（内置风控无心跳）" % tag

    hearts.sort(key=lambda x: x[0])
    last_ts, last = hearts[-1]
    passive = last.group("passive") == "True"
    risk_sold = int(last.group("risk_sold"))
    age_min = (now - last_ts).total_seconds() / 60.0

    problems = []
    if passive:
        problems.append("内置风控 passive=True（不评估不下单，查日志上方 WARN/ERR 定位原因）")
    if age_min > HEART_STALE_MIN:
        problems.append("HEART 停更 %.1f 分钟（最后 %s，阈值 %d 分钟，策略可能已卡死/退出）"
                        % (age_min, last.group("ts"), HEART_STALE_MIN))

    rec = (state.get("models") or {}).get(name) or {}
    if rec.get("date") == date:
        try:
            prev_risk = int(rec.get("risk_sold"))
            prev_ts = _parse_ts(rec.get("ts") or "")
        except Exception:
            prev_risk, prev_ts = None, None
        if prev_risk is not None and prev_ts is not None:
            gap_min = (now - prev_ts).total_seconds() / 60.0
            if 0 <= gap_min <= RISK_WINDOW_MIN and risk_sold > prev_risk:
                problems.append("risk_sold 近 %.0f 分钟 +%d（%d→%d，内置风控触发卖出）"
                                % (gap_min, risk_sold - prev_risk, prev_risk, risk_sold))

    if persist:
        state.setdefault("models", {})[name] = {
            "date": date,
            "risk_sold": risk_sold,
            "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
            "passive": passive,
        }
    if problems:
        return "ALERT", " | ".join(problems)
    return "OK", "HEART %s passive=False risk_sold=%d 龄期=%.1fmin" % (
        last.group("ts"), risk_sold, age_min)


def check_report_fills(name, client_dir, model, tag, route, now):
    """`/report/g2sbx` 账本回写结果巡检（2026-12-06，W48-A）。返回 (level, msg)。

    **为什么必须判**：自闭环壳的账本唯一持久化通道就是 POST /report/g2sbx——
    QMT 内置 `open()` 全封、客户端每日重启，`_g_hold_dates` 只有构建期快照一份。
    hub 回 `{"ok": false}`（如 ledger_aborted / account_mismatch）时壳只打一行日志
    并下轮重试，没有任何外部脚本读它 ⇒ 账本可能整日没落盘而巡检全绿。
    后果：次日重启后 hold_dates 退回快照值，已卖票被当持仓（永不再买）、
    新买票无持有期（不进风控）。

    判据：
      · 当日截至 now 的 `[TAG][REPORT] ... "ok": false` 次数 > 0 → ALERT；
      · 同日 `[TAG][REPORT-FAIL]`（HTTP 层异常，壳已入队重试）计入失败总数，
        文案里单列，便于区分「hub 拒收」与「hub 连不上」；
      · 有 ok:true 且无失败 → OK（贴成功笔数，证明通道确实在走）；
      · 当日无该模型日志 / 无任何 REPORT 行 → SKIP（未成交即不会回报，属正常）。

    只认「截至 now 已发生」的行，干跑回放历史日期时不会被收盘后的重试掩盖。
    """
    date = now.strftime("%Y%m%d")
    txt, logp = _read_log(client_dir, date)
    lines = _model_lines(txt, model)
    if not lines:
        return "SKIP", "今日无该模型日志（未加载）: %s" % os.path.basename(logp)

    n_ok = 0
    n_bad = 0
    n_transport = 0
    last_bad = ""
    for ln in lines:
        ts = _parse_ts(ln[:19])
        if ts is not None and ts > now:
            continue
        m = REPORT_RE.search(ln)
        if m and m.group("tag") == tag:
            om = REPORT_OK_RE.search(m.group("body"))
            if om and om.group(1).lower() == "false":
                n_bad += 1
                last_bad = ln[11:19]
            elif om:
                n_ok += 1
            continue
        if "[%s][REPORT-FAIL]" % tag in ln:
            n_transport += 1
            last_bad = ln[11:19]

    if not (n_ok or n_bad or n_transport):
        return "SKIP", "今日无 [%s][REPORT] 回执（无成交或未上报）" % tag

    if n_bad or n_transport:
        detail = []
        if n_bad:
            detail.append("hub 拒收 %d 次" % n_bad)
        if n_transport:
            detail.append("连接失败 %d 次" % n_transport)
        return "ALERT", (
            "沙箱账本回写失败 %d 次（%s，最后 %s，成功 %d 次），"
            "下次重启 hold_dates 可能回退到快照值——查 hub /report/%s 与 qmt_signal_hub 日志"
            % (n_bad + n_transport, "/".join(detail), last_bad or "-", n_ok, route))
    return "OK", "账本回写 %d 次全部 ok（hub /report 正常）" % n_ok


def main():
    ap = argparse.ArgumentParser(description="P16 链路健康巡检（hub / 执行壳 / 自闭环 HEART）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只打印告警正文、不发飞书、不写状态（干跑用）")
    ap.add_argument("--ignore-window", action="store_true",
                    help="跳过交易日/时段闸（仅干跑验证用）")
    ap.add_argument("--date", default=None, help="日志日期 YYYYMMDD（仅干跑用）")
    ap.add_argument("--now", default=None,
                    help="模拟当前时间 'YYYY-MM-DD HH:MM:SS'（仅干跑用）")
    ap.add_argument("--state", default=HEART_STATE_FILE,
                    help="HEART 跨轮状态文件（干跑建议指向临时路径）")
    args = ap.parse_args()

    global _NOW_OVERRIDE, _DATE_OVERRIDE
    if args.now:
        _NOW_OVERRIDE = datetime.strptime(args.now, "%Y-%m-%d %H:%M:%S")
    if args.date:
        _DATE_OVERRIDE = args.date

    if not args.ignore_window:
        try:
            _cal = ITD.load_calendar()
            _res = ITD.is_trade_day(_now().date(), _cal)
            _is_td = bool(_res.get("is_trade_day")) if isinstance(_res, dict) else bool(_res)
        except Exception as e:
            _is_td = True          # 判不出来就按交易日跑（宁可多查一次，不静默跳过）
            print("[CHAIN] WARN 交易日判定失败(%s)，按交易日继续" % (str(e)[:80],))
        if not _is_td:
            print("[CHAIN] 非交易日，跳过")
            return 0
        hh = _hhmm()
        if hh < "0930" or hh > "1510":
            print("[CHAIN] 窗口外（%s），跳过" % hh)
            return 0
    else:
        print("[CHAIN] --ignore-window：跳过交易日/时段闸（干跑）")

    alerts = []
    print("[CHAIN] %s 巡检开始" % _now().strftime("%Y-%m-%d %H:%M:%S"))

    # hub 只查一次（单实例多路由），三条 shell 共用结果
    if _port_open(HUB_PORT):
        health = _hub_health(HUB_PORT)
        if health is None:
            print("  [WARN] hub 端口 %d 在听但 /health 无响应" % HUB_PORT)
        else:
            keys = sorted(health["routes"].keys())
            bad = [k for k in keys if not health["routes"][k][0]]
            print("  [HUB] %d 路由=%s%s" % (HUB_PORT, ",".join(keys),
                                          (" 无信号=%s" % ",".join(bad)) if bad else " 全部 ok"))
    else:
        health = None
        print("  [ALERT] hub %d 未监听（scripts/qmt_signal_hub.ps1 -Mode Start）" % HUB_PORT)

    for name, spec in SHELLS.items():
        level, msg = check_shell(name, spec[0], spec[1], spec[2], spec[3], spec[4], health)
        print("  [%s] %-9s %s" % (level, name, msg))
        if level == "ALERT":
            alerts.append("%s: %s" % (name, msg))
    print("  [SKIP] ENS      已下线（xtquant 在 2.1.33 不可用，无外部下单腿）")

    # ---- 自闭环 HEART / 内置风控（2026-12-03，T-20261017-001）----
    hb_state = _load_heart_state(args.state)
    for hb_name, hb_spec in SELF_CONTAINED.items():
        level, msg = check_heartbeat(hb_name, hb_spec[0], hb_spec[1], hb_spec[2],
                                     _now(), hb_state, persist=not args.dry_run)
        print("  [%s] %-9s %s" % (level, hb_name, msg))
        if level == "ALERT":
            alerts.append("%s: %s" % (hb_name, msg))
        # ---- 账本回写（2026-12-06，W48-A）----
        level, msg = check_report_fills(hb_name, hb_spec[0], hb_spec[1], hb_spec[2],
                                        hb_spec[3], _now())
        print("  [%s] %-9s %s" % (level, hb_name + "/报告", msg))
        if level == "ALERT":
            alerts.append("%s/报告: %s" % (hb_name, msg))
    if args.dry_run:
        print("  [DRY] 不写 HEART 状态文件、不发飞书")
    else:
        _save_heart_state(args.state, hb_state)

    if not alerts:
        print("[CHAIN] 全部正常")
        return 0

    body = ("链路巡检发现异常（%s）：\n" % _now().strftime("%H:%M")) + "\n".join("- " + a for a in alerts) + \
           "\n\n排查方向：hub 未听 → `scripts/qmt_signal_hub.ps1 -Mode Start`；" \
           "路由无信号 → 看计划文件日期/是否当天生成；" \
           "无 INIT → 客户端里该策略未启动；计划未生成 → 看 09:36/09:40 计划任务日志；" \
           "passive=True / HEART 停更 / risk_sold 增长 → 看该客户端 FormulaOutput 日志上方 WARN/ERR；" \
           "账本回写失败 → 看 hub 日志的 ledger_aborted/account_mismatch，账本没落盘时次日 hold_dates 会退快照。"
    if args.dry_run:
        print("[DRY] 告警正文（未发送）：\n" + body)
        try:
            import subprocess
            env = dict(os.environ)
            env["LARK_SRC_TAG"] = "[QD]"
            subprocess.call([sys.executable, os.path.join(PROJ, "push_alert_card.py"),
                             "--title", "P16 链路巡检异常", "--body", body,
                             "--level", "warn", "--no-send"],
                            cwd=PROJ, env=env, timeout=60)
        except Exception as e:
            print("  [DRY-PUSH-FAIL] %s" % (str(e)[:120],))
        return 2

    try:
        import subprocess
        env = dict(os.environ)
        env["LARK_SRC_TAG"] = "[QD]"
        subprocess.call([sys.executable, os.path.join(PROJ, "push_alert_card.py"),
                         "--title", "P16 链路巡检异常", "--body", body, "--level", "warn"],
                        cwd=PROJ, env=env, timeout=60)
    except Exception as e:
        print("  [PUSH-FAIL] %s" % (str(e)[:120],))
    return 2


if __name__ == "__main__":
    sys.exit(main())
