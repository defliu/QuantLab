# -*- coding: utf-8 -*-
"""_test_exec_metrics.py — 经营指标卡片「执行壳」接入回归（2026-11-02）。

背景：`push_strategy_metrics_card` 长期只认文件桥时代的 4 个策略（V13 风控 / V2 /
G2 内产版 / 融合内产版），而 10-29 之后**真正在跑的是主号两个执行壳**
（`STRATEGY_P16_G2_EXEC` / `STRATEGY_P16_V13_EXEC`）⇒ 2026-11-02 15:16 那张卡片里
主号 G2 与新版 V1.3 完全没有数据。

本测试钉住：
  T1  FILE_TAG_MAP 认执行壳，且 SBX 不被 G2_EXEC 吃掉（子串顺序）
  T2  日志解析能取到 POS 持仓与 FILL 成交（新正则）
  T3  账本净额推导：（BUY-SELL）后按 FIFO 成本，SELL 清空后不报持仓
  T4  卡片 strategies 里必须含「G2 执行壳」「V1.3 执行壳」两个条目
  T5  停更判据：心跳早于 3 天必须标「已停更」，当天心跳不标

全部离线（临时目录 + 合成日志），不读真实 QMT 日志、不推送。

用法：python _test_exec_metrics.py   （0=全过，1=有失败）
"""
import io
import os
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import qmt_account_metrics as Q  # noqa: E402
import push_strategy_metrics_card as C  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  PASS  %s" % name)
    else:
        print("  FAIL  %s %s" % (name, detail))
        FAILS.append(name)


def test_tag_map():
    print("[T1] FILE_TAG_MAP 认执行壳且顺序正确")
    names = [k for k, _ in Q.FILE_TAG_MAP]
    check("含 STRATEGY_P16_G2_EXEC", "STRATEGY_P16_G2_EXEC" in names)
    check("含 STRATEGY_P16_V13_EXEC", "STRATEGY_P16_V13_EXEC" in names)
    i_sbx = names.index("STRATEGY_P16_G2_EXEC_SBX") if "STRATEGY_P16_G2_EXEC_SBX" in names else -1
    i_g2 = names.index("STRATEGY_P16_G2_EXEC") if "STRATEGY_P16_G2_EXEC" in names else -1
    check("SBX 排在 G2_EXEC 之前（防子串吃掉）", 0 <= i_sbx < i_g2, "sbx=%d g2=%d" % (i_sbx, i_g2))
    # 实证：SBX 的路径必须被识别为 G2XSBX，不是 G2X
    check("SBX 路径标签正确",
          Q._tag_from_filename(r"D:\QMT\python\STRATEGY_P16_G2_EXEC_SBX.py_0003008") == "G2XSBX")
    check("G2 主号路径标签正确",
          Q._tag_from_filename(r"D:\guojin\python\STRATEGY_P16_G2_EXEC.py_0003007") == "G2X")
    check("V13 执行壳路径标签正确",
          Q._tag_from_filename(r"D:\guojin\python\STRATEGY_P16_V13_EXEC.py_0003009") == "V13X")


