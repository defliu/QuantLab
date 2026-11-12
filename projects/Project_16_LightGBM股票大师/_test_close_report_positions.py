# coding=utf-8
"""盘后报告「各策略持仓」口径修正回归（2026-11-04）。

钉住四类问题：
  1. 执行壳 POS 自报是**账户级**（G2/V1.3 共用 67014907），不能按模型重复冠名；
     报告须按账号分组、每账号只报一次，沙箱独立一组（70180771）。
  2. vol=0 清仓残留行不算持仓；主号有效 4 只、沙箱 3 只。
  3. 各策略账本净持仓（G2 2 只 / V1.3 2 只）单列，沙箱票不被主号账本套标。
  4. V1.3 hub 账本当日行数的日期格式（YYYY-MM-DD vs YYYYMMDD）必须归一；
     陈旧对账产物里 vol=0 的孤儿假阳性不再计入 issues。

纯离线：临时目录 + monkeypatch，不推卡、不写真实账本。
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


TC = load("tc_pos", "check_running_tag.py")
CL = load("cl_pos", "p16_close_report.py")

# ---------- P1 ledger_holdings：两种列序 + 净额 ----------
tmp = tempfile.mkdtemp()
g2_csv = os.path.join(tmp, "g2.csv")
with io.open(g2_csv, "w", encoding="utf-8-sig", newline="") as f:
    f.write("time,account_id,code,side,vol,price,order_id,remark,reason\n")
    f.write("2026-10-30 10:10:11,67014907,603529.SH,BUY,300,19.26,,x,b\n")
    f.write("2026-10-30 10:10:11,67014907,603529.SH,BUY,500,19.27,,x,b\n")
    f.write("2026-10-30 10:10:11,67014907,300223.SZ,BUY,100,113.83,,x,b\n")
    f.write("2026-11-04 09:58:41,67014907,300223.SZ,SELL,100,102.91,,x,stop_backfill\n")
    f.write("2026-11-02 09:50:00,67014907,603986.SH,BUY,100,258.95,,x,b\n")
g2h = TC.ledger_holdings(g2_csv)
check("P1 G2 账本净持仓 = 2 只", g2h == {"603529.SH": 800, "603986.SH": 100}, str(g2h))
check("P1 清仓票 300223.SZ 净额归零不出现", "300223.SZ" not in g2h)

v13_csv = os.path.join(tmp, "v13.csv")
with io.open(v13_csv, "w", encoding="utf-8-sig", newline="") as f:
    f.write("time,code,side,vol,price,score,order_id,account_id\n")
    f.write("2026-10-19 09:53:52,002011.SZ,SELL,7600,10.78,SELL_STOP,x,67014907\n")
    # ★ 2026-11-06：当日行必须跟随 CL.D（此前写死 2026-11-04，隔日跑必失败）
    _today_dash = "%s-%s-%s" % (CL.D[:4], CL.D[4:6], CL.D[6:8])
    f.write("%s 09:46:11,603165.SH,BUY,3400,11.79,,,67014907\n" % _today_dash)
    f.write("%s 09:46:11,603558.SH,BUY,3500,11.52,,,67014907\n" % _today_dash)
v13h = TC.ledger_holdings(v13_csv)
check("P1 V13 账本净持仓 = 2 只", v13h == {"603165.SH": 3400, "603558.SH": 3500}, str(v13h))
check("P1 账本缺失返回空 dict 不崩", TC.ledger_holdings(os.path.join(tmp, "nope.csv")) == {})

# ---------- P2 _v13_ledger_line 日期归一 ----------
_orig_ledger = CL.V13_LEDGER
CL.V13_LEDGER = v13_csv
try:
    txt, bad = CL._v13_ledger_line()
    check("P2 带连字符日期能读到当日 2 行", "当日 2 行" in txt, txt)
    check("P2 BUY 2 / SELL 0", "BUY 2 / SELL 0" in txt, txt)
    check("P2 不再吊「需查 /report 链」", "需查执行壳 /report 链" not in txt, txt)
    check("P2 不判异常", bad is False)
finally:
    CL.V13_LEDGER = _orig_ledger

# 用无连字符日期也认
v13_csv2 = os.path.join(tmp, "v13_b.csv")
with io.open(v13_csv2, "w", encoding="utf-8-sig", newline="") as f:
    f.write("time,code,side,vol,price,score,order_id,account_id\n")
    f.write("%s 09:46:11,603165.SH,BUY,3400,11.79,,,67014907\n" % CL.D)
CL.V13_LEDGER = v13_csv2
try:
    txt2, _ = CL._v13_ledger_line()
    check("P2 无连字符日期也认", "当日 1 行" in txt2, txt2)
finally:
    CL.V13_LEDGER = _orig_ledger

# ---------- P3 _reconcile_line 陈旧 vol=0 孤儿兼容 ----------
recon = {
    "connected": True, "fills_total": 1, "generated_at": "2026-11-04 15:47:50",
    "fills": [{"code": "300223.SZ"}], "ledger": {"603529.SH": 800},
    "account_positions": {"300223.SZ": 0, "603529.SH": 800},
    "pending": [],
    "orphans": [{"code": "300223.SZ", "vol": 0,
                 "hint": "账户有票但三账本均无记录"}],
    "issues": ["孤儿持仓: 300223.SZ 账户 0 股无任何账本归属（不纳管，人工裁决）"],
}
rp = os.path.join(tmp, "reconcile_g2_20261104.json")
with io.open(rp, "w", encoding="utf-8") as f:
    json.dump(recon, f, ensure_ascii=False)
txt3, bad3 = CL._reconcile_line("G2", rp)
check("P3 陈旧 vol=0 孤儿不计入 issues（不判异常）", bad3 is False, txt3)
check("P3 显示「孤儿 0」", "孤儿 0" in txt3, txt3)
check("P3 注明已忽略残留", "已忽略 1 条 vol=0 清仓残留孤儿" in txt3, txt3)
check("P3 显示产物生成时间", "15:47:50" in txt3, txt3)

# 真有量的孤儿必须照常报（不削弱语义）
recon["orphans"] = [{"code": "600000.SH", "vol": 200, "hint": "真孤儿"}]
recon["issues"] = ["孤儿持仓: 600000.SH 账户 200 股无任何账本归属（不纳管，人工裁决）"]
with io.open(rp, "w", encoding="utf-8") as f:
    json.dump(recon, f, ensure_ascii=False)
txt4, bad4 = CL._reconcile_line("G2", rp)
check("P3 真孤儿(vol>0)仍报 issues", bad4 is True and "孤儿 1" in txt4, txt4)
check("P3 真孤儿不显示「已忽略」", "已忽略" not in txt4, txt4)

# ---------- P4 报告源码口径（按账号分组 / vol0 / 归属）----------
cl_src = io.open(os.path.join(HERE, "p16_close_report.py"), encoding="utf-8").read()
check("P4 标题写明「按账号 / 账户级快照」",
      "【持仓（按账号；执行壳 POS 自报为账户级快照）】" in cl_src)
check("P4 按 qmt_dir 分组", "next((x for x in _groups if x[1] == qmt_dir)" in cl_src)
check("P4 排除 vol=0", "int(v.get(\"vol\") or 0) > 0" in cl_src)
check("P4 沙箱不被主号账本套标", "if not is_prod:" in cl_src and "沙箱灰度/被动" in cl_src)
check("P4 单列各策略账本净持仓", "【各策略账本净持仓】" in cl_src)
check("P4 存档 accounts/strategies 视图", '"accounts"' in cl_src and '"strategies"' in cl_src)
check("P4 存档保留 models 兼容键", "TC.positions_payload(D, _pos_archive)" in cl_src)
check("P4 V13 账本用 DictReader 且日期归一", 'replace("-", "")' in cl_src)
check("P4 MODEL_META 沙箱账号已订正",
      TC.MODEL_META["STRATEGY_P16_G2_SELFCONTAINED"][1] == "70180771")

# ---------- P5 真实报告产物（结构断言，不绑死某日持仓数）----------
# ★ 2026-11-12 修脆弱断言：CL.D 取系统当日，盘前(如 06:11 补跑)生成的是
#   found=False 的空快照 —— 报告如实写「当日日志无 POS 自报行」，本就不该有
#   账号级持仓行。旧断言无条件要求「账号 67014907/70180771 在报告里」，盘前
#   天天假失败。改成：账号级断言只在报告真有 POS 数据时校验；无 POS 时改为
#   校验「不把查不到写成空仓」的 fail-safe 文案（与 P6 同源）。
report = os.path.join(HERE, "data", "schedules", "p16_close_%s.md" % CL.D)
if os.path.isfile(report):
    body = io.open(report, encoding="utf-8").read()
    check("P5 持仓按账号只列一次", body.count("【持仓（按账号") == 1)
    check("P5 单列各策略账本净持仓", "【各策略账本净持仓】" in body)
    check("P5 委托口径已改为「委托提交」", "委托提交" in body)
    check("P5 不再写「下单 N 腿」", "下单 0 腿" not in body and "下单 4 腿" not in body)
    if "有效持仓" in body:   # 有 POS 自报行：账号级持仓应各列一次
        check("P5 主号账号 67014907 在报告里", "账号 67014907" in body)
        check("P5 沙箱账号 70180771 在报告里", "账号 70180771" in body)
    else:                    # 盘前无 POS：必须如实报「查不到」，不臆造空仓
        check("P5 无 POS 时明写以客户端为准、不推测",
              "无 POS 自报行" in body and "不推测" in body, body[-500:])
    # 2026-11-06 柜台 200003 事故：报告必须从客户端主日志识别并进【需关注】。
    # ★ 2026-11-11 修脆弱断言：旧写法把「5 笔」(=11-06 当日事故) 硬编码，对
    #   每天重生成的当日报告做 in-body 判定，事故日之后天天假失败。改成结构
    #   不变量——报告若报了柜台超时，就必须进【需关注】且带未受理口径；计数
    #   逻辑本身由 P7 用合成日志确定性钉住，不依赖某日真实产物。
    if "柜台委托回报超时" in body:
        check("P5 柜台超时进【需关注】", "委托可能未受理、风险敞口未关闭" in body
              and "【需关注】" in body, body[-400:])
    # else: 当日无柜台超时事故，本就不该出现该段（正常，不判失败）

# ---------- P6 存档 JSON 向后兼容 ----------
# ★ 2026-11-12：判据用 len(accounts) 而不是 found。found=bool(models)，盘前
#   无 POS 时 models 仍可能非空（每个模型带 err/n=0 的 fail-safe 占位），
#   此时 found 仍是 True，但 accounts={} —— 只有 accounts 非空才代表真解析
#   到账号级 POS、才该校验「4 模型 / 2 账号」等盘后结构。
arch = os.path.join(HERE, "data", "real", "positions_qmt_%s.json" % CL.D)
if os.path.isfile(arch):
    d = json.load(io.open(arch, encoding="utf-8"))
    check("P6 旧键仍在（date/source/found/models）",
          all(k in d for k in ("date", "source", "found", "models")))
    has_accounts = len(d.get("accounts") or {}) >= 1
    check("P6 所有 model 条目标注 scope=account_level",
          all(m.get("scope") == "account_level" for m in (d.get("models") or {}).values()))
    check("P6 strategies 含 G2/V1.3", set(d.get("strategies", {})) == {"G2", "V1.3"})
    if has_accounts:             # 盘后有 POS：账号级视图齐全
        check("P6 models 保留 4 个模型兼容副本", len(d["models"]) == 4)
        check("P6 accounts 按客户端去重 = 2", len(d.get("accounts", {})) == 2,
              str(list(d.get("accounts", {}).keys())))
    else:                        # 盘前无 POS：每个 model 必须带 err、不写空仓快照
        check("P6 无 POS 时每个 model 带 err 且不臆造持仓",
              len(d.get("models") or {}) >= 1 and
              all((m.get("err") or "") and int(m.get("n") or 0) == 0
                  for m in (d.get("models") or {}).values()),
              str(d.get("models"))[:200])

# ---------- P7 报告侧独立识别柜台 200003（不依赖执行壳版本）----------
d7 = tempfile.mkdtemp()
ld7 = os.path.join(d7, "userdata", "log")
os.makedirs(ld7)
with io.open(os.path.join(ld7, "XtClient_%s.log" % CL.D), "w", encoding="utf-8") as f:
    f.write("2026-11-06 09:42:05,815 [WARN] [on_order error]: { ..., ErrorID: 200003, "
            "ErrorMsg: \"超时超时，请联系券商核对持仓，委托和成交数据\" }\n")
    f.write("2026-11-06 09:48:06,046 [WARN] [on_order error]: { ..., ErrorID: 200003 }\n")
    f.write("2026-11-06 20:56:15,840 [ERROR] onSecurityCodeEnabled 失败 ErrorID: 200003\n")
check("P7 只数 on_order error 的 200003（=2）",
      CL.M._client_order_timeouts(d7, CL.D) == 2, str(CL.M._client_order_timeouts(d7, CL.D)))
check("P7 无日志返回 0", CL.M._client_order_timeouts(tempfile.mkdtemp(), CL.D) == 0)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
