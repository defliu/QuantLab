# -*- coding: utf-8 -*-
r"""全内置版账号隔离 + 快照刷新链 + 账号门禁 回归（2026-11-10，T-20261110-001）。

为什么必须测：沙箱全内置版此前把 ACCOUNT_ID 写死主号 67014907，却被夜间闭环部署到
沙箱 70180771 客户端。症状是**静默**的——position/order 全查空 → 白名单空 → 永久 passive，
日志每天照常打 HEART、夜间闭环照常报 PASS，看着「正常运行」实则是空壳；一旦解除被动，
passorder 还会用错号（废单）。这类缺陷不抛异常，只能靠门禁 + 回归钉住。

覆盖五组：
  A  qmt_autodeploy 产物账号 vs 目标客户端账号门禁（含路径归一、无法判定的放行边界）
  B  build_p16_g2_selfcontained 账号改写 / 快照账号戳 / GBK 可编码性 / 命名隔离
  C  gen_g2_signal_snapshots 沙箱资金池只认分配表、fail-loud、绝不读主号账本
  D  qmt_nightly --build-arg 透传 + qmt_nightly_deploy.ps1 接线与 BOM
  E  盘上真实沙箱产物核对（只读，不构建不部署）

运行: D:\Python311\python.exe _test_selfcontained_account.py
"""
import os
import re
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass

import qmt_autodeploy as ad              # noqa: E402
import build_p16_g2_selfcontained as bd   # noqa: E402
import qmt_nightly as qn                  # noqa: E402

fails = []
_nchecks = [0]


def check(name, cond, info=""):
    _nchecks[0] += 1
    suffix = ("  " + str(info)) if info else ""
    if cond:
        print("  OK   " + name + suffix)
    else:
        print("  FAIL " + name + suffix)
        fails.append(name)


def expect_exit(name, fn, code=3):
    """fn 必须 SystemExit；code 为 int 时还要求退出码相等，code=None 表示只要求退出
    （构建/生成器用 raise SystemExit("文案")，其 .code 是字符串不是数字）。"""
    try:
        fn()
    except SystemExit as e:
        check(name, code is None or e.code == code)
        return
    except Exception as e:
        check(name + " (抛了非 SystemExit: %r)" % e, False)
        return
    check(name + " (竟然放行了)", False)


SBX = r"D:\QMT交易端模拟"
PROD = r"D:\国金QMT交易端模拟"
FORBIDDEN = r"D:\国金证券QMT交易端"

print("\n[A] qmt_autodeploy 账号门禁")
# ---- 客户端 -> 账号映射与路径归一（与 is_gate_exempt 同款坑：外部路径必须先归一）----
check("A1 沙箱映射 70180771", ad.expected_account(SBX) == "70180771")
check("A2 主号映射 67014907", ad.expected_account(PROD) == "67014907")
check("A3 正斜杠归一", ad.expected_account("D:/QMT交易端模拟") == "70180771")
check("A4 尾反斜杠归一", ad.expected_account(SBX + "\\") == "70180771")
check("A5 尾正斜杠归一", ad.expected_account("D:/QMT交易端模拟/") == "70180771")
check("A6 大小写不敏感", ad.expected_account("d:\\QMT交易端模拟") == "70180771")
check("A7 子目录不算同一客户端", ad.expected_account(SBX + r"\python") is None)
check("A8 前缀陷阱 X2 不误匹配", ad.expected_account(r"D:\QMT交易端模拟X") is None)
check("A9 未知客户端返回 None", ad.expected_account(r"D:\不存在的客户端") is None)
check("A10 空/None 不崩", ad.expected_account("") is None and ad.expected_account(None) is None)
check("A11 交易版不在映射表（且另有硬拒）",
      ad.expected_account(FORBIDDEN) is None and ad.is_forbidden_client(FORBIDDEN))

