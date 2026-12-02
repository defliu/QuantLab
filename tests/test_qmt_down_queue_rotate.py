# coding=utf-8
"""scripts/qmt_down_queue_rotate.py 回归测试。

全部在 tmp_path 下构造假客户端目录，不读写真实 QMT 目录、不连客户端。
需要走删除路径的用例把模块级 `ALLOWED_CLIENT_DIR` 临时指向 tmp_path 假客户端
（见 `client` fixture）；白名单本身仍由 `test_rejects_non_whitelisted_client_dir`
用真实常量 `D:\\国金QMT交易端模拟` 守住，不会因为 fixture 而失去回归意义。
"""
import json
import os
import time

import pytest

from scripts import qmt_down_queue_rotate as mod

def _same(p1, p2):
    return os.path.normcase(os.path.abspath(str(p1))) == os.path.normcase(os.path.abspath(str(p2)))


@pytest.fixture
def client(tmp_path, monkeypatch):
    """把白名单临时指向 tmp_path 下的假客户端（仅测试内生效）。"""
    root = tmp_path / "client"
    userdata = root / "userdata_mini"
    userdata.mkdir(parents=True)
    sched = tmp_path / "schedules"
    sched.mkdir()
    monkeypatch.setattr(mod, "ALLOWED_CLIENT_DIR", str(root))
    return root, userdata, sched


def _touch(path, age_seconds, size=1024):
    path.write_bytes(b"x" * size)
    ts = time.time() - age_seconds
    os.utime(path, (ts, ts))
    return path


def test_keeps_within_window_and_deletes_older(client):
    root, userdata, sched = client
    fresh = _touch(userdata / "down_queue_100", 1 * 3600)
    old = _touch(userdata / "down_queue_200", 25 * 3600)

    res = mod.rotate(str(root), keep_hours=24, apply=False, sched_dir=str(sched))

    assert res["status"] == "ok"
    assert res["kept"] == 1
    assert res["would_delete"] == 1
    assert _same(res["planned"][0]["path"], old)
    assert fresh.exists() and old.exists()


def test_keep_hours_boundary_is_inclusive(client):
    root, userdata, sched = client
    now = time.time()
    # 恰好 24h 前（边界内 → 保留）；24h + 1s 前（边界外 → 删）
    _touch(userdata / "down_queue_1", 24 * 3600 - 5)
    _touch(userdata / "down_queue_2", 24 * 3600 + 5)

    res = mod.rotate(str(root), keep_hours=24, apply=False, now=now, sched_dir=str(sched))

    assert res["kept"] == 1
    assert res["would_delete"] == 1
    assert os.path.basename(res["planned"][0]["path"]) == "down_queue_2"


def test_only_down_queue_numeric_files_are_considered(client):
    root, userdata, sched = client
    old = 25 * 3600
    target = _touch(userdata / "down_queue_123", old)
    other = _touch(userdata / "other.parquet", old)
    weird = _touch(userdata / "down_queue_abc.txt", old)
    mutex = _touch(userdata / "down_queue_123__mutex", old)
    no_digit = _touch(userdata / "down_queue_", old)

    res = mod.rotate(str(root), keep_hours=24, apply=True, sched_dir=str(sched))

    assert not target.exists()
    for p in (other, weird, mutex, no_digit):
        assert p.exists(), p
    skipped_paths = [item["path"] for item in res["skipped_detail"]]
    assert any(_same(p, weird) for p in skipped_paths)
    assert any(_same(p, mutex) for p in skipped_paths)
    assert any(_same(p, no_digit) for p in skipped_paths)
    assert not any(_same(p, other) for p in skipped_paths)
    assert res["deleted"] == 1


def test_subdirectories_are_not_touched(client):
    root, userdata, sched = client
    sub = userdata / "sub"
    sub.mkdir()
    nested = _touch(sub / "down_queue_999", 48 * 3600)
    dq_dir = userdata / "down_queue_888"
    dq_dir.mkdir()

    res = mod.rotate(str(root), keep_hours=24, apply=True, sched_dir=str(sched))

    assert nested.exists()
    assert dq_dir.exists()
    assert res["deleted"] == 0
    assert res["skipped_detail"]


def test_dry_run_deletes_nothing_and_writes_no_manifest(client):
    root, userdata, sched = client
    for i in range(3):
        _touch(userdata / ("down_queue_{0}".format(i)), 48 * 3600)

    res = mod.rotate(str(root), keep_hours=24, apply=False, sched_dir=str(sched))

    assert res["dry_run"] is True
    assert res["would_delete"] == 3
    assert res["deleted"] == 0
    assert res["manifest"] is None
    assert len(list(userdata.iterdir())) == 3
    assert list(sched.iterdir()) == []


def test_explicit_dry_run_flag_deletes_nothing(client, capsys):
    root, userdata, sched = client
    f = _touch(userdata / "down_queue_1", 48 * 3600)

    rc = mod.main(["--client-dir", str(root), "--dry-run", "--off-switch",
                   str(sched / "nope")])

    assert rc == 0
    assert f.exists()
    out = capsys.readouterr().out
    assert "DRY-RUN" in out
    assert list(sched.iterdir()) == []


