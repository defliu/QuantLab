# -*- coding: utf-8 -*-
"""oneshot_alert.py 离线回归：一次性补仓 / 信号完成与失败告警。

全部使用内存日志或临时文件，不读生产日志、不写客户端、不推飞书。
"""
import json
import os
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import oneshot_alert as OA  # noqa: E402

PASS = 0
FAIL = 0
MODEL = "STRATEGY_P16_G2_SELFCONTAINED"
PREFIX_LEN = len("output = ")


def _check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s  %s" % (name, detail))


def _line(output, model=MODEL, owner=True):
    if not owner:
        return output
    return (r"2026-11-30 09:50:00,000 [INFO] [0x00000001] reqid = "
            r"0D:\QMT交易端模拟\python\%s.py_0001, output = %s" % (model, output))


def _topup(date="20261130", count=2):
    return _line("[P16G2I][TOPUP] date=%s 一次性补仓 %d 只 目标32666.67/只 "
                 "预计金额60000 池=100000 deploy=0.98" % (date, count))


def _fill(sid, status="FILLED", reason="一次性补仓至等权目标32667",
          date="20261130", code="000863.SZ"):
    return _line("[P16G2I][FILL] %s %s %s BUY vol=2000 px=3.1470 src=deal "
                 "status=%s ref=3.147 slip=0.00%% gap=0.00%% retry=0 oids=1 | %s"
                 % (date, sid, code, status, reason))


def _eval_topup(lines, now="1000", deadline="1010"):
    return OA.evaluate_topup(lines, now, deadline, date="20261130")


def test_topup_missing_and_deadline():
    lines = [_line("[P16G2I][SIG-START] date=20261130 snap=20261127 n=4863")]
    r1 = _eval_topup(lines, now="1000")
    r2 = _eval_topup(lines, now="1011")
    _check("A5-T01 截止前未见 TOPUP -> WARN", r1.status == "WARN", r1)
    _check("A5-T02 截止后未见 TOPUP -> FAIL", r2.status == "FAIL", r2)


def test_topup_success_ignores_new_entry():
    lines = [
        _topup(count=2),
        _fill("P16_20261130_0001"),
        _fill("P16_20261130_0002", code="600519.SH"),
        _fill("P16_20261130_0003", code="000001.SZ",
              reason="新晋建仓 prob=0.81"),
    ]
    r = _eval_topup(lines, now="1010")
    _check("A5-T03 2 个补仓 FILL + 1 个新开仓 FILL -> OK",
           r.status == "OK" and "2 只全部 FILLED" in r.summary, r)
    _check("A5-T04 新开仓成交不进入补仓证据",
           all("P16_20261130_0003" not in x for x in r.evidence), r.evidence)


def test_topup_partial_updates_final_status():
    lines = [
        _topup(count=1),
        _fill("P16_20261130_0001", status="PARTIAL_FILLED"),
        _fill("P16_20261130_0001", status="FILLED"),
    ]
    r = _eval_topup(lines, now="1010")
    _check("A5-T05 同 sid 先部分后全成，以最后状态判 OK", r.status == "OK", r)


def test_topup_failures():
    rejected = [_topup(count=1), _fill("P16_20261130_0001", status="REJECTED")]
    abandoned = [_topup(count=1), _fill("P16_20261130_0001", status="ABANDONED")]
    partial = [_topup(count=1), _fill("P16_20261130_0001", status="PARTIAL_FILLED")]
    missing = [_topup(count=2), _fill("P16_20261130_0001")]
    _check("A5-T06 补仓 REJECTED -> FAIL",
           _eval_topup(rejected).status == "FAIL", _eval_topup(rejected))
    _check("A5-T07 补仓 ABANDONED -> FAIL",
           _eval_topup(abandoned).status == "FAIL", _eval_topup(abandoned))
    _check("A5-T08 截止前部分成交 -> WARN",
           _eval_topup(partial, now="1000").status == "WARN", _eval_topup(partial, now="1000"))
    _check("A5-T09 截止后部分成交 -> FAIL",
           _eval_topup(partial, now="1011").status == "FAIL", _eval_topup(partial, now="1011"))
    _check("A5-T10 截止前少成交 -> WARN",
           _eval_topup(missing, now="1000").status == "WARN", _eval_topup(missing, now="1000"))
    _check("A5-T11 截止后少成交 -> FAIL",
           _eval_topup(missing, now="1011").status == "FAIL", _eval_topup(missing, now="1011"))


def test_topup_zero_and_extra():
    zero = [_topup(count=0)]
    extra = [_topup(count=1), _fill("P16_20261130_0001"), _fill("P16_20261130_0002")]
    r0 = _eval_topup(zero)
    r1 = _eval_topup(extra)
    _check("A5-T12 TOPUP 计划 0 只 -> OK", r0.status == "OK", r0)
    _check("A5-T13 补仓成交数超过计划 -> FAIL（疑似重复下单）",
           r1.status == "FAIL" and "超过计划" in r1.summary, r1)


def test_topup_latest_plan_governs():
    lines = [
        _topup(count=1),
        _fill("P16_20261130_0001"),
        _topup(count=0),
    ]
    r = _eval_topup(lines)
    _check("A5-T14 同日重启后最新 TOPUP=0 -> OK（已达标）",
           r.status == "OK" and "计划 0 只" in r.summary, r)