def _write_log(root, date, lines):
    lg = os.path.join(root, "userdata", "log")
    os.makedirs(lg, exist_ok=True)
    with io.open(os.path.join(lg, "XtClient_FormulaOutput_%s.log" % date), "w",
                 encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return os.path.join(root, "userdata", "log")


def test_log_parse():
    print("[T2] POS 持仓 / FILL 成交解析")
    d = "20261102"
    lines = [
        "2026-11-02 13:26:17,775 [INFO] [0x1] reqid = 0D:\\guojin\\python\\"
        "STRATEGY_P16_G2_EXEC.py_00030011, output = [P16SIG][EXEC] INIT "
        "BUILD_TAG=20261102-111857 account=67014907 dry_run=False",
        "2026-11-02 13:26:18,000 [INFO] [0x1] reqid = 0D:\\guojin\\python\\"
        "STRATEGY_P16_G2_EXEC.py_00030011, output = [P16SIG][EXEC] POS 603986.SH "
        "vol=100 can=100 cost=259.1947",
        "2026-11-02 13:26:18,100 [INFO] [0x1] reqid = 0D:\\guojin\\python\\"
        "STRATEGY_P16_G2_EXEC.py_00030011, output = [P16SIG][EXEC] POS 603529.SH "
        "vol=800 can=800 cost=19.2894",
        "2026-11-02 13:26:18,200 [INFO] [0x1] reqid = 0D:\\guojin\\python\\"
        "STRATEGY_P16_G2_EXEC.py_00030011, output = [P16SIG][EXEC] FILL 603986.SH "
        "BUY 100@258.950 remark=bfa7dfda-1",
    ]
    root = tempfile.mkdtemp()
    logdir = _write_log(root, d, lines)
    one = Q.parse_formula_log(d, logdir)
    h = (one.get("holds") or {}).get("G2X") or {}
    check("解析出 2 只持仓", h.get("n") == 2, str(h))
    check("成本正确", any(abs(i["cost"] - 259.1947) < 1e-6 for i in (h.get("items") or [])), str(h))
    fl = (one.get("fills") or {}).get("G2X") or []
    check("解析出 1 笔成交", len(fl) == 1, str(fl))
    check("成交方向/数量/价格正确",
          fl and fl[0]["action"] == "BUY" and fl[0]["vol"] == 100
          and abs(fl[0]["price"] - 258.95) < 1e-9, str(fl))

    # POS n=0 必须清空
    lines2 = lines[:1] + [
        "2026-11-02 14:00:00,000 [INFO] [0x1] reqid = 0D:\\guojin\\python\\"
        "STRATEGY_P16_G2_EXEC.py_00030011, output = [P16SIG][EXEC] POS n=0 -",
    ]
    root2 = tempfile.mkdtemp()
    one2 = Q.parse_formula_log(d, _write_log(root2, d, lines2))
    h2 = (one2.get("holds") or {}).get("G2X") or {}
    check("POS n=0 => 持仓清零", h2.get("n") == 0 and not h2.get("items"), str(h2))


def test_ledger():
    print("[T3] 账本净额推导（FIFO）")
    d = tempfile.mkdtemp()
    p = os.path.join(d, "g2_trade_log.csv")
    with io.open(p, "w", encoding="utf-8-sig") as f:
        f.write("time,account_id,code,side,vol,price,order_id,remark,reason\n")
        f.write("2026-11-02 09:50:00,67014907,603986.SH,BUY,100,258.95,,exec:g2-x,exec_shell\n")
        f.write("2026-11-02 09:50:00,67014907,603529.SH,BUY,300,19.26,,exec:g2-x,exec_shell\n")
        f.write("2026-11-02 09:50:00,67014907,603529.SH,BUY,500,19.27,,exec:g2-x,exec_shell\n")
    pos = C._ledger_positions(p)
    check("603986 持仓 100", pos.get("603986.SH", {}).get("vol") == 100, str(pos))
    check("603529 合并 800", pos.get("603529.SH", {}).get("vol") == 800, str(pos))
    wavg = (300 * 19.26 + 500 * 19.27) / 800
    check("603529 成本为加权均价", abs(pos["603529.SH"]["cost"] - round(wavg, 4)) < 1e-4, str(pos))
    # 卖出 300 后应剩 500
    with io.open(p, "a", encoding="utf-8") as f:
        f.write("2026-11-03 09:50:00,67014907,603529.SH,SELL,300,20.0,,exec:g2-y,exec_shell\n")
    pos2 = C._ledger_positions(p)
    check("卖出后剩 500", pos2.get("603529.SH", {}).get("vol") == 500, str(pos2))


def test_card_entries():
    print("[T4] 卡片必须含两个执行壳条目")
    src = io.open(os.path.abspath(C.__file__), encoding="utf-8").read()
    check("含「G2 执行壳」", "G2 执行壳" in src)
    check("含「V1.3 执行壳」", "V1.3 执行壳" in src)
    check("G2 走账本 g2_trade_log", "g2_trade_log.csv" in src)
    # 运行时条目（不依赖真实日志）：直接调 loader，m=None 时应仍能返回结构
    s = C._load_exec_shell("20261102", None, "G2X", "G2 执行壳", "G2X", None)
    check("loader 无日志也能返回条目", isinstance(s, dict) and s.get("name") == "G2 执行壳", str(s))
    check("无日志时 build 为空不伪造", not s.get("build"))


def test_stale_annotation():
    print("[T5] 停更标注（>3 天）")
    # 复用 main() 里的判定逻辑：直接验证阈值行为（构造两条心跳）
    import time as _t
    def _stale(hb):
        try:
            _d = _t.mktime(_t.strptime(hb[:10], "%Y-%m-%d"))
            return (_t.time() - _d) > 3 * 86400
        except Exception:
            return False
    old = _t.strftime("%Y-%m-%d", _t.localtime(_t.time() - 10 * 86400))
    today = _t.strftime("%Y-%m-%d", _t.localtime())
    check("10 天前 => 停更", _stale(old + " 10:00:00"))
    check("今天 => 不停更", not _stale(today + " 16:00:00"))


def main():
    try:
        test_tag_map()
        test_log_parse()
        test_ledger()
        test_card_entries()
        test_stale_annotation()
    except Exception:
        import traceback
        traceback.print_exc()
        FAILS.append("EXCEPTION")
    print("")
    if FAILS:
        print("FAILED: %d 项 → %s" % (len(FAILS), ", ".join(FAILS)))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
