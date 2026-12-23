"""V8 experiment. Deterministic work lists for the V7 two-truck neighbourhood."""
from collections import Counter, defaultdict
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.state import route_distance
from models.routing.model_6.alns.supply import _supply_seed
from models.routing.model_6.alns.warm_start import from_result
from . import acceptance_search, dispatch_v2, phase5, route_search
from .common import EPS, WASH
from .gap_search import Planner, exchanges
from .stable_seed import identity
from .strict_experiment import SECONDS, SEED, require
from .van_queue import repack
from .van_screen import collect, relevant, screened, shorten
from .wash_schedule import retime

MARGIN = .6
KEEP = 5
PATTERNS = 16
SUPPLY_KEEP = 4
PAIR_KEEP = 2


def pairing_menu(p,menu,mode):
    """Allow pairs across either adjacent window boundary, or both."""
    windows = sorted({o.delivery_window[0] for o in p.orders})
    def split(site,ids):
        blocks = defaultdict(list)
        for oid in ids:
            t = p.order_map[oid].delivery_window[0]
            if mode=='early':
                t = t==windows[-1]
            elif mode=='late':
                t = t==windows[0]
            elif mode=='daily':
                t = 0
            blocks[t].append(oid)
        return None,tuple(job for block in blocks.values() for job in menu(site,tuple(block))[1])
    return split


def entry(r):
    return dict(result=r,pool=r['container_pool_size'],objective=r['audit']['objective'])


