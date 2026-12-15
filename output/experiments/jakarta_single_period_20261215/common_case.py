"""One-day rental equivalent. Run with the thesis project as the working directory."""
from pathlib import Path
import csv, json, sys, hashlib, math, copy, time, contextlib, io
from statistics import mean
from zipfile import ZipFile
root=Path.cwd()
sys.path.insert(0,str(root))
from tools.configuration.loader import load_routing_case, load_json
from models.common.cycle import load_instance as batch
from models.common.no_batch import load_instance as no_batch
from models.common.cycle.audit import audit_solution as audit15
from models.common.no_batch.audit import audit_solution as audit6
from models.common.period_cost import JointCostProfile, same_period_cost
from models.routing.service import solve_routing

here=Path(__file__).resolve().parent
original=root/'data'/'jakarta'
new=original
cost_file=original/'economic_single_period.json'
def read(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))
def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def dump(p,d):
    p.parent.mkdir(exist_ok=True,parents=True)
    p.write_text(json.dumps(d,indent=2,ensure_ascii=False,allow_nan=False,default=str)+'\n',encoding='utf-8')
def table(name,rows):
    with (here/name).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,list(rows[0]))
        w.writeheader()
        for row in rows:
            w.writerow({k:round(v,8) if isinstance(v,float) else v for k,v in row.items()})
with (new/'case_index.csv').open(encoding='utf-8-sig') as f:
    cases={r['base_case_id']:r for r in csv.DictReader(f)}
assert len(cases)==15
def problem(k,m,cap=None):
    path=original/cases[k]['file']
    cfg,fl=load_routing_case(path,model=m,use_pool_config=False)
    assert Path(cfg['economic_config'])==cost_file
    p=(no_batch if m==6 else batch)(cfg,fl)
    if cap is not None:
        assert m==6
        p=p.with_options(pool_max=cap)
    assert p.cost_profile.hash==profile.hash and not p.cost_profile.charges_work
    assert p.cost_profile.wear_cost_per_use==0
    return p,cfg

def verify(p,m,r):
    assert r['model']==m
    if m==6:
        assert p.objective_mode=='total_cost' and r['info'].get('objective_mode','total_cost')=='total_cost'
    else:
        assert r['objective_mode']=='cost'
    a=(audit6 if m==6 else audit15)(p,copy.deepcopy(r),repeat=False)
    assert a['valid'],a['errors'][:2]
    assert not a['periodic_replay']['valid']
    assert same_period_cost(r['cost'],a['cost']) and abs(r['info']['objective']-a['cost']['total'])<1e-5
    assert a['container_balance']['issued']==p.total
    assert a['container_balance']['returned_to_depot']==(p.total if p.reusable else 0)
    assert r['economic_profile_hash']==p.cost_profile.hash
    return a

from functools import lru_cache
from collections import defaultdict, Counter
profile=JointCostProfile(read(cost_file))
rates=profile.rates
for field,target in dict(container_pool_cost_per_period=0.28,cleaning_cost_per_return=0.10,
                         single_use_package_price=3.10,e1_distance_cost_per_km=.6592,e2_distance_cost_per_km=.19288).items():
    assert rates[field]==target
assert not profile.charges_work and not profile.wear_cost_per_use
assert all(rates[k]==0 for k in ('tracking_cost_per_use','e1_vehicle_cost_per_cycle','e2_vehicle_cost_per_cycle',
                            'e1_trip_cost','e2_trip_cost','single_use_disposal_cost_per_package'))
for item in cases.values():
    baseline=here/'earlier'/'native'/item['base_case_id']/'M1.json'
    assert sha(original/item['file'])==read(baseline)['sha_csv']
models=(1,3,5,6)
keys=sorted(cases,key=lambda k:(int(k[-3:]),[1,5,2,3,4].index(int(k[2]))))
def inst(k,m):
    p,cfg=problem(k,m)
    assert p.cost_profile.hash==profile.hash and not p.free_assignment and p.reusable==(m!=1)
    if m==6: assert p.objective_mode=='total_cost'
    else: assert cfg.get('objective_mode','cost')=='cost'
    assert p.total==int(cases[k]['customer_count'])
    return p,cfg
def stamped(k,m,r):
    return dict(key=k,model=m,profile=profile.hash,sha_csv=sha(new/cases[k]['file']),result=r)
def saved(path,k,m):
    d=read(path)
    assert d['sha_csv']==sha(new/cases[k]['file']) and d['profile']==profile.hash and d['key']==k and d['model']==m
    return d['result']
