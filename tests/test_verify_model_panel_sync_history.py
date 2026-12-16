# coding=utf-8
"""B2 门禁历史缺失时的诊断回归。

2026-12-16 合并 origin/master 后，classify_gate_state 采用本地签名
`(b, today, candidates, gap, bind_panel, gate=None, source_note="")`（比 origin 版
多 candidates 参数、gate 变关键字位），故本文件调用处按本地签名传参。
"""
import datetime
import importlib.util
import os


P16_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "projects",
    "Project_16_LightGBM股票大师",
)
VERIFY_PY = os.path.join(P16_DIR, "verify_model_panel_sync.py")


def load_verify_module(monkeypatch):
    monkeypatch.syspath_prepend(P16_DIR)
    spec = importlib.util.spec_from_file_location("verify_model_panel_sync_history", VERIFY_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_missing_gate_history_is_explicitly_untrusted(monkeypatch, tmp_path):
    module = load_verify_module(monkeypatch)
    binding = {
        "promote_time": "20261102_120000",
        "gate_rejected": {
            "layer": "strategy",
            "at": "2026-11-02 10:00:00",
            "candidate": "stale_candidate",
            "reason": "stale rejection",
            "next_retrain": "2026-11-09",
        },
    }

    assert module.read_gate_history(tmp_path / "missing.jsonl") == []
    # history_to_gate 返回 (gate, source_note)；空历史 → (None, "")
    gate, note = module.history_to_gate([])
    assert gate is None and note == ""
    state, message = module.classify_gate_state(
        binding,
        datetime.date(2026, 12, 9),
        [],  # candidates
        30,  # gap
        datetime.date(2026, 10, 26),
        gate=gate,
    )

    assert state == module.STATE_HISTORY_MISSING
    assert "门禁历史缺失，诊断不可信" in message
    assert "data/schedules/retrain_*.log" in message
    assert "【重要】" in message
    assert state != module.STATE_CHAIN_BROKEN


def test_valid_rejection_history_still_allows_designed_wait(monkeypatch):
    module = load_verify_module(monkeypatch)
    binding = {"promote_time": "20261102_120000"}
    gate = {
        "layer": "strategy",
        "event": "reject",
        "at": "2026-12-09 10:00:00",
        "candidate": "candidate",
        "reason": "gate rejected",
        "next_retrain": "2026-12-16",
    }

    state, message = module.classify_gate_state(
        binding,
        datetime.date(2026, 12, 9),
        [],  # candidates
        30,  # gap
        datetime.date(2026, 10, 26),
        gate=gate,
    )

    assert state == module.STATE_DESIGNED_WAIT
    assert "等待下次周更 2026-12-16" in message