def search(p,first,start):
    prior = first['result']['info']['iterations'] if first else 0
    limit = phase5.ITERATIONS-prior
    stop = start+SECONDS-MARGIN
    locked = p.assigned(first['result']['assignment']) if first else None
    planner = Planner(p)
    menu = acceptance_search.bounded_menu(p)
    counts = Counter(evaluated=0)
    history,stages = [],[]
    best = fixed = None

    def active():
        return counts['evaluated']<limit and perf_counter()<stop

    def offer(q,value,stage):
        nonlocal best,fixed
        if not value or (best and value['objective']>=best['objective']-EPS):
            return False
        fixed,best = q,value
        history.append(dict(stage=stage,objective=value['objective'],pool=value['pool'],
                            transport_cost=value['result']['audit']['transport_cost'],
                            seconds=perf_counter()-start))
        return True

    def record(stage):
        if best:
            stages.append(dict(stage=stage,objective=best['objective'],elapsed=perf_counter()-start,
                               evaluated=counts['evaluated'],changes=len(history),
                               snapshot=dict({k:v for k,v in best['result'].items() if k!='audit'},
                                             assignment=input_assignment(fixed))))

    def scan(q):
        cache,seen = {},set()
        found = []
        for mode in ('within','daily','early','late'):
            pick = pairing_menu(q,menu,mode)
            for fast,order in ((False,0),(True,-1),(True,0)):
                if not active():
                    return found
                vans = route_search.make_vans(planner,q,pick,False,fast,stop,order)
                if not vans:
                    continue
                token = tuple((r.vehicle,tuple(r.actions)) for r in vans)
                if token in seen:
                    continue
                seen.add(token)
                counts['templates'] += 1
                candidate = None
                actual = sum(route_distance(q,r) for r in vans)
                low = sum(planner.options(r.base,tuple(o for o,k in r.actions if k=='d'))[0][0]
                          for r in vans)
                van_cost = actual*q.distance_cost['e2']+WASH*p.total
                for lower,state in screened(planner,q,vans,cache,stop,PATTERNS,counts,limit):
                    if not active():
                        return found
                    if candidate and lower+van_cost>=candidate['objective']-EPS:
                        continue
                    trial = retime(q,state,limit,stop,counts)
                    if trial and (not candidate or trial['objective']<candidate['objective']-EPS):
                        candidate = trial
                if not candidate:
                    continue
                offer(q,candidate,'templates')
                projected = candidate['objective']-(actual-low)*q.distance_cost['e2']
                found.append((projected,candidate['objective'],q,candidate,fast))
                # A fast van can catch an earlier truck even when the shorter
                # route was feasible. Preserve both handoff patterns.
                if mode!='within' or p.pool_max==p.total or (fast and order==-1):
                    break
        return found

    maps = [locked] if locked else list(route_search.alternatives(planner,stop))
    daily = [locked] if locked else list(planner.day_maps(stop))
    if not locked and p.pool_max<p.total:
        present = [input_assignment(q) for q in maps]
        for q in daily[:3]:
            if input_assignment(q) not in present:
                maps.append(q)
    shortlist = []
    for q in maps:
        if not active():
            break
        counts['maps'] += 1
        pool = scan(q)
        if pool:
            shortlist.append(sorted(pool,key=lambda x:x[:2]))
    # Retain V6's repeated replenishment and independent per-window layouts.
    # These may use different active sites across the day.
    extra,visits = {},{}
    def retain(q,val):
        if val is None:
            return
        key = tuple(o.satellite for o in q.orders)
        if key not in extra or val['objective']<extra[key][0]-EPS:
            extra[key] = val['objective'],q,val
        offer(q,val,'replenish')

    if locked and first['result']['container_pool_size']<=p.pool_max and active():
        # The locked arm pays for this route. Decode under the total objective.
        state = from_result(locked,first['result'])
        retain(locked,retime(locked,state,limit,stop,counts))
    if p.pool_max<p.total:
        for q in daily:
            if not active():
                break
            supply,n = _supply_seed(q,stop)
            counts['evaluated'] += n
            counts['supply_checks'] += n
            if supply:
                mapping,r = supply
                require(mapping==input_assignment(q),'Changed supply assignment')
                retain(q,entry(r))
        streams = [planner.day_layouts(daily,stop)]
        if not locked:
            streams.append(planner.candidates(stop))
        seen = set()
        for stream in streams:
            for q,state in stream:
                if not active():
                    break
                token = tuple((r.base,r.vehicle,tuple(r.actions)) for rows in state.routes.values() for r in rows)
                if token not in seen:
                    seen.add(token)
                    key = tuple(o.satellite for o in q.orders)
                    # Only four distinct maps can enter the next pass.
                    top = sorted(t[0] for t in extra.values())
                    threshold = top[SUPPLY_KEEP-1] if len(top)>=SUPPLY_KEEP else None
                    if key in extra:
                        threshold = min(extra[key][0],threshold or float('inf'))
                    retain(q,relevant(q,state,threshold,visits,counts,limit,stop))
    record('templates')
    for _,q,val in sorted(extra.values(),key=lambda t:t[0])[:SUPPLY_KEEP]:
        if not active():
            break
        value = shorten(q,val['result'],stop,counts,limit)
        if value:
            val = value
            offer(q,val,'shorten')
        if active():
            val = collect(q,val,stop,counts,limit,visits)
            offer(q,val,'truck')
        if val['objective']<=best['objective']+3. and active():
            offer(q,repack(planner,q,val['result'],stop,counts,limit,relax=True),'queue')

    def polish(item):
        _,_,q,cur,fast = item
        if fast and active():
            value = shorten(q,cur['result'],stop,counts,limit)
            if value:
                cur = value
                offer(q,cur,'shorten')
        for relax in (True,False):
            if not active():
                break
            value = repack(planner,q,cur['result'],stop,counts,limit,rounds=12,relax=relax)
            if value and value['objective']<cur['objective']-EPS:
                offer(q,value,'queue')
                break

    for pool in sorted(shortlist,key=lambda a:a[0][:2])[:KEEP]:
        for item in pool[:PAIR_KEEP]:
            if active():
                polish(item)
    record('queue')
    if not locked and best:
        for _ in range(8):
            if not active():
                break
            for q,trial,cross in exchanges(planner,fixed,best['result'],stop):
                if not active():
                    break
                if offer(q,retime(q,trial,limit,stop,counts),'cross' if cross else 'swap'):
                    break
            else:
                break
    if best and active():
        offer(fixed,repack(planner,fixed,best['result'],stop,counts,limit),'finish')
    record('final')
    require(best is not None,'No feasible V8 construction')
    context = locked or p
    # Keep only distinct intermediate schedules. The last one is the result.
    for current,following in zip(stages,stages[1:]):
        if current['changes']==following['changes']:
            current['snapshot'] = None
    stages[-1]['snapshot'] = None
    info = dict(method='van_dispatch_v8',seed=SEED,free_assignment=context.free_assignment,
                objective_mode=p.objective_mode,pool_max=p.pool_max,proven_optimal=False,
                proven_infeasible=False,partial_collection=True,iterations=prior,
                evaluations=prior,incumbent_history=history)
    cutoff = not active()
    final = dispatch_v2._finalize(context,dict(info=info),best['result'],input_assignment(fixed),counts,start)
    history.pop()  # _finalize also appends its own copy of the last accepted cost.
    final.pop('audit')
    final.update(solver='van_dispatch_v8',solver_module=__name__)
    phase5.check(context,final)
    token = identity(final,context)
    return dict(result=final,final_id=token,counts=dict(counts),stages=stages,cutoff=cutoff,
                first_seconds=first['wall'] if first else 0.,first_iterations=prior,wall=perf_counter()-start)


def schedule(p,first=None):
    require(p.free_assignment and p.partial_collection and p.fleet.e1_count==2 and
            not p.restricted_trip_domain and p.fleet.e2_per_sat_count==4 and
            p.fleet.e1_volume_cap>=p.total*p.fleet.container_volume-EPS and
            p.order_count==50 and p.objective_mode=='total_cost','Expected ordinary M6 development panel')
    if first:
        require(first['result']['feasible'] and first['result']['info']['objective_mode']=='transport'
                and first['result']['info']['partial_collection'] and 0<first['wall']<SECONDS,'Freight input')
    return search(p,first,perf_counter()-(first['wall'] if first else 0.))
