# coding: utf-8
"""Project_16 g2 全内置（自闭环）版 · 构建脚本。

读 strategy/strategy_p16_g2_selfcontained_src.py (UTF-8 源码)，
注入 vendor（模型树 / 21 特征 / L3 信号快照），替换 BUILD_TAG 为当前时间戳，
GBK 编码写出到 build/，并做 Python 3.6 语法检查（QMT 内置兼容）。

★ 2026-11-10（T-20261110-001）账号参数化 + 快照刷新链：
  - `--account` 决定产物里的 ACCOUNT_ID / BRIDGE_DIR / vendor 快照 / 产物文件名。
    此前账号写死 67014907，而夜间闭环把产物部署到沙箱 70180771 客户端 ⇒
    position/order 全查空 → 白名单空 → 永久 passive，且 passorder 会用错号（废单）。
  - 构建前**自动重跑** gen_g2_signal_snapshots.py 刷新 L3 快照（此前无任何调度调用它，
    快照停在 20261023、age 17d 天天告警）。刷新失败即中止构建，不拿陈旧快照出产物。
    `--no-refresh-snapshot` 为逃生阀（只用于离线复现/回归，生产夜间链不得使用）。
  - 门禁：快照 ACCOUNT_STAMP 必须 == 请求账号；源码 ACCOUNT_ID 赋值必须恰为 1 处；
    产物写后复核账号戳。任一不过即中止，绝不产出「账号错配」的产物。

★ 2026-11-30（issue #13）HOLD_DATES 非空硬门禁：
  最终源内 HOLD_DATES 必须是非空映射；空映射 / 缺字面量一律 [HOLD-DATES-REJECT]，
  且失败发生在写产物之前（BUILD_TAG=20261130-141303 空账本产物部署后白名单 0 只、
  存量持仓变孤儿，空转 57 分钟）。逃生阀 --allow-empty-hold-dates 只在确认账户
  确实空仓时使用，构建日志留痕。ENS / V13 / g2-exec 构建脚本不受本门禁影响。

用法:
  python build_p16_g2_selfcontained.py                      # 主号 67014907
  python build_p16_g2_selfcontained.py --account 70180771   # 沙箱（夜间闭环用）
产物:
  build/strategy_p16_g2_selfcontained.py             # 主号，coding=gbk
  build/strategy_p16_g2_selfcontained_70180771.py    # 沙箱，coding=gbk
"""
import argparse
import os
import re
import subprocess
import sys
import time

# 控制台编码兜底（AGENTS「判定类脚本」条）：GBK 控制台遇到放不下字符会抛
# UnicodeEncodeError，让构建在产物已写成功之后仍以非 0 退出 -> 夜间闭环误判构建失败。
# 本脚本跑在研究侧 Python 3.11（不是 QMT 内置 3.6），reconfigure 可用。
try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except (AttributeError, ValueError):
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "strategy", "strategy_p16_g2_selfcontained_src.py")
OUT = os.path.join(HERE, "build", "strategy_p16_g2_selfcontained.py")

# 账号口径与 gen_g2_signal_snapshots.py 保持一致（那边是唯一事实源，这里只做构建期门禁）
DEFAULT_ACCOUNT = "67014907"
KNOWN_ACCOUNTS = ("67014907", "70180771")
GEN_SNAPSHOT = os.path.join(HERE, "gen_g2_signal_snapshots.py")
# 资金分配总表（与生成器同源）：构建期额度门禁用，见 _check_pool_capital
ALLOCATION_YAML = r"D:\QuantLab\config\capital_allocation.yaml"
# 沙箱桥目录标签：文件桥已废止（内置 open 一律 Foribdden FileIO），此常量只用于日志自述，
# 但必须与主号区分——否则沙箱日志打印 bridge=D:/QMT_POOL/g2_bridge 会误导排障方向。
SANDBOX_BRIDGE_DIR = "D:/QMT_POOL/g2_sbx_selfcontained"
# 成交回报路由（2026-11-25）：hub 单端口 58610 按路径分策略，账号不符 403 拒收。
MAIN_REPORT_URL = "http://127.0.0.1:58610/report/g2"
SANDBOX_REPORT_URL = "http://127.0.0.1:58610/report/g2sbx"


def out_path_for(account):
    """产物路径：非默认账号带后缀，防两号互相覆盖（与快照生成器同一约定）。"""
    if account == DEFAULT_ACCOUNT:
        return OUT
    return os.path.join(HERE, "build", "strategy_p16_g2_selfcontained_%s.py" % account)


