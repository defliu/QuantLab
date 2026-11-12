# coding=utf-8
"""执行壳「下单实时价让价」回归（2026-11-12, T-20261112-002）。

背景：11-12 V1.3 计划 09:42 落盘（计划价 600487=44.97 / 600522=24.72），
执行壳 09:46 才下单却拿这个 4 分钟前的计划价 ×1.003 挂限价（45.10 / 24.79）。
两只开盘急拉（最高 46.90 / 25.29），BUY 限价低于市价 → 600522 拖到 10:50
才穿价成交、600487 全天未成交。修复：限价基准改为下单时刻 get_full_tick 实时价。

纯离线：import 构建产物（GBK），桩化 C.get_full_tick / passorder，不连 QMT、不推卡。
用法：D:/Python311/python.exe _test_exec_limit_price.py  (0=全过 / 1=有失败)
"""
import importlib.util
import io
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
PROD = os.path.join(HERE, "build", "strategy_p16_g2_exec.py")

spec = importlib.util.spec_from_file_location("p16_exec_lp", PROD)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


def slip(action, base, bps=30):
    k = 1.0 + bps / 10000.0 if action == "BUY" else 1.0 - bps / 10000.0
    return round(base * k, 2)


# ---------------- L1 纯函数 _resolve_limit_price ----------------
print("[L1] _resolve_limit_price 纯函数")
R = mod._resolve_limit_price
# 有有效实时价 → 用实时价让价（核心修复）
px, src = R("BUY", 44.97, 45.80)
check("L1 BUY 用实时价让价", px == slip("BUY", 45.80) and src == "tick", "%s %s" % (px, src))
px, src = R("SELL", 24.72, 25.10)
check("L1 SELL 用实时价让价", px == slip("SELL", 25.10) and src == "tick", "%s %s" % (px, src))
# 11-12 事故复现：计划价陈旧、实时价上冲，必须按实时价挂单（不再是 45.10/24.79）
px, src = R("BUY", 44.97, 46.50)   # 偏离 >5% 触发护栏，见下
px2, src2 = R("BUY", 44.97, 45.30)  # 偏离 0.7% 内，用实时价
check("L1 计划价44.97/实时45.30 -> 按实时价 45.44（非旧 45.10）",
      px2 == slip("BUY", 45.30) and px2 != slip("BUY", 44.97), "%s" % px2)
# 无实时价 → 回退计划价（旧行为，取价失败不能瞎挂）
px, src = R("BUY", 44.97, 0.0)
check("L1 tick=0 回退计划价", px == slip("BUY", 44.97) and src == "plan", "%s %s" % (px, src))
px, src = R("BUY", 44.97, 0.5)   # 低于 TICK_MIN_PRICE 视为脏值
check("L1 tick<1 视为无效回退计划价", px == slip("BUY", 44.97) and src == "plan", "%s %s" % (px, src))
# 偏离护栏：脏 tick / 除权 / 串码 → 回退计划价，绝不挂到涨停
px, src = R("BUY", 44.97, 51.51)  # +14.5% > 5%
check("L1 实时价偏离>5% 回退计划价（防脏tick挂飞）",
      px == slip("BUY", 44.97) and src == "plan", "%s %s" % (px, src))
px, src = R("BUY", 44.97, 46.50)  # +3.4% 内仍用实时
check("L1 偏离<5% 仍用实时价", src == "tick" and px == slip("BUY", 46.50), "%s %s" % (px, src))
# 无计划价但有实时价 → 用实时价
px, src = R("SELL", 0.0, 25.10)
check("L1 无计划价有实时价 -> 用实时价", px == slip("SELL", 25.10) and src == "tick", "%s %s" % (px, src))
# 全无效 → 0.0（调用方退回 PRTYPE_LATEST）
px, _ = R("BUY", 0.0, 0.0)
check("L1 全无效返回0（回退最新价类型）", px == 0.0, str(px))
px, _ = R("BUY", None, "bad")
check("L1 非数值入参不崩", px == 0.0, str(px))
# 让价方向不反
check("L1 BUY 让价高于实时价", R("BUY", 10.0, 10.0)[0] > 10.0)
check("L1 SELL 让价低于实时价", R("SELL", 10.0, 10.0)[0] < 10.0)


