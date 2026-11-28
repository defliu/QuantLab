# coding=utf-8
"""最小冒烟套件：秒级、无网络、不写运行态。"""
import importlib
import os
import py_compile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

pytestmark = pytest.mark.smoke


def test_repo_layout():
    for rel in ("AGENTS.md", "全局控制台.md", "data/feed.py", "factors/base.py",
                "broker/qmt_order.py", "requirements.txt"):
        path = os.path.join(ROOT, rel)
        assert os.path.isfile(path), rel
        assert os.path.getsize(path) > 0, rel


def test_core_modules_import():
    for mod in ("data.feed", "factors.base", "broker.qmt_order"):
        importlib.import_module(mod)


def test_factor_base_contract():
    from factors.base import FactorBase

    class Dummy(FactorBase):
        def compute(self, panel, fin_ffill, **kwargs):
            return panel

    d = Dummy("dummy", "smoke", "smoke factor")
    assert d.name == "dummy"
    assert d.category == "smoke"
    assert d.compute({"x": 1}, None) == {"x": 1}

    with pytest.raises(TypeError):
        FactorBase("abstract", "smoke")


def test_gitignore_keeps_docs_reports_exception():
    text = open(os.path.join(ROOT, ".gitignore"), "r", encoding="utf-8").read()
    assert "reports/" in text
    assert "!docs/reports/" in text


def test_p16_builder_sources_compile(tmp_path):
    p16 = os.path.join(ROOT, "projects", "Project_16_LightGBM股票大师")
    for name in ("build_p16_g2_exec.py", "build_p16_g2_selfcontained.py",
                 "build_p16_v13_risk.py", "build_p16_ens_selfcontained.py"):
        src = os.path.join(p16, name)
        assert os.path.isfile(src), name
        py_compile.compile(src, cfile=str(tmp_path / (name + "c")), doraise=True)
