"""Extra joint neighbourhoods for 50-order M6, within the original V5 budget.

No precomputed assignments, routes, or objective values are inputs. Retain the
V5 incumbent. Test time-window groupings with complete outbound/return mileage
and the cost of the actual van loads, including indivisible multi-box orders.
"""
from collections import Counter, defaultdict
from functools import lru_cache
from heapq import nsmallest
from itertools import combinations, permutations, product
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns.construction import _paired_trip_end
from models.routing.model_6.alns.release import _build, _jobs
from models.routing.model_6.alns.state import Route, State, capacity_ok, route_distance
from models.routing.model_6.alns.supply import _supply_seed
from models.routing.model_6.alns.warm_start import from_result
from . import acceptance_search, dispatch_v2, phase5
from .common import EPS
from .return_waves import build, coordinate
from .stable_seed import identity
from .strict_experiment import SECONDS, require
from .wash_schedule import retime

SITES = 3
LAYOUTS = 8
COMBINATIONS = 12
POLISH = 3
DAILY_MAPS = 6
MARGIN = .15


def partitions(p):
    """One to three successive loads, with capacity measured in boxes."""
    bands = defaultdict(list)
    for o in p.orders:
        bands[o.release_time,o.delivery_window[0]].append(o.id)
    bands = [tuple(sorted(bands[t])) for t in sorted(bands)]
    for n in range(1, min(3,len(bands))+1):
        for ends in combinations(range(1,len(bands)),n-1):
            groups = tuple(sum(bands[i:j],()) for i,j in zip((0,)+ends,ends+(len(bands),)))
            if all(p.boxes(g)<=p.pool_max for g in groups):
                yield groups


