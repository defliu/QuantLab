import sys, traceback, time
sys.path.insert(0, r"D:\QMT交易端模拟\bin.x64\python312\Lib\site-packages")
from xtquant import xtdata
print("pkg:", xtdata.__file__)
for port in (58610, 58600, 8086, 51314, 51315):
    try:
        r = xtdata.connect(port=port)
        print("connect", port, "->", r)
        if r:
            d = xtdata.get_market_data_ex([], ["000001.SZ"], period="1d", start_time="20261128", end_time="20261130")
            print("  rows", len(d.get("000001.SZ", [])))
    except Exception as e:
        print("PORT", port, "EXC", type(e).__name__, repr(str(e))[:120])
        traceback.print_exc(limit=2)
