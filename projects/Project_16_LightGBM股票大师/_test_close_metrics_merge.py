# coding: utf-8
"""经营指标独立卡拆分回归（2026-12-01，T-20261201-003）。

背景：2026-11-11（T-20261111-003 A 方案）曾把「各策略经营指标」并入 16:50 盘后
复盘卡；2026-12-01 拆回**独立卡**（16:55 工作日 `Quant_P16_Metrics_Card`，
`push_strategy_metrics_card.py`），两张卡字段不重复，并把沙箱 70180771 全内置壳
G2I 纳入现役合计。

本测试钉住：
  M1  kill-switch：data/schedules/p16_close_report_off 存在时 main() 退 0 且不推卡
  M2  单一事实源：collect_strategies 仍是唯一装配入口，且传 m 时不触发现采
  M3  metrics_text_lines：资金池/累计/已实现·浮动/持仓/成交口径 + 停更/空 capital 排除
  M4  _metrics_section_lines：函数保留但 main() 不再调用（仅历史/工具用）
  M5  盘后复盘零第二出口：正文只一趟 push_alert_card.py，且不再 extend 经营指标段
  M6  独立卡恢复：A-盘后旧卡 不再静默「各策略经营指标 ·」，改走 C-经营指标 白名单
  M7  只读：经营指标段不现采 xtquant / 不写留档 / 不建 Card 2.0
  M8  现役三壳白名单 G2X/V13X/G2I；G2I 走 _load_selfcontained，停更/退役条目排除

纯离线：临时目录 + monkeypatch，不读真实 QMT 日志、不推卡、不写生产档。
用法：D:/Python311/python.exe _test_close_metrics_merge.py   （0=全过 / 1=有失败）
"""
import importlib.util
import io
import json
import os
import re
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


PM = load("pm_mm", "push_strategy_metrics_card.py")
# 让被测模块内部 `import push_strategy_metrics_card as PM` 命中同一对象
sys.modules["push_strategy_metrics_card"] = PM
CL = load("cl_mm", "p16_close_report.py")

CONFIG = os.path.join(os.path.dirname(os.path.dirname(HERE)), "config", "feishu_push_policy.json")


def _strategy(name, capital, realized, float_, hold, buy, sell,
              stale=False, mv=None, build="", short=None):
    return {
        "name": name, "short": short or name, "channel": "主号 · 测试",
        "capital": capital, "realized": realized, "float": float_,
        "hold": hold, "buy": buy, "sell": sell, "stale": stale,
        "mv": mv, "build": build, "fills": [], "heartbeat": "", "version_slice": "",
    }


# ---------------- M1 kill-switch ----------------
print("[M1] 停机开关（第 0 条护栏）")
cl_src = io.open(os.path.join(HERE, "p16_close_report.py"), encoding="utf-8").read()
check("M1 源码含 p16_close_report_off 护栏", "p16_close_report_off" in cl_src)
check("M1 护栏在 main() 内且早于 no_push",
      cl_src.index("p16_close_report_off") < cl_src.index("no_push = "))

_tmp_sched = tempfile.mkdtemp()
_real_sched = CL.SCHED
_pushed = []
# monkeypatch：SCHED 指向含停机开关的临时目录 + push 出口打桩（防真推）
_off = os.path.join(_tmp_sched, "p16_close_report_off")
io.open(_off, "w", encoding="utf-8").write("test\n")
_orig_exists = CL.os.path.exists
_orig_call = CL.subprocess.call
CL.SCHED = _tmp_sched
CL.subprocess.call = lambda *a, **k: (_pushed.append(a), 0)[1]
try:
    # 只需护栏在最前面命中即整轮跳过；把 is_trade_day 也打桩成交易日以防提前 return
    _argv = sys.argv
    sys.argv = ["p16_close_report.py"]
    CL.ITD.load_calendar = lambda: []
    CL.ITD.is_trade_day = lambda *a, **k: {"is_trade_day": True}
    rc = CL.main()
    sys.argv = _argv
    check("M1 停机开关存在时 main() 退 0", rc == 0, str(rc))
    check("M1 停机开关存在时零推送", not _pushed, str(_pushed))
finally:
    CL.SCHED = _real_sched
    CL.subprocess.call = _orig_call
    CL.os.path.exists = _orig_exists
    os.remove(_off)


