# coding: utf-8
"""工作区卫生巡检（P5 防复发机制，2026-11-13 立，T-20261112-004）。

把「骨架清理」从一次性运动变成持续监控：只读扫描，检测散落文件 / 探针堆积 /
备份磁盘占用是否回潮，超阈值落报告 + 推飞书卡。与 scan_deadcode.py（死代码防线A）
互补——那个查代码缺陷，这个查工作区卫生。

检测项（全部只读，不改任何文件）：
  H1 根目录散落 .md/.py：根目录只允许入口文档 + 入口/构建/连接测试脚本（白名单），
     新散落文件即回潮信号（报告应进 docs/reports/，探针应进 scripts/oneoff/）。
  H2 scripts/ 根探针堆积：_probe_* / _audit_* / _diag_* 仍平铺在 scripts/ 根
     （P3 已把零引用探针归档 oneoff/，这里监控是否又堆回来；有引用的保留原位属正常）。
  H3 P16 根 _tmp_* 临时探针：超过阈值即回潮（P4 已清，保留有引用的 _tmp_g2check.py）。
  H4 备份磁盘占用：全仓 *.bak_* 文件总字节（P0 磁盘事故的根因监控）。
     ★ 只统计**红线外**备份（面板 / 派生数据）；红线内交易数据备份单列为 H4b 信息项，永不清理。
  H5 scripts/oneoff/ 归档规模：信息项（归档区增长，不告警）。

用法：
  python workspace_hygiene_check.py                 # 扫描默认根 D:\\QuantLab，控制台摘要
  python workspace_hygiene_check.py --out report.md # 同时落报告
  python workspace_hygiene_check.py --push          # 超阈值时推飞书卡（经 P16 push_alert_card.py）
  python workspace_hygiene_check.py --root <dir>    # 覆盖仓库根（测试用）
  python workspace_hygiene_check.py --json          # 机器可读输出

退出码：0=卫生（无硬阈值超标）；1=有超标项（H1/H3/H4 任一）。
阈值（硬）：H1 根散落 > 0；H3 P16 _tmp_ > 5；H4 *.bak_* 总量 > 10 GiB（稳态≈5.4GiB，见 TH_BAK_BYTES 注释）。
H2/H5 为信息项，只报告不告警（有引用探针保留原位是 P3 的既定设计）。

接入点：月度定时任务 Quant_Workspace_Hygiene_Monthly（S4U，只读，--push）。
"""
import argparse
import json
import os
import subprocess
import sys
import time

for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = r"D:\QuantLab"
P16_REL = os.path.join("projects", "Project_16_LightGBM股票大师")

# 根目录入口白名单（现有已追踪文件；新散落 .md/.py 默认视为回潮）
ROOT_MD_WHITELIST = {
    "AGENTS.md", "CLAUDE.md", "README.md",
    "全局控制台.md", "全局复利与踩坑日志.md", "快速启动.md",
    "研究总览与路线图.md", "资金分配总表与约束.md",
}
ROOT_PY_WHITELIST = {
    "main.py", "setup.py", "test_connection.py",
    "test_connection_qmt.py", "test_in_qmt.py", "validate_build.py",
}

# 硬阈值
TH_ROOT_STRAY = 0        # H1：根散落 > 0 即告警
TH_P16_TMP = 5           # H3：P16 根 _tmp_* > 5 即告警
# H4：*.bak_* 总量 > 10 GiB 即告警（**仅红线外**；红线内交易数据备份不计入，见 is_redline）。
# 阈值依据：P0 轮转（refresh_panel_enh.BAK_KEEP=3）后，面板备份稳态 ≈ 5.4 GiB
#   = 3 个纯时间戳 enh 备份（~780MB×3）+ 4 个命名锚点（vintage0822 / v2·v3·merged 的 20261031，
#     轮转有意保留作回滚里程碑）。这是「设计内稳态」，不该告警。
#   P0 事故形态是 38 个 bak 堆 16.6 GB（轮转缺失）→ 10 GiB 阈值卡在稳态与事故之间，只抓真回潮。
# 2026-11-25 实测：红线外 70 个 / 5.38 GiB；红线内 34 个 / 0.31 MiB（全部为账本与计划快照）。
TH_BAK_BYTES = 10 * 1024 ** 3

