"""V7 trial: independent dispatch cuts for two trucks and van-level custody.

All candidate schedules are scored by the existing M6 decoder. The search sees
only the problem and the incumbent obtained on its own clock.
"""
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations, permutations, product
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.construction import _paired_trip_end
from models.routing.model_6.alns.release import _jobs
from models.routing.model_6.alns.state import Route, State, route_distance
from models.routing.model_6.alns.warm_start import from_result
from . import acceptance_search, dispatch_v2, full_load, gap_search, phase5
from .common import BOX, EPS, WASH
from .gap_search import Planner, exchanges
from .stable_seed import identity
from .strict_experiment import SECONDS, require
from .wash_schedule import retime

MAPS = 9
KEEP = 3
MARGIN = .14


def splits(planner,sites):
    """One truck across all sites, or two independently timed branches."""
    if not sites:
        return []
    def cost(parts):
        return sum(planner.tour(g)[0] for g in parts)
    parts = [(sites,)]
    for n in range(len(sites)-1):
        for tail in combinations(sites[1:],n):
            first = (sites[0],)+tail
            parts.append((first,tuple(s for s in sites if s not in first)))
    return sorted(parts,key=cost)


def alternatives(planner,stop):
    p = planner.p
    choices = []
    for size in (2,3,4):
        for sites in combinations(planner.sites,size):
            if perf_counter()>=stop:
                return
            groups = defaultdict(list)
            for o in p.orders:
                groups[min(sites,key=lambda s:planner.d(s,o.customer))].append(o)
            if len(groups)!=size:
                continue
            parts = splits(planner,sites)[0]
            trunk = sum(planner.tour(g)[0] for g in parts)
            van = sum(planner.legs(s,t[0],t[-1]) for s,orders in groups.items() for t in _jobs(p,s,orders))
            price = trunk*p.distance_cost['e1']+van*p.distance_cost['e2']
            choices.append((price,sites,{o.customer:s for s,orders in groups.items() for o in orders}))
    for _,_,mapping in sorted(choices)[:MAPS]:
        yield p.assigned(mapping)


def make_vans(planner,q,menu,within,fast,stop,order=0):
    """Build an E2 template only. The truck clock and wash waits are set later."""
    day = planner.day
    blocks = defaultdict(list)
    for o in q.orders:
        blocks[o.satellite,o.delivery_window[0] if within else 0].append(o.id)
    jobs = defaultdict(list)
    for (site,_),ids in sorted(blocks.items()):
        if perf_counter()>=stop:
            return None
        jobs[site].extend(menu(site,tuple(ids))[1])
    vans = []
    for s,loads in jobs.items():
        fleet = [(day.cycle_start,0)]*q.fleet.e2_per_sat_count
        def priority(pair):
            return (min(q.order_map[i].delivery_window[1] for i in pair),
                    max(q.order_map[i].delivery_window[0] for i in pair),
                    order*planner.legs(s,pair[0],pair[-1]) if order else 0,pair)
        for pair in sorted(loads,key=priority):
            v = min((i for i,(_,n) in enumerate(fleet) if n<day.e2_max_trips_per_vehicle),
                    key=fleet.__getitem__,default=None)
            if v is None:
                return None
            ready,n = fleet[v]
            choices = []
            for km,actions in planner.options(s,pair):
                trip = Route('e2',s,v,list(actions))
                end = _paired_trip_end(q,trip,ready)
                if end is not None:
                    choices.append((km,end,trip))
            if not choices:
                return None
            _,end,trip = min(choices,key=lambda v:(v[1],v[0]) if fast else v[:2])
            fleet[v] = end+day.e2_turnaround_time,n+1
            vans.append(trip)
    return vans


def bands(q,vans):
    """A paired van needs both orders together, and may return them much later."""
    # Nested or shortened windows stay in an overlapping dispatch group.
    # Individual delivery and pickup bounds are always retained by M6.
    when,close,group = {},None,-1
    for o in sorted(q.orders,key=lambda x:x.delivery_window):
        lo,hi = o.delivery_window
        if close is None or lo>=close:
            group += 1
            close = hi
        else:
            close = min(close,hi)
        when[o.id] = group
    visits = defaultdict(lambda:defaultdict(list))
    for r in vans:
        first = min(when[i] for i,k in r.actions)
        last = max(when[i] for i,k in r.actions)
        for i,k in r.actions:
            visits[r.base][k,first if k=='d' else last].append(i)
    return visits


