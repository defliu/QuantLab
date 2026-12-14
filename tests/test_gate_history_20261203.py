# coding=utf-8
"""门禁追加式历史 + B2 判据数据源切换回归（T-20261203-003 / W22，2026-12-03）。

背景：`model_panel_binding.json` 的 `gate_rejected` 是原地覆盖写，且该文件曾被
git 跟踪；2026-12-02 18:07:59 一次 `git reset --hard` 把它连同 11-09~11-30 四次
周更的拒绝记录一起回滚到 11-08 版，B2 长期误显「上次门禁拒绝 2026-11-02」。

本测试锁定三件事：
  1. `scripts/gate_history.py` 只追加、不重写、坏行容忍、必填字段补齐。
  2. `verify_model_panel_sync.py` 优先读 jsonl；jsonl 缺失/无 V1.3 记录时
     显式报 HISTORY_MISSING，不退回 binding 判定链断。
  3. `classify_gate_state` 使用当前 5 位置参数契约，gate 由调用方传入。

全部用 tmp_path 合成，不读写真仓库运行态文件。
"""
import datetime
import importlib.util
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
SCRIPTS = os.path.join(ROOT, "scripts")


def _load(name, path):
    d = os.path.dirname(path)
    if d not in sys.path:
        sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def GH():
    return _load("gate_history_20261203", os.path.join(SCRIPTS, "gate_history.py"))


@pytest.fixture(scope="module")
def V():
    return _load("verify_panel_sync_w22", os.path.join(P16, "verify_model_panel_sync.py"))


# ---------------------------------------------------------------- gate_history


def test_append_creates_file_and_keeps_existing_content(GH, tmp_path):
    """append 只追加：先写一条，再写一条，第一条必须原样还在。"""
    p = tmp_path / "gate_history.jsonl"
    GH.append_record({"event": "gate_rejected", "layer": "strategy", "at": "2026-11-02 19:00:41"}, path=str(p))
    first = p.read_text(encoding="utf-8")
    GH.append_record({"event": "gate_rejected", "layer": "model", "at": "2026-11-09 19:00:41"}, path=str(p))
    second = p.read_text(encoding="utf-8")

    assert second.startswith(first), "append 必须保持已有内容为前缀，不得重写"
    assert second.count("\n") == 2
    lines = [ln for ln in second.splitlines() if ln.strip()]
    assert len(lines) == 2
    assert json.loads(lines[0])["layer"] == "strategy"
    assert json.loads(lines[1])["layer"] == "model"


def test_append_fixes_missing_trailing_newline(GH, tmp_path):
    """文件末尾缺换行时，append 要先补换行再追加，不能把两行粘成一行。"""
    p = tmp_path / "gate_history.jsonl"
    p.write_text('{"event":"gate_rejected","at":"2026-11-02 19:00:41"}', encoding="utf-8")
    GH.append_record({"event": "promote", "layer": "promote", "at": "2026-11-09 19:00:41"}, path=str(p))

    lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 2, "缺尾换行时追加应产生两行，而不是粘成一行"
    assert json.loads(lines[0])["event"] == "gate_rejected"
    assert json.loads(lines[1])["event"] == "promote"


def test_read_records_skips_bad_lines(GH, tmp_path):
    """截断的最后一行 / 手改坏的行必须跳过，不影响其它记录。"""
    p = tmp_path / "gate_history.jsonl"
    p.write_text(
        '{"event":"gate_rejected","at":"2026-11-02 19:00:41"}\n'
        'not-json-at-all\n'
        '{"event":"gate_rejected","at":"2026-11-09 19:00:41"}\n'
        '{"event":"gate_rejected","at":\n',
        encoding="utf-8",
    )
    recs = GH.read_records(str(p))
    assert len(recs) == 2
    assert [r["at"] for r in recs] == ["2026-11-02 19:00:41", "2026-11-09 19:00:41"]


def test_read_records_missing_file_returns_empty(GH, tmp_path):
    assert GH.read_records(str(tmp_path / "nope.jsonl")) == []