# H6（2026-12-02 加）：D:/astock 每个数据集的备份份数上限。
# 背景：migrate_astock_full_v2.py 的 make_backup 原先无轮转，同一份数据累积到
# 5-7 版、合计 13.72 GB。写盘侧已加 rotate_baks(keep=3)，本项是独立的回潮监控：
# 份数 > 3 即说明轮转没生效（或有人绕过它写备份）。
# 阈值与写盘侧的 BAK_KEEP 保持一致（3），刻意不放大，避免「留 4 份也算正常」。
TH_ASTOCK_BAK_KEEP = 3
ASTOCK_ROOT = r"D:\astock"
PROBE_PREFIXES = ("_probe_", "_audit_", "_diag_")
SKIP_DIRS = {"__pycache__", ".venv", "venv", "node_modules", ".git"}

# ★ AGENTS.md §5 最高红线「交易数据永久保存」（2026-11-22 立）：
#   红线路径下的 *.bak_* 是交易数据的**历史快照**（账本备份、计划被覆盖前的留档），
#   属证据链的一部分，**不得计入任何「可清理量」**，也不得出现在告警口径里。
#   2026-11-25 补：此前 H4 全仓通配把 34 个交易数据备份（0.31 MiB）与面板行情备份混在一起，
#   推送文案还写「备份超阈值按 P0 轮转/清理」，与红线直接冲突。
#   现在 H4 只统计**红线外**的备份（面板 / 派生数据，可轮转）；红线内单列成信息项。
REDLINE_DIRS = tuple(
    os.path.join(P16_REL, p).replace("/", os.sep).lower()
    for p in ("data/rebalance_v13", "data/rebalance_g2", "data/real", "results/qmt_nightly")
)
REDLINE_FILES = tuple(
    os.path.join(P16_REL, p).replace("/", os.sep).lower()
    for p in ("data/qmt_trade_log.csv", "data/strategy_capital.json")
)


def is_redline(rel_path):
    """相对仓库根的路径是否落在交易数据红线内（大小写不敏感）。

    目录按「目录+分隔符」前缀比对，避免 `data/rebalance_g2` 误吞 `data/rebalance_g2_ens`；
    文件按「全名」或「全名.」前缀比对，覆盖 `qmt_trade_log.csv.bak_*` 这类备份命名。
    """
    r = os.path.normpath(rel_path).replace("/", os.sep).lower()
    for d in REDLINE_DIRS:
        if r == d or r.startswith(d + os.sep):
            return True
    for f in REDLINE_FILES:
        if r == f or r.startswith(f + "."):
            return True
    return False


def _scan_baks(root):
    """一次遍历，把 *.bak_* 拆成「可清理桶」与「红线桶」。

    返回 (clean, red)：各为 (total_bytes, count, biggest[:10])。
    biggest 元素是 (size, relpath)，按 size 降序。
    """
    clean_total = clean_count = 0
    red_total = red_count = 0
    clean_top = []
    red_top = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if ".bak_" not in fn:
                continue
            fp = os.path.join(dirpath, fn)
            try:
                sz = os.path.getsize(fp)
            except OSError:
                continue
            rel = os.path.relpath(fp, root)
            if is_redline(rel):
                red_total += sz
                red_count += 1
                red_top.append((sz, rel))
            else:
                clean_total += sz
                clean_count += 1
                clean_top.append((sz, rel))
    clean_top.sort(reverse=True)
    red_top.sort(reverse=True)
    return (clean_total, clean_count, clean_top[:10]), (red_total, red_count, red_top[:10])


def h4_bak_bytes(root):
    """H4：**红线外** *.bak_* 文件总字节 + 计数（跳过 SKIP_DIRS）。

    红线内（交易数据）备份不计入本口径，见 h4_redline_bak()。
    """
    total, count, biggest = _scan_baks(root)[0]
    return total, count, biggest


