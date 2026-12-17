# coding=utf-8
"""飞书推送失败只读取证：秘密值不落盘、逐 attempt 完整记录、旧语义不变。"""
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
from datetime import datetime

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
P16 = ROOT / "projects" / "Project_16_LightGBM股票大师"
MODULE_PATH = P16 / "lark_push.py"
MODULE_NAME = "_test_lark_push_diagnostics_module"

if str(P16) not in sys.path:
    sys.path.insert(0, str(P16))
_spec = importlib.util.spec_from_file_location(MODULE_NAME, MODULE_PATH)
lp = importlib.util.module_from_spec(_spec)
sys.modules[MODULE_NAME] = lp
_spec.loader.exec_module(lp)
ORIGINAL_REGISTRY_READER = lp._registry_environment_presence


def _registry_stub():
    return {
        "available": True,
        "hives": {
            "user": {
                "available": True,
                **lp._environment_presence([
                    "OPENCLAW_TOKEN", "HTTP_PROXY", "LARKSUITE_CLI_CONFIG_DIR",
                ]),
            },
            "machine": {
                "available": True,
                **lp._environment_presence(["HTTPS_PROXY"]),
            },
        },
    }


@pytest.fixture(autouse=True)
def _stub_registry(monkeypatch):
    monkeypatch.setattr(lp, "_registry_environment_presence", _registry_stub)


