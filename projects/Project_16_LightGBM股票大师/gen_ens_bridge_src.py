# coding: utf-8
"""由 G2 信号内产版源码生成 ENS 源码（spec §4.3：逐字同构，仅标识/参数不同）。

替换清单（行为相关全部显式列出，防止遗漏）：
  标识: P16G2I->P16ENSI / bridge 目录 / G2_CODES->ENS_CODES / 文件头
  参数: 信号时点 09:50->09:31（ENS 换仓时点）/ deadline 09:58->09:39
        TOP_N 3->5（g2_ens_config）/ HOLD_DAYS 15->10（g2_ens_config）
        SIGNAL_ENABLED：按 ENS schema 关闭（G2 是沙箱直连口径，不能照抄）
        ONE_SHOT_TOPUP_DATE：置空（G2 11-27 拍板的一次性补仓是 G2 专属资金动作，
        ENS 是 5 只票、另一套池子，不能继承；与具体日期无关）
  备注: p16_g2_new/p16_g2_risk -> p16_ens_new/p16_ens_risk
        （2026-11-25 补：原清单完全没覆盖，生成的 ENS 会与 G2 抢认委托）
  回报: /report/g2sbx -> /report/ens、strategy=Project_16_g2 -> Project_16_ens
        （2026-11-25 补：原清单完全没覆盖，ENS 成交会串写沙箱账本）
  注释: g2_config.->g2_ens_config. / rebalance_g2.->rebalance_ens.

用法:
  python gen_ens_bridge_src.py                          # 生成并写出
  python gen_ens_bridge_src.py --check                  # 只比对现有 ENS 源，有漂移 exit 1
  python gen_ens_bridge_src.py --allow-signal-import    # G2 已开内置信号时仍允许生成（默认拒绝）

⚠️ 2026-11-25 现状：ENS 源早已不是「逐字同构」的产物——它被手工维护过
   （自己的 remark、缺 G2 的 [CALIBER] 段与成交回报函数）。直接重生成会覆盖那些
   人工改动，所以落盘前必须先跑 --check 逐块复核。
"""
import argparse
import difflib
import io
import os
import re

import p16_param_schema as SCHEMA

HERE = os.path.dirname(os.path.abspath(__file__))
G2 = os.path.join(HERE, "strategy", "strategy_p16_g2_selfcontained_src.py")
ENS = os.path.join(HERE, "strategy", "strategy_p16_ens_selfcontained_src.py")

_G2_SIG = SCHEMA.load_profile("g2")["signal"]
_ENS_SIG = SCHEMA.load_profile("ens")["signal"]

