# coding: utf-8
"""P0 备份轮转回归（2026-11-12）：refresh_daily_tushare._rotate_tushare_baks + 停机开关 + 主流程分支。

背景：每日 17:40 任务 copy2 全量主库（~1.36GB）无轮转，bak_tushare 堆到 16 个 / ~21.8GB
（astock 全目录各类 bak 合计 106 个 / ~29.9GB），D 盘余量一度 13G（97%）。
修复 = 时间戳备份保留最近 BAK_KEEP=3 个，命名锚点（bak_isst_* / bak_20261003 / bak_online）
永不删，清理失败不影响补数主流程；另补停机开关（AGENTS 硬规则）。

事故教训（2026-11-12 enh 侧首跑）：main() 用的是 import 时绑定的模块级路径常量，
只替换其中一个不够——凡调 main() 的用例必须把 ASTOCK/TARGET/KEYS/SWITCH_DIR 全部
指到临时目录，否则会触真实生产数据。本文件 T8/T9/T11/T12/T13 全部按此办理，
且 T11~T13 用桩替换 tushare 模块与网络函数，全程零生产接触。

跑法：miniqmt venv python scripts/_test_daily_tushare_rotation.py
"""
import os
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import refresh_daily_tushare as R  # noqa: E402

import pandas as pd  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s" % name)


def mk(d, name):
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write("x")
    return p


def mk_daily(tmp):
    """临时 daily 目录 + 小主库（MultiIndex(trade_date, ts_code)，4 行，到 2026-11-10）。"""
    d = os.path.join(tmp, "daily")
    os.makedirs(d, exist_ok=True)
    target = os.path.join(d, "stock_daily.parquet")
    dates = pd.to_datetime(["2026-11-09", "2026-11-09", "2026-11-10", "2026-11-10"])
    codes = ["000001.SZ", "600000.SH", "000001.SZ", "600000.SH"]
    df = pd.DataFrame({c: [1.0] * 4 for c in R.COLS if c not in ("trade_date", "ts_code")})
    df["suspend_timing"] = ""
    df["suspend_type"] = ""
    df["trade_date"] = dates
    df["ts_code"] = codes
    df = df.set_index(["trade_date", "ts_code"])
    df.to_parquet(target, index=True)
    return d, target


def stub_day_df(day):
    df = pd.DataFrame({c: [2.0] * 2 for c in R.COLS if c not in ("trade_date", "ts_code")})
    df["suspend_timing"] = ""
    df["suspend_type"] = ""
    df["trade_date"] = pd.Timestamp(day)
    df["ts_code"] = ["000001.SZ", "600000.SH"]
    return df[R.COLS]


