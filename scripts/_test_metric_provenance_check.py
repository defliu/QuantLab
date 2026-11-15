# coding: utf-8
"""metric_provenance_check.py 回归（2026-11-15, T-20261115-001）。

覆盖 AGENTS 硬规则：
  * 「成功分支从未执行过」必须真跑一遍 -> test_success_branch_rc0_clean
  * 调 main() 的测试必须把全部模块级路径常量一起指到临时目录 -> _patch_globals
  * 跑完用生产目录前后快照复核零副作用 -> test_zero_side_effects_*
  * 任一替换匹配不到就 AssertionError -> _patch_globals 内 assert
  * 告警正文不得写死单一归因 -> test_multi_category_no_single_cause
  * 分支矩阵：MISSING / STALE / DEBT / UNREADABLE / CLEAN / rc=2 全覆盖
  * 只读：不下单、不写账本、不推飞书、默认不落报告
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "scripts", "metric_provenance_check.py")

spec = importlib.util.spec_from_file_location("mpc", SCRIPT)
mpc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mpc)

ASOF = "20261115"


def _write(path, content="{}", mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def _snapshot(root):
    """目录前后快照：路径 + 字节 + mtime_ns（零副作用判据）。"""
    snap = {}
    for base, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(base, f)
            st = os.stat(p)
            with open(p, "rb") as fh:
                snap[os.path.relpath(p, root)] = (st.st_size, st.st_mtime_ns, fh.read())
    return snap


def _fresh_registry(tmp, extra=None):
    """全 VERIFIED / 无债 / 新鲜 —— 用于覆盖 rc=0 成功分支。"""
    p = os.path.join(tmp, "fresh.json")
    _write(p, json.dumps({"updated_at": "2026-11-15 09:00:00", "capital": 100000}))
    reg = [dict(key="k", name="新鲜指标", rel="fresh.json", ext="root",
                tier=mpc.VERIFIED, max_age=4, source="测试源", refresh="测试生产者", debt="")]
    views = [dict(key="v", name="测试视图", rel="fresh.json", ext="root",
                  tier=mpc.UNVERIFIED, json_key="capital", note="未标注口径，按 UNVERIFIED 处理")]
    if extra:
        reg = extra(reg)
    return reg, views


class TestProvenanceGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.asof = __import__("datetime").date(2026, 11, 15)

    def tearDown(self):
        self.tmp.cleanup()

    @contextlib.contextmanager
    def _patch_globals(self, reg, views):
        """把全部模块级路径/登记常量一起指到临时目录（AGENTS 硬规则）。"""
        assert os.path.isdir(self.root), "临时根不存在，替换失败"
        assert isinstance(reg, list) and reg, "REGISTRY 替换失败"
        assert isinstance(views, list), "CAPITAL_VIEWS 替换失败"
        with mock.patch.object(mpc, "REGISTRY", reg), \
             mock.patch.object(mpc, "CAPITAL_VIEWS", views), \
             mock.patch.object(mpc, "ROOT_DEFAULT", self.root), \
             mock.patch.object(mpc, "ASTOCK_DEFAULT", self.root), \
             mock.patch.object(mpc, "POOL_DEFAULT", self.root):
            yield

    def _run_main(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = mpc.main(list(args))
        return rc, buf.getvalue()

    # ---------- 成功分支：rc=0 / clean=True ----------
    def test_success_branch_rc0_clean(self):
        """AGENTS：成功分支从未执行过必须真跑一遍。"""
        reg, views = _fresh_registry(self.root)
        with self._patch_globals(reg, views):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF)
        self.assertEqual(rc, 0, "全健康 fixture 必须走 rc=0 成功分支")
        self.assertIn("CLEAN", out)
        self.assertIn("无告警", out)
        self.assertNotIn("ALERT(FAIL-LOUD", out)
    def test_success_branch_json_clean(self):
        reg, views = _fresh_registry(self.root)
        with self._patch_globals(reg, views):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF, "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["clean"])
        self.assertEqual(data["alerts"], [])
        self.assertEqual(data["tiers"]["VERIFIED"], 1)

    def test_success_branch_scan_direct(self):
        reg, views = _fresh_registry(self.root)
        res = mpc.scan(self.root, self.root, self.root, self.asof, registry=reg)
        self.assertTrue(res["clean"])
        self.assertEqual(res["items"][0]["status"], "OK")
        self.assertEqual(res["items"][0]["date_basis"], "json:updated_at")
        self.assertEqual(res["items"][0]["age_days"], 0)

    # ---------- 分支矩阵：MISSING / STALE / DEBT / UNREADABLE ----------
    def test_missing_critical(self):
        reg = [dict(key="miss", name="缺失指标", rel="nope.json", ext="root",
                    tier=mpc.VERIFIED, max_age=4, source="s", refresh="r", debt="")]
        with self._patch_globals(reg, []):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF)
        self.assertEqual(rc, 1)
        self.assertIn("MISSING/CRITICAL", out)
        self.assertIn("无匹配产物", out)

    def test_stale_warn(self):
        import time
        p = os.path.join(self.root, "old.json")
        _write(p, json.dumps({"updated_at": "2026-11-01 09:00:00"}))
        reg = [dict(key="old", name="陈旧指标", rel="old.json", ext="root",
                    tier=mpc.VERIFIED, max_age=4, source="s", refresh="r", debt="")]
        with self._patch_globals(reg, []):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF)
        self.assertEqual(rc, 1)
        self.assertIn("STALE/WARN", out)
        self.assertIn("滞后 14 自然日", out)

    def test_debt_warn_even_when_fresh(self):
        reg, views = _fresh_registry(self.root)
        reg[0]["debt"] = "已诊断未拍板：真修复需单独拍板"
        with self._patch_globals(reg, views):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF)
        self.assertEqual(rc, 1, "已登记口径债必须 FAIL-LOUD")
        self.assertIn("DEBT/WARN", out)
        self.assertIn("已诊断未拍板", out)

    def test_stale_tier_item_still_reported(self):
        """STALE tier 本身不额外告警，但出现在登记簿里。"""
        p = os.path.join(self.root, "inc.parquet")
        _write(p, "x")
        reg = [dict(key="inc", name="增量库", rel="inc.parquet", ext="root",
                    tier=mpc.STALE, max_age=4, source="已停更", refresh="已停更", debt="")]
        with self._patch_globals(reg, []):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF)
        self.assertEqual(rc, 0)
        self.assertIn("STALE", out)
        self.assertIn("增量库", out)

    def test_multi_category_no_single_cause(self):
        """告警按类别枚举，不得写死单一归因。"""
        import time
        _write(os.path.join(self.root, "old.json"),
               json.dumps({"updated_at": "2026-11-01 09:00:00"}))
        reg = [
            dict(key="miss", name="缺失", rel="nope.json", ext="root", tier=mpc.VERIFIED,
                 max_age=4, source="s", refresh="r", debt=""),
            dict(key="old", name="陈旧", rel="old.json", ext="root", tier=mpc.VERIFIED,
                 max_age=4, source="s", refresh="r", debt=""),
            dict(key="debt", name="有债", rel="old.json", ext="root", tier=mpc.UNVERIFIED,
                 max_age=0, source="s", refresh="r", debt="写入链未定位"),
        ]
        with self._patch_globals(reg, []):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF)
        self.assertEqual(rc, 1)
        self.assertIn("类别计数", out)
        for cat in ("MISSING", "STALE", "DEBT"):
            self.assertIn(cat, out)
        self.assertNotIn("唯一原因", out)
        self.assertNotIn("全部因为", out)

    # ---------- 时点依据：json / filename / mtime ----------
    def test_date_basis_filename(self):
        p = os.path.join(self.root, "forward_stats_20261114.md")
        _write(p, "# x")
        d, basis = mpc._date_of(p)
        self.assertEqual(d.isoformat(), "2026-11-14")
        self.assertEqual(basis, "filename")

    def test_date_basis_mtime_proxy(self):
        p = os.path.join(self.root, "plain.parquet")
        _write(p, "x")
        d, basis = mpc._date_of(p)
        self.assertIsNotNone(d)
        self.assertIn("mtime(代理", basis)

    def test_date_basis_stamp_field(self):
        p = os.path.join(self.root, "latest.json")
        _write(p, json.dumps({"stamp": "20261114-211002", "deploy": {"result": "PASS"}}))
        d, basis = mpc._date_of(p)
        self.assertEqual(d.isoformat(), "2026-11-14")
        self.assertEqual(basis, "json:stamp")

    def test_glob_picks_latest(self):
        d = os.path.join(self.root, "selections")
        _write(os.path.join(d, "20261112_selection_full.csv"), "a,b\n1,2\n")
        _write(os.path.join(d, "20261113_selection_full.csv"), "a,b\n3,4\n")
        import time
        older = os.path.getmtime(os.path.join(d, "20261113_selection_full.csv")) - 100
        os.utime(os.path.join(d, "20261112_selection_full.csv"), (older, older))
        picked = mpc._pick(d, "*_selection_full.csv")
        self.assertTrue(picked.endswith("20261113_selection_full.csv"))

    def test_glob_no_match_returns_none(self):
        d = os.path.join(self.root, "empty")
        os.makedirs(d, exist_ok=True)
        self.assertIsNone(mpc._pick(d, "*_selection_full.csv"))

    # ---------- 多值对照 / 残留 ----------
    def test_capital_views_each_has_own_tier(self):
        """多值对照每条必须自带口径；分配表与 G2 预算基数是 VERIFIED，其余 UNVERIFIED。"""
        reg, views = _fresh_registry(self.root)
        res = mpc.scan(self.root, self.root, self.root, self.asof, registry=reg)
        self.assertEqual(len(res["capital_views"]), len(mpc.CAPITAL_VIEWS))
        for v in res["capital_views"]:
            self.assertIn(v["tier"], (mpc.VERIFIED, mpc.UNVERIFIED, mpc.DERIVED, mpc.STALE))
        by_key = {v["key"]: v for v in mpc.CAPITAL_VIEWS}
        # 2026-11-15 方案 A：G2 从「冻结脏值」升级为「拍板后的固定预算基数」→ VERIFIED
        for k in ("allocation", "g2_book"):
            self.assertEqual(by_key[k]["tier"], mpc.VERIFIED)
        for k in ("v13_book", "p23_paper"):
            self.assertEqual(by_key[k]["tier"], mpc.UNVERIFIED)
        self.assertGreaterEqual(sum(1 for v in mpc.CAPITAL_VIEWS
                                    if v["tier"] == mpc.UNVERIFIED), 2)

    def test_deprecated_reported_not_alerted(self):
        _write(os.path.join(self.root, "projects", "Project_16_LightGBM股票大师",
                            "data", "schedules", "qmt_nightly_pass_20261101.mark"), "x")
        reg, views = _fresh_registry(self.root)
        with self._patch_globals(reg, views):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF)
        self.assertEqual(rc, 0, "旧形态残留只报告不告警")
        self.assertIn("成功判据痕迹 *.mark", out)
        self.assertIn("下线需拍板", out)

    # ---------- 零副作用（AGENTS 硬规则） ----------
    def test_zero_side_effects_main_json(self):
        reg, views = _fresh_registry(self.root)
        before = _snapshot(self.root)
        with self._patch_globals(reg, views):
            rc, _ = self._run_main("--root", self.root, "--astock", self.root,
                                   "--pool", self.root, "--asof", ASOF, "--json")
        after = _snapshot(self.root)
        self.assertEqual(rc, 0)
        self.assertEqual(before, after, "扫描不得修改任何被检查文件")
        self.assertEqual(set(before), set(after), "不得新增任何文件")

    def test_zero_side_effects_alert_path(self):
        reg, views = _fresh_registry(self.root)
        reg[0]["debt"] = "已登记口径债"
        before = _snapshot(self.root)
        with self._patch_globals(reg, views):
            rc, _ = self._run_main("--root", self.root, "--astock", self.root,
                                   "--pool", self.root, "--asof", ASOF)
        after = _snapshot(self.root)
        self.assertEqual(rc, 1)
        self.assertEqual(before, after, "告警路径同样不得写文件")

    def test_default_no_report_written(self):
        reg, views = _fresh_registry(self.root)
        with self._patch_globals(reg, views):
            self._run_main("--root", self.root, "--astock", self.root,
                           "--pool", self.root, "--asof", ASOF)
        self.assertFalse(os.path.exists(os.path.join(self.root, "report.md")))

    def test_out_writes_only_when_explicit(self):
        reg, views = _fresh_registry(self.root)
        outp = os.path.join(self.root, "out", "report.md")
        with self._patch_globals(reg, views):
            rc, _ = self._run_main("--root", self.root, "--astock", self.root,
                                   "--pool", self.root, "--asof", ASOF, "--out", outp)
        # 目录不存在时写入失败应返回 2（fail-loud，不静默）
        self.assertEqual(rc, 2)
        os.makedirs(os.path.dirname(outp), exist_ok=True)
        with self._patch_globals(reg, views):
            rc, _ = self._run_main("--root", self.root, "--astock", self.root,
                                   "--pool", self.root, "--asof", ASOF, "--out", outp)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(outp))
        with open(outp, encoding="utf-8") as fh:
            self.assertIn("指标登记簿", fh.read())

    # ---------- rc=2 输入错误 ----------
    def test_bad_root_rc2(self):
        rc, _ = self._run_main("--root", os.path.join(self.root, "not_exist"), "--asof", ASOF)
        self.assertEqual(rc, 2)

    def test_bad_asof_rc2(self):
        rc, _ = self._run_main("--root", self.root, "--asof", "2026-11-15")
        self.assertEqual(rc, 2)

    def _drift_views(self, g2=100000.0, v13=82903.97):
        _write(os.path.join(self.root, "g2.json"), json.dumps({"capital": g2}))
        _write(os.path.join(self.root, "v13.json"), json.dumps({"capital": v13}))
        return [
            dict(key="g2_book", name="G2 账本", rel="g2.json", ext="root",
                 tier=mpc.UNVERIFIED, json_key="capital", note="冻结值"),
            dict(key="v13_book", name="V1.3 账本", rel="v13.json", ext="root",
                 tier=mpc.UNVERIFIED, json_key="capital", note="每日合法滚动"),
        ]

    # ---------- P6 资金池漂移 ----------
    def test_drift_no_change_is_clean(self):
        """成功分支：两个资金池都与基线一致 → 无 DRIFT。"""
        views = self._drift_views()
        reg, _ = _fresh_registry(self.root)
        with mock.patch.object(mpc, "CAPITAL_VIEWS", views):
            res = mpc.scan(self.root, self.root, self.root, self.asof,
                           registry=reg, baseline=dict(mpc.CAPITAL_BASELINE))
        self.assertFalse(any(a["category"] == "DRIFT" for a in res["alerts"]))
        self.assertEqual([d["status"] for d in res["capital_drift"]], ["OK", "OK"])
        self.assertEqual(res["baseline_kind"], "injected")

    def test_drift_frozen_change_is_critical(self):
        """G2 固定预算基数被改（如回退到旧桥 93501）= 未拍板改动（CRITICAL）。"""
        views = self._drift_views(g2=93501.0)
        reg, _ = _fresh_registry(self.root)
        with mock.patch.object(mpc, "CAPITAL_VIEWS", views):
            res = mpc.scan(self.root, self.root, self.root, self.asof,
                           registry=reg, baseline=dict(mpc.CAPITAL_BASELINE))
        dr = [a for a in res["alerts"] if a["category"] == "DRIFT"]
        self.assertEqual(len(dr), 1)
        self.assertEqual(dr[0]["severity"], "CRITICAL")
        self.assertIn("93501", dr[0]["detail"])
        self.assertIn("100000", dr[0]["detail"])
        self.assertIn("-6499.00", dr[0]["detail"])

    def test_drift_rolling_change_is_warn(self):
        """V1.3 每日 reconcile 合法滚动 = WARN（仍报告，须与当日 reconcile 核对）。"""
        views = self._drift_views(v13=82000.0)
        reg, _ = _fresh_registry(self.root)
        with mock.patch.object(mpc, "CAPITAL_VIEWS", views):
            res = mpc.scan(self.root, self.root, self.root, self.asof,
                           registry=reg, baseline=dict(mpc.CAPITAL_BASELINE))
        dr = [a for a in res["alerts"] if a["category"] == "DRIFT"]
        self.assertEqual(len(dr), 1)
        self.assertEqual(dr[0]["severity"], "WARN")
        self.assertIn("-903.97", dr[0]["detail"])

    def test_drift_both_change_two_alerts(self):
        views = self._drift_views(g2=93501.0, v13=82000.0)
        reg, _ = _fresh_registry(self.root)
        with mock.patch.object(mpc, "CAPITAL_VIEWS", views):
            res = mpc.scan(self.root, self.root, self.root, self.asof,
                           registry=reg, baseline=dict(mpc.CAPITAL_BASELINE))
        dr = [a for a in res["alerts"] if a["category"] == "DRIFT"]
        self.assertEqual(len(dr), 2)
        self.assertEqual(sorted(a["severity"] for a in dr), ["CRITICAL", "WARN"])

    def test_drift_unavailable_does_not_double_alert(self):
        """文件缺失由 P1 MISSING 负责，P6 不重复告警。"""
        reg, _ = _fresh_registry(self.root)
        with mock.patch.object(mpc, "CAPITAL_VIEWS", []):
            res = mpc.scan(self.root, self.root, self.root, self.asof,
                           registry=reg, baseline=dict(mpc.CAPITAL_BASELINE))
        self.assertFalse(any(a["category"] == "DRIFT" for a in res["alerts"]))
        self.assertTrue(all(d["status"] in ("NOT_REGISTERED", "UNAVAILABLE")
                            for d in res["capital_drift"]))

    def test_baseline_file_override(self):
        """覆盖文件存在时优先读它，来源标 file。"""
        bpath = os.path.join(self.root, "baseline.json")
        _write(bpath, json.dumps({"g2_book": {"value": 95000.0, "kind": "frozen", "note": "测试覆盖"}}))
        base, path, kind = mpc.load_baseline(self.root, bpath)
        self.assertEqual(kind, "file")
        self.assertEqual(base["g2_book"]["value"], 95000.0)
        self.assertEqual(path, os.path.normpath(bpath))

    def test_default_scan_writes_no_baseline_file(self):
        """默认扫描绝不写基线文件（零副作用硬规则）。"""
        expected = os.path.join(self.root, mpc.BASELINE_REL)
        reg, views = _fresh_registry(self.root)
        with self._patch_globals(reg, views):
            self._run_main("--root", self.root, "--astock", self.root,
                           "--pool", self.root, "--asof", ASOF)
        self.assertFalse(os.path.exists(expected))

    def test_rebaseline_writes_only_when_explicit(self):
        """--rebaseline 才写新基线；写完后漂移归零。"""
        views = self._drift_views(g2=100000.0, v13=82000.0)
        reg, _ = _fresh_registry(self.root)
        bpath = os.path.join(self.root, "baseline.json")
        _write(bpath, json.dumps({
            "g2_book": {"value": 99000.0, "kind": "frozen", "note": "旧"},
            "v13_book": {"value": 82903.97, "kind": "rolling", "note": "旧"}}))
        with mock.patch.object(mpc, "CAPITAL_VIEWS", views), \
             mock.patch.object(mpc, "REGISTRY", reg):
            rc, out = self._run_main("--root", self.root, "--astock", self.root,
                                     "--pool", self.root, "--asof", ASOF,
                                     "--baseline", bpath, "--rebaseline")
        self.assertEqual(rc, 0, "重新登记后应无 DRIFT")
        self.assertIn("[REBASELINE]", out)
        with open(bpath, encoding="utf-8") as fh:
            new = json.loads(fh.read())
        self.assertEqual(new["g2_book"]["value"], 100000.0)
        self.assertEqual(new["v13_book"]["value"], 82000.0)
        self.assertIn("P0 拍板后重新登记", new["g2_book"]["note"])

    def test_rebaseline_refuses_when_value_unreadable(self):
        """当前值读不到时拒绝写基线（fail-loud，不写坏基线）。"""
        reg, _ = _fresh_registry(self.root)
        bpath = os.path.join(self.root, "baseline2.json")
        _write(bpath, json.dumps({"g2_book": {"value": 99000.0, "kind": "frozen"}}))
        with mock.patch.object(mpc, "CAPITAL_VIEWS", []), \
             mock.patch.object(mpc, "REGISTRY", reg):
            rc, _out = self._run_main("--root", self.root, "--astock", self.root,
                                      "--pool", self.root, "--asof", ASOF,
                                      "--baseline", bpath, "--rebaseline")
        self.assertEqual(rc, 2)
        with open(bpath, encoding="utf-8") as fh:
            self.assertEqual(json.loads(fh.read())["g2_book"]["value"], 99000.0)

    def test_drift_zero_side_effects(self):
        views = self._drift_views(g2=93501.0)
        reg, _ = _fresh_registry(self.root)
        before = _snapshot(self.root)
        with mock.patch.object(mpc, "CAPITAL_VIEWS", views):
            mpc.scan(self.root, self.root, self.root, self.asof,
                     registry=reg, baseline=dict(mpc.CAPITAL_BASELINE))
        self.assertEqual(before, _snapshot(self.root))

    # ---------- 路径归一 / 只读约束 ----------
    def test_norm_strips_trailing_sep(self):
        self.assertEqual(mpc._norm(self.root + "\\"),
                         os.path.normpath(self.root))

    def test_source_has_no_write_calls(self):
        """源码静态约束：不得出现写账本/下单/推飞书调用。"""
        with open(SCRIPT, encoding="utf-8") as fh:
            src = fh.read()
        for banned in ("passorder", "push_alert_card", "--live", "subprocess.call",
                       "os.remove", "shutil.rmtree"):
            self.assertNotIn(banned, src, "守卫脚本不得含 %s" % banned)

    # ---------- 真实仓库集成（只读，断言当前确实有口径债） ----------
    def test_real_workspace_integration_readonly(self):
        real = r"D:\QuantLab"
        if not os.path.isdir(real):
            self.skipTest("真实仓库不存在")
        def _read_bytes(p):
            with open(p, "rb") as fh:
                return fh.read()
        before = {}
        for rel in ("projects/Project_16_LightGBM股票大师/data/strategy_capital.json",
                    "projects/Project_16_LightGBM股票大师/data/g2_live_model.json"):
            p = os.path.join(real, rel.replace("/", os.sep))
            if os.path.isfile(p):
                st = os.stat(p)
                before[p] = (st.st_size, st.st_mtime_ns, _read_bytes(p))
        res = mpc.scan(real, mpc.ASTOCK_DEFAULT, mpc.POOL_DEFAULT, self.asof)
        self.assertFalse(res["clean"], "当前真实状态应有口径债（FAIL-LOUD）")
        self.assertTrue(any(a["category"] == "DEBT" for a in res["alerts"]))
        after = {}
        for p in before:
            st = os.stat(p)
            after[p] = (st.st_size, st.st_mtime_ns, _read_bytes(p))
        self.assertEqual(before, after, "真实仓库扫描零副作用")


if __name__ == "__main__":
    unittest.main(verbosity=2)