# (old, new) 顺序敏感：参数行在前，标识在后
REPLACEMENTS = [
    # ---- 文件头 ----
    ("g2 大QMT 文件桥 · 内置执行器", "融合(ensemble) 大QMT 文件桥 · 内置执行器"),
    # ---- 信号参数（g2_ens_config 权威值）----
    # SIGNAL_ENABLED 必须按 ENS schema 落地：G2 源 2026-11-25 起为 True（沙箱直连口径），
    # 照抄会让 ENS 也开内置信号，而 hub 目前没有 /report/ens 路由（成交 404 堆 pending）。
    ('SIGNAL_ENABLED = %s' % _G2_SIG["enabled"],
     'SIGNAL_ENABLED = %s' % _ENS_SIG["enabled"]),
    ('SIGNAL_HM = "%s"' % _G2_SIG["hm"],
     'SIGNAL_HM = "%s"' % _ENS_SIG["hm"]),
    ('SIGNAL_DEADLINE_HM = "%s"' % _G2_SIG["deadline_hm"],
     'SIGNAL_DEADLINE_HM = "%s"' % _ENS_SIG["deadline_hm"]),
    ('SIGNAL_TOP_N = %d                  # g2_config.TOP_N（等权目标只数）' % _G2_SIG["top_n"],
     'SIGNAL_TOP_N = %d                  # g2_ens_config.TOP_N（等权目标只数，2026-09-21 拍板 2->5）' % _ENS_SIG["top_n"]),
    ('SIGNAL_HOLD_DAYS = %d              # g2_config.HOLD_DAYS 持有期' % _G2_SIG["hold_days"],
     'SIGNAL_HOLD_DAYS = %d              # g2_ens_config.HOLD_DAYS 持有期（对齐回测 N=10）' % _ENS_SIG["hold_days"]),
    ("# 信号时点（HH:MM，对齐原 09:50 G2 换仓任务）与执行窗口",
     "# 信号时点（HH:MM，对齐原 09:31 ENS 换仓任务）与执行窗口"),
    ("#   方案 §4.2 Step2：信号引擎内移到 handlebar 时间闸门（09:50 对齐原换仓时点），",
     "#   方案 §4.2 Step2 + §4.3：信号引擎内移到 handlebar 时间闸门（09:31 对齐原换仓时点），"),
    # ---- 注释中的口径引用（全局替换，覆盖 build_plan/_calc_tier/_count_trade_days 各处）----
    ("g2_config.", "g2_ens_config."),
    ("rebalance_g2.", "rebalance_ens."),
    ("build_p16_g2_selfcontained.py", "build_p16_ens_selfcontained.py"),
    # ---- 持仓白名单常量（2026-11-25：原清单钉的是 ("605098.SH","000607.SZ")，
    #      主源早已改为空元组 → 生成器恒中止。改为整词替换，常量行/散文/循环一并覆盖）----
    ("G2_CODES", "ENS_CODES"),
    # ---- 委托备注（2026-11-25 补：原清单完全漏掉，生成的 ENS 会与 G2 抢认委托）----
    #   remark 是策略认领「自己的委托」的唯一凭据：同账号并存时若两者相同，
    #   白名单反推与 risk_sold 去重会互相串号 → 漏止损 / 重复卖出。
    ("p16_g2_new", "p16_ens_new"),
    ("p16_g2_risk", "p16_ens_risk"),
    # ---- 成交回报路由（ENS 绝不能指向 G2 沙箱路由，否则成交串写别人账本）----
    #   整词替换而非只改 URL 行：注释里也有 /report/g2sbx 字样，留着会误导排障。
    #   ⚠️ hub 目前没有 /report/ens 路由，ENS 真开信号前必须先补，否则成交 404 堆 pending。
    ("g2sbx", "ens"),
    # 上报体里的策略标签（hub 原样写进 hold_dates JSON，串了会让账本归属错乱）
    ('"strategy": "Project_16_g2"', '"strategy": "Project_16_ens"'),
    # ---- 桥目录 / 日志前缀 / 模式标签 ----
    ('BRIDGE_DIR = "D:/QMT_POOL/g2_bridge"', 'BRIDGE_DIR = "D:/QMT_POOL/p16_ensemble_bridge"'),
    ("mode=自闭环信号内产(零文件) bridge=", "mode=自闭环信号内产(零文件) bridge="),
    # ---- ENS 候选口径说明（融合 rank 分数沙箱内不可得，按拍板用 B21 prob）----
    ("# 简化红线（拍板：内移版只带 prob + 简化红线；F2/F5/F6 沙箱内不可得）",
     "# 简化红线（拍板：内移版只带 prob + 简化红线；F2/F5/F6 沙箱内不可得）\n"
     "# ★ ENS 臂口径说明：外部管道的融合分 ens = rank(v3_enh 模型) 与 rank(G2) 均值，\n"
     "#   其中 v3_enh 43 特征含 22 个沙箱外特征（资金流/北向/板块），不可内移；\n"
     "#   按拍板「内移版只带 prob + 简化红线」，ENS 内移版同样用 B21 prob 排序。\n"
     "#   与外部融合分的差异由 s4-5e 信号对齐 diff 量化。"),
]

# 最后统一做前缀替换（P16G2 -> P16ENS）
# 2026-10-20 改名（T-20261020-004）：日志前缀 P16G2I / P16ENSI（I = 信号内产 internal）
# ⚠️ 顺序敏感：必须先换长串 P16G2I，再换裸 P16G2（否则 P16G2I -> P16ENSI 会被
#    裸 P16G2 规则先命中变成 P16ENSI 后再无 I，或产生 P16ENSII 之类错位）。
PREFIX_REPL = [("P16G2I", "P16ENSI"), ("P16G2", "P16ENS")]

