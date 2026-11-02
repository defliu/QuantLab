# coding: utf-8
"""运行态 TAG 核对回归（2026-10-30 立）。

钉住的判据：
  1. **只认日志 INIT 行**，不认文件 mtime / 不认 BUILD_TAG 出现在盘上文件里
     （--no-restart 落盘后「盘上 TAG = 新、运行中 TAG = 旧」是已知失真态）；
  2. 必须按「模型名.py」精确过滤 —— FormulaOutput 是各策略混写的，
     `..._G2_EXEC` 不能吃掉 `..._G2_EXEC_SBX`；
  3. 交易版路径 `D:\\国金证券QMT交易端` 一律拒绝，不进任何读取。
"""
import importlib.util
import os
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))

spec = importlib.util.spec_from_file_location("tagchk", os.path.join(HERE, "check_running_tag.py"))
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)

fails = []

# 固定日期：测试 fixture 写的是 20261030 的日志，不能依赖系统当天日期
D30 = "20261030"


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


def make_client(root, model, disk_tag_val, log_lines, date_str="20261030"):
    py = os.path.join(root, "python")
    lg = os.path.join(root, "userdata", "log")
    os.makedirs(py)
    os.makedirs(lg)
    body = '# coding=gbk\nBUILD_TAG = "%s"\n' % disk_tag_val
    with open(os.path.join(py, "%s.py" % model), "wb") as f:
        f.write(body.encode("gbk"))
    with open(os.path.join(lg, "XtClient_FormulaOutput_%s.log" % date_str), "w",
              encoding="utf-8") as f:
        f.write("\n".join(log_lines))
    return root


def init_line(model, tag, ts="2026-10-30 08:52:25"):
    # 照抄真实日志形状：`reqid = 0<客户端路径>\\python\\<模型>.py_NNN, output = ...`
    return ("%s,000 [INFO] [0x00001114] reqid = 0D:\\国金QMT交易端模拟\\python\\%s.py_00030011, "
            "output = [P16SIG][EXEC] INIT BUILD_TAG=%s"
            % (ts, model, tag))


# --- T1 盘上与运行一致 => OK ---
r1 = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_EXEC", "20261030-140212",
                 [init_line("STRATEGY_P16_G2_EXEC", "20261030-140212")])
res = T.check_one("STRATEGY_P16_G2_EXEC", r1, D30)
check("T1 盘上=运行 => OK", res["status"] == "OK" and res["disk"] == res["running"])

# --- T2 盘上比运行新（--no-restart 落盘未加载）=> STALE ---
r2 = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_EXEC", "20261030-180615",
                 [init_line("STRATEGY_P16_G2_EXEC", "20261030-140212")])
res = T.check_one("STRATEGY_P16_G2_EXEC", r2, D30)
check("T2 盘上新/运行旧 => STALE", res["status"] == "STALE")
check("T2 STALE 同时报出两个 TAG",
      res["disk"] == "20261030-180615" and res["running"] == "20261030-140212")
check("T2 STALE 提示 --no-restart 失真", "no-restart" in res["note"])

# --- T3 盘上有、运行中无 INIT => NOT_RUNNING（策略停着）---
r3 = make_client(tempfile.mkdtemp(), "STRATEGY_P16_V13_EXEC", "20261030-140213", [])
res = T.check_one("STRATEGY_P16_V13_EXEC", r3, D30)
check("T3 无 INIT => NOT_RUNNING", res["status"] == "NOT_RUNNING")
check("T3 盘上 TAG 仍报出", res["disk"] == "20261030-140213")

# --- T4 盘上产物不存在 => NO_DISK ---
empty = tempfile.mkdtemp()
os.makedirs(os.path.join(empty, "userdata", "log"))
res = T.check_one("STRATEGY_P16_G2_EXEC", empty, D30)
check("T4 盘上缺失 => NO_DISK", res["status"] == "NO_DISK")

# --- T5 日志串读：沙箱的 INIT 不能被 G2 认成自己的 ---
r5 = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_EXEC", "20261030-140212",
                 [init_line("STRATEGY_P16_G2_EXEC_SBX", "20261030-140219")])