# ---- 产物账号 vs 客户端账号 ----
P_SBX = '# coding=gbk\nBUILD_TAG = "20261110-000000"\nACCOUNT_ID = "70180771"\nACCOUNT_STAMP = "70180771"\n'
P_PROD = '# coding=gbk\nBUILD_TAG = "20261110-000000"\nACCOUNT_ID = "67014907"\nACCOUNT_STAMP = "67014907"\n'
check("A12 沙箱产物部署沙箱放行", ad.check_product_account(P_SBX, SBX) == "70180771")
check("A13 主号产物部署主号放行", ad.check_product_account(P_PROD, PROD) == "67014907")
expect_exit("A14 主号产物部署沙箱必须拒（本次事故形态）",
            lambda: ad.check_product_account(P_PROD, SBX))
expect_exit("A15 沙箱产物部署主号必须拒",
            lambda: ad.check_product_account(P_SBX, PROD))
check("A16 未知客户端只 WARN 放行（无法判定）",
      ad.check_product_account(P_SBX, r"D:\新客户端") == "70180771")
check("A17 无 ACCOUNT_ID 的探针产物跳过门禁",
      ad.check_product_account('# coding=gbk\nBUILD_TAG = "x"\nprint(1)\n', SBX) is None)
expect_exit("A18 ACCOUNT_ID 与 ACCOUNT_STAMP 自相矛盾必须拒",
            lambda: ad.check_product_account(
                'ACCOUNT_ID = "70180771"\nACCOUNT_STAMP = "67014907"\n', SBX))
expect_exit("A19 ACCOUNT_ID 多处且不一致必须拒",
            lambda: ad.check_product_account(
                'ACCOUNT_ID = "70180771"\nACCOUNT_ID = "67014907"\n', SBX))
# 门禁必须在 dry-run 之前 ⇒ 演练也能抓到错配；且在落盘之前 ⇒ 绝不写错号产物
_ad_src = open(ad.__file__, encoding="utf-8").read()
check("A20 账号门禁在 check_model_seeded 之前",
      _ad_src.index("check_product_account(raw.decode") < _ad_src.index("check_model_seeded(args.qmt_dir"))
check("A21 账号门禁在 dry-run 返回之前",
      _ad_src.index("check_product_account(raw.decode") < _ad_src.index("if args.dry_run:"))
check("A22 账号门禁在 backup_previous 之前",
      _ad_src.index("check_product_account(raw.decode") < _ad_src.index("backup_previous(args.qmt_dir, args.model)"))
check("A23 交易版硬拒仍在一切之前",
      _ad_src.index("if is_forbidden_client(args.qmt_dir)") < _ad_src.index("check_product_account(raw.decode"))
check("A24 --build-arg 已声明且透传给构建脚本",
      '"--build-arg"' in _ad_src and "[sys.executable, script] + list(args.build_arg)" in _ad_src)

print("\n[B] 构建脚本账号/快照/GBK 门禁")
check("B1 默认产物名不带后缀",
      bd.out_path_for("67014907") == os.path.join(HERE, "build", "strategy_p16_g2_selfcontained.py"))
check("B2 沙箱产物名带账号后缀",
      bd.out_path_for("70180771").endswith("strategy_p16_g2_selfcontained_70180771.py"))
check("B3 默认快照名不带后缀",
      bd.snapshot_path_for("67014907").endswith("_g2_signal_snapshots.py"))
check("B4 沙箱快照名带账号后缀",
      bd.snapshot_path_for("70180771").endswith("_g2_signal_snapshots_70180771.py"))
check("B5 两号产物路径互不相同", bd.out_path_for("67014907") != bd.out_path_for("70180771"))
check("B6 两号快照路径互不相同",
      bd.snapshot_path_for("67014907") != bd.snapshot_path_for("70180771"))
expect_exit("B7 未知账号必须拒", lambda: bd.build(account="99999999"), code=None)

