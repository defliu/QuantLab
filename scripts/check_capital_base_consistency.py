# coding: utf-8
"""G2 预算基数三处一致性守卫（只读, 2026-11-15 立, T-20261115-002）。

背景（诚哥 2026-11-15 拍板方案 A 第一批）：
  10-29 拍板「旧桥账归档、新账号 10 万重新起算」时只改了执行壳 CAPITAL_BASE
  与分配表，漏了唯一决定仓位的计划层 g2_strategy_capital.json，形成
  「计划层 93501 / 执行壳 100000 / 分配表 100000」三层三个口径。
  本检查器把「三处必须相等」变成可反复运行的机器校验，防止再次漂移。

三处（全部只读）：
  S1 分配表仓库权威副本  config/capital_allocation.yaml 的 g2_bridge.capital_base
  S2 分配表池副本        D:/QMT_POOL/config/capital_allocation.yaml（校验器实际读取件）
  S3 计划层预算基数      D:/QMT_POOL/g2_bridge/g2_strategy_capital.json 的 capital
  S4 执行壳护栏          build/strategy_p16_g2_exec.py 的 CAPITAL_BASE（主号 67014907）
  S5 运行态              results/qmt_nightly/latest.json（信息项，不参与一致性判定）

口径：
  * 只比对 g2_bridge 这一路的 capital_base；沙箱 g2_exec_sandbox 是 2 万灰度，
    故意不同，不纳入比对。
  * yaml 不引入第三方依赖：用行级解析取 `g2_bridge` 段内的 capital_base。
  * build 产物是 GBK 编码，按 gbk 读取（errors=replace），只取常量不执行。
  * 只读：绝不改任何文件、不下单、不推飞书。

退出码：0=四处全部一致；1=不一致（FAIL-LOUD，仅报告）；2=脚本自身无法完成。
"""
import argparse
import json
import os
import re
import sys

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DEFAULT = r"D:\QuantLab"
POOL_DEFAULT = r"D:\QMT_POOL"
EXPECTED = 100000.0

RE_KEY = re.compile(r"^\s*-\s*key:\s*(\S+)")
RE_BASE = re.compile(r"^\s*capital_base:\s*([0-9]+(?:\.[0-9]+)?)")
RE_CAP_CONST = re.compile(r"^CAPITAL_BASE\s*=\s*([0-9]+(?:\.[0-9]+)?)", re.M)


def _norm(p):
    return os.path.normpath(p).rstrip("\\/") or os.path.normpath(p)


def yaml_g2_base(path):
    """行级解析：返回 (值, 说明)。只取 key: g2_bridge 段内的 capital_base。"""
    if not os.path.isfile(path):
        return None, "文件不存在: %s" % path
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    in_seg = False
    for ln in lines:
        m = RE_KEY.match(ln)
        if m:
            in_seg = (m.group(1) == "g2_bridge")
            continue
        if in_seg:
            b = RE_BASE.match(ln)
            if b:
                return float(b.group(1)), "yaml:g2_bridge.capital_base"
    return None, "未找到 g2_bridge 段的 capital_base"


def json_capital(path):
    if not os.path.isfile(path):
        return None, "文件不存在: %s" % path
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        if "capital" not in d:
            return None, "缺少 capital 字段"
        return float(d["capital"]), "json:capital"
    except Exception as exc:
        return None, "读取失败: %s" % exc


def gbk_capital_base(path):
    if not os.path.isfile(path):
        return None, "文件不存在: %s" % path
    try:
        with open(path, "r", encoding="gbk", errors="replace") as f:
            m = RE_CAP_CONST.search(f.read())
        if not m:
            return None, "未找到 CAPITAL_BASE 常量"
        return float(m.group(1)), "gbk:CAPITAL_BASE"
    except Exception as exc:
        return None, "读取失败: %s" % exc


