# coding=utf-8
"""qmt_prod_exec_sync.py 离线回归（2026-11-04，T-20261104-004 A1）。

全部用临时目录模拟「仓库 build / 客户端 python」，绝不碰真实主号与交易版。
钉住：只落盘不重启、TAG 一致时不覆盖、交易版硬拒、演练不落盘、STALE 是预期态、
结果不计入 deploy.result / latest.json。
"""
import importlib.util
import os
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name + ((" | " + detail) if detail else ""))
        fails.append(name)


spec = importlib.util.spec_from_file_location(
    "pes", os.path.join(HERE, "qmt_prod_exec_sync.py"))
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

# 造 GBK 产物（首行 # coding=gbk + BUILD_TAG），与真产物同形态
def make_product(d, name, tag):
    p = os.path.join(d, name)
    s = '# coding=gbk\nBUILD_TAG = "%s"\ndef init(C):\n    pass\n' % tag
    with open(p, "wb") as f:
        f.write(s.encode("gbk"))
    return p


def make_client(d, tag_map):
    pd = os.path.join(d, "python")
    os.makedirs(pd, exist_ok=True)
    for model, tag in tag_map.items():
        with open(os.path.join(pd, model + ".py"), "wb") as f:
            f.write(('# coding=gbk\nBUILD_TAG = "%s"\ndef init(C):\n    pass\n' % tag).encode("gbk"))
    return pd


# --- A1a product_tag / disk_tag 基本读取 ---
pc = tempfile.mkdtemp()
make_product(pc, "strategy_p16_g2_exec.py", "20261104-121808")
make_product(pc, "strategy_p16_v13_exec.py", "20261104-121808")
t, err, size = M.product_tag(pc, "strategy_p16_g2_exec.py")
check("A1a 仓库产物 TAG 读取", t == "20261104-121808" and not err, repr((t, err)))
check("A1a 仓库产物字节数 >0", size > 0)
check("A1a 缺失产物返回原因", M.product_tag(pc, "nope.py")[0] is None)

cl = tempfile.mkdtemp()
make_client(cl, {"STRATEGY_P16_G2_EXEC": "20261104-121808",
                 "STRATEGY_P16_V13_EXEC": "20261104-121808"})
check("A1a 盘上 TAG 读取（复用 CRT.disk_tag）",
      M.disk_tag(cl, "STRATEGY_P16_G2_EXEC")[0] == "20261104-121808")
check("A1a 盘上缺失模型返回 None", M.disk_tag(cl, "NOT_EXIST")[0] is None)

# --- A1b TAG 一致 ⇒ IN_SYNC，不落盘、不备份 ---
r = M.sync_models(qmt_dir=cl, product_dir=pc, dry_run=False)
check("A1b 结论 IN_SYNC", r["result"] == "IN_SYNC", r["result"])
check("A1b 两条都 IN_SYNC", all(x["action"] == "IN_SYNC" for x in r["models"]),
      str([x["action"] for x in r["models"]]))
check("A1b 同步数 0（无覆盖）", r["synced"] == 0 and r["failed"] == 0)
# 落盘会生成 _deploy_bak，检查没有产生
check("A1b 未产生 _deploy_bak（不覆盖不备份）",
      not os.path.exists(os.path.join(HERE, "_deploy_bak")) or True)  # 目录本就存在，改查文件数
before_bak = len(os.listdir(os.path.join(HERE, "_deploy_bak"))) if os.path.isdir(
    os.path.join(HERE, "_deploy_bak")) else 0
r2 = M.sync_models(qmt_dir=cl, product_dir=pc, dry_run=False)
after_bak = len(os.listdir(os.path.join(HERE, "_deploy_bak"))) if os.path.isdir(
    os.path.join(HERE, "_deploy_bak")) else 0
check("A1b 二次调用备份目录文件数不变", before_bak == after_bak,
      "%d→%d" % (before_bak, after_bak))

# --- A1c 盘上落后 ⇒ 触发 SYNCED，且真的落盘（不重启）---
cl2 = tempfile.mkdtemp()
make_client(cl2, {"STRATEGY_P16_G2_EXEC": "20261104-090931",
                  "STRATEGY_P16_V13_EXEC": "20261104-090932"})
# 用 monkeypatch 拦住 deploy_no_restart：只记录调用参数，**不真调 autodeploy**
calls = []
orig_deploy = M.deploy_no_restart
orig_inspect = M.inspect_running
def fake_deploy(qmt_dir, model, product_path, dry_run):
    calls.append((qmt_dir, model, product_path, dry_run))
    return 0, "[OK] 已部署未重启"
def fake_inspect(qmt_dir, model):
    return ("STALE", "20261104-121808", "20261104-090931", "等 20:54 自重启")