def test_signal_paths():
    done = [_line("[P16G2I][SIG-DONE] 0 耗时 264.4s")]
    done_then_expired = done + [_line("[P16G2I][SIG-EXPIRED] 过信号时点")]
    err = [_line("[P16G2I][SIG-ERR] 模型推理失败")]
    expired = [_line("[P16G2I][SIG-EXPIRED] 过信号时点")]
    skip = [_line("[P16G2I][SIG-SKIP] 被动模式")]
    plan = [_line("[P16G2I][SIG-PLAN] {'tier': 2, 'buys': 1} orders=1")]
    _check("A5-T15 SIG-DONE -> OK",
           OA.evaluate_signal(done, "1000", "1005").status == "OK")
    _check("A5-T16 SIG-DONE 后的 SIG-EXPIRED 不推翻完成",
           OA.evaluate_signal(done_then_expired, "1300", "1005").status == "OK")
    _check("A5-T17 SIG-ERR -> FAIL",
           OA.evaluate_signal(err, "1000", "1005").status == "FAIL")
    _check("A5-T18 仅 SIG-EXPIRED -> FAIL",
           OA.evaluate_signal(expired, "1000", "1005").status == "FAIL")
    _check("A5-T19 SIG-SKIP -> WARN",
           OA.evaluate_signal(skip, "1000", "1005").status == "WARN")
    _check("A5-T20 SIG-PLAN 截止前 -> WARN",
           OA.evaluate_signal(plan, "1000", "1005").status == "WARN")
    _check("A5-T21 SIG-PLAN 截止后无 DONE -> FAIL",
           OA.evaluate_signal(plan, "1006", "1005").status == "FAIL")


def test_model_filter_and_continuation():
    other = [
        _line("[P16G2I][TOPUP] date=20261130 一次性补仓 1 只", model="OTHER_MODEL"),
        _line("[P16G2I][FILL] 20261130 X1 000001.SZ BUY vol=100 px=1.0000 src=deal "
              "status=FILLED ref=1.000 slip=0.00% gap=0.00% retry=0 oids=1 | "
              "一次性补仓至等权目标", model="OTHER_MODEL"),
    ]
    lines = OA.model_lines("\n".join(other), MODEL)
    r_other = _eval_topup(lines, now="1011")
    _check("A5-T22 其他模型日志被忽略", r_other.status == "FAIL", r_other)

    continuation = "\n".join([
        _line("[P16G2I][SIG-START] date=20261130 snap=20261127 n=4863"),
        _topup(count=1)[_topup(count=1).index("output = ") + PREFIX_LEN:],
        _fill("P16_20261130_0001")[_fill("P16_20261130_0001").index("output = ")
                                    + PREFIX_LEN:],
    ])
    lines2 = OA.model_lines(continuation, MODEL)
    r_cont = _eval_topup(lines2)
    _check("A5-T23 无 reqid 续行继承模型归属并完成判定",
           r_cont.status == "OK", r_cont)


def test_card_and_self_test():
    result, card, sent = OA.self_test(no_send=True)
    title = ((card.get("header") or {}).get("title") or {}).get("content") or ""
    _check("A5-T24 --self-test fixture 自身判定 OK", result.status == "OK", result)
    _check("A5-T25 完成卡标题与心跳告警独立",
           title == "P16 一次性动作完成 · 补仓" and
           title != "Quant_P16_Heartbeat_Alarm", title)
    _check("A5-T26 self-test --no-send 不推送", sent is False)
    _check("A5-T27 卡片可 JSON 序列化", bool(json.dumps(card, ensure_ascii=False)))

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    r = subprocess.run([sys.executable, os.path.join(HERE, "oneshot_alert.py"),
                        "--self-test", "--no-send"],
                       cwd=HERE, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    out = (r.stdout or "") + (r.stderr or "")
    _check("A5-T28 CLI --self-test --no-send rc=0", r.returncode == 0, (r.returncode, out[-400:]))
    _check("A5-T29 CLI 输出独立标题卡片",
           '"content": "P16 一次性动作完成 · 补仓"' in out, out[-800:])


def test_evaluate_reads_temp_log():
    tmp = tempfile.mkdtemp(prefix="p16_oneshot_a5_")
    try:
        p = os.path.join(tmp, "XtClient_FormulaOutput_20261130.log")
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join([_topup(count=1), _fill("P16_20261130_0001")]))
        r = OA.evaluate("topup", "20261130", log_file=p, model=MODEL,
                        now_hm="1010", deadline_hm="1010")
        _check("A5-T30 临时日志完整走 evaluate -> OK", r.status == "OK", r)
        _check("A5-T31 证据带日志路径", any(p in x for x in r.evidence), r.evidence)
    finally:
        for name in os.listdir(tmp):
            try:
                os.remove(os.path.join(tmp, name))
            except OSError:
                pass
        os.rmdir(tmp)


def main():
    test_topup_missing_and_deadline()
    test_topup_success_ignores_new_entry()
    test_topup_partial_updates_final_status()
    test_topup_failures()
    test_topup_zero_and_extra()
    test_topup_latest_plan_governs()
    test_signal_paths()
    test_model_filter_and_continuation()
    test_card_and_self_test()
    test_evaluate_reads_temp_log()


if __name__ == "__main__":
    print("== oneshot_alert 一次性动作告警回归（A5）==")
    main()
    print("\nPASS=%d FAIL=%d" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)
