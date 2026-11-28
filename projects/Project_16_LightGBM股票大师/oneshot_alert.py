# coding: utf-8
"""P16 一次性动作（补仓 / 信号）完成与失败告警。

为什么单独一个模块：现有 ``Quant_P16_Heartbeat_Alarm`` 只回答「链路还活着吗」，
对「11-30 09:50 的那次一次性补仓到底做了没有、做成了没有」没有语义。本模块按
客户端 FormulaOutput 日志里的**动作证据**判定，输出独立标题的完成 / 失败卡片，
不复用 / 不修改心跳告警。

证据口径（只读，不写客户端、不写账本、不下单）：
  - 日志：``<client>/userdata/log/XtClient_FormulaOutput_<date>.log``
  - 归属：按 ``...\\python\\<MODEL>.py_NNN`` 精确匹配模型名，续行继承归属
  - 补仓：``[P16G2I][TOPUP]`` 行给出计划只数；只认 ``[FILL]`` 行尾原因含
          ``一次性补仓`` 的成交，按 sid 去重后判定 FILLED / PARTIAL / 失败。
          不能按「TOPUP 后前 N 条 BUY」归属，否则会把同日新开仓买入误算成补仓。
  - 信号：``[P16G2I][SIG-DONE]`` 为完成；``SIG-ERR`` / ``SIG-EXPIRED`` 为失败；
          ``SIG-SKIP`` = 被动模式未执行（提醒，不是失败）。DONE 优先于同日后续
          的 EXPIRED（实盘日志会在收盘后补打过期行，不能据此推翻已完成）

用法：
  python oneshot_alert.py --action topup --date 20261130
  python oneshot_alert.py --action signal --date 20261130 --no-send
  python oneshot_alert.py --self-test --no-send

退出码：0 完成 / 2 失败 / 3 待定或用法错误。
"""
from __future__ import print_function

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))

MODEL_RE = re.compile(r"\\python\\([A-Za-z0-9_]+)\.py_\d+")
DEFAULT_CLIENT = r"D:\QMT交易端模拟"          # 70180771 沙箱：一次性补仓执行位
DEFAULT_MODEL = "STRATEGY_P16_G2_SELFCONTAINED"

TOPUP_RE = re.compile(r"\[P16G2I\]\[TOPUP\]\s+date=(\d{8}).*?一次性补仓\s+(\d+)\s*只")
FILL_RE = re.compile(
    r"\[P16G2I\]\[FILL\]\s+(\d{8})\s+(\S+)\s+(\S+)\s+(BUY|SELL)\s+"
    r".*?status=(\S+)")
TOPUP_REASON = "一次性补仓"

FAIL_FILL_STATUS = {
    "REJECTED", "ABANDONED", "CANCELED", "UNCONFIRMED", "ERROR", "FAILED",
}
PARTIAL_FILL_STATUS = {"PARTIAL_FILLED", "PARTIAL"}


@dataclass
class ActionResult:
    action: str
    status: str                 # OK / WARN / FAIL
    summary: str
    evidence: list = field(default_factory=list)

    @property
    def ok(self):
        return self.status == "OK"

    @property
    def failed(self):
        return self.status == "FAIL"


def model_lines(text, model):
    """取属于指定模型的日志行；续行继承上一条归属（与 check_bridge_heartbeat 同口径）。"""
    owner = ""
    out = []
    for line in (text or "").splitlines():
        m = MODEL_RE.search(line)
        if m:
            owner = m.group(1)
        if owner == model:
            out.append(line)
    return out


def read_log(client_dir, date):
    path = os.path.join(client_dir, "userdata", "log",
                        "XtClient_FormulaOutput_%s.log" % date)
    if not os.path.isfile(path):
        return "", path
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except Exception:
        return "", path
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc), path
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), path


def _now_hm():
    return time.strftime("%H%M")


def _normalize_hm(value):
    text = str(value or "").strip().replace(":", "")
    if len(text) != 4 or not text.isdigit():
        raise ValueError("时间格式应为 HH:MM 或 HHMM: %r" % (value,))
    return text


def _topup_fill_states(lines, start, date):
    """取 TOPUP 之后、原因确属一次性补仓的成交：sid -> (最新 status, line)。

    同一 sid 可能先 PARTIAL 后 FILLED，按最后一条状态定案。只按原因归属，
    不看 BUY 顺序，避免把新开仓买入混进补仓统计。
    """
    out = {}
    for line in lines[start + 1:]:
        m = FILL_RE.search(line)
        if not m or m.group(1) != date:
            continue
        reason = line.rsplit("|", 1)[1] if "|" in line else ""
        if TOPUP_REASON not in reason:
            continue
        out[m.group(2)] = (m.group(5).upper(), line)
    return out


