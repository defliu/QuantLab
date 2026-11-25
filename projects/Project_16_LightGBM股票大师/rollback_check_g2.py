# coding: utf-8
"""G4 观察期回滚检查（2026-09-09 门禁升级配套；2026-09-13 深度劣化自动回退 T-20260913-001 M3；09-13 晚 P0-1/P1-2/P2-1 修复）。

用法：
  python rollback_check_g2.py            # 检查并输出建议（只读）
  python rollback_check_g2.py --apply    # 观察期结束且前向劣于基线时，回退到 prev_model（需人工确认）
  python rollback_check_g2.py --auto     # 深度劣化（劣于基线 > AUTO_THRESHOLD）连续 AUTO_STREAK_DAYS 日自动回退 + 飞书；轻度仍人工

逻辑：
  读 data/g2_live_model.json 的 trial 字段（promote 时写入）：
    观察期（ends_after_days=10 个交易日）结束后，统计观察期内该模型在 paper_forward_live.csv
    中选出的候选前向收益（ret 列均值，真实 CSV schema：date/code/.../ret/hold/rank），与 trial.prev_top2_ret 对比：
      前向均值 < prev_top2_ret  -> 建议回退（轻度）或自动回退（深度劣化且 --auto 且连续3日）
      前向均值 >= prev_top2_ret -> 通过观察期，移除 trial 字段

口径注记（P2-9）：paper_forward_live.csv 的 ret 由 paper_forward_daily.ps1 以 --hold 10 回填（N10 口径），
而 G2 live 实盘持有期 N15——评估窗口与实盘持有期不一致，属已知近似（prev_top2_ret 同为 N10 口径，
对比同源公平；待统一前向数据底座时按臂分 hold 解决）。
"""
import argparse
import copy
import json
import os
import sys

import numpy as np
import pandas as pd

PROJ = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJ)
import data_config as DC  # noqa: E402

POINTER = DC.G2_LIVE_POINTER
LIVE_CSV = os.path.join(DC.DATA_DIR, "real", "paper_forward_live.csv")
G2_NAME = "g2_strong_real"
AUTO_THRESHOLD = 0.0005   # 深度劣化阈值：前向均值低于基线 >0.05pp 才自动回退（防微差抖动）
AUTO_STREAK_DAYS = 3      # 连续 3 个交易日深度劣化才自动回退（M3 规格：防单日极端触发，2026-09-13 DE P2-1 对齐）
STREAK_FILE = os.path.join(DC.DATA_DIR, "rollback_streak.json")
# ---- 2026-10-18（T-20261018-003）加固：次级样本源 + 样本不足宽限期 fail-loud ----
# 背景：主源 paper_forward_live.csv 的 ret 列依赖 16:45 纸面管道的 --backfill；该管道
# 2026-10-12 起因解释器损坏（paper_forward_daily.ps1 硬编码已损坏的内置 python）每天
# BUILD-ALERT 退出 → ret 停在 09-16 → 本脚本永远打印"样本不足（<3 笔），暂不判定"，
# 而外层 run_scheduled 统一打印"OK"，使 0915 模型的观察期回滚保护实际空转（09-17 起
# 其实已可算出的候选一笔都没回填）。加固三条：①次级源兜底；②超宽限期仍不足 → exit 3
# （调度告警，不再无限"继续观察"）；③输出机器可读 VERDICT 供外层分支打印。
EXIT_CSV = os.path.join(DC.DATA_DIR, "real", "paper_forward_exit_live.csv")
MIN_SAMPLES = 3           # 判定所需最少已到期样本
GRACE_DAYS = 10           # 观察期结束后额外宽限交易日数，超期仍不足则 ALERT
EXIT_ALARM = 3            # 超出宽限期仍样本不足（供调度感知）


def _today():
    """今天（date）。抽成模块级函数供测试注入固定日期。"""
    import datetime as _dt
    return _dt.date.today()


TODAY_FN = _today


