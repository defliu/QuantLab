# -*- coding: utf-8 -*-
"""飞书推送统一策略回归（T-20261109-002）。

覆盖：A 静默 / B 限频+状态变化 / C 白名单放行 / fail-open / 回滚开关 /
lark_push 两入口接线 / 静默不触发真实 CLI / 测试出口隔离。

**绝不真实推送**：lark_push.resolve_cli 在集成用例里被替换为「被调用即 AssertionError」
或假路径 + stub subprocess.run。
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import push_policy as PP  # noqa: E402
import lark_push as LP  # noqa: E402

PASS = 0
FAIL = 0


def _check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s  %s" % (name, detail))


def _cfg():
    return os.path.join(os.path.dirname(os.path.dirname(HERE)), "config", "feishu_push_policy.json")


def _ctx(tmp, env=None, now=None):
    return dict(config_path=_cfg(), state_dir=tmp, env=env or {},
                now=now or time.localtime())


def _d(kind, title, body, **kw):
    c = _ctx(kw.pop("tmp", None) or tempfile.mkdtemp(prefix="pp_"),
             env=kw.pop("env", None), now=kw.pop("now", None))
    c.update(kw)
    return PP.decide(kind, title, body, **c)


# ---------------------------------------------------------------- A 组
def test_a_mute():
    tmp = tempfile.mkdtemp(prefix="pp_a_")
    try:
        cases = [
            ("【DE保障 intraday 20261109】当日报告已存在，跳过重跑（幂等）", "A-幂等跳过"),
            ("G2 每日复跑 PASS（运行日 20261109）", "A-每日复跑PASS"),
            ("V1.3 每日复跑 PASS", "A-每日复跑PASS"),
            ("【DE保障 reconcile 20261109】执行完成，无异常未触发 DE", "A-无异常未触发"),
            ("【DE保障 data 20261109】执行完成 exit=0，报告: X", "A-DE完成"),
            ("[QMT] 夜间闭环已 PASS（复用已有报告）", "A-夜间复用"),
            ("【G2换仓 20261109】今日无买卖（持仓未满 15 日，保持 3 只）", "A-无买卖"),
            # 融合换仓同时命中 A-无买卖 与 A-ENS死口径；规则按配置顺序先命中 A-无买卖，
            # 只要静默即可（不要求具体规则名）。
            ("【融合换仓 20261109】今日无买卖（持仓未满 15 日，保持 2 只）", "A-无买卖"),
            ("【G2对账 20261109】成交=1 差额=0 孤儿=0 问题=0 无问题", "A-对账无问题"),
            ("[daily] 完成", "A-纯完成"),
            ("[retrain] 完成", "A-纯完成"),
            ("[P16 V1.x 候选断流告警] 20260929 DRY-RUN 清单缺失: x.csv", "A-测试污染"),
            ("📊 P16 盘后持仓复盘 · 2026-11-09 💼 7 只", "A-盘后旧卡"),
            ("【第 1/2 部分】 📊 P16 盘后持仓复盘 · 2026-11-09", "A-分片盘后"),
            ("【G2/ENS 健康检查 20261103】2 项异常 [FAIL] 融合桥心跳 stale", "A-ENS死口径"),
            ("G2/ENS 每日复跑 PASS（双方均无融合候选）", "A-每日复跑PASS"),
            ("【DE报告 close 20261110】❌ 推送正文抽取失败，本次未推送报告内容", "A-无内容空壳告警"),
            ("【DE报告 midday 20261110】❌ 推送正文抽取失败，本次未推送报告内容", "A-无内容空壳告警"),
            # 2026-11-11：$risky 恒真导致「执行完成 + ⚠报告含风险项」每天推空壳；
            # 脚本已改为不推，策略层再把 unless 收窄（只留「发现风险/差异」真差异），
            # 这里锁住「假风险标记也必须静默」。
            ("【DE保障 intraday 20261111】执行完成 exit=0，报告: D:\\QuantLab\\data\\schedules\\de_intraday_20261111.md ⚠ 报告含风险项，详见文件", "A-DE完成"),
            ("【DE保障 data 20261111】执行完成 exit=0，报告: X ⚠ 报告含风险项，详见文件", "A-DE完成"),
        ]
        for i, (line, expect_rule) in enumerate(cases):
            d = PP.decide("text", "", line, **_ctx(tempfile.mkdtemp(prefix="pp_a%d_" % i)))
            _check("A%02d 静默 %s（%s）" % (i + 1, expect_rule, line[:28]),
                   (not d["allow"]) and d["action"] == "mute" and d["rule"] == expect_rule, d)

        # 2026-11-11：旧的「报告含风险项」unless 例外已移除（$risky 恒真、每天推空壳）。
        # 现在带假风险标记的执行完成也必须静默；只有真「发现风险/差异」才放行。
        d = PP.decide("text", "", "【DE保障 data 20261109】执行完成 exit=0，报告: X ⚠ 报告含风险项",
                      **_ctx(tmp))
        _check("A16 假风险标记不再放行（静默）",
               (not d["allow"]) and d["rule"] == "A-DE完成", d)
        d = PP.decide("text", "", "【DE兜底 G2 20261109】deveco exit=0，⚠ 发现风险/差异",
                      **_ctx(tmp))
        _check("A17 unless 例外放行（DE 风险差异）", d["allow"], d)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- B 组
def test_b_limit_and_change_only():
    tmp = tempfile.mkdtemp(prefix="pp_b_")
    try:
        ctx = _ctx(tmp)
        d1 = PP.decide("text", "", "[QD] 夸克数据源 更新至2026.11.6 待下载（提醒）", **ctx)
        d2 = PP.decide("text", "", "[QD] 夸克数据源 更新至2026.11.6 待下载（提醒）", **ctx)
        d3 = PP.decide("text", "", "[QD] 夸克数据源 仍有待手动文件", **ctx)
        _check("B01 夸克当日第 1 条放行", d1["allow"] and d1["action"] == "daily_limit_pass", d1)
        _check("B02 夸克当日第 2 条静默", not d2["allow"] and d2["rule"] == "B-夸克当日一条", d2)
        _check("B03 夸克当日第 3 条静默（不同标题同规则）", not d3["allow"], d3)

        ctx2 = _ctx(tmp)
        g1 = PP.decide("text", "", "【G2换仓 20261109】今日无买卖（保持 3 只）", **ctx2)
        # A-无买卖先命中，所以「今日无买卖」是被 A 静默而非占 B 名额；这里验证有买卖时只 1 条
        ctx3 = _ctx(tmp)
        b1 = PP.decide("text", "", "【G2换仓 20261109】已下单 1 笔", **ctx3)
        b2 = PP.decide("text", "", "【G2换仓 20261109】已下单 2 笔", **ctx3)
        _check("B04 G2 换仓有买卖第 1 条放行", b1["allow"], b1)
        _check("B05 G2 换仓当日第 2 条静默", not b2["allow"], b2)
        _check("B06 无买卖走 A 静默（不占 B 名额）", not g1["allow"] and g1["action"] == "mute", g1)

        # change_only：同内容不重复推
        ctx4 = _ctx(tmp)
        warn = "V13 数据健康[WARN] 3 项：F5 坍缩（底层正常）20261106_final_list.csv。2026-11-09 20:25:02 · 需关注处理"
        w1 = PP.decide("card", "V13 数据健康[WARN] 3 项", warn, **ctx4)
        w2 = PP.decide("card", "V13 数据健康[WARN] 3 项",
                       warn.replace("20:25:02", "20:55:11"), **ctx4)
        w3 = PP.decide("card", "V13 数据健康[WARN] 6 项",
                       warn.replace("3 项", "6 项") + " 新增 F1 坍缩", **ctx4)
        _check("B07 数据健康首次放行", w1["allow"] and w1["action"] == "change_only_pass", w1)
        _check("B08 仅时间戳变化 → 静默", not w2["allow"] and w2["rule"] == "B-数据健康WARN", w2)
        _check("B09 告警项数变化 → 放行", w3["allow"] and w3["action"] == "change_only_pass", w3)

        # key_by_subject：V13 与 G2 各自独立，不能互相吃掉
        ctx5 = _ctx(tmp)
        PP.decide("card", "V13 数据健康[WARN] 3 项", warn, **ctx5)
        g = PP.decide("card", "G2 数据健康[WARN] 1 项",
                      "G2 数据健康[WARN] 1 项：G2 候选池枯竭 20261105_g2_top10.csv 仅 3 行候选", **ctx5)
        _check("B10 V13/G2 指纹独立（G2 首条仍放行）", g["allow"] and g["action"] == "change_only_pass", g)

        # 链路巡检异常：每日 3 条上限
        ctx6 = _ctx(tmp)
        rs = [PP.decide("card", "[QD] P16 链路巡检异常", "hub 未监听", **ctx6) for _ in range(4)]
        _check("B11 巡检异常前 3 条放行", all(x["allow"] for x in rs[:3]), rs[:3])
        _check("B12 巡检异常第 4 条静默", not rs[3]["allow"] and rs[3]["rule"] == "B-链路巡检异常", rs[3])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- C 组
def test_c_allow():
    tmp = tempfile.mkdtemp(prefix="pp_c_")
    try:
        cases = [
            ("text", "", "[QD] P16 午间链路复盘 20261109 12:00 【hub】58610 g2✔"),
            ("text", "", "[QD] P16 盘后复盘 20261109 16:50（正文含『无问题』也不该被 A 规则误伤）"),
            ("text", "", "[QD] P16 纸面前向日报 43f G2 纸面主臂"),
            ("text", "", "[QD] 盘前竞价预判 11-09：正常"),
            ("text", "", "[QD] V1.3 候选清单已生成：候选 4 只"),
            ("text", "", "[QD] G2 换仓复核 2026-11-09：0 腿计划全对齐；603986 触发-7%止损成交"),
            ("text", "", "[QD] 盘前复核1109：链路OK，账户持仓异常少5只需人工核对"),
            ("card", "情绪周期日报 · 20261109 修复", "阶段：修复（连续第 47 天）"),
            ("card", "[QMT] 夜间闭环补跑 PASS", "BUILD_TAG=20261108-211002"),
            ("card", "[QD] 夸克数据源 有新版本", "版本 更新至2026.11.6：就绪 7"),
            ("text", "", "【G2对账 20261109】委托回报超时 ErrorID: 200003（正文含 P0 关键词）"),
            ("card", "V13 数据健康[ERROR] 1 项", "V13-pool 坍缩 SC_F5：恒值=主源失效"),
            # 2026-12-01（T-20261201-003）：经营指标从盘后复盘拆回独立卡，
            # 「各策略经营指标 ·」不再被 A-盘后旧卡 静默，改走 C-经营指标 白名单。
            ("card", "[QD] 各策略经营指标 · 2026-12-01", "已部署 3 个策略　合计资金池 ¥300,000"),
            ("card", "各策略经营指标 · 2026-12-01", "已部署 3 个策略　合计资金池 ¥300,000"),
        ]
        for i, item in enumerate(cases):
            kind, title, body = item
            d = PP.decide(kind, title, body, **_ctx(tmp))
            _check("C%02d 白名单放行 %s" % (i + 1, (title or body)[:34]),
                   d["allow"] and d["action"] == "allow", d)

        # DE 执行异常：2026-11-10 起脚本层已不推，策略层改为「当日限 1 条」兜底
        # （不再是 C 组无条件白名单，防止旧版本脚本/手工补跑重复刷）
        ctx_de = _ctx(tmp)
        d1 = PP.decide("text", "", "【DE保障 nightly 20261109】DE 执行异常 exit=124，报告: X", **ctx_de)
        d2 = PP.decide("text", "", "【DE保障 data 20261109】DE 执行异常 exit=1，报告: Y", **ctx_de)
        _check("C14 DE 执行异常当日首条放行", d1["allow"] and d1["action"] == "daily_limit_pass", d1)
        _check("C15 DE 执行异常当日第 2 条静默",
               (not d2["allow"]) and d2["rule"] == "B-DE异常限频", d2)

        # 2026-11-11：夜间闭环补跑 FAIL 卡不再无条件走白名单（11-11 00:00~01:00 同因连刷 5 张），
        # 改为当日限 2 条兜底；PASS / 6 次收口卡仍走 C-夜间真结果白名单。
        ctx_qmt = _ctx(tmp)
        q1 = PP.decide("card", "[QMT] 夜间闭环补跑 FAIL", "deploy=拒绝（交易时段）", **ctx_qmt)
        q2 = PP.decide("card", "[QMT] 夜间闭环补跑 FAIL", "deploy=拒绝（交易时段）", **ctx_qmt)
        q3 = PP.decide("card", "[QMT] 夜间闭环补跑 FAIL", "deploy=FAIL（重启失败）", **ctx_qmt)
        _check("C17 夜间补跑 FAIL 首条放行", q1["allow"] and q1["rule"] == "B-夜间补跑FAIL限频", q1)
        _check("C18 夜间补跑 FAIL 第 2 条放行（留一次给不同原因）",
               q2["allow"] and q2["rule"] == "B-夜间补跑FAIL限频", q2)
        _check("C19 夜间补跑 FAIL 第 3 条静默",
               (not q3["allow"]) and q3["rule"] == "B-夜间补跑FAIL限频", q3)

        # 真 P0 关键词在正文（scope=subject_and_body）也必须放行，即使标题像成功通知
        d = PP.decide("text", "", "G2 每日复跑 PASS\n但柜台回报 200003 超时，委托丢失", **_ctx(tmp))
        _check("C16 正文含 200003 时压过 A-PASS 静默", d["allow"] and d["rule"] == "C-真P0", d)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- fail-open / 回滚
def test_failopen_and_killswitch():
    tmp = tempfile.mkdtemp(prefix="pp_f_")
    try:
        d = PP.decide("text", "", "【DE保障 intraday】当日报告已存在，跳过重跑（幂等）",
                      config_path=os.path.join(tmp, "nope.json"), state_dir=tmp, env={})
        _check("F01 配置缺失 → fail-open 放行", d["allow"] and d["action"] == "fail_open", d)

        bad = os.path.join(tmp, "bad.json")
        io.open(bad, "w", encoding="utf-8").write("{not json")
        d = PP.decide("text", "", "[daily] 完成", config_path=bad, state_dir=tmp, env={})
        _check("F02 配置损坏 → fail-open 放行", d["allow"] and d["action"] == "fail_open", d)

        d = PP.decide("text", "", "[daily] 完成", **_ctx(tmp, env={"LARK_PUSH_POLICY": "off"}))
        _check("F03 env off → 全放行", d["allow"] and d["action"] == "off", d)

        d = PP.decide("text", "", "[daily] 完成", **_ctx(tmp, env={"LARK_PUSH_POLICY": "dry"}))
        _check("F04 dry → 判定但不静默", d["allow"] and d["action"] == "dry_would_mute", d)
        _check("F04b dry → 不写静默审计（不污染削减量统计）",
               PP.summarize(state_dir=tmp) == {}, PP.summarize(state_dir=tmp))

        off = os.path.join(tmp, PP.OFF_FILE)
        io.open(off, "w", encoding="utf-8").write("off")
        d = PP.decide("text", "", "[daily] 完成", **_ctx(tmp))
        _check("F05 停机开关文件 → 全放行", d["allow"] and d["action"] == "off", d)
        os.remove(off)

        # 默认（无规则命中）放行
        d = PP.decide("text", "", "一条全新的、未配置的告警", **_ctx(tmp))
        _check("F06 无规则命中 → default allow", d["allow"] and d["action"] == "default", d)

        # 状态目录不可写：用非法路径模拟，必须 fail-open 而不是抛异常
        d = PP.decide("text", "", "[daily] 完成", config_path=_cfg(),
                      state_dir="Z:\\__pp_no_such_dir__\\x", env={})
        _check("F07 状态目录异常 → 不抛异常且放行", d["allow"], d)

        # 被拦消息留下审计痕迹
        d = PP.decide("text", "", "[daily] 完成", **_ctx(tmp))
        st = PP.summarize(state_dir=tmp)
        _check("F08 静默写审计 jsonl（summarize 可读）",
               any(k.startswith("mute/") for k in st), st)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- lark_push 接线
def test_lark_push_wiring():
    tmp = tempfile.mkdtemp(prefix="pp_w_")
    orig_cli, orig_state, orig_off = LP.resolve_cli, None, None
    try:
        # 指向临时状态目录，避免污染生产 data/schedules
        import push_policy as _P
        orig_state = _P.DEFAULT_STATE_DIR
        _P.DEFAULT_STATE_DIR = tmp

        calls = []

        def _boom(*a, **k):
            calls.append("cli")
            raise AssertionError("静默消息不应触碰 lark-cli")

        LP.resolve_cli = _boom
        ok = LP.send_text("[daily] 完成")
        _check("W01 send_text 静默返回 True", ok is True, ok)
        _check("W02 send_text 静默未调 resolve_cli", calls == [], calls)

        card = {"schema": "2.0", "header": {"title": {"tag": "plain_text", "content": "[daily] 完成"}},
                "body": {"elements": [{"tag": "markdown", "content": "无内容"}]}}
        ok2 = LP.send_card(card)
        _check("W03 send_card 静默返回 True", ok2 is True, ok2)
        _check("W04 send_card 静默未调 resolve_cli", calls == [], calls)

        # 白名单消息必须真的走 CLI 路径（用假 cli + stub subprocess 验证不静默）
        LP.resolve_cli = lambda: "fake-cli.exe"
        import subprocess as _sp
        orig_run = _sp.run

        class _R(object):
            returncode = 0
            stdout = '{"ok": true}'
            stderr = ""

        def _fake_run(argv, **kw):
            calls.append("sent")
            return _R()

        _sp.run = _fake_run
        LP._cli_cache.clear()
        try:
            ok3 = LP.send_text("[QD] P16 盘后复盘 20261109 16:50 全部正常",
                               target=["--user-id", "ou_test"], as_ident="bot")
            _check("W05 白名单消息正常发送（返回 True）", ok3 is True, ok3)
            _check("W06 白名单消息确实调用了 CLI", "sent" in calls, calls)
        finally:
            _sp.run = orig_run
    finally:
        LP.resolve_cli = orig_cli
        if orig_state is not None:
            import push_policy as _P
            _P.DEFAULT_STATE_DIR = orig_state
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- 辅助语义
def test_helpers():
    _check("H01 text subject 取正文首行（忽略 title 标签）",
           PP.subject_of("G2 通知", "【DE保障 data】执行完成 exit=0\n第二行", "text")
           == "【DE保障 data】执行完成 exit=0")
    _check("H02 card subject 用 header 标题",
           PP.subject_of("", "正文", "card") == "正文")
    _check("H03 card header 标题优先",
           PP.subject_of("[QD] P16 盘后复盘", "正文", "card") == "[QD] P16 盘后复盘")
    a = PP._normalize("WARN 3 项 · 2026-11-09 20:25:02 · 需关注处理")
    b = PP._normalize("WARN 3 项 · 2026-11-09 20:55:11 · 需关注处理")
    c = PP._normalize("WARN 6 项 · 2026-11-09 20:25:02 · 需关注处理")
    _check("H04 normalize 剥离时间戳", a == b, (a, b))
    _check("H05 normalize 保留告警条数（状态变化可识别）", a != c, (a, c))


if __name__ == "__main__":
    print("== 飞书推送策略回归（T-20261109-002）==")
    test_a_mute()
    test_b_limit_and_change_only()
    test_c_allow()
    test_failopen_and_killswitch()
    test_lark_push_wiring()
    test_helpers()
    print("\nPASS=%d FAIL=%d" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)
