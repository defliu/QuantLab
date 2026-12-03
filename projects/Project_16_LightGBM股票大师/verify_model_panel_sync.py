# coding: utf-8
"""模型-面板同步校验（T-20260828-005 固化；T-20260923-005 门禁感知；2026-12-03 语义去误导）。

背景：2026-08-28 发现正式模型 lgb_model_v3.txt 训练于旧面板(8/14 冻结版)，
生产面板已重建到 8/27 —— "新面板喂旧模型"造成训练/推理分布不一致（选股分不可信）。

【2026-12-03 重要语义修正（T-20261203-xxx）】
  绑定记录里的 panel_date_at_promote（旧键 panel_max_date）是「promote 那一刻正式模型
  训练所用面板的原始最大交易日」，**不是**「当前生产面板停在哪天」。它不随日更增长。
  因此 (当前面板日 - 该键) 只能读作「面板自那次 promote 以来向前推进了多少天」，
  它随时间单调增大是正常的，**单独不构成 FAIL 理由**。

  旧实现在这里语义错位：把它当成「模型落后天数」，于是 gap>7 就报错，并且当
  gate_rejected 的 next_retrain 过期后，失败原因永久冻结在最后一次门禁拒绝上，
  文案「本轮周更可能失败」在候选文件明明已经产出的情况下是失实的。

判定改为三态（互斥）：
  DESIGNED_WAIT  有 gate_rejected 且 today <= next_retrain
                 -> WARN（exit 0）：门禁拒绝后的设计内等待，非故障。
  CHAIN_BROKEN   有 gate_rejected、today > next_retrain，且 models/ 下存在 mtime 晚于
                 gate_rejected.at 的 lgb_model_v3_retrain_*.txt
                 -> FAIL：重训跑了、候选产出了，但没走到门禁/promote，链路在门禁前中断。
  NO_PROMOTE     无 gate_rejected，或候选全部早于 gate_rejected.at
                 -> FAIL：距上次 promote 已 N 天且无新候选产出。

绑定记录 data/model_panel_binding.json 由 promote_model.py 每次提升正式模型时写入：
  {formal_model, model_mtime, model_trees, panel_file,
   panel_date_at_promote, panel_max_date, promote_time, candidate, note, ...}
  panel_max_date 为过渡期兼容旧键，读取时优先 panel_date_at_promote。

用法：python verify_model_panel_sync.py [--warn-only]
接线：run_scheduled.ps1 daily（盘后）/ retrain（周更后）自动调用，exit!=0 日志告警；
      scripts/nightly_check.py B2 解析输出中的 WARN 标记。
"""
import argparse
import datetime
import json
import os
import sys

import pandas as pd

import data_config as DC  # noqa: E402

DATA = DC.DATA_DIR
BINDING = os.path.join(DATA, "model_panel_binding.json")
PROD_MODEL = DC.model_file("_v3")
PANEL = os.path.join(DATA, "feature_panel_v3.parquet")
MODEL_DIR = DC.MODEL_DIR

# 绑定键：新键优先，旧键过渡期兼容（2026-12-03）
PANEL_DATE_KEY = "panel_date_at_promote"
PANEL_DATE_LEGACY_KEY = "panel_max_date"
RETRAIN_GLOB_PREFIX = "lgb_model_v3_retrain_"

# 三态
STATE_CONSISTENT = "CONSISTENT"
STATE_DESIGNED_WAIT = "DESIGNED_WAIT"
STATE_CHAIN_BROKEN = "CHAIN_BROKEN"
STATE_NO_PROMOTE = "NO_PROMOTE"

GAP_WARN_DAYS = 7  # 面板推进超过这么多天，才开始解释「为什么没 promote」


def count_trees(path):
    n = 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("Tree="):
                n += 1
    return n


def panel_max_date():
    if not os.path.exists(PANEL):
        return None
    df = pd.read_parquet(PANEL, columns=["trade_date"])
    return pd.to_datetime(df["trade_date"]).max().date()


