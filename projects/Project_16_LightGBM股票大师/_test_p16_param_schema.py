# coding: utf-8
"""B3 参数单一事实源回归（2026-11-29）。

覆盖：
  1. G2 / ENS / V1.3 默认值与现有实盘口径逐项一致；
  2. 环境变量覆盖走白名单且非法值/非法组合显式失败；
  3. 跨 profile 共享参数不一致时启动校验失败；
  4. 内置策略源码 SIGNAL_* 与 schema 的 AST 平价校验（含漂移检测）；
  5. g2_config / g2_ens_config / qmt_config 已不再各自解析参数。
"""
import copy
import importlib
import os
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
fails = []


def check(name, cond):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name)
        fails.append(name)


def raises(fn, exc=Exception):
    try:
        fn()
    except exc:
        return True
    except Exception:
        return False
    return False


import p16_param_schema as S

print("== 1. 默认值 ==")
allv = S.validate_all({})
check("g2 TOP_N=3 / HOLD_DAYS=15", allv["g2"]["top_n"] == 3 and allv["g2"]["hold_days"] == 15)
check("g2 信号 09:50/09:58 且启用", allv["g2"]["signal"]["hm"] == "09:50"
      and allv["g2"]["signal"]["deadline_hm"] == "09:58" and allv["g2"]["signal"]["enabled"] is True)
check("ens TOP_N=5 / HOLD_DAYS=10", allv["ens"]["top_n"] == 5 and allv["ens"]["hold_days"] == 10)
check("ens 信号 09:31/09:39 且关闭", allv["ens"]["signal"]["hm"] == "09:31"
      and allv["ens"]["signal"]["deadline_hm"] == "09:39" and allv["ens"]["signal"]["enabled"] is False)
check("v13 资金 10 万 / 2 只 / -7% 止损", allv["v13"]["start_capital"] == 100000
      and allv["v13"]["max_position_num"] == 2 and allv["v13"]["stop_loss_pct"] == -0.07)
check("G2/ENS 共享门控一致", allv["g2"]["tier_stop_pct"] == allv["ens"]["tier_stop_pct"] == -1.5
      and allv["g2"]["deploy_pct"] == allv["ens"]["deploy_pct"] == 0.98)

print("== 2. 环境变量覆盖 ==")
env = {
    "PF_MODE_G2": "lite",
    "PF_MODE_V13": "full",
    "GAP_HARD_PCT": "-6.0",
    "GAP_OPEN_PCT": "-4.0",
    "GAP_VR": "2.5",
    "G2_TIER_STOP": "-2.0",
    "G2_TIER_HALF": "-1.2",
}
ov = S.validate_all(env)
check("PF_MODE_G2 / PF_MODE_V13 生效",
      ov["g2"]["posfilter_mode"] == "lite" and ov["v13"]["posfilter_mode"] == "full")
check("GAP_* 三 profile 同步生效",
      ov["g2"]["gap_hard_pct"] == ov["ens"]["gap_hard_pct"] == ov["v13"]["gap_hard_pct"] == -6.0
      and ov["ens"]["gap_open_pct"] == -4.0 and ov["v13"]["gap_vr"] == 2.5)
check("G2_TIER_* 同时作用于 G2/ENS",
      ov["g2"]["tier_stop_pct"] == ov["ens"]["tier_stop_pct"] == -2.0
      and ov["g2"]["tier_half_pct"] == ov["ens"]["tier_half_pct"] == -1.2)
check("非法浮点显式失败", raises(lambda: S.validate_all({"GAP_HARD_PCT": "abc"}), S.ParamSchemaError))
check("非法整数显式失败", raises(lambda: S.validate_all({"G2_TIER_STOP": "x"}), S.ParamSchemaError))
check("GAP 阈值倒挂显式失败",
      raises(lambda: S.validate_all({"GAP_HARD_PCT": "-1", "GAP_OPEN_PCT": "-3"}),
             S.ParamSchemaError))
check("TIER 阈值非负显式失败", raises(lambda: S.validate_all({"G2_TIER_STOP": "0.5"}), S.ParamSchemaError))
check("未知 PF 模式显式失败", raises(lambda: S.validate_all({"PF_MODE_G2": "bogus"}), S.ParamSchemaError))

