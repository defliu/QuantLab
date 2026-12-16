# coding=utf-8
"""B2 模型-面板同步判据三态回归（2026-12-03）。

背景：binding 的 panel_max_date 是「promote 时面板快照日」，不是当前面板日；
旧实现把它当「模型落后天数」，gap>7 即 FAIL，并在 gate_rejected 过期后把失败
原因永久冻结在最后一次门禁拒绝上，文案「本轮周更可能失败」在候选文件已产出时失实。
本测试锁定三态判定与新旧键回退：

  DESIGNED_WAIT  gate 记录且 today <= next_retrain
  CHAIN_BROKEN   gate 记录过期，且存在 mtime 晚于 gate.at 的候选
  NO_PROMOTE     无 gate 记录 / 候选全部早于拒绝时刻

2026-12-16 合并 origin/master（PR #40 / T-20261209-002）后：判据只认追加式
gate_history.jsonl 的记录，不再退回 binding 的 gate_rejected；因此本文件把原来
藏在 binding 里的拒绝记录显式作为 gate 传入，测试意图不变。

全部用 tmp_path 合成 binding 与候选文件，不读写真仓库运行态。
"""
import datetime
import importlib.util
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")


def _load(name, path):
    d = os.path.dirname(path)
    if d not in sys.path:
        sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def V():
    return _load("verify_panel_sync_20261203", os.path.join(P16, "verify_model_panel_sync.py"))


TODAY = datetime.date(2026, 12, 3)
BIND = datetime.date(2026, 9, 14)


def _cand(model_dir, name, mtime_dt):
    p = os.path.join(model_dir, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write("Tree=0\n")
    ts = mtime_dt.timestamp()
    os.utime(p, (ts, ts))
    return p


def _gr(at, next_retrain, candidate="lgb_model_v3_retrain_20261102.txt"):
    return {"at": at, "layer": "strategy", "candidate": candidate,
            "reason": "V1.4策略层门禁FAIL（excess差>容差0.0002）",
            "next_retrain": next_retrain}


def _gate(at, next_retrain, candidate="lgb_model_v3_retrain_20261102.txt"):
    """把拒绝记录包装成 history_to_gate 产出的 gate 字典（带 event 与 source）。"""
    rec = _gr(at, next_retrain, candidate)
    rec.update({"event": "gate_rejected", "source": "gate_history.jsonl"})
    return rec


# ---------------------------------------------------------------------------
# 三态
# ---------------------------------------------------------------------------
def test_designed_wait(V, tmp_path):
    b = {"promote_time": "20260914_174407", "panel_date_at_promote": "2026-09-14",
         "gate_rejected": _gr("2026-12-01 19:00:41", "2026-12-07")}
    cands = V.list_retrain_candidates(str(tmp_path))
    state, msg = V.classify_gate_state(
        b, TODAY, cands, 80, BIND, gate=_gate("2026-12-01 19:00:41", "2026-12-07"))
    assert state == V.STATE_DESIGNED_WAIT
    assert "设计内等待" in msg
    assert "等待下次周更 2026-12-07" in msg


def test_chain_broken_when_candidate_newer_than_rejection(V, tmp_path):
    b = {"promote_time": "20260914_174407", "panel_date_at_promote": "2026-09-14",
         "gate_rejected": _gr("2026-11-02 19:00:41", "2026-11-09")}
    _cand(str(tmp_path), "lgb_model_v3_retrain_20261109.txt",
          datetime.datetime(2026, 11, 9, 18, 20))
    _cand(str(tmp_path), "lgb_model_v3_retrain_20261123.txt",
          datetime.datetime(2026, 11, 23, 18, 18))
    cands = V.list_retrain_candidates(str(tmp_path))
    state, msg = V.classify_gate_state(
        b, TODAY, cands, 80, BIND, gate=_gate("2026-11-02 19:00:41", "2026-11-09"))
    assert state == V.STATE_CHAIN_BROKEN
    assert "周更链在门禁之前中断" in msg
    assert "run_scheduled.ps1" in msg
    # 必须不再出现无依据的「本轮周更可能失败」
    assert "本轮周更可能失败" not in msg
    assert "20261123" in msg


def test_no_promote_when_no_candidates_after_rejection(V, tmp_path):
    b = {"promote_time": "20260914_174407", "panel_date_at_promote": "2026-09-14",
         "gate_rejected": _gr("2026-11-02 19:00:41", "2026-11-09")}
    _cand(str(tmp_path), "lgb_model_v3_retrain_20261019.txt",
          datetime.datetime(2026, 10, 19, 17, 46))
    cands = V.list_retrain_candidates(str(tmp_path))
    state, msg = V.classify_gate_state(
        b, TODAY, cands, 80, BIND, gate=_gate("2026-11-02 19:00:41", "2026-11-09"))
    assert state == V.STATE_NO_PROMOTE
    assert "无晚于 2026-11-02 19:00:41 的新候选产出" in msg


def test_no_history_is_history_missing(V, tmp_path):
    b = {"promote_time": "20260914_174407", "panel_date_at_promote": "2026-09-14"}
    state, msg = V.classify_gate_state(b, TODAY, [], 80, BIND)
    # 无追加式历史 = 诊断不可信（T-20261209-002），不再回退 binding 判 NO_PROMOTE
    assert state == V.STATE_HISTORY_MISSING
    assert "诊断不可信" in msg


# ---------------------------------------------------------------------------
# 新旧键回退
# ---------------------------------------------------------------------------
def test_read_bind_panel_prefers_new_key(V):
    d, key = V.read_bind_panel({"panel_date_at_promote": "2026-10-01",
                                "panel_max_date": "2026-09-14"})
    assert d == datetime.date(2026, 10, 1)
    assert key == V.PANEL_DATE_KEY


def test_read_bind_panel_falls_back_to_legacy_key(V):
    d, key = V.read_bind_panel({"panel_max_date": "2026-09-14"})
    assert d == datetime.date(2026, 9, 14)
    assert key == V.PANEL_DATE_LEGACY_KEY


def test_read_bind_panel_missing_both(V):
    d, key = V.read_bind_panel({})
    assert d is None and key is None


# ---------------------------------------------------------------------------
# 候选清单只认 lgb_model_v3_retrain_*.txt
# ---------------------------------------------------------------------------
def test_list_retrain_candidates_filters_prefix(V, tmp_path):
    _cand(str(tmp_path), "lgb_model_v3_retrain_20261109.txt", datetime.datetime(2026, 11, 9, 18, 20))
    _cand(str(tmp_path), "lgb_model_v3_g2_strong_real_20261109_1800t.txt",
          datetime.datetime(2026, 11, 9, 19, 59))
    _cand(str(tmp_path), "lgb_model_v3.txt", datetime.datetime(2026, 12, 1, 1, 1))
    names = [n for n, _ in V.list_retrain_candidates(str(tmp_path))]
    assert names == ["lgb_model_v3_retrain_20261109.txt"]


def test_list_retrain_candidates_missing_dir(V, tmp_path):
    assert V.list_retrain_candidates(str(tmp_path / "nope")) == []