def read_bind_panel(b):
    """读 promote 时的面板快照日。返回 (date|None, key_used|None)。"""
    for key in (PANEL_DATE_KEY, PANEL_DATE_LEGACY_KEY):
        raw = b.get(key)
        if not raw:
            continue
        try:
            return datetime.date.fromisoformat(str(raw)[:10]), key
        except ValueError:
            continue
    return None, None


def parse_promote_time(b):
    """promote_time 形如 20260914_174407。返回 date|None。"""
    raw = str(b.get("promote_time") or "")
    try:
        return datetime.datetime.strptime(raw, "%Y%m%d_%H%M%S").date()
    except ValueError:
        return None


def list_retrain_candidates(model_dir=None):
    """models/ 下 lgb_model_v3_retrain_*.txt，按 mtime 升序。返回 [(basename, datetime)]。"""
    d = model_dir or MODEL_DIR
    if not os.path.isdir(d):
        return []
    out = []
    for name in os.listdir(d):
        if not (name.startswith(RETRAIN_GLOB_PREFIX) and name.endswith(".txt")):
            continue
        p = os.path.join(d, name)
        try:
            out.append((name, datetime.datetime.fromtimestamp(os.path.getmtime(p))))
        except OSError:
            continue
    out.sort(key=lambda x: x[1])
    return out


