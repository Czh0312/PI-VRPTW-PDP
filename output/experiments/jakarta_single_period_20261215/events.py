"""Extra one-day route search. The selected solutions have no native Gurobi claims."""
from split_route import *
import heapq

def priority(x,S):
    # Relax trips to a sequence of visits, each carrying a site's orders together.
    # Ranks relay paths only; not claimed to be a lower bound for the full M6.
    req={}
    for i in bits(S):
        s=x.sites[i]
        earliest=max(o.pickup_window[0]+o.service_time+x.tt[o.customer,s]+x.day.e2_return_unload_time for o in x.local[s])
        req[i]=1<<i
        for j in bits(S):
            t=x.sites[j]
            last=min(o.delivery_window[1]-x.tt[t,o.customer]-x.day.e2_dispatch_prep_time-x.p.service(t) for o in x.local[t])
            if last<earliest+x.p.service(s)+x.tt[s,t]:req[i]|=1<<j
    def next_visits(left,picks):
        for j in bits(left):
            yield (j,'d'),left^(1<<j),picks
        if not left:
            for j in bits(picks):
                yield (j,'p'),left,picks^(1<<j)
    @lru_cache(None)
    def best(at,left,picks):
        if not picks:return x.dd[at,x.d]
        return min(x.dd[at,x.sites[step[0]]]+best(x.sites[step[0]],a,b) for step,a,b in next_visits(left,picks))
    def alternatives(mask,rank):
        if not mask:return [(0.,())]
        q=[(best(x.d,mask,mask),0.,x.d,mask,mask,())]
        ans=[]
        while q and len(ans)<rank:
            z,val,at,left,picks,path=heapq.heappop(q)
            if not picks:
                ans.append((z,path))
                continue
            for step,a,b in next_visits(left,picks):
                s=x.sites[step[0]]
                cost=val+x.dd[at,s]
                heapq.heappush(q,(cost+best(s,a,b),cost,s,a,b,path+(step,)))
        return ans
    pairs=sorted((best(x.d,a,a)+best(x.d,S^a,S^a),a,S^a) for a in submasks(S) if (a&S&-S))
    candidates=set()
    for i,(val,a,b) in enumerate(pairs):
        if i>=10 or val>pairs[0][0]+3.:break
        num=20 if i<3 else 3
        for v1,q1 in alternatives(a,num):
            for v2,q2 in alternatives(b,num):
                if v1+v2<=pairs[0][0]+3.:
                    candidates.add((v1+v2,tuple(t for t in (q1,q2) if t)))
    standard=tuple(tuple((x.sid[s],'d') for s in path)+tuple((x.sid[s],'p') for s in path[::-1]) for path in x.paths(S)[1])
    direct=sum(x.dd[a,b] for t in standard for walk in [[x.d]+[x.sites[j] for j,_ in t]+[x.d]] for a,b in zip(walk,walk[1:]))
    result=sorted(candidates)[:65]
    if (direct,standard) not in result:result.append((direct,standard))
    return result

def masks(x,z):
    if not z:return [(0,0,0,0.)]
    allz=x.nloc[z]; local=x.local[z]; pairs=[]
    earliest=min(o.delivery_window[1] for s in x.sites if s!=z for o in x.local[s])
    latest=max(o.pickup_window[0] for s in x.sites if s!=z for o in x.local[s])
    early=sum(1<<i for i,o in enumerate(local) if o.pickup_window[0]+1500<earliest)
    late=sum(1<<i for i,o in enumerate(local) if o.delivery_window[1]>latest+1500)
    for a in submasks(early):
        for d in submasks(late):
            if a&d:continue
            b=allz^a^d
            val=sum(x.match(z,w)[0] for w in (a,b,d))*w2+(x.n-a.bit_count()-d.bit_count())*h
            pairs.append((a,b,d,val))
    return sorted(pairs,key=lambda t:t[3])

def extra5(x,z,choices,inc):
    if not z:return inc
    value=inc['cost']['total']
    m=x.all^(1<<x.sid[z])
    const=2*x.paths(m)[0]*w1+c*x.n+w2*sum(x.match(s,x.nloc[s])[0] for s in x.sites if s!=z)
    for a,b,d,cost in choices:
        if cost+const>=value-1e-7:continue
        before=[{z:a}] if a else []
        after=[{z:d}] if d else []
        middle={s:mask for s,mask in x.nloc.items() if s!=z}
        if b:middle[z]=b
        r=merged(x,before+[middle]+after)
        if r and r['cost']['total']<value-1e-7:
            inc=r;value=r['cost']['total']
    return inc