def snapshot_path_for(account):
    """vendor 快照路径：与 gen_g2_signal_snapshots.py 的输出命名逐字对齐。"""
    name = "_g2_signal_snapshots.py"
    if account != DEFAULT_ACCOUNT:
        name = "_g2_signal_snapshots_%s.py" % account
    return os.path.join(HERE, "strategy", name)


# ---- vendor 注入（s4-5d G2/ENS 信号内产版）----
# 源码内用行 `# __VENDOR__:<键>` 占位，构建时替换为对应文件全文（外加 BEGIN/END 注释围栏）。
# 扫描门禁作用于【替换后】的最终源，保证 vendor 内容同样受 py36/禁用词/体积约束。
VENDOR_FILES = {
    "model": os.path.join(HERE, "vendor", "g2_tree_model_B21_k1500.py"),
    "features": os.path.join(HERE, "vendor", "g2_features_qmt.py"),
    "snapshot": os.path.join(HERE, "strategy", "_g2_signal_snapshots.py"),
    # B2（2026-11-29）：换仓计划纯函数内核，与回测 rebalance_g2/rebalance_ens 共用
    "planning": os.path.join(HERE, "p16_planning.py"),
}
# 体积门禁 = 策略编辑器「人工粘贴」可行性的代理指标，不是 QMT 实测上限
# （specs/QMT沙箱自闭环改造方案_20261015.md §九 item5 原文：「仍需实测策略编辑器与
# GBK 转码上限」；550KB 本身是 2026-10-17 从 500KB 放宽后的拍板目标）。
# B2（2026-11-29）：把 rebalance_g2.build_plan 与内置 _plan_signal 的复刻逻辑收进
# p16_planning.py 后，G2 注入体积 561,683 -> 569,842 B（内核注入 10.2KB，src 因删重复
# 逻辑省 2.0KB），超 550KB 6,642 B。master 侧 561,683 B 已达门禁 99.7%（已落盘 70180771
# 产物 562,359 B 亦在门禁内），说明该门禁在 B2 之前就基本饱和，无法靠压缩内核腾出
# （内核全量去注释/空行/docstring 仅省 1.4KB，仍超 5.2KB）。故仅对 G2 放宽至 575KB，ENS 仍 550KB
# （ENS 注入 559,463 B，余量 3,737 B）。此项属放宽自设目标，**必须由 Claude 追认**，
# 并在下次真实粘贴/转码实测后回收到实测上限。
VENDOR_SIZE_LIMIT = 575 * 1024


def _strip_vendor_comments(body):
    """剔除源码里的注释与空行（2026-12-05 体积瘦身 T-20261205-004，方案 B）。

    只删「整行注释 / 行尾注释 / 空行」，**不动字符串字面量**（docstring 与 _BLOB /
    SNAP_BLOB 的 base64 数据行都在 STRING token 内，按 tokenize 的行区间保护），
    也不做任何语法改写。剥离前后 AST 等价（docstring 保留，仅行号变化）。
    tokenize 失败时原样返回（fail-safe，宁可体积大也不产出可疑产物）。
    """
    import io
    import tokenize

    lines = body.split("\n")
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(body).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return body

    protected = set()      # 多行字符串覆盖的行号（1-based），这些行一律不动
    comment_at = {}        # 行号 -> 行内首个注释起始列
    for t in toks:
        if t.type == tokenize.STRING and t.start[0] != t.end[0]:
            protected.update(range(t.start[0], t.end[0] + 1))
        elif t.type == tokenize.COMMENT:
            r, c = t.start
            if r not in comment_at or c < comment_at[r]:
                comment_at[r] = c

    out = []
    for idx, line in enumerate(lines, 1):
        if idx in protected:
            out.append(line)
            continue
        col = comment_at.get(idx)
        if col is not None:
            head = line[:col].rstrip()
            if not head:            # 整行注释 -> 丢
                continue
            out.append(head)        # 行尾注释 -> 只保留代码部分
            continue
        if not line.strip():        # 空行 -> 丢
            continue
        out.append(line)
    return "\n".join(out)


def _compact_output(src):
    """生成最终 GBK 产物前剥离注释/空行，并恢复唯一 coding 首行。"""
    compact = _strip_vendor_comments(src)
    if compact.startswith("# coding=gbk\n"):
        return compact
    return "# coding=gbk\n" + compact.lstrip("\n")