def evaluate_topup(lines, now_hm, deadline_hm, date=None):
    """一次性补仓判定：最新 TOPUP 计划只数 -> 带补仓原因的 FILL 状态。"""
    topups = []
    for idx, line in enumerate(lines):
        m = TOPUP_RE.search(line)
        if m and (date is None or m.group(1) == str(date)):
            topups.append((idx, m.group(1), int(m.group(2)), line))
    if not topups:
        if now_hm < deadline_hm:
            return ActionResult(
                "topup", "WARN", "尚未看到 TOPUP 证据（%s 前继续观察）" % _fmt_hm(deadline_hm),
                ["日志中还没有 [P16G2I][TOPUP] 行"])
        return ActionResult(
            "topup", "FAIL", "到 %s 仍未出现 TOPUP 证据" % _fmt_hm(deadline_hm),
            ["未见 [P16G2I][TOPUP]：内置策略未执行 / 日期闸未命中 / 模型未启动"])

    start, date, count, plan_line = topups[-1]
    if count == 0:
        return ActionResult("topup", "OK", "计划 0 只（已达标或全部跳过）", [plan_line])

    fills = _topup_fill_states(lines, start, date)
    if len(fills) > count:
        return ActionResult(
            "topup", "FAIL",
            "补仓成交数 %d 超过计划 %d，疑似重复下单" % (len(fills), count),
            [plan_line] + [ln for _, ln in fills.values()])
    if len(fills) < count:
        msg = "计划 %d 只，仅见 %d 只补仓成交" % (count, len(fills))
        if now_hm < deadline_hm:
            return ActionResult("topup", "WARN", "%s（%s 前继续观察）" % (msg, _fmt_hm(deadline_hm)),
                                [plan_line] + [ln for _, ln in fills.values()])
        return ActionResult("topup", "FAIL", "%s（已过 %s）" % (msg, _fmt_hm(deadline_hm)),
                            [plan_line] + [ln for _, ln in fills.values()])

    states = [(sid, status, line) for sid, (status, line) in fills.items()]
    bad = [(sid, status, line) for sid, status, line in states
           if status in FAIL_FILL_STATUS or
           (status not in PARTIAL_FILL_STATUS and status != "FILLED")]
    partial = [(sid, status, line) for sid, status, line in states
               if status in PARTIAL_FILL_STATUS]
    if bad:
        return ActionResult(
            "topup", "FAIL",
            "补仓单失败：" + ", ".join("%s=%s" % (sid, status) for sid, status, _ in bad),
            [plan_line] + [line for _, _, line in bad])
    if partial:
        msg = "补仓部分成交：" + ", ".join("%s=%s" % (sid, status) for sid, status, _ in partial)
        if now_hm < deadline_hm:
            return ActionResult("topup", "WARN", "%s（%s 前继续观察）" % (msg, _fmt_hm(deadline_hm)),
                                [plan_line] + [line for _, _, line in partial])
        return ActionResult("topup", "FAIL", "%s（已过 %s）" % (msg, _fmt_hm(deadline_hm)),
                            [plan_line] + [line for _, _, line in partial])
    return ActionResult("topup", "OK", "补仓 %d 只全部 FILLED" % count,
                        [plan_line] + [line for _, _, line in states])
    if now_hm < deadline_hm:
        msg = pending[-1][2] if pending else "补仓结果待成交回报"
        return ActionResult("topup", "WARN", "%s（%s 前继续观察）" % (msg, _fmt_hm(deadline_hm)),
                            [p[3] for p in pending[-3:]])
    msg = pending[-1][2] if pending else "补仓未完成且无成交回报"
    return ActionResult("topup", "FAIL", "%s（已过 %s）" % (msg, _fmt_hm(deadline_hm)),
                        [p[3] for p in pending[-3:]])