# ---------------- M2 单一事实源 ----------------
print("[M2] collect_strategies 单一事实源")
pm_src = io.open(os.path.join(HERE, "push_strategy_metrics_card.py"), encoding="utf-8").read()
check("M2 定义 collect_strategies", "def collect_strategies(" in pm_src)
check("M2 main() 复用 collect_strategies", "strategies = collect_strategies(" in pm_src)
# 只应出现一次装配（定义处），main 里不再展开 6 条 loader
check("M2 main() 不再内联 6 条 loader 装配",
      pm_src.count("_load_exec_shell(args.date") == 0)
check("M2 p16_close_report 不内联 loader（读文件逻辑只在 PM 一处）",
      "_load_exec_shell" not in cl_src and "_load_bridge" not in cl_src)

# 传 m 时不得现采（_sandbox_metrics / QAM.collect）
_called = {"sandbox": 0, "collect": 0}
_sb = PM._sandbox_metrics
_qam_collect = PM.QAM.collect
_loaders = {}
for _fn in ("_load_exec_shell", "_load_v13", "_load_v2", "_load_bridge",
            "_load_selfcontained"):
    _loaders[_fn] = getattr(PM, _fn)


def _stub_sandbox(date):
    _called["sandbox"] += 1
    raise AssertionError("传 m 时不应触发 _sandbox_metrics")


def _stub_qam_collect(*a, **k):
    _called["collect"] += 1
    raise AssertionError("传 m 时不应触发 QAM.collect")


def _stub_exec(date, m, tag, name, short, ledger, note=""):
    return _strategy(name, 100000.0, 0.0, 0.0, 0, 0, 0)


def _stub_load(name, capital=100000.0, stale=False, **kw):
    def _f(*a, **k):
        return _strategy(name, capital, 0.0, 0.0, 0, 0, 0, stale=stale)
    return _f


_saved = {k: getattr(PM, k) for k in _loaders}
try:
    PM._sandbox_metrics = _stub_sandbox
    PM.QAM.collect = _stub_qam_collect
    PM._load_exec_shell = _stub_exec
    PM._load_v13 = _stub_load("V1.3")
    PM._load_v2 = _stub_load("V2")
    PM._load_bridge = _stub_load("BRIDGE")
    PM._load_selfcontained = _stub_load("G2I")
    out = PM.collect_strategies("20261111", m={})
    check("M2 传 m={} 返回 5 个策略（V1.3 legacy 条目已停装）", len(out) == 5, str(len(out)))
    check("M2 不再调用 _load_v13（V1.3 只由 V13X 代表）",
          not any(s.get("short") == "V1.3" for s in out),
          str([s.get("short") for s in out]))
    check("M2 传 m 零现采", _called["sandbox"] == 0 and _called["collect"] == 0, str(_called))
finally:
    for k, v in _saved.items():
        setattr(PM, k, v)
    PM._sandbox_metrics = _sb
    PM.QAM.collect = _qam_collect


# ---------------- M3 metrics_text_lines ----------------
print("[M3] metrics_text_lines 纯文本口径")
s_good = _strategy("G2 执行壳", 101257.0, 0.0, 1257.0, 3, 1, 0,
                   mv=76325.0, build="20261106-165616", short="G2 执行壳")
s_loss = _strategy("G2 内产版", 93501.0, -6499.0, 0.0, 10, 0, 0, short="G2 内产版")
s_stale = _strategy("停更旧桥", 99999.0, 0.0, 0.0, 1, 0, 0, stale=True)
s_nocap = _strategy("未部署", None, None, None, 0, 0, 0)
lines = PM.metrics_text_lines([s_good, s_loss, s_stale, s_nocap])
joined = "\n".join(lines)
check("M3 是纯文本行 list", isinstance(lines, list) and all(isinstance(x, str) for x in lines))
check("M3 合计行含「合计资金池」", "合计资金池" in joined)
check("M3 合计行「已部署 2 个策略」（排除停更/空 capital）", "已部署 2 个策略" in joined, joined)
check("M3 合计资金池 = ¥194,758", "¥194,758" in joined, joined)
check("M3 综合累计 = -2.62%", "-2.62%" in joined, joined)
check("M3 活跃策略逐条出现", "G2 执行壳" in joined and "G2 内产版" in joined)
check("M3 含资金池/累计/持仓/成交", all(k in joined for k in ("资金池", "累计", "持仓", "成交")))
check("M3 含已实现/浮动", "已实现" in joined and "浮动" in joined)
check("M3 已实现负值口径 -6,499", "-6,499" in joined, joined)
check("M3 含 build", "20261106-165616" in joined)
check("M3 停更/空 capital 不逐条列出", "停更旧桥" not in joined and "未部署" not in joined)
check("M3 口径行注明现役三壳 G2X/V13X/G2I",
      "现役三壳 G2X/V13X/G2I" in joined, joined)
