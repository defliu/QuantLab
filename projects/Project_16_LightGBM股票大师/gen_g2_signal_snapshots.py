# coding: utf-8
"""G2 信号内产版 · 构建期静态快照生成器（s4-5d，v3 int32 定点打包版）。

产出 strategy/_g2_signal_snapshots.py（纯数据常量，供 build_p16_g2_selfcontained.py 注入 QMT 单文件）:
  SNAPSHOT_DATE   面板数据日（YYYYMMDD，init 打印 + 过期告警；= merged 面板 max(trade_date)）
  ACCOUNT_STAMP   账号戳（由 --account 注入，账本防错红线 T-20260823-004）
  SNAP_N          宇宙票数（与各平行数组长度一致）
  SNAP_BLOB       lzma+base64 二进制块，布局（全部 SNAP_N 票对齐）:
                    keys  9B/票  "000001.SZ" 定长 ascii
                    pe    int32 定点 x1000   （哨兵 -1000 -> NaN）
                    pb    int32 定点 x1000   （哨兵 -1000 -> NaN）
                    dv    int32 定点 x10000  （哨兵 -10000 -> NaN）
                    adj   int32 定点 x10000  （缺失 -> 1.0 即 10000）
                    ind   int16 行业序号     （-1 = 无行业；池见 IND_POOL）
  ST_CODES        最新交易日 is_st==1 的 code 文本元组
  IND_POOL        行业名池（文本元组）
  HOLD_DATES      L3 期初账本·持仓建仓日 {code: YYYYMMDD}（g2_hold_dates.json）
  ENS_HOLDS       ENS 互斥持仓 code 元组（g2_ens_hold_dates.json）
  CAPITAL_SNAP    L3 资金池快照（主号 g2_strategy_capital.json，缺失回退 100000.0；
                  沙箱取分配表 g2_exec_sandbox，缺失即中止不回退）

★ float_share 不入快照：运行时按必修③ 取 C.get_instrument_detail(code)['FloatVolume']/1e4。
★ 口径规则（H2 修复，2026-10-17）：估值/股本必须「逐字段取该票最后有效值」，严禁整行取。
★ 行集规则（H1 修复）：只生成「过滤帧」= universe(enabled) ∩ is_st==0 ∩ 剔 688/4/8
  （build_features_v2.py L93-97 逐字复刻），与 B21 训练行集一致。
★ 体积（<550KB 红线）：文本元组 295KB -> f32 打包 100KB -> int32 定点打包约 66KB。
★ 账号隔离（2026-11-10 修，T-20261110-001）：`--account` 决定 ACCOUNT_STAMP 与 L3 账本来源。
  沙箱 70180771 **绝不读主号 67014907 的 hold_dates / 资金池**（读错号 = 拿别人的账本交易，
  T-20260823-004 红线）；沙箱 L3 期初为空仓起步，资金池取 config/capital_allocation.yaml
  的 g2_exec_sandbox（2 万，唯一事实源），读不到即 fail-loud 中止，不回退 10 万。
  非默认账号的产物名带账号后缀（_g2_signal_snapshots_70180771.py），避免两号互相覆盖。
  ⚠️ 沙箱 2 万额度在分配表里登记给执行壳灰度位（g2_exec_sandbox）。全内置版当前
  SIGNAL_ENABLED=False + G2_CODES 空 ⇒ passive 空转不下单，快照里的 CAPITAL_SNAP 只用于
  心跳/日志口径，**不构成第二份占用**；将来若要开 SIGNAL_ENABLED，必须先在
  config/capital_allocation.yaml 新增独立池并跑 scripts/check_capital_allocation.py。
用法: python gen_g2_signal_snapshots.py [--arm g2|ens] [--account 67014907|70180771]
"""
import base64
import json
import lzma
import os
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
MERGED = os.path.join(HERE, "data_live", "merged_daily_full.parquet")
BASIC = r"D:\astock\basic\stock_basic.parquet"
UNIVERSE = r"D:\QuantLab\data\universe_all_a.csv"