_tmp = tempfile.mkdtemp(prefix="p16_acct_")
try:
    snap_ok = os.path.join(_tmp, "ok.py")
    with open(snap_ok, "w", encoding="utf-8") as f:
        f.write('SNAPSHOT_DATE = "20261109"\nACCOUNT_STAMP = "70180771"\n')
    check("B8 快照账号戳相符放行", bd._check_snapshot_stamp("70180771", snap_ok) == "20261109")
    expect_exit("B9 快照账号戳不符必须拒",
                lambda: bd._check_snapshot_stamp("67014907", snap_ok), code=None)
    try:
        bd._check_snapshot_stamp("70180771", os.path.join(_tmp, "missing.py"))
        check("B10 快照文件缺失必须拒", False)
    except SystemExit:
        check("B10 快照文件缺失必须拒", True)
    snap_nostamp = os.path.join(_tmp, "nostamp.py")
    with open(snap_nostamp, "w", encoding="utf-8") as f:
        f.write('SNAPSHOT_DATE = "20261109"\n')
    try:
        bd._check_snapshot_stamp("70180771", snap_nostamp)
        check("B11 快照缺 ACCOUNT_STAMP 必须拒", False)
    except SystemExit:
        check("B11 快照缺 ACCOUNT_STAMP 必须拒", True)
finally:
    import shutil
    shutil.rmtree(_tmp, ignore_errors=True)

# ---- ACCOUNT_ID 改写：恰一处 + 替换后复核 ----
SRC_ONE = 'BRIDGE_DIR = "D:/QMT_POOL/g2_bridge"\nACCOUNT_ID = "67014907"\n'
out = bd._rewrite_account(SRC_ONE, "70180771")
check("B12 改写为沙箱账号", 'ACCOUNT_ID = "70180771"' in out and 'ACCOUNT_ID = "67014907"' not in out)
check("B13 沙箱桥目录标签同步改写", bd.SANDBOX_BRIDGE_DIR in out and "g2_bridge" not in out)
out2 = bd._rewrite_account(SRC_ONE, "67014907")
check("B14 默认账号保留主号桥目录（gen_ens 同步清单钉住该字面量）",
      'BRIDGE_DIR = "D:/QMT_POOL/g2_bridge"' in out2)
try:
    bd._rewrite_account(SRC_ONE + 'ACCOUNT_ID = "67014907"\n', "70180771")
    check("B15 ACCOUNT_ID 两处必须拒（防静默漏替）", False)
except SystemExit:
    check("B15 ACCOUNT_ID 两处必须拒（防静默漏替）", True)
try:
    bd._rewrite_account('print(1)\n', "70180771")
    check("B16 源码缺 ACCOUNT_ID 必须拒", False)
except SystemExit:
    check("B16 源码缺 ACCOUNT_ID 必须拒", True)

# ---- GBK 可编码性门禁：源码里的 U+21D2 曾让构建在写盘时才炸并留 0 字节残产物 ----
_bsrc = open(bd.__file__, encoding="utf-8").read()
check("B17 GBK 门禁存在且报行号", "[GBK-REJECT]" in _bsrc and "ch.encode(\"gbk\")" in _bsrc)
check("B18 GBK 门禁在写盘之前",
      _bsrc.index("[GBK-REJECT]") < _bsrc.index('with open(out, "w", encoding="gbk"'))
check("B19 写盘失败清理残产物", "except BaseException:" in _bsrc and "os.remove(out)" in _bsrc)
check("B20 快照刷新在 vendor 注入之前",
      _bsrc.index("_refresh_snapshot(account)") < _bsrc.index("src = _inject_vendor(src, vendor_files)"))
check("B21 刷新失败即中止（不拿陈旧快照出产物）", "[SNAP-REJECT] 快照刷新失败" in _bsrc)
check("B22 逃生阀存在且默认关闭",
      "--no-refresh-snapshot" in _bsrc and "refresh_snapshot=True" in _bsrc)
check("B23 构建脚本 stdout 有编码兜底（防产物写成功后仍非 0 退出）",
      'sys.stdout.reconfigure(errors="replace")' in _bsrc)
# 源码本体不得含 GBK 放不下的字符（本次就是注释里的 ⇒ 炸的）
_src_txt = open(bd.SRC, encoding="utf-8").read()
_bad = []
for _i, _l in enumerate(_src_txt.split("\n"), 1):
    for _ch in _l:
        try:
            _ch.encode("gbk")
        except UnicodeEncodeError:
            _bad.append((_i, _ch))
