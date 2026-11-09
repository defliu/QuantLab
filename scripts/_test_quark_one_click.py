# coding: utf-8
"""夸克一键下载目录改造的离线分支矩阵回归（不触碰真实网盘/E 盘/飞书）。"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)
import quark_share_update as q
import quark_dispatch_download as d

SIZES = {fn: 1000 + i for i, fn in enumerate(q.ALL_FILES)}
VER = "2026.11.6"


def share_file(fn):
    return {"filename": fn, "fid": "SF_" + fn, "size": SIZES[fn]}


def drive_file(fn):
    return {"filename": fn, "fid": "DF_" + fn, "size": SIZES[fn]}


class ShareFixture:
    def __init__(self):
        self.subs = [t[0] for t in q.TARGETS]
        self.root_fid = "ROOT"
        self.sub_fids = {s: "SUB_%d" % i for i, s in enumerate(self.subs)}
        self.ver_fids = {s: "VER_%d" % i for i, s in enumerate(self.subs)}

    def cli(self, args):
        if "--pdir-fid" not in args:
            return {"first_fid": self.root_fid}
        fid = args[args.index("--pdir-fid") + 1]
        if fid == self.root_fid:
            return {"files": [{"filename": s, "fid": self.sub_fids[s]} for s in self.subs]}
        for s, sf in self.sub_fids.items():
            if fid == sf:
                return {"files": [{"filename": "%s更新至%s" % (s, VER), "fid": self.ver_fids[s]}]}
        for s, vf in self.ver_fids.items():
            if fid == vf:
                return {"files": [share_file(fn) for fn in dict(q.TARGETS)[s]]}
        return {"files": []}


class OneClickTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qone_test_")
        self.state_file = os.path.join(self.tmp, "state.json")
        self.push_script = os.path.join(self.tmp, "push.py")
        open(self.push_script, "w").close()
        self.fx = ShareFixture()
        self.calls = []
        self.pushed = []
        self.dir_items = {}
        self.saveas_fail = False
        self.growing = False
        self.local_ok = True

        def cli_ok(args, timeout=300):
            self.calls.append(args)
            cmd = args[0]
            if cmd == "share-detail":
                return self.fx.cli(args)
            if cmd == "browse":
                if args[args.index("--parent-fid") + 1] == "0":
                    return {"file_list": [{"filename": q.DRIVE_ROOT, "fid": "DRIVE"}]}
                return {"file_list": []}
            if cmd == "create-folder":
                return {"fid": "NEWDIR"}
            if cmd == "saveas":
                if self.saveas_fail:
                    raise q.CliError("mock saveas fail")
                return {}
            if cmd == "get-share-update-files":
                return {"total": 0}
            return {}

        def all_items(fid):
            if self.growing:
                fns = []
                for a in self.calls:
                    if a[0] == "saveas":
                        fns += a[a.index("--fid-list") + 1].split(",")
                return [{"filename": f[3:], "fid": f, "size": SIZES[f[3:]]}
                        for f in fns if f[3:] in SIZES]
            return list(self.dir_items.get(fid, []))

        def fake_subprocess_run(cmd, **kw):
            self.pushed.append(cmd)
            return mock.Mock(returncode=0, stdout="ok", stderr="")

        self.patches = [
            mock.patch.object(q, "STATE_DIR", self.tmp),
            mock.patch.object(q, "STATE_FILE", self.state_file),
            mock.patch.object(q, "PUSH_SCRIPT", self.push_script),
            mock.patch.object(q, "cli_ok", side_effect=cli_ok),
            mock.patch.object(q, "all_items", side_effect=all_items),
            mock.patch.object(q, "local_status", side_effect=lambda v, s: (self.local_ok, 14 if self.local_ok else 7)),
            mock.patch.object(q.subprocess, "run", side_effect=fake_subprocess_run),
            mock.patch.object(q.time, "sleep", return_value=None),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def args(self, **kw):
        base = dict(dry_run=False, no_push=False, force_push=False, share1=False)
        base.update(kw)
        return argparse.Namespace(**base)

    def saveas_calls(self):
        return [a for a in self.calls if a[0] == "saveas"]

    def push_title_body(self):
        cmd = self.pushed[0]
        return cmd[cmd.index("--title") + 1], cmd[cmd.index("--body") + 1]

    def state(self):
        with open(self.state_file, encoding="utf-8") as f:
            return json.load(f)

    def test_A_new_version_transfers_all_14_and_pushes(self):
        """成功分支：新版本 + 空目录 -> 精确转存 14 个 + 推「请下载」卡。"""
        self.growing = True
        rc = q.run(self.args())
        self.assertEqual(rc, 0, "新版本转存应成功")
        calls = self.saveas_calls()
        self.assertEqual(len(calls), 2, "14 个文件分 2 批（7+7）")
        self.assertTrue(all("--fid-list" in a and "--save-all" not in a for a in calls))
        fids = ",".join(a[a.index("--fid-list") + 1] for a in calls).split(",")
        self.assertEqual(len(fids), 14)
        self.assertEqual(len(set(fids)), 14)
        self.assertEqual(len(self.pushed), 1, "新版本必须推卡")
        title, body = self.push_title_body()
        self.assertIn("请下载", title)
        self.assertIn("一键下载_更新至%s" % VER, body)
        self.assertIn("--apply", body)
        st = self.state()
        self.assertEqual(st["last_version"], VER)
        self.assertEqual(len(st["file_sizes"]), 14)
        self.assertEqual(st["one_click_dirs"][VER], "NEWDIR")

    def test_B_idempotent_no_saveas_no_push(self):
        """版本未变且 14/14 齐备 -> 不重复转存、不推卡（防 (1) 副本）。"""
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump({"last_version": VER, "one_click_dirs": {VER: "D1"}}, f)
        self.dir_items["D1"] = [drive_file(fn) for fn in q.ALL_FILES]
        self.assertEqual(q.run(self.args()), 0)
        self.assertEqual(len(self.saveas_calls()), 0)
        self.assertEqual(len(self.pushed), 0)

    def test_C_force_push_sends_reminder(self):
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump({"last_version": VER, "one_click_dirs": {VER: "D1"}}, f)
        self.dir_items["D1"] = [drive_file(fn) for fn in q.ALL_FILES]
        self.assertEqual(q.run(self.args(force_push=True)), 0)
        self.assertEqual(len(self.pushed), 1)
        title, _body = self.push_title_body()
        self.assertIn("提醒", title)

    def test_D_dry_run_is_readonly(self):
        self.dir_items["D1"] = [drive_file(fn) for fn in q.ALL_FILES]
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump({"one_click_dirs": {VER: "D1"}}, f)
        with open(self.state_file, encoding="utf-8") as f:
            before = f.read()
        self.assertEqual(q.run(self.args(dry_run=True)), 0)
        self.assertEqual(len(self.saveas_calls()), 0)
        self.assertEqual(len(self.pushed), 0)
        with open(self.state_file, encoding="utf-8") as f:
            self.assertEqual(f.read(), before, "dry-run 不改 state")

    def test_E_saveas_failure_pushes_warn_and_rc1(self):
        self.saveas_fail = True
        self.assertEqual(q.run(self.args()), 1)
        self.assertEqual(len(self.pushed), 1)
        cmd = self.pushed[0]
        self.assertIn("失败", cmd[cmd.index("--title") + 1])
        self.assertEqual(cmd[cmd.index("--level") + 1], "warn")

    def test_K_local_not_ready_triggers_reminder(self):
        """版本未变、网盘齐备、无错误，但本地未分发齐 -> 定时推提醒卡。"""
        self.local_ok = False
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump({"last_version": VER, "one_click_dirs": {VER: "D1"}}, f)
        self.dir_items["D1"] = [drive_file(fn) for fn in q.ALL_FILES]
        self.assertEqual(q.run(self.args()), 0)
        self.assertEqual(len(self.saveas_calls()), 0)
        self.assertEqual(len(self.pushed), 1)
        title, body = self.push_title_body()
        self.assertIn("提醒", title)
        self.assertIn("本地分发 7/14", body)

    def test_F_state_cache_lost_finds_existing_dir(self):
        """state 丢了一键目录 fid 时按版本号找到已有目录，绝不重复建同名目录。"""
        self.dir_items["DRIVE"] = [
            {"filename": "mojibake_2026.11.6", "fid": "OLDDIR", "includeItems": []},
            {"filename": "other", "fid": "X", "includeItems": []},
        ]
        self.dir_items["OLDDIR"] = [drive_file(fn) for fn in q.ALL_FILES]
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump({"last_version": VER, "drive_root_fid": "DRIVE"}, f)
        self.assertEqual(q.run(self.args()), 0)
        self.assertEqual([a for a in self.calls if a[0] == "create-folder"], [])
        self.assertEqual(len(self.saveas_calls()), 0)
        self.assertEqual(self.state()["one_click_dirs"][VER], "OLDDIR")


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qdisp_test_")
        self.src = os.path.join(self.tmp, "download")
        self.ebase = os.path.join(self.tmp, "ebase")
        self.state = os.path.join(self.tmp, "state.json")
        os.makedirs(self.src)
        for fn in q.ALL_FILES:
            with open(os.path.join(self.src, fn), "wb") as f:
                f.write(b"x" * SIZES[fn])
        with open(self.state, "w", encoding="utf-8") as f:
            json.dump({"last_version": VER, "file_sizes": SIZES}, f)
        self.patches = [
            mock.patch.object(d, "STATE_FILE", self.state),
            mock.patch.object(d, "E_BASE", self.ebase),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_disp(self, apply=False):
        argv = ["x", "--src", self.src]
        if apply:
            argv.append("--apply")
        with mock.patch.object(sys, "argv", argv):
            return d.main()

    def test_G_dry_run_writes_nothing(self):
        self.assertEqual(self.run_disp(False), 0)
        self.assertFalse(os.path.exists(self.ebase))

    def test_H_apply_distributes_to_5_subdirs(self):
        self.assertEqual(self.run_disp(True), 0)
        dests = []
        for sub, files in q.TARGETS:
            for fn in files:
                p = os.path.join(self.ebase, sub, "更新至%s" % VER, fn)
                dests.append(p)
                self.assertTrue(os.path.isfile(p), p)
                self.assertEqual(os.path.getsize(p), SIZES[fn])
        self.assertEqual(len(dests), 14)
        self.assertEqual(self.run_disp(True), 0, "幂等复跑仍 0")

    def test_I_size_mismatch_rc1(self):
        with open(os.path.join(self.src, "stock_daily.parquet"), "wb") as f:
            f.write(b"short")
        self.assertEqual(self.run_disp(False), 1)

    def test_J_missing_file_rc1(self):
        os.remove(os.path.join(self.src, "income.parquet"))
        self.assertEqual(self.run_disp(False), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