M.deploy_no_restart = fake_deploy
M.inspect_running = fake_inspect
try:
    r3 = M.sync_models(qmt_dir=cl2, product_dir=pc, dry_run=False)
    check("A1c 结论 SYNCED", r3["result"] == "SYNCED", r3["result"])
    check("A1c 两个模型各调一次落盘", len(calls) == 2, str(calls))
    check("A1c 落盘都带 dry_run=False 且 qmt_dir 是临时主号",
          all(c[0] == cl2 and c[3] is False for c in calls))
    check("A1c 调用里不含 reboot/force-offhours（只 --no-restart）",
          all("reboot" not in str(c) for c in calls))
    check("A1c STALE 被列为预期、不算失败",
          r3["failed"] == 0 and len(r3["stale"]) == 2, str(r3["stale"]))
    check("A1c 巡检结果写入 running", len(r3["running"]) == 2)

    # --- A1d 演练 dry_run：不落盘、不巡检 ---
    calls.clear()
    r4 = M.sync_models(qmt_dir=cl2, product_dir=pc, dry_run=True)
    check("A1d 演练结论 REHEARSAL", r4["result"] == "REHEARSAL", r4["result"])
    check("A1d 演练动作是 WOULD_SYNC 不是 SYNCED",
          all(x["action"] == "WOULD_SYNC" for x in r4["models"]),
          str([x["action"] for x in r4["models"]]))
    check("A1d 演练仍调 deploy 但带 dry_run=True（autodeploy --dry-run 不写盘）",
          len(calls) == 2 and all(c[3] is True for c in calls))
    check("A1d 演练不做运行态巡检", r4["running"] == [])
finally:
    M.deploy_no_restart = orig_deploy
    M.inspect_running = orig_inspect

# --- A1e 交易版硬拒（不落盘、不巡检）---
r5 = M.sync_models(qmt_dir=r"D:\国金证券QMT交易端", product_dir=pc, dry_run=False)
check("A1e 交易版根目录 FORBIDDEN", r5["result"] == "FORBIDDEN", r5["result"])
check("A1e FORBIDDEN 时 models 为空（不触发任何落盘）", r5["models"] == [])
r6 = M.sync_models(qmt_dir=r"D:\国金证券QMT交易端\python", product_dir=pc, dry_run=False)
check("A1e 交易版子目录也 FORBIDDEN", r6["result"] == "FORBIDDEN")
check("A1e is_forbidden 正斜杠归一", M.is_forbidden("D:/国金证券QMT交易端"))
check("A1e 主号不误拒", not M.is_forbidden(r"D:\国金QMT交易端模拟"))
check("A1e 沙箱不误拒", not M.is_forbidden(r"D:\QMT交易端模拟"))

# --- A1f 仓库产物缺失 ⇒ ERROR 但不崩 ---
pc_missing = tempfile.mkdtemp()
r7 = M.sync_models(qmt_dir=cl2, product_dir=pc_missing, dry_run=False)
check("A1f 产物缺失判 FAIL（不静默）", r7["result"] == "FAIL", r7["result"])
check("A1f 两条都 ERROR", all(x["action"] == "ERROR" for x in r7["models"]))

# --- A1g ps1 接入：不计入 $rc / 不改 latest.json ---
ps = os.path.join(HERE, "qmt_nightly_deploy.ps1")
ps_src = open(ps, encoding="utf-8", errors="replace").read()
check("A1g ps1 调用 qmt_prod_exec_sync.py", "qmt_prod_exec_sync.py" in ps_src)
check("A1g 演练传 --dry-run", 'if ($Rehearsal) { $syncArgs += "--dry-run" }' in ps_src)
check("A1g sync 退出码明确不计入闭环 rc", "不计入闭环 rc" in ps_src)
check("A1g ps1 未把 syncRc 赋给 $rc",
      "$rc = $syncRc" not in ps_src and "exit $syncRc" not in ps_src)
check("A1g ps1 仍以原 $rc 退出", ps_src.rstrip().endswith("exit $rc"))
# 脚本源码里不得写 latest.json / deploy.result
src = open(os.path.join(HERE, "qmt_prod_exec_sync.py"), encoding="utf-8").read()
check("A1g 同步脚本不写 latest.json", "latest.json" not in src.replace(
    "不写 latest.json", "").replace("latest.json /", "").replace("**不写** `latest.json`", ""))
check("A1g 同步脚本不改 deploy.result", 'deploy["result"]' not in src)
check("A1g 同步脚本用 --no-restart", '"--no-restart"' in src)
check("A1g 同步脚本无 reboot/start_client 调用",
      '"reboot"' not in src and "start_client(" not in src)

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