def patterns(planner,q,vans,stop):
    """Enumerate different replenishment boundaries on each branch.

    Also try moving a site's entire middle load earlier, or collecting the
    middle empties later. A branch may finish cleaning while the other is out.
    """
    visits = bands(q,vans)
    sites = tuple(sorted(visits))
    if len(sites)>5:
        return
    ids = tuple(sorted({t for g in visits.values() for _,t in g}))
    if ids!=(0,1,2):
        return
    plans = {}
    rate = q.distance_cost['e1']
    stock = q.cost_profile.rates['container_pool_cost_per_period']
    @lru_cache(None)
    def tour(out,back):
        # Outbound and inbound need not have the same stops.
        if out==back:
            length,path = planner.tour(out)
            return length,path,path[::-1]
        def price(a,b):
            route = (q.depot,)+a+b+(q.depot,)
            return sum(planner.d(i,j) for i,j in zip(route,route[1:]))
        return min((price(a,b),a,b) for a in permutations(out) for b in permutations(back))

    def trips(sites,cuts):
        loads = defaultdict(lambda:defaultdict(list))
        for site,(deliver,collect) in zip(sites,cuts):
            for (k,t),orders in visits[site].items():
                bucket = (deliver if k=='d' else collect)[t]
                loads[bucket][site,k].extend(orders)
        path = []
        for t,g in sorted(loads.items()):
            out,back = (tuple(sorted(s for s,kind in g if k==kind)) for k in ('d','p'))
            count = sum(q.boxes(g[s,'d']) for s in out)
            if count>q.pool_max:
                return None
            km,a,b = tour(out,back)
            events = tuple((i,k) for k,stops in [('d',a),('p',b)] for s in stops for i in g[s,k])
            path.append((km,count,events))
        return path

    def offer(paths):
        if not all(paths):
            return
        minimum = max(n for path in paths for _,n,_ in path)
        # Both early loads must leave before any morning van can return
        # in the usual case. Use this as a ranking estimate only.
        likely = max(minimum,sum(path[0][1] for path in paths))
        score = rate*sum(km for path in paths for km,_,_ in path)+stock*likely
        plan = tuple(tuple(events for _,_,events in path) for path in paths)
        plans[plan] = (score,rate*sum(km for path in paths for km,_,_ in path)+stock*minimum)

    whole,early,late,three = (0,0,0),(0,0,1),(0,1,1),(0,1,2)
    for parts in splits(planner,sites)[:3]:
        if perf_counter()>=stop:
            return
        paths = []
        for branch in parts:
            choices = [trips(branch,[(cut,cut)]*len(branch)) for cut in (whole,early,late,three)]
            paths.append([t for t in choices if t])
        for pair in product(*paths):
            offer(pair)
        if len(parts)==2 and q.pool_max<q.total:
            for i,branch in enumerate(parts):
                if len(branch)<2:
                    continue
                for s in branch:
                    for deliver,collect in ((late,(0,2,2)),(early,(1,1,2)),(three,(0,2,2))):
                        cuts = [(deliver,collect) if site==s else (three,three) for site in branch]
                        path = trips(branch,cuts)
                        if path:
                            for other in paths[1-i]:
                                offer([path,other])
    if q.pool_max<q.total and len(sites)<=4:
        # Supply some sites for the whole day on the first departure. Keep
        # their late empties for the return leg of a subsequent trip.
        for normal in (early,late,three):
            for n in (1,2):
                for move in combinations(sites,n):
                    if perf_counter()>=stop:
                        return
                    delayed = (1,1,1) if normal!=three else (1,1,2)
                    advance = whole if normal!=three else (0,0,2)
                    for option in ((advance,normal),(normal,delayed),(advance,delayed)):
                        cuts = [option if s in move else (normal,normal) for s in sites]
                        offer([trips(sites,cuts)])
    for plan,(score,lower) in sorted(plans.items(),key=lambda v:v[1][0]):
        if perf_counter()>=stop:
            return
        fleet = [Route('e1',q.depot,v,list(events)) for v,path in enumerate(plan) for events in path]
        yield lower,State(dict(e1=fleet,e2=vans))