def scan(root, pool):
    p16 = os.path.join(root, "projects", "Project_16_LightGBM股票大师")
    checks = [
        ("S1 分配表(仓库权威)", yaml_g2_base(os.path.join(root, "config", "capital_allocation.yaml"))),
        ("S2 分配表(池副本)", yaml_g2_base(os.path.join(pool, "config", "capital_allocation.yaml"))),
        ("S3 计划层预算基数", json_capital(os.path.join(pool, "g2_bridge", "g2_strategy_capital.json"))),
        ("S4 执行壳护栏(主号)", gbk_capital_base(os.path.join(p16, "build", "strategy_p16_g2_exec.py"))),
    ]
    items, alerts = [], []
    for name, (val, basis) in checks:
        ok = (val is not None and abs(val - EXPECTED) < 1e-6)
        items.append(dict(name=name, value=val, basis=basis, ok=ok))
        if not ok:
            alerts.append(dict(name=name, detail="%s → %s（期望 %.0f）" % (name, basis, EXPECTED)))
    # S5 信息项：夜间闭环判据（不参与一致性）
    latest = os.path.join(p16, "results", "qmt_nightly", "latest.json")
    running = None
    if os.path.isfile(latest):
        try:
            with open(latest, "r", encoding="utf-8") as f:
                j = json.load(f)
            running = dict(stamp=j.get("stamp"), result=(j.get("deploy") or {}).get("result"),
                           tag=(j.get("deploy") or {}).get("tag"))
        except Exception:
            running = "读取失败"
    vals = [i["value"] for i in items if i["value"] is not None]
    return dict(root=_norm(root), pool=_norm(pool), expected=EXPECTED,
                items=items, alerts=alerts, distinct=sorted(set(vals)),
                running=running, clean=len(alerts) == 0)


def render(r):
    out = ["# G2 预算基数一致性检查", "",
           "- 期望值: **%.0f**（g2_bridge 固定预算基数 capital_base，非净值）" % r["expected"],
           "- 结论: **%s**；检出不同值 %s" %
           ("PASS 四处一致" if r["clean"] else "FAIL-LOUD 不一致（仅报告，未改任何文件）",
            json.dumps(r["distinct"], ensure_ascii=False)), ""]
    out.append("| 来源 | 值 | 依据 | 判定 |")
    out.append("|---|---|---|---|")
    for i in r["items"]:
        out.append("| %s | %s | %s | %s |" %
                   (i["name"], "-" if i["value"] is None else i["value"],
                    i["basis"], "OK" if i["ok"] else "MISMATCH"))
    out += ["", "## 告警", ""]
    if r["alerts"]:
        for a in r["alerts"]:
            out.append("- %s" % a["detail"])
    else:
        out.append("无。")
    out += ["", "## 运行态（信息项，不参与一致性）", "",
            "- latest.json: `%s`" % json.dumps(r["running"], ensure_ascii=False), "",
            "> AGENTS §8：计划层与执行层必须共用同一套资金占用校验；三处不等即口径分裂。",
            "> 本脚本只读：未修改任何被检查文件、未下单、未推飞书。", ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="G2 预算基数一致性检查（只读）")
    ap.add_argument("--root", default=ROOT_DEFAULT)
    ap.add_argument("--pool", default=POOL_DEFAULT)
    ap.add_argument("--json", action="store_true", dest="as_json")
    ap.add_argument("--out", default=None, help="显式指定才落报告")
    a = ap.parse_args(argv)
    root, pool = _norm(a.root), _norm(a.pool)
    if not os.path.isdir(root):
        print("[ERROR] --root 不存在: %s" % root, file=sys.stderr)
        return 2
    try:
        r = scan(root, pool)
    except Exception as exc:
        print("[ERROR] 扫描失败: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    if a.as_json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(render(r), end="")
    if a.out:
        try:
            with open(a.out, "w", encoding="utf-8") as f:
                f.write(render(r))
        except OSError as exc:
            print("[ERROR] 报告写入失败: %s" % exc, file=sys.stderr)
            return 2
    return 0 if r["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
