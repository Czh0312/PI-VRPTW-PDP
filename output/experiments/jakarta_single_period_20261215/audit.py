from routes import *
from statistics import median
import gc
def near(a,b,tol=1e-5):
    assert abs(a-b)<tol,(a,b)
def clock_min(r):
    return r.get('time_tick_subdivision',1)*60
def recost(k,m,p,r):
    audit=verify(p,m,r)
    with (new/cases[k]['file']).open(encoding='utf-8-sig') as f:
        nodes={o['node_id']:(float(o['x']),float(o['y'])) for o in csv.DictReader(f)}
    lengths=[];hours=[]; work=[]
    for level in ('e1','e2'):
        vehicles=defaultdict(float)
        length=0.
        for t in r[level+'_trips']:
            base='D0' if level=='e1' else t['satellite_id']
            path=[base]+[e['site_id'] if level=='e1' else e['order_id'].removesuffix('_order') for e in t['events']]+[base]
            length+=sum(math.dist(nodes[a],nodes[b]) for a,b in zip(path,path[1:]))
            prep=0
            if any(e['kind']=='d' for e in t['events']):prep=(2 if level=='e1' else 1)*clock_min(r)
            vehicles[(base,t['vehicle_id'])]+=(t['return_complete']-t.get('loading_start',t['departure']-prep))/clock_min(r)
        near(length,audit['distances'][level])
        near(sum(vehicles.values()),audit['time_metrics']['working_minutes'][level])
        lengths.append(length);hours.append(max(vehicles.values())/60);work.append(sum(vehicles.values())/60)
    n=p.total;pool=r['container_pool_size']
    if m==1:assert not pool
    if m==3:assert pool==n
    if m==6:assert pool==audit['minimum_pool_for_schedule']
    amounts=defaultdict(int)
    for t in r['e1_trips']:
        d=sum(e['quantity'] for e in t['events'] if e['kind']=='d')
        b=sum(e['quantity'] for e in t['events'] if e['kind']=='p')
        if d:amounts[t.get('loading_start',t['departure']-2*clock_min(r))]+=d
        if b:amounts[t['return_complete']+15*clock_min(r)]-=b
    now=peak=0
    for tick,count in sorted(amounts.items()):
        now+=count;peak=max(peak,now)
    if m!=1:
        assert now==0 and peak<=pool
        if m in (5,6):assert peak==pool,(k,m,peak,pool)
    e1=lengths[0]*w1;e2=lengths[1]*w2
    box=pool*h if m!=1 else n*paper
    clean=c*n if m!=1 else 0.
    cost=e1+e2+box+clean
    near(cost,r['cost']['total'])
    for comp in ('e1_vehicles','e2_vehicles','e1_work','e2_work','tracking','container_wear'):
        near(r['cost']['components'].get(comp,0),0)
    return dict(k=k,m=m,n=n,pool=pool,peak=peak if m!=1 else None,box=box,wash=clean,e1=e1,e2=e2,
                travel=e1+e2,cost=cost,dist1=lengths[0],dist2=lengths[1],maxtruck=hours[0],
                maxvan=hours[1],veh_h1=work[0],veh_h2=work[1],trips1=len(r['e1_trips']),trips2=len(r['e2_trips']),
                batch=r.get('cycle_batch_count'))
def raw(k,m,p):
    path=here/'native'/k/f'M{m}.json'
    trial=read(path)
    assert trial['seed']==42 and trial['seconds']==30
    r=saved(path,k,m)
    i=r['info']
    if trial['valid']:
        s=recost(k,m,p,r)
        val=s['cost']
    else:
        assert i.get('objective') is None
        val=None
    assert not i.get('proven_infeasible')
    return dict(k=k,m=m,elapsed=trial['elapsed'],status=i['status'],ok=trial['valid'],cost=val,
                  pool=r.get('container_pool_size') if trial['valid'] and m!=1 else None,
                  opt=bool(i.get('proven_optimal')),lb=i.get('bound',i.get('best_bound')),gap=i.get('gap',i.get('mip_gap')))