def evaluate_signal(lines, now_hm, deadline_hm):
    """内置信号判定：DONE=完成；ERR/EXPIRED=失败；SKIP=被动提醒。"""
    done = [ln for ln in lines if "[P16G2I][SIG-DONE]" in ln]
    err = [ln for ln in lines if "[P16G2I][SIG-ERR]" in ln]
    expired = [ln for ln in lines if "[P16G2I][SIG-EXPIRED]" in ln]
    skip = [ln for ln in lines if "[P16G2I][SIG-SKIP]" in ln]
    plan = [ln for ln in lines if "[P16G2I][SIG-PLAN]" in ln]
    # 实盘收盘后会补打 SIG-EXPIRED，即使上午已 SIG-DONE；完成证据优先。
    if done:
        return ActionResult("signal", "OK", "信号已完成 SIG-DONE", done[-1:])
    if err:
        return ActionResult("signal", "FAIL", "信号执行报错 SIG-ERR", err[-3:])
    if expired:
        return ActionResult("signal", "FAIL", "信号过点未执行 SIG-EXPIRED", expired[-3:])
    if skip:
        return ActionResult("signal", "WARN", "被动模式跳过信号 SIG-SKIP", skip[-3:])
    if plan:
        msg = "已生成计划但未见 SIG-DONE"
        if now_hm < deadline_hm:
            return ActionResult("signal", "WARN", "%s（%s 前继续观察）" % (msg, _fmt_hm(deadline_hm)),
                                plan[-3:])
        return ActionResult("signal", "FAIL", "%s（已过 %s）" % (msg, _fmt_hm(deadline_hm)), plan[-3:])
    if now_hm < deadline_hm:
        return ActionResult("signal", "WARN", "尚未看到信号执行证据（%s 前继续观察）" % _fmt_hm(deadline_hm), [])
    return ActionResult("signal", "FAIL", "到 %s 仍无信号执行证据" % _fmt_hm(deadline_hm),
                        ["未见 SIG-START / SIG-PLAN / SIG-DONE"])


def evaluate(action, date, client_dir=DEFAULT_CLIENT, model=DEFAULT_MODEL,
             now_hm=None, deadline_hm=None, log_file=None):
    if action not in ("topup", "signal"):
        raise ValueError("未知 action: %r" % (action,))
    now_hm = _normalize_hm(now_hm or _now_hm())
    default_deadline = "1010" if action == "topup" else "1005"
    deadline_hm = _normalize_hm(deadline_hm or default_deadline)
    if log_file:
        try:
            with open(log_file, "rb") as f:
                text = f.read().decode("utf-8", "replace")
        except Exception as e:
            return ActionResult(action, "FAIL", "日志读取失败: %r" % (e,), [str(log_file)])
        path = log_file
        text = text
    else:
        text, path = read_log(client_dir, date)
    lines = model_lines(text, model)
    result = evaluate_topup(lines, now_hm, deadline_hm, date=date) if action == "topup" \
        else evaluate_signal(lines, now_hm, deadline_hm)
    details = ["日志: %s" % path, "模型: %s" % model, "日期: %s" % date]
    result.evidence = details + list(result.evidence or [])
    return result


def alert_title(result):
    label = "补仓" if result.action == "topup" else "信号"
    prefix = {"OK": "完成", "FAIL": "失败", "WARN": "待确认"}[result.status]
    return "P16 一次性动作%s · %s" % (prefix, label)


def alert_body(result):
    lines = ["结论：%s" % result.summary, ""]
    for item in result.evidence or []:
        lines.append("- %s" % item.strip())
    lines.append("")
    lines.append("（本告警独立于 Quant_P16_Heartbeat_Alarm 心跳，只看一次性动作证据）")
    return "\n".join(lines)


def build_card(result):
    import push_alert_card as PAC
    level = {"OK": "info", "WARN": "warn", "FAIL": "error"}[result.status]
    return PAC.build_alert_card(alert_title(result), alert_body(result), level)


def _send_card(card):
    import qmt_card as QC
    return bool(QC.send_lark_card(card))


def run(action, date, client_dir=DEFAULT_CLIENT, model=DEFAULT_MODEL,
        now_hm=None, deadline_hm=None, log_file=None, no_send=False):
    result = evaluate(action, date, client_dir=client_dir, model=model,
                      now_hm=now_hm, deadline_hm=deadline_hm, log_file=log_file)
    card = build_card(result)
    sent = False
    if not no_send:
        try:
            sent = _send_card(card)
        except Exception as e:
            print("[P16-ONESHOT][PUSH-FAIL] %r" % (e,))
            sent = False
    return result, card, sent


