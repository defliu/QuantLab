# coding=utf-8
"""A4 统一构建入口回归（不写 build/，不动 20261130 产物）。
直接运行：D:/Python311/python.exe _test_a4_build_entry.py
"""
from __future__ import print_function

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_entry():
    path = os.path.join(HERE, "build_p16.py")
    spec = importlib.util.spec_from_file_location("build_p16_entry", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bp = _load_entry()


def _expect_systemexit(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except SystemExit:
        return True
    return False


def test_validate_tag():
    assert bp.validate_tag("20261130-095000") == "20261130-095000"
    assert _expect_systemexit(bp.validate_tag, "2026113-095000")
    assert _expect_systemexit(bp.validate_tag, "20261301-000000")
    assert _expect_systemexit(bp.validate_tag, "20261130_095000")
    assert _expect_systemexit(bp.validate_tag, "")


def test_artifact_name():
    assert bp.artifact_name("g2-selfcontained", "67014907", "20261130-095000") == \
        "strategy_p16_g2_selfcontained_20261130-095000.py"
    assert bp.artifact_name("g2-selfcontained", "70180771", "20261130-095000") == \
        "strategy_p16_g2_selfcontained_70180771_20261130-095000.py"
    assert bp.artifact_name("g2-exec", "70180771", "20261130-095000") == \
        "strategy_p16_g2_exec_70180771_20261130-095000.py"
    assert bp.artifact_name("v13-risk", None, "20261130-095000") == \
        "strategy_p16_v13_risk_20261130-095000.py"


def test_cleanup_protects_20261130_and_keeps_newest():
    d = tempfile.mkdtemp(prefix="a4_clean_")
    try:
        names = [
            "strategy_p16_g2_exec_20261101-100000.py",
            "strategy_p16_g2_exec_20261102-100000.py",
            "strategy_p16_g2_exec_20261103-100000.py",
            "strategy_p16_g2_exec_20261128-100000.py",
            "strategy_p16_g2_exec_20261130-095000.py",
            "strategy_p16_g2_exec.py",
        ]
        for n in names:
            with open(os.path.join(d, n), "wb") as f:
                f.write(b"x")
        old = time.time() - 30 * 86400
        for n in names:
            os.utime(os.path.join(d, n), (old, old))

        stale = bp.find_stale_artifacts(d, keep=2, max_age_days=7,
                                        now=time.time(), tracked=set())
        tags = sorted(t for _, _, t, _ in stale)
        assert tags == ["20261101-100000", "20261102-100000", "20261103-100000"], tags

        removed = bp.clean_stale_artifacts(d, keep=2, max_age_days=7,
                                           now=time.time(), tracked=set())
        assert len(removed) == 3
        left = sorted(os.listdir(d))
        assert "strategy_p16_g2_exec_20261130-095000.py" in left
        assert "strategy_p16_g2_exec_20261128-100000.py" in left
        assert "strategy_p16_g2_exec.py" in left
        assert "strategy_p16_g2_exec_20261101-100000.py" not in left
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_cleanup_skips_tracked_and_fresh():
    d = tempfile.mkdtemp(prefix="a4_clean2_")
    try:
        old_names = ["strategy_p16_ens_selfcontained_202601%02d-100000.py" % i
                     for i in range(1, 6)]
        for n in old_names:
            with open(os.path.join(d, n), "wb") as f:
                f.write(b"x")
            os.utime(os.path.join(d, n), (time.time() - 40 * 86400,) * 2)
        fresh = "strategy_p16_ens_selfcontained_20261129-120000.py"
        with open(os.path.join(d, fresh), "wb") as f:
            f.write(b"x")

        tracked = {os.path.join(d, old_names[-1])}
        stale = bp.find_stale_artifacts(d, keep=1, max_age_days=7,
                                        now=time.time(), tracked=tracked)
        stale_tags = {t for _, _, t, _ in stale}
        assert "20260105-100000" not in stale_tags
        assert "20261129-120000" not in stale_tags
        assert len(stale) == 4
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_verify_artifact():
    d = tempfile.mkdtemp(prefix="a4_verify_")
    try:
        good = os.path.join(d, "strategy_p16_g2_exec_20261130-095000.py")
        with open(good, "wb") as f:
            f.write('# coding=gbk\nBUILD_TAG = "20261130-095000"\n'.encode("gbk"))
        size, sha = bp.verify_artifact(good, "20261130-095000")
        assert size > 0 and len(sha) == 64

        bad_tag = os.path.join(d, "strategy_p16_g2_exec_20261130-095000_bad.py")
        with open(bad_tag, "wb") as f:
            f.write('# coding=gbk\nBUILD_TAG = "20260101-000000"\n'.encode("gbk"))
        assert _expect_systemexit(bp.verify_artifact, bad_tag, "20261130-095000")

        bom = os.path.join(d, "strategy_p16_g2_exec_20261130-095001.py")
        with open(bom, "wb") as f:
            f.write(b"\xef\xbb\xbf" + '# coding=gbk\nBUILD_TAG = "20261130-095001"\n'.encode("gbk"))
        assert _expect_systemexit(bp.verify_artifact, bom, "20261130-095001")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_overwrite_rejected_before_build():
    d = tempfile.mkdtemp(prefix="a4_overwrite_")
    old_here, old_build = bp.HERE, bp.BUILD_DIR
    try:
        bp.HERE = d
        bp.BUILD_DIR = d
        name = bp.artifact_name("g2-exec", "70180771", "20261130-095000")
        with open(os.path.join(d, name), "wb") as f:
            f.write(b"existing")
        args = SimpleNamespace(
            target="g2-exec", build_tag="20261130-095000", account="70180771",
            pool=None, port=None, capital=None, route="g2sbx", window=None,
            live=False, refresh_snapshot=None, dry_run=False, clean=False,
            keep=3, max_age_days=14.0,
        )
        assert _expect_systemexit(bp.run_build, args)
    finally:
        bp.HERE, bp.BUILD_DIR = old_here, old_build
        shutil.rmtree(d, ignore_errors=True)


def test_cli_dry_run_does_not_touch_build_dir():
    build = os.path.join(HERE, "build")
    before = sorted((n, os.path.getsize(os.path.join(build, n)),
                     os.path.getmtime(os.path.join(build, n)))
                    for n in os.listdir(build) if os.path.isfile(os.path.join(build, n)))
    cmd = [sys.executable, os.path.join(HERE, "build_p16.py"),
           "--target", "g2-exec", "--account", "70180771", "--route", "g2sbx",
           "--build-tag", "20261129-235959", "--dry-run"]
    p = subprocess.run(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.stdout.decode("utf-8", "replace")
    assert p.returncode == 0, out[-2000:]
    after = sorted((n, os.path.getsize(os.path.join(build, n)),
                    os.path.getmtime(os.path.join(build, n)))
                   for n in os.listdir(build) if os.path.isfile(os.path.join(build, n)))
    assert before == after
    assert not any("20261129-235959" in n for n in os.listdir(build))


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print("OK   %s" % fn.__name__)
        except Exception as e:
            failed += 1
            print("FAIL %s: %r" % (fn.__name__, e))
    print("=" * 60)
    if failed:
        print("FAILED %d/%d" % (failed, len(tests)))
        return 1
    print("ALL PASS (%d)" % len(tests))
    return 0


if __name__ == "__main__":
    sys.exit(main())