@pytest.fixture
def isolated_push(monkeypatch, tmp_path):
    monkeypatch.setattr(lp, "_proj_dir", lambda: str(tmp_path))
    monkeypatch.setattr(lp.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(lp, "_cli_cache", {})
    monkeypatch.setattr(
        lp, "_policy_gate",
        lambda *_args, **_kwargs: (True, {"action": "allow"}))
    return tmp_path


def _completed(argv, returncode, stdout="", stderr=""):
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _iso(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None


def _fake_cli_bundle(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cli = bin_dir / "lark-cli.exe"
    cli.write_bytes(b"fake lark-cli binary")
    config_dir = tmp_path / "cli-config"
    config_dir.mkdir()
    config_secret = "config-secret-xyz"
    (config_dir / "config.json").write_text(json.dumps({
        "apps": [{
            "appId": "cli_app_123",
            "appSecret": {"value": config_secret},
            "brand": "feishu",
            "users": [{"openId": "ou_must_not_be_recorded"}],
        }],
    }), encoding="utf-8")
    monkeypatch.setenv("LARKSUITE_CLI_CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(lp, "resolve_cli", lambda: str(cli))
    return cli, config_dir, config_secret


def _install_readonly_probe(monkeypatch, expected_cli):
    calls = []
    diagnostic_secret = "diag-secret-never-store"
    diagnostic_token = "diag-token-never-store"

    def fake_probe(argv, env, timeout=5):
        assert argv[0] == str(expected_cli)
        assert timeout == 5
        calls.append((list(argv), dict(env)))
        if argv[1:] == ["--version"]:
            return _completed(argv, 0, "lark-cli 1.2.3\n")
        if argv[1:] == ["whoami", "--as", "bot"]:
            return _completed(argv, 0, json.dumps({
                "appId": "cli_app_123",
                "brand": "feishu",
                "profile": "work",
                "profileSource": "config",
                "identity": "bot",
                "identitySource": "flag",
                "available": True,
                "tokenStatus": "ready",
                "appSecret": diagnostic_secret,
                "accessToken": diagnostic_token,
            }))
        if argv[1:] == ["auth", "status", "--json", "--verify"]:
            return _completed(argv, 0, json.dumps({
                "identities": {
                    "bot": {
                        "status": "ready",
                        "available": True,
                        "verified": True,
                        "source": "profile",
                    },
                    "user": {"status": "missing", "available": False},
                },
            }))
        raise AssertionError("unexpected read-only probe: %r" % (argv,))

    monkeypatch.setattr(lp, "_run_diagnostic_command", fake_probe)
    return calls, diagnostic_secret, diagnostic_token


def test_failed_card_keeps_every_attempt_and_never_leaks_values(
        isolated_push, monkeypatch):
    cli, config_dir, config_secret = _fake_cli_bundle(
        isolated_push, monkeypatch)
    probe_calls, diag_secret, diag_token = _install_readonly_probe(
        monkeypatch, cli)

    env_secret = "super-secret-xxx"
    app_secret = "yyy"
    proxy_secret = "proxy-pass-zzz"
    bearer_secret = "bearer-secret-value"
    monkeypatch.setenv("OPENCLAW_TOKEN", env_secret)
    monkeypatch.setenv("LARKSUITE_CLI_APP_SECRET", app_secret)
    monkeypatch.setenv(
        "https_proxy", "http://proxy-user:%s@127.0.0.1:7897" % proxy_secret)

    stdout_one = json.dumps({
        "ok": False,
        "http_status": 401,
        "request_id": "req-attempt-1",
        "proxy": "http://proxy-user:%s@127.0.0.1:7897" % proxy_secret,
        "authorization": "Bearer %s" % bearer_secret,
        "error": {
            "code": 20140,
            "type": "invalid_client",
            "subtype": "invalid_client",
        },
        "note": (
            "BEGIN-OUT-ONE " + "a" * 320 +
            " %s %s %s END-STDOUT-ONE" %
            (env_secret, app_secret, config_secret)
        ),
    }, ensure_ascii=False)
    stderr_one = (
        "BEGIN-ERR-ONE\nAuthorization: Bearer %s\n%s\nEND-ERR-ONE"
        % (bearer_secret, "b" * 320)
    )
    stdout_two = json.dumps({
        "ok": False,
        "http_status": 503,
        "authorization": "Bearer %s" % bearer_secret,
        "error": {"code": 20140, "type": "invalid_client"},
        "note": "BEGIN-OUT-TWO " + "c" * 320 + " END-STDOUT-TWO",
    })
    stderr_two = (
        "BEGIN-ERR-TWO\nrequest_id: req-attempt-2\n%s\nEND-ERR-TWO"
        % ("d" * 320)
    )
    calls = []
    responses = [
        (_completed([], 3, stdout_one, stderr_one), {
            "pid": 41001,
            "created_at": "2026-12-17T01:02:03.456Z",
            "created_at_source": "test:child",
        }),
        (_completed([], 3, stdout_two, stderr_two), {
            "pid": 41002,
            "created_at": "2026-12-17T01:02:05.678Z",
            "created_at_source": "test:child",
        }),
    ]

    def fake_runner(argv, env, timeout):
        calls.append((list(argv), dict(env), timeout))
        return responses[len(calls) - 1]

    monkeypatch.setattr(lp, "_run_cli_command", fake_runner)
    card = {
        "schema": "2.0",
        "header": {
            "title": {"tag": "plain_text", "content": "[QD] 取证卡片"},
        },
        "body": {"elements": [{"tag": "markdown", "content": "正文"}]},
    }
    payload_chars = len(json.dumps(card, ensure_ascii=False))

    assert lp.send_card(
        card, target=["--chat-id", "oc_test"], retries=1,
        title="取证失败卡片") is False
    assert len(calls) == 2

    failure_files = list(
        isolated_push.rglob("feishu_push_fail_*.json"))
    assert len(failure_files) == 1
    raw_json = failure_files[0].read_text(encoding="utf-8")
    assert len(stdout_one) > 160
    for secret in (
            env_secret, app_secret, config_secret, proxy_secret, bearer_secret,
            diag_secret, diag_token, "ou_must_not_be_recorded"):
        assert secret not in raw_json
    records = json.loads(raw_json)
    assert len(records) == 1
    record = records[0]
    assert set(record) >= {"ts", "kind", "title", "reason", "extra"}
    assert record["kind"] == "card"
    assert record["title"] == "取证失败卡片"
    assert record["reason"].startswith("rc=3 ")
    assert "[REDACTED]" in record["reason"]
    assert "END-STDOUT-ONE" not in record["reason"]
    assert record["extra"]["payload_chars"] == payload_chars
    diagnostics = record["extra"]["diagnostics"]
    assert diagnostics["schema"] == "lark_push.diagnostics.v1"
    assert diagnostics["kind"] == "card"
    assert diagnostics["as_ident"] == "bot"
    assert len(probe_calls) == 3

    attempts = diagnostics["attempts"]
    assert [item["attempt"] for item in attempts] == [1, 2]
    assert [item["returncode"] for item in attempts] == [3, 3]
    assert [item["success"] for item in attempts] == [False, False]
    for item in attempts:
        _iso(item["started_at"])
        _iso(item["finished_at"])
        assert item["duration_ms"] >= 0
        assert item["process"]["pid"] in (41001, 41002)
        _iso(item["process"]["created_at"])
        assert item["environment_before"]
        assert item["environment_after"]

    first, second = attempts
    assert first["oauth_http_status"] == 401
    assert first["request_id"] == "req-attempt-1"
    assert first["error_code"] == 20140
    assert first["error_type"] == "invalid_client"
    assert second["oauth_http_status"] == 503
    assert second["request_id"] == "req-attempt-2"
    assert first["stdout_chars"] == len(stdout_one)
    assert first["stderr_chars"] == len(stderr_one)
    assert len(first["stdout"]) > 160
    assert "BEGIN-OUT-ONE" in first["stdout"]
    assert "END-STDOUT-ONE" in first["stdout"]
    assert "END-ERR-ONE" in first["stderr"]
    assert "[REDACTED]" in first["stdout"]
    assert "[REDACTED]" in first["stderr"]
    assert first["output_redacted"] is True

    host_names = first["environment_before"]["host_process"]["present_names"]
    assert "OPENCLAW_TOKEN" in host_names
    assert "LARKSUITE_CLI_APP_SECRET" in host_names
    assert any(name.upper() == "HTTPS_PROXY" for name in host_names)
    assert first["environment_before"]["host_process"][
        "watched_presence"]["HTTPS_PROXY"] is True
    child_names = first["environment_before"]["cli_env"]["present_names"]
    assert "OPENCLAW_TOKEN" not in child_names
    assert "LARKSUITE_CLI_APP_SECRET" in child_names
    assert first["environment_before"]["cli_env"][
        "watched_presence"]["LARK_CLI"] is False
    registry = first["environment_before"]["registry"]
    assert set(registry["hives"]) == {"user", "machine"}
    assert "OPENCLAW_TOKEN" in registry["hives"]["user"]["present_names"]

    cli_info = diagnostics["cli"]
    assert cli_info["path"] == str(cli.resolve())
    assert cli_info["exists"] is True
    assert cli_info["version"] == "1.2.3"
    assert cli_info["sha256"] == hashlib.sha256(
        cli.read_bytes()).hexdigest()
    assert cli_info["config_dir"] == str(config_dir.resolve())
    assert cli_info["config_dir_source"] == (
        "env:LARKSUITE_CLI_CONFIG_DIR")
    assert cli_info["app_id"] == "cli_app_123"
    assert cli_info["profile"] == "work"
    assert cli_info["identity_source"] == "flag"
    assert cli_info["token_status"] == "ready"
    assert cli_info["credential_source"] == "env:app_credentials"
    assert cli_info["credential_source_basis"] == "environment-presence"
    assert cli_info["auth"]["status"] == "ready"
    assert cli_info["config_file"]["file_present"] is True
    assert cli_info["config_file"]["app_count"] == 1

    timeline = diagnostics["process_timeline"]
    assert timeline["current"]["pid"] == os.getpid()
    assert timeline["parent"]["pid"] == os.getppid()
    assert [item["process"]["pid"] for item in timeline["children"]] == [
        41001, 41002]
    assert diagnostics["run_instance"]["invocation_id"]
    assert diagnostics["run_instance"]["pid"] == os.getpid()
    _iso(diagnostics["run_instance"]["started_at"])
    _iso(diagnostics["run_instance"]["finished_at"])


def test_successful_card_writes_nothing_and_skips_readonly_probes(
        isolated_push, monkeypatch, tmp_path):
    cli, _config_dir, _config_secret = _fake_cli_bundle(tmp_path, monkeypatch)
    monkeypatch.setenv("LARKSUITE_CLI_APP_SECRET", "must-not-be-recorded")
    monkeypatch.setattr(
        lp, "_run_diagnostic_command",
        lambda *_args, **_kwargs: pytest.fail("成功路径不应运行诊断探针"))
    calls = []

    def fake_runner(argv, env, timeout):
        calls.append((argv, env, timeout))
        return _completed(argv, 0, '{"ok": true}', ""), {
            "pid": 42001,
            "created_at": "2026-12-17T01:02:03.000Z",
            "created_at_source": "test:child",
        }

    monkeypatch.setattr(lp, "_run_cli_command", fake_runner)
    card = {
        "header": {"title": {"content": "[QD] 正常卡片"}},
        "body": {"elements": [{"tag": "markdown", "content": "正常"}]},
    }
    assert lp.send_card(card, target=["--chat-id", "oc_test"], retries=1)
    assert len(calls) == 1
    assert list(tmp_path.rglob("feishu_push_fail_*.json")) == []


def test_multichunk_failure_preserves_old_extra_and_records_chunks(
        isolated_push, monkeypatch, tmp_path):
    cli, _config_dir, _config_secret = _fake_cli_bundle(tmp_path, monkeypatch)
    _install_readonly_probe(monkeypatch, cli)
    calls = []
    responses = [
        (_completed([], 0, '{"ok": true}', ""), {
            "pid": 43001, "created_at": None,
            "created_at_source": "unavailable",
        }),
        (_completed([], 2, '{"ok": false, "error": {"code": 20140}}',
                    "second full stderr"), {
            "pid": 43002, "created_at": None,
            "created_at_source": "unavailable",
        }),
    ]

    def fake_runner(argv, env, timeout):
        calls.append(argv)
        return responses[len(calls) - 1]

    monkeypatch.setattr(lp, "_run_cli_command", fake_runner)
    body = "aaaa\nbbbb"
    assert lp.send_text(
        body, target=["--chat-id", "oc_test"], chunk_limit=5,
        retries=0, title="分片取证") is False
    files = list(tmp_path.rglob("feishu_push_fail_*.json"))
    assert len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8"))[0]
    assert record["kind"] == "text"
    assert record["reason"] == "partial chunk failure"
    extra = record["extra"]
    assert extra["failed_chunks"] == "2"
    assert extra["total_chunks"] == 2
    assert extra["chars"] == len(body)
    attempts = extra["diagnostics"]["attempts"]
    assert [item["attempt"] for item in attempts] == [1, 2]
    assert [item["chunk_index"] for item in attempts] == [1, 2]
    assert [item["chunk_total"] for item in attempts] == [2, 2]
    assert [item["success"] for item in attempts] == [True, False]
    assert attempts[1]["stderr"] == "second full stderr"


def test_missing_cli_failure_still_has_diagnostics(
        isolated_push, monkeypatch, tmp_path):
    monkeypatch.setenv("LARKSUITE_CLI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(lp, "resolve_cli", lambda: "")
    monkeypatch.setattr(
        lp, "_run_diagnostic_command",
        lambda *_args, **_kwargs: pytest.fail("无 CLI 时不应运行探针"))
    assert lp.send_text(
        "body", target=["--chat-id", "oc_test"], retries=0,
        title="无 CLI") is False
    files = list(tmp_path.rglob("feishu_push_fail_*.json"))
    record = json.loads(files[0].read_text(encoding="utf-8"))[0]
    assert record["reason"] == "lark-cli not found"
    diagnostics = record["extra"]["diagnostics"]
    assert diagnostics["attempts"] == []
    assert diagnostics["cli"]["path"] == ""
    assert diagnostics["cli"]["exists"] is False
    assert diagnostics["run_instance"]["pid"] == os.getpid()


def test_record_failure_existing_shape_and_append_semantics(
        isolated_push, tmp_path):
    lp.record_failure("text", "标题", "原因", {"chars": 42})
    lp.record_failure("card", "第二标题", "第二原因")
    files = list(tmp_path.rglob("feishu_push_fail_*.json"))
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert len(data) == 2
    first, second = data
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", first["ts"])
    assert first["kind"] == "text"
    assert first["title"] == "标题"
    assert first["reason"] == "原因"
    assert first["extra"] == {"chars": 42}
    assert second["kind"] == "card"
    assert second["title"] == "第二标题"
    assert second["reason"] == "第二原因"
    assert "extra" not in second


def test_registry_snapshot_reads_names_only():
    secret = "registry-super-secret-xxx"

    class _Key(object):
        def __init__(self, entries):
            self.entries = entries

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    entries_by_root = {
        1: [
            ("OPENCLAW_TOKEN", secret, 1),
            ("Path", r"C:\private-" + secret, 2),
            ("LARKSUITE_CLI_CONFIG_DIR", r"C:\config", 1),
        ],
        2: [
            ("HTTPS_PROXY", r"http://u:%s@proxy" % secret, 1),
            ("TEMP", r"C:\Temp", 2),
        ],
    }

    class _Winreg(object):
        HKEY_CURRENT_USER = 1
        HKEY_LOCAL_MACHINE = 2
        KEY_READ = 1

        def OpenKey(self, root, _path, _reserved, _access):
            return _Key(entries_by_root[root])

        def EnumValue(self, key, index):
            if index >= len(key.entries):
                raise OSError("no more values")
            return key.entries[index]

    result = ORIGINAL_REGISTRY_READER(_Winreg())
    assert result["available"] is True
    assert result["hives"]["user"]["present_names"] == [
        "LARKSUITE_CLI_CONFIG_DIR", "OPENCLAW_TOKEN"]
    assert result["hives"]["user"]["watched_presence"][
        "OPENCLAW_TOKEN"] is True
    assert result["hives"]["machine"]["watched_presence"][
        "HTTPS_PROXY"] is True
    assert secret not in json.dumps(result, ensure_ascii=False)


def test_timeout_attempt_records_partial_output_child_pid_and_redacts_reason(
        isolated_push, monkeypatch, tmp_path):
    cli, _config_dir, _config_secret = _fake_cli_bundle(tmp_path, monkeypatch)
    _install_readonly_probe(monkeypatch, cli)
    secret = "exception-secret-zzz"
    monkeypatch.setenv("OPENCLAW_TOKEN", secret)
    calls = []

    def fake_runner(argv, env, timeout):
        calls.append(timeout)
        error = subprocess.TimeoutExpired(
            argv, timeout,
            output="partial stdout %s" % secret,
            stderr="partial stderr %s" % secret)
        error.child_process = {
            "pid": 45001,
            "created_at": "2026-12-17T02:03:04.567Z",
            "created_at_source": "test:child",
        }
        raise error

    monkeypatch.setattr(lp, "_run_cli_command", fake_runner)
    card = {
        "header": {"title": {"content": "[QD] 超时卡片"}},
        "body": {"elements": [{"tag": "markdown", "content": "正文"}]},
    }
    assert lp.send_card(
        card, target=["--chat-id", "oc_test"], retries=1,
        title="超时取证卡片") is False
    assert calls == [20, 20]

    files = list(tmp_path.rglob("feishu_push_fail_*.json"))
    assert len(files) == 1
    raw_json = files[0].read_text(encoding="utf-8")
    assert secret not in raw_json
    record = json.loads(raw_json)[0]
    assert record["reason"].startswith("异常:")
    attempts = record["extra"]["diagnostics"]["attempts"]
    assert len(attempts) == 2
    for item in attempts:
        assert item["success"] is False
        assert item["returncode"] is None
        assert item["exception"]["type"] == "TimeoutExpired"
        assert "partial stdout" in item["stdout"]
        assert "partial stderr" in item["stderr"]
        assert "[REDACTED]" in item["stdout"]
        assert "[REDACTED]" in item["stderr"]
        assert item["process"]["pid"] == 45001
        _iso(item["process"]["created_at"])


def test_probe_failure_is_recorded_without_losing_failure_archive(
        isolated_push, monkeypatch, tmp_path):
    cli, _config_dir, _config_secret = _fake_cli_bundle(tmp_path, monkeypatch)
    monkeypatch.setattr(lp, "resolve_cli", lambda: str(cli))

    def fake_probe(argv, env, timeout=5):
        assert timeout == 5
        if argv[1:] == ["--version"]:
            return _completed(argv, 7, "", "version probe failed")
        if argv[1:] == ["whoami", "--as", "bot"]:
            raise subprocess.TimeoutExpired(argv, timeout)
        return _completed(
            argv, 3, "",
            "error: invalid_client\nrequest_id: probe-request-id")

    monkeypatch.setattr(lp, "_run_diagnostic_command", fake_probe)
    monkeypatch.setattr(
        lp, "_run_cli_command",
        lambda argv, env, timeout: (
            _completed(argv, 3, '{"ok": false}', "send failed"),
            {"pid": 46001, "created_at": None,
             "created_at_source": "unavailable"},
        ))
    assert lp.send_text(
        "body", target=["--chat-id", "oc_test"], retries=0,
        title="探针失败") is False

    files = list(tmp_path.rglob("feishu_push_fail_*.json"))
    assert len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8"))[0]
    assert record["reason"] == 'rc=3 {"ok": false}'
    diagnostics = record["extra"]["diagnostics"]
    assert diagnostics["cli"]["path"] == str(cli.resolve())
    assert diagnostics["cli"]["sha256"]
    assert diagnostics["cli"]["version"] is None
    probes = diagnostics["cli"]["read_only_probes"]
    assert [probe["name"] for probe in probes] == [
        "version", "whoami", "auth_status"]
    assert probes[0]["returncode"] == 7
    assert probes[1]["returncode"] is None
    assert probes[1]["error_type"] == "TimeoutExpired"
    assert probes[2]["returncode"] == 3
    assert probes[2]["error_type"] == "invalid_client"
    assert probes[2]["request_id"] == "probe-request-id"


def test_credential_source_prefers_cli_reported_without_storing_token(
        isolated_push, monkeypatch, tmp_path):
    cli, _config_dir, _config_secret = _fake_cli_bundle(tmp_path, monkeypatch)
    monkeypatch.delenv("LARKSUITE_CLI_APP_SECRET", raising=False)
    monkeypatch.setattr(lp, "resolve_cli", lambda: str(cli))
    probe_token = "whoami-access-token-must-not-leak"

    def fake_probe(argv, env, timeout=5):
        if argv[1:] == ["--version"]:
            return _completed(argv, 0, "lark-cli 1.4.0\n")
        if argv[1:] == ["whoami", "--as", "bot"]:
            return _completed(argv, 0, json.dumps({
                "appId": "cli_app_123",
                "credentialSource": "config:profile=work",
                "accessToken": probe_token,
            }))
        return _completed(argv, 0, json.dumps({
            "identities": {
                "bot": {
                    "status": "ready",
                    "credentialSource": "config:profile=work",
                    "accessToken": probe_token,
                },
            },
        }))

    monkeypatch.setattr(lp, "_run_diagnostic_command", fake_probe)
    monkeypatch.setattr(
        lp, "_run_cli_command",
        lambda argv, env, timeout: (
            _completed(argv, 3, '{"ok": false}', "send failed"),
            {"pid": 47001, "created_at": None,
             "created_at_source": "unavailable"},
        ))
    assert lp.send_text(
        "body", target=["--chat-id", "oc_test"], retries=0,
        title="凭据来源") is False

    files = list(tmp_path.rglob("feishu_push_fail_*.json"))
    raw_json = files[0].read_text(encoding="utf-8")
    assert probe_token not in raw_json
    cli_info = json.loads(raw_json)[0]["extra"]["diagnostics"]["cli"]
    assert cli_info["credential_source"] == "config:profile=work"
    assert cli_info["credential_source_basis"] == "cli-reported"
    assert cli_info["app_id"] == "cli_app_123"