print("== 3. 跨 profile 一致性 ==")
saved = copy.deepcopy(S.PROFILES)
try:
    S.PROFILES["ens"]["redline"] = 61.0
    check("G2/ENS 红线不一致启动失败", raises(lambda: S.validate_all({}), S.ParamSchemaError))
finally:
    S.PROFILES = saved
saved = copy.deepcopy(S.PROFILES)
try:
    S.PROFILES["g2"]["signal"]["min_vol"] = 200
    check("内置 min_vol 与外部 min_order_vol 不一致失败",
          raises(lambda: S.validate_all({}), S.ParamSchemaError))
finally:
    S.PROFILES = saved
saved = copy.deepcopy(S.PROFILES)
try:
    S.PROFILES["g2"]["deploy_pct"] = 0.97
    check("deploy_pct != 1-reserve 失败", raises(lambda: S.validate_all({}), S.ParamSchemaError))
finally:
    S.PROFILES = saved

print("== 4. 内置源码 AST 平价 ==")
check("当前两个内置源码与 schema 一致", bool(S.validate_builtin_sources(profiles=("g2", "ens"))))
g2_src = os.path.join(HERE, "strategy", "strategy_p16_g2_selfcontained_src.py")
ens_src = os.path.join(HERE, "strategy", "strategy_p16_ens_selfcontained_src.py")
with open(g2_src, encoding="utf-8") as f:
    g2_text = f.read()
check("内存文本校验通过", bool(S.validate_builtin_source_text("g2", g2_text)))
drift = g2_text.replace("SIGNAL_TOP_N = 3", "SIGNAL_TOP_N = 4", 1)
check("SIGNAL_TOP_N 漂移被拦截",
      raises(lambda: S.validate_builtin_source_text("g2", drift), S.ParamSchemaError))
missing = g2_text.replace("SIGNAL_BATCH = 200", "SIGNAL_BATCH_TYPO = 200", 1)
check("SIGNAL_* 缺失被拦截",
      raises(lambda: S.validate_builtin_source_text("g2", missing), S.ParamSchemaError))
tmp = tempfile.mkdtemp()
try:
    bad = os.path.join(tmp, "g2_bad.py")
    with open(bad, "w", encoding="utf-8") as f:
        f.write(drift)
    check("文件路径漂移检测",
          raises(lambda: S.validate_builtin_sources(g2_path=bad, ens_path=ens_src,
                                                    profiles=("g2",)), S.ParamSchemaError))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("== 5. 配置文件已收敛 ==")
G = importlib.import_module("g2_config")
E = importlib.import_module("g2_ens_config")
Q = importlib.import_module("qmt_config")
check("g2_config 常量来自 schema",
      G.ACCOUNT_ID == "67014907" and G.TOP_N == 3 and G.HOLD_DAYS == 15
      and G.GAP_HARD_PCT == -5.0 and G.DEPLOY_PCT == 0.98)
check("g2_ens_config 常量来自 schema",
      E.ACCOUNT_ID == "67014907" and E.TOP_N == 5 and E.HOLD_DAYS == 10
      and E.TIER_STOP_PCT == -1.5 and E.HALF_DEPLOY_PCT == 0.50)
check("qmt_config 常量来自 schema",
      Q.ACCOUNT_ID == "67014907" and Q.START_CAPITAL == 100000
      and Q.MAX_POSITION_PCT == 0.50 and Q.STOP_LOSS_PCT == -0.07
      and Q.POSFILTER_MODE == "lite")
for fn in ("g2_config.py", "g2_ens_config.py", "qmt_config.py"):
    with open(os.path.join(HERE, fn), encoding="utf-8") as f:
        text = f.read()
    check("%s 不再各自解析 GAP_*" % fn, 'os.environ.get("GAP_HARD_PCT"' not in text)
    check("%s 不再各自解析 TIER" % fn, 'os.environ.get("G2_TIER_STOP"' not in text)
with open(os.path.join(HERE, "rebalance_ens.py"), encoding="utf-8") as f:
    re_text = f.read()
check("rebalance_ens 门控不再跨读 g2_config", "RBG.G.TIER_" not in re_text
      and "RBG.G.DEPLOY_PCT" not in re_text and "RBG.G.HALF_DEPLOY_PCT" not in re_text)

print("")
if fails:
    print("FAILED: %d" % len(fails))
    for name in fails:
        print("  - " + name)
    sys.exit(1)
print("PASS: all checks")
