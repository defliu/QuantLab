# -*- coding: utf-8 -*-
r"""从 QMT FormulaOutput 日志抽取 P19 转债验证单证据（只读，不改原日志）。

QMT 日志把一次 print 批次挤在同一个 reqid 头下面：头行带时间戳和模型路径，
后续行是纯输出。本脚本按批次还原，只保留：
  * 模型 = --model 指定文件；
  * 批次内容含 "[P19CB]"；
  * 且位于 "--build-tag 首条 INIT" 之后（避免混入旧版构建）。

用法：
  python collect_probe_evidence.py ^
    --log "D:\QMT交易端模拟\userdata\log\XtClient_FormulaOutput_20261201.log" ^
    --build-tag 20261201-025629 ^
    --out "projects/Project_19_可转债双低/verify/evidence/qmt_cb_order_probe_20261201.txt"
"""
from __future__ import annotations

import argparse
import os
import re
from datetime import datetime

HEADER_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) "
    r"\[[A-Z]+\] \[0x[0-9a-fA-F]+\] reqid = (.*?)(?:, output = ?(.*))?$"
)
MARK = "[P19CB]"


def batches(lines):
    """把日志还原成 [(header_line, reqid, body_lines, start_index)]。"""
    out = []
    current = None
    for index, line in enumerate(lines):
        match = HEADER_RE.match(line)
        if match:
            current = {
                "header": line,
                "time": match.group(1),
                "reqid": match.group(2),
                "body": [match.group(3) or ""],
                "start": index,
            }
            out.append(current)
        elif current is not None:
            current["body"].append(line)
    return out


def _read_lines(path: str):
    """逐行解码：QMT 头部路径实测为 UTF-8，策略输出可能为 GBK/ASCII。

    混排日志按行尝试 UTF-8，失败再按 GBK 替换解码，避免整文件单一编码
    把中文路径解成乱码。
    """
    with open(path, "rb") as handle:
        raw_lines = handle.read().splitlines()
    out = []
    for raw in raw_lines:
        try:
            out.append(raw.decode("utf-8"))
        except UnicodeDecodeError:
            out.append(raw.decode("gbk", errors="replace"))
    return out


def collect(path: str, build_tag: str, model: str):
    lines = _read_lines(path)
    found = batches(lines)
    marker = "%s INIT BUILD_TAG=%s" % (MARK, build_tag)
    start = None
    for index, batch in enumerate(found):
        if model not in batch["reqid"]:
            continue
        text = "\n".join(batch["body"])
        if marker in text:
            start = index
            break
    if start is None:
        raise SystemExit("[collect] 未找到 %s（model=%s）" % (marker, model))
    picked = []
    for batch in found[start:]:
        if model in batch["reqid"] and MARK in "\n".join(batch["body"]):
            picked.append(batch)
    return lines, picked


def render(path: str, build_tag: str, model: str, picked) -> str:
    stat = os.stat(path)
    mtime = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    header = [
        "# P19 QMT 可转债验证单 - FormulaOutput 证据",
        "客户端: D:\\QMT交易端模拟 (账号 70180771)",
        "策略槽位: %s" % model,
        "BUILD_TAG: %s" % build_tag,
        "日志: %s" % path,
        "日志大小: %d bytes" % stat.st_size,
        "日志 mtime: %s" % mtime,
        "采集时间: %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "采集口径: 只保留该 BUILD_TAG 首条 INIT 之后、模型命中且含 [P19CB] 的批次；原文未改写",
        "批次数量: %d" % len(picked),
        "-" * 72,
        "",
    ]
    body = []
    for batch in picked:
        body.append(batch["header"])
        body.extend(batch["body"])
        body.append("")
    return "\n".join(header + body) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="抽取 P19 QMT 转债验证单日志证据")
    parser.add_argument("--log", required=True)
    parser.add_argument("--build-tag", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--model", default="STRATEGY_P16_G2_EXEC_SBX.py")
    args = parser.parse_args(argv)
    _, picked = collect(args.log, args.build_tag, args.model)
    text = render(args.log, args.build_tag, args.model, picked)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print("[collect] batches=%d lines=%d -> %s"
          % (len(picked), text.count("\n"), args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