def test_last_record_filters_g2_chain(GH, tmp_path):
    """G2 链记录对 V1.3 判定无信息，last_record 默认只取 V1.3 层。"""
    p = tmp_path / "gate_history.jsonl"
    for layer, at in (("strategy", "2026-11-02 19:00:41"), ("g2", "2026-11-09 19:00:41")):
        GH.append_record({"event": "gate_rejected", "layer": layer, "at": at}, path=str(p))
    recs = GH.read_records(str(p))

    assert GH.last_record(recs)["layer"] == "strategy"
    assert GH.last_record(recs, only_v13=False)["layer"] == "g2"


def test_build_reject_record_fills_required_fields(GH):
    """build_reject_record 必须补齐 6 个必填字段，缺一个下游判定就瞎。"""
    rec = GH.build_reject_record(
        layer="strategy",
        candidate="lgb_model_v3_retrain_20261102.txt",
        reason="V1.4策略层门禁FAIL",
        next_retrain="2026-11-09",
        at="2026-11-02 19:00:41",
        panel_date="2026-11-01",
    )
    for f in GH.REQUIRED_REJECT_FIELDS:
        assert f in rec, f"缺必填字段 {f}"
    assert rec["event"] == "gate_rejected"
    assert rec["panel_max_date_at_reject"] == "2026-11-01"


def test_cli_append_b64_roundtrip(GH, tmp_path):
    """PS 侧走 --b64 传参，必须能正确解码中文 reason。"""
    import base64

    p = tmp_path / "gate_history.jsonl"
    rec = {
        "event": "gate_rejected",
        "layer": "model",
        "candidate": "lgb_model_v3_retrain_20261109.txt",
        "reason": "auto_promote G0~G6模型层门禁FAIL（中文不能乱码）",
        "next_retrain": "2026-11-16",
        "at": "2026-11-09 19:30:00",
    }
    b64 = base64.b64encode(json.dumps(rec, ensure_ascii=False).encode("utf-8")).decode("ascii")
    rc = GH.main(["append", "--b64", b64, "--path", str(p)])
    assert rc == 0

    got = GH.read_records(str(p))[0]
    assert got["reason"] == rec["reason"]
    assert got["candidate"] == rec["candidate"]


def test_cli_append_bad_b64_returns_nonzero(GH, tmp_path):
    """解码失败返回非 0（调用方据此记告警，但不阻断调度链）。"""
    rc = GH.main(["append", "--b64", "!!!not-base64!!!", "--path", str(tmp_path / "x.jsonl")])
    assert rc != 0


def test_cli_check_reports_bad_lines(GH, tmp_path):
    p = tmp_path / "gate_history.jsonl"
    p.write_text('{"event":"gate_rejected"}\nbroken\n', encoding="utf-8")
    assert GH.count_bad_lines(str(p)) == 1


# ------------------------------------------------- verify 判据数据源切换


def _binding(**over):
    b = {
        "formal_model": "lgb_model_v3.txt",
        "panel_max_date": "2026-09-14",
        "promote_time": "20260914_174407",
        "gate_rejected": {
            "at": "2026-11-02 19:00:41",
            "layer": "strategy",
            "candidate": "lgb_model_v3_retrain_20261102.txt",
            "reason": "V1.4策略层门禁FAIL",
            "next_retrain": "2026-11-09",
        },
    }
    b.update(over)
    return b


TODAY = datetime.date(2026, 12, 3)
BIND = datetime.date(2026, 9, 14)


def _cand(model_dir, name, mtime_dt):
    p = os.path.join(str(model_dir), name)
    with open(p, "w", encoding="utf-8") as f:
        f.write("Tree=0\n")
    ts = mtime_dt.timestamp()
    os.utime(p, (ts, ts))
    return p


def test_history_to_gate_returns_none_when_empty(V, tmp_path):
    gate = V.history_to_gate([])
    assert gate is None