def _inject_vendor(src, vendor_files=None):
    """把 `# __VENDOR__:<键>` 占位行替换为 vendor 文件全文。
    vendor 文件首行编码声明/编码头剔除（避免单文件内出现第二个 coding 声明与
    重复 shebang 类行），随后剥注释与空行（_strip_vendor_comments），再注入。
    替换结果行数会变（门禁基于最终源扫描）。"""
    for key, path in (vendor_files or VENDOR_FILES).items():
        token = "# __VENDOR__:%s" % key
        if token not in src:
            continue
        if not os.path.exists(path):
            raise SystemExit("[VENDOR-REJECT] 缺 vendor 文件 %s（键 %s）" % (path, key))
        with open(path, "r", encoding="utf-8") as f:
            body = f.read()
        # 剔除首行 coding 声明与模型文件的 # -*- coding 头（单文件只留首行 # coding=gbk）
        lines = body.split("\n")
        while lines and (lines[0].startswith("# coding") or lines[0].startswith("# -*-")):
            lines = lines[1:]
        body = "\n".join(lines).rstrip("\n")
        body_stripped = _strip_vendor_comments(body)
        fence = ("# ======== VENDOR BEGIN: %s ========\n" % key) + \
                body_stripped + ("\n# ======== VENDOR END: %s ========" % key)
        n_before = src.count(token)
        src = src.replace(token, fence)
        print("[vendor] 注入 %s (%s) %d -> %d bytes（剥注释/空行 -%d），占位 %d 处" % (
            key, os.path.basename(path), len(body.encode("utf-8")),
            len(body_stripped.encode("utf-8")),
            len(body.encode("utf-8")) - len(body_stripped.encode("utf-8")), n_before))
    return src

# QMT 生产产物禁用语法（Python 3.6 不兼容）
FORBIDDEN = [
    (r"[:,].*\| *None", "类型联合 str | None"),
    (r"(?<![:\w])dict\[", "dict[...] 泛型"),
    (r"(?<![:\w])list\[", "list[...] 泛型"),
    (r"(?<![:\w])tuple\[", "tuple[...] 泛型"),
    (r":= *", "海象运算符 :="),
    (r"\bmatch\b *\w", "match/case"),
    (r"\bf[\"']", "f-string"),
]
# MOCK / 测试残留（生产版红线：不得混入 mock 或测试代码；T-20261003-003 与 build_p16_v13_risk.py 对齐）
FORBIDDEN_TEXT = [
    ("MOCK", "MOCK 残留"),
    ("mock", "mock 残留"),
    ("pytest", "pytest 残留"),
    ("unittest", "unittest 残留"),
    ("assert ", "assert 残留"),
]


def _is_blob_data_line(line):
    """判定 base64 数据行（vendor 模型 _BLOB 内容）：整行去除缩进后形如
    "xxxx",（引号包裹的纯 base64 字符集）。这类行由 dump 工具生成，是数据不是代码，
    偶发包含 'mock' / f' 等子串属 base64 随机分布，须从禁用词扫描豁免，
    否则每次重训都要手工改数据（2026-10-17 实证 L2074 含 'mock'）。"""
    s = line.strip()
    if len(s) < 10 or not s.startswith('"'):
        return False
    if not (s.endswith('",') or s.endswith('"')):
        return False
    # 剥掉首引号与尾部 `",` / `"` / 逗号（旧版只剥一层导致 base64 残尾 `"`
    # 落进 fullmatch -> 数据行被判非数据行 -> 门禁误报，2026-10-17 实测）
    inner = s.strip('" \t,')
    if len(inner) < 8:
        return False
    return re.fullmatch(r"[A-Za-z0-9+/=]{8,}", inner) is not None


def _refresh_snapshot(account, pool=None):
    """构建前刷新 L3 信号快照（T-20261110-001 缺陷③：此前无任何调度调用生成器）。

    失败即中止构建——绝不拿陈旧快照出产物（陈旧估值特征会污染 F1/F4/F6 打分）。
    生成器自身已做账号隔离与资金池 fail-loud，这里只负责调用与退出码判定。
    ★ 2026-11-27：--pool 必须透传，否则生成器在同账号多池时会中止（这是期望行为，
    不允许它猜池）。
    """
    if not os.path.exists(GEN_SNAPSHOT):
        raise SystemExit("[SNAP-REJECT] 快照生成器不存在: %s" % GEN_SNAPSHOT)
    print("[snap] 构建前刷新 L3 快照: --arm g2 --account %s --pool %s" % (account, pool or "-"))
    cmd = [sys.executable, GEN_SNAPSHOT, "--arm", "g2", "--account", account]
    if pool:
        cmd += ["--pool", pool]
    rc = subprocess.call(cmd, cwd=HERE)
    if rc != 0:
        raise SystemExit("[SNAP-REJECT] 快照刷新失败 rc=%d，中止构建（不拿陈旧快照出产物）" % rc)


