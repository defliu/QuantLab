# coding=utf-8
"""A3 只写部署回归（全部在临时目录，不触碰任何 QMT 客户端）。
直接运行：D:/Python311/python.exe _test_a3_deploy_write_only.py
"""
from __future__ import print_function

import hashlib
import importlib.util
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def _load():
    path = os.path.join(HERE, "qmt_deploy_write_only.py")
    spec = importlib.util.spec_from_file_location("a3_deploy", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dp = _load()


def _write_product(path, tag, body="print('hi')\n"):
    data = ('# coding=gbk\nBUILD_TAG = "%s"\n%s' % (tag, body)).encode("gbk")
    with open(path, "wb") as f:
        f.write(data)
    return hashlib.sha256(data).hexdigest()


def _code(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return 0
    except dp.DeployError as e:
        return e.code


def test_validate_product_ok(tmp=None):
    d = tempfile.mkdtemp(prefix="a3_v_")
    try:
        p = os.path.join(d, "a.py")
        sha = _write_product(p, "20261130-095000")
        tag, actual = dp.validate_product(p, "20261130-095000", sha)
        assert tag == "20261130-095000" and actual == sha
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_validate_product_rejects():
    d = tempfile.mkdtemp(prefix="a3_v2_")
    try:
        p = os.path.join(d, "a.py")
        sha = _write_product(p, "20261130-095000")
        assert _code(dp.validate_product, p, "20261130-095000", "0" * 64) == 2
        assert _code(dp.validate_product, p, "20261130-095001", sha) == 4

        bom = os.path.join(d, "bom.py")
        with open(bom, "wb") as f:
            f.write(b"\xef\xbb\xbf" + open(p, "rb").read())
        assert _code(dp.validate_product, bom, "20261130-095000",
                     dp.sha256_file(bom)) == 3

        nocode = os.path.join(d, "nocode.py")
        with open(nocode, "wb") as f:
            f.write('BUILD_TAG = "20261130-095000"\n'.encode("gbk"))
        assert _code(dp.validate_product, nocode, "20261130-095000",
                     dp.sha256_file(nocode)) == 3
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_forbidden_dir_hard_reject():
    assert _code(dp.resolve_target, dp.FORBIDDEN_DIR + os.sep + "python", "x.py") == 5
    assert _code(dp.resolve_target, dp.FORBIDDEN_DIR, "x.py") == 5
    assert _code(dp.resolve_target, dp.FORBIDDEN_DIR + os.sep + "python" + os.sep + "..",
                 "x.py") == 5


def test_name_is_filename_only():
    assert _code(dp.resolve_target, tempfile.gettempdir(), os.path.join("a", "b.py")) == 2
    assert _code(dp.resolve_target, tempfile.gettempdir(), "..") == 2


def test_deploy_dry_run_writes_nothing():
    d = tempfile.mkdtemp(prefix="a3_dry_")
    try:
        src = os.path.join(d, "src.py")
        sha = _write_product(src, "20261130-095000")
        target_dir = os.path.join(d, "client", "python")
        rc = dp.main(["--source", src, "--target-dir", target_dir,
                      "--build-tag", "20261130-095000", "--sha256", sha,
                      "--backup-dir", os.path.join(d, "bak"), "--dry-run"])
        assert rc == 0
        assert not os.path.exists(target_dir)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_backup_dir_must_be_outside_client_dir():
    d = tempfile.mkdtemp(prefix="a3_bak_")
    try:
        src = os.path.join(d, "src.py")
        sha = _write_product(src, "20261130-095000")
        target_dir = os.path.join(d, "client", "python")
        rc = dp.main(["--source", src, "--target-dir", target_dir,
                      "--build-tag", "20261130-095000", "--sha256", sha,
                      "--backup-dir", os.path.join(target_dir, "_bak")])
        assert rc == 2
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_deploy_backup_and_rollback():
    d = tempfile.mkdtemp(prefix="a3_full_")
    try:
        src1 = os.path.join(d, "v1.py")
        src2 = os.path.join(d, "v2.py")
        sha1 = _write_product(src1, "20261129-100000", "print('v1')\n")
        sha2 = _write_product(src2, "20261129-110000", "print('v2')\n")
        target_dir = os.path.join(d, "client", "python")
        bak = os.path.join(d, "bak")
        name = "strategy_p16_g2_selfcontained_70180771.py"
        target = os.path.join(target_dir, name)

        assert dp.main(["--source", src1, "--target-dir", target_dir, "--name", name,
                        "--build-tag", "20261129-100000", "--sha256", sha1,
                        "--backup-dir", bak]) == 0
        assert dp.sha256_file(target) == sha1
        assert os.listdir(bak) == [] if os.path.isdir(bak) else True

        assert dp.main(["--source", src2, "--target-dir", target_dir, "--name", name,
                        "--build-tag", "20261129-110000", "--sha256", sha2,
                        "--backup-dir", bak]) == 0
        assert dp.sha256_file(target) == sha2
        baks = sorted(os.listdir(bak))
        assert len(baks) == 1, baks
        backup_path = os.path.join(bak, baks[0])
        assert dp.sha256_file(backup_path) == sha1

        assert dp.main(["--rollback", backup_path, "--target-dir", target_dir,
                        "--name", name, "--sha256", sha1, "--backup-dir", bak]) == 0
        assert dp.sha256_file(target) == sha1
        assert len(os.listdir(bak)) == 2
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_no_process_operation_in_source():
    raw = open(os.path.join(HERE, "qmt_deploy_write_only.py"), "rb").read()
    text = raw.decode("utf-8")
    for token in ("import subprocess", "os.system(", "Popen(", "taskkill", "CloseMainWindow"):
        assert token not in text, token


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
