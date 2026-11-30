# coding: utf-8
"""死代码静态扫描（T-20260919-002 三道防线·A 静态扫描，2026-09-20 立）。

检测两类高危险死代码模式（历史事故教训）：
  P1 建列后判：先 `for c in [...]: if c not in df.columns: df[c] = np.nan` 无条件建列，
              后置 `if "x" not in df.columns and "y" in df.columns` 判断永远为假
              —— 2026-08-17~09-18 F2/F5 死代码事故（T-20260919-002）：F2 恒新浪兜底、F5 恒 5.0，
              实盘 39 天评分卡坍缩无人发现。
  P2 passorder 返回值当订单号：`order_id = passorder(...)` 后 `if order_id:` 真值判断永假
              （passorder 异步返回 0/None，正确写法 ret == 0 判 SUBMITTED，见 broker/qmt_order.py），
              会导致买入分支永不执行 → 持仓账本漏记 → 下一 bar 重复买入。

用法：
  python scan_deadcode.py                  # 扫描默认路径（P16 实盘链路 + broker + data/schedules + versions 存档）
  python scan_deadcode.py --paths a.py b/  # 指定文件或目录
  python scan_deadcode.py --out report.md  # 同时落报告
  python scan_deadcode.py --no-baseline    # 忽略存量基线，按原样全量报告（人工复核用）

存量基线（config/deadcode_baseline.json，2026-11-30 立）：
  只压制已登记的 (path, kind, key) 命中，不按文件整体豁免；匹配键不含行号（行号会随编辑漂移）。
  命中落在基线内 → 归入「已登记基线（不计数）」段，不参与退出码；
  命中不在基线内 → 照常计入「新增命中」，退出码 1。
  同一键压制条数上限 = 该条 expected_hits，超出的多算新增命中（防止新增命中被基线吞掉）。
  全量扫描时反向校验：基线里有、但本次没扫到（或命中数下降）的条目单列「基线已失效」提示，不影响退出码。
  --paths 指定扫描时不跑反向校验（只扫局部，未覆盖基线属正常）。

退出码：0=无新增 P1/P2 命中；1=有新增 P1/P2 命中（任一）。
        ast.parse 失败的文件不静默丢弃、也不计入退出码，单独列在「SYNTAX 解析失败」段，
        便于人工判断（例如 _deploy_bak 下把非 Python 内容存成 .py 的快照）。

接入点：
  1. build.py 构建前置（每次发版必扫）
  2. 独立周扫定时任务（建议每周六 09:00，非交易日零并发，覆盖 versions/ 存档与 broker 模板）
"""
import argparse
import ast
import json
import os
import re
import sys

# ---- 仓库根与存量基线（按脚本位置推导，worktree / 主工作区都指向自己的 config/）----
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_PATH = os.path.join(REPO_ROOT, "config", "deadcode_baseline.json")

# ---- 默认扫描路径：P16 实盘链路 + broker + data/schedules + versions 存档 ----
P16 = os.path.join(REPO_ROOT, "projects", "Project_16_LightGBM股票大师")
DEFAULT_PATHS = [
    P16,  # deploy_predict_g2 / deploy_predict / scorecard_real / build_g2_daily /
          # rebalance_g2 / rebalance_ens / rebalance_daily / g2_realtime /
          # position_filter / merge_live_features / paper_forward* / refresh_panel_v3
    os.path.join(REPO_ROOT, "broker", "qmt_builder.py"),
    os.path.join(REPO_ROOT, "broker", "qmt_order.py"),
    os.path.join(REPO_ROOT, "data", "schedules"),
    os.path.join(P16, "versions"),  # 存档副本（回滚/复制即复活的死代码）
]

# 参与 P1 列名匹配的关键列（命中即高可疑；全列名通用匹配见代码逻辑）
# 仅用于输出说明文案，匹配逻辑对所有动态列名生效


def walk_py_files(paths):
    """展开 paths 中所有 .py 文件（目录递归，跳过 __pycache__ / .venv / venv / build）。"""
    out = []
    for p in paths:
        p = os.path.abspath(p)
        if os.path.isfile(p):
            if p.endswith(".py"):
                out.append(p)
        elif os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if d not in ("__pycache__", ".venv", "venv", "build", "node_modules")]
                for f in files:
                    if f.endswith(".py"):
                        out.append(os.path.join(root, f))
    return sorted(set(out))


