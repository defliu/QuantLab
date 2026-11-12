# coding: utf-8
"""经营指标并入 16:50 盘后复盘卡回归（2026-11-11，T-20261111-003 A 方案）。

背景：原「各策略经营指标 ·」独立卡随 `Quant_P16_DE_Report_Pregenerate`（DE 死腿）
停用而消失；11-09 又被推送策略 A-盘后旧卡静默。诚哥选 A 方案：把资金池/累计/
已实现·浮动数据并进 16:50 现有 `[QD] P16 盘后复盘` 卡正文，不新增消息、不新建/
恢复定时任务、不恢复独立卡。

本测试钉住：
  M1  kill-switch：data/schedules/p16_close_report_off 存在时 main() 退 0 且不推卡
  M2  单一事实源：collect_strategies 被 main() 复用，且传 m 时不触发现采
  M3  metrics_text_lines：资金池/累计/已实现·浮动/持仓/成交口径 + 停更/空 capital 排除
  M4  _metrics_section_lines：节标题 + 数据源 asof 行 + 指标行；异常只出 WARN 不抛
  M5  「不新增飞书消息」：正文只一趟 push_alert_card.py，经营指标段零 push 出口
  M6  旧独立卡仍静默：config/feishu_push_policy.json 的 A-盘后旧卡 仍含「各策略经营指标 ·」
  M7  只读：经营指标段不现采 xtquant / 不写留档 / 不建 Card 2.0

纯离线：临时目录 + monkeypatch，不读真实 QMT 日志、不推卡、不写生产档。
用法：D:/Python311/python.exe _test_close_metrics_merge.py   （0=全过 / 1=有失败）
"""
import importlib.util
import io
import json
import os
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
check("M2 p16_close_report 复用 collect_strategies（不另写读文件）",
      "PM.collect_strategies(" in cl_src and "_load_exec_shell" not in cl_src)

# 传 m 时不得现采（_sandbox_metrics / QAM.collect）
_called = {"sandbox": 0, "collect": 0}
_sb = PM._sandbox_metrics
_qam_collect = PM.QAM.collect
_loaders = {}
for _fn in ("_load_exec_shell", "_load_v13", "_load_v2", "_load_bridge"):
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
    out = PM.collect_strategies("20261111", m={})
    check("M2 传 m={} 返回 6 个策略", len(out) == 6, str(len(out)))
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
check("M3 口径行注明「只统计现役执行壳」方案2", "只统计现役两个内置执行壳" in joined)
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
    check("M4 含「不另推卡」声明", "不另推卡" in sec[0])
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
check("M5 经营指标段并入 lines（extend），不单独建卡",
      "lines.extend(_metrics_section_lines())" in cl_src)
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

# ---------------- M6 旧独立卡仍静默 ----------------
print("[M6] 旧独立卡仍静默、不恢复")
cfg = json.load(io.open(CONFIG, encoding="utf-8"))
muted = " ".join(str(r.get("pattern", "")) for r in cfg.get("mute", []))
check("M6 A-盘后旧卡 仍静默「各策略经营指标 ·」", "各策略经营指标 ·" in muted)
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
check("M7 【口径】行注明经营指标并入且不另推卡",
      "经营指标=经营指标卡同源 loader" in cl_src and "不另推卡" in cl_src)

# ---------------- M8 方案2：V1.3 接账本 + 剔僵尸（2026-11-12）----------------
print("[M8] 方案2 口径：V13X 接真实账本 / 只认现役执行壳")
import time as _t
check("M8 ACTIVE_SHELL_SHORTS 白名单 = G2X/V13X",
      "ACTIVE_SHELL_SHORTS = (\"G2X\", \"V13X\")" in pm_src)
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
for _fn in ("_load_exec_shell", "_load_v13", "_load_v2", "_load_bridge"):
    _saved2[_fn] = getattr(PM, _fn)


def _stub_exec2(date, m, tag, name, short, ledger, note=""):
    _captured[short] = ledger
    return _strategy(name, 100000.0, 0.0, 0.0, 5, 0, 0, short=short)


def _stub_load2(name, short, capital=100000.0):
    def _f(*a, **k):
        return _strategy(name, capital, 0.0, 0.0, 3, 0, 0, short=short)
    return _f


# _strategy 没有 hb 参数，这里单独造带当日 heartbeat 的僵尸；
# _load_bridge 被调用两次（short=G2I / ENSI），必须按传入的 short 分别返回。
def _zombie(*a, **k):
    sh = k.get("short") or "G2I"
    d = _strategy(sh, 93501.0, 0.0, 0.0, 10, 0, 0, short=sh)
    d["heartbeat"] = _t.strftime("%Y-%m-%d") + " 14:59:38"   # 当日心跳：旧判据会漏判
    return d


try:
    PM._load_exec_shell = _stub_exec2
    PM._load_v13 = _stub_load2("Project_16 V1.3", "V1.3")
    PM._load_v2 = _stub_load2("价值小盘V2", "价值小盘V2", capital=None)
    PM._load_bridge = _zombie
    out = PM.collect_strategies("20261111", m={})
    check("M8 V13X 收到真实账本（非 None）",
          _captured.get("V13X") == PM.V13_LEDGER, str(_captured.get("V13X")))
    check("M8 G2X 仍是 g2_trade_log.csv",
          str(_captured.get("G2X") or "").endswith("g2_trade_log.csv"), str(_captured.get("G2X")))
    by_short = {s.get("short"): s for s in out}
    check("M8 现役 G2X/V13X 不 stale",
          not by_short["G2X"].get("stale") and not by_short["V13X"].get("stale"))
    check("M8 文件桥/退役 4 条全 stale（白名单硬判）",
          all(by_short[k].get("stale") for k in ("V1.3", "价值小盘V2", "G2I", "ENSI")),
          str({k: by_short[k].get("stale") for k in by_short}))
    check("M8 漏洞已修：G2I 当日心跳仍被剔（不靠 heartbeat>3d）",
          by_short["G2I"].get("stale") is True and
          "文件桥时代" in (by_short["G2I"].get("version_slice") or ""),
          by_short["G2I"].get("version_slice"))
    dep2 = [s for s in out if s.get("capital") is not None and not s.get("stale")]
    check("M8 dep 只剩现役 2 个执行壳",
          sorted(s["short"] for s in dep2) == ["G2X", "V13X"],
          str([s["short"] for s in dep2]))
    j2 = "\n".join(PM.metrics_text_lines(dep2))
    check("M8 渲染为「已部署 2 个策略」", "已部署 2 个策略" in j2, j2)
finally:
    for k, v in _saved2.items():
        setattr(PM, k, v)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
