from routes import *

def wave(x,loads,j,start):
    day=x.day
    cost,paths=x.paths(x.mask(loads))
    bid='b'+str(j)
    supply,trucks=x.forward(paths,start,loads,bid)
    trips=[]
    for site,mask in loads.items():
        q=x.travelplan(site,mask,supply[site])
        if q is None:return None
        trips+=list(q[1])
    cutoff=max(t['return_complete'] for t in trips)
    end=x.collect(trucks,paths,loads,cutoff)
    if end>day.cycle_end:return None
    return cutoff,end,trucks,trips

def merged(x,groups):
    assert sum(sum(m.bit_count() for m in l.values()) for l in groups)==x.n
    stamps=[x.day.cycle_start]
    cuts=[]; trucks=[]; vans=[];assignment={};pool=0
    for j,g in enumerate(groups,1):
        q=wave(x,g,j,stamps[-1])
        if not q:return None
        cutoff,end,ts,vs=q
        stamps.append(end)
        trucks+=ts;vans+=vs;cuts.append(cutoff)
        pool=max(pool,sum(m.bit_count() for m in g.values()))
        for s,mask in g.items():
            for i in bits(mask):assignment[x.local[s][i].id]='b'+str(j)
    assert len(assignment)==x.n
    stamps[-1]=x.day.cycle_end
    vans=x.slots(vans)
    if not vans:return None
    return x.make5(assignment,stamps,cuts,pool,trucks,vans)

def splits(x,inc):
    ub=inc['cost']['total']
    # Two round partitions. Whole stations plus at most one split station.
    lo2=w2*sum(x.match(s,m)[0] for s,m in x.nloc.items())
    candidates=[]
    for split in (None,*x.sites):
        bm=(1<<x.sid[split]) if split else 0
        for a in submasks(x.all^bm):
            b=x.all^a^bm
            if not (a|bm) or not (b|bm):continue
            lower=lo2+c*x.n+2*w1*(x.paths(a|bm)[0]+x.paths(b|bm)[0])
            if lower+h*math.ceil(x.n/2)>=ub-1e-8:continue
            qa=sum(len(x.local[x.sites[i]]) for i in bits(a))
            full=x.nloc[split] if split else 0
            for partial in (range(1,full) if split else (0,)):
                first=qa+partial.bit_count()
                floor=lower+h*max(first,x.n-first)
                if floor>=ub-1e-8: continue
                if split:
                    floor+=w2*(x.match(split,partial)[0]+x.match(split,full^partial)[0]-x.match(split,full)[0])
                if floor<ub-1e-8:
                    candidates.append((floor,a,b,split or '',partial))
    tried=0
    for floor,a,b,split,partial in sorted(candidates):
        if floor>=ub-1e-8:break
        A,B=[{x.sites[i]:x.nloc[x.sites[i]] for i in bits(setid)} for setid in (a,b)]
        if split:
            A[split]=partial;B[split]=x.nloc[split]^partial
        if max(x.local[s][i].pickup_window[0] for s,g in A.items() for i in bits(g))+1800>min(x.local[s][i].delivery_window[1] for s,g in B.items() for i in bits(g)):continue
        tried+=1
        cand=merged(x,[A,B])
        if cand and cand['cost']['total']<ub-1e-8:
            ub=cand['cost']['total'];inc=cand
    return inc,len(candidates),tried

def main(k):
    x=Case(k)
    old=saved(here/'reference'/k/'M5.json',k,5)
    result,num,tried=splits(x,old)
    m6=x.to6(result,'two_wave_transfer')
    assert m6['cost']['total']<=result['cost']['total']+1e-6
    for m,r in [(5,result),(6,m6)]:
        dump(here/'split'/k/f'M{m}.json',stamped(k,m,r))
    print(k,num,tried,'M3',round(old['cost']['total'],4),'M5',round(result['cost']['total'],4),'box',result['container_pool_size'],flush=True)

if __name__=='__main__':
    import traceback,gc
    for k in keys:
        try:main(k)
        except Exception:traceback.print_exc()
        gc.collect()
