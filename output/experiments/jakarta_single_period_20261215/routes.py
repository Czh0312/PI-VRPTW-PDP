"""Independent bounds and audited feasible routes. Times in seconds."""
from common_case import *
from itertools import product, permutations, combinations
from models.common.cycle.state import empty_result
from models.common.cycle.single_batch_cost import attach_single_batch_cost
from models.common.cycle.calendar import attach_calendar_decisions
from models.common.cycle.joint import lift_result
from models.common.no_batch.instance import VERSION as NB_VERSION
w1=rates['e1_distance_cost_per_km']
w2=rates['e2_distance_cost_per_km']
h=rates['container_pool_cost_per_period']
c=rates['cleaning_cost_per_return']
paper=rates['single_use_package_price']
def bits(x):
    while x:
        t=x&-x; yield t.bit_length()-1; x-=t
def submasks(x):
    s=x
    while True:
        yield s
        if not s: break
        s=(s-1)&x

class Case:
    def __init__(self,k):
        self.k=k
        self.ps={m:inst(k,m)[0] for m in models}
        p=self.p=self.ps[3]
        self.n=p.total
        day=self.day=p.operating_policy
        assert day.consolidated_handoff and day.container_pool_size==p.total
        assert p.fleet.e1_count==2 and p.fleet.e2_per_sat_count==4 and day.e2_max_trips_per_vehicle>=7
        assert 2*p.fleet.container_volume<=p.fleet.e2_volume_cap+1e-7<3*p.fleet.container_volume
        assert day.time_tick_seconds==day.time_tick_subdivision==1
        assert all(o.count==1 and o.service_time==300 and o.min_use_time==3600 and o.release_time==day.cycle_start for o in p.orders)
        self.d=p.depot
        self.sites=tuple(sorted(set(o.satellite for o in p.orders)))
        self.local={s:tuple(sorted((o for o in p.orders if o.satellite==s),key=lambda o:(o.delivery_window[0],o.id))) for s in self.sites}
        self.sid={s:i for i,s in enumerate(self.sites)}
        self.all=(1<<len(self.sites))-1
        self.nloc={s:(1<<len(self.local[s]))-1 for s in self.sites}
        self.net=nodes=tuple(p.network.nodes)
        def order_key(o):
            return (o.id,o.customer,o.satellite,o.service_time,o.delivery_window,o.count,o.goods_weight,o.release_time)
        for x in self.ps.values():
            assert sorted(map(order_key,x.orders))==sorted(map(order_key,p.orders))
            assert vars(p.fleet)==vars(x.fleet) and not x.free_assignment
            assert all(p.travel(i,j)==x.travel(i,j) and p.distance(i,j)==x.distance(i,j) for i,j in product(nodes,repeat=2))
            assert all(abs(x.task(o.id,'d')[2]-p.fleet.container_volume)<1e-7 for o in x.orders)
            assert all(x.service(s)==900 for s in self.sites)
            assert all(getattr(x.operating_policy,t)==getattr(day,t) for t in ('cycle_start','cycle_end','cleaning_duration','e1_load_time','e2_dispatch_prep_time','e2_return_unload_time','depot_return_unload_time','e1_turnaround_time','e2_turnaround_time'))
        self.dd={(i,j):p.distance(i,j) for i,j in product(nodes,repeat=2)}
        self.tt={(i,j):p.travel(i,j) for i,j in product(nodes,repeat=2)}
        assert all(abs(self.dd[i,j]-self.dd[j,i])<1e-8 for i,j in self.dd)
        assert all(self.dd[i,j]<=self.dd[i,z]+self.dd[z,j]+1e-9 for i,j,z in product(nodes,repeat=3))
        for fn in ('hop','paths','match','travelplan','paircost'):
            setattr(self,fn,lru_cache(None)(getattr(self,fn)))
    def mask(self,ss):
        return sum(1<<self.sid[s] for s in set(ss))
    def hop(self,at,left,closed):
        if not left: return (self.dd[at,self.d] if closed else 0.),()
        return min((self.dd[at,s]+cost,(s,)+path)
            for i in bits(left) for s in [self.sites[i]]
            for cost,path in [self.hop(s,left^(1<<i),closed)])
    def paths(self,mask):
        # Shortest cover by at most two open paths starting at the depot.
        if not mask:return 0.,()
        return min((cost+cost2,tuple(q for q in (xs,ys) if q))
            for a in submasks(mask) if a&(mask&-mask)
            for cost,xs in [self.hop(self.d,a,False)] for cost2,ys in [self.hop(self.d,mask^a,False)])
    def paircost(self,s,seq):
        ids=(s,)+tuple(self.local[s][i].customer for i in seq)+(s,)
        return sum(self.dd[i,j] for i,j in zip(ids,ids[1:]))
    def match(self,s,left):
        if not left:return 0.,()
        a=left&-left; i=a.bit_length()-1
        return min((self.paircost(s,seq)+tail,(seq,)+plan)
             for seq in [(i,)]+[(i,j) for j in bits(left-a)]
             for tail,plan in [self.match(s,left-sum(1<<j for j in seq))])
    def make_van(self,s,seq,ready,reuse):
        d=self.day
        depart=ready+d.e2_dispatch_prep_time
        at=s; now=depart; actions=[]
        for i in seq:
            o=self.local[s][i]
            arrival=now+self.tt[at,o.customer]
            now=max(arrival,o.delivery_window[0])
            if now>o.delivery_window[1]: return None
            if not actions:depart+=now-arrival
            actions.append(dict(order_id=o.id,kind='d',start=now))
            now+=o.service_time
            at=o.customer
            if reuse:
                now=max(now+o.min_use_time,o.pickup_window[0])
                if now>o.pickup_window[1]:return None
                actions.append(dict(order_id=o.id,kind='p',start=now))
                now+=o.service_time
        end=now+self.tt[at,s]+d.e2_return_unload_time
        if end+d.e2_turnaround_time>d.cycle_end:return None
        return dict(satellite_id=s,events=actions,departure=depart,return_complete=end)
    def pack(self,s,plan,ready,reuse,tries=3000):
        turn=self.day.e2_turnaround_time
        avail=tuple([ready]*self.p.fleet.e2_per_sat_count)
        # Always try the earliest vehicle, then alternative trip orders.
        memo=set()
        def rec(left,free):
            if not left:return ()
            if (left,free) in memo or len(memo)>=tries:return None
            memo.add((left,free))
            possible=[]
            for idx,job in enumerate(left):
                variants=[]
                for seq in permutations(job):
                    t=self.make_van(s,seq,free[0],reuse)
                    if t:variants.append((t['return_complete'],t['departure'],seq,t))
                if not variants:return None
                end,depart,seq,t=min(variants)
                urgency=min(self.local[s][i].delivery_window[1] for i in seq)
                possible.append((urgency,end,depart,idx,t))
            for _,end,dep,idx,t in sorted(possible):
                tail=rec(left[:idx]+left[idx+1:],tuple(sorted(free[1:]+(end+turn,))))
                if tail is not None:return (t,)+tail
            return None
        return rec(tuple(plan),avail)
    def travelplan(self,s,mask,ready,reuse=True):
        val,plan=self.match(s,mask)
        trial=self.pack(s,plan,ready,reuse)
        if trial is not None:return val,trial
        # Branch on low-cost pairings until a feasible packing is available.
        import heapq
        q=[(val,0.,(),mask)]; checked=0
        while q and checked<160:
            bound,cost,parts,left=heapq.heappop(q)
            if not left:
                checked+=1
                trial=self.pack(s,parts,ready,reuse,tries=350)
                if trial:return cost,trial
                continue
            i=next(bits(left))
            for seq in [(i,)]+[(i,j) for j in bits(left-(1<<i))]:
                rest=left-sum(1<<j for j in seq)
                v=cost+self.paircost(s,seq)
                heapq.heappush(q,(v+self.match(s,rest)[0],v,parts+(seq,),rest))
        return None
    def slots(self,trips):
        vehicles=defaultdict(lambda:[(0,0)]*self.p.fleet.e2_per_sat_count)
        ts=[]
        for j,trip in enumerate(sorted(trips,key=lambda t:(t['departure'],t['return_complete']))):
            s=trip['satellite_id'];free=vehicles[s]
            prep=self.day.e2_dispatch_prep_time
            ok=[i for i,(t,n) in enumerate(free) if t<=trip['departure']-prep and n<self.day.e2_max_trips_per_vehicle]
            if not ok:return None
            v=min(ok,key=lambda i:(free[i][1],free[i][0])); _,n=free[v]
            ts.append(dict(trip,vehicle_id=v,trip_index=n,trip_id=f'V{j}'))
            free[v]=trip['return_complete']+self.day.e2_turnaround_time,n+1
        return ts
    def forward(self,paths,start,groups,bid):
        supply={}; trucks=[]
        for j,path in enumerate(paths):
            depart=start+self.day.e1_load_time
            now=depart; at=self.d
            tr=dict(trip_id=bid+'-T'+str(j),vehicle_id=j,batch_id=bid,departure=depart,events=[])
            for s in path:
                now+=self.tt[at,s]
                tr['events'].append(dict(site_id=s,kind='d',start=now,quantity=groups[s].bit_count()))
                at=s; now+=self.p.service(s); supply[s]=now
            tr['return_complete']=now+self.tt[at,self.d]+self.day.depot_return_unload_time
            trucks.append(tr)
        return supply,trucks
    def collect(self,trucks,paths,loads,cutoff):
        for tr,path in zip(trucks,paths):
            last=tr['events'][-1]
            at=last['site_id']; now=max(cutoff,last['start']+self.p.service(at))
            for s in reversed(path):
                now+=self.tt[at,s]
                tr['events'].append(dict(site_id=s,kind='p',start=now,quantity=loads[s].bit_count()))
                at=s; now+=self.p.service(s)
            tr['return_complete']=now+self.tt[at,self.d]+self.day.depot_return_unload_time
        return max(t['return_complete'] for t in trucks)+self.day.cleaning_duration
    def base(self,m):
        p=self.ps[m]
        day=p.operating_policy
        bid=day.batches[0].id
        if m==3:
            val,paths=self.paths(self.all)
            f1=val*2
        else:
            f1,path=self.hop(self.d,self.all,True)
            paths=(path,)
        sup,trucks=self.forward(paths,day.cycle_start,self.nloc,bid)
        vans=[]; f2=0.
        for s in self.sites:
            q=self.travelplan(s,self.nloc[s],sup[s],m==3)
            assert q is not None,(self.k,s,'packing failed')
            vans.extend(q[1])
            f2+=self.match(s,self.nloc[s])[0]
        lower=f1*w1+f2*w2+(paper if m==1 else h+c)*self.n
        if m==3:
            cutoff=max(t['return_complete'] for t in vans)
            assert self.collect(trucks,paths,self.nloc,cutoff)<=day.cycle_end
        r=empty_result(p,'direct_construction')
        r['e1_trips']=trucks
        r['e2_trips']=self.slots(vans)
        assert r['e2_trips']
        r['info']['status']='FEASIBLE'
        attach_single_batch_cost(p,r)
        verify(p,m,r)
        assert r['cost']['total']>=lower-1e-6
        return r,lower
    def make5(self,assignment,bounds,cuts,pool,trucks,vans):
        p=self.ps[5]; count=len(cuts)
        child=p.fixed_calendar(count,bounds)
        cutoffs={f'b{i+1}':v for i,v in enumerate(cuts)}
        fixed=child.project(assignment,pool,cutoffs)
        raw=empty_result(fixed,'direct_construction')
        raw.update(e1_trips=trucks,e2_trips=vans)
        raw['info']['status']='FEASIBLE'
        res=lift_result(child,raw,assignment,pool,'direct_construction',cutoffs)
        assert res['audit']['valid'],res['audit']['errors'][:2]
        attach_calendar_decisions(p,res,count,bounds)
        verify(p,5,res)
        res.pop('audit',None)
        return res
    def six(self,trucks,vans,tag):
        p=self.ps[6]
        r=dict(schema_version=3,model=6,policy_version=NB_VERSION,batch_mode='no_batch',
            time_unit='ticks',solver=tag,feasible=True,info={'status':'FEASIBLE','objective_mode':'total_cost','proven_optimal':False,'proven_infeasible':False},
            e1_trips=trucks,e2_trips=vans)
        a=audit6(p,r,repeat=False)
        assert a['valid'],a.get('errors',[])[:3]
        cost=a['cost']
        r.update(cost=cost,cost_components=cost['components'],economic_profile_hash=p.cost_profile.hash,
               total_distance=sum(a['distances'].values()),container_pool_size=a['minimum_pool_for_schedule'])
        r['info']['objective']=cost['total']
        verify(p,6,r)
        return r
    def to6(self,r,source):
        m=r['model']
        assert m in (3,5)
        assert r.get('time_tick_subdivision',1)==1
        p=self.ps[m]
        assignment=r.get('order_batch_assignment',{o.id:o.batch for o in p.orders})
        waiting=defaultdict(list); vans=[];trucks=[]
        for tr in r['e2_trips']:
            t=copy.deepcopy(tr)
            t.pop('trip_index',None)
            t['loading_start']=t['departure']-(self.day.e2_dispatch_prep_time if any(e['kind']=='d' for e in tr['events']) else 0)
            for e in t['events']:
                if e['kind']=='p':waiting[tr['satellite_id']].append((t['return_complete'],e['order_id']))
            vans.append(t)
        for s in waiting:waiting[s].sort()
        for tr in r['e1_trips']:
            t=copy.deepcopy(tr)
            bid=t.pop('batch_id')
            t['loading_start']=t['departure']-(self.day.e1_load_time if any(e['kind']=='d' for e in tr['events']) else 0)
            for e in t['events']:
                if e['kind']=='d':
                    e['order_ids']=[o.id for o in self.local[e['site_id']] if assignment[o.id]==bid]
            trucks.append(t)
        pickups=[e for tr in trucks for e in tr['events'] if e['kind']=='p']
        for e in sorted(pickups,key=lambda x:x['start']):
            q=waiting[e['site_id']]
            e['order_ids']=[q.pop(0)[1] for j in range(e['quantity'])]
        return self.six(trucks,vans,source)

def build_refs(k):
    x=Case(k)
    for m in (1,3):
        r,lb=x.base(m)
        val=r['cost']['total']
        dump(here/'reference'/k/f'M{m}.json',dict(stamped(k,m,r),lower=lb))
        print(k,m,round(val,5),round(val-lb,6),flush=True)
    ts=copy.deepcopy(r['e1_trips'])
    for t in ts:t['batch_id']='b1'
    cutoff=max(t['return_complete'] for t in r['e2_trips'])
    m5=x.make5({o.id:'b1' for o in x.p.orders},[x.day.cycle_start,x.day.cycle_end],[cutoff],x.n,ts,r['e2_trips'])
    m6=x.to6(r,'M3_feasible_transfer')
    for m,sol in [(5,m5),(6,m6)]:
        assert abs(sol['cost']['total']-val)<1e-6
        dump(here/'reference'/k/f'M{m}.json',stamped(k,m,sol))
if __name__=='__main__':
    import traceback,gc
    for k in keys:
        try: build_refs(k)
        except Exception:traceback.print_exc()
        gc.collect()