def _is_nan_call(node):
    """value 是否为 np.nan / np.nan() / float('nan') 之类 NaN 写入。"""
    # np.nan 是 Attribute（最常见写法）
    if isinstance(node, ast.Attribute) and node.attr == "nan":
        return True
    if isinstance(node, ast.Call):
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id == "nan":
            return True
        if isinstance(fn, ast.Attribute) and fn.attr == "nan":
            return True
        if isinstance(fn, ast.Name) and fn.id == "float" and node.args:
            a0 = node.args[0]
            if isinstance(a0, ast.Str) and a0.s == "nan":
                return True
    return False


def _col_name(node):
    """取 Subscript 的 slice 名：df[c] 的 c（Name 或常量字符串）。"""
    if isinstance(node, ast.Subscript):
        sl = node.slice
        if isinstance(sl, ast.Name):
            return sl.id
        if isinstance(sl, ast.Str):
            return sl.s
        if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
            return sl.value
    return None


def find_p1_hits(tree, src):
    """P1 建列后判：先 `for c in [cols]: if c not in df.columns: df[c]=np.nan` 无条件建列，
    后置 `if "x" not in df.columns and ...` 判断（后者永假）。

    命中条件：
      fill:  For 循环（target=Name 循环变量 v，iter=List[str]）内 `df[v]=np.nan` 建列
      check: If 条件含 Compare("x", NotIn, <expr>.columns)
      fill 与 check 必须在同一父块（body/orelse），且 fill 先于 check，列名 ∈ 建列循环列表
    """
    parents = {}
    for pnode in ast.walk(tree):
        for child in ast.iter_child_nodes(pnode):
            parents[child] = pnode

    def _blocks(n):
        b = []
        for _attr in ("body", "orelse", "finalbody"):
            if hasattr(n, _attr):
                b.extend(getattr(n, _attr))
        return b

    fills = []   # (for_node, loop_var, col_names)
    checks = []  # (if_node, col_name)
    for node in ast.walk(tree):
        # 建列循环：for v in ["a","b",...]: if v not in df.columns: df[v] = np.nan
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name):
            v = node.target.id
            if isinstance(node.iter, ast.List):
                col_names = []
                for el in node.iter.elts:
                    if isinstance(el, ast.Str):
                        col_names.append(el.s)
                    elif isinstance(el, ast.Constant) and isinstance(el.value, str):
                        col_names.append(el.value)
                if not col_names:
                    continue
                # body 里存在 df[v] = np.nan（v 为循环变量）
                for st in ast.walk(node):
                    if (isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Subscript)
                            and _col_name(st.targets[0]) == v and _is_nan_call(st.value)):
                        fills.append((node, v, col_names))
                        break
        # 后判：if "x" not in ...columns ...
        if isinstance(node, ast.If):
            conds = []
            test = node.test
            if isinstance(test, ast.BoolOp):
                conds = test.values
            else:
                conds = [test]
            for cd in conds:
                if isinstance(cd, ast.Compare):
                    for op, rgt in zip(cd.ops, cd.comparators):
                        if isinstance(op, ast.NotIn):
                            left = cd.left
                            c = None
                            if isinstance(left, ast.Str):
                                c = left.s
                            elif isinstance(left, ast.Constant) and isinstance(left.value, str):
                                c = left.value
                            if c and isinstance(rgt, ast.Attribute) and rgt.attr == "columns":
                                checks.append((node, c))
    hits = []
    for (fn, fv, fcols), (cn, cc) in [(f, c) for f in fills for c in checks]:
        if cc not in fcols:
            continue
        fp, cp = parents.get(fn), parents.get(cn)
        if fp is None or fp is not cp:
            continue
        blk = _blocks(fp)
        try:
            fi, ci = blk.index(fn), blk.index(cn)
        except ValueError:
            continue
        if fi < ci:
            hits.append((fn.lineno, cc, fn.col_offset, cn.lineno))
    return hits


def find_p2_hits(tree, src):
    """P2 passorder 返回值当订单号：order_id = passorder(...) 后 if order_id:（真值判断永假）。

    覆盖：
      a) 赋值后 `if <var>:`（Compare 如 `ret == 0` 是正确的，不命中）
      b) 直接 `if passorder(...):`
    """
    assigns = {}  # var_name -> (lineno, col_offset, line_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            t = node.targets[0]
            v = node.value
            if isinstance(t, ast.Name) and isinstance(v, ast.Call):
                fn = v.func
                is_po = (isinstance(fn, ast.Name) and fn.id == "passorder") or \
                        (isinstance(fn, ast.Attribute) and fn.attr == "passorder")
                if is_po:
                    assigns[t.id] = (node.lineno, node.col_offset, ast.get_source_segment(src, node) or "")
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        # b) if passorder(...):
        if isinstance(test, ast.Call):
            fn = test.func
            is_po = (isinstance(fn, ast.Name) and fn.id == "passorder") or \
                    (isinstance(fn, ast.Attribute) and fn.attr == "passorder")
            if is_po:
                hits.append((node.lineno, "passorder", node.col_offset,
                             ast.get_source_segment(src, node) or ""))
            continue
        # a) if <var>:
        if isinstance(test, ast.Name) and test.id in assigns:
            al, ao, _ = assigns[test.id]
            if al < node.lineno and ao == node.col_offset:
                hits.append((node.lineno, test.id, node.col_offset,
                             ast.get_source_segment(src, node) or ""))
    return hits


