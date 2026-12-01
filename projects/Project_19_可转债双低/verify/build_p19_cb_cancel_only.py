# -*- coding: utf-8 -*-
"""构建 P19 仅撤单探针（复用订单探针构建器的全部校验口径）。

用法：
  python projects/Project_19_可转债双低/verify/build_p19_cb_cancel_only.py
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from build_p19_cb_order_probe import build  # noqa: E402

SRC = os.path.join(HERE, "p19_cb_cancel_only_src.py")
OUT = os.path.join(HERE, "build", "strategy_p19_cb_cancel_only.py")


def main() -> int:
    result = build(SRC, OUT)
    print("[build][cancel-only] OK path=%s BUILD_TAG=%s bytes=%d lines=%d"
          % (result["path"], result["build_tag"], result["bytes"], result["lines"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
