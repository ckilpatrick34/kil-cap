import json, math, sys
from collections import defaultdict
sys.path.insert(0, __import__('os').path.dirname(__file__))
from ladder_bt import fee
R = [r for r in json.load(open(sys.argv[1])) if r['off'] <= 30]
cts = sorted({r['ct'] for r in R}); cut = cts[int(len(cts) * .6)]
def buy(r, stake=10.0):
    p = round(r['no'], 2)
    if not 0.01 <= p <= 0.99: return None
    c = int(stake // p)
    while c > 0 and c * p + fee(c, p) > stake: c -= 1
    if c < 1: return None
    cost = c * p + fee(c, p)
    return cost, (0 if r['yes_won'] else c) - cost
def stats(sel):
    ev = defaultdict(lambda: [0, 0]); n = 0
    for r in sel:
        x = buy(r)
        if not x: continue
        n += 1; k = (r['ev'], r['off']); ev[k][0] += x[0]; ev[k][1] += x[1]
    if not ev: return dict(n=0)
    e = [v[1] for v in ev.values()]; st = sum(v[0] for v in ev.values())
    m = sum(e) / len(e); sd = (sum((y - m) ** 2 for y in e) / max(1, len(e) - 1)) ** .5
    return dict(n=n, ev=len(e), pnl=round(sum(e), 1), roi=round(sum(e) / st, 4), z=round(m / (sd / len(e) ** .5), 2) if sd else 0, worst=round(min(e), 1))
def edge(r, k=1.0):
    # model P(no) with vol scaled by k: rescale distance
    return None
rules = {
 'naive all buckets': lambda r: True,
 'NO price <=0.97': lambda r: r['no'] <= .97,
 'NO 0.80-0.97': lambda r: .80 <= r['no'] <= .97,
 'NO 0.90-0.97': lambda r: .90 <= r['no'] <= .97,
 'dist>1.5 sigma': lambda r: r['dist'] > 1.5,
 'dist>2 sigma, NO<=0.97': lambda r: r['dist'] > 2 and r['no'] <= .97,
 'model edge>2c': lambda r: (1 - r['py']) - r['no'] > .02,
 'model edge>5c': lambda r: (1 - r['py']) - r['no'] > .05,
 'model edge>5c, NO>=0.6': lambda r: (1 - r['py']) - r['no'] > .05 and r['no'] >= .6,
 'model edge>10c': lambda r: (1 - r['py']) - r['no'] > .10,
}
for sub in ('all', 'KXBTC', 'KXBTCD', 'KXETH'):
    print('==', sub)
    for name, f in rules.items():
        for off in (5, 10, 15, 30):
            s = [r for r in R if r['off'] == off and f(r) and (sub == 'all' or r['ser'] == sub)]
            tr = stats([r for r in s if r['ct'] < cut]); te = stats([r for r in s if r['ct'] >= cut])
            print(f"{name:28s} off{off:>3} TRAIN {tr}  TEST {te}")