# 空输入不崩
check("M3 空 strategies 不崩且仍给合计行",
      "已部署 0 个策略" in "\n".join(PM.metrics_text_lines([])))
# 纯函数：不推卡
check("M3 metrics_text_lines 无 send/推送字样",
      "send_lark_card" not in io.open(os.path.join(HERE, "push_strategy_metrics_card.py"),
                                       encoding="utf-8").read().split("def metrics_text_lines")[1].split("def main")[0],
      "纯格式化函数体内不应出现推送出口")


# ---------------- M4 _metrics_section_lines ----------------
print("[M4] _metrics_section_lines 集成")
_called2 = {"collect": 0}
_saved_qam_load = PM.QAM.load
_saved_cs = PM.collect_strategies
try:
    PM.QAM.load = lambda d: {"generated_at": "%s-%s-%s 16:41:42" % (CL.D[:4], CL.D[4:6], CL.D[6:8]),
                              "accounts": [{"connected": True}]}
    PM.collect_strategies = lambda d, m: [s_good, s_loss]
    sec = CL._metrics_section_lines()
    sj = "\n".join(sec)
    check("M4 返回 list[str]", isinstance(sec, list) and all(isinstance(x, str) for x in sec))
    check("M4 含节标题【经营指标】", "【经营指标】" in sec[0])
    check("M4 节标题注明已迁出独立卡", "已迁出" in sec[0], sec[0])
    check("M4 当日留档给出数据源 asof 行", "当日账户留档" in sj and "16:41:42" in sj, sj)
    check("M4 含合计资金池/综合累计", "合计资金池" in sj and "综合累计" in sj)
    check("M4 资金池/累计/已实现/浮动均在", all(k in sj for k in ("资金池", "累计", "已实现", "浮动")))
    check("M4 末尾空行", sec[-1] == "")
finally:
    PM.QAM.load = _saved_qam_load
    PM.collect_strategies = _saved_cs

# 非当日留档 → 明写「旧文件源」不冒充现采
try:
    PM.QAM.load = lambda d: {"generated_at": "2026-11-01 09:00:00", "accounts": []}
    PM.collect_strategies = lambda d, m: [s_good]
    sj2 = "\n".join(CL._metrics_section_lines())
    check("M4 非当日留档标「旧文件源」", "旧文件源" in sj2 and "2026-11-01" in sj2, sj2)
finally:
    PM.QAM.load = _saved_qam_load
    PM.collect_strategies = _saved_cs

# 无留档 → {} 回退旧文件源，不崩；且数据源行不带具体留档时间戳（不冒充现采）
try:
    PM.QAM.load = lambda d: None
    PM.collect_strategies = lambda d, m: [s_good]
    sec3 = CL._metrics_section_lines()
    sj3 = "\n".join(sec3)
    src_line = sec3[1]
    check("M4 无留档回退标「旧文件源」", "数据源：旧文件源" in src_line, src_line)
    check("M4 无留档数据源行不含当日时间戳", "16:41" not in src_line, src_line)
    check("M4 无留档仍出指标行（不空段）", "合计资金池" in sj3)
finally:
    PM.QAM.load = _saved_qam_load
    PM.collect_strategies = _saved_cs

# QAM.load 抛异常 → 内层兜 {} 回退旧文件源（设计如此，不进 WARN，段仍完整）
try:
    PM.QAM.load = lambda d: (_ for _ in ()).throw(RuntimeError("boom"))
    PM.collect_strategies = lambda d, m: [s_good]
    sec3b = CL._metrics_section_lines()
    check("M4 QAM.load 异常兜底出「旧文件源」且不抛",
          "数据源：旧文件源" in sec3b[1] and "合计资金池" in "\n".join(sec3b))
finally:
    PM.QAM.load = _saved_qam_load
    PM.collect_strategies = _saved_cs

# 真正的取数/渲染异常（metrics_text_lines 抛）→ 只出 WARN，不抛、不拖垮主卡
_saved_mtl = PM.metrics_text_lines
try:
    PM.QAM.load = lambda d: {"generated_at": "2026-11-11 16:41:42", "accounts": []}
    PM.collect_strategies = lambda d, m: [s_good]
    PM.metrics_text_lines = lambda s: (_ for _ in ()).throw(RuntimeError("boom"))
    sec4 = CL._metrics_section_lines()
    check("M4 渲染异常不抛", isinstance(sec4, list))
    check("M4 渲染异常只出 WARN 行且不影响其余复盘段",
          any("[WARN]" in x for x in sec4) and "不影响本卡其余复盘段" in "\n".join(sec4),
          "\n".join(sec4))