# 双臂配置（--arm g2|ens，同一份代码生成两份快照，供 G2/ENS 两策略内嵌）
# arm: (输出文件, 本方持仓日志, 对方持仓账本(买入互斥), 资金池文件)
ARMS = {
    "g2": ("_g2_signal_snapshots.py",
           os.path.join("data", "rebalance_g2", "g2_hold_dates.json"),
           os.path.join("data", "rebalance_g2_ens", "g2_ens_hold_dates.json"),
           r"D:\QMT_POOL\g2_bridge\g2_strategy_capital.json"),
    "ens": ("_ens_signal_snapshots.py",
            os.path.join("data", "rebalance_g2_ens", "g2_ens_hold_dates.json"),
            os.path.join("data", "rebalance_g2", "g2_hold_dates.json"),
            r"D:\QMT_POOL\p16_ensemble_bridge\ens_strategy_capital.json"),
}

# 2026-10-22 拍板：G2/ENS 由 70180771 迁至 67014907（70180771 未开通 miniQMT）。
# 本生成器读的是 *_strategy_capital.json 的资金池戳，必须同步，否则读不到资金池
# 会静默回退 START_CAPITAL(10 万)，导致内置快照的资金基准与实际不符。
# ★ 2026-11-10：账号不再写死，由 --account 注入（默认仍 67014907，保持主号口径不变）。
DEFAULT_ACCOUNT = "67014907"
KNOWN_ACCOUNTS = ("67014907", "70180771")
# 沙箱资金池唯一事实源（AGENTS 资金分配红线）：config/capital_allocation.yaml
ALLOCATION_YAML = r"D:\QuantLab\config\capital_allocation.yaml"
# ★ 2026-11-27 拆掉硬编码池 key（原 SANDBOX_CAPITAL_KEY = "g2_exec_sandbox"）：
#   池的选择权必须跟着策略走（由 --pool 决定），不能藏在生成器里。硬编码的后果是
#   2026-11-25 全内置版恢复 SIGNAL_ENABLED=True 之后，仍按执行壳灰度位的 2 万算预算，
#   2026-11-26 只买出 17,584 元。同账号存在多个池时必须显式 --pool，禁止猜。
CODE_LEN = 9          # "000001.SZ" 定长
PE_SCALE = 1000.0
PB_SCALE = 1000.0
DV_SCALE = 10000.0
ADJ_SCALE = 10000.0
PE_NAN_Q = -1000
PB_NAN_Q = -1000
DV_NAN_Q = -10000
START_CAPITAL = 100000.0


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _sandbox_capital(account, pool_key=None):
    """沙箱资金池：只认 config/capital_allocation.yaml（唯一事实源）。

    2026-11-27 改造：池 key 不再硬编码，由 --pool 指定；账号下只有唯一可用池时可省略。
    多池时必须显式指定——一池多产物会让两个策略共用同一份预算，直接导致重复下单。
    读不到 / 账号不符 / 额度非正 / 选池歧义 ⇒ **中止**，绝不回退 START_CAPITAL(10 万)。
    返回 (capital, pool_key)。
    """
    try:
        import yaml
    except ImportError:
        raise SystemExit("[snap] 缺 pyyaml，无法核对资金分配表；沙箱快照禁止回退默认额度")
    if not os.path.exists(ALLOCATION_YAML):
        raise SystemExit("[snap] 资金分配表不存在: %s" % ALLOCATION_YAML)
    with open(ALLOCATION_YAML, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    items = cfg.get("strategies") or cfg.get("allocations") or []
    if isinstance(cfg, dict) and not items:
        for v in cfg.values():
            if isinstance(v, list):
                items = v
                break
    # 未写 account_id 的池归属 account.id（默认账号）
    acct_cfg = cfg.get("account") or {}
    default_acct = str(acct_cfg.get("id", "")) if isinstance(acct_cfg, dict) else ""
    cands = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if str(it.get("status", "") or "").strip().lower() == "retired":
            continue
        owner = str(it.get("account_id") or default_acct)
        if owner != account:
            continue
        cands.append(it)
    keys = [str(c.get("key", "")) for c in cands]
    if pool_key:
        cands = [c for c in cands if str(c.get("key", "")) == pool_key]
        if not cands:
            raise SystemExit("[snap] 分配表无可用 key=%s（账号 %s，候选=%s）" % (
                pool_key, account, keys))
    if len(cands) != 1:
        raise SystemExit(
            "[snap] 账号 %s 下有 %d 个可用资金池，必须 --pool 显式指定，候选=%s"
            % (account, len(cands), keys))
    it = cands[0]
    key = str(it.get("key", ""))
    cap = float(it.get("capital_base", 0) or 0)
    if cap <= 0:
        raise SystemExit("[snap] 分配表 %s capital_base 非正: %r" % (key, it.get("capital_base")))
    print("[snap] 沙箱资金池取自分配表 %s = %.0f（账号 %s）" % (key, cap, account))
    return cap, key


def main():
    t0 = time.time()
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="g2", choices=sorted(ARMS.keys()))
    ap.add_argument("--account", default=DEFAULT_ACCOUNT, choices=list(KNOWN_ACCOUNTS),
                    help="账号戳 + L3 账本归属；沙箱 70180771 与主号账本完全隔离")
    ap.add_argument("--pool", default=None,
                    help="沙箱资金池 key（config/capital_allocation.yaml）；同账号多池时必填")
    args = ap.parse_args()
    account = args.account
    _out_name, hold_rel, oppo_rel, capital_file = ARMS[args.arm]
    if account != DEFAULT_ACCOUNT:
        # 非默认账号：产物名带后缀（防两号互相覆盖），L3 账本走沙箱专属路径
        _out_name = _out_name.replace(".py", "_%s.py" % account)
        hold_rel = os.path.join("data", "rebalance_g2", "sbx", "g2_hold_dates.json")
        oppo_rel = None      # ENS 2026-10-30 已拍板搁置，沙箱无互斥臂
        capital_file = None  # 沙箱资金池只认分配表，不读主号桥目录
    hold_dates_file = os.path.join(HERE, hold_rel)
    opponent_file = os.path.join(HERE, oppo_rel) if oppo_rel else None
    out_path = os.path.join(HERE, "strategy", _out_name)
    print("[snap] arm=%s account=%s hold=%s opponent=%s" % (
        args.arm, account, hold_rel, oppo_rel))
    mg = pd.read_parquet(MERGED, columns=[
        "ts_code", "trade_date", "float_share", "pe_ttm", "pb", "dv_ttm",
        "adj_factor", "is_st"])
    if "ts_code" not in mg.columns:
        mg = mg.reset_index()
    mg["ts_code"] = mg["ts_code"].astype(str)
    last_date = mg["trade_date"].max()
    print("[snap] merged rows=%d last=%s" % (len(mg), last_date))

    # ---- 行集（build_features_v2 L93-97 逐字）----
    uni = pd.read_csv(UNIVERSE)
    enabled = set(uni[uni["enabled"] == True]["code"].astype(str).tolist())
    df = mg[mg["ts_code"].isin(enabled)]
    df = df[df["is_st"] == 0]
    codes_series = df["ts_code"]
    df = df[~codes_series.str.startswith("688") & ~codes_series.str.startswith(("4", "8"))]
    codes = sorted(set(df["ts_code"]))
    print("[snap] universe: %d -> %d (过滤帧)  (%.1fs)" % (
        len(enabled), len(codes), time.time() - t0))

    # 最新 ST 名单（全量口径，运行时剔当日新 ST）
    st_row = mg[mg["trade_date"] == last_date]
    st_codes = sorted(set(st_row[st_row["is_st"].astype(float) == 1]["ts_code"]))
    print("[snap] ST codes=%d" % len(st_codes))

    # ---- 2026-12-05 体积瘦身（T-20261205-004，A1）：主数组剔除「当前 ST 且已在过滤帧」的票 ----
    # 零行为影响依据：运行时 build_from_qmt -> filter_universe 先按 enabled_codes(=本主数组)
    # isin、再按 st_codes 剔除（vendor/g2_features_qmt.py:376-385），且横截面特征
    # (turnover_rank/rel_mom_20 median/industry_mom20) 在过滤后的行集上计算（同文件 :243-245）。
    # 因此这些票本来就在 st 剔除步骤被丢掉，从主数组移除后行集与横截面完全不变。
    # ST 尾块（_g_st_codes）仍保留全量名单，_st_guard 对买入侧的 ST 拦截不受影响。
    _st_set = set(st_codes)
    _n_codes_before = len(codes)
    codes = [c for c in codes if c not in _st_set]
    print("[snap] 主数组剔 ST 重叠: %d -> %d（剔 %d 只；ST 尾块仍保留 %d 只）" % (
        _n_codes_before, len(codes), _n_codes_before - len(codes), len(st_codes)))

    # ---- 逐字段最后有效值（H2 规则），仅过滤帧 ----
    sub = df[df["ts_code"].isin(codes)].sort_values("trade_date")
    cols = ["pe_ttm", "pb", "dv_ttm", "adj_factor"]
    snap = {}
    for c in cols:
        ok = sub[["ts_code", c]].dropna()
        last = ok.groupby("ts_code").tail(1)
        snap[c] = dict(zip(last["ts_code"], last[c].astype(float)))

    # ---- 行业 map（stock_basic.industry，训练口径）----
    basic = pd.read_parquet(BASIC, columns=["ts_code", "industry"])
    ind_map = dict(zip(basic["ts_code"].astype(str), basic["industry"].astype(str)))
    ind_pool = sorted({v for v in ind_map.values() if v and v == v})
    ind_idx = dict((n, i) for i, n in enumerate(ind_pool))

    # ---- 平行数组（int32 定点；缺失 -> 哨兵；adj 缺失 -> 1.0）----
    n = len(codes)
    miss = dict((c, 0) for c in cols)
    pe = np.empty(n, dtype=np.int32)
    pb = np.empty(n, dtype=np.int32)
    dv = np.empty(n, dtype=np.int32)
    adj = np.empty(n, dtype=np.int32)
    ind = np.empty(n, dtype=np.int16)
    for i, code in enumerate(codes):
        v = snap["pe_ttm"].get(code)
        if v is None:
            miss["pe_ttm"] += 1
            pe[i] = PE_NAN_Q
        else:
            pe[i] = int(round(v * PE_SCALE))
        v = snap["pb"].get(code)
        if v is None:
            miss["pb"] += 1
            pb[i] = PB_NAN_Q
        else:
            pb[i] = int(round(v * PB_SCALE))
        v = snap["dv_ttm"].get(code)
        if v is None:
            miss["dv_ttm"] += 1
            dv[i] = DV_NAN_Q
        else:
            dv[i] = int(round(v * DV_SCALE))
        v = snap["adj_factor"].get(code)
        if v is None:
            miss["adj_factor"] += 1
            adj[i] = int(round(1.0 * ADJ_SCALE))
        else:
            adj[i] = int(round(v * ADJ_SCALE))
        nm = ind_map.get(code)
        ind[i] = ind_idx.get(nm, -1) if nm else -1
        if int(pe[i]) >= 2 ** 31 or int(pb[i]) >= 2 ** 31 or int(dv[i]) >= 2 ** 31 \
                or int(adj[i]) >= 2 ** 31:
            raise SystemExit("[snap] int32 溢出 %s pe=%d pb=%d dv=%d adj=%d" % (
                code, pe[i], pb[i], dv[i], adj[i]))

    bad = [c for c in codes if len(c) != CODE_LEN]
    if bad:
        raise SystemExit("[snap] 非 %d 定长 code %d 个: %r" % (CODE_LEN, len(bad), bad[:5]))

    blob = b"".join(c.encode("ascii") for c in codes)
    blob += pe.tobytes() + pb.tobytes() + dv.tobytes() + adj.tobytes() + ind.tobytes()
    # ST 名单并入 blob（文本元组约 5.9KB -> 打包后 <2KB，为满足 <550KB 体积门禁）
    blob += np.int32(len(st_codes)).tobytes()
    for c in st_codes:
        if len(c) != CODE_LEN:
            raise SystemExit("[snap] ST code 非定长: %r" % c)
        blob += c.encode("ascii")
    packed = base64.b64encode(lzma.compress(blob, preset=9 | lzma.PRESET_EXTREME)).decode("ascii")

    # ---- L3 期初账本（account_id 戳校验，T-20260823-004）----
    hold_dates = {}
    if os.path.exists(hold_dates_file):
        d = _load_json(hold_dates_file)
        if str(d.get("account_id", "")) != account:
            raise SystemExit("[snap] hold_dates account_id 不匹配: %r != %s" % (
                d.get("account_id"), account))
        hold_dates = dict(d.get("hold_dates", {}) or {})
    oppo_holds = []
    if opponent_file and os.path.exists(opponent_file):
        d = _load_json(opponent_file)
        oppo_holds = sorted(str(k) for k in (d.get("hold_dates", {}) or {}).keys())
    if capital_file is None:
        # 沙箱：只认分配表，读不到即中止（见 _sandbox_capital）；池 key 由 --pool 指定
        capital, pool_used = _sandbox_capital(account, args.pool)
    else:
        capital = START_CAPITAL
        pool_used = "main_bridge_capital_json"
        if os.path.exists(capital_file):
            d = _load_json(capital_file)
            if str(d.get("account_id", "")) == account and float(d.get("capital", 0) or 0) > 0:
                capital = float(d["capital"])
            else:
                print("[snap] 资金池 account_id 不匹配/空，回退 START_CAPITAL")
    print("[snap] hold_dates=%d oppo_holds=%d capital=%.0f pool=%s" % (
        len(hold_dates), len(oppo_holds), capital, pool_used))

    # ---- 写出 ----
    def _lines(s, w=400):
        # ★ 宽度 400（2026-10-17 体积门禁实证）：100 宽时每行 8B 包装开销占 ~10%，
        #   400 宽省约 3.3KB（快照/模型 blob 同法，合计省 ~20KB）。
        # ★ 无尾逗号 = 隐式字符串拼接；加逗号会把 SNAP_BLOB 变成 tuple -> 解包失败。
        return "\n".join('    "%s"' % s[i:i + w] for i in range(0, len(s), w))

    snap_date = str(last_date).replace("-", "")[:8]
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("# coding: utf-8\n")
        f.write('"""%s 信号内产版静态快照（gen_g2_signal_snapshots.py 自动生成，禁止手改）。\n' % args.arm.upper())
        f.write("    生成日 %s  过滤帧 %d 只  账号 %s\n" % (snap_date, n, account))
        f.write('"""\n')
        f.write('SNAPSHOT_DATE = "%s"\n' % snap_date)
        f.write('ACCOUNT_STAMP = "%s"\n' % account)
        f.write("SNAP_N = %d\n" % n)
        f.write("CODE_LEN = %d\n" % CODE_LEN)
        f.write("PE_SCALE = %s\n" % repr(PE_SCALE))
        f.write("PB_SCALE = %s\n" % repr(PB_SCALE))
        f.write("DV_SCALE = %s\n" % repr(DV_SCALE))
        f.write("ADJ_SCALE = %s\n" % repr(ADJ_SCALE))
        f.write("PE_NAN_Q = %d\nPB_NAN_Q = %d\nDV_NAN_Q = %d\n" % (
            PE_NAN_Q, PB_NAN_Q, DV_NAN_Q))
        f.write("SNAP_BLOB = (\n%s\n)\n" % _lines(packed))
        f.write("IND_POOL = (\n%s\n)\n" % "\n".join(
            '    "%s",' % nm.replace('"', '\\"') for nm in ind_pool))
        f.write("HOLD_DATES = {\n%s\n}\n" % "\n".join(
            '    "%s": "%s",' % (k, v) for k, v in sorted(hold_dates.items())))
        # OPPONENT_HOLDS：对方持仓（买入互斥；G2 -> ENS 持仓 / ENS -> G2 持仓）
        f.write("OPPONENT_HOLDS = (\n%s\n)\n" % "\n".join(
            '    "%s",' % c for c in oppo_holds))
        f.write("CAPITAL_SNAP = %s\n" % repr(float(capital)))
        # ★ 2026-11-27：池 key 随快照下发，产物 init 打印它 —— 排障时一眼看出
        #   这份产物领的是哪个池的预算，不再靠猜（禁止改成运行时再解析分配表）。
        f.write('CAPITAL_POOL = "%s"\n' % str(pool_used).replace('"', ""))

    size = os.path.getsize(out_path)
    print("[snap] 写出 %s" % out_path)
    print("[snap] size=%d bytes (%.1f KB)  n=%d ind_pool=%d st=%d blob_b64=%d" % (
        size, size / 1024.0, n, len(ind_pool), len(st_codes), len(packed)))
    print("[snap] 缺失统计(逐字段最后有效值后): %s" % miss)
    print("[snap] done %.1fs" % (time.time() - t0))


if __name__ == "__main__":
    main()
