# coding: utf-8
"""hub /report 建仓日回补回归（2026-11-03 立，对账告警 P1-3）。

钉住的坑（603986.SH 事故形态）：
  执行壳 BUY 回报 → hub append_ledger 落了 g2_trade_log.csv，但建仓日
  g2_hold_dates.json 没人写（执行壳在 QMT 沙箱内 open() 必拒）⇒ 持有期出场
  （HOLD_DAYS=15）无从起算。修复 = hub 回报成交时顺手回补：
    · 只补缺失，绝不覆盖已有建仓日（幂等，重复回报无害）；
    · 账号戳不符（异账号档）→ 不消费不写（fail-safe，T-20260823-004 同族）；
    · 写失败不阻断回报（账本已落，建仓日可人工补）；
    · wrapper 格式与 rebalance_g2.save_hold_dates 一致（account_id/strategy/hold_dates/updated_at）。

纯离线：临时目录造假 hold_dates JSON，不起 hub、不碰 QMT。
"""
import argparse
import importlib.util
import io
import json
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


spec = importlib.util.spec_from_file_location("hub", os.path.join(HERE, "qmt_signal_hub.py"))
HUB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(HUB)

TODAY = time.strftime("%Y%m%d")
tmp = tempfile.mkdtemp()
HD = os.path.join(tmp, "g2_hold_dates.json")


def read_hd():
    return json.load(io.open(HD, encoding="utf-8"))


# --- H1 缺档 + 新 BUY ⇒ 建档回补，wrapper 格式带账号戳 ---
n = HUB._sync_hold_dates(HD, "67014907", "Project_16_g2",
                         [{"code": "603986.SH", "side": "BUY", "vol": 100, "price": 258.95}])
d = read_hd()
check("H1 新 BUY 回补 1 条", n == 1)
check("H1 建仓日=当日", d.get("hold_dates", {}).get("603986.SH") == TODAY)
check("H1 wrapper 带 account_id", d.get("account_id") == "67014907")
check("H1 wrapper 带 strategy", d.get("strategy") == "Project_16_g2")

# --- H2 已有建仓日绝不覆盖（幂等）---
n = HUB._sync_hold_dates(HD, "67014907", "Project_16_g2",
                         [{"code": "603986.SH", "side": "BUY", "vol": 100, "price": 259.0}])
check("H2 重复回报不改已有建仓日", n == 0 and read_hd()["hold_dates"]["603986.SH"] == TODAY)

# --- H3 SELL 不建建仓日；多票 BUY 各自回补 ---
n = HUB._sync_hold_dates(HD, "67014907", "Project_16_g2", [
    {"code": "603986.SH", "side": "SELL", "vol": 100, "price": 260.0},
    {"code": "601127.SH", "side": "BUY", "vol": 200, "price": 30.5},
    {"code": "600000.SH", "side": "BUY", "vol": 0, "price": 0},   # vol=0 非法，跳过
])
d = read_hd()
check("H3 SELL 不建建仓日且新 BUY 回补", n == 1)
check("H3 601127 已回补", d["hold_dates"].get("601127.SH") == TODAY)
check("H3 vol=0 不回补", "600000.SH" not in d["hold_dates"])

# --- H4 账号戳不符 ⇒ 不消费不写（异账号档保护）---
before = read_hd()
n = HUB._sync_hold_dates(HD, "99999999", "Project_16_g2",
                         [{"code": "603000.SH", "side": "BUY", "vol": 100, "price": 10.0}])
check("H4 异账号档不消费", n == -1 and read_hd() == before)

# --- H5 旧平铺格式 {code:date} 容忍读取：已有日不覆盖；有新票时升级为 wrapper ---
flat = os.path.join(tmp, "flat_hold_dates.json")
io.open(flat, "w", encoding="utf-8").write(json.dumps({"603529.SH": "20261030"}))
n = HUB._sync_hold_dates(flat, "67014907", "Project_16_g2",
                         [{"code": "603529.SH", "side": "BUY", "vol": 100, "price": 19.1}])
d2 = json.load(io.open(flat, encoding="utf-8"))
check("H5 平铺格式已有日不被覆盖", n == 0 and d2.get("603529.SH") == "20261030")
n = HUB._sync_hold_dates(flat, "67014907", "Project_16_g2",
                         [{"code": "601318.SH", "side": "BUY", "vol": 100, "price": 50.0}])
d2 = json.load(io.open(flat, encoding="utf-8"))
check("H5 平铺档补新票时升级为 wrapper 且保留旧票",
      n == 1 and d2.get("hold_dates", {}).get("603529.SH") == "20261030"
      and d2.get("hold_dates", {}).get("601318.SH") == TODAY
      and d2.get("account_id") == "67014907")

# --- H6 空回报 / 无路径 ⇒ no-op 不抛 ---
check("H6 空 fills no-op", HUB._sync_hold_dates(HD, "67014907", "g2", []) == 0)
check("H6 空 path no-op", HUB._sync_hold_dates("", "67014907", "g2", [{"code": "x", "side": "BUY", "vol": 1}]) == 0)

# --- H7 破损 JSON ⇒ 当空档起步回补，不抛不阻断 ---
bad = os.path.join(tmp, "bad_hold_dates.json")
io.open(bad, "w", encoding="utf-8").write("{not json")
n = HUB._sync_hold_dates(bad, "67014907", "g2",
                         [{"code": "600519.SH", "side": "BUY", "vol": 100, "price": 1500.0}])
d3 = json.load(io.open(bad, encoding="utf-8"))
check("H7 破损档按空档回补", n == 1 and d3["hold_dates"].get("600519.SH") == TODAY)

# --- H8 路由装配：--hold-dates 进 g2 路由，v13 路由恒空（V1.3 建仓日另有机制）---
ap = argparse.Namespace(
    plan_dir="X", account="67014907", ledger="L", ledger_style="g2",
    hold_dates=HD, sbx_plan_dir="S", sbx_account="70180771", sbx_ledger="SL",
    sbx_hold_dates="", v13_plan_dir="V", v13_account="67014907", v13_ledger="VL",
    allow_stale_date=False,
)
st = HUB._State(ap)
check("H8 g2 路由第 6 元 = hold_dates 路径", st._route("g2")[5] == HD)
check("H8 v13 路由 hold_dates 恒空", st._route("v13")[5] == "")

# --- H9 与 rebalance_g2.save_hold_dates / reconcile_g2 消费方格式一致（源锚点）---
src = io.open(os.path.join(HERE, "qmt_signal_hub.py"), encoding="utf-8").read()
check("H9 /report 回报内调用 _sync_hold_dates（账本锁内）",
      "_sync_hold_dates(hold_dates" in src and "hold_dates_added" in src)
rg_src = io.open(os.path.join(HERE, "rebalance_g2.py"), encoding="utf-8").read()
check("H9 消费方读 wrapper 的 hold_dates 键", 'd.get("hold_dates", {})' in rg_src)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