def van_changes(planner,p,state,stop):
    """Repartition up to four orders, allowing two singles to share one van."""
    work = []
    for i,r in enumerate(state.routes['e2']):
        ids = tuple(o for o,k in r.actions if k=='d')
        if 1<=len(ids)<=2 and sorted(ids)==sorted(o for o,k in r.actions if k=='p'):
            work.append((i,r,ids,route_distance(p,r)))
    changes = []
    for (i,a,u,x),(j,b,v,y) in combinations(work,2):
        if a.base!=b.base:
            continue
        if perf_counter()>=stop:
            return
        ids = u+v
        for size in (1,2):
            for left in combinations(ids,size):
                right = tuple(t for t in ids if t not in left)
                if len(right)>2 or p.boxes(left)>2 or p.boxes(right)>2 or (left,right)==(u,v):
                    continue
                for da,la in planner.options(a.base,left)[:2]:
                    for db,lb in (planner.options(a.base,right)[:2] if right else [(0,())]):
                        if da+db<x+y-EPS:
                            changes.append((da+db-x-y,i,j,la,lb))
    for _,i,j,la,lb in sorted(changes)[:32]:
        if perf_counter()>=stop:
            return
        trial = state.copy()
        vans = trial.routes['e2']
        vans[i].actions = list(la)
        if lb:
            vans[j].actions = list(lb)
        else:
            vans.pop(j)
        yield trial