# 防呆：产物里不允许残留的 G2 专属标识
# 2026-11-25 加 p16_g2_ / g2sbx：备注与回报路由串号是同账号并存时最危险的形态，
# 比日志前缀串号严重得多（会直接写错账本 / 认错委托）。
RESIDUAL_TOKENS = ("P16G2I", "P16G2", "g2_bridge", "G2_CODES", "ENS_HOLDS",
                   "p16_g2_", "g2sbx")

# G2 的一次性补仓（ONE_SHOT_TOPUP_DATE）是 G2 专属资金动作：把 G2 那 3 只持仓补到等权。
# ENS 是 5 只票、另一套池子，继承等于凭空加一次没人批过的补仓。与具体日期无关：
# 无论 G2 源把日期设成哪一天，产物一律置空；DEADLINE 保留（仅作说明，不触发动作）。
_ONE_SHOT_TOPUP_RE = re.compile(r'ONE_SHOT_TOPUP_DATE\s*=\s*"[^"]*"')
_ONE_SHOT_TOPUP_OFF = 'ONE_SHOT_TOPUP_DATE = ""'


def _disable_one_shot_topup(text):
    """把 ENS 产物里的一次性补仓日期置空（无该常量则原样返回）。"""
    return _ONE_SHOT_TOPUP_RE.sub(_ONE_SHOT_TOPUP_OFF, text)


def _assert_one_shot_topup_off(text):
    """写盘前兜底：ENS 不得继承 G2 的一次性补仓日期（G2 专属资金动作）。"""
    topup = re.search(r'ONE_SHOT_TOPUP_DATE\s*=\s*"([^"]*)"', text)
    if topup is not None and topup.group(1) != "":
        raise SystemExit(
            "[ENS] ONE_SHOT_TOPUP_DATE 必须为空串（ENS 不继承 G2 一次性补仓），实际为 %r"
            % topup.group(1))


def build(src):
    """把 G2 源码变换为 ENS 源码。返回 (产物文本, 未命中的替换项列表)。"""
    miss = []
    for old, new in REPLACEMENTS:
        if old not in src:
            miss.append(old)
            continue
        src = src.replace(old, new)
    for old, new in PREFIX_REPL:
        src = src.replace(old, new)
    src = _disable_one_shot_topup(src)
    return src, miss


def _signal_enabled(src):
    m = re.search(r"^SIGNAL_ENABLED\s*=\s*(True|False)\s*$", src, re.M)
    return (m.group(1) == "True") if m else None


