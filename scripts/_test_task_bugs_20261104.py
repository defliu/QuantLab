# coding=utf-8
"""T-20261104-004 B1/B2 修复回归（纯离线，不连 Tushare、不推送、不写产物）。

B1 daily_market_phase.py: fetch_day 返 0 行不再 raise；prune_window 正确处理
   「目标日无数据 ⇒ 整轮 SKIP」与「历史预热日缺失 ⇒ 剔除但保末日」。
B2 check_scorecard_health.py: 在 GBK 控制台下 _push 的 `print` 不再抛
   UnicodeEncodeError（告警能真正走到 subprocess）。
"""
import importlib.util
import io
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


MP = load("mp_b1", os.path.join(HERE, "daily_market_phase.py"))

# ---------- B1 ----------
window = ["2026072%d" % d for d in range(1, 10)]   # 9 个交易日
target = window[-1]

check("B1a 目标日无数据 ⇒ 整轮 SKIP",
      MP.prune_window(window, [target], target) == ([], True))
check("B1b 历史预热日缺失 ⇒ 剔除且末日仍是 target",
      MP.prune_window(window, ["20260721", "20260723"], target)[0][-1] == target)
kept, skip = MP.prune_window(window, ["20260721", "20260723"], target)
check("B1b 剔除后长度正确", len(kept) == 7 and skip is False)
check("B1c 全部交易日都无数据 ⇒ SKIP",
      MP.prune_window(window, list(window), target)[1] is True)
check("B1d 无跳过日 ⇒ 原窗口原样返回（不误改）",
      MP.prune_window(window, [], target) == (window, False))
check("B1e 跳过日不在窗口内 ⇒ 不误删",
      MP.prune_window(window, ["20250101"], target)[0] == window)

# fetch_day 返 0 行 → None，不 raise（用桩替掉 retry_call，不连 Tushare）
import pandas as pd


class _FakePro(object):
    """只为提供 .daily/.stk_limit/.adj_factor 三个可调用属性，永不被真调用。"""
    daily = stk_limit = adj_factor = staticmethod(lambda **kw: None)


_orig_retry = MP.retry_call
_empty = pd.DataFrame(columns=["ts_code", "close", "high", "pre_close"])
try:
    MP.retry_call = lambda fn, *a, **kw: _empty
    r = MP.fetch_day(_FakePro(), "20260727")
    check("B1f fetch_day 返 0 行时返回 None（不再 raise）", r is None, repr(r))
finally:
    MP.retry_call = _orig_retry

# fetch_day 有数据时仍返回 7 列（不破坏正常路径）
_full = pd.DataFrame({
    "ts_code": ["000001.SZ"], "close": [10.0], "high": [10.5], "pre_close": [9.8],
    "up_limit": [11.0], "adj_factor": [1.2],
})
_calls = {"n": 0}
def _stub(fn, *a, **kw):
    _calls["n"] += 1
    if _calls["n"] == 1:
        return pd.DataFrame({"ts_code": ["000001.SZ"], "close": [10.0],
                             "high": [10.5], "pre_close": [9.8]})
    return _full[["ts_code"] + (["up_limit"] if _calls["n"] == 2 else ["adj_factor"])]
_orig_sleep = MP.time.sleep
try:
    MP.retry_call = _stub
    MP.time.sleep = lambda s: None
    row = MP.fetch_day(_FakePro(), "20260727")
    check("B1g 正常日仍产出 7 列同构行",
          row is not None and list(row.columns) ==
          ["trade_date", "ts_code", "close", "high", "pre_close", "up_limit", "adj_factor"],
          str(list(row.columns)) if row is not None else "None")
finally:
    MP.retry_call = _orig_retry
    MP.time.sleep = _orig_sleep

# ---------- B2 ----------
# 关键：脚本 import 时就执行 reconfigure 太难在进程内验证，改为「用 GBK 编码的
# stdout 真跑一遍 _push」，断言不抛异常且走到了 subprocess（告警能发出）。
SC = load("sc_b2", os.path.join(HERE, "check_scorecard_health.py"))

# 模拟定时任务里的 GBK 控制台：TextIOWrapper 包一层 gbk 编码的 buffer
class _GBKSink(io.TextIOWrapper):
    def __init__(self):
        super(_GBKSink, self).__init__(io.BytesIO(), encoding="gbk", errors="strict",
                                      write_through=True)

# 用子进程真跑，避免污染本进程的 sys.stdout，且能验证「import 后 stdout 已被 reconfigure」
import subprocess
_probe = r'''
import importlib.util, sys, io, os
# 复现定时任务环境：stdout 是 GBK strict（bullet 放不下）。
# 注意顺序——必须先设好 stdout **再** import 脚本，让脚本的
# reconfigure(errors="replace") 作用在这同一个对象上（真实链路就是这样）。
sys.stdout = io.TextIOWrapper(io.BytesIO(), encoding="gbk", errors="strict",
                              write_through=True)
p = os.path.join(r"__HERE__", "check_scorecard_health.py")
spec = importlib.util.spec_from_file_location("sc_probe", p)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
called = {"n": 0}
import subprocess as _sp
_sp.run = lambda *a, **k: called.__setitem__("n", called["n"] + 1)
try:
    # body 含 bullet（•）与中文，GBK 放不下 bullet
    m._push([("warn", "G2 候选池枯竭", "红线过严")], "warn", False)
    print("PUSH_OK called=%d errors=%s" % (called["n"], sys.stdout.errors),
          file=sys.stderr)
except UnicodeEncodeError as e:
    print("GBK_CRASH %s" % e, file=sys.stderr)
    sys.exit(3)
'''.replace("__HERE__", HERE.replace("\\", "\\\\"))
_r = subprocess.run([sys.executable, "-c", _probe], capture_output=True)
_err = _r.stderr.decode("utf-8", errors="replace")
check("B2a GBK strict 控制台下 _push 不抛 UnicodeEncodeError", _r.returncode == 0,
      _err[-300:])
check("B2b 告警真正走到 subprocess（不是 print 先崩）", "PUSH_OK called=1" in _err,
      _err[-300:])

# 另验证源码里确实有 reconfigure(errors='replace') 护栏（防后续被误删）
_src = open(os.path.join(HERE, "check_scorecard_health.py"), encoding="utf-8").read()
check("B2c 源码含 stdout/stderr reconfigure 护栏",
      "sys.stdout.reconfigure(errors=\"replace\")" in _src
      and "sys.stderr.reconfigure(errors=\"replace\")" in _src)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
