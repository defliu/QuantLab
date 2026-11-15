# coding: utf-8
"""check_capital_base_consistency.py 回归（2026-11-15, T-20261115-002）。

覆盖：
  * 成功分支 rc=0 真跑（AGENTS 硬规则）
  * 四处各自失配 -> FAIL-LOUD
  * yaml 行级解析只取 g2_bridge 段（沙箱 2 万不得被误判）
  * GBK build 产物读取
  * 零副作用前后快照
  * 只读：不下单、不改文件、不推飞书
"""
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_capital_base_consistency.py")
spec = importlib.util.spec_from_file_location("cbc", SCRIPT)
cbc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cbc)

P16_REL = os.path.join("projects", "Project_16_LightGBM股票大师")


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _snapshot(root):
    snap = {}
    for base, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(base, f)
            st = os.stat(p)
            with open(p, "rb") as fh:
                snap[os.path.relpath(p, root)] = (st.st_size, st.st_mtime_ns, fh.read())
    return snap


YAML_OK = """\
account:
  total_capital: 10000000
strategies:
  - key: atr_lowvol_equalweight
    capital_base: 100000
  - key: g2_bridge
    capital_base: 100000
    max_hold: 3
  - key: g2_exec_sandbox
    capital_base: 20000
  - key: all_weather
    capital_base: 100000
"""

GBK_OK = "# coding=gbk\nCAPITAL_BASE = 100000.0   # builder 覆盖\nPRICE_TOLERANCE = 1.02\n"