class Planner:
    def __init__(self,p):
        self.p = p
        self.customers = {o.id:o.customer for o in p.orders}
        self.day = p.operating_policy
        self.sites = sorted(p.satellites)
        self.d = p.distance
        # Keep caches local to one run. Vehicle clocks and site assignments
        # are checked independently by the ordinary M6 decoder.
        self.legs = lru_cache(None)(self._legs)
        self.tour = lru_cache(None)(self._tour)
        self.options = lru_cache(None)(self._options)

    def _legs(self,s,a,b):
        i,j = self.customers[a],self.customers[b]
        return min(self.d(s,i)+self.d(i,j)+self.d(j,s),
                   self.d(s,j)+self.d(j,i)+self.d(i,s))

    def _tour(self,sites):
        def length(stops):
            return sum(self.d(i,j)+self.d(j,i) for i,j in zip((self.p.depot,)+stops,stops))
        return min((length(stops),stops) for stops in permutations(sites))

    def _options(self,site,ids):
        result = []
        for pair in permutations(ids):
            actions = [tuple((i,k) for i in pair for k in ('d','p'))]
            if len(pair)==2:
                for back in (pair,pair[::-1]):
                    actions.append(tuple((i,'d') for i in pair)+tuple((i,'p') for i in back))
            for seq in actions:
                route = Route('e2',site,0,list(seq))
                if capacity_ok(self.p,route):
                    result.append((route_distance(self.p,route),seq))
        return sorted(result)

    def menu(self,ids,stop):
        """A pair may travel from a common site even across a nearest-site boundary."""
        p,f = self.p,self.p.fleet
        singles = tuple(i for i in ids if p.order_map[i].count==1)
        edges = [(a,b) for a,b in combinations(singles,2)
                 if p.task(a,'d')[1]+p.task(b,'d')[1] <= f.e2_weight_cap+EPS
                 and 2*f.container_volume <= f.e2_volume_cap+EPS]
        plans = {}
        for size in range(1,min(SITES,len(self.sites))+1):
            for sites in combinations(self.sites,size):
                if perf_counter()>=stop:
                    return []
                solo = {a:min((self.legs(s,a,a),s) for s in sites) for a in ids}
                prices = []
                for a,b in edges:
                    km,s = min((self.legs(site,a,b),site) for site in sites)
                    saving = solo[a][0]+solo[b][0]-km
                    if saving>EPS:
                        prices.append((-saving,a,b,s,km))
                prices.sort()
                for flex in (False,True):
                    unused = set(ids)
                    loads = defaultdict(list)
                    km = 0.
                    for _,a,b,s,cost in prices:
                        if a not in unused or b not in unused:
                            continue
                        if not flex and (solo[a][1]!=s or solo[b][1]!=s):
                            continue
                        unused.difference_update((a,b))
                        loads[s].append((a,b))
                        km += cost
                    for a in sorted(unused):
                        length,s = solo[a]
                        loads[s].append((a,))
                        km += length
                    truck,path = self.tour(tuple(sorted(loads)))
                    stops = tuple((s,tuple(loads[s])) for s in path)
                    plans[stops] = p.distance_cost['e1']*truck+p.distance_cost['e2']*km
        return sorted((km,stops) for stops,km in plans.items())[:LAYOUTS]

    def build(self,plan,mode):
        p,f,day = self.p,self.p.fleet,self.day
        st = State()
        fleet = defaultdict(lambda:[(day.cycle_start,0)]*f.e2_per_sat_count)
        free = [day.cycle_start]*f.e1_count
        mapping = {}
        for k,(_,stops) in enumerate(plan):
            vehicle = min(range(len(free)),key=free.__getitem__)
            truck = Route('e1',p.depot,vehicle,[])
            st.routes['e1'].append(truck)
            t = max(free[vehicle],max(p.order_map[i].release_time or day.cycle_start
                        for s,jobs in stops for pair in jobs for i in pair))+day.e1_load_time
            prev,unloaded = p.depot,{}
            for s,jobs in stops:
                t += p.travel(prev,s)+p.service(s)
                prev = s
                unloaded[s] = t
                def priority(pair):
                    return (min(p.order_map[i].delivery_window[1] for i in pair),
                            max(p.order_map[i].delivery_window[0] for i in pair),pair)
                for pair in sorted(jobs,key=priority):
                    for i in pair:
                        if mapping.setdefault(self.customers[i],s)!=s:
                            return None
                        truck.actions.append((i,'d'))
                    v = min((i for i,(_,used) in enumerate(fleet[s]) if used<day.e2_max_trips_per_vehicle),
                            key=fleet[s].__getitem__,default=None)
                    if v is None:
                        return None
                    avail,used = fleet[s][v]
                    choices = []
                    for km,seq in self.options(s,pair):
                        r = Route('e2',s,v,list(seq))
                        end = _paired_trip_end(p,r,max(avail,t))
                        if end is not None:
                            choices.append((km,end,seq))
                    if not choices:
                        return None
                    fast = mode=='fast' or mode=='early' and k<len(plan)-1
                    _,end,actions = min(choices,key=lambda x:(x[1],x[0]) if fast else x[:2])
                    st.routes['e2'].append(Route('e2',s,v,list(actions)))
                    fleet[s][v] = end+day.e2_turnaround_time,used+1
                    unloaded[s] = max(unloaded[s],end)
            for s,jobs in reversed(stops):
                t = max(t+p.travel(prev,s),unloaded[s])+p.service(s)
                prev = s
                truck.actions.extend((i,'p') for pair in jobs for i in pair)
            free[vehicle] = t+p.travel(prev,p.depot)+day.depot_return_unload_time+day.e1_turnaround_time
        return p.assigned(mapping),st

    def candidates(self, stop):
        cache = {}
        for groups in partitions(self.p):
            for ids in groups:
                if ids not in cache:
                    cache[ids] = self.menu(ids,stop)
                if perf_counter()>=stop:
                    return
            plans = nsmallest(COMBINATIONS,product(*(cache[ids] for ids in groups)),
                              key=lambda plan:sum(cost for cost,_ in plan))
            for plan in plans:
                for mode in (('short','fast') if len(groups)==1 else ('short','early','fast')):
                    if perf_counter()>=stop:
                        return
                    candidate = self.build(plan,mode)
                    if candidate:
                        yield candidate

    def day_maps(self,stop):
        """Keep daily geographical coverage even if a site ranks poorly in one window."""
        p = self.p
        customers = tuple(self.customers.values())
        choices = {}
        for size in range(2,min(4,len(self.sites))+1):
            for sites in combinations(self.sites,size):
                if perf_counter()>=stop:
                    return
                key = tuple(min(sites,key=lambda s:self.d(s,c)) for c in customers)
                if key in choices:
                    continue
                km,_ = self.tour(tuple(sorted(set(key))))
                local = sum(self.d(s,c)+self.d(c,s) for s,c in zip(key,customers))
                choices[key] = p.distance_cost['e1']*km+.65*p.distance_cost['e2']*local
        ranked = []
        # Preserve alternatives with different numbers of active sites.
        ordered = sorted(choices,key=choices.get)
        screened = [k for size in (2,3,4) for k in [v for v in ordered if len(set(v))==size][:10]]
        for key in screened:
            if perf_counter()>=stop:
                return
            groups = defaultdict(list)
            for site,o in zip(key,p.orders):
                groups[site].append(o)
            km,_ = self.tour(tuple(sorted(groups)))
            local = sum(self.legs(s,t[0],t[-1]) for s,orders in groups.items() for t in _jobs(p,s,orders))
            ranked.append((p.distance_cost['e1']*km+p.distance_cost['e2']*local,key))
        ranked.sort()
        first = [next((k for _,k in ranked if len(set(k))==size),None) for size in (3,2,4)]
        daily = dict.fromkeys([k for k in first if k]+[k for _,k in ranked])
        for key in list(daily)[:DAILY_MAPS]:
            yield p.assigned(dict(zip(customers,key)))

    def day_layouts(self,maps,stop):
        for q in maps:
            for blocks in partitions(q):
                if perf_counter()>=stop:
                    return
                bands = [[q.order_map[i] for i in g] for g in blocks]
                for mode in ('distance','fast'):
                    st = _build(q,bands,4,mode,'round',stop)
                    if st:
                        yield q,st
                if len(blocks)<2 or q.fleet.e1_count<2:
                    continue
                # A second truck can return a short load for washing while
                # its partner waits at the remaining sites for later vans.
                split = []
                for ids in blocks:
                    buckets = defaultdict(list)
                    for i in ids:
                        buckets[q.order_map[i].satellite].append(i)
                    sites = sorted(buckets)
                    parts = [tuple(sites)]
                    if len(sites)>1:
                        cuts = [(left,tuple(s for s in sites if s not in left))
                                for k in range(1,len(sites)) for left in combinations(sites,k)
                                if sites[0] in left]
                        parts = min(cuts,key=lambda cut:sum(self.tour(g)[0] for g in cut))
                    split.append([[(s,buckets[s]) for s in self.tour(g)[1]] for g in parts])
                for mode in ('distance','fast'):
                    if perf_counter()>=stop:
                        return
                    st = build(q,split,mode,False)
                    if st:
                        yield q,st


