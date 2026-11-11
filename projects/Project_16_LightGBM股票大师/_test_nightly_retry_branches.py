"""ASCII-only branch-matrix harness for qmt_nightly_retry.ps1 (2026-10-29).

Why: the retry script's PASS branch had never actually run -- the broker login
outage means every real invocation so far took the WAIT path. A false PASS / lost
mark / card storm would only show up on the first real recovery night, i.e. at the
worst possible moment. This harness runs the REAL script against redirected paths
so every branch (PASS / ATTENTION / dry-run / stale report / SKIP / FAIL / WAIT /
wake-card / guards) executes offline with stubs.

Isolation: every path constant in a temp copy is rewritten to a fresh temp dir, so
production marks, counters, latest.json and the feishu pusher are never touched.
The stub pusher records cards to <tmp>/cards.jsonl instead of pushing.

2026-10-29 additions: C17-C22 cover the daytime band (15:15-20:00, added so a broker
login that recovers during the day gets its PASS the same evening instead of at
21:10) and the graded FAIL-card causes (deploy=拒绝（交易时段） must not send the
reader to "check the product / model registration").

Run: <venv python> _test_nightly_retry_branches.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "qmt_nightly_retry.ps1")
PYEXE = sys.executable

fails = []


def check(name, cond):
    print(("  OK   " + name) if cond else ("  FAIL " + name))
    if not cond:
        fails.append(name)


PROBE_STUB = r'''
import os, sys
d = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(d, "probe_calls.txt"), "a", encoding="utf-8") as f:
    f.write("call\n")
print("LOGGED=%s EXIT=%s NODE=1.2.3.4:56001 TCP=1 STATE=%s" % (
    os.environ.get("QMT_TEST_LOGGED", "0"),
    os.environ.get("QMT_TEST_EXIT", "2"),
    os.environ.get("QMT_TEST_STATE", "stub-state")))
sys.exit(0)
'''

PUSHER_STUB = r'''
import json, os, sys
d = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
def val(flag, default=""):
    return argv[argv.index(flag) + 1] if flag in argv else default
body = ""
bf = val("--body-file")
if bf and os.path.isfile(bf):
    body = open(bf, encoding="utf-8").read()
with open(os.path.join(d, "cards.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps({"title": val("--title"), "level": val("--level"),
                        "body": body}) + "\n")
print("stub-push-ok")
'''

# scenario -> what the stub "nightly loop" leaves behind in latest.json
NIGHTLY_STUB = r'''
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rep = Join-Path $dir "results\qmt_nightly"
New-Item -ItemType Directory -Force -Path $rep | Out-Null
Add-Content -Path (Join-Path $dir "nightly_calls.txt") -Value "call" -Encoding UTF8
$sc = $env:QMT_TEST_SCENARIO
$json = $null
$stale = $false
switch ($sc) {
    "pass_ok"       { $json = '{"ts":"stub","verdict":"OK","deploy":{"result":"PASS","tag":"TAGOK","dry_run":false}}' }
    "pass_attention"{ $json = '{"ts":"stub","verdict":"ATTENTION","deploy":{"result":"PASS","tag":"TAGATT","dry_run":false}}' }
    "pass_dryrun"   { $json = '{"ts":"stub","verdict":"OK","deploy":{"result":"PASS","tag":"TAGDRY","dry_run":true}}' }
    "stale_pass"    { $json = '{"ts":"stub","verdict":"OK","deploy":{"result":"PASS","tag":"TAGSTALE","dry_run":false}}'; $stale = $true }
    "fail_report"   { $json = '{"ts":"stub","verdict":"FAIL","deploy":{"result":"FAIL（未出 BUILD_TAG）","tag":"","dry_run":false}}' }
    "gate_reject"   { $json = '{"ts":"stub","verdict":"OK","deploy":{"result":"拒绝（交易时段）","tag":"","dry_run":false}}' }
    default         { }
}
if ($json) {
    $p = Join-Path $rep "latest.json"
    [IO.File]::WriteAllText($p, $json, (New-Object Text.UTF8Encoding($false)))
    if ($stale) { (Get-Item $p).LastWriteTime = (Get-Date).AddHours(-2) }
}
exit ([int]($env:QMT_TEST_RC))
'''


def build_env(tmp, logged=None, exit_code=None, state=None, scenario=None,
              rc=0, hhmm=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if logged is not None:
        env["QMT_TEST_LOGGED"] = str(logged)
    if exit_code is not None:
        env["QMT_TEST_EXIT"] = str(exit_code)
    if state is not None:
        env["QMT_TEST_STATE"] = state
    if scenario is not None:
        env["QMT_TEST_SCENARIO"] = scenario
    env["QMT_TEST_RC"] = str(rc)
    # 2026-11-11：默认固定在夜间槽 02:00。原来缺省用墙钟时间，导致同一套用例在
    # 16:29 跑时落到日间槽（写 day counter 而不是 night counter），C1「attempts=1」
    # 假失败。显式传 hhmm 的用例不受影响（仍各自钉自己的时段）。
    env["QMT_TEST_HHMM"] = hhmm or "0200"
    return env


def new_case(sandbox=None):
    """Fresh temp tree with the real script (paths redirected) + stubs.

    sandbox: 覆盖 `$sandbox` 的取值。默认用 temp 下的 fake_client（= 非沙箱 ⇒ 时段闸生效，
    用来钉住「非沙箱仍被拦」这条分支）；传生产沙箱路径 D:\QMT交易端模拟 则用来钉住
    「沙箱免时段闸」（2026-10-29 起）。stub 化的是 probe/nightly，所以永远不会碰真客户端。
    """
    tmp = os.path.join(tempfile.mkdtemp(prefix="qn_retry_"), "proj")
    os.makedirs(os.path.join(tmp, "data", "schedules"))
    os.makedirs(os.path.join(tmp, "results", "qmt_nightly"))
    src = open(SRC, encoding="utf-8-sig").read()
    subs = [
        (r"^\$dir\s*=.*$", '$dir      = "%s"' % tmp.replace("\\", "/")),
        (r"^\$sandbox\s*=.*$",
         '$sandbox  = "%s"' % (sandbox if sandbox else "%s/fake_client" % tmp.replace("\\", "/")).replace("\\", "/")),
        (r"^\$probe\s*=.*$", '$probe    = "%s/probe_stub.py"' % tmp.replace("\\", "/")),
        (r"^\$nightly\s*=.*$", '$nightly  = "%s/nightly_stub.ps1"' % tmp.replace("\\", "/")),
        (r"^\$py\s*=.*$", '$py = "%s"' % PYEXE.replace("\\", "/")),
        (r'^\$hhmm = Get-Date -Format "HHmm"$',
         '$hhmm = $(if ($env:QMT_TEST_HHMM) { $env:QMT_TEST_HHMM } '
         'else { Get-Date -Format "HHmm" })'),
    ]
    for pat, rep in subs:
        src, n = re.subn(pat, rep, src, count=1, flags=re.M)
        if n != 1:
            raise AssertionError("production script drifted, pattern not found: " + pat)
    script = os.path.join(tmp, "qmt_nightly_retry.ps1")
    with open(script, "w", encoding="utf-8-sig") as f:   # keep BOM, PS 5.1 needs it
        f.write(src)
    with open(os.path.join(tmp, "probe_stub.py"), "w", encoding="utf-8") as f:
        f.write(PROBE_STUB)
    with open(os.path.join(tmp, "push_alert_card.py"), "w", encoding="utf-8") as f:
        f.write(PUSHER_STUB)
    with open(os.path.join(tmp, "nightly_stub.ps1"), "w", encoding="utf-8-sig") as f:
        # BOM 必须带上：stub 里的 latest.json 字面量含中文（deploy.result「拒绝（交易时段）」），
        # PS 5.1 读无 BOM 的 .ps1 按 GBK 解 → 中文变乱码 → 被测脚本的 switch 匹配不到，
        # 测的就不是生产行为而是编码问题了。
        f.write(NIGHTLY_STUB)
    return tmp, script


def seed_report(tmp, text, age_hours=2.0):
    """Pre-place results/qmt_nightly/latest.json (the reuse guard reads it BEFORE
    the probe, so the nightly stub never runs on that path -- the fixture has to be
    planted directly)."""
    p = os.path.join(tmp, "results", "qmt_nightly", "latest.json")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    ts = time.time() - age_hours * 3600
    os.utime(p, (ts, ts))
    return p


def seed_day_counter(tmp, n):
    p = os.path.join(tmp, "data", "schedules",
                    "qmt_nightly_retry_day_%s.txt" % time.strftime("%Y%m%d"))
    open(p, "w", encoding="utf-8").write(str(n))
    return p


def seed_yesterday_mark(tmp):
    """昨晚那一轮（21:30-23:59 之间）成功时，PASS 标记落在**昨天**的名字下。"""
    yday = time.strftime("%Y%m%d", time.localtime(time.time() - 86400))
    p = os.path.join(tmp, "data", "schedules", "qmt_nightly_pass_%s.mark" % yday)
    open(p, "w", encoding="utf-8").write("seeded last-night PASS")
    return p


class Case(object):
    def __init__(self, tmp):
        self.tmp = tmp

    def path(self, *p):
        return os.path.join(self.tmp, *p)

    def cards(self):
        fp = self.path("cards.jsonl")
        if not os.path.isfile(fp):
            return []
        return [json.loads(l) for l in open(fp, encoding="utf-8").read().splitlines() if l.strip()]

    def log(self):
        fp = self.path("data", "schedules", "qmt_nightly_retry.log")
        return open(fp, encoding="utf-8").read() if os.path.isfile(fp) else ""

    def marks(self):
        d = self.path("data", "schedules")
        return sorted(x for x in os.listdir(d) if x.endswith(".mark"))

    def probe_called(self):
        return os.path.isfile(self.path("probe_calls.txt"))

    def nightly_called(self):
        return os.path.isfile(self.path("nightly_calls.txt"))

    def attempts(self):
        d = self.path("data", "schedules")
        for x in os.listdir(d):
            if x.startswith("qmt_nightly_retry_attempts_"):
                return open(os.path.join(d, x), encoding="utf-8-sig").read().strip()
        return None

    def day_attempts(self):
        d = self.path("data", "schedules")
        for x in os.listdir(d):
            if x.startswith("qmt_nightly_retry_day_"):
                return open(os.path.join(d, x), encoding="utf-8-sig").read().strip()
        return None


def run(script, env, tmp):
    r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", script], env=env, capture_output=True,
                       encoding="utf-8", errors="replace", timeout=180)
    return Case(tmp), r.returncode


print("== branch matrix: qmt_nightly_retry.ps1 ==")

# --- C1 first-ever-executed PASS branch ------------------------------------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok"), tmp)
check("C1 PASS: exit 0", rc == 0)
check("C1 PASS: daily mark written", c.marks() == [x for x in c.marks()
      if "qmt_nightly_pass_" in x])
mk = [x for x in c.marks() if "qmt_nightly_pass_" in x]
mk_body = open(c.path("data", "schedules", mk[0]), encoding="utf-8-sig").read() if mk else ""
check("C1 PASS: mark carries BUILD_TAG TAGOK", "TAGOK" in mk_body)
check("C1 PASS: exactly 1 info card", len(c.cards()) == 1 and c.cards()[0]["level"] == "info")
check("C1 PASS: card body carries TAGOK", "TAGOK" in c.cards()[0]["body"])
check("C1 PASS: attempts counter = 1", c.attempts() == "1")

# --- C2 verdict=ATTENTION must still count as PASS --------------------------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_attention"), tmp)
check("C2 ATTENTION: still PASS (mark written)", any("qmt_nightly_pass_" in x for x in c.marks()))
check("C2 ATTENTION: card mentions ATTENTION",
      len(c.cards()) == 1 and "ATTENTION" in c.cards()[0]["body"])

# --- C3 fresh dry-run PASS must NOT be taken --------------------------------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_dryrun"), tmp)
check("C3 dry-run: no mark", not any("qmt_nightly_pass_" in x for x in c.marks()))
check("C3 dry-run: not silently success (rc!=0)", rc != 0)
check("C3 dry-run: error card (FAIL branch)",
      len(c.cards()) == 1 and c.cards()[0]["level"] == "error")

# --- C4 stale latest.json (loop crashed, no report this round) --------------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="stale_pass"), tmp)
check("C4 stale report: no mark", not any("qmt_nightly_pass_" in x for x in c.marks()))
check("C4 stale report: no card (SKIP, not FAIL)", len(c.cards()) == 0)
check("C4 stale report: exit 0", rc == 0)

# --- C5 nightly wrote nothing at all ---------------------------------------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="none"), tmp)
check("C5 no report at all: no card, no mark", len(c.cards()) == 0
      and not any("qmt_nightly_pass_" in x for x in c.marks()))

# --- C6 genuine FAIL report -------------------------------------------------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="fail_report", rc=4), tmp)
check("C6 FAIL: exit 1", rc == 1)
check("C6 FAIL: error card", len(c.cards()) == 1 and c.cards()[0]["level"] == "error")
check("C6 FAIL: no mark", not any("qmt_nightly_pass_" in x for x in c.marks()))
# 分级结论：deploy=FAIL（未出 BUILD_TAG）应当指向「模型未注册 / 明文不加载」，
# 而不是把 4 类故障一律写成同一句话（同一条规则在收口卡上已落地）。
check("C6 FAIL(未出 TAG): card points at model registration",
      "模型未注册" in c.cards()[0]["body"])
check("C6 FAIL(未出 TAG): card must not blame the trading-hours gate",
      "交易时段闸" not in c.cards()[0]["body"])

# --- C7 WAIT outside the wake window: zero cards ----------------------------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=0, exit_code=2, hhmm="0145"), tmp)
check("C7 WAIT 01:45: no card, no mark, exit 0",
      len(c.cards()) == 0 and not c.marks() and rc == 0)
check("C7 WAIT: loop NOT invoked", not c.nightly_called())
check("C7 WAIT: attempts not counted", c.attempts() is None)

# --- C8/C9 wake card at window close + daily dedupe -------------------------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=0, exit_code=2, hhmm="0835",
                         state="TCP open, counter silent 120s"), tmp)
check("C8 wake 08:35: one warn card", len(c.cards()) == 1 and c.cards()[0]["level"] == "warn")
check("C8 wake: body cites the single login node",
      "180.169.107.19" in c.cards()[0]["body"])
check("C8 wake: dedupe mark created",
      any("qmt_retry_wakecard_" in x for x in c.marks()))
c, rc = run(s, build_env(tmp, logged=0, exit_code=2, hhmm="0845"), tmp)
check("C9 wake 08:45 same day: no second card", len(c.cards()) == 1)

# --- C10 EXIT=4 wake card must be blamed locally, not on the broker ---------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=0, exit_code=4, hhmm="0840",
                         state="client process not running"), tmp)
check("C10 wake EXIT=4: warn card", len(c.cards()) == 1 and c.cards()[0]["level"] == "warn")
b = c.cards()[0]["body"] if c.cards() else ""
check("C10 wake EXIT=4: body says EXIT=4", "EXIT=4" in b)
check("C10 wake EXIT=4: body must not claim the broker node", "180.169.107.19" not in b)

# --- C11 intraday time gate still blocks a NON-sandbox target ---------------
# 2026-10-29 起沙箱免闸，所以这条钉的是「目标不是沙箱时闸必须还在」这一半；
# 沙箱那一半见 C23/C24。
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok", hhmm="1000"), tmp)
check("C11 non-sandbox target 10:00: probe and loop never invoked",
      not c.probe_called() and not c.nightly_called() and rc == 0)
check("C11 non-sandbox target: log names the trading-hours gate", "时段闸" in c.log())

# --- C12 already PASSed today: fully silent --------------------------------
tmp, s = new_case()
today = time.strftime("%Y%m%d")
open(s.replace("qmt_nightly_retry.ps1", "data\\schedules\\qmt_nightly_pass_%s.mark" % today),
     "w", encoding="utf-8").write("earlier")
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok"), tmp)
check("C12 daily mark present: silent exit, nothing runs",
      not c.probe_called() and not c.nightly_called() and len(c.cards()) == 0 and rc == 0)

# --- C13 kill switch --------------------------------------------------------
tmp, s = new_case()
open(os.path.join(tmp, "data", "schedules", "qmt_retry_off"), "w").write("1")
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok"), tmp)
check("C13 off switch: nothing runs", not c.probe_called() and len(c.cards()) == 0 and rc == 0)

# --- C14 6-attempt cap ------------------------------------------------------
tmp, s = new_case()
open(os.path.join(tmp, "data", "schedules",
                  "qmt_nightly_retry_attempts_%s.txt" % today), "w", encoding="utf-8").write("6")
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok"), tmp)
check("C14 cap 6: loop not invoked, error card", not c.nightly_called()
      and len(c.cards()) == 1 and c.cards()[0]["level"] == "error")
check("C14 cap 6: counter unchanged", c.attempts() == "6")

# --- C15 reuse a recent real PASS instead of restarting the client ----------
tmp, s = new_case()
seed_report(tmp, '{"ts":"seed","verdict":"OK","deploy":{"result":"PASS","tag":"TAGSEED","dry_run":false}}')
c, rc = run(s, build_env(tmp, logged=0, exit_code=2), tmp)
check("C15 reuse: mark written, info card, loop skipped",
      any("qmt_nightly_pass_" in x for x in c.marks()) and len(c.cards()) == 1
      and c.cards()[0]["level"] == "info" and not c.nightly_called())
check("C15 reuse: mark carries the seeded TAG", "TAGSEED" in
      open([os.path.join(tmp, "data", "schedules", x) for x in c.marks()
            if "qmt_nightly_pass_" in x][0], encoding="utf-8-sig").read())
check("C15 reuse: probe skipped (guard 0 fires first)", not c.probe_called())

# --- C16 a recent REHEARSAL PASS must not be reused -------------------------
tmp, s = new_case()
seed_report(tmp, '{"ts":"seed","verdict":"OK","deploy":{"result":"PASS","tag":"TAGDRYSEED","dry_run":true}}')
c, rc = run(s, build_env(tmp, logged=0, exit_code=2, hhmm="0145"), tmp)
check("C16 rehearsal report not reused: no mark",
      not any("qmt_nightly_pass_" in x for x in c.marks()))
check("C16 rehearsal: falls through to WAIT (probe ran, loop skipped, no card)",
      c.probe_called() and not c.nightly_called() and len(c.cards()) == 0)

# --- C17 daytime slot (15:20) actually deploys when nothing succeeded ----------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok", hhmm="1520"), tmp)
check("C17 day slot: loop invoked, exit 0", c.nightly_called() and rc == 0)
check("C17 day slot: PASS mark written", any("qmt_nightly_pass_" in x for x in c.marks()))
check("C17 day slot: DAY counter = 1", c.day_attempts() == "1")
check("C17 day slot: NIGHT counter untouched", c.attempts() is None)
check("C17 day slot: card says 日间槽", len(c.cards()) == 1 and "日间" in c.cards()[0]["body"])

# --- C18 a stale yesterday PASS mark must NOT block the daytime slot -----------
# Guard ① was rejected at design time: the mark filename only records WHICH DAY wrote it,
# not whether last night actually succeeded. Yesterday 16:xx manual PASS + last night real
# FAIL is exactly the case the daytime band exists to cover, so the truth source is the
# latest real closed-loop report, not the mark file.
tmp, s = new_case()
seed_yesterday_mark(tmp)
seed_report(tmp, '{"ts":"seed","verdict":"FAIL","deploy":{"result":"FAIL（未出 BUILD_TAG）","tag":"","dry_run":false}}',
            age_hours=7.0)
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok", hhmm="1520"), tmp)
check("C18 stale yesterday mark + FAIL report: day slot still RUNS",
      c.nightly_called() and rc == 0)
check("C18 stale yesterday mark: no 'last night PASS' guard in the log",
      "昨晚已 PASS" not in c.log())
check("C18 day slot burns the DAY counter only", c.day_attempts() == "1" and c.attempts() is None)

# --- C19 a real PASS report within 24h also blocks the daytime slot -------------
tmp, s = new_case()
seed_report(tmp, '{"ts":"seed","verdict":"OK","deploy":{"result":"PASS","tag":"TAG6H","dry_run":false}}',
            age_hours=6.0)
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok", hhmm="1545"), tmp)
check("C19 day slot + PASS 6h ago: loop skipped (>4h so guard 0 did not fire)",
      not c.nightly_called() and rc == 0 and len(c.cards()) == 0)
check("C19 day slot: no day counter burned", c.day_attempts() is None)
# same report at a NIGHT slot must still run (night retries even after a success)
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok", hhmm="0200"), tmp)
check("C19 night slot ignores the 24h rule: loop invoked", c.nightly_called())

# --- C20 daytime budget is 2/day and independent of the night cap --------------
tmp, s = new_case()
seed_day_counter(tmp, 2)
open(os.path.join(tmp, "data", "schedules",
                  "qmt_nightly_retry_attempts_%s.txt" % today), "w", encoding="utf-8").write("0")
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok", hhmm="1515"), tmp)
check("C20 day budget spent: loop skipped, no card", not c.nightly_called()
      and len(c.cards()) == 0 and rc == 0)
check("C20 day budget: night counter not incremented", c.attempts() == "0")

# --- C21 a burned night cap must not silence the daytime slot ------------------
tmp, s = new_case()
open(os.path.join(tmp, "data", "schedules",
                  "qmt_nightly_retry_attempts_%s.txt" % today), "w", encoding="utf-8").write("6")
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok", hhmm="0200"), tmp)
check("C21 night cap 6 hits before the daytime band: loop skipped + error card",
      not c.nightly_called() and len(c.cards()) == 1)

# --- C22 graded FAIL cause: trading-hours rejection is NOT a product bug -------
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="gate_reject", rc=2, hhmm="0845"), tmp)
check("C22 gate-reject: exit 1 + error card", rc == 1 and len(c.cards()) == 1
      and c.cards()[0]["level"] == "error")
b22 = c.cards()[0]["body"] if c.cards() else ""
check("C22 gate-reject: card explains the rc=2 ambiguity", "rc=2" in b22 and "classify_deploy_rc" in b22)
check("C22 gate-reject: card must NOT send reader to check sandbox path",
      "请核对" not in b22 or "别去核对" in b22)
check("C22 gate-reject: card must NOT send reader to product/model registration",
      "模型未注册" not in b22)
check("C22 gate-reject: no PASS mark", not any("qmt_nightly_pass_" in x for x in c.marks()))

# --- C23 the production sandbox path is EXEMPT from the trading-hours gate -----
# 交易日 10:00（老闸的窗口内）也必须能部署：沙箱策略 passive 空转、无真钱、无盘中证据要保。
SANDBOX = r"D:\QMT交易端模拟"
tmp, s = new_case(sandbox=SANDBOX)
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="pass_ok", hhmm="1000"), tmp)
check("C23 sandbox 10:00: loop actually runs (gate exempt)", c.nightly_called() and rc == 0)
check("C23 sandbox 10:00: no trading-hours skip in the log", "时段闸" not in c.log())
check("C23 sandbox 10:00: day counter used, night counter untouched",
      c.day_attempts() == "1" and c.attempts() is None)

# --- C24 sandbox + not logged at 10:00 must WAIT, not be gated out -------------
tmp, s = new_case(sandbox=SANDBOX)
c, rc = run(s, build_env(tmp, logged=0, exit_code=2, hhmm="1000"), tmp)
check("C24 sandbox 10:00 not logged: WAIT (no deploy, no card)",
      not c.nightly_called() and len(c.cards()) == 0 and rc == 0)
check("C24 sandbox 10:00 not logged: WAIT is attributed to login, not to the gate",
      "WAIT" in c.log() and "时段闸" not in c.log())

# --- C25 same FAIL cause on a later slot must NOT push a second card -----------
# 2026-11-11 00:00~01:00 实测：--build-arg 拼错 → rc=2 被旧 classify 误标
# 「拒绝（交易时段）」，同一原因每 15 分钟连推 5 张 error 卡。脚本层按 deploy.result
# 落当日 mark，同因第二次（QMT_TEST_HHMM 不同、attempts 递增）只记日志不推卡。
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="gate_reject", rc=2, hhmm="0000"), tmp)
check("C25 first FAIL: 1 error card", rc == 1 and len(c.cards()) == 1
      and c.cards()[0]["level"] == "error")
check("C25 first FAIL: card says this cause is pushed once today", "本原因今日只推这一张" in c.cards()[0]["body"])
c2, rc2 = run(s, build_env(tmp, logged=1, exit_code=0, scenario="gate_reject", rc=2, hhmm="0015"), tmp)
check("C25 same cause 2nd slot: still exit 1 but NO new card", rc2 == 1 and len(c2.cards()) == 1)
check("C25 same cause 2nd slot: log records the skip", "同一失败原因当日已推卡" in c2.log())
# 同一天换成另一种失败原因，仍应推一张（真故障不能被同因去重吞掉）
tmp, s = new_case()
c, rc = run(s, build_env(tmp, logged=1, exit_code=0, scenario="gate_reject", rc=2, hhmm="0000"), tmp)
c2, rc2 = run(s, build_env(tmp, logged=1, exit_code=0, scenario="fail_report", rc=4, hhmm="0015"), tmp)
check("C26 different FAIL cause: still pushes a 2nd card", rc2 == 1 and len(c2.cards()) == 2)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