check("B24 策略源码全部可 GBK 编码（实测坏字符 %d 个）" % len(_bad), not _bad)

print("\n[C] 快照生成器沙箱资金池隔离")
import gen_g2_signal_snapshots as gen     # noqa: E402
check("C1 默认账号仍是主号（不改动既有口径）", gen.DEFAULT_ACCOUNT == "67014907")
check("C2 沙箱账号在已知集合内", "70180771" in gen.KNOWN_ACCOUNTS)
check("C3 资金池唯一事实源指向分配表",
      gen.ALLOCATION_YAML.endswith(os.path.join("config", "capital_allocation.yaml")))
check("C4 沙箱 key = g2_exec_sandbox", gen.SANDBOX_CAPITAL_KEY == "g2_exec_sandbox")
_real_cap = gen._sandbox_capital("70180771")
check("C5 真实分配表读出 2 万（不是 10 万默认）", _real_cap == 20000.0)
expect_exit("C6 账号与分配表不符必须中止",
            lambda: gen._sandbox_capital("67014907"), code=None)

_tmp2 = tempfile.mkdtemp(prefix="p16_cap_")
try:
    import yaml
    y = os.path.join(_tmp2, "alloc.yaml")
    _orig = gen.ALLOCATION_YAML
    # C7 缺 key -> 中止（绝不回退 START_CAPITAL）
    with open(y, "w", encoding="utf-8") as f:
        yaml.safe_dump({"strategies": [{"key": "other", "capital_base": 100000,
                                       "account_id": "70180771"}]}, f)
    gen.ALLOCATION_YAML = y
    try:
        gen._sandbox_capital("70180771")
        check("C7 分配表缺 key 必须中止（不回退 10 万）", False)
    except SystemExit:
        check("C7 分配表缺 key 必须中止（不回退 10 万）", True)
    # C8 capital_base 非正 -> 中止
    with open(y, "w", encoding="utf-8") as f:
        yaml.safe_dump({"strategies": [{"key": "g2_exec_sandbox", "capital_base": 0,
                                       "account_id": "70180771"}]}, f)
    try:
        gen._sandbox_capital("70180771")
        check("C8 capital_base 非正必须中止", False)
    except SystemExit:
        check("C8 capital_base 非正必须中止", True)
    # C9 分配表文件不存在 -> 中止
    gen.ALLOCATION_YAML = os.path.join(_tmp2, "nope.yaml")
    try:
        gen._sandbox_capital("70180771")
        check("C9 分配表缺失必须中止", False)
    except SystemExit:
        check("C9 分配表缺失必须中止", True)
    gen.ALLOCATION_YAML = _orig
finally:
    shutil.rmtree(_tmp2, ignore_errors=True)

_gsrc = open(gen.__file__, encoding="utf-8").read()
check("C10 沙箱 L3 账本走 sbx 专属路径（不读主号 hold_dates）",
      '"data", "rebalance_g2", "sbx", "g2_hold_dates.json"' in _gsrc)
check("C11 沙箱不读主号资金池文件", 'capital_file = None' in _gsrc)
check("C12 沙箱无互斥臂（ENS 已搁置）", 'oppo_rel = None' in _gsrc)
check("C13 生成器不再写死账号常量",
      not re.search(r'^ACCOUNT_ID\s*=\s*"\d+"', _gsrc, re.M))

print("\n[D] 夜间闭环透传与 ps1 接线")
_captured = {}


class _FakeProc(object):
    returncode = 0
    stdout = "BUILD_TAG=20261110-000000\n".encode("utf-8")


def _fake_run(cmd, **kw):
    _captured["cmd"] = cmd
    return _FakeProc()


_orig_run = qn.subprocess.run
try:
    qn.subprocess.run = _fake_run
    qn.run_autodeploy("build/x.py", "M", SBX, build="b.py",
                      extra=["--build-arg=--account", "--build-arg=70180771"])
finally:
    qn.subprocess.run = _orig_run
