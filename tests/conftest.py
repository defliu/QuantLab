# coding=utf-8
"""pytest 全局配置：把仓库根加入 sys.path，保证 `data.*` / `factors.*` 可导入。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

def pytest_collection_modifyitems(config, items):
    """缺 lightgbm 的环境里，带 lightgbm 标记的测试显式跳过（CI 隔离，不因缺库红一片）。"""
    import importlib.util

    if importlib.util.find_spec("lightgbm") is not None:
        return
    skip_lgb = pytest.mark.skip(reason="lightgbm 未安装：依赖 lightgbm 的测试显式跳过")
    for item in items:
        if item.get_closest_marker("lightgbm") is not None:
            item.add_marker(skip_lgb)