finally:
    PM.QAM.load = _saved_qam_load
    PM.collect_strategies = _saved_cs
    PM.metrics_text_lines = _saved_mtl

# ---------------- M5 不新增飞书消息 ----------------
print("[M5] 不新增消息 / 零第二出口")
check("M5 全文只一趟 push_alert_card.py 实际调用",
      cl_src.count("subprocess.call(") == 1
      and cl_src.count('os.path.join(HERE, "push_alert_card.py")') == 1,
      "subprocess.call=%d" % cl_src.count("subprocess.call("))
check("M5 经营指标段不再并入 lines（已迁出独立卡）",
      "lines.extend(_metrics_section_lines())" not in cl_src)
# 经营指标 helper 体内不得出现任何推送出口
_helper_src = cl_src.split("def _metrics_section_lines")[1].split("def main")[0]
check("M5 helper 内零 send_lark_card/send_card/send_text/notify_feishu",
      not any(k in _helper_src for k in ("send_lark_card", "send_card(", "send_text(", "notify_feishu")))
check("M5 helper 内零 subprocess/QAM.collect/现采",
      not any(k in _helper_src for k in ("subprocess", "QAM.collect", "_sandbox_metrics")))
# metrics_text_lines 体内零推送
_mt_src = pm_src.split("def metrics_text_lines")[1].split("def main")[0]
check("M5 metrics_text_lines 内零推送出口",
      not any(k in _mt_src for k in ("send_lark_card", "QC.", "subprocess")))

# ---------------- M6 独立卡恢复 ----------------
print("[M6] 独立卡恢复：旧静默分支移除、C-经营指标 放行")
cfg = json.load(io.open(CONFIG, encoding="utf-8"))
muted = " ".join(str(r.get("pattern", "")) for r in cfg.get("mute", []))
check("M6 静默表不再含「各策略经营指标 ·」", "各策略经营指标 ·" not in muted, muted)
_allow_hit = []
for _r in cfg.get("allow", []):
    try:
        if re.search(_r.get("pattern", ""), "各策略经营指标 · 2026-12-01"):
            _allow_hit.append(_r.get("id"))
    except re.error:
        pass
check("M6 独立卡标题命中 C-经营指标 白名单", "C-经营指标" in _allow_hit, str(_allow_hit))
check("M6 源码不新建/恢复 15:30 定时任务",
      "Register-ScheduledTask" not in cl_src and "Quant_P16_DE_Report_Pregenerate" not in cl_src)

# ---------------- M7 只读护栏 ----------------
print("[M7] 只读：不现采 / 不写留档 / 不建 Card 2.0")
check("M7 collect_strategies 传 m 才不现采（m=None 才现采）",
      "if m is None:" in pm_src.split("def collect_strategies")[1].split("return strategies")[0])
check("M7 helper 用 QAM.load（只读留档）而非现采",
      "PM.QAM.load(D)" in _helper_src and "QAM.collect" not in _helper_src)
check("M7 指标段是纯文本（无 schema/Card 2.0 结构）",
      "schema" not in _helper_src and "interactive_container" not in _mt_src)
check("M7 【口径】行注明经营指标已拆回独立卡",
      "经营指标已拆回独立卡" in cl_src
      and "lines.extend(_metrics_section_lines())" not in cl_src)

# ---------------- M8 方案2：V1.3 接账本 + 剔僵尸（2026-11-12）----------------
print("[M8] 口径：V13X 接真实账本 / 现役三壳 G2X/V13X/G2I")
import time as _t
check("M8 ACTIVE_SHELL_SHORTS 白名单 = G2X/V13X/G2I",
      "ACTIVE_SHELL_SHORTS = (\"G2X\", \"V13X\", \"G2I\")" in pm_src)
check("M8 V13_LEDGER 指向 data/qmt_trade_log.csv",
      PM.V13_LEDGER.endswith(os.path.join("data", "qmt_trade_log.csv")) and
      "V13_LEDGER = os.path.join(PROJECT" in pm_src, PM.V13_LEDGER)
check("M8 同源：PM.V13_LEDGER == CL.V13_LEDGER（单一事实源）",
      os.path.normcase(os.path.abspath(PM.V13_LEDGER)) ==
      os.path.normcase(os.path.abspath(CL.V13_LEDGER)),
      "%s vs %s" % (PM.V13_LEDGER, CL.V13_LEDGER))
