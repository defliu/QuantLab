import csv, io
from collections import defaultdict, deque

V13 = r"D:\QuantLab\projects\Project_16_LightGBM股票大师\data\qmt_trade_log.csv"
G2  = r"D:\QMT_POOL\g2_bridge\g2_trade_log.csv"
EXCL = {"300684.SZ"}

def fee_buy(amt, comm=0.0002, cmin=5.0, trans=0.00001):
    return max(cmin, amt*comm) + amt*trans

def fee_sell(amt, comm=0.0002, cmin=5.0, stamp=0.0005, trans=0.00001):
    return max(cmin, amt*comm) + amt*stamp + amt*trans

def run(path, name):
    rows=[]
    with io.open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if (r.get("code") or "").strip() in EXCL: continue
            rows.append(r)
    q=defaultdict(deque); realized=0.0; curve=[]; zero=0
    for r in rows:
        code=r["code"].strip(); side=r["side"].strip().upper()
        vol=float(r["vol"]); px=float(r["price"])
        amt=vol*px
        if side.startswith("B"):
            if amt<=0: continue
            q[code].append([vol,(amt+fee_buy(amt))/vol])
        elif side.startswith("S"):
            if px<=0: zero+=1
            rem=vol
            while rem>1e-9 and q[code]:
                lot=q[code][0]; take=min(rem,lot[0])
                if amt>0:
                    realized += (take*px - take*px*(0.0002+0.0005+0.00001) if take*px>5 else take*px-5) - lot[1]*take
                lot[0]-=take; rem-=take
                if lot[0]<=1e-9: q[code].popleft()
            curve.append((r["time"], realized))
    peak=-1e9; mdd=0.0; peak_t=None; trough_t=None; cur_peak_t=None
    for t,eq in curve:
        v=100000.0+eq
        if v>peak: peak=v; cur_peak_t=t
        dd=(peak-v)/peak
        if dd>mdd: mdd=dd; peak_t=cur_peak_t; trough_t=t
    print("=== %s ===" % name)
    print("realized = %.2f  (n_sell=%d, zero_price_sell=%d)" % (realized, len(curve), zero))
    print("equity proxy: start 100000 -> %.2f  (%+.2f%%)" % (100000+realized, realized/1000.0))
    print("realized-only maxDD = %.2f%%  peak@%s -> trough@%s" % (mdd*100, peak_t, trough_t))
    print("positions:", {k:(int(sum(x[0] for x in v)), round(sum(x[0]*x[1] for x in v)/max(1,sum(x[0] for x in v)),4)) for k,v in q.items() if sum(x[0] for x in v)>0})

run(V13, "V13")
run(G2, "G2")