res = T.check_one("STRATEGY_P16_G2_EXEC", r5, D30)
check("T5 只有沙箱 INIT => G2 判 NOT_RUNNING（不串读）", res["status"] == "NOT_RUNNING")

# 反过来：两个都在，各自取自己的
r5b = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_EXEC", "20261030-140212", [
    init_line("STRATEGY_P16_G2_EXEC", "20261030-140212"),
    init_line("STRATEGY_P16_G2_EXEC_SBX", "20261030-140219"),
])
check("T5 共存时 G2 取自己的 TAG",
      T.check_one("STRATEGY_P16_G2_EXEC", r5b, D30)["running"] == "20261030-140212")

# --- T6 多条 INIT（重启过）取最后一条 ---
r6 = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_EXEC", "20261030-140212", [
    init_line("STRATEGY_P16_G2_EXEC", "20261029-195335", "2026-10-30 08:52:25"),
    init_line("STRATEGY_P16_G2_EXEC", "20261030-140212", "2026-10-30 10:00:32"),
])
res = T.check_one("STRATEGY_P16_G2_EXEC", r6, D30)
check("T6 多次 INIT 取最新一条", res["status"] == "OK" and res["running"] == "20261030-140212")

# --- T7 交易版路径一律拒绝 ---
res = T.check_one("STRATEGY_P16_G2_EXEC", r"D:\国金证券QMT交易端", D30)
check("T7 交易版路径 => FORBIDDEN", res["status"] == "FORBIDDEN")
check("T7 交易版不产生 disk/running 读取",
      res.get("disk") is None and res.get("running") is None)

# --- T8 盘上加密形态 => ENCRYPTED（2026-11-01 语义变更，见下）---
# ★ 2026-11-01 变更：QMT 会把「人工在策略编辑器粘贴过的模型」存成 base64 密文
#   （P16_V13_RISK.py 实测即此形态），盘上根本没有 BUILD_TAG 字面量。旧实现一律判
#   NO_DISK ⇒ 主号唯一风控策略每天挂在「不一致」里。现改为 ENCRYPTED：
#   只核对「有没有在跑」，不与盘上比对，**不算不一致**。但若连运行态也取不到，
#   仍必须是 NOT_RUNNING（绝不因为读不到盘上就把结论放空）。
r8 = tempfile.mkdtemp()
os.makedirs(os.path.join(r8, "python"))
os.makedirs(os.path.join(r8, "userdata", "log"))
with open(os.path.join(r8, "python", "STRATEGY_P16_G2_EXEC.py"), "wb") as f:
    f.write(b"MiFBOecYoHXUplIeaO0x9mOQAbc2h99ZyZt19De1sIzJq6_o5pDLHTf10YE2HH1Cj9x9xKL8_CGqfg")
# 8a：密文 + 日志里有运行 TAG => ENCRYPTED，且报出运行 TAG
with open(os.path.join(r8, "userdata", "log", "XtClient_FormulaOutput_%s.log" % D30), "w",
          encoding="utf-8") as f:
    f.write(init_line("STRATEGY_P16_G2_EXEC", "20261030-140212"))
res = T.check_one("STRATEGY_P16_G2_EXEC", r8, D30)
check("T8a 盘上密文 + 运行中 => ENCRYPTED（不报 NO_DISK）", res["status"] == "ENCRYPTED")
check("T8a ENCRYPTED 仍报出运行 TAG", res["running"] == "20261030-140212")
# 8b：密文 + 日志里没有该模型 => 仍必须 NOT_RUNNING（不能因为读不到盘上就放过）
with open(os.path.join(r8, "userdata", "log", "XtClient_FormulaOutput_%s.log" % D30), "w",
          encoding="utf-8") as f:
    f.write("")
res = T.check_one("STRATEGY_P16_G2_EXEC", r8, D30)
check("T8b 盘上密文 + 未运行 => NOT_RUNNING（不伪造 OK）", res["status"] == "NOT_RUNNING")
# 8c：明文但缺 BUILD_TAG 字面量 => 仍是 NO_DISK（真缺陷，要报）
r8c = tempfile.mkdtemp()
os.makedirs(os.path.join(r8c, "python"))
os.makedirs(os.path.join(r8c, "userdata", "log"))
with open(os.path.join(r8c, "python", "STRATEGY_P16_G2_EXEC.py"), "wb") as f:
    f.write(b"# coding=gbk\ndef init(C):\n    pass\n")
