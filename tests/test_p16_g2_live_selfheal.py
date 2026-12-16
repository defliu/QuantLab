# coding=utf-8
"""G2 live 指针自愈与 fail-loud 回归（2026-12-04）。

背景：W22（126e9fd）把 g2_live_model.json 摘出 git 跟踪后没有自愈机制，而
data_config.g2_live() 的缺失回退是静默的 —— 任何 git clean / fresh clone / 换机器 /
误删都会让 G2 信号链无声地使用 2026-08-25 的 1964 树旧模型。

本测试锁定三种情形与对应的 source 标记：
  pointer   运行时指针正常
  selfheal  指针缺失/损坏 -> 从审计基线恢复并落盘
  fallback  指针与基线都不可用 -> 回退 08-25 初始模型，且必须打 WARNING（不得静默）

全部用 tmp_path 与模块级常量 monkeypatch，不读写真仓库运行态。
"""
import importlib.util
import json
import logging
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


@pytest.fixture()
def DC(tmp_path, monkeypatch):
    """加载 data_config，并把指针 / 基线 / fallback 全部指到临时目录。"""
    mod = _load("data_config_g2heal", os.path.join(P16, "data_config.py"))
    model = tmp_path / "model_live.txt"
    meta = tmp_path / "meta_live.json"
    fb_model = tmp_path / "model_fallback.txt"
    fb_meta = tmp_path / "meta_fallback.json"
    for p in (model, meta, fb_model, fb_meta):
        p.write_text("x", encoding="utf-8")
    monkeypatch.setattr(mod, "G2_LIVE_POINTER", str(tmp_path / "g2_live_model.json"))
    monkeypatch.setattr(mod, "G2_LIVE_BASELINE", str(tmp_path / "P16_g2_live_model.json"))
    monkeypatch.setattr(mod, "G2_MODEL_FALLBACK", str(fb_model))
    monkeypatch.setattr(mod, "G2_META_FALLBACK", str(fb_meta))
    mod._tmp = tmp_path
    mod._paths = {"model": str(model), "meta": str(meta)}
    return mod


def _write(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def _write_baseline(mod, model, meta):
    _write(mod.G2_LIVE_BASELINE, {"model_path": model, "meta_path": meta, "trees": 1964})


# ---------------------------------------------------------------------------
# 情形一：指针正常
# ---------------------------------------------------------------------------
def test_pointer_ok_returns_pointer(DC):
    _write(DC.G2_LIVE_POINTER, {"model_path": DC._paths["model"], "meta_path": DC._paths["meta"]})
    mp, mt, src = DC.g2_live_source()
    assert src == "pointer"
    assert mp == DC._paths["model"] and mt == DC._paths["meta"]
    assert DC.g2_live() == (DC._paths["model"], DC._paths["meta"])


def test_pointer_pointing_to_missing_model_treated_as_broken(DC):
    _write(DC.G2_LIVE_POINTER, {"model_path": str(DC._tmp / "nope.txt"),
                                "meta_path": DC._paths["meta"]})
    _write_baseline(DC, DC._paths["model"], DC._paths["meta"])
    mp, mt, src = DC.g2_live_source()
    assert src == "selfheal"
    assert mp == DC._paths["model"]


# ---------------------------------------------------------------------------
# 情形二：指针删除 -> 自愈
# ---------------------------------------------------------------------------
def test_missing_pointer_selfheals_from_baseline(DC, caplog):
    assert not os.path.exists(DC.G2_LIVE_POINTER)
    _write_baseline(DC, DC._paths["model"], DC._paths["meta"])
    with caplog.at_level(logging.WARNING):
        mp, mt, src = DC.g2_live_source()
    assert src == "selfheal"
    assert mp == DC._paths["model"] and mt == DC._paths["meta"]
    # 必须落盘：恢复后的指针文件存在且内容可解析
    assert os.path.exists(DC.G2_LIVE_POINTER)
    with open(DC.G2_LIVE_POINTER, encoding="utf-8") as f:
        assert json.load(f)["model_path"] == DC._paths["model"]
    # 必须打 WARNING（不得静默）
    assert any("自愈" in r.getMessage() for r in caplog.records)
    # 自愈后第二次读取走 pointer，不再重复恢复
    assert DC.g2_live_source()[2] == "pointer"


# ---------------------------------------------------------------------------
# 情形三：内容损坏（非法 JSON）-> 自愈
# ---------------------------------------------------------------------------
def test_corrupt_pointer_selfheals_from_baseline(DC):
    with open(DC.G2_LIVE_POINTER, "w", encoding="utf-8") as f:
        f.write("{ this is not json ,,,")
    _write_baseline(DC, DC._paths["model"], DC._paths["meta"])
    mp, mt, src = DC.g2_live_source()
    assert src == "selfheal"
    assert mp == DC._paths["model"]
    with open(DC.G2_LIVE_POINTER, encoding="utf-8") as f:
        assert json.load(f)["model_path"] == DC._paths["model"]


def test_corrupt_pointer_non_dict_selfheals(DC):
    with open(DC.G2_LIVE_POINTER, "w", encoding="utf-8") as f:
        f.write("[1, 2, 3]")
    _write_baseline(DC, DC._paths["model"], DC._paths["meta"])
    assert DC.g2_live_source()[2] == "selfheal"


# ---------------------------------------------------------------------------
# 兜底：指针与基线都不可用 -> fallback，且必须 WARNING
# ---------------------------------------------------------------------------
def test_no_pointer_no_baseline_falls_back_loudly(DC, caplog):
    assert not os.path.exists(DC.G2_LIVE_POINTER)
    assert not os.path.exists(DC.G2_LIVE_BASELINE)
    with caplog.at_level(logging.WARNING):
        mp, mt, src = DC.g2_live_source()
    assert src == "fallback"
    assert mp == DC.G2_MODEL_FALLBACK and mt == DC.G2_META_FALLBACK
    msgs = [r.getMessage() for r in caplog.records]
    assert any("回退" in m and "20260825" in m for m in msgs), msgs


def test_baseline_invalid_also_falls_back(DC):
    with open(DC.G2_LIVE_BASELINE, "w", encoding="utf-8") as f:
        f.write("not json")
    assert DC.g2_live_source()[2] == "fallback"


def test_baseline_pointing_to_missing_files_falls_back(DC):
    _write_baseline(DC, str(DC._tmp / "gone.txt"), DC._paths["meta"])
    assert DC.g2_live_source()[2] == "fallback"


# ---------------------------------------------------------------------------
# 自愈写盘失败（只读目录）也不得静默
# ---------------------------------------------------------------------------
def test_selfheal_write_failure_logs_and_falls_back(DC, monkeypatch, caplog):
    _write_baseline(DC, DC._paths["model"], DC._paths["meta"])

    def _boom(path, d):
        raise OSError("read-only fs")

    monkeypatch.setattr(DC, "_write_pointer_atomic", _boom)
    with caplog.at_level(logging.WARNING):
        mp, mt, src = DC.g2_live_source()
    assert src == "fallback"
    msgs = [r.getMessage() for r in caplog.records]
    assert any("恢复失败" in m for m in msgs), msgs
