# -*- coding: utf-8 -*-
r"""qmt_autodeploy 时段闸「沙箱免闸」判定的单元回归（2026-10-29）。

为什么要单独测：gate 的输入是**外部传入的路径串**（`--qmt-dir`），而 AGENTS 有一条硬规则
——外部路径必须先归一，否则 `D:/x` 与 `D:\x` 会静默失配，把沙箱当成主号去拦。这类失配
不抛异常、只在交易日白天表现为「明明该部署却 SKIP 时段闸」，极难从日志反推。
"""
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, r"D:\QuantLab\projects\Project_16_LightGBM股票大师")

import qmt_autodeploy as ad   # noqa: E402

fails = []


def check(name, cond):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name)
        fails.append(name)


S = r"D:\QMT交易端模拟"

check("G1 sandbox backslash path is exempt", ad.is_gate_exempt(S))
check("G2 forward slashes are normalized", ad.is_gate_exempt("D:/QMT交易端模拟"))
check("G3 trailing separator is dropped", ad.is_gate_exempt(S + "\\"))
check("G4 trailing forward separator", ad.is_gate_exempt("D:/QMT交易端模拟/"))
check("G5 case-insensitive (drive letter)", ad.is_gate_exempt("d:\\QMT交易端模拟"))

check("G6 主号 is NOT exempt", not ad.is_gate_exempt(r"D:\国金QMT交易端模拟"))
check("G7 交易版 is NOT exempt", not ad.is_gate_exempt(r"D:\国金证券QMT交易端"))
check("G8 a subdir must NOT match", not ad.is_gate_exempt(S + r"\python"))
check("G9 prefix-eater (X2) must NOT match", not ad.is_gate_exempt(r"D:\QMT交易端模拟X"))
check("G10 empty / None must not crash", not ad.is_gate_exempt("") and not ad.is_gate_exempt(None))

# 时段窗口本身的行为没变（只有「谁被拦」变了）
import datetime as dt
t_in = dt.datetime(2026, 10, 29, 10, 0).timetuple()
t_out = dt.datetime(2026, 10, 29, 20, 0).timetuple()
check("G11 10:00 is inside the block window", ad.in_block_window(t_in))
check("G12 20:00 is outside", not ad.in_block_window(t_out))
check("G13 production sandbox constant unchanged", ad.SANDBOX_DIR == S)

# ★ 2026-11-04（T-20261104-004 A7）：交易版绝对禁区硬护栏。
#   与 check_running_tag.FORBIDDEN_DIR 同款归一，覆盖各种路径形态 + 前缀陷阱。
T = r"D:\国金证券QMT交易端"
check("F1 交易版根目录硬拒", ad.is_forbidden_client(T))
check("F2 正斜杠归一", ad.is_forbidden_client("D:/国金证券QMT交易端"))
check("F3 尾分隔符归一", ad.is_forbidden_client(T + "\\"))
check("F4 尾正斜杠归一", ad.is_forbidden_client("D:/国金证券QMT交易端/"))
check("F5 子目录也硬拒", ad.is_forbidden_client(T + r"\python"))
check("F6 大小写不敏感", ad.is_forbidden_client("d:\\国金证券QMT交易端"))
check("F7 相似前缀目录不误拒（X2）", not ad.is_forbidden_client(T + "X"))
check("F8 相似前缀 2 不误拒", not ad.is_forbidden_client(r"D:\国金证券QMT交易端模拟"))
check("F9 沙箱不误拒", not ad.is_forbidden_client(S))
check("F10 主号不误拒", not ad.is_forbidden_client(r"D:\国金QMT交易端模拟"))
check("F11 空/None 不崩", not ad.is_forbidden_client("") and not ad.is_forbidden_client(None))
check("F12 FORBIDDEN_DIR 常量与 AGENTS 一致", ad.FORBIDDEN_DIR == T)
check("F13 main 里护栏在 isdir 之前（源码顺序）",
      open(ad.__file__, encoding="utf-8").read().index("if is_forbidden_client(args.qmt_dir)")
      < open(ad.__file__, encoding="utf-8").read().index('if not os.path.isdir(args.qmt_dir)'))

_N = 13 + 13
print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS (%d checks)" % _N)
sys.exit(0)