def extra6(x,z,choices,inc):
    S=x.all if z is None else x.all^(1<<x.sid[z])
    paths=priority(x,S)
    day=x.day
    minimum_van=sum(x.match(s,x.nloc[s])[0] for s in x.sites if s!=z)
    value=inc['cost']['total']
    count=0
    @lru_cache(None)
    def stop(s,mask,ready):
        if ready+day.e2_dispatch_prep_time>min(x.local[s][j].delivery_window[1]-x.tt[s,x.local[s][j].customer] for j in bits(mask)):return None
        return x.travelplan(s,mask,ready)
    @lru_cache(None)
    def chain(path,load):
        now=load+day.e1_load_time;at=x.d
        cost=0.; events=[];vans=[]; done={}
        for s,kind,mask in path:
            now+=x.tt[at,s]
            if kind=='p':
                now=max(now,done[s])
            events.append(dict(site_id=s,kind=kind,quantity=mask.bit_count(),start=now,
                               order_ids=[x.local[s][i].id for i in bits(mask)]))
            now+=x.p.service(s)
            if kind=='d':
                item=stop(s,mask,now)
                if item is None:return None
                cost+=item[0]
                vans+=list(item[1])
                done[s]=max(t['return_complete'] for t in item[1])
            at=s
        end=now+x.tt[at,x.d]+day.depot_return_unload_time
        if end+day.cleaning_duration>day.cycle_end:return None
        return dict(loading_start=load,departure=load+day.e1_load_time,return_complete=end,events=events),vans,cost
    def local(mask):
        return ((z,'d',mask),(z,'p',mask))
    # Earliest departure for a colocated return can release containers for
    # either linehaul vehicle. Late dispatches can reuse the first clean returns.
    bestpack=None
    for miles,walks in paths:
        if miles*w1+minimum_van*w2+c*x.n+choices[0][-1]>=value-1e-7:break
        trunk=tuple(tuple((x.sites[j],kind,x.nloc[x.sites[j]]) for j,kind in w) for w in walks)
        for a,b,d,bound in choices:
            if miles*w1+minimum_van*w2+c*x.n+bound>=value-1e-7:break
            if x.n-a.bit_count()-d.bit_count()<max(a.bit_count(),d.bit_count()):continue
            start=day.cycle_start;first=start
            prefix=[]
            if a:
                pre=chain(local(a),start)
                if pre is None:continue
                prefix.append((0,pre))
                first=pre[0]['return_complete']+day.cleaning_duration
            for delayed in range(len(trunk)):
                for middle in (range(len(trunk)) if b else [0]):
                    plan=prefix[:];endings=[]
                    for v,path in enumerate(trunk):
                        if b and v==middle:path=((z,'d',b),)+path+((z,'p',b),)
                        t=chain(path,first if v==delayed else start)
                        if not t:break
                        veh=0 if v==delayed else 1
                        plan.append((veh,t))
                        endings.append((t[0]['return_complete']+day.cleaning_duration,veh,sum(e['quantity'] for e in t[0]['events'] if e['kind']=='p')))
                    if len(endings)!=len(trunk):continue
                    if d:
                        available=0
                        for when,veh,n in sorted(endings):
                            available+=n
                            if available>=d.bit_count():break
                        tail=chain(local(d),when)
                        if tail is None:continue
                        plan.append((veh,tail))
                    trips=[];vans=[];km=0
                    for v,(tr,ts,travel) in plan:
                        trips.append(dict(tr,trip_id='E'+str(len(trips)),vehicle_id=v))
                        vans+=ts;km+=travel
                    supply=defaultdict(int)
                    for tr in trips:
                        supply[tr['loading_start']]+=sum(e['quantity'] for e in tr['events'] if e['kind']=='d')
                        supply[tr['return_complete']+day.cleaning_duration]-=sum(e['quantity'] for e in tr['events'] if e['kind']=='p')
                    load=pool=0
                    for t in sorted(supply):
                        load+=supply[t];pool=max(pool,load)
                    val=miles*w1+km*w2+c*x.n+h*pool
                    count+=1
                    if val>=value-1e-7:continue
                    ts=x.slots(vans)
                    if not ts:continue
                    vs=[dict(t,loading_start=t['departure']-day.e2_dispatch_prep_time) for t in ts]
                    # At a depot-colocated satellite, the late and regular
                    # trips may collect in a different order than generated.
                    # Dispatch all unloaded empties on the first eligible visit.
                    if z:
                        available=sorted((v['return_complete'],e['order_id']) for v in vs
                            if v['satellite_id']==z for e in v['events'] if e['kind']=='p')
                        requests=sorted(((e['start'],i) for i,t in enumerate(trips)
                            for e in t['events'] if e['site_id']==z and e['kind']=='p'))
                        for when,i in requests:
                            take=[oid for tick,oid in available if tick<=when]
                            available=[(tick,oid) for tick,oid in available if tick>when]
                            last=trips[i]['events'][-1]
                            assert last['site_id']==z and last['kind']=='p'
                            seq=trips[i]['events'][:-1]
                            if take:seq=seq+[dict(last,order_ids=take,quantity=len(take))]
                            trips[i]=dict(trips[i],events=seq)
                        assert not available
                    candidate=x.six(trips,vs,'event_resequencing')
                    newcost=candidate['cost']['total']
                    assert newcost<=val+1e-6
                    value=newcost;inc=candidate
    chain.cache_clear();stop.cache_clear()
    return inc,count
def simulate(k):
    x=Case(k)
    z=next((s for s in x.sites if x.dd[s,x.d]<1e-10),None)
    choices=masks(x,z)
    r5=extra5(x,z,choices,saved(here/'split'/k/'M5.json',k,5))
    native5=here/'native'/k/'M5.json'
    if native5.exists() and read(native5)['valid']:
        trial=saved(native5,k,5)
        if trial['cost']['total']<r5['cost']['total']-1e-7:r5=trial
    r6=x.to6(r5,'from_audited_M5')
    r6,num=extra6(x,z,choices,r6)
    out=[]
    for m,r in [(5,r5),(6,r6)]:
        verify(x.ps[m],m,r)
        dump(here/'event'/k/f'M{m}.json',stamped(k,m,r))
        out.append((round(r['cost']['total'],5),r['container_pool_size']))
    print(k,round(saved(here/'reference'/k/'M3.json',k,3)['cost']['total'],5),*out,num,flush=True)
if __name__=='__main__':
    import traceback,gc
    for k in keys:
        try:simulate(k)
        except Exception:traceback.print_exc()
        gc.collect()