res = T.check_one("STRATEGY_P16_G2_EXEC", r8c, D30)
check("T8c 明文缺 TAG => NO_DISK（真缺陷要报）", res["status"] == "NO_DISK")


# --- T9 INIT 打印成多行（TAG 在续行）=> 必须仍能取到 ---
# 审计 §2.5.5：旧实现用 `模型名.py in line` 只能命中首行，INIT 一旦多行就会误判 NOT_RUNNING。
r9 = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_EXEC", "20261030-140212", [
    "2026-10-30 08:52:25,515 [INFO] [0x00001114] reqid = 0D:\\国金QMT交易端模拟\\python\\"
    "STRATEGY_P16_G2_EXEC.py_00030011, output = [P16SIG][EXEC] INIT",
    "  BUILD_TAG=20261030-140212 account=67014907 dry_run=False",
])
res = T.check_one("STRATEGY_P16_G2_EXEC", r9, D30)
check("T9 多行 INIT 也能取到 TAG（续行归属）", res["status"] == "OK"
      and res["running"] == "20261030-140212")

# --- T10 续行不能串到别的模型 ---
r10 = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_EXEC", "20261030-140212", [
    "2026-10-30 08:52:25,594 [INFO] [0x00001114] reqid = 0D:\\国金QMT交易端模拟\\python\\"
    "STRATEGY_P16_V13_EXEC.py_00030013, output = [P16SIG][EXEC] INIT",
    "  BUILD_TAG=20261030-140213",
])
res = T.check_one("STRATEGY_P16_G2_EXEC", r10, D30)
check("T10 V13 的续行 INIT 不算 G2 的", res["status"] == "NOT_RUNNING")

# ============================================================
# 2026-11-01 扩充：覆盖全量在跑模型 + [BUILD] 续行形态
# ============================================================
# 背景：旧版 TARGETS 只有 3 个，漏了 SELFCONTAINED（沙箱在跑）与 P16_V13_RISK（主号在跑），
# 于是「全部一致」对它们根本没检查 —— 2026-11-01 据此把沙箱新产物误判成孤儿。
# 且这两个模型打印的是 `[P16G2I][BUILD] BUILD_TAG=` 续行，不是 `INIT BUILD_TAG=`，
# 只加 TARGETS 不改判据会天天误报 NOT_RUNNING。

# --- T11 TARGETS 必须覆盖全部在跑模型 ---
# ★ 2026-11-01 诚哥拍板：P16_V13_RISK 移出巡检（将从 QMT 撤下），故不在 required 里。
required = {"STRATEGY_P16_G2_EXEC", "STRATEGY_P16_V13_EXEC",
            "STRATEGY_P16_G2_SELFCONTAINED", "STRATEGY_P16_G2_EXEC_SBX"}
listed = set(m for m, _ in T.TARGETS)
check("T11 TARGETS 覆盖 4 个在跑模型", required <= listed,
      "缺: %s" % sorted(required - listed))
check("T11 每个 TARGETS 模型都有 MODEL_META 登记",
      all(m in T.MODEL_META for m, _ in T.TARGETS),
      "缺: %s" % [m for m, _ in T.TARGETS if m not in T.MODEL_META])
check("T11 P16_V13_RISK 已移出 TARGETS（已拍板撤下）",
      "P16_V13_RISK" not in listed)
check("T11 P16_V13_RISK 在 IGNORED_MODELS 里（反向扫描不刷屏）",
      "P16_V13_RISK" in T.IGNORED_MODELS)

