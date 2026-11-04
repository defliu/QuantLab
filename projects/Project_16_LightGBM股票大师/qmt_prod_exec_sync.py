# coding=utf-8
"""主号 EXEC 双壳「盘上跟版 + 运行态 TAG 巡检」（2026-11-04 立，T-20261104-004 A1）。

**为什么要有这条腿**：夜间闭环 `qmt_nightly_deploy.ps1` 原本只构建/部署
`STRATEGY_P16_G2_SELFCONTAINED` 到沙箱，主号 live 的两个执行壳
`STRATEGY_P16_G2_EXEC` / `STRATEGY_P16_V13_EXEC` 完全不在闭环内。
2026-11-04 实测：仓库产物 121808 连主号盘上都没到，靠人工 `--no-restart`
落盘 + 20:54 客户端自重启才生效。本脚本补上「盘上自动跟版」。

**边界（硬约束，不放宽）**：
  1) **只落盘、绝不重启主号**。客户端重启会把运行模式重置回「模拟」，
     导致每天开盘前都要人工界面「停止 → 以实盘启动」，且打断当日证据链。
     加载交给既有的 20:54 自重启（2026-11-04 已验证它会自动读盘上产物）。
  2) 落盘复用 `qmt_autodeploy.py --no-restart`：含 GBK/首行/BUILD_TAG 校验、
     备份到客户端目录之外、以及**交易版路径硬护栏**（A7）。
  3) **只在盘上 TAG ≠ 仓库产物 TAG 时才落盘**，避免每晚无意义覆盖与备份堆积。
  4) 演练（-Rehearsal → --dry-run）只对比、不落盘、不推送。
  5) 结果单独落 `results/qmt_nightly/prod_exec_sync_<date>.json`，
     **不写 latest.json / 不改 deploy.result / 不参与 verdict**——
     夜间闭环 PASS 判据与 `qmt_nightly_retry.ps1` 补跑护栏完全不受影响。

巡检语义：落盘后 `check_running_tag.check_one()` 判 STALE 是**预期中间态**
（盘上已新、运行态仍旧，等 20:54 自重启加载），不是故障；此时推一张提醒卡
说明「明早界面重载后须以实盘启动」。运行态 OK 则不推卡（防刷屏）。

退出码：0 正常（IN_SYNC / SYNCED / STALE-预期）；3 有失败或触碰禁区。
"""
from __future__ import print_function

import argparse
import json
import os
import re
import subprocess
import sys
import time

try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except (AttributeError, ValueError):
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
AUTODEPLOY = os.path.join(HERE, "qmt_autodeploy.py")
PROD_QMT = r"D:\国金QMT交易端模拟"
PRODUCT_DIR = os.path.join(HERE, "build")
REPORT_DIR = os.path.join(HERE, "results", "qmt_nightly")

# (模型名, 仓库产物文件名, hub 路由) —— 顺序即落盘顺序
MODELS = [
    ("STRATEGY_P16_G2_EXEC", "strategy_p16_g2_exec.py", "/signal/g2"),
    ("STRATEGY_P16_V13_EXEC", "strategy_p16_v13_exec.py", "/signal/v13"),
]
TAG_RE = re.compile(r"""BUILD_TAG\s*=\s*["']([0-9A-Za-z._\-]+)["']""")


def log(msg):
    print("[PROD-SYNC] " + msg)
    sys.stdout.flush()


def product_tag(product_dir, filename):
    """仓库 build 产物的 BUILD_TAG + 字节数；读不到返回 (None, 原因)。"""
    p = os.path.join(product_dir, filename)
    if not os.path.isfile(p):
        return None, "仓库产物不存在: %s" % p, 0
    try:
        raw = open(p, "rb").read()
    except Exception as e:
        return None, "读取失败: %s" % str(e)[:80], 0
    m = TAG_RE.search(raw.decode("gbk", "replace"))
    if not m:
        return None, "仓库产物无 BUILD_TAG 字面量: %s" % p, len(raw)
    return m.group(1), "", len(raw)