def exchanges(planner, fixed, result, stop):
    """Exchange whole orders between two van trips, even at different sites.

    Truck events retain the same slots. Replace both outbound and inbound
    custody tokens, then re-evaluate the new mapping, loads and all times.
    """
    p = planner.p
    st = from_result(fixed,result)
    vans = st.routes['e2']
    work = []
    for i,r in enumerate(vans):
        ids = tuple(o for o,k in r.actions if k=='d')
        if 1<=len(ids)<=2 and sorted(ids)==sorted(o for o,k in r.actions if k=='p'):
            work.append((i,r.base,ids,route_distance(p,r)))
    proposals = []
    for (i,s,a,da),(j,t,b,db) in combinations(work,2):
        if perf_counter()>=stop:
            return
        for x,y in product(a,b):
            u = tuple(y if z==x else z for z in a)
            v = tuple(x if z==y else z for z in b)
            if p.boxes(u)>2 or p.boxes(v)>2:
                continue
            estimate = planner.legs(s,u[0],u[-1])+planner.legs(t,v[0],v[-1])-da-db
            if estimate < -EPS:
                proposals.append((estimate,i,j,x,y,u,v))
    home = input_assignment(fixed)
    for _,i,j,x,y,u,v in sorted(proposals)[:32]:
        if perf_counter()>=stop:
            return
        s,t = vans[i].base,vans[j].base
        mapping = dict(home)
        mapping[p.order_map[x].customer] = t
        mapping[p.order_map[y].customer] = s
        old = route_distance(p,vans[i])+route_distance(p,vans[j])
        choices = sorted((du+dv,au,av) for du,au in planner.options(s,u) for dv,av in planner.options(t,v)
                         if du+dv < old-EPS)
        if not choices:
            continue
        q = p.assigned(mapping)
        swap = {x:y,y:x}
        for _,au,av in choices[:2]:
            trial = st.copy()
            for r in trial.routes['e1']:
                r.actions = [(swap.get(z,z),k) for z,k in r.actions]
            trial.routes['e2'][i].actions = list(au)
            trial.routes['e2'][j].actions = list(av)
            yield q,trial,s!=t


