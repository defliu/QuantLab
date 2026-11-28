# coding: utf-8
"""B4 日线增量完整性校验回归（纯离线，临时 parquet，不碰生产数据 / QMT）。

钉住的问题：read_main_daily 原实现对增量 parquet「读失败就 continue、缺键列也
continue、重复键静默去重」，增量损坏时回测会静默少几天数据。本测试覆盖：
  1. 正常主仓 + 增量合并，增量覆盖同键值；
  2. 损坏 parquet / 缺键列 / 缺请求列 / 重复键 / 空文件 / 行数不足；
  3. 非法日期 / 未来日期 / 交易日覆盖不足；
  4. 历史增量可以比主仓最大日期更旧（不得要求增量延伸主仓）；
  5. P16_DATA_VALIDATION=0 显式绕过且打印醒目 BYPASS；
  6. 读取过程只读，不向临时目录外写文件。
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile

import pandas as pd

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import data_config as DC  # noqa: E402

fails = []


def check(name, cond):
    if cond:
        print("  OK   " + name)
    else:
        print("  FAIL " + name)
        fails.append(name)


def expect_error(name, fn, needle=""):
    try:
        fn()
    except DC.DataValidationError as e:
        ok = needle in str(e)
        check(name, ok)
        if not ok:
            print("       异常信息未包含 %r：%s" % (needle, e))
    except Exception as e:  # noqa: BLE001
        check(name, False)
        print("       抛出非 DataValidationError：%r" % (e,))
    else:
        check(name, False)
        print("       预期 DataValidationError，但未抛出")


def make_main(path, rows):
    df = pd.DataFrame(rows, columns=["trade_date", "ts_code", "close"])
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df = df.set_index(["trade_date", "ts_code"])
    df.to_parquet(path)


def make_increment(path, rows):
    df = pd.DataFrame(rows, columns=["trade_date", "ts_code", "close"])
    df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
    df.to_parquet(path, index=False)


def call(root, **kw):
    opts = dict(
        main_path=os.path.join(root, "main", "stock_daily.parquet"),
        update_dir=os.path.join(root, "Updatedata"),
        min_main_rows=1,
        min_main_dates=1,
        min_increment_rows=1,
        min_increment_dates=1,
        today="2026-11-29",
    )
    opts.update(kw)
    return DC.read_main_daily(**opts)


BASE_MAIN = [
    ["2026-11-26", "000001.SZ", 10.0],
    ["2026-11-27", "000001.SZ", 10.5],
    ["2026-11-27", "600000.SH", 8.0],
]


def build_root(tmp):
    root = os.path.join(tmp, "fixture")
    os.makedirs(os.path.join(root, "main"))
    os.makedirs(os.path.join(root, "Updatedata", "8.24-8.28"))
    make_main(os.path.join(root, "main", "stock_daily.parquet"), BASE_MAIN)
    make_increment(
        os.path.join(root, "Updatedata", "8.24-8.28", "stock_daily.parquet"),
        [
            ["2026-08-24", "000001.SZ", 9.1],
            ["2026-11-27", "000001.SZ", 11.0],
        ],
    )
    return root


def snapshot(root):
    out = {}
    for dirpath, _, files in os.walk(root):
        for name in files:
            fp = os.path.join(dirpath, name)
            st = os.stat(fp)
            out[os.path.relpath(fp, root)] = (st.st_size, st.st_mtime_ns)
    return out


def main():
    tmp = tempfile.mkdtemp(prefix="p16_data_validation_")
    prod_mtime = None
    try:
        if os.path.isfile(DC.MAIN_DAILY):
            prod_mtime = os.stat(DC.MAIN_DAILY).st_mtime_ns

        root = build_root(tmp)
        before = snapshot(root)

        print("== 1. 正常合并 / 增量优先 / 历史增量 ==")
        df = call(root, columns=["close"])
        check("返回 MultiIndex 键", list(df.index.names) == ["trade_date", "ts_code"])
        check("总行数 = 主仓 3 + 新增 1（同键覆盖不算新增）", len(df) == 4)
        val = df.loc[(pd.Timestamp("2026-11-27"), "000001.SZ"), "close"]
        check("同键以增量 11.0 为准", abs(float(val) - 11.0) < 1e-9)
        check("比主仓更旧的历史增量被保留",
              (pd.Timestamp("2026-08-24"), "000001.SZ") in df.index)
        check("读取不修改/创建任何文件", before == snapshot(root))

        print("== 2. 损坏输入必须显式失败 ==")
        bad_root = os.path.join(tmp, "bad_parquet")
        shutil.copytree(root, bad_root)
        with open(os.path.join(bad_root, "Updatedata", "8.24-8.28",
                               "stock_daily.parquet"), "wb") as f:
            f.write(b"not a parquet file")
        expect_error("损坏 parquet 抛 DataValidationError", lambda: call(bad_root))

        miss_col = os.path.join(tmp, "missing_column")
        shutil.copytree(root, miss_col)
        inc = pd.DataFrame({
            "trade_date": pd.to_datetime(["2026-08-25"]),
            "ts_code": ["600000.SH"],
            "open": [1.0],
        })
        inc.to_parquet(os.path.join(miss_col, "Updatedata", "8.24-8.28",
                                    "stock_daily.parquet"), index=False)
        expect_error("缺请求列 close 抛 DataValidationError",
                     lambda: call(miss_col, columns=["close"]), "close")

        miss_key = os.path.join(tmp, "missing_key")
        shutil.copytree(root, miss_key)
        pd.DataFrame({"trade_date": pd.to_datetime(["2026-08-25"]),
                      "close": [1.0]}).to_parquet(
            os.path.join(miss_key, "Updatedata", "8.24-8.28", "stock_daily.parquet"),
            index=False)
        expect_error("缺键列 ts_code 抛 DataValidationError", lambda: call(miss_key))

        print("== 3. 重复键 / 空文件 / 行数阈值 ==")
        dup_root = os.path.join(tmp, "dup")
        shutil.copytree(root, dup_root)
        make_increment(
            os.path.join(dup_root, "Updatedata", "8.24-8.28", "stock_daily.parquet"),
            [["2026-08-25", "000001.SZ", 9.2],
             ["2026-08-25", "000001.SZ", 9.3]])
        expect_error("增量重复 (trade_date, ts_code) 抛错", lambda: call(dup_root))

        dup_main = os.path.join(tmp, "dup_main")
        shutil.copytree(root, dup_main)
        make_main(os.path.join(dup_main, "main", "stock_daily.parquet"),
                  BASE_MAIN + [["2026-11-27", "000001.SZ", 99.0]])
        expect_error("主仓重复 (trade_date, ts_code) 抛错", lambda: call(dup_main))

        empty_root = os.path.join(tmp, "empty")
        shutil.copytree(root, empty_root)
        pd.DataFrame(columns=["trade_date", "ts_code", "close"]).to_parquet(
            os.path.join(empty_root, "Updatedata", "8.24-8.28", "stock_daily.parquet"),
            index=False)
        expect_error("空增量抛 DataValidationError", lambda: call(empty_root), "为空")

        threshold_root = os.path.join(tmp, "threshold")
        shutil.copytree(root, threshold_root)
        expect_error("增量行数低于阈值抛错",
                     lambda: call(threshold_root, min_increment_rows=100), "低于阈值")
        expect_error("主仓行数低于阈值抛错",
                     lambda: call(threshold_root, min_main_rows=100), "低于阈值")

        print("== 4. 日期校验 ==")
        null_date = os.path.join(tmp, "null_date")
        shutil.copytree(root, null_date)
        make_increment(
            os.path.join(null_date, "Updatedata", "8.24-8.28", "stock_daily.parquet"),
            [[None, "000001.SZ", 9.2]])
        expect_error("空 trade_date 抛错", lambda: call(null_date), "trade_date")

        future = os.path.join(tmp, "future")
        shutil.copytree(root, future)
        make_increment(
            os.path.join(future, "Updatedata", "8.24-8.28", "stock_daily.parquet"),
            [["2027-01-05", "000001.SZ", 9.2]])
        expect_error("未来 trade_date 抛错", lambda: call(future), "未来日期")

        few_dates = os.path.join(tmp, "few_dates")
        shutil.copytree(root, few_dates)
        expect_error("主仓交易日覆盖不足抛错",
                     lambda: call(few_dates, min_main_dates=100), "交易日覆盖")

        print("== 5. 显式绕过 ==")
        bad_bypass = os.path.join(tmp, "bypass")
        shutil.copytree(root, bad_bypass)
        with open(os.path.join(bad_bypass, "Updatedata", "8.24-8.28",
                               "stock_daily.parquet"), "wb") as f:
            f.write(b"broken")
        os.environ[DC.DATA_VALIDATION_ENV] = "0"
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                df_bypass = call(bad_bypass)
        finally:
            os.environ.pop(DC.DATA_VALIDATION_ENV, None)
        out = buf.getvalue()
        check("绕过时损坏增量被跳过（返回主仓 3 行）", len(df_bypass) == 3)
        check("绕过打印 [DATA-VALIDATION][BYPASS]", "[DATA-VALIDATION][BYPASS]" in out)

        print("== 6. 只读复核 ==")
        after = snapshot(root)
        check("临时目录文件集合与 mtime 未变", before == after)
        if prod_mtime is not None:
            check("生产 MAIN_DAILY 未被写入",
                  os.stat(DC.MAIN_DAILY).st_mtime_ns == prod_mtime)
        else:
            print("  SKIP 生产 MAIN_DAILY 不存在")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if fails:
        print("\nFAIL: %d 项" % len(fails))
        for name in fails:
            print("  - " + name)
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
