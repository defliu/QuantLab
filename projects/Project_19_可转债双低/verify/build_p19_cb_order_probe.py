# -*- coding: utf-8 -*-
"""构建 P19 QMT 转债委托验证单：UTF-8 源码 -> GBK 单文件产物。

校验（任一失败即非零退出）：
  * 产物首行 `# coding=gbk`、GBK 可解码、无 BOM
  * Python 3.12 语法（ast.parse feature_version=(3, 12)）
  * BUILD_TAG 恰好 1 处且为 `YYYYmmdd-HHMMSS`
  * 不含 pandas / numpy 导入
  * 下单只走 passorder；撤单只走 can_cancel_order + cancel；不含 C.passorder
  * 时间优先 QMT 行情时间（get_current_time / get_tick_timetag /
    get_bar_timetag，timetag 按秒/毫秒归一），禁用 datetime.now()；
    仅在前述接口全部不可用时用 time.localtime() 兜底，且必须打印
    CLOCK_SRC=local 留痕（沙箱一次性委托探针，不用于生产策略）

用法：
  python projects/Project_19_可转债双低/verify/build_p19_cb_order_probe.py
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SRC = os.path.join(HERE, "p19_cb_order_probe_src.py")
DEFAULT_OUT = os.path.join(HERE, "build", "strategy_p19_cb_order_probe.py")
TAG_PATTERN = re.compile(r"^\d{8}-\d{6}$")


def fail(message: str) -> "NoReturn":
    print("[build][FAIL] %s" % message, file=sys.stderr)
    raise SystemExit(1)


def build(src: str, out: str, tag: str | None = None) -> dict:
    if not os.path.exists(src):
        fail("源码不存在: %s" % src)
    with open(src, "r", encoding="utf-8") as handle:
        text = handle.read()
    if "__BUILD_TAG__" not in text:
        fail("源码缺少 __BUILD_TAG__ 占位符")
    tag = tag or datetime.now().strftime("%Y%m%d-%H%M%S")
    if not TAG_PATTERN.match(tag):
        fail("BUILD_TAG 格式不符: %s" % tag)
    body = text.replace("__BUILD_TAG__", tag)
    lines = body.splitlines()
    if lines and lines[0].startswith("# -*- coding"):
        lines = lines[1:]
    product = "# coding=gbk\n" + "\n".join(lines).rstrip() + "\n"

    try:
        encoded = product.encode("gbk")
    except UnicodeEncodeError as exc:
        fail("产物含 GBK 不可编码字符: %s" % exc)
    if encoded.startswith(b"\xef\xbb\xbf"):
        fail("产物带 UTF-8 BOM")
    if not product.startswith("# coding=gbk\n"):
        fail("产物首行不是 # coding=gbk")
    if len(re.findall(r"^BUILD_TAG = ", product, flags=re.M)) != 1:
        fail("BUILD_TAG 定义不是恰好 1 处")

    try:
        ast.parse(product, filename=out, feature_version=(3, 12))
    except SyntaxError as exc:
        fail("Python 3.12 语法校验失败: %s" % exc)

    lowered = product.lower()
    for banned in ("import pandas", "import numpy", "from pandas", "from numpy"):
        if banned in lowered:
            fail("产物不得依赖 %s" % banned)
    if "c.passorder" in lowered:
        fail("产物不得使用 C.passorder（passorder 是全局函数）")
    if "datetime.now(" in lowered:
        fail("产物不得用 datetime.now()")
    if "CLOCK_SRC=" not in product:
        fail("产物缺少时钟来源留痕（CLOCK_SRC）")
    if lowered.count("time.localtime(") > 2:
        fail("time.localtime 只允许用于 timetag 解析与兜底")
    for required in ("passorder(", "can_cancel_order(", "cancel(", "get_trade_detail_data("):
        if required not in product:
            fail("产物缺少必需调用: %s" % required)
    if "get_current_time" not in product and "get_tick_timetag" not in product:
        fail("产物必须用 QMT 行情时间（get_current_time/get_tick_timetag）做时间闸")

    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as handle:
        handle.write(encoded)
    return {"path": out, "build_tag": tag, "bytes": os.path.getsize(out),
            "lines": product.count("\n")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="build P19 QMT CB order probe")
    parser.add_argument("--src", default=DEFAULT_SRC)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--tag", default="")
    args = parser.parse_args(argv)
    result = build(args.src, args.out, args.tag or None)
    print("[build] OK path=%s BUILD_TAG=%s bytes=%d lines=%d"
          % (result["path"], result["build_tag"], result["bytes"], result["lines"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
