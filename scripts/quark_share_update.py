# coding: utf-8
"""夸克网盘「供应商数据分享」每周更新检查 → 一键下载目录（纯标准库，不依赖 LLM）。

流程（2026-11-08 改造）：
  1) 只读检测分享「1.2parquet格式股票数据」五个子目录里最新的
     「xxx更新至YYYY.M.D」版本文件夹，取五类齐备的最大版本作为目标版本；
  2) 把 14 个白名单文件用 saveas --fid-list 精确转存到网盘单一目录
     行情数据/一键下载_更新至<版本>/（含 >50MB 大文件）。
     50MB 硬限制（code 23018）只作用于 download，不作用于 saveas；
  3) 写报告 + 推飞书卡「请下载到本地」；下载后由
     quark_dispatch_download.py 按文件名分发到 E 盘 5 个子目录。

安全边界（务必保持）：
  - 绝不调用 saveas-update / saveas --save-all：分享1 积压 5 万+ 文件，
    整包转存会重演 2026-10-05 的 359GB 误转存事故；
  - 不删网盘任何东西（CLI 无删除命令）；不下载任何文件到 E 盘；
  - 不自动跑 update_astock_from_e.py：版本未齐备时合并会混版本，合并仍由人工拍板；
  - 幂等：目标目录已有同名同大小文件即跳过，避免 (1) 重复副本。

用法：
  python quark_share_update.py                 # 正式：检测 + 转存 + 报告 + 推卡
  python quark_share_update.py --dry-run       # 只检测出报告，不转存/不建目录/不推卡
  python quark_share_update.py --no-push       # 不推飞书
  python quark_share_update.py --force-push    # 版本未变也补发通知卡
  python quark_share_update.py --no-share1     # 不检查分享1

退出码：0 正常；1 有失败项；2 前置不满足；3 脚本自身异常。
"""
import argparse
import glob
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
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
DRIVE_ROOT = "行情数据"
ONE_CLICK_PREFIX = "一键下载_更新至"
E_BASE = r"E:\temp\行情数据\1.2parquet格式股票数据"

# 单批转存 FID 数（服务端对 --fid-list 有上限，7 个实测稳定）
SAVEAS_BATCH = 7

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
ALL_FILES = [fn for _sub, files in TARGETS for fn in files]

VERSION_RE = re.compile(r"^(?P<prefix>.*?)更新至(?P<y>\d{4})\.(?P<m>\d{1,2})\.(?P<d>\d{1,2})$")
SESSION_INPUT = "夸克网盘供应商数据分享每周更新检查：检测新版本并转存到一键下载目录"

PUSH_SCRIPT_DIR = r"D:\QuantLab\projects\Project_16_LightGBM股票大师"
PUSH_SCRIPT = os.path.join(PUSH_SCRIPT_DIR, "push_alert_card.py")
DISPATCH_CMD = "python scripts/quark_dispatch_download.py --src <下载目录> --apply"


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
    """小目录（<=5 项）用 stdout 结果；中文目录名在 stdout 里正常。"""
    data = cli_ok(["browse", "--parent-fid", pdir_fid, "--page-size", "100"])
    files = data.get("file_list") or []
    if name is None:
        return files
    for f in files:
        if f.get("filename") == name:
            return f
    return None


def all_items(fid):
    """目录全量子项：browse stdout 只回前 5 条，完整清单在 --task-dir 的 JSONL 里。

    JSONL 中文文件名是乱码，但本脚本只按 ASCII 文件名与版本号匹配，不依赖中文。
    """
    tmp = tempfile.mkdtemp(prefix="quark_browse_")
    try:
        cli_ok(["browse", "--parent-fid", fid, "--all", "--task-dir", tmp], timeout=300)
        out = {}
        for path in glob.glob(os.path.join(tmp, "**", "browse-*.jsonl"), recursive=True):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if obj.get("filename") and obj.get("fid"):
                        out[obj["fid"]] = obj
        return list(out.values())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ensure_drive_root(state):
    fid = state.get("drive_root_fid")
    if fid:
        return fid
    hit = browse_children("0", DRIVE_ROOT)
    if hit:
        fid = hit.get("fid")
    else:
        fid = cli_ok(["create-folder", "--dir-path", DRIVE_ROOT, "--parent-fid", "0"]).get("fid")
    if not fid:
        raise CliError("无法解析网盘目录 %s" % DRIVE_ROOT)
    state["drive_root_fid"] = fid
    save_state(state)
    return fid


def find_one_click_fid(state, version, drive_fid=None):
    """只读解析一键目录 FID：优先 state 缓存，其次按版本号（ASCII）在网盘里找已有目录。

    JSONL 中文目录名是乱码，故只匹配版本号 + 目录标志 includeItems，不依赖中文。
    """
    fid = state.get("one_click_dirs", {}).get(version)
    if fid:
        return fid
    if not drive_fid:
        drive_fid = state.get("drive_root_fid")
    if not drive_fid:
        hit = browse_children("0", DRIVE_ROOT)
        drive_fid = hit.get("fid") if hit else None
    if not drive_fid:
        return None
    for obj in all_items(drive_fid):
        fn = obj.get("filename") or ""
        if version in fn and obj.get("includeItems") is not None:
            return obj.get("fid")
    return None


