# coding: utf-8
"""P23 现链切换 分支矩阵回归（2026-11-05，op 亲写）。

临时目录隔离，绝不碰 results/*.csv、state/*.json 或生产账本。
覆盖：plan 定稿腿解析（多腿/空单/SELL 跳过/非法行）、快照优先回退、
plan 文件名日期提取、run_key 产物前缀隔离、plan 买入用定稿 vol + 让价、
资金不足不静默缩量、write_report 读现链 NAV 与派生实盘 NAV 段、
ps1 停机开关与 BOM=1、yaml 现链配置契约。

复现：D:/Python311/python.exe tests/test_paper_chain.py
"""
from __future__ import print_function

import io
import json
import os
import shutil
import sys
import tempfile

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
P23 = os.path.dirname(HERE)
sys.path.insert(0, P23)
from paper import signals as SIG          # noqa: E402
from paper import engine as ENG           # noqa: E402
import run_paper as RP                    # noqa: E402

PASS = 0
FAIL = 0


def ck(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("  [FAIL] " + msg)


class StubPanel(object):
    def bar(self, d, code):
        return {"open": 11.50, "close": 11.60, "high": 11.70, "low": 11.40,
                "prev_close": 11.45, "is_st": False, "vol": 100000.0,
                "code": code}

    def trading_dates(self, a, b):
        return [pd.Timestamp(a)]


def _cfg(tmp):
    return {
        "plan_mode": True,
        # 绝对路径：os.path.join(ROOT, abs) 会直接返回 abs（跨盘符 relpath 会抛错）
        "signal_dir": tmp.replace("\\", "/"),
        "signal_pattern": "rebalance_g2_{date}.executed.json",
        "signal_patterns": ["rebalance_g2_{date}.executed.json",
                            "rebalance_g2_{date}.plan.json"],
        "score_col": "total_new", "redline": 60.0, "top_n": 3,
    }


def main():
    global PASS, FAIL
    tmp = tempfile.mkdtemp(prefix="p23_chain_")
    orig_state, orig_nav = ENG.STATE_DIR, ENG.NAV_DIR
    orig_results = RP.RESULTS
    orig_load = SIG.load_candidates
    try:
        cfg = _cfg(tmp)
        plan = {"date": "20261104", "account_id": "67014907", "orders": [
            {"action": "BUY", "code": "603558.SH", "vol": 3500, "price": 11.53},
            {"action": "SELL", "code": "300223.SZ", "vol": 100, "price": 102.91},
            {"action": "BUY", "code": "603165.SH", "vol": 3400, "price": 11.77},
            {"action": "BUY", "code": "BAD.SH", "vol": 0, "price": 1.0},
        ]}
        snap = os.path.join(tmp, "rebalance_g2_20261104.executed.json")
        with io.open(snap, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False)

        # ---- A. 信号解析 ----
        got = SIG.load_plan_orders(snap, cfg)
        ck(len(got) == 2, "A1 只消费 2 条有效 BUY（SELL/vol=0 跳过）")
        ck(list(got.columns) == ["ts_code", "score", "plan_vol", "plan_px", "action"],
           "A1 列结构含定稿 vol/price")
        ck(got.iloc[0]["ts_code"] == "603558.SH" and got.iloc[0]["plan_vol"] == 3500,
           "A1 保持 plan 顺序（score 降序）")
        empty = os.path.join(tmp, "rebalance_g2_20261105.executed.json")
        with io.open(empty, "w", encoding="utf-8") as f:
            json.dump({"orders": []}, f)
        ge = SIG.load_plan_orders(empty, cfg)
        ck(len(ge) == 0 and "plan_vol" in ge.columns, "A2 空单返回列齐全空表（不清仓）")

        p = SIG.signal_path(cfg, pd.Timestamp("2026-11-04"))
        ck(os.path.basename(p) == "rebalance_g2_20261104.executed.json",
           "A3 优先读不可变快照")
        os.remove(snap)
        with io.open(os.path.join(tmp, "rebalance_g2_20261104.plan.json"), "w",
                     encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False)
        ck(SIG.signal_path(cfg, pd.Timestamp("2026-11-04")).endswith(".plan.json"),
           "A3 快照缺失回退 plan.json")
        dates = SIG.available_dates(cfg)
        ck(len(dates) == 2 and pd.Timestamp("2026-11-04") in dates,
           "A4 plan 模式能从文件名中段提取日期（旧 ^\\d{8} 正则做不到）")

        cands = SIG.load_candidates(cfg, pd.Timestamp("2026-11-04"))
        ck(cands is not None and "plan_vol" in cands.columns,
           "A5 load_candidates 对 .json 走 plan adapter")

        # ---- B. engine：run_key 前缀 + plan 直驱 ----
        ENG.STATE_DIR = os.path.join(tmp, "state")
        ENG.NAV_DIR = os.path.join(tmp, "results")
        g = {"start_capital": 100000.0, "slippage": 0.001, "deploy_pct": 0.98,
             "run_key": "chain", "exec_price_mult": {"buy": 1.003, "sell": 0.997}}
        ecfg = dict(cfg)
        ecfg.update({"account_id": "67014907", "hold_days": 15, "exit_mode": "live_trail",
                     "stop_loss": -0.07, "take_profit": 0.15, "trailing_pct": 0.08,
                     "trailing_activate_pct": 0.08, "posfilter": "",
                     "rebalance_mode": ""})
        eng = ENG.PaperEngine("g2", ecfg, g, StubPanel())
        ck(os.path.basename(eng.state_path) == "chain_g2_state.json", "B1 state 前缀隔离")
        ck(os.path.basename(eng.nav_path) == "chain_g2_nav.csv", "B1 nav 前缀隔离")
        ck(not os.path.exists(os.path.join(tmp, "state", "g2_state.json")),
           "B1 不碰旧 state（避开 70180771 账号戳冲突）")

        SIG.load_candidates = lambda c, d: SIG.load_plan_orders(
            os.path.join(tmp, "rebalance_g2_20261104.plan.json"), c)
        eng._prev_signal_date = lambda d: pd.Timestamp("2026-11-04")
        st = eng.empty_state()
        st2, rec = eng.step(pd.Timestamp("2026-11-05"), st=st)
        ck(st2["n_trades"] == 2, "B2 两条定稿 BUY 成交")
        ck(st2["positions"]["603558.SH"]["vol"] == 3500, "B2 用 plan.vol，不按 top_n 重算股数")
        px = st2["positions"]["603558.SH"]["buy_px"]
        ck(abs(px - round(11.53 * 1.003, 4)) < 1e-6, "B2 成交价 = 计划价×1.003 让价")
        ck(os.path.isfile(eng.nav_path), "B2 NAV 落 chain_ 前缀文件")
        with io.open(os.path.join(tmp, "results", "chain_g2_trades.csv"), "r",
                     encoding="utf-8-sig") as f:
            tr = f.read()
        ck("PLAN_BUY" in tr, "B2 成交原因标 PLAN_BUY")

        # 资金不足：不静默缩量
        g2 = dict(g)
        ecfg2 = dict(ecfg)
        eng2 = ENG.PaperEngine("g2_small", ecfg2, g2, StubPanel())
        st0 = eng2.empty_state()
        st0["cash"] = 1000.0
        st3, _ = eng2.step(pd.Timestamp("2026-11-05"), st=st0)
        ck(st3["n_trades"] == 0, "B3 资金不足不成交、不静默缩量")

        # ---- C. write_report ----
        RP.RESULTS = os.path.join(tmp, "report")
        os.makedirs(os.path.join(RP.RESULTS, "derived"), exist_ok=True)
        nav = pd.DataFrame([
            {"date": "2026-11-03", "total_asset": 100000.0, "cash": 100000.0},
            {"date": "2026-11-04", "total_asset": 100500.0, "cash": 20000.0},
            {"date": "2026-11-05", "total_asset": 101000.0, "cash": 20000.0},
        ])
        nav.to_csv(os.path.join(RP.RESULTS, "chain_g2_nav.csv"), index=False,
                   encoding="utf-8-sig")
        nav.to_csv(os.path.join(RP.RESULTS, "g2_nav.csv"), index=False,
                   encoding="utf-8-sig")   # 旧链文件必须不被读
        dnav = pd.DataFrame([{"date": "2026-11-05", "total_asset": 99829.0,
                              "trusted": True}])
        dnav.to_csv(os.path.join(RP.RESULTS, "derived", "derived_g2_nav.csv"),
                    index=False, encoding="utf-8")
        conf = {"strategies": {"g2": {"display_name": "G2 执行壳"}}}
        RP.write_report(conf, g, ["g2"])
        with io.open(os.path.join(RP.RESULTS, "paper_report.md"), "r",
                     encoding="utf-8") as f:
            rep = f.read()
        ck("现链实盘 NAV" in rep, "C1 报告含现链派生 NAV 段")
        ck("99829.0" in rep, "C1 读 derived/derived_g2_nav.csv（不是停更的 live_nav）")
        ck("run_key=chain" in rep, "C1 口径标注产物隔离")
        ck("101000" in rep or "101,000" in rep or "1.00%" in rep,
           "C1 纸面侧读 chain_g2_nav.csv")

        # ---- D. 静态契约 / BOM ----
        with io.open(os.path.join(P23, "config", "paper.yaml"), "r",
                     encoding="utf-8") as f:
            y = f.read()
        for key in ("run_key: chain", "exec_price_mult", "67014907",
                    "executed.json", "plan_mode: true"):
            ck(key in y, "D1 yaml 含 %s" % key)
        for name, path in (("P23", os.path.join(P23, "run_paper_daily.ps1")),
                           ("hub", os.path.join(os.path.dirname(P23), "..", "scripts",
                                                "qmt_signal_hub.ps1"))):
            with open(path, "rb") as f:
                head = f.read(9)
            ck(head.startswith(b"\xef\xbb\xbf"), "D2 %s ps1 有 BOM" % name)
            ck(not head.startswith(b"\xef\xbb\xbf\xef\xbb\xbf"),
               "D2 %s ps1 BOM 恰好 1 个" % name)
            with io.open(path, "r", encoding="utf-8-sig") as f:
                s = f.read()
            ck("p16_chain_edit_off" in s, "D2 %s ps1 有停机开关" % name)

        print("\n=== P23 现链切换分支矩阵：%d PASS / %d FAIL ===" % (PASS, FAIL))
        return 1 if FAIL else 0
    finally:
        SIG.load_candidates = orig_load
        ENG.STATE_DIR, ENG.NAV_DIR = orig_state, orig_nav
        RP.RESULTS = orig_results
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
