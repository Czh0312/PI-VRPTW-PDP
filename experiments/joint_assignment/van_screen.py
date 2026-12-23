"""Cheap time and inventory screening for V7's deliver-then-collect templates.

Each truck unload time is its loading start plus a constant. Each dirty return
must wait for its last van, then follow a fixed suffix. Keep these offsets while
trying alternative dispatch orders with the same truck loads. Only the original
retime/evaluate path may supply an incumbent.
"""
from itertools import islice
from time import perf_counter

from models.routing.model_6.alns.state import State, groups, route_distance
from models.routing.model_6.alns.warm_start import from_result
from . import dispatch_v2, stable_search
from .common import BOX, EPS, WASH
from .route_search import bands, patterns
from .return_waves import truck_moves
from .van_queue import envelope
from .wash_schedule import fit, retime


class Branches:
    def __init__(self,q,trucks):
        day = q.operating_policy
        self.out,self.back = {},{}
        self.trucks = trucks
        self.specs = []
        last = {}
        for i,r in enumerate(trucks):
            stops = groups(q,r)
            give = [oid for oid,k in r.actions if k=='d']
            take = [oid for oid,k in r.actions if k=='p']
            prev = q.depot
            lag = day.e1_load_time if give else 0
            returns = {}
            for site,kind,ids in stops:
                lag += q.travel(prev,site)
                prev = site
                if kind=='p':
                    returns.update(dict.fromkeys(ids,lag))
                elif returns:
                    raise ValueError('Delivery after collection in V7 template')
                lag += q.service(site)
                if kind=='d':
                    self.out.update(dict.fromkeys(ids,(i,lag)))
            lag += q.travel(prev,q.depot)+day.depot_return_unload_time
            self.back.update({oid:(i,lag-at) for oid,at in returns.items()})
            low = max([day.cycle_start]+[q.order_map[o].release_time or 0 for o in give])
            end = day.vehicle_deadline-day.e1_turnaround_time
            if take:
                end = min(end,day.cycle_end-day.cleaning_duration)
            self.specs.append((low,end,last.get(r.vehicle),lag,q.boxes(give),q.boxes(take)))
            last[r.vehicle] = i

    def calendar(self,q,loads):
        day = q.operating_policy
        # A time expression represents max(start[k]+lag[k]). Index -1 has
        # start zero and encodes absolute opening times.
        ends = [{i:row[3]} for i,row in enumerate(self.specs)]
        latest = [day.cycle_end]*len(ends)
        fleet = {}
        turn = day.e2_turnaround_time
        for van,ids,(hi,duration,floor) in loads:
            ready = fleet.setdefault(van,{-1:day.cycle_start})
            for oid in ids:
                j,lag = self.out[oid]
                if lag>ready.get(j,-1):
                    ready[j] = lag
            if ready[-1]>hi:
                return None
            for j,t in ready.items():
                if j!=-1:
                    latest[j] = min(latest[j],hi-t)
                ready[j] = t+duration
            ready[-1] = max(ready[-1],floor)
            for i,tail in {self.back[o] for o in ids}:
                expr = ends[i]
                for j,t in ready.items():
                    at = t-turn+tail
                    if at>expr.get(j,-1):
                        expr[j] = at
        calendar = []
        for i,(low,hi,prev,_,out,back) in enumerate(self.specs):
            if ends[i].get(-1,0)>hi:
                return None
            for j,t in ends[i].items():
                if j!=-1:
                    latest[j] = min(latest[j],hi-t)
            release = {-1:low}
            if prev is not None:
                release.update({j:t+day.e1_turnaround_time for j,t in ends[prev].items()})
                release[-1] = max(low,release[-1])
            calendar.append((release,out,back))
        return [(expr,latest[i],ends[i],out,back) for i,(expr,out,back) in enumerate(calendar)]


def screened(planner,q,vans,cache,stop,n,counts,limit):
    """Cache by actual order membership, never by the number of boxes alone."""
    day = q.operating_policy
    loads = []
    for r in vans:
        ids = tuple(o for o,k in r.actions if k=='d')
        if sorted(ids)!=sorted(o for o,k in r.actions if k=='p'):
            raise ValueError('Expected whole-order van trips')
        timing = envelope(q,r.base,r.actions,day.cycle_start,day.vehicle_deadline)
        if not timing:
            return
        loads.append(((r.base,r.vehicle),ids,timing))
    key = tuple(sorted((site,slot,tuple(sorted(orders)))
                       for site,block in bands(q,vans).items() for slot,orders in block.items()))
    if key not in cache:
        cache[key] = [(lower,Branches(q,state.routes['e1']))
                      for lower,state in islice(patterns(planner,q,vans,stop),n)]
    for lower,branch in cache[key]:
        if perf_counter()>=stop or counts['evaluated']>=limit:
            return
        counts['evaluated'] += 1
        counts['screened'] += 1
        graph = branch.calendar(q,loads)
        if graph and fit(graph,q.pool_max,day.cleaning_duration,stop) is not None:
            yield lower,State(dict(e1=branch.trucks,e2=vans))


