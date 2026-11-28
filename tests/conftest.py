# coding=utf-8
"""pytest 全局配置：把仓库根加入 sys.path，保证 `data.*` / `factors.*` 可导入。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
