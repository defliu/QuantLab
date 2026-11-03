#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""repowiki_provenance.py 回归测试（2026-11-04，T-20261104-001）

覆盖：封存 / 漂移检测 / 冲突中止 / 强写留痕 / prov 块校验 / 标题日期截断 / 严格模式。
全部在临时目录内跑，不触碰生产知识库。

用法：D:\\Python311\\python.exe scripts\\_test_repowiki_provenance.py
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import repowiki_provenance as rp  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s  %s" % (name, detail))


def mkcard(root, rel, text):
    p = os.path.join(root, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def run(argv):
    return rp.main(argv)


def main():
    root = tempfile.mkdtemp(prefix="rp_prov_")
    body = os.path.join(root, "_body.md")
    try:
        good_block = (
            "<!-- prov\n"
            "口径: 单源 astock，2024-07-01~2026-08-14，deploy=0.98\n"
            "来源: results/xxx.md\n"
            "复算: research/xxx.py\n"
            "校验: VERIFIED（2026-11-04 主控复算一致）\n"
            "-->\n"
        )
        c1 = mkcard(root, "knowledge/zh/M1/概述.md",
                    "# 概述\n\n年化 18.0% 的旧结论，无 prov 块（历史段，不查）。\n")
        c2 = mkcard(root, "zh/content/主题/文档.md",
                    "# 文档\n\n## 2026-10-20 更新：旧口径\n\n夏普 2.29，无 prov（早于 cutoff）。\n")

        print("== T1 seal 建立基线 ==")
        rc = run(["--root", root, "seal"])
        lock = rp.load_lock(root)
        check("seal 退出码 0", rc == 0, "rc=%s" % rc)
        check("基线含 2 篇", lock and lock["count"] == 2, str(lock and lock.get("count")))

        print("== T2 check 干净 ==")
        rc = run(["--root", root, "check"])
        check("干净退出码 0", rc == 0, "rc=%s" % rc)

        print("== T3 外部改动 -> 漂移 ==")
        with open(c1, "a", encoding="utf-8") as f:
            f.write("\n外部追加一行。\n")
        rc = run(["--root", root, "check"])
        check("漂移退出码 1", rc == 1, "rc=%s" % rc)
        rc = run(["--root", root, "check"])
        check("重复 check 仍为 1", rc == 1, "rc=%s" % rc)

        print("== T4 冲突时 append 必须中止且零写入 ==")
        with open(body, "w", encoding="utf-8", newline="\n") as f:
            f.write("## 2026-11-04 更新：新结论\n\n年化 113.56%。\n\n" + good_block)
        before = open(c1, "r", encoding="utf-8").read()
        rc = run(["--root", root, "append", "--card", "knowledge/zh/M1/概述.md",
                  "--body", body, "--heading", "2026-11-04 更新：新结论"])
        after = open(c1, "r", encoding="utf-8").read()
        check("冲突退出码 3", rc == 3, "rc=%s" % rc)
        check("冲突时文件字节不变", before == after)

        print("== T5 重新 seal 后 append 成功 ==")
        run(["--root", root, "seal"])
        rc = run(["--root", root, "append", "--card", "knowledge/zh/M1/概述.md",
                  "--body", body, "--heading", "2026-11-04 更新：新结论"])
        text = open(c1, "r", encoding="utf-8").read()
        check("追加退出码 0", rc == 0, "rc=%s" % rc)
        check("标题已写入", "## 2026-11-04 更新：新结论" in text)
        check("正文已写入", "年化 113.56%" in text)
        check("append 后 check 干净", run(["--root", root, "check"]) == 0)

        print("== T6 未跟踪卡片 ==")
        mkcard(root, "knowledge/zh/M2/新卡.md", "# 新卡\n\n无内容。\n")
        rc = run(["--root", root, "append", "--card", "knowledge/zh/M2/新卡.md",
                  "--body", body])
        check("未跟踪退出码 3", rc == 3, "rc=%s" % rc)
        rc = run(["--root", root, "append", "--card", "knowledge/zh/M2/新卡.md",
                  "--body", body, "--allow-drift"])
        check("--allow-drift 可写", rc == 0, "rc=%s" % rc)
        check("强写已留痕", rp.load_lock(root).get("last_append", {}).get("drift_forced") is True)

        print("== T7 卡片不存在 ==")
        rc = run(["--root", root, "append", "--card", "knowledge/zh/M9/none.md",
                  "--body", body])
        check("缺卡退出码 5", rc == 5, "rc=%s" % rc)

        print("== T8 lint 只查 cutoff 之后的段落 ==")
        rc = run(["--root", root, "lint", "--cutoff", "2026-11-04", "--strict"])
        check("带 prov 的新段不报（rc=0）", rc == 0, "rc=%s" % rc)
        mkcard(root, "knowledge/zh/M3/缺证.md",
               "# 缺证\n\n## 2026-11-04 更新：新数字\n\n年化 55%，没挂 prov。\n")
        rc = run(["--root", root, "lint", "--cutoff", "2026-11-04", "--strict",
                  "--card", "M3"])
        check("缺 prov 严格模式退出码 2", rc == 2, "rc=%s" % rc)
        rc = run(["--root", root, "lint", "--cutoff", "2026-11-04", "--card", "M3"])
        check("非严格模式退出码 0", rc == 0, "rc=%s" % rc)

        print("== T9 历史段落（早于 cutoff）不报 ==")
        rc = run(["--root", root, "lint", "--cutoff", "2026-11-04", "--strict",
                  "--card", "zh/content"])
        check("旧段落不误报", rc == 0, "rc=%s" % rc)

        print("== T10 prov 块缺字段 -> 报不合法 ==")
        bad = mkcard(root, "knowledge/zh/M4/坏块.md",
                     "# 坏块\n\n## 2026-11-04 更新\n\n年化 30%。\n\n"
                     "<!-- prov\n口径: 只有口径\n校验: VERIFIED\n-->\n")
        probs = rp.lint_card(bad, "2026-11-04")
        check("缺字段被捕获", any("prov 块不合法" in r for _h, r in probs), str(probs))
        rc = run(["--root", root, "lint", "--cutoff", "2026-11-04", "--strict", "--card", "M4"])
        check("坏块严格模式退出码 2", rc == 2, "rc=%s" % rc)

        print("== T11 校验值非法 ==")
        fields, errs = rp.parse_prov_block("口径: a\n来源: b\n复算: c\n校验: 大概吧\n")
        check("非法校验值被捕获", any("校验值非法" in e for e in errs), str(errs))
        fields, errs = rp.parse_prov_block(
            "口径: a\n来源: b\n复算: c\n校验: PARTIAL（两源仅一源可复算）\n")
        check("合法块零错误", errs == [], str(errs))

        print("== T12 基线缺失 ==")
        shutil.rmtree(os.path.join(root, ".provenance"))
        rc = run(["--root", root, "check"])
        check("无基线 check 退出码 4", rc == 4, "rc=%s" % rc)
        rc = run(["--root", root, "append", "--card", "knowledge/zh/M1/概述.md",
                  "--body", body])
        check("无基线拒绝写入（rc=4）", rc == 4, "rc=%s" % rc)

        print("== T13 删除卡片被检出 ==")
        run(["--root", root, "seal"])
        os.remove(c1)
        rc = run(["--root", root, "check"])
        check("删除退出码 1", rc == 1, "rc=%s" % rc)

        print("== T14 空正文拒绝 ==")
        empty = os.path.join(root, "_empty.md")
        open(empty, "w", encoding="utf-8").close()
        run(["--root", root, "seal"])
        rc = run(["--root", root, "append", "--card", "zh/content/主题/文档.md",
                  "--body", empty])
        check("空正文退出码 4", rc == 4, "rc=%s" % rc)

    finally:
        shutil.rmtree(root, ignore_errors=True)

    print("\n结果：PASS=%d FAIL=%d" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