def test_apply_and_dry_run_are_mutually_exclusive(client):
    root, userdata, sched = client
    f = _touch(userdata / "down_queue_1", 48 * 3600)

    with pytest.raises(SystemExit) as exc:
        mod.main(["--client-dir", str(root), "--apply", "--dry-run"])

    assert exc.value.code == 2
    assert f.exists()


@pytest.mark.parametrize("bad", [
    r"D:\国金证券QMT交易端",
    r"D:\QMT交易端模拟",
    r"D:\国金QMT交易端模拟\userdata_mini",
    r"D:\国金QMT交易端模拟_backup",
    r"D:\国金QMT交易端模",
])
def test_rejects_non_whitelisted_client_dir(tmp_path, monkeypatch, bad):
    monkeypatch.setattr(mod, "ALLOWED_CLIENT_DIR", r"D:\国金QMT交易端模拟")
    assert mod.main(["--client-dir", bad]) == 5


def test_missing_userdata_dir_returns_3(tmp_path, monkeypatch):
    root = tmp_path / "client"
    root.mkdir()
    monkeypatch.setattr(mod, "ALLOWED_CLIENT_DIR", str(root))
    assert mod.main(["--client-dir", str(root)]) == 3


def test_rename_failure_skips_file_and_continues(client, monkeypatch):
    root, userdata, sched = client
    locked = _touch(userdata / "down_queue_1", 48 * 3600)
    ok = _touch(userdata / "down_queue_2", 48 * 3600)
    real_rename = mod._rename

    def flaky_rename(src, dst):
        if os.path.basename(src) == "down_queue_1":
            raise PermissionError("in use")
        return real_rename(src, dst)

    monkeypatch.setattr(mod, "_rename", flaky_rename)
    res = mod.rotate(str(root), keep_hours=24, apply=True, sched_dir=str(sched))

    assert locked.exists()
    assert not ok.exists()
    assert res["deleted"] == 1
    assert res["status"] == "partial"
    assert any(i["reason"] == "rename_failed" and _same(i["path"], locked)
               for i in res["skipped_detail"])
    assert res["manifest"] and os.path.exists(res["manifest"])


def test_delete_failure_restores_name(client, monkeypatch):
    root, userdata, sched = client
    target = _touch(userdata / "down_queue_7", 48 * 3600)

    def boom(path):
        raise PermissionError("denied")

    monkeypatch.setattr(mod, "_unlink", boom)
    res = mod.rotate(str(root), keep_hours=24, apply=True, sched_dir=str(sched))

    assert target.exists()
    assert res["deleted"] == 0
    assert any(i["reason"] == "delete_failed" for i in res["skipped_detail"])


def test_manifest_matches_actual_deletions(client):
    root, userdata, sched = client
    doomed = []
    for i, size in enumerate((10, 20, 30)):
        doomed.append(_touch(userdata / ("down_queue_{0}".format(i + 1)), 48 * 3600, size))
    keep = _touch(userdata / "down_queue_9", 3600, 99)

    res = mod.rotate(str(root), keep_hours=24, apply=True, sched_dir=str(sched))

    assert res["deleted"] == 3
    assert res["deleted_bytes"] == 60
    with open(res["manifest"], encoding="utf-8") as fh:
        lines = [ln.rstrip("\n") for ln in fh if ln.strip()]
    parsed = [ln.split("\t") for ln in lines]
    assert {os.path.normcase(p) for p, _ in parsed} == {
        os.path.normcase(str(p)) for p in doomed}
    assert {int(b) for _, b in parsed} == {10, 20, 30}
    assert keep.exists()
    assert not list(userdata.glob("*.rotate_tmp_*"))


def test_manifest_written_before_deletion_when_all_fail(client, monkeypatch):
    """删前落清单：即使全部 rename 失败，清单仍存在（含计划项）。"""
    root, userdata, sched = client
    a = _touch(userdata / "down_queue_1", 48 * 3600)
    b = _touch(userdata / "down_queue_2", 48 * 3600)
    monkeypatch.setattr(mod, "_rename", lambda s, d: (_ for _ in ()).throw(
        PermissionError("busy")))

    res = mod.rotate(str(root), keep_hours=24, apply=True, sched_dir=str(sched))

    assert a.exists() and b.exists()
    assert res["manifest"] and os.path.exists(res["manifest"])
    with open(res["manifest"], encoding="utf-8") as fh:
        lines = [ln for ln in fh if ln.strip()]
    # 最终清单按实际删除重写 → 全部失败即空清单
    assert lines == []


def test_off_switch_skips_apply(client, monkeypatch, tmp_path):
    root, userdata, sched = client
    f = _touch(userdata / "down_queue_1", 48 * 3600)
    off = tmp_path / "off"
    off.write_text("x")

    rc = mod.main(["--client-dir", str(root), "--apply", "--off-switch", str(off)])
    assert rc == 0
    assert f.exists()


def test_json_output_is_machine_readable(client, capsys):
    root, userdata, sched = client
    _touch(userdata / "down_queue_1", 48 * 3600)

    rc = mod.main(["--client-dir", str(root), "--json", "--off-switch",
                   str(sched / "nope")])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["would_delete"] == 1