# --- T12 [BUILD] 续行形态（自闭环/风控实际打印形状）---
# 真实形状：上一行是 reqid 行 + `[P16G2I][WARN] ...`，下一行裸写 `[P16G2I][BUILD] BUILD_TAG=...`
r12 = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_SELFCONTAINED", "20261101-211006", [
    "2026-11-01 20:53:52,658 [INFO] [0x000031d4] reqid = 0D:\\QMT交易端模拟\\python\\"
    "STRATEGY_P16_G2_SELFCONTAINED.py_0003007, output = [P16G2I][WARN] G2_CODES 白名单为空",
    "[P16G2I][BUILD] BUILD_TAG=20261101-211006 account=67014907 mode=自闭环信号内产(零文件)",
    "[P16G2I][INIT] date=20261101 passive=True last_seq=0 pending=0 positions=0",
], date_str="20261101")
res = T.check_one("STRATEGY_P16_G2_SELFCONTAINED", r12, "20261101")
check("T12 [BUILD] 续行形态能取到 TAG（不误判 NOT_RUNNING）",
      res["status"] == "OK" and res["running"] == "20261101-211006")

# --- T13 running_mode 能读到 passive / dry_run ---
mode = T.running_mode(r12, "STRATEGY_P16_G2_SELFCONTAINED", "20261101")
check("T13 读到 passive=True", mode["passive"] is True)
r13b = make_client(tempfile.mkdtemp(), "STRATEGY_P16_G2_EXEC_SBX", "20261030-180616", [
    "2026-11-01 20:53:52,658 [INFO] [0x000031d4] reqid = 0D:\\QMT交易端模拟\\python\\"
    "STRATEGY_P16_G2_EXEC_SBX.py_0003008, output = [P16SIG][EXEC] INIT BUILD_TAG=20261030-180616 "
    "account=70180771 dry_run=True url=http://127.0.0.1:58610/signal/g2sbx capital=20000",
    "[P16SIG][EXEC] MODE=DRY_RUN 只打日志不下单",
], date_str="20261101")
check("T13 读到 dry_run=True", T.running_mode(r13b, "STRATEGY_P16_G2_EXEC_SBX", "20261101")["dry_run"] is True)

# --- T14 反向扫描：日志里出现但未登记的模型必须能被识别（防漏检复发）---
# inventory() 只扫 TARGETS 里的真实目录，这里直接测 UNLISTED 逻辑用的正则
check("T14 未登记模型能被 MODEL_RE 识别",
      bool(T.MODEL_RE.search("reqid = 0D:\\QMT\\python\\STRATEGY_NEW_THING.py_0003009, output = x")))
# 反向扫描的核心保证：MODEL_RE 抽出的模型名与 TARGETS 做差集即可发现漏登记
probe_log = [
    "reqid = 0D:\\QMT\\python\\STRATEGY_P16_G2_EXEC.py_0003007, output = x",
    "reqid = 0D:\\QMT\\python\\STRATEGY_NEW_THING.py_0003009, output = x",
]
found = set()
for ln in probe_log:
    m = T.MODEL_RE.search(ln)
    if m:
        found.add(m.group(1))
unlisted = found - set(m for m, _ in T.TARGETS)
check("T14 差集能揪出未登记模型", unlisted == {"STRATEGY_NEW_THING"}, str(unlisted))
# T14b：IGNORED_MODELS 里的模型不出现在 unlisted（已拍板撤下的不刷屏）
found2 = set()
for ln in ["reqid = 0D:\\QMT\\python\\P16_V13_RISK.py_0003008, output = x",
           "reqid = 0D:\\QMT\\python\\STRATEGY_NEW_THING.py_0003009, output = x"]:
    m = T.MODEL_RE.search(ln)
    if m:
        found2.add(m.group(1))
unlisted2 = found2 - set(m for m, _ in T.TARGETS) - T.IGNORED_MODELS
check("T14b IGNORED_MODELS 不报 UNLISTED", unlisted2 == {"STRATEGY_NEW_THING"}, str(unlisted2))

# ============================================================
# T16 持仓自报解析（2026-11-02 立）
# 背景：xtquant 在 QMT 2.1.33 已死，外部 reconcile/sync_deals 全失败。执行壳内置侧
# 每轮打 `POS <code> vol= can= cost=`，盘后报告靠 latest_positions() 解析回来。
# 关键语义：**查询失败 ≠ 空仓**（AGENTS 红线），故 POS-ERR 与 POS n=0 必须区分。
# ============================================================
D02 = "20261102"