def disk_tag(qmt_dir, model):
    """主号盘上产物的 BUILD_TAG。复用 check_running_tag 的口径（加密形态识别等）。"""
    try:
        sys.path.insert(0, HERE)
        import check_running_tag as CRT
        return CRT.disk_tag(qmt_dir, model)
    except Exception as e:
        # 兜底：独立实现，避免 check_running_tag 改动导致本脚本整体失效
        p = os.path.join(qmt_dir, "python", "%s.py" % model)
        if not os.path.isfile(p):
            return None, "盘上产物不存在: %s" % p
        try:
            m = TAG_RE.search(open(p, "rb").read().decode("gbk", "replace"))
        except Exception as ex:
            return None, "读取失败: %s" % str(ex)[:80]
        return (m.group(1), "") if m else (None, "盘上产物无 BUILD_TAG 字面量")


def is_forbidden(qmt_dir):
    """交易版真钱账户一律不碰（与 qmt_autodeploy.A7 同源，双重保险）。"""
    try:
        import qmt_autodeploy as AD
        return AD.is_forbidden_client(qmt_dir)
    except Exception:
        b = os.path.normcase(os.path.normpath(os.path.abspath(r"D:\国金证券QMT交易端")))
        a = os.path.normcase(os.path.normpath(os.path.abspath(qmt_dir))).rstrip(os.sep)
        return a == b or a.startswith(b + os.sep)


def deploy_no_restart(qmt_dir, model, product_path, dry_run):
    """调 qmt_autodeploy --no-restart 落盘（绝不重启）。返回 (rc, out)。"""
    cmd = [sys.executable, AUTODEPLOY,
           "--product", product_path, "--model", model,
           "--qmt-dir", qmt_dir, "--no-restart"]
    if dry_run:
        cmd.append("--dry-run")
    log("调用: %s" % " ".join(cmd[1:]))
    try:
        p = subprocess.run(cmd, cwd=HERE, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=180)
        out = (p.stdout or b"").decode("utf-8", "replace")
        return p.returncode, out
    except Exception as e:
        return 99, "调用异常: %r" % (e,)


def inspect_running(qmt_dir, model):
    """落盘后巡检运行态。返回 (status, disk, running, note)。"""
    try:
        sys.path.insert(0, HERE)
        import check_running_tag as CRT
        r = CRT.check_one(model, qmt_dir)
        return (r.get("status"), r.get("disk"), r.get("running"),
                r.get("note") or "")
    except Exception as e:
        return "UNKNOWN", None, None, "巡检异常: %r" % (e,)


def sync_models(qmt_dir=PROD_QMT, product_dir=PRODUCT_DIR, dry_run=False):
    """纯逻辑主体，路径可注入便于离线回归。返回结果 dict。

    **不推卡、不写报告**（IO 留给 main），便于测试零副作用。
    """
    if is_forbidden(qmt_dir):
        return {"result": "FORBIDDEN", "reason": "交易版路径一律不碰", "models": []}

    items = []
    for model, filename, route in MODELS:
        ptag, perr, psize = product_tag(product_dir, filename)
        dtag, derr = disk_tag(qmt_dir, model)
        row = {"model": model, "product": filename, "route": route,
               "repo_tag": ptag, "disk_tag": dtag, "product_bytes": psize,
               "action": "SKIP", "rc": None, "detail": ""}

        if ptag is None:
            row["action"] = "ERROR"
            row["detail"] = perr
            items.append(row)
            continue
        if dtag == ptag:
            row["action"] = "IN_SYNC"
            row["detail"] = "盘上已是 %s，无需落盘（不覆盖、不备份）" % ptag
            items.append(row)
            continue

        # 盘上落后/无 TAG ⇒ 落盘（--no-restart，绝不重启主号）
        product_path = os.path.join(product_dir, filename)
        rc, out = deploy_no_restart(qmt_dir, model, product_path, dry_run)
        row["rc"] = rc
        row["action"] = "WOULD_SYNC" if dry_run else ("SYNCED" if rc == 0 else "SYNC_FAILED")
        row["detail"] = ("盘上 %s → 仓库 %s；%s" %
                         (dtag or ("无/" + derr[:30]), ptag,
                          "演练只校验不落盘" if dry_run else
                          ("已落盘（未重启），20:54 自重启后生效" if rc == 0
                           else "落盘失败: " + out.strip().splitlines()[-1][:160])))
        items.append(row)

    # 运行态巡检：只在非演练、且至少有一个动作不是 ERROR/FORBIDDEN 时做
    running = []
    if not dry_run:
        for row in items:
            if row["action"] in ("IN_SYNC", "SYNCED"):
                st, dk, rk, note = inspect_running(qmt_dir, row["model"])
                running.append({"model": row["model"], "status": st,
                                "disk": dk, "running": rk, "note": note})

    failed = [r for r in items if r["action"] in ("ERROR", "SYNC_FAILED")]
    synced = [r for r in items if r["action"] == "SYNCED"]
    stale = [r for r in running if r["status"] == "STALE"]
    if failed:
        result = "FAIL"
    elif synced:
        result = "SYNCED"
    elif dry_run:
        result = "REHEARSAL"
    else:
        result = "IN_SYNC"
    return {"result": result, "qmt_dir": qmt_dir,
            "models": items, "running": running, "synced": len(synced),
            "failed": len(failed), "stale": [r["model"] for r in stale]}