_cmd = _captured.get("cmd") or []
check("D1 --build 透传", "--build" in _cmd and "b.py" in _cmd)
check("D2 --build-arg 原样透传给 autodeploy",
      "--build-arg=--account" in _cmd and "--build-arg=70180771" in _cmd)
check("D3 目标客户端透传", SBX in _cmd)

_nsrc = open(qn.__file__, encoding="utf-8").read()
check("D4 loop 子命令声明了 --build-arg", '"--build-arg"' in _nsrc)
check("D5 cmd_loop 把 build_arg 拼进 extra（必须等号形式，见 F 组）",
      'extra.extend(["--build-arg=%s" % _ba])' in _nsrc
      and 'extra.extend(["--build-arg", _ba])' not in _nsrc)

_ps1 = os.path.join(HERE, "qmt_nightly_deploy.ps1")
_raw = open(_ps1, "rb").read()
_n = 0
while _raw[_n:_n + 3] == b"\xef\xbb\xbf":
    _n += 3
check("D6 ps1 BOM 恰好 1 个（AGENTS 硬规则）", _n // 3 == 1)
_ptxt = _raw.decode("utf-8-sig")
check("D7 ps1 部署沙箱账号产物",
      "build/strategy_p16_g2_selfcontained_70180771.py" in _ptxt)
check("D8 ps1 透传 --account 70180771 给构建脚本",
      '"--build-arg=--account", "--build-arg=70180771"' in _ptxt)
check("D9 ps1 不再用主号产物路径做 --product",
      not re.search(r'"--product",\s*"build/strategy_p16_g2_selfcontained\.py"', _ptxt))
check("D10 ps1 目标仍是沙箱客户端", '"--qmt-dir", "D:\\QMT交易端模拟"' in _ptxt)
check("D11 ps1 未触碰交易版", FORBIDDEN not in _ptxt)

print("\n[E] 盘上真实沙箱产物核对（只读）")
_prod_path = bd.out_path_for("70180771")
if os.path.exists(_prod_path):
    _praw = open(_prod_path, "rb").read()
    _pt = _praw.decode("gbk")
    check("E1 产物存在且非空", len(_praw) > 100000)
    check("E2 无 BOM + 首行 coding=gbk",
          _praw[:3] != b"\xef\xbb\xbf" and _pt.split("\n")[0].strip() == "# coding=gbk")
    check("E3 体积在 550KB 红线内", len(_praw) <= bd.VENDOR_SIZE_LIMIT)
    check("E4 ACCOUNT_ID 恰一处且为沙箱号",
          re.findall(r'^ACCOUNT_ID\s*=\s*"(\d+)"', _pt, re.M) == ["70180771"])
    check("E5 ACCOUNT_STAMP 恰一处且为沙箱号",
          re.findall(r'^ACCOUNT_STAMP\s*=\s*"(\d+)"', _pt, re.M) == ["70180771"])
    import datetime as _dt                                # noqa: E402
    _sm = re.search(r'^SNAPSHOT_DATE\s*=\s*"(\d{8})"', _pt, re.M)
    _snap_d = _dt.datetime.strptime(_sm.group(1), "%Y%m%d").date() if _sm else None
    # 夜间闭环每天重建快照，写死日期会在次日变成假红（2026-11-11 实测）。
    check("E6 快照数据日新鲜（<=14 天）",
          _snap_d is not None and 0 <= (_dt.date.today() - _snap_d).days <= 14,
          "snapshot=%s" % (_snap_d.isoformat() if _snap_d else "未注入"))
    check("E7 资金池 = 分配表 2 万", re.search(r'^CAPITAL_SNAP\s*=\s*20000\.0', _pt, re.M) is not None)
    check("E8 L3 期初账本空仓起步（沙箱不继承主号持仓）",
          re.search(r'^HOLD_DATES\s*=\s*\{\s*\}', _pt, re.M) is not None)
    check("E9 口径自述行存在（signal/risk_eval）", "[P16G2I][CALIBER]" in _pt)
    check("E10 HEART 带 signal= 字段（旁路可判口径）",
          "passive=%s signal=%s whitelist=%d" in _pt)
    check("E11 SIGNAL_ENABLED 仍为 False（未擅自改策略口径）",
          re.search(r'^SIGNAL_ENABLED\s*=\s*False', _pt, re.M) is not None)
    check("E12 产物可通过部署账号门禁", ad.check_product_account(_pt, SBX) == "70180771")
    expect_exit("E13 同一产物部署主号必须被门禁拒",
                lambda: ad.check_product_account(_pt, PROD))
else:
    check("E1 沙箱产物存在（先跑构建脚本）", False)

print("\n[F] --build-arg 透传形式 + deploy.result 分级（2026-11-11 T-20261111-001）")
import argparse as _ap                                  # noqa: E402


def _parse(argv):
    """复现 qmt_autodeploy 的 --build-arg / --qmt-dir 定义，不涉及任何文件与进程。"""
    p = _ap.ArgumentParser(prog="qmt_autodeploy.py")
    p.add_argument("--build-arg", action="append", default=[])
    p.add_argument("--qmt-dir", required=True)
    try:
        return p.parse_args(argv).build_arg
    except SystemExit as e:
        return "SystemExit(%s)" % e.code


_bad = _parse(["--build-arg", "--account", "--build-arg", "70180771", "--qmt-dir", SBX])
_good = _parse(["--build-arg=--account", "--build-arg=70180771", "--qmt-dir", SBX])
check("F1 空格形式触发 argparse expected one argument（事故形态复现）",
      _bad == "SystemExit(2)", str(_bad))
check("F2 等号形式还原出 ['--account','70180771']",
      _good == ["--account", "70180771"], str(_good))
check("F3 rc=0 -> PASS", qn.classify_deploy_rc(0) == "PASS")
check("F4 rc=2 且部署器明说时段闸 -> 拒绝（交易时段）",
      qn.classify_deploy_rc(2, "[FAIL] 当前处于交易时段（09:00-15:05），拒绝重启客户端")
      == "拒绝（交易时段）")
_argerr = "qmt_autodeploy.py: error: argument --build-arg: expected one argument"
check("F5 rc=2 且是 argparse 报错 -> 参数/用法错误（不再指向时段闸或客户端路径）",
      qn.classify_deploy_rc(2, _argerr) == "FAIL（部署器参数/用法错误 rc=2）",
      qn.classify_deploy_rc(2, _argerr))
check("F6 rc=2 且无输出 -> 也归参数/用法错误（保守不误导）",
      qn.classify_deploy_rc(2, "") == "FAIL（部署器参数/用法错误 rc=2）")
check("F7 rc=3/4/5 原分级不变",
      qn.classify_deploy_rc(3) == "FAIL（构建/产物）"
      and qn.classify_deploy_rc(4) == "FAIL（未出 BUILD_TAG）"
      and qn.classify_deploy_rc(5) == "FAIL（重启失败）")
check("F8 cmd_loop 调用 classify_deploy_rc（分级不再内联）",
      'deploy["result"] = classify_deploy_rc(rc, out)' in _nsrc)
_rps1 = open(os.path.join(HERE, "qmt_nightly_retry.ps1"), "rb").read()
_m = 0
while _rps1[_m:_m + 3] == b"\xef\xbb\xbf":
    _m += 3
check("F9 retry.ps1 BOM 恰好 1 个", _m // 3 == 1)
_rtxt = _rps1.decode("utf-8-sig")
check("F10 卡片新增「参数|用法」分支且指向 --build-arg 等号形式",
      '"参数|用法"' in _rtxt and "--build-arg=<值>" in _rtxt)
# 只在「$why = switch」这一段里找 default（文件前面还有别的 switch，取第一个会误判）
_why_pos = _rtxt.index("$why = switch")
_dm = re.search(r"^\s*default\s+\{", _rtxt[_why_pos:], re.M)
check("F11 新分支排在卡片分级 default 之前（switch -Regex 按顺序命中）",
      _dm is not None
      and (_rtxt.index('"参数|用法"') - _why_pos) < _dm.start())

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS (%d checks)" % _nchecks[0])
sys.exit(0)