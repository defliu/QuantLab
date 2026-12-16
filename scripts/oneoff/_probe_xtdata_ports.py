import sys, time
sys.path.insert(0, r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages")
from xtquant import xtdata
for port in (58600, 8086, 51314, 51315, 58610):
    try:
        xtdata.reconnect(port=port)
        t0=time.time()
        d=xtdata.get_market_data_ex([], ["000001.SZ"], period="1d", start_time="20261128", end_time="20261130", dividend_type="none")
        print("PORT", port, "OK", len(d.get("000001.SZ", [])), "rows", round(time.time()-t0,1), "s")
    except Exception as e:
        print("PORT", port, "FAIL", type(e).__name__, str(e)[:80])
