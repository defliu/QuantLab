# coding: utf-8
"""门禁事件追加式历史（T-20261203-003 / Work W22）。

背景
----
`model_panel_binding.json` 的 `gate_rejected` 字段是**原地覆盖**写：每次门禁拒绝
或 promote 都把上一次的痕迹抹掉。2026-12-02 18:07:59 一次 `git reset --hard`
（reflog `144a3fc reset: moving to ORIG_HEAD`）把这个运行态文件连同 11-09~11-30
四次周更写入的 gate_rejected 一起回滚到 11-08 提交 `bb7c498` 那一版，导致 B2
长期显示「上次门禁拒绝 2026-11-02」—— 不是门禁坏了，是历史被 git 抹掉了。

本模块提供**只追加**的门禁历史 `data/schedules/gate_history.jsonl`：
每次门禁拒绝、每次 promote 成功各追加一行 JSON，永不覆盖、永不重写。
`data/schedules/` 已在 `.gitignore:91-92` 覆盖，git 动不到它。

设计约束
--------
- 写失败只告警，绝不阻断调度链（沿用 run_scheduled.ps1 既有 fail-soft 风格）。
- 读取时容忍坏行：截断的最后一行 / 手改坏的行直接跳过，不影响判定。
- 面板日期解析失败返回 None，不抛异常（面板正在被别的进程重写时可能读不到）。
- 本模块不删、不改、不 truncate 任何已有内容；`append` 是唯一写入口。

用法
----
    # PowerShell 侧（避免命令行引号地狱，整条记录走 base64）
    python scripts/gate_history.py append --b64 <base64-utf8-json>

    # 直接传 JSON（测试 / 手工补录）
    python scripts/gate_history.py append --json '{"event":"gate_rejected",...}'

    # 看最后 N 条
    python scripts/gate_history.py tail --n 5

    # 校验文件可解析性（坏行会报出来但不改文件）
    python scripts/gate_history.py check
"""
from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import sys

# ---- 路径 ----
_HERE = os.path.dirname(os.path.abspath(__file__))
P16_DIR = os.path.join(_HERE, os.pardir, "projects", "Project_16_LightGBM股票大师")
P16_DIR = os.path.normpath(P16_DIR)

#: 门禁历史默认落盘位置。`data/schedules/` 已被 .gitignore 覆盖。
HISTORY_PATH = os.path.join(P16_DIR, "data", "schedules", "gate_history.jsonl")

#: 面板文件（用于记录「拒绝那一刻面板停在哪天」）。
PANEL_PATH = os.path.join(P16_DIR, "data", "feature_panel_v3.parquet")

#: V1.3 链的门禁层标识；`g2` 属独立链，判定时不得混入（否则 G2 promote 会
#: 掩盖 V1.3 的链断）。verify_model_panel_sync.py 依赖此常量。
V13_LAYERS = ("strategy", "model", "v13", "promote")

EVENT_REJECT = "gate_rejected"
EVENT_PROMOTE = "promote"

#: 拒绝记录必须带的字段（缺任一项视为不完整记录，读取时降级）。
REQUIRED_REJECT_FIELDS = ("at", "layer", "candidate", "reason", "next_retrain",
                          "panel_max_date_at_reject")


# ---------------------------------------------------------------------------
# 面板日期
# ---------------------------------------------------------------------------
def panel_max_date(panel_path: str | None = None) -> str | None:
    """读面板最大交易日，返回 ``YYYY-MM-DD``；任何异常都返回 None。

    只在门禁拒绝 / promote 时调用（每周一次），读单列 trade_date 约 1 秒。
    """
    path = panel_path or PANEL_PATH
    if not os.path.exists(path):
        return None
    try:
        import pandas as pd

        df = pd.read_parquet(path, columns=["trade_date"])
        if df.empty:
            return None
        return pd.to_datetime(df["trade_date"]).max().strftime("%Y-%m-%d")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 记录构造
# ---------------------------------------------------------------------------
def now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def build_reject_record(layer: str, candidate: str, reason: str,
                        next_retrain: str, at: str | None = None,
                        panel_date: str | None = None) -> dict:
    """构造一条门禁拒绝记录。

    `panel_max_date_at_reject` 记录的是「拒绝那一刻生产面板停在哪天」，
    用来回答「那次拒绝时模型吃的是多旧的数据」—— 这个值随时间不会变，
    与 binding 里会随 promote 变化的 panel_date_at_promote 是两个概念。
    """
    return {
        "at": at or now_str(),
        "event": EVENT_REJECT,
        "layer": str(layer or "unknown"),
        "candidate": str(candidate or ""),
        "reason": str(reason or ""),
        "next_retrain": str(next_retrain or ""),
        "panel_max_date_at_reject": (panel_date if panel_date is not None
                                     else panel_max_date()),
    }


def build_promote_record(candidate: str, layer: str = "promote",
                         at: str | None = None,
                         panel_date: str | None = None,
                         note: str = "") -> dict:
    """构造一条 promote 成功记录。"""
    rec = {
        "at": at or now_str(),
        "event": EVENT_PROMOTE,
        "layer": str(layer or "promote"),
        "candidate": str(candidate or ""),
        "panel_date": (panel_date if panel_date is not None
                       else panel_max_date()),
    }
    if note:
        rec["note"] = str(note)
    return rec