def h4_redline_bak(root):
    """红线内交易数据备份（信息项，永不清理）：返回 (总字节, 计数, top10)。"""
    return _scan_baks(root)[1]


def _root_files(root):
    """根目录直属文件（不递归）。"""
    out = []
    try:
        for name in os.listdir(root):
            if os.path.isfile(os.path.join(root, name)):
                out.append(name)
    except OSError:
        pass
    return sorted(out)


def h1_root_stray(root):
    """H1：根目录散落 .md/.py（不在入口白名单）。"""
    stray = []
    for name in _root_files(root):
        if name.endswith(".md") and name not in ROOT_MD_WHITELIST:
            stray.append(name)
        elif name.endswith(".py") and name not in ROOT_PY_WHITELIST:
            stray.append(name)
    return stray


def h2_scripts_probes(root):
    """H2：scripts/ 根仍平铺的 _probe_*/_audit_*/_diag_*（信息项）。"""
    sdir = os.path.join(root, "scripts")
    out = []
    if os.path.isdir(sdir):
        for name in sorted(os.listdir(sdir)):
            if not os.path.isfile(os.path.join(sdir, name)):
                continue
            if name.endswith(".py") and name.startswith(PROBE_PREFIXES):
                out.append(name)
    return out


def h3_p16_tmp(root):
    """H3：P16 根 _tmp_* 临时探针。"""
    p16 = os.path.join(root, P16_REL)
    out = []
    if os.path.isdir(p16):
        for name in sorted(os.listdir(p16)):
            if os.path.isfile(os.path.join(p16, name)) and name.startswith("_tmp_"):
                out.append(name)
    return out


def h5_oneoff_count(root):
    """H5：scripts/oneoff/ 归档文件数（信息项）。"""
    odir = os.path.join(root, "scripts", "oneoff")
    if not os.path.isdir(odir):
        return 0
    return sum(1 for n in os.listdir(odir) if os.path.isfile(os.path.join(odir, n)))


def h6_astock_bak_versions(astock_root=None, keep=TH_ASTOCK_BAK_KEEP):
    """H6：D:/astock 下每个数据集的备份份数（2026-12-02 加，防 .bak 再次堆积）。

    背景：`migrate_astock_full_v2.py` 的 make_backup 原先没有轮转，finance/board/
    basic/lhb/research 等目录的同一份数据累积到 5-7 版，合计 13.72 GB。
    已在写盘侧加 `rotate_baks(keep=3)`，本项是**独立的回潮监控**：
    只要某个数据集的备份份数 > keep，就说明轮转没生效（或有人绕过了它）。

    分组口径：同一目录下 `<base>.bak*` 归为一组（`<base>` 是去掉 .bak 后缀的
    原始文件名）。返回超限项列表 [(dir, base, 份数, 总字节)]，空表示健康。
    目录不存在时返回空（本机没有 astock 的环境不误报）。
    """
    import collections
    import re
    if astock_root is None:
        astock_root = ASTOCK_ROOT
    if not os.path.isdir(astock_root):
        return []
    pat = re.compile(r"^(.+?)\.bak.*$")
    groups = collections.defaultdict(list)
    for dirpath, dirnames, filenames in os.walk(astock_root):
        for fn in filenames:
            if ".bak" not in fn:
                continue
            m = pat.match(fn)
            base = m.group(1) if m else fn
            fp = os.path.join(dirpath, fn)
            try:
                sz = os.path.getsize(fp)
            except OSError:
                sz = 0
            groups[(os.path.relpath(dirpath, astock_root), base)].append(sz)
    over = []
    for (d, base), sizes in sorted(groups.items()):
        if len(sizes) > keep:
            over.append((d, base, len(sizes), sum(sizes)))
    return over