def visit_info(q,vans,cache):
    loads = []
    km = 0.
    day = q.operating_policy
    for r in vans:
        key = r.base,tuple(r.actions)
        if key not in cache:
            ids = tuple(i for i,k in r.actions if k=='d')
            if not ids or sorted(ids)!=sorted(i for i,k in r.actions if k=='p'):
                return None
            timing = envelope(q,r.base,r.actions,day.cycle_start,day.vehicle_deadline)
            cache[key] = route_distance(q,r),ids,timing
        length,ids,timing = cache[key]
        if not timing:
            return None
        loads.append(((r.base,r.vehicle),ids,timing))
        km += length
    return loads,km


def shorten(q,result,stop,counts,limit):
    """Use V5's batch splits with fixed truck paths and cached trip envelopes.

    A route change is only a provisional move. Resolve the winning timetable
    with the ordinary stock projection and the M6 decoder before returning it.
    """
    state = from_result(q,result)
    for r in state.routes['e2']:
        if sorted(i for i,k in r.actions if k=='d')!=sorted(i for i,k in r.actions if k=='p'):
            return stable_search.van_search(q,result,stop,counts,limit)
    branch = Branches(q,state.routes['e1'])
    base = WASH*q.total+q.distance_cost['e1']*sum(route_distance(q,r) for r in branch.trucks)
    day = q.operating_policy
    cache = {}
    original = best = result['audit']['objective']

    def active():
        return counts['evaluated']<limit and perf_counter()<stop

    def try_move(trial):
        nonlocal state,best
        if not active():
            return False
        counts['local_trials'] += 1
        counts['evaluated'] += 1
        data = visit_info(q,trial.routes['e2'],cache)
        if not data:
            return False
        loads,km = data
        graph = branch.calendar(q,loads)
        if not graph:
            return False
        cost = base+km*q.distance_cost['e2']
        lo = max(row[3] for row in graph)
        hi = min(q.pool_max,int((best-cost-EPS)/BOX))
        selected = None
        while lo<=hi and active():
            mid = (lo+hi)//2
            if fit(graph,mid,day.cleaning_duration,stop) is None:
                lo = mid+1
            else:
                selected,hi = mid,mid-1
        if selected is None or cost+BOX*selected>=best-EPS:
            return False
        best,state = cost+BOX*selected,trial
        return True

    for _ in range(3):
        if not active():
            break
        pending = [dispatch_v2.van_moves(q,state,stop)]
        while pending and active():
            batch = pending.pop()
            if not batch or try_move(dispatch_v2._offer(state,batch)):
                continue
            mid = len(batch)//2
            if mid:
                pending.extend((batch[mid:],batch[:mid]))
            else:
                for i in range(1,len(batch[0][2])):
                    if try_move(dispatch_v2._offer(state,batch,i)):
                        break
        if not active() or not any(try_move(t) for t in
                islice(dispatch_v2.pair_moves(q,state,stop),stable_search.EXCHANGES)):
            break
    if best<original-EPS:
        value = retime(q,state,limit,stop,counts)
        if value and value['objective']<original-EPS:
            return value
    return None


def relevant(q,state,ceiling,cache,counts,limit,stop):
    """Reject a whole truck move when even the largest profitable stock fails.

    Unknown van shapes always go to the original decoder. Trip envelopes are
    independent of the truck assignment because the cache includes the site.
    """
    if perf_counter()>=stop or counts['evaluated']>=limit:
        return None
    counts['evaluated'] += 1
    counts['screened'] += 1
    data = visit_info(q,state.routes['e2'],cache)
    if not data:
        return retime(q,state,limit,stop,counts)
    loads,km = data
    trucks = state.routes['e1']
    price = (WASH*q.total+q.distance_cost['e2']*km+
             q.distance_cost['e1']*sum(route_distance(q,r) for r in trucks))
    cap = q.pool_max
    if ceiling is not None:
        cap = min(cap,int((ceiling-price-EPS)/BOX))
    if cap<1:
        return None
    profile = Branches(q,trucks)
    if any(out>cap for _,_,_,_,out,_ in profile.specs):
        return None
    graph = profile.calendar(q,loads)
    if graph and fit(graph,cap,q.operating_policy.cleaning_duration,stop) is not None:
        return retime(q,state,limit,stop,counts,cap)
    return None


def collect(q,val,stop,counts,limit,cache):
    """Apply the same V6 truck moves. Accept only improvements verified in M6."""
    current = from_result(q,val['result'])
    lower = retime(q,current,limit,stop,counts,val['pool']-1)
    if lower and lower['objective']<val['objective']-EPS:
        val = lower
    for _ in range(3):
        if perf_counter()>=stop or counts['evaluated']>=limit:
            break
        for _,trial in truck_moves(q,current,val['result'],stop):
            if perf_counter()>=stop or counts['evaluated']>=limit:
                return val
            candidate = relevant(q,trial,val['objective'],cache,counts,limit,stop)
            if candidate and candidate['objective']<val['objective']-EPS:
                val = candidate
                current = from_result(q,val['result'])
                break
        else:
            break
    return val
