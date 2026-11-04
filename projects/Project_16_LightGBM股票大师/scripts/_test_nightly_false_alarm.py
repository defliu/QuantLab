# coding=utf-8
"""T-20261104-004 B5/B6 假警链修复回归（纯离线）。

B5 nightly_check.py:
  · resolve() 能把已记录的 FAIL 降级（修复腿成功后不再计 FAIL）；
  · B1 修复成功后 RESULT 里不再有 B1 的 FAIL；
  · E2 废弃文件桥文案不再写「桥可能停」。
B6 de_guard_runner.ps1:
  · 触发判据解析结论行的 `FAIL N`，N=0 不触发、N>0 触发；
  · 旧判据 `-match "FAIL"` 会命中「FAIL 0 / WARN 7」标题 ⇒ 已消除。
"""
import importlib.util
import os
import re
import sys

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
    "nc_b5", os.path.join(HERE, "nightly_check.py"))
NC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(NC)

# --- B5a resolve 基本语义 ---
NC.RESULT[:] = []
NC.log("B", "B1 面板最新日", "FAIL", "面板落后")
NC.log("B", "B1 修复-重刷面板", "PASS", "刷新后 2026-11-04")
check("B5a 修复前 FAIL 计数 = 1",
      len([r for r in NC.RESULT if r[2] == "FAIL"]) == 1)
ok = NC.resolve("B", "B1 面板最新日", "WARN", "已自愈")
check("B5a resolve 返回 True", ok is True)
check("B5a 降级后 FAIL 计数 = 0（不触发 DE）",
      len([r for r in NC.RESULT if r[2] == "FAIL"]) == 0)
check("B5a 降级后仍有 WARN 痕迹（不抹掉历史）",
      any(r[1] == "B1 面板最新日" and r[2] == "WARN" for r in NC.RESULT))
check("B5a 修复腿 PASS 不受影响",
      any(r[1] == "B1 修复-重刷面板" and r[2] == "PASS" for r in NC.RESULT))
check("B5a resolve 不存在的项返回 False",
      NC.resolve("X", "不存在的项", "PASS") is False)
check("B5a RESULT 长度不变（只改状态不追加）", len(NC.RESULT) == 2)

# --- B5b 真·未修复时仍保留 FAIL（不能一刀切降级）---
NC.RESULT[:] = []
NC.log("B", "B1 面板最新日", "FAIL", "面板落后")
NC.log("B", "B1 修复-重刷面板", "FAIL", "刷新也失败")
check("B5b 修复失败时 FAIL 仍保留（真故障要报警）",
      len([r for r in NC.RESULT if r[2] == "FAIL"]) == 2)

# --- B5c E2 文案不再误导 ---
_src = open(os.path.join(HERE, "nightly_check.py"), encoding="utf-8").read()
check("B5c E2 ENS 明写已搁置/非故障",
      "ENS 2026-10-30 已搁置" in _src)
check("B5c E2 其余桥明写结构性下线",
      "结构性下线" in _src)
# 实际 WARN 文案里不得再出现「桥可能停」（注释与 ENS 的「不判」说明除外）
# 只看 log(...) 调用的文案：去掉 # 注释行后检查
_code_only = "\n".join(l for l in _src.splitlines()
                       if not l.strip().startswith("#"))
_file_bridge_warn = _code_only.split("elif age is not None and age < threshold:")[-1]
_warn_calls = [l for l in _file_bridge_warn.splitlines()
               if 'log("E", "E2 桥心跳' in l and '"WARN"' in l]
check("B5c 文件桥 WARN 文案不含「桥可能停」（只留结构性下线说明）",
      all("桥可能停" not in l for l in _warn_calls),
      str(_warn_calls)[:300])

# --- B6 触发判据（用 PowerShell 真跑片段，避免只做文本比对）---
ps_path = os.path.join(os.path.dirname(HERE), "de_guard_runner.ps1")
ps_src = open(ps_path, encoding="utf-8", errors="replace").read()
check("B6 源码不再用裸 -match \"FAIL\" 作为 nightly 触发",
      'if ($txt -match "FAIL")' not in ps_src)
check("B6 源码解析结论行 FAIL 数字",
      r"\*\*结论\*\*：FAIL\s+(\d+)" in ps_src)
check("B6 源码含 N>0 才触发", "$nFail -gt 0" in ps_src)

# 用真实报告文本 + PowerShell 正则，端到端验证判据
import subprocess
report = os.path.join(os.path.dirname(HERE), "data", "cache",
                      "nightly_check_20261104.md")
if os.path.isfile(report):
    body = open(report, encoding="utf-8", errors="replace").read()
    # 模拟 B5 修复后：结论 FAIL 0 且表格无 **FAIL** 行
    fixed = re.sub(r"\*\*结论\*\*：FAIL\s+1", "**结论**：FAIL 0", body)
    fixed = fixed.replace("| B | B1 面板最新日 | **FAIL** |",
                          "| B | B1 面板最新日 | **WARN** | 已自愈")
    probe = r'''
$txt = @"
__BODY__
"@
$trigger = $false
if ($txt -match '\*\*结论\*\*：FAIL\s+(\d+)') {
    $nFail = [int]$Matches[1]
    if ($nFail -gt 0) { $trigger = $true }
} elseif ($txt -match "\*\*FAIL\*\*") { $trigger = $true }
Write-Output ("TRIGGER=" + $trigger)
'''.replace("__BODY__", fixed.replace('"', '`"').replace("$", "`$"))
    r = subprocess.run(["powershell", "-NoProfile", "-Command", probe],
                       capture_output=True)
    out = r.stdout.decode("gbk", errors="replace").strip()
    check("B6 FAIL=0 时不触发 DE（端到端 PowerShell）", "TRIGGER=False" in out, out[-200:])

    probe2 = probe.replace("**结论**：FAIL 0", "**结论**：FAIL 2")
    r2 = subprocess.run(["powershell", "-NoProfile", "-Command", probe2],
                        capture_output=True)
    out2 = r2.stdout.decode("gbk", errors="replace").strip()
    check("B6 FAIL>0 时仍触发 DE（不漏报）", "TRIGGER=True" in out2, out2[-200:])

print("")
if fails:
    print("FAILED %d: %s" % (len(fails), " | ".join(fails)))
    sys.exit(1)
print("ALL PASS")
sys.exit(0)