def _diff_summary(old_text, new_text, limit=12):
    d = [l for l in difflib.unified_diff(old_text.split("\n"), new_text.split("\n"),
                                         "现有 ENS 源", "重生成产物", lineterm="", n=0)]
    hunks = [l for l in d if l.startswith("@@")]
    changed = [l for l in d if l[:1] in "+-" and not l.startswith(("+++", "---"))]
    out = ["  差异块 %d 个 / 变更行 %d 行" % (len(hunks), len(changed))]
    shown = 0
    for l in d:
        if l.startswith("@@"):
            if shown >= limit:
                out.append("  ...（其余 %d 块省略）" % (len(hunks) - shown))
                break
            out.append("  " + l)
            shown += 1
        elif shown <= limit and l[:1] in "+-" and not l.startswith(("+++", "---")):
            out.append("    " + l[:140])
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="由 G2 信号内产版源码生成 ENS 源码")
    ap.add_argument("--check", action="store_true",
                    help="只比对现有 ENS 源与重生成产物，不写盘；有漂移 exit 1")
    ap.add_argument("--allow-signal-import", action="store_true",
                    help="G2 已开内置信号时仍允许生成（默认拒绝，见下）")
    args = ap.parse_args()

    # 先确认 G2 源与 schema 一致；生成后的 ENS 文本写盘前再复核一次，防止
    # 「参数行改了但替换清单没跟上」产出错误口径。
    SCHEMA.validate_builtin_sources(profiles=("g2",))
    with io.open(G2, "r", encoding="utf-8") as f:
        g2_src = f.read()

    ens_new, miss = build(g2_src)
    if miss:
        raise SystemExit("[ENS] 以下替换项在 G2 源中未找到（同步清单过期，须复核）:\n  " +
                         "\n  ".join(miss))

    resid = [t for t in RESIDUAL_TOKENS if t in ens_new]
    if resid:
        raise SystemExit("[ENS] 残留 G2 专属标识: %s" % ", ".join(resid))

    # ★ 2026-11-25 口径闸：G2 的 SIGNAL_ENABLED=True 是「沙箱 70180771 直接下单」的拍板结果。
    #   生成器已按 ENS schema 把该常量改回 False，但从「已开内置信号」的 G2 模板重生成 ENS
    #   意味着信号引擎整段代码被重新复制；而 ENS 的 hub 回报路由 (/report/ens) 尚不存在，
    #   一旦有人手工把 SIGNAL_ENABLED 改回 True，成交会 404 后堆在 pending 里，账本永远补不上。
    #   这是策略口径变更，必须人工拍板，不能由一次重生成顺手带过去。
    #   只拦写盘：--check 是只读诊断，必须能跑出漂移报告。
    g2_on, ens_on = _signal_enabled(g2_src), _signal_enabled(ens_new)
    blocked = bool(g2_on and not args.allow_signal_import)

    exists = os.path.exists(ENS)
    old_text = ""
    if exists:
        with io.open(ENS, "r", encoding="utf-8") as f:
            old_text = f.read()

    if args.check:
        if not exists:
            print("[ENS][CHECK] 现有 ENS 源不存在：%s" % ENS)
            return 1
        if old_text == ens_new:
            print("[ENS][CHECK] 一致，无漂移。")
            return 0
        print("[ENS][CHECK] 检测到漂移（现有 ENS 源 ≠ 由当前 G2 重生成的产物）：")
        print(_diff_summary(old_text, ens_new))
        print("[ENS][CHECK] 提示：ENS 源可能被手工维护过，重生成前须逐块复核上述差异。")
        if blocked:
            print("[ENS][CHECK] 另：G2 源 SIGNAL_ENABLED=True（沙箱直连口径），"
                  "重生成须人工确认 ENS 信号口径；写盘会被口径闸拒绝（除非 --allow-signal-import）。")
        return 1

    # 写盘前兜底：ENS 不得继承 G2 的一次性补仓日期（G2 专属资金动作）。
    # --check 只读不触发；若兜底失效导致非空，必须中止，不能写盘。
    _assert_one_shot_topup_off(ens_new)

    if blocked:
        raise SystemExit(
            "[ENS] 拒绝写出：G2 源 SIGNAL_ENABLED=True（沙箱直连口径），"
            "从已开内置信号的模板重生成 ENS 须人工确认。\n"
            "      ENS 侧需要：①hub 增加 /report/ens 路由；②ENS 账号/资金池确认；③人工拍板。\n"
            "      仅查看差异请用 --check；确需重生成请显式加 --allow-signal-import。")

    # 落盘前按 ENS schema 复核：SIGNAL_ENABLED 必须为 False，其余 SIGNAL_* 必须与 ens profile 一致。
    SCHEMA.validate_builtin_source_text("ens", ens_new, label=ENS)

    with io.open(ENS, "w", encoding="utf-8", newline="\n") as f:
        f.write(ens_new)
    print("[ENS] 写出 %s  (%d bytes, %d lines)" % (
        ENS, len(ens_new.encode("utf-8")), ens_new.count("\n") + 1))
    print("[ENS] 参数: SIGNAL_HM=%s TOP_N=%d HOLD_DAYS=%d  SIGNAL_ENABLED=%s"
          % (_ENS_SIG["hm"], _ENS_SIG["top_n"], _ENS_SIG["hold_days"],
             "True" if ens_on else "False"))
    if exists and old_text != ens_new:
        print("[ENS] ⚠️ 本次写出覆盖了手工改动，差异摘要：")
        print(_diff_summary(old_text, ens_new))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