def load_streak():
    try:
        with open(STREAK_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_streak(streak):
    tmp = STREAK_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(streak, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STREAK_FILE)


def update_streak(promoted_at, deep_worse):
    """深度劣化连续计数：deep_worse 则 +1，否则归 0；按 promoted_at 隔离（promote 后重新计数）。"""
    st = load_streak()
    if st.get("promoted_at") != promoted_at:
        st = {"promoted_at": promoted_at, "streak": 0}
    st["streak"] = st.get("streak", 0) + 1 if deep_worse else 0
    save_streak(st)
    return st["streak"]


def _calendar():
    """权威交易日历（data/ashare_trade_dates.txt，refresh_panel_v3 每日重建）。

    抽成模块级函数是为了测试可注入；生产路径恒用 is_trade_day.load_calendar()，
    它自带陈旧检测（末日距今 >7 自然日自动用主库+增量重建）与缺失自建。
    """
    import is_trade_day as ITD
    return ITD.load_calendar()


def trading_days_since(day_str):
    """统计 day_str 之后、今天（含）之前的交易日数，用权威日历 + 法定节假日表。

    2026-11-25 修复（自指依赖缺陷）：原实现拿 `paper_forward_live.csv` 的候选日期
    当交易日历 —— 候选断更时计数跟着冻结。实证：G2 自 11-13 起连续空仓（空仓日不落
    候选文件），`daily_20261113`~`daily_20261125` 十份日志的计数**全是「已过 3 交易日」**，
    11-09 promote 的模型 10 日观察期永远走不完 → `--auto` 深度劣化自动回退永不触发，
    G4 保护实际空转（与 2026-10-18 那次空转同型，只是根因从「ret 未回填」换成「计数不动」）。

    改用与 rebalance_daily 同源的权威日历；日历未覆盖的日期由 is_trade_day 走
    「工作日非节假日即交易日」兜底，因此日历滞后也不会再把计数冻住。
    """
    import datetime as _dt
    try:
        t0 = _dt.date.fromisoformat(str(day_str)[:10])
    except Exception:
        return None
    today = TODAY_FN()
    if t0 >= today:
        return 0
    try:
        cal = _calendar()
    except Exception as e:
        print("  交易日历不可用（%r），无法统计观察期交易日数" % (e,))
        return None
    n = 0
    d = t0 + _dt.timedelta(days=1)
    while d <= today:
        try:
            if _is_trade_day(d, cal):
                n += 1
        except Exception:
            return None
        d += _dt.timedelta(days=1)
    return n


def _is_trade_day(d, cal):
    """单日是否交易日；抽成模块级函数供测试注入（生产恒用 is_trade_day 判定）。"""
    import is_trade_day as ITD
    return ITD.is_trade_day(d, cal)["is_trade_day"]


def _fallback_samples(promoted_at):
    """次级样本源：paper_forward_exit_live.csv 的 live_trail_ret（rank<=3 实盘口径）。

    T-20261018-003：主源 ret 依赖纸面管道 --backfill，管道断更时会整段停更（且外层看不出），
    出场验证台账由 paper_forward_exit.py 按价格独立逐笔计算，可作为交叉兜底。
    返回 (list[float] 或 None, 来源/原因说明)。
    """
    if not os.path.exists(EXIT_CSV):
        return None, "无 %s" % os.path.basename(EXIT_CSV)
    try:
        df = pd.read_csv(EXIT_CSV, encoding="utf-8-sig")
    except Exception as e:
        return None, "次级源读取失败: %s" % e
    need = {"entry_day", "live_trail_ret"}
    if not need.issubset(set(df.columns)):
        return None, "次级源缺列 %s" % sorted(need - set(df.columns))
    df["entry_day"] = pd.to_datetime(df["entry_day"], errors="coerce")
    t0 = pd.Timestamp(promoted_at[:10])
    sub = df[df["entry_day"] > t0]
    if "rank" in sub.columns:
        sub = sub[pd.to_numeric(sub["rank"], errors="coerce") <= 3]
    v = pd.to_numeric(sub["live_trail_ret"], errors="coerce").dropna()
    if len(v) == 0:
        return None, "次级源（%s live_trail_ret）暂无到期样本" % os.path.basename(EXIT_CSV)
    return v.tolist(), "%s live_trail_ret（rank<=3）" % os.path.basename(EXIT_CSV)


def _notify(text):
    try:
        from qmt_bridge_client_ens import notify_feishu
        notify_feishu(text)
    except Exception:
        try:
            from qmt_bridge_client import notify_feishu as nf2
            nf2(text)
        except Exception as e:
            print("[通知] 飞书异常: %s" % e)
            return False
    return True


def _do_rollback(ptr, promoted_at, fwd_mean, prev_ret):
    """执行回退（写指针 + trial 清除 + 返回新指针）。失败返回 None（调用方须 fail-loud）。"""
    prev_model = ptr.get("trial", {}).get("prev_model")
    if not (prev_model and os.path.exists(prev_model)):
        print("prev_model 不存在，无法回退，请手动处理")
        return None
    newptr = copy.deepcopy(ptr)
    newptr["model_path"] = prev_model
    base = os.path.basename(prev_model)
    date_part = base.split("_")[-2] if "_" in base else None
    prev_meta = None
    if date_part:
        cand_meta = os.path.join(DC.DATA_DIR, "features_v3_%s_%s.json" % (G2_NAME, date_part))
        if os.path.exists(cand_meta):
            prev_meta = cand_meta
    if prev_meta:
        newptr["meta_path"] = prev_meta
    newptr.pop("trial", None)
    newptr["note"] = (newptr.get("note", "") + " | G4 观察期回退 %s，前向 %+.4f < 基线 %+.4f" % (
        promoted_at[:10], fwd_mean, prev_ret))
    # 原子写（tmp + os.replace，与账本/标记文件惯例一致，防回滚瞬间崩溃留半写指针）
    try:
        tmp = POINTER + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(newptr, f, ensure_ascii=False, indent=2)
        os.replace(tmp, POINTER)
    except Exception as e:
        print("[回滚] 指针写入失败: %s" % e)
        return None
    print("[已回退] live -> %s（trial 已清除）" % os.path.basename(prev_model))
    return newptr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="满足条件时执行回退（默认只读）")
    ap.add_argument("--auto", action="store_true", help="深度劣化自动回退（劣于基线 >%.4f）+ 飞书" % AUTO_THRESHOLD)
    args = ap.parse_args()

    if not os.path.exists(POINTER):
        print("无 live 指针文件")
        return 0
    ptr = json.load(open(POINTER, encoding="utf-8"))
    trial = ptr.get("trial")
    if not trial:
        print(f"当前 live（{os.path.basename(ptr['model_path'])}）无观察期记录（trial 字段为空）。")
        print("  说明：可能是手动回退/旧格式指针；无需检查。")
        print("VERDICT=no_trial")
        return 0

    promoted_at = ptr.get("promoted_at", "")
    ndays = trading_days_since(promoted_at[:10])
    if ndays is None:
        print("无法计算交易日（paper_forward_live.csv 不可用）")
        return 1

    print(f"live 模型: {os.path.basename(ptr['model_path'])}（promoted {promoted_at}）")
    print(f"观察期: 需 {trial['ends_after_days']} 交易日，promoted 后已过 {ndays} 交易日")
    if ndays < trial["ends_after_days"]:
        print(f">> 观察期未结束（还需 {trial['ends_after_days'] - ndays} 交易日），继续观察。")
        print("VERDICT=in_window")
        return 0

    # 统计观察期内候选的前向收益（真实 CSV schema：date,code,total_new,prob,entry,exit,ret,hold,rank）
    df = pd.read_csv(LIVE_CSV)
    df["date"] = pd.to_datetime(df["date"])
    # 2026-11-01 审计 P2：排除事后重算的 backfill 行（不当 OOS 证据）
    if "source" in df.columns:
        df = df[df["source"] != "backfill"]
    # 2026-11-01：排除 amount 单位缺陷期的候选（caliber=contaminated_selection）
    if "caliber" in df.columns:
        df = df[df["caliber"] != "contaminated_selection"]
    t0 = pd.Timestamp(promoted_at[:10])
    after = df[df["date"] > t0]
    if "ret" not in after.columns:
        print("paper_forward_live.csv 无 ret 列，无法对比")
        return 1
    fwd = pd.to_numeric(after["ret"], errors="coerce").dropna()

    prev_ret = float(trial["prev_top2_ret"])
    src = "paper_forward_live.csv ret"
    src_is_fallback = False
    print(f"观察期候选 {len(fwd)} 笔，前向 ret 均值 = {float(fwd.mean()) if len(fwd) else 'N/A'}（源: {src}）")

    # T-20261018-003：主源样本不足时改用次级源（出场验证台账），防单管道断更使 G4 空转
    if len(fwd) < MIN_SAMPLES:
        alt, why = _fallback_samples(promoted_at)
        if alt:
            fwd = pd.Series(alt, dtype="float64")
            src = why
            src_is_fallback = True
            print(f">> 主源样本不足（<{MIN_SAMPLES} 笔），改用次级源: {src}，n={len(fwd)}")
        else:
            print(f">> 次级源不可用: {why}")
    fwd_mean = float(fwd.mean()) if len(fwd) else None
    print(f"基线 prev_top2_ret = {prev_ret:+.4f}（上一模型同窗口 TOP2 模拟）")

    if fwd_mean is None or len(fwd) < MIN_SAMPLES:
        print(f">> 样本不足（<{MIN_SAMPLES} 笔），暂不判定。")
        if ndays >= trial["ends_after_days"] + GRACE_DAYS:
            print(f"!! [ALERT] 观察期已结束 {ndays} 个交易日、超宽限期 {GRACE_DAYS} 日仍无足够到期样本 "
                  f"—— 前向纸面管道疑似断更（详见 data/real/g2_pipeline_daily.log），G4 无法判定，需人工核查")
            print("VERDICT=insufficient_alarm")
            return EXIT_ALARM
        print(">> 仍在宽限期内，继续观察。")
        print("VERDICT=insufficient_grace")
        return 0

    worse = fwd_mean < prev_ret
    # ---- 口径不等价护栏（2026-11-25）----
    # 次级源 live_trail_ret 是「-7% 止损 + 8% 追盈」实盘口径，而基线 prev_top2_ret 来自
    # train_g2._top2_sim 的**无止损** open10_ret 模拟。拿带止损的均值去比无止损基线，
    # 系统性偏低（实测 11-10~11-12 五笔全被 -7% 止损打出，均值 -9.69% vs 基线 +1.83%），
    # 若允许它驱动 --auto，会连续 3 日判「深度劣化」并自动回退 live 模型 —— 修 bug 反而
    # 造成一次口径错误的换模型。故次级源只出「建议人工复核」，绝不自动回退、不累计 streak。
    if src_is_fallback:
        deep_worse = False
        verdict = "口径不可比，需人工复核" if worse else "通过观察期（次级源）"
        print(">> 判定: 前向 %+.4f %s 基线 %+.4f -> %s（源: %s）" % (
            fwd_mean, "< 劣于" if worse else ">= 不劣于", prev_ret, verdict, src))
        print(">> [口径护栏] 次级源带 -7% 止损、基线无止损，口径不等价 → 禁止自动回退、不累计深度劣化 streak")
        if worse:
            print("VERDICT=fallback_worse_review")
            # 2026-11-25：用独立退出码 4，避免被调度器按「建议人工回退(--apply)」误读。
            # 口径不可比时 --apply 会做一次错误的换模型（带止损的实盘均值去比无止损基线），
            # 必须由人看过两套口径后决定，不能照调度日志的提示直接执行。
            return 4
        print("VERDICT=fallback_pass")
        return 0

    deep_worse = worse and (prev_ret - fwd_mean) > AUTO_THRESHOLD
    verdict = "建议回退" if worse else "通过观察期"
    print(">> 判定: 前向 %+.4f %s 基线 %+.4f -> %s%s（源: %s）" % (
        fwd_mean, "< 劣于" if worse else ">= 不劣于", prev_ret, verdict,
        "（深度劣化 %.4f > %.4f）" % (prev_ret - fwd_mean, AUTO_THRESHOLD) if deep_worse else "", src))
    print("VERDICT=%s" % ("deep_worse" if deep_worse else ("worse" if worse else "pass")))

    # ---- 深度劣化连续计数（M3 规格：连续 3 日才自动回退，防单日极端触发）----
    # 注意：只有在"观察期已结束"且"样本充足"到达此处才更新 streak；观察期内不累计。
    streak = update_streak(promoted_at[:10], deep_worse)
    print(">> 深度劣化连续 %d/%d 日" % (streak, AUTO_STREAK_DAYS))

    # 深度劣化且 --auto 且连续达阈值：自动回退（回已知好版本是低风险动作，回退方向永远安全）+ 飞书
    # P1-2 修复：回退失败必须 fail-loud（exit 非 0 + 飞书告警），防"深度劣化已自动回退，OK"假阳性
    if deep_worse and streak >= AUTO_STREAK_DAYS and args.auto:
        newptr = _do_rollback(ptr, promoted_at, fwd_mean, prev_ret)
        if newptr:
            _notify("【G4 观察期自动回退】G2 live %s 前向 %+.4f 连续%d日深度劣于基线 %+.4f（>%.4f），已自动回退到 prev_model %s" % (
                os.path.basename(ptr["model_path"]), fwd_mean, streak, prev_ret, AUTO_THRESHOLD,
                os.path.basename(newptr["model_path"])))
            print("VERDICT=auto_rollback")
            return 0
        _notify("【G4 观察期自动回退失败】G2 live %s 前向 %+.4f 连续%d日深度劣于基线 %+.4f，但回退执行失败（prev_model 缺失/写入异常），需人工处理" % (
            os.path.basename(ptr["model_path"]), fwd_mean, streak, prev_ret))
        print("!! [回滚] 自动回退失败，人工介入（exit 2 供调度感知）")
        print("VERDICT=auto_rollback_failed")
        return 2

    if worse and args.apply:
        _do_rollback(ptr, promoted_at, fwd_mean, prev_ret)
        print("VERDICT=manual_rollback")
        return 0

    if not worse:
        newptr = copy.deepcopy(ptr)
        newptr.pop("trial", None)
        newptr["note"] = newptr.get("note", "") + " | G4 观察期通过 %s（前向 %+.4f >= 基线 %+.4f）" % (
            promoted_at[:10], fwd_mean, prev_ret)
        with open(POINTER, "w", encoding="utf-8") as f:
            json.dump(newptr, f, ensure_ascii=False, indent=2)
        print("[已更新] 观察期通过，trial 字段已清除")
        print("VERDICT=pass")
        return 0

    # worse 且未 --apply/--auto：建议回退（退出码 2，供 run_scheduled daily 调度告警）
    print(">> 提示: 人工确认后执行 python rollback_check_g2.py --apply 完成回退（或 --auto 深度劣化自动回退）")
    print("VERDICT=suggest_rollback")
    return 2


if __name__ == "__main__":
    sys.exit(main())
