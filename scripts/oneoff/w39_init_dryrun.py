# coding=utf-8
"""沙箱产物构建后干跑：用 fake passorder 跑 init，确认 INIT / CALIBER 行正常输出。

2026-12-05（T-20261205-004，A1+B 瘦身验收第 6 项）。
不连 QMT、不写桥目录、零网络：把产物源码在内存里 exec，Ctx 全部用桩。

用法：
  python scripts/oneoff/w39_init_dryrun.py <产物路径>
"""
import io
import sys
import types


class FakeTime(object):
    def __init__(self):
        self.t = None

    def strftime(self, fmt):
        return "20261205"

    def time(self):
        return 0.0

    def sleep(self, s):
        pass


class Ctx(object):
    """QMT 上下文桩：无真实行情，全部返回空/固定值。"""

    def __init__(self):
        self.passed = []

    def set_account(self, acct):
        pass

    def get_current_time(self):
        return "08:00:00"

    def get_full_tick(self, codes):
        return {}

    def get_trade_detail_data(self, acct, mkt, tp):
        return []

    def get_instrument_detail(self, code):
        return {"FloatVolume": 100000000.0}

    def get_market_data_ex(self, stock_code=None, period="1d", count=1, dividend_type="none"):
        return {}

    def get_stock_name(self, code):
        return "TEST"

    def get_stock_list_in_sector(self, sector):
        return []


def main(path):
    with io.open(path, "r", encoding="gbk") as f:
        src = f.read()
    mod = types.ModuleType("g2_product_dryrun")
    mod.__file__ = path
    # 零网络：产物里若有 hub POST，替换为 no-op
    exec(compile(src, path, "exec"), mod.__dict__)
    for name in ("_post_fills", "_sync_ledger_report", "notify_feishu"):
        if hasattr(mod, name):
            setattr(mod, name, lambda *a, **k: None)
    mod.time = FakeTime()
    print("BUILD_TAG =", getattr(mod, "BUILD_TAG", "?"))
    print("ACCOUNT_ID =", getattr(mod, "ACCOUNT_ID", "?"))
    print("ACCOUNT_STAMP =", getattr(mod, "ACCOUNT_STAMP", "?"))
    print("SNAP_N =", getattr(mod, "SNAP_N", "?"))
    print("SIGNAL_SELECT_TOP =", getattr(mod, "SIGNAL_SELECT_TOP", "?"))
    print("SIGNAL_REDLINE_PROB =", getattr(mod, "SIGNAL_REDLINE_PROB", "?"))
    print("--- init(Ctx()) ---")
    mod.init(Ctx())
    print("--- 关键状态 ---")
    print("_g_passive =", getattr(mod, "_g_passive", "?"))
    print("_g_whitelist =", sorted(getattr(mod, "_g_whitelist", set())))
    print("_g_st_codes size =", len(getattr(mod, "_g_st_codes", set())))
    print("_g_snap size =", len(getattr(mod, "_g_snap", {}) or {}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
