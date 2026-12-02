# coding=utf-8
"""P16 promote 门禁日期口径回归（2026-12-03）。

背景：train_optuna.py 自 2026-10-19 起在训练前剔除无标签行，optuna_report.json
的 panel_max_date 记录「最后一个有标签交易日」；auto_promote.py G6 原先与面板原始
最大日比较，周一晚重训恒差 1 天（10-26 实证：报告 2026-10-22 vs 面板 2026-10-23），
G6 永久 FAIL。本测试锁定：G6 口径统一为「可训练末日」，无 label 列旧面板回退原始
最大日；nightly_check B2 说明优先取 !! 明细行，不再只剩「校验结果: 不一致」。

全部使用合成 parquet + tmp_path，不读运行态、不写运行目录。
"""
import importlib.util
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")

pytest.importorskip("pyarrow")


def _load(name, path):
    d = os.path.dirname(path)
    if d not in sys.path:
        sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def ap():
    return _load("auto_promote_g6", os.path.join(P16, "auto_promote.py"))


@pytest.fixture(scope="module")
def nc():
    return _load("nightly_check_b2", os.path.join(P16, "scripts", "nightly_check.py"))


def _panel(tmp_path, rows, columns):
    df = pd.DataFrame(rows, columns=columns)
    p = tmp_path / "panel.parquet"
    df.to_parquet(p, index=False)
    return str(p)


# ---------------------------------------------------------------------------
# auto_promote.panel_trainable_max_date：G6 两侧统一用「可训练末日」
# ---------------------------------------------------------------------------
def test_trainable_date_ignores_unlabeled_tail(ap, tmp_path):
    """末日无标签（周一晚重训常态）→ 取上一个有标签交易日，而非面板原始最大日。"""
    p = _panel(tmp_path,
               [["2026-10-22", 1.0], ["2026-10-23", None]],
               ["trade_date", "label"])
    assert ap.panel_trainable_max_date(p) == "2026-10-22"


def test_trainable_date_all_labeled(ap, tmp_path):
    p = _panel(tmp_path,
               [["2026-09-18", 1.0], ["2026-09-21", 0.0]],
               ["trade_date", "label"])
    assert ap.panel_trainable_max_date(p) == "2026-09-21"


def test_trainable_date_legacy_panel_without_label(ap, tmp_path):
    """旧面板无 label 列 → 回退原始最大日（兼容旧产物）。"""
    p = _panel(tmp_path, [["2026-10-22"], ["2026-10-23"]], ["trade_date"])
    assert ap.panel_trainable_max_date(p) == "2026-10-23"


def test_trainable_date_all_label_missing_falls_back_to_raw(ap, tmp_path):
    """label 列全空（异常盘）→ 回退原始最大日，不返回 None。"""
    p = _panel(tmp_path,
               [["2026-10-22", None], ["2026-10-23", None]],
               ["trade_date", "label"])
    assert ap.panel_trainable_max_date(p) == "2026-10-23"


def test_trainable_date_missing_panel(ap, tmp_path):
    assert ap.panel_trainable_max_date(str(tmp_path / "nope.parquet")) is None


# ---------------------------------------------------------------------------
# nightly_check.pick_detail_line：B2 说明取信息量最大的一行
# ---------------------------------------------------------------------------
def test_b2_detail_prefers_explicit_line(nc):
    out = (
        "当前: 面板最新日 2026-12-02 | 正式模型树数 4151 | mtime 2026-09-14 17:44:05\n"
        "绑定: 面板最新日 2026-09-14 | 正式模型树数 4151 | promote_time 20260914_174407\n"
        "!! 面板最新日 2026-12-02 比绑定 2026-09-14 超前 79 天(>7) —— "
        "已过期望重训日 2026-11-09 仍无新 promote\n"
        "校验结果: 不一致 (exit=1)\n"
    )
    picked = nc.pick_detail_line(out)
    assert picked.startswith("!!")
    assert "超前 79 天" in picked


def test_b2_detail_warn_then_fallbacks(nc):
    warn_out = "当前: ...\nWARN: 门禁拒绝后的设计内等待 —— ...\n校验结果: WARN\n"
    assert nc.pick_detail_line(warn_out).startswith("WARN")
    assert nc.pick_detail_line("") == ""
    assert nc.pick_detail_line("only-line") == "only-line"