check("M8 _build_card 成交明细也用 dep（不含僵尸）",
      "_fills_table(dep)" in pm_src)

# 用桩捕获 V13X/G2X 收到的 ledger 参数，并构造带「当日心跳」的僵尸验证漏洞已修
_captured = {}
_saved2 = {}
for _fn in ("_load_exec_shell", "_load_v13", "_load_v2", "_load_bridge",
            "_load_selfcontained"):
    _saved2[_fn] = getattr(PM, _fn)


def _stub_exec2(date, m, tag, name, short, ledger, note=""):
    _captured[short] = ledger
    return _strategy(name, 100000.0, 0.0, 0.0, 5, 0, 0, short=short)


def _stub_load2(name, short, capital=100000.0):
    def _f(*a, **k):
        return _strategy(name, capital, 0.0, 0.0, 3, 0, 0, short=short)
    return _f


# _strategy 没有 hb 参数，这里单独造带当日 heartbeat 的僵尸（ENSI 走文件桥）；
# 当日心跳骗不过 short 白名单硬判，必须仍被剔出合计。
def _zombie(*a, **k):
    sh = k.get("short") or "ENSI"
    d = _strategy(sh, 93501.0, 0.0, 0.0, 10, 0, 0, short=sh)
    d["heartbeat"] = _t.strftime("%Y-%m-%d") + " 14:59:38"   # 当日心跳：旧判据会漏判
    return d


# 沙箱全内置壳：现役（不 stale），资金池 10 万固定基数，持仓 3、卖 2 笔
def _selfcontained(date, m, **k):
    d = _strategy("G2 全内置(沙箱)", 100000.0, None, 512.0, 3, 0, 2,
                  short="G2I", mv=304512.0)
    d["capital_basis"] = "fixed"
    d["data_src"] = "FormulaOutput [POOL] + [HOLD]/[FILL]"
    d["asof"] = _t.strftime("%Y-%m-%d") + " 14:59:08"
    return d


try:
    PM._load_exec_shell = _stub_exec2
    PM._load_v13 = _stub_load2("Project_16 V1.3", "V1.3")
    PM._load_v2 = _stub_load2("价值小盘V2", "价值小盘V2", capital=None)
    PM._load_bridge = _zombie
    PM._load_selfcontained = _selfcontained
    out = PM.collect_strategies("20261111", m={})
    check("M8 V13X 收到真实账本（非 None）",
          _captured.get("V13X") == PM.V13_LEDGER, str(_captured.get("V13X")))
    check("M8 G2X 仍是 g2_trade_log.csv",
          str(_captured.get("G2X") or "").endswith("g2_trade_log.csv"), str(_captured.get("G2X")))
    by_short = {s.get("short"): s for s in out}
    check("M8 现役 G2X/V13X/G2I 不 stale",
          not by_short["G2X"].get("stale") and not by_short["V13X"].get("stale")
          and not by_short["G2I"].get("stale"),
          str({k: by_short[k].get("stale") for k in by_short}))
    check("M8 文件桥/退役 2 条全 stale（白名单硬判）",
          all(by_short[k].get("stale") for k in ("价值小盘V2", "ENSI")),
          str({k: by_short[k].get("stale") for k in by_short}))
    check("M8 V1.3 只剩 V13X 一条（legacy 已停装，不得再出现）",
          "V1.3" not in by_short,
          str(sorted(by_short)))
    check("M8 漏洞已修：ENSI 当日心跳仍被剔（不靠 heartbeat>3d）",
          by_short["ENSI"].get("stale") is True and
          "文件桥时代" in (by_short["ENSI"].get("version_slice") or ""),
          by_short["ENSI"].get("version_slice"))
    dep2 = [s for s in out if s.get("capital") is not None and not s.get("stale")]
    check("M8 dep = 现役三壳 G2I/G2X/V13X",
          sorted(s["short"] for s in dep2) == ["G2I", "G2X", "V13X"],
          str([s["short"] for s in dep2]))
    j2 = "\n".join(PM.metrics_text_lines(dep2))
    check("M8 渲染为「已部署 3 个策略」", "已部署 3 个策略" in j2, j2)
    check("M8 合计资金池含 G2I 10 万（=30 万）", "¥300,000" in j2, j2)
    check("M8 G2I 累计标「固定基数」", "—（固定基数）" in j2, j2)
finally:
    for k, v in _saved2.items():
        setattr(PM, k, v)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