def main():
    tmp = tempfile.mkdtemp(prefix="tsbakrot_")
    try:
        # ---------- 单元：轮转函数 ----------
        d1 = os.path.join(tmp, "t1"); os.makedirs(d1)
        target = os.path.join(d1, "stock_daily.parquet")
        mk(d1, "stock_daily.parquet")
        base = "stock_daily.parquet"
        stamps = ["20261030_102408", "20261030_174016", "20261102_174021",
                  "20261103_174016", "20261111_174015", "20261112_174016"]
        for s in stamps:
            mk(d1, base + ".bak_tushare_" + s)
        anchors = [base + ".bak_20261003", base + ".bak_isst_20261008",
                   base + ".bak_isst_20261030_104507", base + ".bak_online"]
        for a in anchors:
            mk(d1, a)
        other = mk(d1, "daily_basic.parquet.bak_tushare_20261001_000000")
        R._rotate_tushare_baks(target, keep=3)
        left = set(os.listdir(d1))
        check("T1 删最旧3个", all((base + ".bak_tushare_" + s) not in left for s in stamps[:3]))
        check("T1 留最新3个", all((base + ".bak_tushare_" + s) in left for s in stamps[3:]))
        check("T1 命名锚点全不删", all(a in left for a in anchors))
        check("T1 他文件备份不删", os.path.basename(other) in left)

        # T2: 不足 keep → 一个不删
        d2 = os.path.join(tmp, "t2"); os.makedirs(d2)
        p2 = os.path.join(d2, "stock_daily.parquet")
        mk(d2, base + ".bak_tushare_20261111_174015")
        mk(d2, base + ".bak_tushare_20261112_174016")
        R._rotate_tushare_baks(p2, keep=3)
        check("T2 不足keep不删", len(os.listdir(d2)) == 2)

        # T3: 空目录无备份 → 不报错
        d3 = os.path.join(tmp, "t3"); os.makedirs(d3)
        R._rotate_tushare_baks(os.path.join(d3, "stock_daily.parquet"), keep=3)
        check("T3 空目录无异常", os.listdir(d3) == [])

        # T4: os.remove 抛异常 → fail-soft 不崩
        d4 = os.path.join(tmp, "t4"); os.makedirs(d4)
        p4 = os.path.join(d4, "stock_daily.parquet")
        for s in ["20261001_000000", "20261002_000000", "20261003_000000", "20261004_000000"]:
            mk(d4, base + ".bak_tushare_" + s)
        orig_remove = os.remove
        def boom(_):
            raise PermissionError("locked")
        os.remove = boom
        try:
            R._rotate_tushare_baks(p4, keep=3)
            check("T4 删除失败不崩", True)
        except Exception:
            check("T4 删除失败不崩", False)
        finally:
            os.remove = orig_remove

        # T5: 同日两个备份按时间排序（keep=1 留较晚的）
        d5 = os.path.join(tmp, "t5"); os.makedirs(d5)
        p5 = os.path.join(d5, "stock_daily.parquet")
        mk(d5, base + ".bak_tushare_20261030_102408")
        mk(d5, base + ".bak_tushare_20261030_174016")
        R._rotate_tushare_baks(p5, keep=1)
        left5 = set(os.listdir(d5))
        check("T5 同日留较晚", (base + ".bak_tushare_20261030_174016") in left5
              and (base + ".bak_tushare_20261030_102408") not in left5)

        # T6: 前缀精确——「stock_daily.parquet2」之类他文件的 bak 不受影响
        d6 = os.path.join(tmp, "t6"); os.makedirs(d6)
        p6 = os.path.join(d6, "stock_daily.parquet")
        mk(d6, "stock_daily2.parquet.bak_tushare_20261001_000000")
        for s in ["20261001_000000", "20261002_000000", "20261003_000000", "20261004_000000"]:
            mk(d6, base + ".bak_tushare_" + s)
        R._rotate_tushare_baks(p6, keep=3)
        check("T6 他文件备份不删", "stock_daily2.parquet.bak_tushare_20261001_000000" in set(os.listdir(d6)))

        # T10: 源码顺序守卫——轮转必须在 os.replace 之后（写失败不删旧备份）
        src = open(os.path.join(HERE, "refresh_daily_tushare.py"), encoding="utf-8").read()
        i_write = src.find("os.replace(tmp, TARGET)")
        i_rot = src.find("_rotate_tushare_baks(TARGET")
        check("T10 轮转在落盘后", 0 < i_write < i_rot)

        # ---------- main() 分支：全部常量指到临时目录（事故教训） ----------
        PATH_ATTRS = ["ASTOCK", "TARGET", "KEYS", "SWITCH_DIR"]
        orig_paths = {a: getattr(R, a) for a in PATH_ATTRS}
        orig_argv = sys.argv
        orig_funcs = {n: getattr(R, n) for n in ("_token", "_open_days", "_fetch_day")}
        orig_ts = sys.modules.get("tushare")

        def point_to(root):
            R.ASTOCK = root
            R.TARGET = os.path.join(root, "daily", "stock_daily.parquet")
            R.KEYS = os.path.join(root, "data_source_keys.json")
            R.SWITCH_DIR = os.path.join(root, "schedules")
            os.makedirs(R.SWITCH_DIR, exist_ok=True)

        def restore():
            for a in PATH_ATTRS:
                setattr(R, a, orig_paths[a])
            for n, f in orig_funcs.items():
                setattr(R, n, f)
            sys.argv = orig_argv
            if orig_ts is None:
                sys.modules.pop("tushare", None)
            else:
                sys.modules["tushare"] = orig_ts

        # T8: 停机开关存在 → main 返回 0（不 import tushare、不读 KEYS、不触生产）
        r8 = os.path.join(tmp, "t8"); os.makedirs(r8)
        point_to(r8)
        mk(R.SWITCH_DIR, "refresh_daily_tushare_off")
        sys.argv = ["refresh_daily_tushare.py", "--apply"]
        try:
            rc = R.main()
            check("T8 停机开关生效(rc=0)", rc == 0)
        except Exception as e:
            check("T8 停机开关生效（异常 %r）" % (e,), False)
        finally:
            restore()

        # T9: 无开关 → 越过守卫（临时 KEYS 缺失抛 FileNotFoundError 证明未误拦、未触生产）
        r9 = os.path.join(tmp, "t9"); os.makedirs(r9)
        point_to(r9)
        sys.argv = ["refresh_daily_tushare.py"]
        try:
            R.main()
            check("T9 无开关不拦", False)
        except FileNotFoundError:
            check("T9 无开关不拦", True)
        except Exception as e:
            check("T9 无开关不拦（异常 %r）" % (e,), False)
        finally:
            restore()

        # T11~T13 共用桩：假 tushare 模块 + 桩网络函数，全程零网络零生产
        fake_ts = types.ModuleType("tushare")
        fake_ts.pro_api = lambda token: object()

        def setup_run(root, day_df, apply_flag):
            point_to(root)
            d, tgt = mk_daily(root)
            sys.modules["tushare"] = fake_ts
            R._token = lambda: "stub-token"
            R._open_days = lambda pro, s, e: ["20261111"]
            R._fetch_day = lambda pro, day: day_df
            sys.argv = ["refresh_daily_tushare.py"] + (["--apply"] if apply_flag else [])
            return d, tgt

        old_stamps = ["20261105_174015", "20261106_174014", "20261109_174019",
                      "20261110_174015", "20261111_174015"]

        # T11: 成功分支端到端——写盘 + 新建备份 + 轮转（5 旧 + 1 新 → 留 3）
        r11 = os.path.join(tmp, "t11"); os.makedirs(r11)
        d11, tgt11 = setup_run(r11, stub_day_df("2026-11-11"), True)
        for s in old_stamps:
            mk(d11, base + ".bak_tushare_" + s)
        mk(d11, base + ".bak_isst_20261008")
        try:
            rc = R.main()
            check("T11 成功分支rc=0", rc == 0)
            after = pd.read_parquet(tgt11)
            check("T11 主库已追加(4->6行)", len(after) == 6)
            left11 = set(os.listdir(d11))
            baks11 = sorted(n for n in left11 if n.startswith(base + ".bak_tushare_"))
            check("T11 轮转后恰留3个bak", len(baks11) == 3)
            check("T11 最旧2个被删", all((base + ".bak_tushare_" + s) not in left11 for s in old_stamps[:2]))
            check("T11 锚点不删", (base + ".bak_isst_20261008") in left11)
        except Exception as e:
            check("T11 成功分支（异常 %r）" % (e,), False)
        finally:
            restore()

        # T12: dry-run（默认）→ 不写盘、不备份、不轮转
        r12 = os.path.join(tmp, "t12"); os.makedirs(r12)
        d12, tgt12 = setup_run(r12, stub_day_df("2026-11-11"), False)
        for s in old_stamps:
            mk(d12, base + ".bak_tushare_" + s)
        before_bytes = os.path.getsize(tgt12)
        try:
            rc = R.main()
            check("T12 dry-run rc=0", rc == 0)
            check("T12 主库未动", os.path.getsize(tgt12) == before_bytes and len(pd.read_parquet(tgt12)) == 4)
            left12 = set(os.listdir(d12))
            check("T12 无新备份无轮转", all((base + ".bak_tushare_" + s) in left12 for s in old_stamps)
                  and len([n for n in left12 if n.startswith(base + ".bak_tushare_")]) == 5)
        except Exception as e:
            check("T12 dry-run（异常 %r）" % (e,), False)
        finally:
            restore()

        # T13: 写后校验失败 → rc=2，旧备份一个不动（轮转未执行）
        r13 = os.path.join(tmp, "t13"); os.makedirs(r13)
        d13, tgt13 = setup_run(r13, stub_day_df("2026-11-09"), True)  # 数据日 < 期望日 → 校验必失败
        for s in old_stamps:
            mk(d13, base + ".bak_tushare_" + s)
        try:
            rc = R.main()
            check("T13 校验失败rc=2", rc == 2)
            left13 = set(os.listdir(d13))
            check("T13 旧备份全保留", all((base + ".bak_tushare_" + s) in left13 for s in old_stamps))
            check("T13 无tmp残留", not os.path.exists(tgt13 + ".tmp"))
        except Exception as e:
            check("T13 校验失败分支（异常 %r）" % (e,), False)
        finally:
            restore()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果: %d PASS / %d FAIL" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()