def make_pos_client(log_lines):
    root = tempfile.mkdtemp()
    lg = os.path.join(root, "userdata", "log")
    os.makedirs(lg)
    with open(os.path.join(lg, "XtClient_FormulaOutput_%s.log" % D02), "w",
              encoding="utf-8") as f:
        f.write("\n".join(log_lines))
    return root


def _pos_line(payload, ts="2026-11-02 09:30:00,000"):
    """带 reqid 的 POS 首行（真实日志形状）。"""
    return ("%s [INFO] [0x1] reqid = 0D:\\QMT\\python\\STRATEGY_P16_G2_EXEC.py_0003007, "
            "output = [P16SIG][EXEC] %s" % (ts, payload))


# 16a 多票快照：一票一行，续行无时间戳
r16 = make_pos_client([
    _pos_line("POS 603529.SH vol=800 can=800 cost=19.2662"),
    "[P16SIG][EXEC] POS 300223.SZ vol=100 can=100 cost=113.8300",
])
pos, meta = T.latest_positions(r16, D02)
check("T16a 解析出 2 只", meta["n"] == 2 and meta["found"], str(meta))
check("T16a 字段正确",
      pos.get("603529.SH", {}).get("vol") == 800 and pos.get("300223.SZ", {}).get("cost") == 113.83,
      str(pos))

# 16b 多次自报取最后一次（后面的 n=0 覆盖前面的持仓）
r16b = make_pos_client([
    _pos_line("POS 603529.SH vol=800 can=800 cost=19.2662"),
    _pos_line("POS n=0 -", ts="2026-11-02 15:05:00,000"),
])
pos, meta = T.latest_positions(r16b, D02)
check("T16b 取最后一次快照（清仓后 n=0）", meta["n"] == 0 and pos == {}, str(meta))

# 16c 查询失败：POS-ERR 必须留痕，且不能报成「空仓」
r16c = make_pos_client([
    _pos_line("POS-ERR query RuntimeError: qmt boom", ts="2026-11-02 09:30:00,000"),
])
pos, meta = T.latest_positions(r16c, D02)
check("T16c 查询失败留痕", "qmt boom" in meta["err"], str(meta))
check("T16c 查询失败不当空仓（found=False）", meta["found"] is False, str(meta))

# 16d 无 POS 行（旧版执行壳）：found=False 且 err 空，调用方据此提示「请查客户端」
r16d = make_pos_client([_pos_line("INIT BUILD_TAG=20261030-180615 account=67014907")])
pos, meta = T.latest_positions(r16d, D02)
check("T16d 无 POS 行 => found=False", meta["found"] is False and meta["err"] == "", str(meta))

# 16e 日志文件不存在：不抛异常，返回空 + found=False
pos, meta = T.latest_positions(tempfile.mkdtemp(), D02)
check("T16e 日志缺失不抛异常", pos == {} and meta["found"] is False, str(meta))


# --- T17 持仓存档 payload 语义（2026-11-02）---
# 红线：没有 POS 自报时必须 found=False 且 models 为空，**不能写成一个空持仓**，
# 否则下游会把「查不到」当「空仓」（AGENTS「账号不可读 ≠ 空仓」）。
_p_empty = T.positions_payload("20261102", {})
check("T17a 无 POS => found=False", _p_empty["found"] is False)
check("T17a 无 POS => models 为空字典", _p_empty["models"] == {})
check("T17a payload 带 date/source/generated_at",
      _p_empty["date"] == "20261102" and "POS" in _p_empty["source"]
      and bool(_p_empty["generated_at"]))

_p_ok = T.positions_payload("20261102", {
    "STRATEGY_P16_G2_EXEC": {"n": 1, "ts": "2026-11-02 14:57:30",
                             "positions": {"603986.SH": {"vol": 100, "can": 100, "cost": 259.19}}},
})
check("T17b 有 POS => found=True", _p_ok["found"] is True)
check("T17b 持仓原样保留",
      _p_ok["models"]["STRATEGY_P16_G2_EXEC"]["positions"]["603986.SH"]["vol"] == 100)
check("T17c None 不崩（默认 {}）", T.positions_payload("20261102", None)["models"] == {})

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
