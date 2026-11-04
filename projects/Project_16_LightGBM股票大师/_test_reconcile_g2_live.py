# coding: utf-8
"""reconcile_g2.py 活口径回归（2026-11-03 立，T-20261103 P0-1）。

钉住 20261103 对账审计卡的结构性修复：
  - 账本源 = g2_trade_log（ledger_from_trades），持仓源 = 执行壳 POS 自报；
  - POS 缺失（found=False）必须 source_unavailable + 跳过差额判定（查询失败 ≠ 空仓）；
  - 同账号 V1.3/ENS 持仓归 cross_strategy，只有三账本均无的才算孤儿；
  - 建仓日自动回补（603986.SH 案例）：缺记录 → 账本最早 BUY 日，写前备份；
  - JSON 键向后兼容（p16_close_report._reconcile_line / de_guard_runner 消费）。

纯离线：临时目录 + 直接调用 collect/build_report 的下层函数，不连 QMT、不读生产账本。
"""
import importlib.util
import json
import os
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name)
        fails.append(name)


spec = importlib.util.spec_from_file_location("rg", os.path.join(HERE, "reconcile_g2.py"))
RG = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RG)

tmp = tempfile.mkdtemp()
HD_PATH = os.path.join(tmp, "g2_hold_dates.json")

# ============ T1~T3 建仓日回补 ============

ledger = {"603986.SH": {"vol": 100, "cost": 258.95}}
trades = [
    {"time": "2026-11-02 09:55:01", "code": "603986.SH", "side": "BUY",
     "vol": "100", "price": "258.95"},
    {"time": "2026-11-02 09:55:02", "code": "000001.SZ", "side": "SELL",
     "vol": "100", "price": "10.0"},
]

# T1 先种一个「已有建仓日」的**包装结构**档（与 rebalance_g2.save_hold_dates 同构），
#    验证既有记录不被覆盖
with open(HD_PATH, "w", encoding="utf-8") as f:
    json.dump({"account_id": RG.G.ACCOUNT_ID, "strategy": RG.G.STRATEGY,
               "hold_dates": {"603529.SH": "20261030"},
               "updated_at": "2026-10-23 16:22:22"}, f, ensure_ascii=False)
hd, bf = RG.backfill_hold_dates(ledger, trades, apply=True, path=HD_PATH)
check("T1 603986.SH 回补为最早 BUY 日 20261102", bf.get("603986.SH") == "20261102")
check("T1 回补结果进返回的 hold_dates", hd.get("603986.SH") == "20261102")
check("T1 既有 603529.SH 建仓日不动", hd.get("603529.SH") == "20261030")
_saved = json.load(open(HD_PATH, encoding="utf-8"))
check("T1 回补已落盘（包装结构 hold_dates 键）",
      _saved.get("hold_dates", {}).get("603986.SH") == "20261102")
check("T1 落盘带账号戳（与 rebalance_g2.save_hold_dates 同构）",
      _saved.get("account_id") == RG.G.ACCOUNT_ID)
baks = [f for f in os.listdir(tmp) if f.startswith("g2_hold_dates.json.bak_")]
check("T1 写前备份旧档", len(baks) == 1)

# T1b 账号戳不符 → 不消费（防幽灵持仓，T-20260823-004 同族）
HD2 = os.path.join(tmp, "hd_foreign.json")
with open(HD2, "w", encoding="utf-8") as f:
    json.dump({"account_id": "99999999", "hold_dates": {"603986.SH": "20200101"}}, f)
check("T1b 异账号戳不消费", RG._load_hold_dates(HD2) == {})

# T2 再跑一遍 → 已有有效建仓日，不再回补
hd2, bf2 = RG.backfill_hold_dates(ledger, trades, apply=True, path=HD_PATH)
check("T2 幂等：已有建仓日不重复回补", bf2 == {})