def choose(k,m,p,bnd,trial,preview=False):
    folders=['reference'] if m in (1,3) else ['reference','split','event']
    if m==6:folders+=['control']
    if (here/'refined'/k/f'M{m}.json').exists():folders+=['refined']
    if trial is not None and trial['ok']:folders+=['native']
    if m in (1,3):
        lower=read(here/'reference'/k/f'M{m}.json')['lower']
    else:
        lower=bnd['cost_lb']
    # For M1/M3 use the independently attained bound. Keep solver rounding
    # (including any small excess over the route price) in the raw file.
    if m in (5,6) and trial is not None and trial['lb'] is not None:
        lower=max(lower,trial['lb'])
    items=[]
    for folder in folders:
        path=here/folder/k/f'M{m}.json'
        cand=saved(path,k,m)
        cost=cand['cost']['total']
        items.append((cost,folder,cand))
    best=min(u[0] for u in items)
    # Among numerically equal-cost feasible choices, prefer fewer boxes, then less vehicle occupancy.
    # No waiting or labour penalty enters the cost. Keep raw solver output separately.
    def tiebreak(u):
        row=recost(k,m,p,u[2])
        return (row['pool'],max(row['maxtruck'],row['maxvan']),row['veh_h1']+row['veh_h2'],u[1]!='native',u[1]!='reference')
    cost,label,r=min((u for u in items if u[0]<=best+1e-7),key=tiebreak)
    if trial and trial['opt']:near(cost,trial['cost'],0.0002)
    assert cost+1e-5>=lower,(k,m,cost,lower)
    s=recost(k,m,p,r)
    if m in (1,3):near(cost,lower)
    if not preview:dump(here/'selected'/k/f'M{m}.json',dict(stamped(k,m,r),source=label,lower=lower))
    return dict(s,source=label,solver=r['solver'],lb=lower,uppergap=max(0,1-lower/cost),verified=abs(cost-lower)<1e-5)
def pct(a,b):
    return 100*(a-b)/a
def compare(group,mask,m):
    rows=[group[k] for k in mask]
    val=lambda m,field:sum(r[m][field] for r in rows)
    price=lambda m:val(m,'cost')
    n=len(rows);q=sum(r[1]['n'] for r in rows);cost=price(m)
    A=price(1);B=price(3)
    save=[r[3]['cost']-r[m]['cost'] for r in rows]
    assert min(save)>-1e-5
    result=dict(m=m,count=n,q=q,C1=A,C3=B,cost=cost,pool=val(m,'pool'),boxes=q-val(m,'pool'),
         transport=val(m,'travel'),wash=val(m,'wash'),fee=val(m,'box'),direct=B-cost,
         material=(q-val(m,'pool'))*h,route=val(3,'travel')-val(m,'travel'),
         Psave=A-cost,Ppct=pct(A,cost),PAmean=mean(pct(r[1]['cost'],r[m]['cost']) for r in rows),
         Bpct=pct(B,cost),BAmean=mean(pct(r[3]['cost'],r[m]['cost']) for r in rows),
         win=sum(v>1e-6 for v in save),paperwin=sum(r[1]['cost']>r[m]['cost']+1e-6 for r in rows),
         proof=sum(r[m]['verified'] for r in rows),lb=val(m,'lb'),without6=price(0))
    near(result['material']+result['route'],result['direct'])
    return result
def build(preview):
    floor={b['case']:b for b in read(here/'bounds.json')}
    native=[];group={}
    for k in keys:
        vals={}
        for m in models:
            p,_=inst(k,m)
            trial=raw(k,m,p) if (here/'native'/k/f'M{m}.json').exists() else None
            if trial:native.append(trial)
            assert preview or trial is not None
            vals[m]=choose(k,m,p,floor[k],trial,preview)
            if m==6:
                ctrl=saved(here/'control'/k/'M6.json',k,6)
                assert len({tr['loading_start'] for tr in ctrl['e1_trips']})==1
                vals[0]=recost(k,6,p,ctrl)
                assert vals[0]['pool']==vals[0]['n']
                vals[0]['lb']=floor[k]['unreused6_lb']
        group[k]=vals
        assert vals[6]['cost']<=vals[5]['cost']+1e-6
        for m in (5,6):
            assert vals[m]['cost']<=vals[3]['cost']+1e-6
        print(k,*[f"{vals[m]['cost']:.4f}" for m in (1,3,5,6,0)],*[vals[m]['pool'] for m in (5,6)],flush=True)
        gc.collect()
    groups={str(n):[k for k in keys if group[k][1]['n']==n] for n in (7,20,50)}
    groups['all']=keys
    stats=[]
    for scope,mask in groups.items():
        for m in (5,6):
            st=compare(group,mask,m); stats.append(dict(scope=scope,**st))
            print(scope,m,*[round(st[f],5) for f in ('C1','C3','cost','Psave','Ppct','direct','Bpct','material','route','win','proof','without6')])
    print('native',len(native),sum(t['ok'] for t in native),sum(t['opt'] for t in native))
    result=dict(profile=profile.hash,case_order=keys,group=group,summaries=stats,native=native)
    dump(here/('preview.json' if preview else 'audit.json'),result)
    return result
if __name__=='__main__':build('--preview' in sys.argv)