def improve(p,base,start,stop):
    planner = Planner(p)
    limit = phase5.ITERATIONS-base['info']['iterations']
    menu = acceptance_search.bounded_menu(p)
    counts = Counter()
    history,stages = [],[]
    fixed = p.assigned(base['assignment'])
    best,current,cost = base,fixed,base['info']['objective']
    pool = {}
    seen = set()
    short = {}
    begin = perf_counter()
    def available(until):
        return perf_counter()<until and counts['evaluated']<limit

    def offer(q,value,kind):
        nonlocal current,best,cost
        if not value:
            return False
        r = value['result']
        obj = r['audit']['objective']
        key = tuple(o.satellite for o in q.orders)
        if key not in pool or obj<pool[key][0]-EPS:
            pool[key] = obj,q,r
        if obj>=cost-EPS:
            return False
        current,best,cost = q,r,obj
        history.append(dict(stage=kind,objective=obj,pool=r['container_pool_size'],
                            transport_cost=r['audit']['transport_cost'],seconds=perf_counter()-start))
        return True

    def record(name,until):
        previous = stages[-1]['objective'] if stages else base['info']['objective']
        # Keep every improved intermediate physical schedule for independent replay.
        snapshot = ({k:v for k,v in best.items() if k!='audit'}
                    if cost<previous-EPS and name!='polish' else None)
        stages.append(dict(stage=name,snapshot=snapshot,elapsed=perf_counter()-start,cutoff=not available(until),
                           objective=cost,pool=best['container_pool_size'],evaluated=counts['evaluated'],
                           assignment=input_assignment(current),trucks=len(best['e1_trips']),
                           vans=len(best['e2_trips']),transport=cost-best['container_pool_size']*BOX-p.total*WASH))

    def scan(q,vans,kind,until,n):
        if not vans or not available(until):
            return
        token = tuple((r.base,r.vehicle,tuple(r.actions)) for r in vans)
        if token in seen:
            return
        seen.add(token)
        mileage = sum(route_distance(q,r) for r in vans)
        van_cost = mileage*q.distance_cost['e2']+WASH*p.total
        potential = van_cost
        for r in vans:
            ids = tuple(i for i,k in r.actions if k=='d')
            if 1<=len(ids)<=2 and set(ids)=={i for i,k in r.actions if k=='p'}:
                options = planner.options(r.base,ids)
                if options:
                    potential -= (route_distance(q,r)-options[0][0])*q.distance_cost['e2']
        count = 0
        for lower,state in patterns(planner,q,vans,until):
            if not available(until) or count>=n:
                break
            if lower+potential>cost+3. and count>=2:
                continue
            value = retime(q,state,limit,until,counts)
            offer(q,value,kind)
            if value:
                score = value['objective']-van_cost+potential
                key = tuple(o.satellite for o in q.orders)
                if key not in short or score<short[key][0]-EPS:
                    short[key] = score,q,value['result']
            counts[kind+'_attempts'] += 1
            counts[kind+'_feasible'] += int(bool(value))
            count += 1

    def local(q,result,until,kind,swaps):
        if not available(until):
            return
        for _ in range(swaps):
            state = from_result(q,result)
            for trial in van_changes(planner,q,state,until):
                if not available(until):
                    return
                if offer(q,retime(q,trial,limit,until,counts),kind):
                    result = best
                    break
            else:
                break

    # First retain the exact vans, then allow only the timetable and pairs to change.
    until = begin+.35*max(0.,stop-begin)
    if available(until):
        scan(fixed,from_result(fixed,base).routes['e2'],'truck',until,42)
    record('truck',until)
    for within,fast in [(True,False),(False,False),(True,True)]:
        if available(until):
            scan(fixed,make_vans(planner,fixed,menu,within,fast,until),'fixed',until,20)
    if short and available(until):
        _,_,r = min(short.values(),key=lambda item:item[0])
        offer(fixed,acceptance_search.van_search(fixed,r,until,counts,limit),'fixed')
    # Different van queues can have the same mileage before retiming, but
    # differ in how long a truck must wait for its last collection.
    if available(until):
        short.clear()
        vans = make_vans(planner,fixed,menu,True,True,until,order=-1)
        scan(fixed,vans,'fixed',until,18)
        if short and available(until):
            _,_,r = min(short.values(),key=lambda item:item[0])
            offer(fixed,acceptance_search.van_search(fixed,r,until,counts,limit),'fixed')
    local(fixed,best,until,'fixed',4)
    record('fixed',until)

    short.clear()
    tick = perf_counter()
    until = tick+.68*max(0.,stop-tick)
    maps = list(alternatives(planner,until))
    for within,fast in [(True,False),(False,False),(True,True)]:
        for q in maps:
            if not available(until):
                break
            scan(q,make_vans(planner,q,menu,within,fast,until),'remap',until,14)
    record('remap',until)

    ranked = sorted(short.values(),key=lambda item:item[0])[:KEEP]
    ranked += sorted(pool.values(),key=lambda item:item[0])[:KEEP]
    for _,q,r in ranked:
        if not available(stop):
            break
        value = acceptance_search.van_search(q,r,stop,counts,limit)
        offer(q,value,'polish')
    local(current,best,stop,'polish',4)
    for _ in range(5):
        if not available(stop):
            break
        for q,state,cross in exchanges(planner,current,best,stop):
            if not available(stop):
                break
            if offer(q,retime(q,state,limit,stop,counts),'cross' if cross else 'pair'):
                break
        else:
            break
    record('polish',stop)
    return current,best,history,stages,counts


def schedule(p):
    start = perf_counter()
    prefix = full_load.schedule(p) if p.pool_max==p.total else gap_search.schedule(p)
    base = prefix['result']
    require(base['feasible'] and p.fleet.e1_count==2 and p.partial_collection,'Expected feasible V6 prefix')
    q,winner,changes,stages,counts = improve(p,base,start,start+SECONDS-MARGIN)
    info = dict(base['info'],incumbent_history=[*base['info']['incumbent_history'],*changes])
    result = dict(base,info=info)
    if changes:
        result = dispatch_v2._finalize(p,result,winner,input_assignment(q),counts,start)
        info['incumbent_history'].pop()
        result.pop('audit',None)
    else:
        info.update(iterations=info['iterations']+counts['evaluated'],dispatch=dict(counts),
                    evaluations=info['evaluations']+counts['evaluated'],runtime=perf_counter()-start)
    result['solver_module'] = __name__
    wall = perf_counter()-start
    require(info['iterations']<=phase5.ITERATIONS and info['objective']<=base['info']['objective']+EPS,'V7 budget')
    phase5.check(p,result)
    return dict(prefix=prefix,result=result,wall=wall,history=changes,stages=stages,
                counts=dict(counts),final_id=identity(result,p))