def self_test(no_send=False):
    """构造固定 fixture 触发一次完整告警链路（不读客户端日志）。"""
    sample = "\n".join([
        r"2026-11-30 09:50:01,000 [INFO] [0x00000001] reqid = 0D:\QMT交易端模拟\python\STRATEGY_P16_G2_SELFCONTAINED.py_0001, output = [P16G2I][TOPUP] date=20261130 一次性补仓 2 只 目标32666.67/只 预计金额20000 池=100000 deploy=0.98",
        r"2026-11-30 09:50:02,000 [INFO] [0x00000001] reqid = 0D:\QMT交易端模拟\python\STRATEGY_P16_G2_SELFCONTAINED.py_0001, output = [P16G2I][ORDER] BUY P16_20261130_0001 000863.SZ 2000股 @3.147 prtype=11 ret=0",
        r"2026-11-30 09:50:02,100 [INFO] [0x00000001] reqid = 0D:\QMT交易端模拟\python\STRATEGY_P16_G2_SELFCONTAINED.py_0001, output = [P16G2I][ORDER] BUY P16_20261130_0002 600519.SH 100股 @1500.000 prtype=11 ret=0",
        r"2026-11-30 09:50:05,000 [INFO] [0x00000001] reqid = 0D:\QMT交易端模拟\python\STRATEGY_P16_G2_SELFCONTAINED.py_0001, output = [P16G2I][FILL] 20261130 P16_20261130_0001 000863.SZ BUY vol=2000 px=3.1470 src=deal status=FILLED ref=3.147 slip=0.00% gap=0.00% retry=0 oids=1 | 一次性补仓至等权目标32667",
        r"2026-11-30 09:50:05,100 [INFO] [0x00000001] reqid = 0D:\QMT交易端模拟\python\STRATEGY_P16_G2_SELFCONTAINED.py_0001, output = [P16G2I][FILL] 20261130 P16_20261130_0002 600519.SH BUY vol=100 px=1500.0000 src=deal status=FILLED ref=1500.000 slip=0.00% gap=0.00% retry=0 oids=2 | 一次性补仓至等权目标32667",
    ])
    import tempfile
    fd, path = tempfile.mkstemp(prefix="p16_oneshot_selftest_", suffix=".log")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(sample)
        result = evaluate("topup", "20261130", log_file=path, now_hm="1010", deadline_hm="1010")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if not result.ok:
        result = ActionResult("topup", "FAIL", "自测 fixture 未判定为完成: %s" % result.summary,
                              result.evidence)
    card = build_card(result)
    sent = False
    if not no_send:
        try:
            sent = _send_card(card)
        except Exception as e:
            print("[P16-ONESHOT][PUSH-FAIL] %r" % (e,))
    return result, card, sent


def _fmt_hm(hm):
    return "%s:%s" % (hm[:2], hm[2:])


def main(argv=None):
    ap = argparse.ArgumentParser(description="P16 一次性动作完成/失败告警")
    ap.add_argument("--action", choices=("topup", "signal"), help="一次性动作类型")
    ap.add_argument("--date", default=time.strftime("%Y%m%d"), help="日志日期 YYYYMMDD")
    ap.add_argument("--client", default=DEFAULT_CLIENT, help="QMT 客户端目录")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="日志归属模型名")
    ap.add_argument("--now", default=None, help="测试用当前时间 HH:MM（默认系统时间）")
    ap.add_argument("--deadline", default=None, help="判定截止 HH:MM（默认补仓 10:10 / 信号 10:05）")
    ap.add_argument("--log-file", default=None, help="直接指定 FormulaOutput 日志（测试/回放）")
    ap.add_argument("--no-send", action="store_true", help="只打印卡片 JSON，不推飞书")
    ap.add_argument("--self-test", action="store_true", help="用内置 fixture 触发一次测试告警")
    args = ap.parse_args(argv)
    if args.self_test:
        result, card, sent = self_test(no_send=args.no_send)
    else:
        if not args.action:
            ap.error("需要 --action topup|signal，或使用 --self-test")
        result, card, sent = run(args.action, args.date, client_dir=args.client,
                                 model=args.model, now_hm=args.now, deadline_hm=args.deadline,
                                 log_file=args.log_file, no_send=args.no_send)
    print("[P16-ONESHOT] %s %s: %s" % (result.action, result.status, result.summary))
    if args.no_send:
        print(json.dumps(card, ensure_ascii=False, indent=2))
    else:
        print("[P16-ONESHOT] 推送%s" % ("成功" if sent else "失败"))
    if result.status == "FAIL":
        return 2
    if result.status == "WARN":
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
