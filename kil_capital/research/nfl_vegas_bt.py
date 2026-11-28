import sys
import csv, math
from collections import defaultdict
G=[g for g in csv.DictReader(open(sys.argv[1])) if g['result'] and g['spread_line'] and g['total_line'] and int(g['season'])>=2006]
def f(x):
    try: return float(x)
    except: return None
rows=[]
for g in G:
    sp=f(g['spread_line']); res=f(g['result']); tl=f(g['total_line']); tot=f(g['total'])
    # spread_line>0 => home favored by sp. home covers if res>sp
    hc = 1 if res>sp else (0 if res<sp else None)
    ov = 1 if tot>tl else (0 if tot<tl else None)
    wd=f(g['wind']); hr=f(g['home_rest']); ar=f(g['away_rest'])
    hm=f(g['home_moneyline']); am=f(g['away_moneyline'])
    def ip(m): return None if m is None else (100/(m+100) if m>0 else -m/(-m+100))
    ph=ip(hm); pa=ip(am); mlh = ph/(ph+pa) if ph and pa else None
    gt=g['gametime'] or ''; wk=g['weekday']
    prime = wk in ('Monday','Thursday') or (wk=='Sunday' and gt>='20:00')
    rows.append(dict(s=int(g['season']),sp=sp,abs=abs(sp),hc=hc,ov=ov,tl=tl,wind=wd,roof=g['roof'],div=g['div_game']=='1',
        prime=prime,post=g['game_type']!='REG',restd=(hr-ar) if hr is not None and ar is not None else None,mlh=mlh,week=int(g['week'])))
# a rule: (name, selector, side) side fn returns 1 if the bet wins, 0 lose, None push
def fav_cover(r): return None if r['hc'] is None else (r['hc'] if r['sp']>0 else 1-r['hc'])
def dog_cover(r): c=fav_cover(r); return None if c is None else 1-c
def home(r): return r['hc']
def away(r): return None if r['hc'] is None else 1-r['hc']
def under(r): return None if r['ov'] is None else 1-r['ov']
def over(r): return r['ov']
# spread implied home win prob via normal sd 13.5 vs ML-implied
from statistics import NormalDist
N=NormalDist(0,13.45)
def mlgap(r): return None if r['mlh'] is None else r['mlh']-N.cdf(r['sp'])
rules=[]
for lo,hi in ((0,2.5),(2.5,3.5),(3.5,6.5),(6.5,7.5),(7.5,10),(10,14),(14,40)):
    rules.append((f'fav spread {lo}-{hi}',lambda r,lo=lo,hi=hi:lo<r['abs']<=hi,fav_cover))
    rules.append((f'dog spread {lo}-{hi}',lambda r,lo=lo,hi=hi:lo<r['abs']<=hi,dog_cover))
    rules.append((f'home dog {lo}-{hi}',lambda r,lo=lo,hi=hi:lo<r['abs']<=hi and r['sp']<0,home))
    rules.append((f'road dog {lo}-{hi}',lambda r,lo=lo,hi=hi:lo<r['abs']<=hi and r['sp']>0,away))
for lo,hi in ((0,38),(38,42),(42,46),(46,50),(50,80)):
    rules.append((f'under total {lo}-{hi}',lambda r,lo=lo,hi=hi:lo<r['tl']<=hi,under))
    rules.append((f'over total {lo}-{hi}',lambda r,lo=lo,hi=hi:lo<r['tl']<=hi,over))
rules+= [('under wind>=15',lambda r:r['wind'] is not None and r['wind']>=15 and r['roof'] in('outdoors','open'),under),
 ('under wind>=10',lambda r:r['wind'] is not None and r['wind']>=10 and r['roof'] in('outdoors','open'),under),
 ('under prime time',lambda r:r['prime'],under),('over prime time',lambda r:r['prime'],over),
 ('under div game',lambda r:r['div'],under),('dog div game',lambda r:r['div'],dog_cover),
 ('under playoffs',lambda r:r['post'],under),('dog playoffs',lambda r:r['post'],dog_cover),
 ('rest edge>=3 side',lambda r:r['restd'] is not None and abs(r['restd'])>=3,lambda r:home(r) if r['restd']>0 else away(r)),
 ('ML says home better (gap>3%) -> home ATS',lambda r:(mlgap(r) or 0)>.03,home),
 ('ML says away better (gap<-3%) -> away ATS',lambda r:(mlgap(r) or 0)<-.03,away),
 ('dog late season wk>=15',lambda r:r['week']>=15 and not r['post'],dog_cover),
 ('under dome',lambda r:r['roof'] in('dome','closed'),under),('over dome',lambda r:r['roof'] in('dome','closed'),over),
]
def st(sel,side):
    o=[side(r) for r in sel]; o=[x for x in o if x is not None]
    if not o: return (0,0,0)
    w=sum(o)/len(o); z=(w-.5)/math.sqrt(.25/len(o)); roi=(w*(100/110)-(1-w))
    return (len(o),w,z,roi)
P=[('TRAIN 06-18',lambda r:r['s']<=2018),('VAL 19-23',lambda r:2019<=r['s']<=2023),('TEST 24-26',lambda r:r['s']>=2024)]
out=[]
for name,sel,side in rules:
    res=[st([r for r in rows if p(r) and sel(r)],side) for _,p in P]
    out.append((name,res))
for name,res in sorted(out,key=lambda x:-x[1][0][2] if x[1][0][0] else 0):
    s=' | '.join(f"n={n:4d} {w*100:5.1f}% z={z:+.2f}" for n,w,z,*_ in res)
    keep = all(x[0] and x[1]>.5 for x in res) and res[0][2]>1.5
    print(('KEEP ' if keep else '     ')+f"{name:42s} {s}")