def push_card(result, no_push):
    """仅在「有新落盘」或「运行态 STALE」时推一张提醒卡；当日去重防补跑刷屏。"""
    if result["result"] not in ("SYNCED", "FAIL") and not result.get("stale"):
        return False
    if no_push or result["result"] == "REHEARSAL":
        return False
    mark = os.path.join(HERE, "data", "schedules",
                        "prod_exec_sync_%s.mark" % time.strftime("%Y%m%d"))
    if os.path.exists(mark):
        log("当日已推过卡（%s），跳过防刷屏" % os.path.basename(mark))
        return False
    lines = ["[QMT 主号 EXEC 跟版] %s" % result["result"],
             "同步 %d / 失败 %d" % (result["synced"], result["failed"])]
    for r in result["models"]:
        lines.append("- %s %s %s→%s" % (r["model"], r["action"],
                                        r["disk_tag"] or "-", r["repo_tag"] or "-"))
    for r in result["running"]:
        if r["status"] == "STALE":
            lines.append("- %s 运行态 STALE（盘上 %s / 在跑 %s）：等 20:54 自重启加载" %
                         (r["model"], r["disk"], r["running"]))
    if result["result"] == "SYNCED" or result.get("stale"):
        lines.append("⚠ 明早开盘前须在界面「停止 → 以实盘启动」两壳（客户端重启会把运行模式重置回模拟）。")
    try:
        sys.path.insert(0, HERE)
        from qmt_bridge_client import notify_feishu
        ok = notify_feishu("\n".join(lines))
        log("飞书提醒: %s" % ("已发送" if ok else "发送失败"))
        if ok:
            d = os.path.dirname(mark)
            if not os.path.isdir(d):
                os.makedirs(d)
            with open(mark, "w", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
        return bool(ok)
    except Exception as e:
        log("[WARN] 推送异常（不影响主流程）: %r" % (e,))
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="主号 EXEC 双壳盘上跟版 + 运行态 TAG 巡检")
    ap.add_argument("--dry-run", action="store_true",
                    help="演练：只对比不落盘、不巡检、不推送")
    ap.add_argument("--no-push", action="store_true", help="不推飞书（调试）")
    args = ap.parse_args(argv)

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    log("开始 %s dry_run=%s" % (stamp, args.dry_run))
    res = sync_models(dry_run=args.dry_run)
    res["ts"] = stamp
    res["dry_run"] = bool(args.dry_run)
    for r in res["models"]:
        log("  %-26s %-12s %s" % (r["model"], r["action"], r["detail"]))
    for r in res.get("running", []):
        log("  运行态 %-26s %-12s disk=%s running=%s" %
            (r["model"], r["status"], r["disk"], r["running"]))

    if not args.dry_run:
        try:
            if not os.path.isdir(REPORT_DIR):
                os.makedirs(REPORT_DIR)
            out = os.path.join(REPORT_DIR,
                               "prod_exec_sync_%s.json" % time.strftime("%Y%m%d"))
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
            log("报告: %s" % out)
        except Exception as e:
            log("[WARN] 报告落盘失败: %r" % (e,))
    push_card(res, args.no_push)
    log("结论: %s（同步 %d / 失败 %d / STALE %d）" %
        (res["result"], res["synced"], res["failed"], len(res.get("stale", []))))
    return 3 if res["result"] in ("FAIL", "FORBIDDEN") else 0


if __name__ == "__main__":
    sys.exit(main())