# ---------------- L2 _limit_price / _tick_price ----------------
print("[L2] _limit_price 用实时价 + _tick_price 取价兜底")
px, src = mod._limit_price({"action": "BUY", "price": 44.97}, tick_price=45.80)
check("L2 _limit_price 传 tick 用实时", px == slip("BUY", 45.80) and src == "tick")
px, src = mod._limit_price({"action": "BUY", "price": 44.97})
check("L2 _limit_price 不传 tick 等价旧行为", px == slip("BUY", 44.97) and src == "plan")


class _TickC(object):
    def __init__(self, px): self.px = px
    def get_full_tick(self, codes):
        return {codes[0]: {"lastPrice": self.px}}


class _BoomC(object):
    def get_full_tick(self, codes):
        raise RuntimeError("行情服务不可达")


check("L2 _tick_price 正常取价", mod._tick_price(_TickC(45.80), "600487.SH") == 45.80)
check("L2 _tick_price 异常返回0不抛", mod._tick_price(_BoomC(), "600487.SH") == 0.0)
check("L2 _tick_price 空表返回0", mod._tick_price(_TickC(0.0), "600487.SH") == 0.0)


# ---------------- L3 _place 端到端：限价来自实时 tick ----------------
print("[L3] _place 端到端：passorder 收到的 px 来自实时价")
_calls = []
# passorder 是 QMT 运行时注入的全局函数，import 时模块里没有这个名字 → 测试里注入桩
_had_passorder = hasattr(mod, "passorder")
_orig_passorder = getattr(mod, "passorder", None)


def _spy_passorder(op, otype, acct, code, prtype, price, vol, sname, quick, uid, C):
    _calls.append({"op": op, "prtype": prtype, "px": price, "code": code, "uid": uid})
    return 0


mod.passorder = _spy_passorder
try:
    mod.DRY_RUN = False
    leg = {"action": "BUY", "code": "600487.SH", "vol": 300, "price": 44.97,
           "remark": "v13-20261112-abc-4", "uid": "abc-4", "reason": "新晋"}
    ret, px, prtype = mod._place(_TickC(45.80), leg)
    check("L3 实时价45.80 -> 挂45.94（非旧45.10）",
          px == slip("BUY", 45.80) and _calls[-1]["px"] == slip("BUY", 45.80),
          "px=%s call=%s" % (px, _calls[-1]))
    check("L3 prtype=11 指定价", prtype == mod.PRTYPE_LIMIT == 11)
    check("L3 pxsrc 标注 tick", mod._g.get("last_px_src") == "tick", str(mod._g.get("last_px_src")))
    # 取价失败回退计划价，不崩、仍下单
    ret2, px2, prtype2 = mod._place(_BoomC(), leg)
    check("L3 取价失败回退计划价仍下单",
          px2 == slip("BUY", 44.97) and mod._g.get("last_px_src") == "plan",
          "px=%s" % px2)
    # remark/uid 仍正确传递（成交归属不受影响）
    check("L3 remark/uid 不变（归属不破）",
          _calls[-1]["uid"] == "abc-4")
    # SELL 方向也用实时价
    leg_s = dict(leg, action="SELL", price=24.72, code="600522.SH")
    mod._place(_TickC(25.10), leg_s)
    check("L3 SELL 用实时价让价", _calls[-1]["px"] == slip("SELL", 25.10), str(_calls[-1]))
finally:
    if _had_passorder:
        mod.passorder = _orig_passorder
    else:
        del mod.passorder


# ---------------- L4 源码/产物护栏 ----------------
print("[L4] 产物护栏")
src = io.open(PROD, encoding="gbk").read()
check("L4 产物含 _resolve_limit_price", "def _resolve_limit_price(" in src)
check("L4 产物 _place 调用 get_full_tick 取实时价", "_tick_price(C, leg[\"code\"])" in src)
check("L4 产物 ORDER 日志标 pxsrc", "pxsrc=" in src)
check("L4 未引入撤单/重挂（本方案零新API）",
      "can_cancel_order(" not in src and "def _cancel" not in src
      and "def _replace" not in src and " cancel(" not in src)
check("L4 首行 # coding=gbk", src.splitlines()[0].strip() == "# coding=gbk")
import re
tags = re.findall(r'BUILD_TAG\s*=\s*"(\d{8}-\d{6})"', src)
check("L4 BUILD_TAG 恰1处且格式正确", len(tags) == 1 and tags[0] != "20261106-165616", str(tags))

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
