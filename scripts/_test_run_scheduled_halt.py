# coding: utf-8
"""run_scheduled.ps1 停机开关护栏回归（2026-11-15, T-20261115-002 第二批铺路）。

验证 AGENTS §9「编辑被计划任务调用的脚本前先落开关」的护栏能力：
  * BOM 恰好 1 个 UTF-8 BOM（含中文 .ps1 硬规则，T-20260903-015 教训）
  * 开关存在 + Mode=daily → 整轮跳过，且不产生任何副作用（不写日志/不跑 Python/不碰候选）
  * 开关不存在 + Mode=daily → 护栏不误拦（周日会被交易日闸跳过，属预期）
  * 开关存在但 Mode!=daily → 不拦（monitor/retrain/factor 不受 daily 开关影响）
  * 成功分支（护栏未触发）必须真跑一遍（AGENTS 硬规则）
  * 开关文件默认不存在（只加能力不激活，周一 16:30 生产照常跑）

测试用 PowerShell 实跑脚本，但：
  * 周日（非交易日）触发时脚本在交易日闸处 exit 0，不会执行业务段；
  * 开关存在时在交易日闸之前就 exit 0；
  * 测试前后对 P16 data/schedules 做快照比对，确认零新增日志/产物。
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = r"D:\QuantLab"
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
PS1 = os.path.join(P16, "run_scheduled.ps1")
SCHED = os.path.join(P16, "data", "schedules")
OFF = os.path.join(SCHED, "run_scheduled_daily_off")

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _run_ps(mode="daily", extra_env=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        env.update(extra_env)
    p = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", PS1, "-Mode", mode],
        capture_output=True, timeout=120, env=env,
    )
    out = (p.stdout or b"").decode("utf-8", "replace")
    err = (p.stderr or b"").decode("utf-8", "replace")
    return p.returncode, out + err


def _snapshot():
    """P16 data/schedules 目录快照（文件名 + mtime_ns + 字节），用于零副作用判定。"""
    snap = {}
    if not os.path.isdir(SCHED):
        return snap
    for name in os.listdir(SCHED):
        p = os.path.join(SCHED, name)
        if not os.path.isfile(p):
            continue
        st = os.stat(p)
        with open(p, "rb") as fh:
            snap[name] = (st.st_size, st.st_mtime_ns, fh.read())
    return snap


class TestRunScheduledHaltSwitch(unittest.TestCase):
    def setUp(self):
        # 保存生产开关的原有状态，再清掉以保证测试隔离。
        # 2026-11-15 修：旧实现无条件 os.remove(OFF)，会吞掉外部（agent 编辑活跃脚本前
        # 按 AGENTS §9 落下）的停机开关 —— 全量回归跑一次就把生产护栏删了。
        self._orig_off = None
        if os.path.exists(OFF):
            with open(OFF, "rb") as fh:
                self._orig_off = fh.read()
            os.remove(OFF)

    def tearDown(self):
        # 恢复原有状态，绝不无条件删除（外部落下的开关必须原样保留）
        if os.path.exists(OFF):
            os.remove(OFF)
        if self._orig_off is not None:
            with open(OFF, "wb") as fh:
                fh.write(self._orig_off)

    # ---------- BOM / 静态 ----------
    def test_bom_exactly_one(self):
        with open(PS1, "rb") as fh:
            b = fh.read()
        n = 0
        while n + 2 < len(b) and b[n] == 0xEF and b[n + 1] == 0xBB and b[n + 2] == 0xBF:
            n += 3
        self.assertEqual(n // 3, 1, "含中文 .ps1 必须恰好 1 个 UTF-8 BOM")

    def test_source_has_guard_block(self):
        with open(PS1, "r", encoding="utf-8-sig") as fh:
            src = fh.read()
        self.assertIn("run_scheduled_daily_off", src)
        self.assertIn("AGENTS §9", src)
        self.assertIn('$Mode -eq \'daily\'', src)
        # 护栏必须在交易日闸之前（否则拦不住）
        self.assertLess(src.index("run_scheduled_daily_off"),
                        src.index("A股交易日判断"),
                        "停机开关必须早于交易日闸，才能真正跳过整轮")
        # 护栏必须在 Python 解释器探针之前（否则仍会跑 python）
        self.assertLess(src.index("run_scheduled_daily_off"),
                        src.index("Get-GoodPy"))

    def test_off_switch_absent_by_default(self):
        if self._orig_off is not None:
            self.skipTest("外部已落停机开关（AGENTS §9 编辑期），默认态断言不适用；由 restore 用例保证不吞")
        self.assertFalse(os.path.exists(OFF),
                         "护栏只加能力不激活；开关存在会跳过周一 16:30 正常生产")

    def test_external_switch_is_restored(self):
        """回归（2026-11-15）：外部预置的停机开关，跑完整套测试后必须原样存在。
        防止再次出现「全量回归把生产护栏删掉」的事故。"""
        sentinel = b"EXTERNAL-HALT-DO-NOT-REMOVE\n"
        with open(OFF, "wb") as fh:
            fh.write(sentinel)
        try:
            case = TestRunScheduledHaltSwitch("test_switch_present_daily_skips_whole_round")
            result = unittest.TestResult()
            case.run(result)
            self.assertTrue(result.wasSuccessful(),
                            "子用例失败: %s" % (result.errors + result.failures))
            self.assertTrue(os.path.exists(OFF), "外部开关被测试吞掉了")
            with open(OFF, "rb") as fh:
                self.assertEqual(fh.read(), sentinel, "外部开关内容被改写")
        finally:
            if os.path.exists(OFF):
                os.remove(OFF)

    # ---------- 分支：开关存在 ----------
    def test_switch_present_daily_skips_whole_round(self):
        with open(OFF, "w", encoding="utf-8") as fh:
            fh.write("")
        before = _snapshot()
        # 快照里先剔除开关本身（它是测试自己创建的）
        before.pop(os.path.basename(OFF), None)
        rc, out = _run_ps("daily")
        self.assertEqual(rc, 0, "停机开关命中应 exit 0（不算失败）")
        self.assertIn("[STOP]", out)
        self.assertIn("停机开关存在", out)
        self.assertNotIn("使用 Python", out, "不得执行 Python 解释器探针")
        self.assertNotIn("确认 A 股交易日", out, "不得进入交易日闸之后")
        after = _snapshot()
        after.pop(os.path.basename(OFF), None)
        self.assertEqual(before, after, "开关命中时不得产生任何日志/产物副作用")

    def test_switch_present_but_other_mode_not_blocked(self):
        with open(OFF, "w", encoding="utf-8") as fh:
            fh.write("")
        rc, out = _run_ps("monitor")
        self.assertEqual(rc, 0)
        self.assertNotIn("[STOP]", out, "daily 开关不得影响 monitor 模式")

    # ---------- 分支：开关不存在（成功分支真跑） ----------
    def test_switch_absent_daily_not_blocked(self):
        self.assertFalse(os.path.exists(OFF))
        rc, out = _run_ps("daily")
        self.assertEqual(rc, 0)
        self.assertNotIn("[STOP]", out, "开关不存在时护栏不得误拦")
        # 周日非交易日：应走到交易日闸并跳过；若恰逢交易日，会走业务段（也属正常）
        self.assertTrue(("非 A 股交易日" in out) or ("确认 A 股交易日" in out),
                        "应至少走到交易日闸，证明未被护栏截断")

    # ---------- 只读约束 ----------
    def test_halt_guard_does_not_add_write_calls(self):
        """护栏段本身不得含下单/推送/写生产产物调用。"""
        with open(PS1, "r", encoding="utf-8-sig") as fh:
            lines = fh.read().splitlines()
        start = next(i for i, l in enumerate(lines) if "停机开关护栏" in l)
        block = "\n".join(lines[start:start + 14])
        for banned in ("passorder", "notify_feishu", "push_alert_card", "--live"):
            self.assertNotIn(banned, block)


if __name__ == "__main__":
    unittest.main(verbosity=2)