# T3 apply=False 只算不写
os.remove(HD_PATH)
hd3, bf3 = RG.backfill_hold_dates(ledger, trades, apply=False, path=HD_PATH)
check("T3 apply=False 仍算出待回补", bf3.get("603986.SH") == "20261102")
check("T3 apply=False 不落盘", not os.path.exists(HD_PATH))

# T4 账本有票但账本无 BUY 行（如外部导入持仓）→ 无法回补，不能瞎写
hd4, bf4 = RG.backfill_hold_dates({"688111.SH": {"vol": 100, "cost": 30.0}}, [],
                                  apply=True, path=HD_PATH)
check("T4 无 BUY 行不瞎补", bf4 == {} and not os.path.exists(HD_PATH))

# ============ T5~T10 build_report ============

def mk_pos(found, n, err=""):
    return {"ts": "2026-11-03 14:59:00" if found else None,
            "n": n, "found": found, "err": err}


BASE_LEDGER = {"603529.SH": {"vol": 800, "cost": 19.1},
               "300223.SZ": {"vol": 100, "cost": 21.5},
               "603986.SH": {"vol": 100, "cost": 258.95}}
BASE_POS = {"603529.SH": {"vol": 800, "can": 800, "cost": 19.1},
            "300223.SZ": {"vol": 100, "can": 100, "cost": 21.5},
            "603986.SH": {"vol": 100, "can": 0, "cost": 258.95}}


def build(ledger_, pos_, pos_meta_, v13=None, ens=None, fills=None, trades_=None):
    c = {"trades": trades_ or [], "fills": fills or [], "ledger": ledger_,
         "v13_ledger": v13 or {}, "ens_ledger": ens or {},
         "pos": pos_, "pos_meta": pos_meta_}
    return RG.build_report("20261103", c, {}, {})


# T5 干净对账：账本=POS、无孤儿 → 零 issues
r = build(dict(BASE_LEDGER), dict(BASE_POS), mk_pos(True, 3))
check("T5 干净对账零 issues", r["issues"] == [] and r["deltas"] == {})
check("T5 fills/pending/orphans/ledger 等兼容键齐全",
      all(k in r for k in ("fills", "pending", "orphans", "ledger",
                           "account_positions", "issues", "fills_total",
                           "source_unavailable", "snapshot_missing", "connected")))
check("T5 connected 恒 True（渲染层才不会误报连接失败）", r["connected"] is True)

# T6 差额：账户少 100 股 → issue + delta
pos6 = dict(BASE_POS)
pos6["603986.SH"] = {"vol": 0, "can": 0, "cost": 0}
r = build(dict(BASE_LEDGER), pos6, mk_pos(True, 3))
check("T6 差额进 deltas", r["deltas"].get("603986.SH") == -100)
check("T6 差额进 issues（账本多，疑卖出未回写）",
      any("卖出未回写" in i for i in r["issues"]))

# T7 POS 缺失（found=False）→ source_unavailable + 跳过差额/孤儿判定，绝不渲染成空仓
r = build(dict(BASE_LEDGER), {}, mk_pos(False, 0))
check("T7 source_unavailable=True", r["source_unavailable"] is True)
check("T7 snapshot_missing=True", r["snapshot_missing"] is True)
check("T7 跳过差额判定（无 POS 不乱判）", r["deltas"] == {})
check("T7 无 POS 不产孤儿/issue", r["orphans"] == [] and r["issues"] == [])
check("T7 notes 明确「不是无差额，是账户侧没看到」",
      any("不是「无差额」" in n for n in r["notes"]))

# T8 同账号 V1.3 持仓 → cross_strategy，不是孤儿、不进 issues
pos8 = dict(BASE_POS)
pos8["600000.SH"] = {"vol": 500, "can": 500, "cost": 9.7}
r = build(dict(BASE_LEDGER), pos8, mk_pos(True, 4),
          v13={"600000.SH": {"vol": 500, "cost": 9.7}})
