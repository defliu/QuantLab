# coding: utf-8
"""候选新鲜度闸回归（2026-11-03 立，对账告警 P0-2）。

钉住的坑（20261103 实证：G2 买入腿被闸静默中止）：
  1. 旧基准 = data_live/update_meta.json 的 incremental_range[1]，该库自 10-26 停更、
     冻结在 20261023 ⇒ 候选数据日一旦越过它，`d != latest_incr` 相等比较永久判过期，
     fallback 永远 (None, ...)，买入腿零候选 [ABORT]。
  2. 旧闸只拦 fallback 路，exact 路（运行日同名文件）完全绕过——盘上同名旧文件直接进。
  3. 闸条件绝不能写死成「等于一个会冻结的值」；基准读不到必须 fail-open 放行 + WARN，
     否则基准失明 = 买入腿永久关死。

纯离线：临时目录造候选 CSV + monkeypatch 数据基准，不跑真换仓、不碰 QMT。
"""
import importlib.util
import io
import os
import sys
import tempfile
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name)
        fails.append(name)


spec = importlib.util.spec_from_file_location("rb", os.path.join(HERE, "rebalance_g2.py"))
RB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RB)

TODAY = time.strftime("%Y%m%d")
YDAY = time.strftime("%Y%m%d", time.localtime(time.time() - 86400))

tmp = tempfile.mkdtemp()


def mk_csv(name, rows=(("601127.SH", "88.5"), ("603529.SH", "75.0"))):
    p = os.path.join(tmp, name)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write("ts_code,total_new\n")
        for c, t in rows:
            f.write("%s,%s\n" % (c, t))
    return p


# --- F0 主库基准读得到（真主库在盘，pyarrow 元数据路径）---
m = RB._latest_main_date()
check("F0a _latest_main_date 返回 YYYYMMDD（或 None 但不抛）", m is None or (str(m).isdigit() and len(str(m)) == 8))
base_live = RB._latest_data_date()
check("F0b _latest_data_date = max(主库,增量库) 不抛",
      base_live is None or (str(base_live).isdigit() and len(str(base_live)) == 8))

# --- F1 基准读不到 ⇒ fail-open 放行（绝不永久关死买入腿）---
RB_orig = RB._latest_data_date
RB._latest_data_date = lambda: None
p = mk_csv(YDAY + "_g2_top10.csv")
ok, why = RB._candidate_fresh(p, TODAY)
check("F1 基准 None ⇒ fail-open 放行", ok is True and why == "")

# --- F2 文件名数据日落后于基准 ⇒ 拒（宁缺毋滥）---
RB._latest_data_date = lambda: TODAY
p_old = mk_csv("20261020_g2_top10.csv")
ok, why = RB._candidate_fresh(p_old, TODAY)
check("F2 数据日落后于基准 ⇒ 拒", ok is False and "宁缺毋滥" in why)
check("F2 拒因含基准日", TODAY in why)

# --- F3 数据日达标 + mtime 新鲜 ⇒ 放行（修复核心场景：越过冻结的 20261023 也能过）---
RB._latest_data_date = lambda: "20261023"   # 模拟冻结的增量库基准——但已不是闸口径
p_new = mk_csv(YDAY + "_g2_top10.csv")
ok, why = RB._candidate_fresh(p_new, TODAY)
check("F3 基准 20261023 + 候选 %s ⇒ 放行（旧相等闸会永久误杀）" % YDAY, ok is True)

# --- F4 数据日达标但 mtime 早于基准日 17:30 ⇒ 拒（旧数据算出的同名文件）---
p_stale = mk_csv(YDAY + "_g2_top10.csv")
t_old = time.mktime(time.strptime(YDAY + " 1000", "%Y%m%d %H%M"))
os.utime(p_stale, (t_old, t_old))
RB._latest_data_date = lambda: YDAY
ok, why = RB._candidate_fresh(p_stale, TODAY)
check("F4 mtime 早于基准日 17:30 ⇒ 拒", ok is False and "mtime" in why)

# --- F5 基准日 == 运行日 ⇒ mtime 门槛放宽到当日 00:00（保护当日 09:25 重算）---
p_same = mk_csv(TODAY + "_g2_top10.csv")
t_early = time.mktime(time.strptime(TODAY + " 0925", "%Y%m%d %H%M"))
os.utime(p_same, (t_early, t_early))
RB._latest_data_date = lambda: TODAY
ok, why = RB._candidate_fresh(p_same, TODAY)
check("F5 基准==运行日，当日 09:25 写的候选 ⇒ 放行", ok is True)