def parse_gate_rejected_at(gr):
    raw = str(gr.get("at") or "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def classify_gate_state(b, today, candidates, gap, bind_panel):
    """门禁/链状态三态判定。返回 (state, message)。

    candidates: list_retrain_candidates() 的结果。
    注意 gap 只用于文案说明「面板向前推进了多少天」，不单独构成 FAIL。
    """
    gr = b.get("gate_rejected") or {}
    gap_note = "（面板自那次 promote 已向前推进 %s 天，属时间推移，不代表模型落后）" % gap

    if not gr:
        days = None
        pd_ = parse_promote_time(b)
        if pd_ is not None:
            days = (today - pd_).days
        msg = ("距上次 promote（%s，面板 %s）已 %s 天且无新候选产出 —— 周更重训可能未运行"
               % (b.get("promote_time", "?"), bind_panel, days if days is not None else "?"))
        return STATE_NO_PROMOTE, msg

    next_retrain = gr.get("next_retrain")
    rejected_at = gr.get("at", "?")
    layer = gr.get("layer", "unknown")
    reason = gr.get("reason", "")
    candidate = gr.get("candidate", "")

    nr = None
    if next_retrain:
        try:
            nr = datetime.date.fromisoformat(str(next_retrain)[:10])
        except ValueError:
            nr = None

    if nr is not None and today <= nr:
        msg = (
            "WARN: 设计内等待 —— 门禁于 %s 在 %s 层拒绝候选 %s（%s）；"
            "模型有意保持面板 %s 版，等待下次周更 %s%s"
            % (rejected_at, layer, candidate, reason, bind_panel, next_retrain, gap_note)
        )
        return STATE_DESIGNED_WAIT, msg

    # 已过期望重训日：区分「链断（有候选）」与「无候选产出」
    rej_dt = parse_gate_rejected_at(gr)
    newer = [c for c in candidates if rej_dt is not None and c[1] > rej_dt]
    if newer:
        name, mtime = newer[-1]
        msg = (
            "周更链在门禁之前中断 —— 门禁拒绝记录停在 %s（候选 %s），但之后已生成候选 %s"
            "（mtime %s）且共有 %d 个更新的候选未进入门禁/promote；"
            "请查 run_scheduled.ps1 周更分支日志（data/schedules/retrain_*.log）%s"
            % (rejected_at, candidate, name, mtime.strftime("%Y-%m-%d %H:%M"), len(newer), gap_note)
        )
        return STATE_CHAIN_BROKEN, msg

    days = None
    pd_ = parse_promote_time(b)
    if pd_ is not None:
        days = (today - pd_).days
    msg = (
        "距上次 promote（%s，面板 %s）已 %s 天，且无晚于 %s 的新候选产出 —— 周更重训可能未运行%s"
        % (b.get("promote_time", "?"), bind_panel, days if days is not None else "?", rejected_at, gap_note)
    )
    return STATE_NO_PROMOTE, msg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--warn-only", action="store_true",
                    help="仅报告不一致项、不改变退出码（供周更门禁拒绝后的信息提示，避免误报为系统故障）")
    args = ap.parse_args()
    issues = []

    if not os.path.exists(BINDING):
        print("!! 无模型-面板绑定记录 data/model_panel_binding.json —— 从未 promote 或记录丢失，需先 promote 一次")
        sys.exit(1)
    # T-20260923-005 尾巴：run_scheduled.ps1 的 Set-Content -Encoding UTF8 写 binding 带 BOM，
    # 必须用 utf-8-sig 读（否则 JSONDecodeError: Unexpected UTF-8 BOM）。
    b = json.load(open(BINDING, encoding="utf-8-sig"))

    if not os.path.exists(PROD_MODEL):
        print(f"!! 正式模型不存在: {PROD_MODEL}")
        sys.exit(1)
    if not os.path.exists(PANEL):
        print(f"!! 生产面板不存在: {PANEL}")
        sys.exit(1)

    cur_panel = panel_max_date()
    cur_trees = count_trees(PROD_MODEL)
    cur_mtime = os.path.getmtime(PROD_MODEL)

    bind_panel, bind_key = read_bind_panel(b)
    bind_trees = b.get("model_trees")
    bind_mtime = b.get("model_mtime")

    print(f"当前: 面板最新日 {cur_panel} | 正式模型树数 {cur_trees} | mtime {datetime.datetime.fromtimestamp(cur_mtime).strftime('%Y-%m-%d %H:%M:%S')}")
    print("绑定: promote 时面板 %s（读键 %s）| 正式模型树数 %s | promote_time %s"
          % (bind_panel, bind_key or "无", bind_trees, b.get("promote_time", "?")))

    state = STATE_CONSISTENT
    state_msg = ""
    if bind_panel is None:
        issues.append("绑定记录缺少 panel_date_at_promote（旧键 panel_max_date 也没有）—— 需先 promote 一次")
        state = STATE_NO_PROMOTE
    else:
        gap = (cur_panel - bind_panel).days
        if gap > GAP_WARN_DAYS:
            print("说明: 面板自那次 promote 已向前推进 %d 天（该差值随时间单调增大，本身不是故障判据）" % gap)
            candidates = list_retrain_candidates(MODEL_DIR)
            state, state_msg = classify_gate_state(b, datetime.date.today(), candidates, gap, bind_panel)
            if state == STATE_DESIGNED_WAIT:
                pass  # WARN，下面单独输出
            else:
                issues.append(state_msg)
        elif gap < 0:
            issues.append(f"当前面板 {cur_panel} 早于 promote 时面板 {bind_panel}（面板回退/异常）")

    if bind_trees is not None and cur_trees != bind_trees:
        issues.append(f"正式模型树数 {cur_trees} != 绑定 {bind_trees} —— 模型被改动但未登记")
    if bind_mtime is not None and abs(cur_mtime - float(bind_mtime)) > 60:
        issues.append("正式模型文件 mtime 与绑定不一致 —— 模型被改动但未登记")

    # 设计内等待：仅当无其他硬性 issue 时降级为 WARN/exit 0
    # （树数/mtime 不一致仍必须 FAIL —— 那是回滚链路 bug，不是设计内等待）
    if state == STATE_DESIGNED_WAIT and not issues:
        print(state_msg)
        print("校验结果: WARN（DESIGNED_WAIT 门禁拒绝后的设计内等待，非故障；下次周更将自动恢复）")
        sys.exit(0)

    if issues:
        for it in issues:
            print("!! " + it)
        print("状态: %s" % state)
        if args.warn_only:
            print("校验结果: 不一致（--warn-only，仅提示，不阻断）")
            sys.exit(0)
        print("校验结果: 不一致 (exit=1)")
        sys.exit(1)

    print("校验结果: 一致（面板与正式模型同版）")
    sys.exit(0)


if __name__ == "__main__":
    main()
