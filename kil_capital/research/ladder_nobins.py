import json,sys
from collections import defaultdict
sys.path.insert(0, __import__('os').path.dirname(__file__)); from ladder_bt import fee
R=[r for r in json.load(open(sys.argv[1])) if r['off'] in (10,15,30) and 0.5<=r['no']<=0.99]
cts=sorted({r['ct'] for r in R}); cut=cts[int(len(cts)*.6)]
bins=[(.5,.7),(.7,.8),(.8,.85),(.85,.9),(.9,.93),(.93,.95),(.95,.97),(.97,.99)]
for half,f in (('TRAIN',lambda r:r['ct']<cut),('TEST',lambda r:r['ct']>=cut)):
  print(half)
  for lo,hi in bins:
    s=[r for r in R if lo<=r['no']<hi and f(r)]
    if not s: continue
    p=sum(r['no'] for r in s)/len(s); w=sum(not r['yes_won'] for r in s)/len(s)
    fe=sum(fee(100,r['no'])/100 for r in s)/len(s)
    ev=defaultdict(float)
    for r in s: ev[r['ev']]+=((0 if r['yes_won'] else 1)-r['no']-fee(100,r['no'])/100)
    e=list(ev.values()); m=sum(e)/len(e); sd=(sum((x-m)**2 for x in e)/max(1,len(e)-1))**.5
    print(f"  NO {lo:.2f}-{hi:.2f} n={len(s):4d} ev={len(e):3d} avgprice={p:.3f} NOwin={w:.3f} edge/contract={w-p-fe:+.4f} z_evt={m/(sd/len(e)**.5) if sd else 0:+.2f}")