# ---------------------------------------------------------------------------
# 追加（唯一写入口）
# ---------------------------------------------------------------------------
def append_record(rec: dict, path: str | None = None) -> str:
    """把一条记录追加到 jsonl 末尾。返回实际写入路径。

    只追加，永不重写：即使文件已存在、即使文件尾部没有换行，也只补一个换行
    再追加，绝不动已有字节。
    """
    target = path or HISTORY_PATH
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)

    line = json.dumps(rec, ensure_ascii=False, sort_keys=False)

    # 若已有内容且末尾缺换行，先补一个换行，避免两条记录粘成一行。
    need_nl = False
    if os.path.exists(target) and os.path.getsize(target) > 0:
        with open(target, "rb") as f:
            f.seek(-1, os.SEEK_END)
            need_nl = f.read(1) != b"\n"

    with open(target, "a", encoding="utf-8", newline="\n") as f:
        if need_nl:
            f.write("\n")
        f.write(line + "\n")
    return target


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------
def read_records(path: str | None = None) -> list[dict]:
    """读全部可解析记录（按文件顺序，最早在前）。坏行静默跳过。"""
    target = path or HISTORY_PATH
    if not os.path.exists(target):
        return []
    out: list[dict] = []
    with open(target, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    return out


def parse_at(rec: dict) -> datetime.datetime | None:
    """解析记录的 at 字段，支持 ``%Y-%m-%d %H:%M:%S`` 与 ``%Y-%m-%d``。"""
    raw = str(rec.get("at") or "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def is_v13_record(rec: dict) -> bool:
    """该记录是否属于 V1.3 链（G2 独立链的记录不参与 V1.3 判定）。"""
    return str(rec.get("layer") or "").lower() in V13_LAYERS


def last_record(records: list[dict], only_v13: bool = True) -> dict | None:
    """取最后一条可解析 at 的记录。"""
    for rec in reversed(records or []):
        if only_v13 and not is_v13_record(rec):
            continue
        if parse_at(rec) is None:
            continue
        return rec
    return None


def count_bad_lines(path: str | None = None) -> int:
    """坏行计数（只读，用于 check 子命令）。"""
    target = path or HISTORY_PATH
    if not os.path.exists(target):
        return 0
    bad = 0
    with open(target, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                if not isinstance(json.loads(raw), dict):
                    bad += 1
            except ValueError:
                bad += 1
    return bad


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _decode_b64(s: str) -> str:
    return base64.b64decode(s.encode("ascii")).decode("utf-8")


def _load_record_from_args(args) -> dict:
    if args.b64:
        raw = _decode_b64(args.b64)
    elif args.json:
        raw = args.json
    elif args.from_file:
        with open(args.from_file, "r", encoding="utf-8-sig") as f:
            raw = f.read()
    else:
        raise SystemExit("需要 --b64 / --json / --from-file 之一")
    rec = json.loads(raw)
    if not isinstance(rec, dict):
        raise SystemExit("记录必须是 JSON 对象")
    return rec


def enrich(rec: dict) -> dict:
    """补齐调用方没给的可推导字段（面板日期）。

    PowerShell 侧不装 pandas、也不想为一条日志多起一次解释器，所以
    `panel_max_date_at_reject` / `panel_date` 由这里补。已有值不覆盖
    （调用方显式给了就以调用方为准，便于测试与补录）。
    """
    ev = str(rec.get("event") or "")
    if ev == EVENT_REJECT:
        if not rec.get("panel_max_date_at_reject"):
            rec["panel_max_date_at_reject"] = panel_max_date()
    elif ev == EVENT_PROMOTE:
        if not rec.get("panel_date"):
            rec["panel_date"] = panel_max_date()
    if not rec.get("at"):
        rec["at"] = now_str()
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="门禁事件追加式历史")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("append", help="追加一条记录")
    a.add_argument("--b64", help="base64(UTF-8 JSON)，PowerShell 侧用这个")
    a.add_argument("--json", help="直接传 JSON 字符串")
    a.add_argument("--from-file", help="从文件读 JSON")
    a.add_argument("--path", default=None, help="覆盖 jsonl 路径")

    t = sub.add_parser("tail", help="打印最后 N 条")
    t.add_argument("--n", type=int, default=5)
    t.add_argument("--path", default=None)
    t.add_argument("--all-layers", action="store_true", help="含 G2 链记录")

    c = sub.add_parser("check", help="只读校验")
    c.add_argument("--path", default=None)

    args = ap.parse_args(argv)

    if args.cmd == "append":
        try:
            rec = enrich(_load_record_from_args(args))
        except SystemExit:
            raise
        except Exception as exc:  # noqa: BLE001 - base64 / JSON 解码失败要给非 0 退出码
            print(f"!! 解析门禁历史记录失败: {exc}", file=sys.stderr)
            return 1
        try:
            p = append_record(rec, args.path)
        except Exception as exc:  # noqa: BLE001 - 调用方（PS）负责告警不阻断
            print(f"!! 追加门禁历史失败: {exc}", file=sys.stderr)
            return 1
        print(f"OK 已追加 -> {p} | event={rec.get('event')} layer={rec.get('layer')}")
        return 0

    if args.cmd == "tail":
        recs = read_records(args.path)
        if not args.all_layers:
            recs = [r for r in recs if is_v13_record(r)]
        for rec in recs[-max(1, args.n):]:
            print(json.dumps(rec, ensure_ascii=False))
        return 0

    if args.cmd == "check":
        target = args.path or HISTORY_PATH
        recs = read_records(target)
        bad = count_bad_lines(target)
        print(f"路径: {target}")
        print(f"存在: {os.path.exists(target)}")
        print(f"可解析记录: {len(recs)} | 坏行: {bad}")
        last = last_record(recs, only_v13=False)
        if last:
            print("最后一条: " + json.dumps(last, ensure_ascii=False))
        return 0 if bad == 0 else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