def collect(root):
    """汇总所有检测项，返回 dict（纯数据，便于测试与 JSON 输出）。"""
    stray = h1_root_stray(root)
    probes = h2_scripts_probes(root)
    tmp = h3_p16_tmp(root)
    bak_bytes, bak_count, bak_top = h4_bak_bytes(root)
    red_bytes, red_count, red_top = h4_redline_bak(root)
    oneoff = h5_oneoff_count(root)
    astock_over = h6_astock_bak_versions()
    alerts = []
    if len(stray) > TH_ROOT_STRAY:
        alerts.append("H1 根目录散落 %d 个 .md/.py（应进 docs/reports/ 或 scripts/oneoff/）" % len(stray))
    if len(tmp) > TH_P16_TMP:
        alerts.append("H3 P16 根 _tmp_* 探针 %d 个（> %d）" % (len(tmp), TH_P16_TMP))
    if bak_bytes > TH_BAK_BYTES:
        alerts.append("H4 *.bak_* 备份总量 %.2f GiB（> %.0f GiB）"
                      % (bak_bytes / 1024 ** 3, TH_BAK_BYTES / 1024 ** 3))
    if astock_over:
        alerts.append("H6 astock 有 %d 个数据集备份份数 > %d（轮转未生效）"
                      % (len(astock_over), TH_ASTOCK_BAK_KEEP))
    return {
        "root": root,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "h1_root_stray": stray,
        "h2_scripts_probes": probes,
        "h3_p16_tmp": tmp,
        "h4_bak_bytes": bak_bytes,
        "h4_bak_count": bak_count,
        "h4_bak_top": bak_top,
        "h4_redline_bak_bytes": red_bytes,
        "h4_redline_bak_count": red_count,
        "h4_redline_bak_top": red_top,
        "h5_oneoff_count": oneoff,
        "h6_astock_bak_over": astock_over,
        "alerts": alerts,
        "clean": not alerts,
    }


def render_report(d):
    """把 collect 结果渲染成 md 报告行列表。"""
    L = ["# 工作区卫生巡检报告（P5 防复发，T-20261112-004）", "",
         "- 扫描时间：%s" % d["ts"],
         "- 仓库根：`%s`" % d["root"],
         "- 结论：%s" % ("**卫生（PASS）**" if d["clean"] else "**有回潮项（ALERT）**"), ""]
    if d["alerts"]:
        L.append("## 告警项")
        for a in d["alerts"]:
            L.append("- %s" % a)
        L.append("")
    L.append("## H1 根目录散落 .md/.py（阈值 > %d）" % TH_ROOT_STRAY)
    L.append("- 计数：%d" % len(d["h1_root_stray"]))
    for n in d["h1_root_stray"]:
        L.append("  - `%s`" % n)
    L.append("")
    L.append("## H2 scripts/ 根探针（信息项，有引用保留原位属正常）")
    L.append("- 计数：%d" % len(d["h2_scripts_probes"]))
    for n in d["h2_scripts_probes"][:50]:
        L.append("  - `%s`" % n)
    L.append("")
    L.append("## H3 P16 根 _tmp_*（阈值 > %d）" % TH_P16_TMP)
    L.append("- 计数：%d" % len(d["h3_p16_tmp"]))
    for n in d["h3_p16_tmp"]:
        L.append("  - `%s`" % n)
    L.append("")
    L.append("## H4 *.bak_* 备份磁盘占用（阈值 > %.0f GiB，**仅红线外**）" % (TH_BAK_BYTES / 1024 ** 3))
    L.append("- 总量：%.2f GiB（%d 个文件）" % (d["h4_bak_bytes"] / 1024 ** 3, d["h4_bak_count"]))
    for sz, rel in d["h4_bak_top"]:
        L.append("  - %.1f MiB  `%s`" % (sz / 1024 ** 2, rel))
    L.append("")
    L.append("## H4b 红线内交易数据备份（信息项，**永久保存，禁止清理**）")
    L.append("- 总量：%.2f MiB（%d 个文件）；依据 `AGENTS.md` §5 最高红线" % (
        d["h4_redline_bak_bytes"] / 1024 ** 2, d["h4_redline_bak_count"]))
    for sz, rel in d["h4_redline_bak_top"]:
        L.append("  - %.1f KiB  `%s`" % (sz / 1024, rel))
    L.append("")
    L.append("## H5 scripts/oneoff/ 归档规模（信息项）")
    L.append("- 文件数：%d" % d["h5_oneoff_count"])
    L.append("")
    L.append("## H6 astock 备份份数（阈值 > %d，轮转回潮监控）" % TH_ASTOCK_BAK_KEEP)
    over = d.get("h6_astock_bak_over") or []
    if not over:
        L.append("- 健康：所有数据集备份份数 ≤ %d" % TH_ASTOCK_BAK_KEEP)
    else:
        L.append("- **%d 个数据集超限**（写盘侧 rotate_baks 未生效）：" % len(over))
        for sub, base, n, sz in over:
            L.append("  - `%s/%s`：%d 份 / %.2f GiB" % (sub, base, n, sz / 1024 ** 3))
    L.append("")
    return L