class TestCapitalBaseConsistency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.pool = os.path.join(self.root, "pool")
        self._seed(100000.0)

    def tearDown(self):
        self.tmp.cleanup()

    def _seed(self, val, which="all"):
        vals = {"S1": val, "S2": val, "S3": val, "S4": val}
        if which != "all":
            vals[which] = 93501.0
        _write(os.path.join(self.root, "config", "capital_allocation.yaml"),
               YAML_OK.replace("capital_base: 100000\n    max_hold: 3",
                               "capital_base: %d\n    max_hold: 3" % int(vals["S1"])))
        _write(os.path.join(self.pool, "config", "capital_allocation.yaml"),
               YAML_OK.replace("capital_base: 100000\n    max_hold: 3",
                               "capital_base: %d\n    max_hold: 3" % int(vals["S2"])))
        _write(os.path.join(self.pool, "g2_bridge", "g2_strategy_capital.json"),
               json.dumps({"capital": vals["S3"], "account_id": "67014907"}))
        p = os.path.join(self.root, P16_REL, "build", "strategy_p16_g2_exec.py")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="gbk") as f:
            f.write(GBK_OK.replace("CAPITAL_BASE = 100000.0",
                                   "CAPITAL_BASE = %d.0" % int(vals["S4"])))

    def _run(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = cbc.main(list(args))
        return rc, buf.getvalue()

    # ---------- 成功分支 ----------
    def test_success_all_four_equal_rc0(self):
        rc, out = self._run("--root", self.root, "--pool", self.pool)
        self.assertEqual(rc, 0, "四处一致必须走 rc=0 成功分支")
        self.assertIn("PASS 四处一致", out)
        self.assertIn("S1 分配表(仓库权威)", out)
        self.assertIn("S4 执行壳护栏(主号)", out)

    def test_success_json(self):
        rc, out = self._run("--root", self.root, "--pool", self.pool, "--json")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertTrue(d["clean"])
        self.assertEqual(d["distinct"], [100000.0])
        self.assertEqual(len(d["items"]), 4)
        self.assertTrue(all(i["ok"] for i in d["items"]))

    # ---------- 逐处失配 ----------
    def test_s1_mismatch(self):
        self._seed(100000.0, "S1")
        rc, out = self._run("--root", self.root, "--pool", self.pool)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL-LOUD", out)
        self.assertIn("S1 分配表(仓库权威)", out)

    def test_s2_mismatch(self):
        self._seed(100000.0, "S2")
        rc, out = self._run("--root", self.root, "--pool", self.pool)
        self.assertEqual(rc, 1)
        self.assertIn("S2 分配表(池副本)", out)

    def test_s3_mismatch(self):
        self._seed(100000.0, "S3")
        rc, out = self._run("--root", self.root, "--pool", self.pool)
        self.assertEqual(rc, 1)
        self.assertIn("S3 计划层预算基数", out)

    def test_s4_mismatch(self):
        self._seed(100000.0, "S4")
        rc, out = self._run("--root", self.root, "--pool", self.pool)
        self.assertEqual(rc, 1)
        self.assertIn("S4 执行壳护栏(主号)", out)

    # ---------- 解析器细节 ----------
    def test_yaml_only_g2_segment(self):
        """沙箱 2 万是灰度，不得被当作 g2_bridge 的值。"""
        p = os.path.join(self.root, "config", "capital_allocation.yaml")
        self.assertEqual(cbc.yaml_g2_base(p)[0], 100000.0)

    def test_yaml_missing_file(self):
        v, why = cbc.yaml_g2_base(os.path.join(self.root, "nope.yaml"))
        self.assertIsNone(v)
        self.assertIn("不存在", why)

    def test_yaml_no_g2_segment(self):
        p = os.path.join(self.root, "no_g2.yaml")
        _write(p, "strategies:\n  - key: other\n    capital_base: 5000\n")
        v, why = cbc.yaml_g2_base(p)
        self.assertIsNone(v)
        self.assertIn("未找到", why)

    def test_gbk_capital_base(self):
        p = os.path.join(self.root, P16_REL, "build", "strategy_p16_g2_exec.py")
        self.assertEqual(cbc.gbk_capital_base(p)[0], 100000.0)

    def test_json_capital_missing_field(self):
        p = os.path.join(self.root, "x.json")
        _write(p, json.dumps({"note": "no capital"}))
        v, why = cbc.json_capital(p)
        self.assertIsNone(v)
        self.assertIn("缺少", why)

    # ---------- 零副作用 / 只读 ----------
    def test_zero_side_effects_success(self):
        before = _snapshot(self.root)
        self._run("--root", self.root, "--pool", self.pool)
        self.assertEqual(before, _snapshot(self.root))

    def test_zero_side_effects_fail_path(self):
        self._seed(100000.0, "S3")
        before = _snapshot(self.root)
        self._run("--root", self.root, "--pool", self.pool)
        self.assertEqual(before, _snapshot(self.root))

    def test_default_no_report_written(self):
        self._run("--root", self.root, "--pool", self.pool)
        self.assertFalse(os.path.exists(os.path.join(self.root, "report.md")))

    def test_out_writes_only_when_explicit(self):
        outp = os.path.join(self.root, "out", "report.md")
        rc, _ = self._run("--root", self.root, "--pool", self.pool, "--out", outp)
        self.assertEqual(rc, 2, "目录不存在时 fail-loud 返回 2")
        os.makedirs(os.path.dirname(outp), exist_ok=True)
        rc, _ = self._run("--root", self.root, "--pool", self.pool, "--out", outp)
        self.assertEqual(rc, 0)
        with open(outp, encoding="utf-8") as fh:
            self.assertIn("G2 预算基数一致性检查", fh.read())

    def test_bad_root_rc2(self):
        rc, _ = self._run("--root", os.path.join(self.root, "nope"), "--pool", self.pool)
        self.assertEqual(rc, 2)

    def test_source_read_only(self):
        with open(SCRIPT, encoding="utf-8") as fh:
            src = fh.read()
        for banned in ("passorder", "push_alert_card", "--live", "subprocess.call",
                       "os.remove", "shutil.rmtree"):
            self.assertNotIn(banned, src)

    # ---------- 真实仓库集成（只读） ----------
    def test_real_workspace_integration(self):
        real = r"D:\QuantLab"
        if not os.path.isdir(real):
            self.skipTest("真实仓库不存在")
        before = {}
        p = os.path.join(real, "config", "capital_allocation.yaml")
        with open(p, "rb") as fh:
            before[p] = (os.stat(p).st_size, os.stat(p).st_mtime_ns, fh.read())
        rc, out = self._run("--root", real, "--pool", r"D:\QMT_POOL")
        self.assertEqual(rc, 0, "方案 A 第一批落地后真实仓库应四处一致")
        self.assertIn("PASS 四处一致", out)
        with open(p, "rb") as fh:
            after = {p: (os.stat(p).st_size, os.stat(p).st_mtime_ns, fh.read())}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
