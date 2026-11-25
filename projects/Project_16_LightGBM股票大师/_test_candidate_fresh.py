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

    # --- F11 集成：候选落后 + 有当日空仓留痕 ⇒ 合法空仓，与「断更」区分开（2026-11-25 立）---
    # 背景：G2 自 11-13 起连续空仓（红线全池不通过），空仓日不落候选 CSV，下游只看 CSV
    # 就会把「扫过了没票」误报成「生成链断更」。空仓留痕 _g2_empty_<date>.json 用于消歧。
    os.remove(os.path.join(sel_dir, YDAY + "_g2_top10.csv"))
    RB._latest_data_date = lambda: TODAY
    with io.open(os.path.join(sel_dir, YDAY + "_g2_top10.csv"), "w", encoding="utf-8") as f:
        f.write("ts_code,total_new\n601127.SH,88.5\n")
    with io.open(os.path.join(sel_dir, "_g2_empty_" + TODAY + ".json"), "w", encoding="utf-8") as f:
        f.write('{"date": "%s", "reason": "redline"}\n' % TODAY)
    picks, note, meta = RB.load_g2_selection(TODAY, 10)
    check("F11a 有当日空仓留痕 ⇒ 仍拒（绝不用过期候选）", picks == [] and meta.get("candidate_loader") == "stale")
    check("F11b 拒因标明「合法空仓，非断更」", "合法空仓" in note and "断更" in note)
    check("F11c 拒因不再说「候选生成未跟上」", "未跟上" not in note)

    # --- F12 留痕早于基准日 ⇒ 不能消歧，保持原「宁缺毋滥」措辞 ---
    os.remove(os.path.join(sel_dir, "_g2_empty_" + TODAY + ".json"))
    with io.open(os.path.join(sel_dir, "_g2_empty_20261020.json"), "w", encoding="utf-8") as f:
        f.write('{"date": "20261020"}\n')
    picks, note, meta = RB.load_g2_selection(TODAY, 10)
    check("F12a 过期留痕不消歧 ⇒ 仍拒", picks == [] and meta.get("candidate_loader") == "stale")
    check("F12b 措辞回到「未跟上」", "未跟上" in note and "合法空仓" not in note)

    # --- F13 _empty_marker_date 取最新一份（YYYYMMDD，非法名忽略）---
    with io.open(os.path.join(sel_dir, "_g2_empty_20261124.json"), "w", encoding="utf-8") as f:
        f.write("{}\n")
    with io.open(os.path.join(sel_dir, "_g2_empty_notadate.json"), "w", encoding="utf-8") as f:
        f.write("{}\n")
    with io.open(os.path.join(sel_dir, "_g2_empty_2026111.json"), "w", encoding="utf-8") as f:
        f.write("{}\n")
    check("F13 _empty_marker_date 取最大合法日期（%s）" % RB._empty_marker_date(),
          RB._empty_marker_date() == "20261124")
    for fn in os.listdir(sel_dir):
        if fn.startswith("_g2_empty_"):
            os.remove(os.path.join(sel_dir, fn))
    check("F13b 无留痕时返回 None", RB._empty_marker_date() is None)

    # --- F14 跨臂隔离：G2 目录的留痕不得豁免 ENS 候选（rebalance_ens 复用同闸）---
    ens_dir = os.path.join(tmp, "sel_ens")
    os.makedirs(ens_dir)
    _orig_ens = getattr(G, "ENS_SELECT_DIR", None)
    with io.open(os.path.join(sel_dir, "_g2_empty_" + TODAY + ".json"), "w", encoding="utf-8") as f:
        f.write("{}\n")
    with io.open(os.path.join(ens_dir, YDAY + "_g2_top10.csv"), "w", encoding="utf-8") as f:
        f.write("ts_code,total_new\n601127.SH,88.5\n")
    RB._latest_data_date = lambda: TODAY
    ok_ens, why_ens = RB._candidate_fresh(os.path.join(ens_dir, YDAY + "_g2_top10.csv"), TODAY)
    check("F14a ENS 候选不因 G2 留痕被豁免 (%s)" % why_ens, ok_ens is False and "合法空仓" not in why_ens)
    ok_g2, why_g2 = RB._candidate_fresh(os.path.join(sel_dir, YDAY + "_g2_top10.csv"), TODAY)
    check("F14b 同留痕对 G2 臂生效 (%s)" % why_g2, ok_g2 is False and "合法空仓" in why_g2)
    check("F14c _empty_marker_date 支持指定目录",
          RB._empty_marker_date(sel_dir) == TODAY and RB._empty_marker_date(ens_dir) is None)
    if _orig_ens is not None:
        G.ENS_SELECT_DIR = _orig_ens
    os.remove(os.path.join(sel_dir, "_g2_empty_" + TODAY + ".json"))
    os.remove(os.path.join(sel_dir, YDAY + "_g2_top10.csv"))

    # --- F15 scanned=false 的留痕不豁免（「根本没扫」≠「扫了没票」）---
    with io.open(os.path.join(sel_dir, "_g2_empty_" + TODAY + ".json"), "w", encoding="utf-8") as f:
        f.write('{"date": "%s", "scanned": false, "reason": "main_arm_skipped_ensemble"}\n' % TODAY)
    ok_skip, why_skip = RB._candidate_fresh(os.path.join(sel_dir, YDAY + "_g2_top10.csv"), TODAY)
    check("F15a scanned=false 不豁免（%s）" % why_skip, ok_skip is False and "合法空仓" not in why_skip)
    check("F15b _empty_marker_date 忽略 scanned=false", RB._empty_marker_date(sel_dir) is None)
    # 同日有 scanned=true 的留痕则仍应生效（取「确实扫过」的最新一份）
    with io.open(os.path.join(sel_dir, "_g2_empty_" + TODAY + ".json"), "w", encoding="utf-8") as f:
        f.write('{"date": "%s", "scanned": true}\n' % TODAY)
    check("F15c scanned=true 恢复豁免", RB._empty_marker_date(sel_dir) == TODAY)
    os.remove(os.path.join(sel_dir, "_g2_empty_" + TODAY + ".json"))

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