def find_p2_text_hits(src):
    """P2 文本层兜底：AST 看不到模板字符串（qmt_builder 的 mfic 模板 passorder 是三重引号字符串）。

    模式：
      `order_id = passorder(...)` 后同缩进 `if order_id:`（真值判断永假，passorder 异步返回 0/None）
      `if passorder(...):` 直接真值判断
    """
    hits = []
    lines = src.splitlines()
    assigns = {}  # 缩进长度 -> [(lineno, var)]
    for i, ln in enumerate(lines, 1):
        m = re.match(r"^(\s*)(\w+)\s*=\s*passorder\s*\(", ln)
        if m:
            assigns.setdefault(len(m.group(1)), []).append((i, m.group(2)))
    for i, ln in enumerate(lines, 1):
        m = re.match(r"^(\s*)if\s+(\w+)\s*:\s*$", ln)
        if m:
            ind = len(m.group(1))
            var = m.group(2)
            for (al, av) in assigns.get(ind, []):
                if av == var and al < i:
                    hits.append((i, var, 0, ln.strip()))
        if re.match(r"^(\s*)if\s+passorder\s*\(", ln):
            hits.append((i, "passorder", 0, ln.strip()))
    return hits


def scan_file(path):
    """扫描单个文件，返回 (p1_hits, p2_hits, syntax_errors)。

    元组宽度约定（消费处必须一致，改动请同步 main()）：
      p1_hits      5 元组 (lineno, col_name, col_offset, check_lineno, check_src)
      p2_hits      4 元组 (lineno, var, col_offset, segment)
      syntax_errors 2 元组 (lineno, msg)
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            src = f.read()
        tree = ast.parse(src)
    except SyntaxError as e:
        # 语法不通过的文件是扫描对象而非崩溃源：独立通道上报，不混进 P1 的 5 元组
        return [], [], [(e.lineno or 0, "解析失败: %s" % e)]
    lines = src.splitlines()
    p1 = []
    for (fl, cc, fo, cl) in find_p1_hits(tree, src):
        _t = lines[cl - 1].strip() if 0 < cl <= len(lines) else ""
        p1.append((fl, cc, fo, cl, _t))
    # P2 = AST 层 + 文本层（模板字符串里的 passorder 真值判断）兜底，按行号去重
    p2 = find_p2_hits(tree, src)
    _p2_ln = set(h[0] for h in p2)
    for (ln, col, off, seg) in find_p2_text_hits(src):
        if ln not in _p2_ln:
            p2.append((ln, col, off, seg))
            _p2_ln.add(ln)
    return p1, p2, []


def _norm_rel(path):
    """命中路径统一成相对仓库根的正斜杠形式，作为基线匹配键（不含行号）。"""
    ap = os.path.abspath(path)
    try:
        rel = os.path.relpath(ap, REPO_ROOT)
    except ValueError:
        rel = ap
    return rel.replace("\\", "/")


def load_baseline(path=BASELINE_PATH):
    """读存量基线，返回 (entries, error)。

    entries: dict[(path, kind, key)] -> 条目 dict（含 expected_hits）
    error:   None 表示正常；否则为提示文案（缺文件按空基线处理，不阻断扫描）
    """
    if not os.path.isfile(path):
        return {}, "基线文件不存在：%s（按空基线运行）" % path
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        return {}, "基线文件读取失败：%s（按空基线运行）：%s" % (path, e)

    raw = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return {}, "基线文件格式不符（缺少 entries 列表）：%s（按空基线运行）" % path

    entries = {}
    for i, it in enumerate(raw, 1):
        if not isinstance(it, dict):
            return {}, "基线第 %d 条不是对象：%s（按空基线运行）" % (i, path)
        p, kind, key = it.get("path"), it.get("kind"), it.get("key")
        if not p or kind not in ("P1", "P2") or not key:
            return {}, "基线第 %d 条缺 path/kind/key 或 kind 非 P1/P2：%s（按空基线运行）" % (i, path)
        ent = dict(it)
        ent["path"] = str(p).replace("\\", "/").lstrip("./")
        try:
            ent["expected_hits"] = max(1, int(it.get("expected_hits", 1)))
        except (TypeError, ValueError):
            ent["expected_hits"] = 1
        k = (ent["path"], kind, key)
        if k in entries:
            entries[k]["expected_hits"] += ent["expected_hits"]
        else:
            entries[k] = ent
    return entries, None


def classify_hits(p1_hits, p2_hits, baseline):
    """按基线把 P1/P2 命中拆成新增与已登记基线。"""
    used = {}
    kept_p1, sup_p1 = [], []
    for h in p1_hits:  # (rel, lineno, col_name, col_offset, check_lineno, src)
        k = (h[0], "P1", h[2])
        ent = baseline.get(k)
        if ent is not None and used.get(k, 0) < ent["expected_hits"]:
            used[k] = used.get(k, 0) + 1
            sup_p1.append(h)
        else:
            kept_p1.append(h)
    kept_p2, sup_p2 = [], []
    for h in p2_hits:  # (rel, lineno, var, col_offset, src)
        k = (h[0], "P2", h[2])
        ent = baseline.get(k)
        if ent is not None and used.get(k, 0) < ent["expected_hits"]:
            used[k] = used.get(k, 0) + 1
            sup_p2.append(h)
        else:
            kept_p2.append(h)
    return (kept_p1, sup_p1), (kept_p2, sup_p2), used


def stale_baseline_entries(baseline, used, full_scan):
    """反向校验：基线条目本次没扫到、或压制条数少于 expected_hits，均算失效。

    只在全量扫描（未传 --paths）时调用：局部扫描不覆盖基线属正常，不应误报。
    """
    if not full_scan:
        return []
    stale = []
    for k, ent in sorted(baseline.items()):
        n = used.get(k, 0)
        if n == 0:
            stale.append((k, ent, "本次扫描未命中"))
        elif n < ent["expected_hits"]:
            stale.append((k, ent, "命中 %d 条，基线登记 %d 条" % (n, ent["expected_hits"])))
    return stale


def main():
    ap = argparse.ArgumentParser(description="死代码静态扫描（P1 建列后判 / P2 passorder 真值判断）")
    ap.add_argument("--paths", nargs="*", default=DEFAULT_PATHS, help="文件或目录，默认扫 P16 链路+broker+data/schedules+versions")
    ap.add_argument("--out", default=None, help="同时写报告 md 路径")
    ap.add_argument("--no-baseline", action="store_true",
                    help="忽略存量基线 config/deadcode_baseline.json，按原样全量报告（人工复核用）")
    args = ap.parse_args()

    full_scan = args.paths == DEFAULT_PATHS
    files = walk_py_files(args.paths)
    total_p1 = []
    total_p2 = []
    total_syntax = []
    for fp in files:
        p1, p2, syntax = scan_file(fp)
        rel = _norm_rel(fp)
        for (ln, col, off, cl, src) in p1:
            total_p1.append((rel, ln, col, off, cl, src))
        for (ln, col, off, src) in p2:
            total_p2.append((rel, ln, col, off, src))
        for (ln, msg) in syntax:
            total_syntax.append((rel, ln, msg))

    baseline, baseline_note = load_baseline()
    if args.no_baseline:
        baseline, baseline_note = {}, None
    (new_p1, sup_p1), (new_p2, sup_p2), used = classify_hits(total_p1, total_p2, baseline)
    stale = stale_baseline_entries(baseline, used, full_scan)
    n_sup = len(sup_p1) + len(sup_p2)

    print("=" * 70)
    print("死代码静态扫描（T-20260919-002 防线A） · 扫描文件 %d 个 · 解析失败 %d 个 · 基线 %s"
          % (len(files), len(total_syntax),
             "关闭(--no-baseline)" if args.no_baseline else "启用 %d 条" % len(baseline)))
    print("=" * 70)
    lines = ["# 死代码静态扫描报告（T-20260919-002 防线A）", "",
             "- 扫描日期：%s" % __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
             "- 扫描文件数：%d" % len(files),
             "- 解析失败文件数：%d" % len(total_syntax),
             "- 存量基线：%s" % ("关闭（--no-baseline）" if args.no_baseline
                                 else "%s，%d 条" % (os.path.relpath(BASELINE_PATH, REPO_ROOT).replace("\\", "/"),
                                                    len(baseline))),
             "- 已登记基线命中：%d 条（不计数）" % n_sup,
             "- 新增命中：%d 条（P1 %d / P2 %d）" % (len(new_p1) + len(new_p2), len(new_p1), len(new_p2)),
             ""]
    if baseline_note:
        print("[BASELINE] %s" % baseline_note)
        lines.append("> [BASELINE] %s" % baseline_note)
        lines.append("")
    if not new_p1 and not new_p2 and not total_syntax:
        lines.append("## 结果：无新增命中（PASS）")
        print("结果：无新增命中（PASS） · 已登记基线 %d 条 · 新增命中 0 条" % n_sup)
    elif not new_p1 and not new_p2:
        print("结果：无新增命中（PASS） · 已登记基线 %d 条 · 新增命中 0 条" % n_sup)
    if total_syntax:
        lines.append("## SYNTAX 解析失败（不影响退出码，需人工判断是否为快照/非 Python 内容）")
        print("## SYNTAX 解析失败（%d）" % len(total_syntax))
        for rel, ln, msg in total_syntax:
            print("  %s:%d  [SYNTAX] %s" % (rel, ln, msg))
            lines.append("- `%s:%d` %s" % (rel, ln, msg))
    if new_p1:
        lines.append("## 新增命中 · P1 建列后判（高）：先 df[c]=np.nan 建列，后 if 判 not in columns（后者永假）")
        print("## 新增命中 · P1 建列后判（高） · %d 条" % len(new_p1))
        for rel, ln, col, off, cl, src in new_p1:
            msg = "  %s:%d  [P1] 建列后判，列 %r（建列 L%d，判 L%d）：\n        %s" % (rel, ln, col, ln, cl, (src or "").replace("\n", " ")[:160])
            lines.append("- `%s:%d` 列 `%s`（建列 L%d，判断 L%d）\n  ```\n  %s\n  ```" % (rel, ln, col, ln, cl, src))
            print(msg)
    if new_p2:
        lines.append("## 新增命中 · P2 passorder 返回值当订单号（高）：真值判断永假")
        print("## 新增命中 · P2 passorder 返回值当订单号（高） · %d 条" % len(new_p2))
        for rel, ln, col, off, src in new_p2:
            msg = "  %s:%d  [P2] passorder 返回值当订单号，变量 %r：\n        %s" % (rel, ln, col, (src or "").replace("\n", " ")[:160])
            lines.append("- `%s:%d` 变量 `%s`\n  ```\n  %s\n  ```" % (rel, ln, col, src))
            print(msg)
    if sup_p1 or sup_p2:
        lines.append("## 已登记基线（不计数，%d 条）" % n_sup)
        print("## 已登记基线（不计数） · %d 条" % n_sup)
        for rel, ln, col, off, cl, src in sup_p1:
            lines.append("- `%s:%d` [P1] 列 `%s`（建列 L%d，判断 L%d）" % (rel, ln, col, ln, cl))
            print("  %s:%d  [P1] 列 %r（已登记基线）" % (rel, ln, col))
        for rel, ln, col, off, src in sup_p2:
            lines.append("- `%s:%d` [P2] 变量 `%s`" % (rel, ln, col))
            print("  %s:%d  [P2] 变量 %r（已登记基线）" % (rel, ln, col))
    if stale:
        lines.append("## 基线已失效（提示，不影响退出码）：请核对是否已清理或基线键过期")
        print("## 基线已失效（提示，不影响退出码） · %d 条" % len(stale))
        for (path, kind, key), ent, why in stale:
            msg = "  %s  [%s] %r —— %s（登记 %s，%s）" % (
                path, kind, key, why, ent.get("registered", "?"), ent.get("reason", ""))
            print(msg)
            lines.append("- `%s` [%s] `%s` —— %s（登记 %s，%s）" % (
                path, kind, key, why, ent.get("registered", "?"), ent.get("reason", "")))
    print("-" * 70)
    print("汇总：扫描 %d 文件 · 已登记基线 %d 条 · 新增命中 %d 条（P1 %d / P2 %d）· 基线失效 %d 条 · 解析失败 %d 个"
          % (len(files), n_sup, len(new_p1) + len(new_p2), len(new_p1), len(new_p2),
             len(stale), len(total_syntax)))
    print("=" * 70)

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print("报告已写: %s" % args.out)

    sys.exit(1 if (new_p1 or new_p2) else 0)


if __name__ == "__main__":
    main()