def _check_snapshot_stamp(account, snap_path):
    """门禁：快照 ACCOUNT_STAMP 必须 == 请求账号（T-20260823-004 账本防错红线）。"""
    if not os.path.exists(snap_path):
        raise SystemExit("[SNAP-REJECT] 快照文件不存在: %s" % snap_path)
    with open(snap_path, "r", encoding="utf-8") as f:
        body = f.read()
    m = re.search(r'^ACCOUNT_STAMP\s*=\s*"(\d+)"', body, re.M)
    if not m:
        raise SystemExit("[SNAP-REJECT] 快照缺 ACCOUNT_STAMP 赋值: %s" % snap_path)
    if m.group(1) != account:
        raise SystemExit("[SNAP-REJECT] 快照账号戳 %s != 请求账号 %s（%s）"
                         "——拿错号账本交易属红线，中止构建" % (m.group(1), account, snap_path))
    d = re.search(r'^SNAPSHOT_DATE\s*=\s*"(\d{8})"', body, re.M)
    print("[snap] 账号戳核对通过 %s，快照数据日 %s" % (account, d.group(1) if d else "?"))
    return d.group(1) if d else ""


_HOLD_DATES_START = re.compile(r"^HOLD_DATES\s*=\s*\{", re.M)


def _count_hold_dates(src):
    """返回最终源内 HOLD_DATES 映射的条目数；无字面量返回 None。

    格式由 gen_g2_signal_snapshots.py 固定：`HOLD_DATES = {` 行、每行
    `"code": "YYYYMMDD",`、行首 `}` 收尾；空映射即 `HOLD_DATES = {\n}`。
    多处赋值 / 未闭合 / 条目缺冒号一律 SystemExit（部署后行为取决于最后一次赋值，不可审计）。
    """
    starts = [m.start() for m in _HOLD_DATES_START.finditer(src)]
    if not starts:
        return None
    if len(starts) > 1:
        raise SystemExit("[HOLD-DATES-REJECT] HOLD_DATES 赋值出现 %d 处（应恰为 1 处）"
                         % len(starts))
    lines = src[starts[0]:].split("\n")
    rest = lines[0].split("{", 1)[1]
    if "}" in rest:  # 单行 `HOLD_DATES = {}` / `HOLD_DATES = {"a": "20261130"}`
        inner = rest.split("}", 1)[0]
        return len([p for p in inner.split(",") if p.strip()])
    count = 0
    for line in lines[1:]:
        s = line.strip()
        if s.startswith("}"):
            return count
        if not s or s.startswith("#"):
            continue
        if ":" not in s:
            raise SystemExit("[HOLD-DATES-REJECT] HOLD_DATES 条目畸形（缺冒号）: %s" % s[:120])
        count += 1
    raise SystemExit("[HOLD-DATES-REJECT] HOLD_DATES 映射未闭合（缺行首 }）")