def push_alert(d, push_script):
    """超阈值时经 P16 push_alert_card.py 推飞书卡（长正文走 --body-file）。失败只记录不阻断。"""
    body_lines = ["工作区卫生巡检发现回潮项：", ""]
    for a in d["alerts"]:
        body_lines.append("- " + a)
    body_lines += ["", "详见报告。处理口径：新报告进 docs/reports/，新探针进 scripts/oneoff/，"
                       "备份超阈值只轮转**红线外**（面板 / 派生数据）备份，删除前需拍板。",
                   "",
                   "★ 红线提示：`data/rebalance_v13`、`data/rebalance_g2`、`data/real`、"
                   "`results/qmt_nightly`、`qmt_trade_log.csv`、`strategy_capital.json` 下的"
                   "任何文件（含 .bak_*）属「交易数据永久保存」最高红线，**禁止删除 / 覆盖 / 清理**，"
                   "本次统计已将其排除在可清理量之外。"]
    body = "\n".join(body_lines)
    tmp = os.path.join(os.environ.get("TEMP", "."), "hygiene_alert_body.txt")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(body)
    except OSError as e:
        print("[PUSH-FAIL] 正文落盘失败: %r" % (e,))
        return False
    env = dict(os.environ)
    env["LARK_SRC_TAG"] = "[QD]"
    try:
        rc = subprocess.call(
            [sys.executable, push_script, "--title", "工作区卫生回潮", "--body-file", tmp, "--level", "warn"],
            cwd=os.path.dirname(push_script), env=env,
        )
        print("[PUSH] rc=%d" % rc)
        return rc == 0
    except Exception as e:
        print("[PUSH-FAIL] %r" % (e,))
        return False
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser(description="工作区卫生巡检（P5 防复发，只读）")
    ap.add_argument("--root", default=ROOT, help="仓库根，默认 D:\\QuantLab")
    ap.add_argument("--out", default=None, help="同时写报告 md 路径")
    ap.add_argument("--push", action="store_true", help="超阈值时推飞书卡")
    ap.add_argument("--json", action="store_true", help="机器可读 JSON 输出")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    d = collect(root)

    if args.json:
        print(json.dumps(d, ensure_ascii=False, indent=2))
    else:
        lines = render_report(d)
        print("\n".join(lines))

    if args.out:
        od = os.path.dirname(os.path.abspath(args.out))
        if od:
            os.makedirs(od, exist_ok=True)
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            f.write("\n".join(render_report(d)) + "\n")
        if not args.json:
            print("报告已写: %s" % args.out)

    if args.push and not d["clean"]:
        push_script = os.path.join(root, P16_REL, "push_alert_card.py")
        if os.path.exists(push_script):
            push_alert(d, push_script)
        else:
            print("[PUSH-SKIP] 未找到 push_alert_card.py: %s" % push_script)

    sys.exit(0 if d["clean"] else 1)


if __name__ == "__main__":
    main()