def test_history_to_gate_ignores_g2_only(V, tmp_path):
    """只有 G2 链记录时对 V1.3 判定无信息，应显式视为历史缺失。"""
    recs = [{"event": "gate_rejected", "layer": "g2", "at": "2026-11-09 19:00:41", "candidate": "g2.txt"}]
    gate = V.history_to_gate(recs)
    assert gate is None


def test_history_to_gate_picks_last_v13_rejection(V):
    recs = [
        {"event": "gate_rejected", "layer": "strategy", "at": "2026-11-02 19:00:41",
         "candidate": "a.txt", "reason": "r1", "next_retrain": "2026-11-09"},
        {"event": "gate_rejected", "layer": "model", "at": "2026-11-09 19:30:00",
         "candidate": "b.txt", "reason": "r2", "next_retrain": "2026-11-16"},
    ]
    gate = V.history_to_gate(recs)
    assert gate["at"] == "2026-11-09 19:30:00"
    assert gate["layer"] == "model"
    assert gate["reason"] == "r2"
    assert gate["next_retrain"] == "2026-11-16"


def test_history_to_gate_promote_means_consistent(V):
    """最后一条 V1.3 事件是 promote → 应报一致，不能拿被回滚的旧 gate_rejected 说事。"""
    recs = [{"event": "promote", "layer": "promote", "at": "2026-11-30 19:40:00", "candidate": "c.txt"}]
    gate = V.history_to_gate(recs)
    assert gate["event"] == "promote"


def test_classify_uses_history_without_rollback_caveat(V):
    """走 jsonl 时不得出现「可能被 git 回滚过」——该 caveat 只属于历史缺失路径。"""
    gate = {"event": "gate_rejected", "at": "2026-12-01 19:00:41", "layer": "strategy",
            "candidate": "x.txt", "reason": "r", "next_retrain": "2026-12-31"}
    state, msg = V.classify_gate_state(_binding(), TODAY, 80, BIND, gate)
    assert state == V.STATE_DESIGNED_WAIT
    assert "可能被 git 回滚过" not in msg
    assert "等待下次周更 2026-12-31" in msg


def test_classify_history_missing_has_rollback_caveat(V):
    """历史缺失时必须带 caveat，且不得退回 binding 断言周更失败。"""
    state, msg = V.classify_gate_state(_binding(), TODAY, 80, BIND, None)
    assert state == V.STATE_HISTORY_MISSING
    assert "不能单独作为链断证据" in msg
    assert "retrain_*.log" in msg
    assert "本轮周更可能失败" not in msg


def test_classify_five_positional_args_use_gate(V):
    """W21 的 5 位置参数契约必须继续可用。"""
    gate = {"event": "gate_rejected", "at": "2026-11-02 19:00:41", "layer": "strategy",
            "candidate": "lgb_model_v3_retrain_20261102.txt", "reason": "门禁拒绝",
            "next_retrain": "2026-11-09"}
    state, msg = V.classify_gate_state(_binding(), datetime.date(2026, 11, 5), 80, BIND, gate)
    assert state == V.STATE_DESIGNED_WAIT


def test_classify_promote_history_reports_consistent(V):
    gate = {"event": "promote", "layer": "promote", "at": "2026-11-30 19:40:00", "candidate": "c.txt"}
    state, msg = V.classify_gate_state(_binding(), TODAY, 80, BIND, gate)
    assert state == V.STATE_CONSISTENT
    assert "promote 成功" in msg


def test_read_gate_history_missing_returns_empty(V, tmp_path):
    assert V.read_gate_history(str(tmp_path / "nope.jsonl")) == []


def test_read_gate_history_drops_unparsable_at(V, tmp_path):
    p = tmp_path / "gate_history.jsonl"
    p.write_text(
        '{"event":"gate_rejected","layer":"strategy","at":"2026-11-02 19:00:41"}\n'
        '{"event":"gate_rejected","layer":"strategy","at":"garbage"}\n',
        encoding="utf-8",
    )
    recs = V.read_gate_history(str(p))
    assert len(recs) == 1