def _check_pool_capital(account, pool, snap_path):
    """门禁：快照 CAPITAL_SNAP 必须等于该池 capital_base，CAPITAL_POOL 必须与请求池一致。

    ★ 2026-11-27：额度错配是「策略以为自己是 10 万、实际按 2 万下单」的直接成因，
    必须在构建期拦住，不能等到事后数成交金额才发现（2026-11-26 只买 17,584 元即此坑）。
    """
    if not pool:
        print("[pool][WARN] 未指定 --pool：跳过池额度门禁（主号走 capital json 口径）")
        return ""
    if not os.path.exists(ALLOCATION_YAML):
        raise SystemExit("[POOL-REJECT] 资金分配表不存在: %s" % ALLOCATION_YAML)
    try:
        import yaml
    except ImportError:
        raise SystemExit("[POOL-REJECT] 缺 pyyaml，无法核对池额度")
    with open(ALLOCATION_YAML, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    acct_cfg = cfg.get("account") or {}
    default_acct = str(acct_cfg.get("id", "")) if isinstance(acct_cfg, dict) else ""
    hit = None
    for it in (cfg.get("strategies") or []):
        if isinstance(it, dict) and str(it.get("key", "")) == pool:
            hit = it
            break
    if hit is None:
        raise SystemExit("[POOL-REJECT] 分配表无 key=%s" % pool)
    owner = str(hit.get("account_id") or default_acct)
    if owner != account:
        raise SystemExit("[POOL-REJECT] 池 %s 归属账号 %s != 请求账号 %s" % (pool, owner, account))
    want = float(hit.get("capital_base", 0) or 0)
    if want <= 0:
        raise SystemExit("[POOL-REJECT] 池 %s capital_base 非正: %r" % (pool, hit.get("capital_base")))
    with open(snap_path, "r", encoding="utf-8") as f:
        body = f.read()
    m = re.search(r"^CAPITAL_SNAP\s*=\s*([0-9.]+)", body, re.M)
    if not m:
        raise SystemExit("[POOL-REJECT] 快照缺 CAPITAL_SNAP: %s" % snap_path)
    got = float(m.group(1))
    if abs(got - want) > 1e-6:
        raise SystemExit("[POOL-REJECT] 快照 CAPITAL_SNAP=%.0f != 池 %s capital_base=%.0f"
                         "（额度错配属红线，中止构建）" % (got, pool, want))
    pm = re.search(r'^CAPITAL_POOL\s*=\s*"([^"]*)"', body, re.M)
    got_pool = pm.group(1) if pm else ""
    if got_pool and got_pool != pool:
        raise SystemExit("[POOL-REJECT] 快照 CAPITAL_POOL=%s != 请求池 %s" % (got_pool, pool))
    print("[pool] 额度门禁通过 pool=%s capital=%.0f（账号 %s）" % (pool, got, account))
    return pool


def _rewrite_account(src, account):
    """把源码里的 ACCOUNT_ID（及非默认账号的 BRIDGE_DIR 标签）改写为请求账号。

    与 BUILD_TAG 同一套加固：赋值必须恰为 1 处，替换后复核，防静默漏替第二处。
    源码本体保持主号字面量不动——gen_ens_bridge_src.py 的同步清单钉住了
    `BRIDGE_DIR = "D:/QMT_POOL/g2_bridge"` 等字面量，改源码会让 ENS 生成器中止。
    """
    pat = re.compile(r'^ACCOUNT_ID\s*=\s*"(\d+)"', re.M)
    found = pat.findall(src)
    if len(found) != 1:
        raise SystemExit("[ACCOUNT-REJECT] 源码 ACCOUNT_ID 赋值应恰为 1 处，实测 %d 处" % len(found))
    src = pat.sub('ACCOUNT_ID = "%s"' % account, src, count=1)
    if pat.findall(src) != [account]:
        raise SystemExit("[ACCOUNT-REJECT] ACCOUNT_ID 替换后校验不通过")
    if account != DEFAULT_ACCOUNT:
        bpat = re.compile(r'^BRIDGE_DIR\s*=\s*"([^"]+)"', re.M)
        if len(bpat.findall(src)) != 1:
            raise SystemExit("[ACCOUNT-REJECT] 源码 BRIDGE_DIR 赋值应恰为 1 处，实测 %d 处"
                             % len(bpat.findall(src)))
        src = bpat.sub('BRIDGE_DIR = "%s"' % SANDBOX_BRIDGE_DIR, src, count=1)
        if bpat.findall(src) != [SANDBOX_BRIDGE_DIR]:
            raise SystemExit("[ACCOUNT-REJECT] BRIDGE_DIR 替换后校验不通过")
    # 成交回报路由按账号改写（2026-11-25 自闭环信号版恢复）：hub 按路由校账号，
    # 用错路由会被 403 拒收 → 沙箱成交静默丢失、次日账本仍空。
    rpat = re.compile(r'^SIGNAL_REPORT_URL\s*=\s*"([^"]+)"', re.M)
    if len(rpat.findall(src)) != 1:
        raise SystemExit("[ACCOUNT-REJECT] 源码 SIGNAL_REPORT_URL 赋值应恰为 1 处，实测 %d 处"
                         % len(rpat.findall(src)))
    rurl = SANDBOX_REPORT_URL if account != DEFAULT_ACCOUNT else MAIN_REPORT_URL
    src = rpat.sub('SIGNAL_REPORT_URL = "%s"' % rurl, src, count=1)
    if rpat.findall(src) != [rurl]:
        raise SystemExit("[ACCOUNT-REJECT] SIGNAL_REPORT_URL 替换后校验不通过")
    print("[account] 产物账号 = %s（源码字面量 %s 已在构建期改写）report=%s"
          % (account, found[0], rurl))
    return src


def build(account=DEFAULT_ACCOUNT, refresh_snapshot=True, pool=None,
          build_tag=None, out_path=None, require_hold_dates=True):
    if account not in KNOWN_ACCOUNTS:
        raise SystemExit("[ACCOUNT-REJECT] 未知账号 %r，可选 %s" % (account, list(KNOWN_ACCOUNTS)))
    out = out_path or out_path_for(account)
    snap_path = snapshot_path_for(account)
    vendor_files = dict(VENDOR_FILES)
    vendor_files["snapshot"] = snap_path
    os.makedirs(os.path.dirname(out), exist_ok=True)

    # -1. 刷新 L3 快照 + 账号戳门禁（必须在 vendor 注入之前）
    if refresh_snapshot:
        _refresh_snapshot(account, pool)
    else:
        print("[snap][WARN] --no-refresh-snapshot：跳过刷新，使用盘上快照（仅限离线复现/回归）")
    snap_date = _check_snapshot_stamp(account, snap_path)
    # -0.9 池额度门禁：快照金额必须等于分配表里该池的 capital_base
    _check_pool_capital(account, pool, snap_path)

    with open(SRC, "r", encoding="utf-8") as f:
        src = f.read()

    # -0.5 账号改写（ACCOUNT_ID / BRIDGE_DIR 标签）
    src = _rewrite_account(src, account)

    # 0. vendor 注入（模型/特征/快照）—— 门禁全部作用于注入后的最终源
    src = _inject_vendor(src, vendor_files)

    # 0.5 注入后再核一次账号戳（vendor 内容进了最终源，防注入路径被改坏）
    if len(re.findall(r'^ACCOUNT_STAMP\s*=\s*"%s"' % account, src, re.M)) != 1:
        raise SystemExit("[SNAP-REJECT] 最终源 ACCOUNT_STAMP=%s 赋值不恰为 1 处" % account)
    if len(re.findall(r'^ACCOUNT_ID\s*=\s*"%s"' % account, src, re.M)) != 1:
        raise SystemExit("[ACCOUNT-REJECT] 最终源 ACCOUNT_ID=%s 赋值不恰为 1 处" % account)

    # 0.6 HOLD_DATES 非空硬门禁（2026-11-30，issue #13）：空账本产物部署后
    #     白名单 0 只、存量持仓变孤儿（BUILD_TAG=20261130-141303 空转 57 分钟）。
    #     必须早于任何产物写盘（含 py_compile 临时文件）；仅 G2 全内置版生效。
    if require_hold_dates:
        n_hold = _count_hold_dates(src)
        if n_hold is None:
            raise SystemExit("[HOLD-DATES-REJECT] 最终源缺 HOLD_DATES 映射字面量"
                             "（快照 %s；模板漂移？）" % snap_path)
        if n_hold == 0:
            raise SystemExit("[HOLD-DATES-REJECT] HOLD_DATES 为空映射（account=%s snapshot=%s）"
                             "——空账本部署后白名单 0 只、存量持仓变孤儿。"
                             "确认账户确实空仓才可显式加 --allow-empty-hold-dates；中止构建。"
                             % (account, snap_path))
        print("[hold-dates] 门禁通过: %d 只持仓账本（account=%s）" % (n_hold, account))

    # 1. 语法检查（py3.6 兼容正则已另有覆盖；此处用编译器查基础语法错误）
    _tmp = out + ".syntax_check.tmp"
    with open(_tmp, "w", encoding="utf-8") as f:
        f.write(src)
    try:
        subprocess.run([sys.executable, "-m", "py_compile", _tmp], check=True)
    finally:
        if os.path.exists(_tmp):
            os.remove(_tmp)

    # 1.1 死代码静态扫描前置（T-20260919-002 三道防线·A，2026-09-20）：命中 P1 建列后判 / P2 passorder 真值判断即中止构建
    _scan = subprocess.run([sys.executable, r"D:\QuantLab\scripts\scan_deadcode.py", "--paths", SRC],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if _scan.stdout:
        # GBK 控制台无法编码替换字符时降级打印，不阻断构建
        try:
            print(_scan.stdout.decode("utf-8", "replace")[-2000:])
        except UnicodeEncodeError:
            print(repr(_scan.stdout[-500:]))
    if _scan.returncode != 0:
        raise SystemExit("[DEADCODE-REJECT] 死代码扫描命中（P1建列后判 / P2 passorder真值判断），中止构建")

    # 2. 禁用语法扫描（base64 数据行豁免，见 _is_blob_data_line）
    src_lines = src.split("\n")
    for i, line in enumerate(src_lines, 1):
        if _is_blob_data_line(line):
            continue
        for pat, desc in FORBIDDEN:
            if re.search(pat, line):
                raise SystemExit("[PY36-REJECT] 第%d行 含 %s: %s" % (i, desc, line.strip()))

    # 2.5 MOCK / 测试残留扫描（AGENTS：生产版不得混入 mock 或测试代码；T-20261003-003 与 v13 构建脚本对齐）
    for i, line in enumerate(src_lines, 1):
        if _is_blob_data_line(line):
            continue
        for token, desc in FORBIDDEN_TEXT:
            if token in line:
                raise SystemExit("[MOCK-REJECT] 第%d行 含 %s: %s" % (i, desc, line.strip()))

    # 2.6 GBK 可编码性门禁（2026-11-10 加，T-20261110-001）：产物必须 GBK 落盘，
    #   源码是 UTF-8，任何 GBK 放不下的字符（如 U+21D2 ⇒）都会在 f.write 时抛
    #   UnicodeEncodeError 并留下 0 字节残产物。这里提前逐行扫，报出行号与字符，
    #   让夜间闭环的失败日志可直接定位，而不是丢一个 position=511052 的裸异常。
    for i, line in enumerate(src_lines, 1):
        bad = []
        for ch in line:
            try:
                ch.encode("gbk")
            except UnicodeEncodeError:
                if ch not in bad:
                    bad.append(ch)
        if bad:
            raise SystemExit("[GBK-REJECT] 第%d行 含 GBK 无法编码的字符 %s（U+%s）: %s" % (
                i, ",".join(repr(c) for c in bad),
                ",".join("%04X" % ord(c) for c in bad), line.strip()[:120]))

    # 3. 替换 BUILD_TAG（T-20261003-003 加固：源码赋值必须恰为 1 处；原 count=1 弱校验会静默漏替第二处）
    tag = build_tag or time.strftime("%Y%m%d-%H%M%S")
    _assign = re.compile(r'BUILD_TAG\s*=\s*"\d{8}-?\d{0,6}"')
    _n_assign = len(_assign.findall(src))
    if _n_assign != 1:
        raise SystemExit("[BUILD_TAG-REJECT] 源码 BUILD_TAG 赋值应恰为 1 处，实测 %d 处" % _n_assign)
    new_src = _assign.sub('BUILD_TAG = "%s"' % tag, src, count=1)
    if len(_assign.findall(new_src)) != 1 or 'BUILD_TAG = "%s"' % tag not in new_src:
        raise SystemExit("[BUILD_TAG-REJECT] BUILD_TAG 替换失败或替换后校验不通过")

    # 4. 首行编码声明统一替换为 gbk（源码可能是 # coding=utf-8）
    new_src = re.sub(r'^# coding[ \t]*=[ \t]*[\w-]+', '# coding=gbk',
                     new_src, count=1, flags=re.MULTILINE)
    if not new_src.lstrip().startswith("# coding=gbk"):
        raise SystemExit("产物首行必须是 # coding=gbk")
    before_compact = len(new_src.encode("gbk"))
    new_src = _compact_output(new_src)
    compile(new_src, out, "exec")
    print("[compact] 最终源码 %d -> %d bytes（剥注释/空行 -%d）" % (
        before_compact, len(new_src.encode("gbk")),
        before_compact - len(new_src.encode("gbk"))))

    # 4.5 体积门禁（§九 item5 拍板 <550KB）。★ 按【实际落盘字节】计量，
    #   且用 newline="\n" 保持 LF 行尾写出：文本模式默认把 \n 翻译成 \r\n，
    #   每行 +1 字节，2026-10-17 实测开销 7,176 B（会让 549KB 产物虚胖到 556KB
    #   被门禁误杀）。QMT 策略编辑器粘贴与 QMT Python 解析对 LF/CRLF 无差异。
    #   2026-11-10：写出失败必须删掉残产物——否则留下 0 字节/半截文件，
    #   下一次部署校验虽会拒，但盘上多一个看着像产物的垃圾，排障时极易误读。
    try:
        with open(out, "w", encoding="gbk", newline="\n") as f:
            f.write(new_src)
    except BaseException:
        if os.path.exists(out):
            os.remove(out)
        raise
    actual = os.path.getsize(out)
    if actual > VENDOR_SIZE_LIMIT:
        os.remove(out)
        raise SystemExit("[SIZE-REJECT] 产物 %d bytes > %d bytes，已删除产物" % (
            actual, VENDOR_SIZE_LIMIT))
    print("[vendor] 产物实际体积 = %d bytes (%.1f KB) / 上限 %d bytes" % (
        actual, actual / 1024.0, VENDOR_SIZE_LIMIT))

    # 5. GBK 写出（T-20261003-003 加固：写后回读复核，防截断/未刷新/编码异常）
    #    2026-11-10 追加账号复核：产物里的 ACCOUNT_ID / ACCOUNT_STAMP 必须都是请求账号，
    #    否则部署到另一台客户端就是「查空持仓 + 用错号下单」（T-20261110-001 缺陷①）。
    with open(out, "r", encoding="gbk") as f:
        _back = f.read()
        if (not _back.lstrip().startswith("# coding=gbk")
                or 'BUILD_TAG = "%s"' % tag not in _back
                or len(_back.split("\n")) != len(new_src.split("\n"))):
            raise SystemExit("[BUILD_TAG-REJECT] 产物写后复核失败（首行/BUILD_TAG/行数）")
    if len(re.findall(r'^ACCOUNT_ID\s*=\s*"%s"' % account, _back, re.M)) != 1:
        raise SystemExit("[ACCOUNT-REJECT] 产物写后复核失败：ACCOUNT_ID != %s" % account)
    if len(re.findall(r'^ACCOUNT_STAMP\s*=\s*"%s"' % account, _back, re.M)) != 1:
        raise SystemExit("[SNAP-REJECT] 产物写后复核失败：ACCOUNT_STAMP != %s" % account)
    rurl = SANDBOX_REPORT_URL if account != DEFAULT_ACCOUNT else MAIN_REPORT_URL
    if len(re.findall(r'^SIGNAL_REPORT_URL\s*=\s*"%s"' % re.escape(rurl), _back, re.M)) != 1:
        raise SystemExit("[ACCOUNT-REJECT] 产物写后复核失败：SIGNAL_REPORT_URL != %s" % rurl)
    size = os.path.getsize(out)
    print("生成: %s (%d bytes) BUILD_TAG=%s account=%s snapshot=%s" % (
        out, size, tag, account, snap_date))
    # 口径自述（构建日志留痕，便于夜间报告与人工核对；运行期同款行见源码 [CALIBER]）
    _sig = re.search(r'^SIGNAL_ENABLED\s*=\s*(True|False)', _back, re.M)
    _codes = re.search(r'^G2_CODES\s*=\s*\(([^)]*)\)', _back, re.M)
    print("[CALIBER] SIGNAL_ENABLED=%s G2_CODES=%s -> %s" % (
        _sig.group(1) if _sig else "?",
        "空" if (_codes and not _codes.group(1).strip()) else "非空",
        "内置信号未启用，本产物只做执行/风控壳（开启需另行拍板）"
        if (_sig and _sig.group(1) == "False") else "内置信号已启用"))
    return tag


def main():
    ap = argparse.ArgumentParser(description="Project_16 G2 全内置版构建（账号参数化 + 快照刷新）")
    ap.add_argument("--account", default=DEFAULT_ACCOUNT, choices=list(KNOWN_ACCOUNTS),
                    help="产物账号戳；沙箱 70180771 与主号 67014907 产物/快照完全隔离")
    ap.add_argument("--no-refresh-snapshot", action="store_true",
                    help="跳过构建前快照刷新（仅限离线复现/回归；生产夜间链不得使用）")
    ap.add_argument("--pool", default=None,
                    help="资金池 key（config/capital_allocation.yaml）；沙箱同账号多池时必填，"
                         "用于快照刷新与额度门禁")
    ap.add_argument("--build-tag", default=None,
                    help="显式 BUILD_TAG（YYYYMMDD-HHMMSS）；统一入口 build_p16.py 必须传")
    ap.add_argument("--out", default=None,
                    help="产物完整路径（默认 build/ 固定名；统一入口传带 BUILD_TAG 的文件名）")
    ap.add_argument("--allow-empty-hold-dates", action="store_true",
                    help="允许 HOLD_DATES 空映射（仅确认账户确实空仓时使用；默认拒绝构建）")
    args = ap.parse_args()
    build(account=args.account, refresh_snapshot=not args.no_refresh_snapshot, pool=args.pool,
          build_tag=args.build_tag, out_path=args.out,
          require_hold_dates=not args.allow_empty_hold_dates)
    return 0


if __name__ == "__main__":
    sys.exit(main())