def ensure_one_click_dir(state, version, drive_fid):
    name = ONE_CLICK_PREFIX + version
    fid = find_one_click_fid(state, version, drive_fid)
    if not fid:
        fid = cli_ok(["create-folder", "--dir-path", name, "--parent-fid", drive_fid]).get("fid")
        log("网盘一键目录已创建: %s/%s" % (DRIVE_ROOT, name))
    if not fid:
        raise CliError("无法创建一键目录 %s" % name)
    dirs = state.setdefault("one_click_dirs", {})
    if dirs.get(version) != fid:
        dirs[version] = fid
        save_state(state)
    return fid, name


def run(args):
    os.makedirs(STATE_DIR, exist_ok=True)
    state = load_state()
    report = []
    errors = []
    rows = []

    if not os.path.isfile(CLI):
        raise CliError("夸克 CLI 不存在: %s" % CLI)

    root = share_root_fid()
    submap = {it.get("filename"): it.get("fid") for it in list_children(root)}
    latest = {}
    for sub, _files in TARGETS:
        fid = submap.get(sub)
        if not fid:
            raise CliError("分享中找不到子目录「%s」" % sub)
        vers = []
        for item in list_children(fid):
            v = parse_version(item.get("filename"))
            if v:
                vers.append((v, item.get("filename"), item.get("fid")))
        if not vers:
            raise CliError("子目录「%s」下没有版本文件夹" % sub)
        latest[sub] = max(vers, key=lambda x: x[0])

    target_v = min(v[0] for v in latest.values())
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

    share_items = {}
    for sub, (v, _name, fid) in latest.items():
        if v != target_v:
            continue
        for it in list_children(fid):
            if it.get("filename") in ALL_FILES:
                share_items[it["filename"]] = it
    for fn in ALL_FILES:
        if fn not in share_items:
            errors.append("分享内缺文件 %s" % fn)

    if version_changed:
        log("检测到目标版本 更新至%s（上次 %s）" % (cur_text, last_text or "无"))
    else:
        log("版本未变（更新至%s），执行自愈检查" % cur_text)

    one_name = ONE_CLICK_PREFIX + cur_text
    one_fid = find_one_click_fid(state, cur_text)
    own = {}
    if args.dry_run:
        if one_fid:
            own = {o["filename"]: int(o.get("size") or 0) for o in all_items(one_fid)}
        for fn in ALL_FILES:
            size = int(share_items.get(fn, {}).get("size") or 0)
            if not size:
                rows.append((fn, "-", "FAIL：分享内无此文件"))
            elif own.get(fn) == size:
                rows.append((fn, fmt_size(size), "已就位"))
            else:
                rows.append((fn, fmt_size(size), "可自动转存（dry-run 未执行）"))
    else:
        drive_fid = ensure_drive_root(state)
        one_fid, one_name = ensure_one_click_dir(state, cur_text, drive_fid)
        own = {o["filename"]: int(o.get("size") or 0) for o in all_items(one_fid)}
        missing = []
        for fn in ALL_FILES:
            it = share_items.get(fn)
            if not it:
                continue
            size = int(it.get("size") or 0)
            if own.get(fn) != size:
                missing.append((fn, it.get("fid"), size))

        for i in range(0, len(missing), SAVEAS_BATCH):
            batch = missing[i:i + SAVEAS_BATCH]
            fids = ",".join(fid for _fn, fid, _size in batch)
            try:
                cli_ok(["saveas", "--url", SHARE_URL, "--fid-list", fids,
                        "--to-pdir-fid", one_fid], timeout=600)
                log("转存批次 %d 完成（%d 个文件）" % (i // SAVEAS_BATCH + 1, len(batch)))
            except Exception as exc:
                for fn, _fid, _size in batch:
                    errors.append("%s 转存失败: %s" % (fn, exc))

        for _ in range(10):
            own = {o["filename"]: int(o.get("size") or 0) for o in all_items(one_fid)}
            if all(own.get(fn) == int(share_items[fn].get("size") or 0)
                   for fn in ALL_FILES if fn in share_items):
                break
            time.sleep(2)

        for fn in ALL_FILES:
            it = share_items.get(fn)
            if not it:
                rows.append((fn, "-", "FAIL：分享内无此文件"))
                continue
            size = int(it.get("size") or 0)
            if own.get(fn) == size:
                rows.append((fn, fmt_size(size), "已就位"))
            else:
                rows.append((fn, fmt_size(size), "FAIL：未出现或大小不符 local=%s" % own.get(fn)))
                errors.append("%s 转存后未齐备" % fn)

    ready = sum(1 for r in rows if r[2] == "已就位")
    sizes = {fn: int(share_items[fn].get("size") or 0) for fn in ALL_FILES if fn in share_items}
    local_ok, local_count = local_status(cur_text, sizes)
    report.append("## 一键下载目录")
    report.append("")
    report.append("- 网盘路径：**%s/%s**" % (DRIVE_ROOT, one_name))
    report.append("- 精确齐备 **%d / %d**；失败 %d" % (ready, len(ALL_FILES), len(errors)))
    report.append("- 本地分发状态 **%d / %d**（%s）" %
                  (local_count, len(ALL_FILES), "已齐" if local_ok else "未齐，需下载并分发"))
    report.append("- 下载：夸克网盘桌面客户端进入该目录，**全选 14 个文件**下载到任意空文件夹")
    report.append("- 下载后分发：`%s`" % DISPATCH_CMD)
    report.append("")
    report.append("| 文件 | 大小 | 状态 |")
    report.append("|---|---|---|")
    for fn, size, st in rows:
        report.append("| %s | %s | %s |" % (fn, size, st))
    report.append("")

    old_versions = sorted(
        [v for v in state.get("one_click_dirs", {}) if parse_version(ONE_CLICK_PREFIX + v) and
         parse_version(ONE_CLICK_PREFIX + v) < target_v],
        key=lambda v: parse_version(ONE_CLICK_PREFIX + v))
    if old_versions:
        report.append("## 旧版本一键目录（CLI 无删除命令，需手动清理）")
        report.append("")
        for v in old_versions:
            report.append("- %s/%s%s" % (DRIVE_ROOT, ONE_CLICK_PREFIX, v))
        report.append("")

    if args.share1:
        try:
            data = cli_ok(["get-share-update-files", "--url", SHARE1_URL], timeout=600)
            report.append("## 分享1「1.parquet格式数据」")
            report.append("")
            report.append("- 相较上次转存新增文件数：%s（本脚本不自动转存，避免整包 5 万+ 文件占满配额）" % data.get("total"))
            report.append("")
        except Exception as exc:
            errors.append("分享1 检查失败: %s" % exc)
            report.append("## 分享1「1.parquet格式数据」")
            report.append("")
            report.append("- 检查失败：%s" % exc)
            report.append("")

    report_path = os.path.join(STATE_DIR, "report_%s.md" % time.strftime("%Y%m%d"))
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(report))
    log("报告: %s" % report_path)

    if not errors and not args.dry_run:
        state["last_version"] = cur_text
    if not args.dry_run:
        state["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
        state["last_report"] = report_path
        state["file_sizes"] = {fn: int(share_items[fn].get("size") or 0)
                               for fn in ALL_FILES if fn in share_items}
        save_state(state)

    should_push = (not args.no_push and not args.dry_run and
                   (version_changed or errors or args.force_push or not local_ok))
    if should_push:
        push(report_path, ready, len(errors), cur_text, one_name, bool(errors),
             version_changed, local_ok, local_count)

    if errors:
        log("失败项 %d 个：%s" % (len(errors), "；".join(errors[:5])))
    return 1 if errors else 0


def local_status(version, sizes):
    """只读检查 E 盘 5 个子目录里 14 个文件是否按字节齐备。"""
    ok = 0
    for sub, files in TARGETS:
        for fn in files:
            path = os.path.join(E_BASE, sub, "更新至%s" % version, fn)
            try:
                if sizes.get(fn) and os.path.isfile(path) and os.path.getsize(path) == sizes[fn]:
                    ok += 1
            except OSError:
                pass
    return ok == len(ALL_FILES), ok


def push(report_path, ready, errs, ver, one_name, has_error, version_changed,
         local_ok, local_count):
    if not os.path.isfile(PUSH_SCRIPT):
        log("未找到推送脚本，跳过推送: %s" % PUSH_SCRIPT)
        return
    if has_error:
        title = "夸克数据源 转存失败"
    elif version_changed:
        title = "夸克数据源 更新至%s 已就绪，请下载" % ver
    else:
        title = "夸克数据源 更新至%s 待下载（提醒）" % ver
    body = ("版本 更新至%s：网盘 14 个文件精确齐备 %d/14，已放在 行情数据/%s。\n"
            "本地分发 %d/14（%s）。\n"
            "请在夸克网盘桌面客户端全选下载到任意空文件夹；\n"
            "下载后执行：%s\n"
            "失败 %d 项。详见 %s" %
            (ver, ready, one_name, local_count, "已齐" if local_ok else "未齐，需下载并分发",
             DISPATCH_CMD, errs, report_path))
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
    ap.add_argument("--dry-run", action="store_true", help="只检测出报告，不转存/不建目录/不推卡")
    ap.add_argument("--no-push", action="store_true", help="不推飞书")
    ap.add_argument("--force-push", action="store_true", help="版本未变也补发通知卡")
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