check("T8 V1.3 持仓归 cross_strategy", len(r["cross_strategy"]) == 1
      and r["cross_strategy"][0]["owner"] == "v13")
check("T8 V1.3 持仓不算孤儿不进 issues", r["orphans"] == [] and r["issues"] == [])

# T9 真孤儿（三账本均无）→ orphans + issue
pos9 = dict(BASE_POS)
pos9["999999.SZ"] = {"vol": 200, "can": 200, "cost": 5.0}
r = build(dict(BASE_LEDGER), pos9, mk_pos(True, 4))
check("T9 三账本均无 → 孤儿", len(r["orphans"]) == 1
      and r["orphans"][0]["code"] == "999999.SZ")
check("T9 孤儿进 issues（de_guard_runner 可见）", any("孤儿" in i for i in r["issues"]))

# T9 T9b 当日清仓残留行（QMT position 保留 vol=0）不得报成孤儿（2026-11-04 修）
pos9b = dict(BASE_POS)
pos9b["300223.SZ"] = {"vol": 0, "can": 0, "cost": 0}   # 当日止损清仓，账本已无此票
r = build({"603529.SH": {"vol": 800, "cost": 19.1},
           "603986.SH": {"vol": 100, "cost": 258.95}}, pos9b, mk_pos(True, 3))
check("T9b vol=0 清仓残留不算孤儿", r["orphans"] == [])
check("T9b vol=0 残留不进 issues", r["issues"] == [])
pos9c = dict(BASE_POS)
pos9c["600000.SH"] = {"vol": 0, "can": 0, "cost": 0}   # V1.3 当日清仓残留
r = build(dict(BASE_LEDGER), pos9c, mk_pos(True, 4),
          v13={"600519.SH": {"vol": 100, "cost": 1500.0}})
check("T9c 他策略 vol=0 残留不进 cross_strategy",
      r["cross_strategy"] == [] and r["orphans"] == [] and r["issues"] == [])

# T10 POS 在但为空（真空仓）→ EMPTY_POSITIONS，不误报数据源不可用
r = build({}, {}, mk_pos(True, 0))
check("T10 真空仓标 EMPTY_POSITIONS", any("EMPTY_POSITIONS" in n for n in r["notes"]))
check("T10 真空仓不报 source_unavailable", r["source_unavailable"] is False)

# T11 建仓日回补进 notes（不进 issues，防 DE 每日误触发）
r = build(dict(BASE_LEDGER), dict(BASE_POS), mk_pos(True, 3))
r = RG.build_report("20261103",
                    {"trades": [], "fills": [], "ledger": dict(BASE_LEDGER),
                     "v13_ledger": {}, "ens_ledger": {},
                     "pos": dict(BASE_POS), "pos_meta": mk_pos(True, 3)},
                    {"603986.SH": "20261102"}, {"603986.SH": "20261102"})
check("T11 回补信息进 notes", any("HOLD_DATES_BACKFILLED" in n for n in r["notes"]))
check("T11 回补不进 issues", r["issues"] == [])

# T12 资金池只读：capital_rolled 恒 None 且 notes 说明不滚动原因
check("T12 capital_rolled=None（不滚动）", r["capital_rolled"] is None)
check("T12 notes 说明资金池为何不滚动", any("不滚动" in n for n in r["notes"]))

# T13 renders through p16_close_report._reconcile_line：干净报告必须渲染成正常
import importlib.util as _ilu
_spec2 = _ilu.spec_from_file_location("cl", os.path.join(HERE, "p16_close_report.py"))
CL = _ilu.module_from_spec(_spec2)
_spec2.loader.exec_module(CL)
p = os.path.join(tmp, "reconcile_g2_20261103.json")
json.dump(r, open(p, "w", encoding="utf-8"), ensure_ascii=False)
txt, bad = CL._reconcile_line("G2", p)
check("T13 渲染层判正常（无 issues）", bad is False)
check("T13 渲染含成交/孤儿计数", "成交" in txt and "孤儿 0" in txt)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
