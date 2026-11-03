# coding: utf-8
"""盘中异动检测（DE 保障 #5，2026-09-11 立）：交易日 09:30–15:10 每 30 分钟巡检。

★ 活口径重写（2026-11-03，T-20261103-005 B）：旧版全部读文件桥产物——
  heart_*.json（10-16 冻结）、cmd/positions_cfg_*.json（CfgPremarket 已停用）、
  state/positions_*.json 快照（桥停写）——deveco 协议一恢复，DE Intraday 就会
  每 30 分钟被「心跳 155 万秒未刷新」类假信号打一次（11-03 实测 de_intraday log
  触发行：G2/ENS/V13 三条假心跳 + ENS 持仓波动）。全部换活口径：
  1) hub 心跳：GET http://127.0.0.1:58610/health（hub 09:15–15:10 常驻），
     不可达 = 异常；路由 g2/g2sbx/v13 的 ok=False 在 09:45 后才算异常
     （09:36–09:42 计划才落盘，09:45 前无信号属正常时序）。
  2) 持仓波动：G2 = data/rebalance_g2/g2_hold_dates.json（hub /report 维护）；
     V1.3 = data/qmt_trade_log.csv 累计净持仓（BUY-/SELL+）；ENS 已搁置
     （2026-10-30）不检；任一持仓单日 |涨跌幅| ≥ VOLATILITY% → 异动。
  3) 旧「账户快照持仓意外消失」检查随文件桥废止一并移除——持仓一致性由
     reconcile_g2.py（活口径对账）与 p16_close_report 每日覆盖。

输出：stdout 打印异常清单；退出码 0=无异常，2=有异常（供 ps1 判断是否触发 DE 归因）。
"""
import csv
import json
import os
import sys
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
HUB_HEALTH_URL = "http://127.0.0.1:58610/health"
HUB_ROUTES = ("g2", "g2sbx", "v13")
ROUTE_OK_GRACE_HM = 945  # 09:45 前路由无信号不算异常（计划 09:36–09:42 落盘）
VOLATILITY_PCT = 5.0
G2_HOLD_DATES = os.path.join(HERE, "data", "rebalance_g2", "g2_hold_dates.json")
V13_LEDGER = os.path.join(HERE, "data", "qmt_trade_log.csv")


def _hub_health(timeout=5):
    """GET hub /health，返回 dict；不可达返回 None。"""
    try:
        req = urllib.request.Request(HUB_HEALTH_URL,
                                     headers={"User-Agent": "p16-guard/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _now_hm():
    return int(os.environ.get("P16_FAKE_HM") or
               __import__("time").strftime("%H%M"))


def _g2_holdings():
    """G2 当前持仓 {code: 建仓日}；读不到返回 {}。"""
    try:
        with open(G2_HOLD_DATES, encoding="utf-8") as f:
            d = json.load(f)
        return dict(d.get("hold_dates") or {})
    except Exception:
        return {}


def _v13_holdings():
    """V1.3 账本累计净持仓 {code: vol}（BUY 累加 / SELL 累减，≤0 剔除）。

    账本格式（v13 列式）：time,code,side,vol,price,score,order_id,account_id。
    只认 67014907 行，防跨账号串读。
    """
    pos = {}
    try:
        with open(V13_LEDGER, encoding="utf-8") as f:
            for row in csv.reader(f):
                if len(row) < 4 or row[0].strip().lower() == "time":
                    continue
                code = row[1].strip()
                side = row[2].strip().upper()
                try:
                    vol = int(float(row[3]))
                except ValueError:
                    continue
                if len(row) >= 8 and row[7].strip() and row[7].strip() != "67014907":
                    continue
                if not code or vol <= 0:
                    continue
                pos[code] = pos.get(code, 0) + (vol if side == "BUY" else -vol)
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return {c: v for c, v in pos.items() if v > 0}


def _quote(code):
    """腾讯行情 (price, pre_close)。失败返回 None。"""
    try:
        sym = code.split(".")[0]
        ex = code.split(".")[1].lower()
        url = "http://qt.gtimg.cn/q=%s%s" % (ex, sym)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=5).read().decode("gbk", errors="ignore")
        f = raw.split("~")
        if len(f) > 4:
            return float(f[3]), float(f[4])
    except Exception:
        pass
    return None


def main():
    anomalies = []
    # 1) hub 心跳（活口径）
    health = _hub_health()
    if health is None:
        anomalies.append("[hub] 58610 /health 不可达（hub 未启动？看 Quant_P16_SignalHub_Start / qmt_signal_hub.ps1 -Mode Status）")
    else:
        routes = {r.get("key"): r for r in (health.get("routes") or [])}
        if _now_hm() >= ROUTE_OK_GRACE_HM:
            for key in HUB_ROUTES:
                r = routes.get(key)
                if r is None:
                    anomalies.append("[hub] /health 缺路由 %s（hub 版本不符？）" % key)
                elif not r.get("ok"):
                    anomalies.append("[hub] 路由 %s 无可用信号（reason=%s）" % (key, r.get("reason")))
    # 2) 持仓单日波动（活口径：G2 hold_dates + V1.3 账本净持仓）
    holdings = [("[G2]", c) for c in sorted(_g2_holdings())]
    holdings += [("[V1.3]", c) for c in sorted(_v13_holdings())]
    for tag, code in holdings:
        q = _quote(code)
        if not q or q[1] <= 0:
            continue
        chg = (q[0] / q[1] - 1.0) * 100.0
        if abs(chg) >= VOLATILITY_PCT:
            anomalies.append("[持仓] %s %s 单日 %+.2f%%（现价 %.2f）" % (tag, code, chg, q[0]))
    if not anomalies:
        print("[OK] 盘中无异常（hub=%s，持仓 %d 只）" % ("up" if health else "down", len(holdings)))
        return 0
    print("盘中异动 %d 项：" % len(anomalies))
    for a in anomalies:
        print("  ⚠ " + a)
    return 2


if __name__ == "__main__":
    sys.exit(main())