# --- F6 集成：exact 路不新鲜 ⇒ 空池 + loader=stale（旧实现 exact 完全绕过闸）---
sel_dir = os.path.join(tmp, "sel_g2")
os.makedirs(sel_dir)
G = RB.G
_orig_sel = G.G2_SELECT_DIR
G.G2_SELECT_DIR = sel_dir
try:
    with io.open(os.path.join(sel_dir, TODAY + "_g2_top10.csv"), "w", encoding="utf-8") as f:
        f.write("ts_code,total_new\n601127.SH,88.5\n")
    t_old2 = time.mktime(time.strptime("20261020" + " 1000", "%Y%m%d %H%M"))
    os.utime(os.path.join(sel_dir, TODAY + "_g2_top10.csv"), (t_old2, t_old2))
    RB._latest_data_date = lambda: TODAY
    picks, note, meta = RB.load_g2_selection(TODAY, 10)
    check("F6 exact 路过闸（旧实现绕过）", picks == [] and "不新鲜" in note)
    check("F6 loader=stale", meta.get("candidate_loader") == "stale")

    # --- F7 集成：exact 新鲜 ⇒ 正常加载 ---
    with io.open(os.path.join(sel_dir, TODAY + "_g2_top10.csv"), "w", encoding="utf-8") as f:
        f.write("ts_code,total_new\n601127.SH,88.5\n603529.SH,61.2\n")
    picks, note, meta = RB.load_g2_selection(TODAY, 10)
    check("F7 exact 新鲜 ⇒ 加载 2 只", len(picks) == 2 and meta.get("candidate_loader") == "exact")

    # --- F8 集成：fallback 新鲜（真实 09:50 形态：基准=昨日主库，候选=昨日数据日）⇒ 正常回退加载 ---
    os.remove(os.path.join(sel_dir, TODAY + "_g2_top10.csv"))
    RB._latest_data_date = lambda: YDAY   # 09:50 时主库最新 = 昨日 17:40 补的昨日数据
    with io.open(os.path.join(sel_dir, YDAY + "_g2_top10.csv"), "w", encoding="utf-8") as f:
        f.write("ts_code,total_new\n601127.SH,88.5\n")
    picks, note, meta = RB.load_g2_selection(TODAY, 10)
    check("F8 fallback 新鲜 ⇒ 加载", len(picks) == 1 and meta.get("candidate_loader") == "fallback")

    # --- F9 集成：历史重放（date < 今日）跳过闸 ⇒ 旧候选照常加载（审计/复跑不受当下基准裁决）---
    hist = "20260101"
    with io.open(os.path.join(sel_dir, hist + "_g2_top10.csv"), "w", encoding="utf-8") as f:
        f.write("ts_code,total_new\n600000.SH,70.0\n")
    t_very_old = time.mktime(time.strptime("20260101" + " 1000", "%Y%m%d %H%M"))
    os.utime(os.path.join(sel_dir, hist + "_g2_top10.csv"), (t_very_old, t_very_old))
    picks, note, meta = RB.load_g2_selection(hist, 10)
    check("F9 历史重放跳过新鲜度闸", len(picks) == 1 and meta.get("candidate_loader") == "exact")

    # --- F10 旧相等闸已拆除：_latest_avail_candidate 只取最新、不再持有 == 判定 ---
    src = io.open(os.path.join(HERE, "rebalance_g2.py"), encoding="utf-8").read()
    check("F10 rebalance_g2 拆除 d != latest_incr 相等闸",
          "d != latest_incr" not in src)
    src_ens = io.open(os.path.join(HERE, "rebalance_ens.py"), encoding="utf-8").read()
    check("F10 rebalance_ens 同步拆除相等闸",
          "d != latest_incr" not in src_ens)
    check("F10 ens exact/fallback 均过同源闸（RBG._candidate_fresh）",
          "RBG._candidate_fresh" in src_ens)
    check("F10 g2 基准 = max(主库,增量库)（_latest_data_date）",
          "def _latest_data_date()" in src and "_latest_main_date()" in src)
finally:
    G.G2_SELECT_DIR = _orig_sel
    RB._latest_data_date = RB_orig

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