def improve(p, base, start, stop):
    """Run all refinements on a single clock, retaining every earlier incumbent."""
    counts = Counter()
    limit = phase5.ITERATIONS-base['info']['iterations']
    planner = Planner(p)
    best = problem = None
    history, stages = [], []
    cost = float('inf')
    candidates = {}

    def offer(q,r,stage):
        nonlocal cost,best,problem
        key = tuple(o.satellite for o in q.orders)
        objective = r['audit']['objective']
        if key not in candidates or objective < candidates[key][1]['audit']['objective']-EPS:
            candidates[key] = q,r
        if objective < cost-EPS:
            cost,best,problem = objective,r,q
            history.append(dict(stage=stage,objective=cost,pool=r['container_pool_size'],
                                transport_cost=r['audit']['transport_cost'],seconds=perf_counter()-start))
            return True
        return False

    def record(stage,until):
        stages.append(dict(stage=stage,elapsed=perf_counter()-start,evaluated=counts['evaluated'],
                           cutoff=perf_counter()>=until,objective=cost if best else None,
                           assignment=input_assignment(problem) if problem else None))

    if base['feasible']:
        q = p.assigned(base['assignment'])
        a = audit_solution(q,base)
        require(a['valid'],a['errors'])
        offer(q,dict(base,audit=a),'v5')
    record('v5',stop)
    tick = perf_counter()
    until = tick+.53*max(0.,stop-tick)
    seen = set()
    maps = list(planner.day_maps(until))
    # On limited pools also test the native wash-and-replenish constructor.
    # It receives only mappings built inside this run and no warm solution.
    if p.pool_max<p.total:
        for q in maps:
            if perf_counter()>=until or limit-counts['evaluated']<1000:
                break
            proposal,n = _supply_seed(q,until)
            counts['supply_checks'] += n
            counts['evaluated'] += n
            if proposal:
                mapping,r = proposal
                require(mapping==input_assignment(q),'Changed layout')
                offer(q,r,'daily')
    for phase,stream in [('daily',planner.day_layouts(maps,until)),('layout',planner.candidates(until))]:
        for fixed,state in stream:
            if perf_counter()>=until or counts['evaluated']>=limit:
                break
            token = tuple((r.base,r.vehicle,tuple(r.actions)) for routes in state.routes.values() for r in routes)
            if token in seen:
                continue
            seen.add(token)
            counts['layouts'] += 1
            value = retime(fixed,state,limit,until,counts)
            if value:
                counts['feasible_layouts'] += 1
                offer(fixed,value['result'],phase)
        record(phase,until)
    counts['maps'] = len(candidates)

    tick = perf_counter()
    until = tick+.57*max(0.,stop-tick)
    for q,r in sorted(candidates.values(),key=lambda item:item[1]['audit']['objective'])[:POLISH]:
        if perf_counter()>=until or counts['evaluated']>=limit:
            break
        if r is best and history[-1]['stage']=='v5':
            continue
        value = acceptance_search.van_search(q,r,until,counts,limit)
        if value:
            r = value['result']
            offer(q,r,'polish')
        if perf_counter()<until:
            trial = coordinate(q,dict(r,info=dict(objective=r['audit']['objective'])),until,counts,limit,True)
            if trial:
                offer(q,trial,'polish')
    record('polish',until)

    for _ in range(8):
        if not best or perf_counter()>=stop or counts['evaluated']>=limit:
            break
        for fixed,trial,cross in exchanges(planner,problem,best,stop):
            if perf_counter()>=stop or counts['evaluated']>=limit:
                break
            counts['swap_tried'] += 1
            value = retime(fixed,trial,limit,stop,counts)
            if value and offer(fixed,value['result'],'cross_site' if cross else 'same_site'):
                counts['swap_accepted'] += 1
                counts['cross_site_accepted'] += int(cross)
                break
        else:
            break
    record('exchange',stop)
    return best,problem,history,stages,counts


def schedule(p):
    require(p.partial_collection and p.objective_mode=='total_cost' and p.free_assignment
            and p.order_count==50 and len({o.customer for o in p.orders})==p.order_count
            and p.fleet.e1_volume_cap>=p.total*p.fleet.container_volume-EPS, '50-order wide fleet only')
    start,cpu = perf_counter(),process_time()
    baseline = acceptance_search.schedule(p,'joint',None)
    base = baseline['result']
    base['info']['partial_collection'] = True
    best,fixed,history,stages,counts = improve(p,base,start,start+SECONDS-MARGIN)
    info = {k:base['info'][k] for k in ('method','seed','free_assignment','objective_mode','pool_max',
                                        'proven_optimal','proven_infeasible','partial_collection')}
    info.update(iterations=base['info']['iterations']+counts['evaluated'],
                evaluations=base['info']['evaluations']+counts['evaluated'],
                status='NO_SOLUTION_FOUND',incumbent_history=history)
    result = dict(base,info=info)
    if best:
        result = dispatch_v2._finalize(p,result,best,input_assignment(fixed),Counter(),start)
        history.pop()
        result['solver_module'] = __name__
        result.pop('audit',None)
    wall,work = perf_counter()-start,process_time()-cpu
    require(info['iterations']<=phase5.ITERATIONS,'Iteration budget')
    phase5.check(p,result)
    return dict(result=result,wall=wall,cpu=work,baseline=baseline,stages=stages,
                counts=dict(counts),final_id=identity(result,p) if best else None)
