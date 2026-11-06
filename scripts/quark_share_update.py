# coding: utf-8
"""夸克网盘「供应商数据分享」每周更新检查（纯标准库，不依赖 LLM）。

背景（2026-11-06 重建）：
  原 TRAE 自动化「夸克行情数据分享每周更新检查」（周一 03:00）在 2026-09-23
  迁移时因「缺分享链接 + skill 未装到 WorkBuddy」被列为阻塞，之后一直没恢复。
  现按 AGENTS「关键动作压到 Windows 脚本层」重建为确定性脚本 + 计划任务
  Quant_QuarkShare_Update。

做三件事：
  1) 只读检测：分享「1.2parquet格式股票数据」五个子目录里最新的「xxx更新至YYYY.M.D」
     版本文件夹，取五类齐备的最大版本作为目标版本；
  2) 小文件（<= 50MB）自动「转存到网盘 行情数据/<子目录>/更新至<版本>/ + 下载到
     E:/temp/行情数据/1.2parquet格式股票数据/<子目录>/更新至<版本>/」；
  3) 大文件（> 50MB）只列清单——CLI 硬限制 52,428,800 字节（code 23018，2026-11-06
     实测仍在），必须用夸克网盘桌面客户端手动下载到同一路径。

安全边界（务必保持）：
  - 绝不调用 saveas-update / saveas --save-all：分享 1 当前积压 5 万+ 文件，
    整包转存会重演 2026-10-05 的 359GB 误转存事故；本脚本只对白名单小文件
    saveas --fid-list。
  - 不删网盘任何东西（CLI 无删除命令），旧版本目录只报告不处理。
  - 不自动跑 update_astock_from_e.py：版本不完整时合并会混版本；报告给出
    「齐备后执行」的下一步命令，合并仍由人工拍板。

用法：
  python quark_share_update.py              # 正式：检测 + 转存下载小文件 + 报告 + 推卡
  python quark_share_update.py --dry-run    # 只检测出报告，不转存/不下载/不建目录
  python quark_share_update.py --no-push    # 不推飞书
  python quark_share_update.py --no-share1  # 不检查分享1（省一次接口调用）

退出码：0 正常（含待手动大文件）；1 有失败项；2 前置不满足；3 脚本自身异常。
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import traceback

for _s in ("stdout", "stderr"):
    try:
        getattr(sys, _s).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

CLI = os.path.expanduser("~/.trae-cn/skills/quarkclouddrive/scripts/quark-drive.cjs")
SHARE_URL = "https://pan.quark.cn/s/f1732d2e8e2a"
SHARE_TITLE = "1.2parquet格式股票数据"
SHARE1_URL = "https://pan.quark.cn/s/c3a2365f2cac"

STATE_DIR = r"D:\QuantLab\data\quark_share_update"
STATE_FILE = os.path.join(STATE_DIR, "state.json")
E_BASE = r"E:\temp\行情数据\1.2parquet格式股票数据"
DRIVE_ROOT = "行情数据"

# 单文件下载上限（服务端硬限制，2026-11-06 实测 code 23018）
MAX_CLI_BYTES = 52428800

# D:/astock 更新管线消费的 14 个文件（来源：定时任务迁移配置明细 §三-12）
TARGETS = [
    ("1.parquet格式个股行情数据", ["stock_daily.parquet", "stock_basic_data.parquet"]),
    ("财务数据parquet格式（已清洗去重）", [
        "balancesheet.parquet", "cashflow.parquet", "dividend.parquet", "express.parquet",
        "fina_indicator.parquet", "forecast.parquet", "income.parquet", "share_change_event.parquet",
    ]),
    ("parquet格式打板专题数据", ["top_list.parquet", "ths_daily.parquet"]),
    ("parquet格式特色数据", ["report_rc_daily.parquet"]),
    ("parquet格式资金流向数据", ["moneyflow_ind_ths.parquet"]),
]

VERSION_RE = re.compile(r"^(?P<prefix>.*?)更新至(?P<y>\d{4})\.(?P<m>\d{1,2})\.(?P<d>\d{1,2})$")
SESSION_INPUT = "夸克网盘供应商数据分享每周更新检查：检测新版本、下载管线所需文件、大文件出手动清单"

PUSH_SCRIPT_DIR = r"D:\QuantLab\projects\Project_16_LightGBM股票大师"
PUSH_SCRIPT = os.path.join(PUSH_SCRIPT_DIR, "push_alert_card.py")


class CliError(Exception):
    pass


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def fmt_size(n):
    try:
        n = float(n)
    except Exception:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0


def run_cli(args, timeout=300):
    if not shutil.which("node"):
        raise CliError("PATH 中找不到 node")
    sid = "%d-%06x" % (int(time.time()), random.randint(0, 0xFFFFFF))
    cmd = ["node", CLI] + list(args) + ["--session-input", SESSION_INPUT, "--session-id", sid]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace", cwd=STATE_DIR)
    out = p.stdout or ""
    result = None
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("type") == "result":
            result = obj
    if result is None:
        raise CliError("CLI 无 result 行: %s | stderr=%s" % (" ".join(args[:2]), (p.stderr or "")[:300]))
    return result


def cli_ok(args, timeout=300):
    res = run_cli(args, timeout)
    if res.get("code") != 0:
        raise CliError("%s 失败 code=%s msg=%s" % (" ".join(args[:2]), res.get("code"), res.get("msg")))
    return res.get("data") or {}


def load_state():
    if not os.path.isfile(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def parse_version(name):
    m = VERSION_RE.match(name or "")
    if not m:
        return None
    return (int(m.group("y")), int(m.group("m")), int(m.group("d")))


def ver_text(v):
    return "%d.%d.%d" % v


def share_root_fid():
    data = cli_ok(["share-detail", "--url", SHARE_URL, "--page", "1", "--size", "50"])
    fid = data.get("first_fid")
    if not fid:
        files = data.get("files") or []
        fid = files[0].get("fid") if files else None
    if not fid:
        raise CliError("share-detail 未返回根目录 FID")
    return fid


def list_children(fid, max_pages=5):
    items = []
    for page in range(1, max_pages + 1):
        data = cli_ok(["share-detail", "--url", SHARE_URL, "--pdir-fid", fid,
                       "--page", str(page), "--size", "50"])
        files = data.get("files") or []
        items.extend(files)
        if len(files) < 50:
            break
    return items


def browse_children(pdir_fid, name=None):
    data = cli_ok(["browse", "--parent-fid", pdir_fid, "--page-size", "100"])
    files = data.get("file_list") or []
    if name is None:
        return files
    for f in files:
        if f.get("filename") == name:
            return f
    return None


def ensure_drive_folder(parts, state):
    cache = state.setdefault("drive_fids", {})
    parent = "0"
    for i in range(len(parts)):
        key = "/".join(parts[: i + 1])
        if key in cache:
            parent = cache[key]
            continue
        hit = browse_children(parent, parts[i])
        if hit:
            parent = hit.get("fid")
        else:
            data = cli_ok(["create-folder", "--dir-path", parts[i], "--parent-fid", parent])
            parent = data.get("fid")
            log("网盘目录已创建: %s" % key)
        if not parent:
            raise CliError("无法解析网盘目录 FID: %s" % key)
        cache[key] = parent
        save_state(state)
    return parent


def download_local(path, size):
    return os.path.isfile(path) and os.path.getsize(path) == size


def run(args):
    os.makedirs(STATE_DIR, exist_ok=True)
    state = load_state()
    report = []
    errors = []
    rows = []

    if not os.path.isfile(CLI):
        raise CliError("夸克 CLI 不存在: %s" % CLI)
    if not os.path.isdir(E_BASE):
        os.makedirs(E_BASE, exist_ok=True)
    free = shutil.disk_usage(E_BASE).free
    if free < 5 * 1024 ** 3:
        raise CliError("E 盘剩余空间不足 5GB（%.1f GB）" % (free / 1024.0 ** 3))

    root = share_root_fid()
    submap = {}
    for item in list_children(root):
        submap[item.get("filename")] = item.get("fid")

    latest = {}
    for sub, _files in TARGETS:
        fid = submap.get(sub)
        if not fid:
            raise CliError("分享中找不到子目录「%s」，实际有: %s" % (sub, " / ".join(sorted(submap))))
        vers = []
        for item in list_children(fid):
            v = parse_version(item.get("filename"))
            if v:
                vers.append((v, item.get("filename"), item.get("fid")))
        if not vers:
            raise CliError("子目录「%s」下没有「xxx更新至YYYY.M.D」版本文件夹" % sub)
        latest[sub] = max(vers, key=lambda x: x[0])

    target_v = min(v[0] for v in latest.values())
    target_name_by_sub = {}
    for sub, (v, name, fid) in latest.items():
        target_name_by_sub[sub] = name if v == target_v else None

    cur_text = ver_text(target_v)
    last_text = state.get("last_version")
    version_changed = (last_text != cur_text)

    report.append("# 夸克数据源更新检查 %s" % time.strftime("%Y-%m-%d %H:%M"))
    report.append("")
    report.append("- 分享：%s（%s）" % (SHARE_TITLE, SHARE_URL))
    report.append("- 目标版本：**更新至%s**（上次检查：%s）" % (cur_text, last_text or "无"))
    for sub in [t[0] for t in TARGETS]:
        v, name, _fid = latest[sub]
        flag = "" if v == target_v else "  ← 该子目录最新为 %s，本次不取" % ver_text(v)
        report.append("  - %s：%s%s" % (sub, name, flag))
    report.append("")

    if version_changed:
        log("检测到目标版本 更新至%s（上次 %s）" % (cur_text, last_text or "无"))
    else:
        log("版本未变（更新至%s），执行自愈检查" % cur_text)

    for sub, files in TARGETS:
        ver_name = target_name_by_sub[sub]
        local_dir = os.path.join(E_BASE, sub, "更新至%s" % cur_text)
        if ver_name is None:
            for fn in files:
                rows.append((sub, fn, "-", "跳过：该子目录无此版本", ""))
            continue
        ver_items = {it.get("filename"): it for it in list_children(latest[sub][2])}
        for fn in files:
            item = ver_items.get(fn)
            if not item:
                rows.append((sub, fn, "-", "FAIL：分享内无此文件", ""))
                errors.append("%s/%s 在分享中缺失" % (sub, fn))
                continue
            size = int(item.get("size") or 0)
            local_path = os.path.join(local_dir, fn)
            if download_local(local_path, size):
                rows.append((sub, fn, fmt_size(size), "已就位", local_path))
                continue
            if size > MAX_CLI_BYTES:
                rows.append((sub, fn, fmt_size(size), "待手动（>50MB）", local_path))
                continue
            if args.dry_run:
                rows.append((sub, fn, fmt_size(size), "可自动下载（dry-run 未执行）", local_path))
                continue
            try:
                drive_dir = ensure_drive_folder([DRIVE_ROOT, sub, "更新至%s" % cur_text], state)
                own = browse_children(drive_dir, fn)
                if not own or int(own.get("size") or 0) != size:
                    cli_ok(["saveas", "--url", SHARE_URL, "--fid-list", item.get("fid"),
                            "--to-pdir-fid", drive_dir], timeout=600)
                    own = None
                    for _ in range(6):
                        time.sleep(2)
                        own = browse_children(drive_dir, fn)
                        if own:
                            break
                if not own:
                    raise CliError("转存后网盘里找不到 %s" % fn)
                os.makedirs(local_dir, exist_ok=True)
                cli_ok(["download", "--fid", own.get("fid"), "--output-dir", local_dir,
                        "--overwrite"], timeout=1800)
                if not download_local(local_path, size):
                    raise CliError("下载后大小不符: %s" % local_path)
                rows.append((sub, fn, fmt_size(size), "已下载", local_path))
                log("已下载 %s/%s (%.1f MB)" % (sub, fn, size / 1048576.0))
            except Exception as exc:
                rows.append((sub, fn, fmt_size(size), "FAIL：%s" % exc, local_path))
                errors.append("%s/%s: %s" % (sub, fn, exc))

    report.append("## 文件清单（更新至%s）" % cur_text)
    report.append("")
    report.append("| 子目录 | 文件 | 大小 | 状态 | 本地路径 |")
    report.append("|---|---|---|---|---|")
    for r in rows:
        report.append("| %s | %s | %s | %s | %s |" % r)
    report.append("")

    manual = [r for r in rows if r[3].startswith("待手动")]
    ready = [r for r in rows if r[3] in ("已就位", "已下载")]
    failed = [r for r in rows if r[3].startswith("FAIL")]
    report.append("## 汇总")
    report.append("")
    report.append("- 就绪 %d / 共 %d；待手动 %d；失败 %d" % (len(ready), len(rows), len(manual), len(failed)))
    if manual:
        report.append("- 待手动大文件（夸克网盘桌面客户端 → 目标路径）：")
        for r in manual:
            report.append("  - %s / %s（%s）→ %s" % (r[0], r[1], r[2], r[4]))
    if not manual and not failed:
        report.append("- 版本齐备，可执行合并（人工拍板）：")
        report.append("  `python scripts/update_astock_from_e.py --e-layout nested --apply --run-tag %s`"
                      % time.strftime("%Y%m%d"))
    elif manual or failed:
        report.append("- 版本未齐备，**不要**跑 update_astock_from_e.py（会混版本/中途失败）")
    report.append("")

    if args.share1:
        try:
            data = cli_ok(["get-share-update-files", "--url", SHARE1_URL], timeout=600)
            total = data.get("total")
            report.append("## 分享1「1.parquet格式数据」")
            report.append("")
            report.append("- 相较上次转存新增文件数：%s（本脚本不自动转存，避免整包 5 万+ 文件占满配额）" % total)
            report.append("")
        except Exception as exc:
            errors.append("分享1 检查失败: %s" % exc)
            report.append("## 分享1「1.parquet格式数据」")
            report.append("")
            report.append("- 检查失败：%s" % exc)
            report.append("")

    if version_changed or errors:
        try:
            hints = []
            for sub, _files in TARGETS:
                drive_fid = state.get("drive_fids", {}).get("/".join([DRIVE_ROOT, sub]))
                if not drive_fid:
                    continue
                old = []
                for f in browse_children(drive_fid):
                    v = parse_version(f.get("filename") or "")
                    if v and v < target_v:
                        old.append(f.get("filename"))
                if old:
                    hints.append("%s: %s" % (sub, "、".join(old)))
            if hints:
                report.append("## 网盘旧版本目录（CLI 无删除命令，需手动清理）")
                report.append("")
                for h in hints:
                    report.append("- %s" % h)
                report.append("")
        except Exception as exc:
            log("旧版本扫描失败（忽略）：%s" % exc)

    os.makedirs(STATE_DIR, exist_ok=True)
    report_path = os.path.join(STATE_DIR, "report_%s.md" % time.strftime("%Y%m%d"))
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(report))
    log("报告: %s" % report_path)

    if not errors and not args.dry_run:
        state["last_version"] = cur_text
    if not args.dry_run:
        state["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
        state["last_report"] = report_path
        save_state(state)

    if errors:
        log("失败项 %d 个：%s" % (len(errors), "；".join(errors[:5])))

    if not args.no_push and not args.dry_run and (version_changed or errors or manual):
        push(report_path, len(ready), len(manual), len(errors), cur_text, bool(errors), version_changed)

    return 1 if errors else 0


def push(report_path, ready, manual, errs, ver, has_error, version_changed):
    if not os.path.isfile(PUSH_SCRIPT):
        log("未找到推送脚本，跳过推送: %s" % PUSH_SCRIPT)
        return
    if has_error:
        title = "夸克数据源 更新失败"
    elif version_changed:
        title = "夸克数据源 有新版本"
    else:
        title = "夸克数据源 仍有待手动文件"
    body = "版本 更新至%s：就绪 %d，待手动 %d，失败 %d。详见 %s" % (ver, ready, manual, errs, report_path)
    env = dict(os.environ)
    env["LARK_SRC_TAG"] = "[QD]"
    try:
        p = subprocess.run([sys.executable, PUSH_SCRIPT, "--title", title, "--body", body,
                            "--level", "warn" if has_error else "info"],
                           cwd=PUSH_SCRIPT_DIR, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=180)
        log("推送%s: %s" % ("成功" if p.returncode == 0 else "失败 rc=%d" % p.returncode,
                            (p.stdout or "").strip()[:200]))
    except Exception as exc:
        log("推送异常（忽略）：%s" % exc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只检测出报告，不转存/不下载/不建目录")
    ap.add_argument("--no-push", action="store_true", help="不推飞书")
    ap.add_argument("--no-share1", dest="share1", action="store_false", help="不检查分享1")
    ap.set_defaults(share1=True)
    args = ap.parse_args()
    try:
        return run(args)
    except CliError as exc:
        log("前置/CLI 失败：%s" % exc)
        return 2
    except Exception:
        log("脚本异常：\n%s" % traceback.format_exc())
        return 3


if __name__ == "__main__":
    sys.exit(main())
