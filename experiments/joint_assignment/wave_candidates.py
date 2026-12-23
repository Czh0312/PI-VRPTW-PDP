"""Bounded M6 assignment neighbourhoods for the two-truck, 50-order experiment."""
from collections import defaultdict
from functools import lru_cache
from heapq import nsmallest
from itertools import product
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.construction import _paired_trip_end
from models.routing.model_6.alns.release import _mappings, _batches, _build
from models.routing.model_6.alns.state import State, Route, capacity_ok, route_distance

from .stable_seed import rankings, screen

COMBINATIONS = 18


def pair_menu(p):
    """At a given stop minimize radial tour length over singletons and pairs.

    The score ignores waiting and vehicle availability. Only a complete event
    schedule may enter the incumbent. Each stop has at most 12 boxes here.
    """
    @lru_cache(None)
    def km(site, a, b):
        x, y = p.order_map[a].customer, p.order_map[b].customer
        return p.distance(site, x) + p.distance(x, y) + p.distance(y, site)

    @lru_cache(None)
    def solve(site, ids):
        if not ids:
            return 0., ()
        a, tail = ids[0], ids[1:]
        cost, jobs = solve(site, tail)
        best = cost + km(site, a, a), ((a,),) + jobs
        for i, b in enumerate(tail):
            if not compatible(a, b):
                continue
            cost, jobs = solve(site, tail[:i] + tail[i+1:])
            best = min(best, (cost + min(km(site, a, b), km(site, b, a)), ((a,b),) + jobs))
        return best

    @lru_cache(None)
    def compatible(a, b):
        f = p.fleet
        _, wa, va = p.task(a, 'd')
        _, wb, vb = p.task(b, 'd')
        return wa + wb <= f.e2_weight_cap + 1e-7 and va + vb <= f.e2_volume_cap + 1e-7

    return solve


def van_planner(p, menu):
    """Try shorter routes first, allowing fast turns for a second departure."""
    day = p.operating_policy

    @lru_cache(None)
    def options(site, ids):
        choices = []
        for pair in dict.fromkeys((ids, ids[::-1])):
            seqs = [tuple((i,k) for i in pair for k in ('d','p'))]
            if len(pair) == 2:
                for back in (pair, pair[::-1]):
                    seqs.append(tuple((i,'d') for i in pair) + tuple((i,'p') for i in back))
            for seq in seqs:
                r = Route('e2',site,0,list(seq))
                if capacity_ok(p,r):
                    choices.append((route_distance(p,r),r))
        return choices

    @lru_cache(None)
    def choices(site, ids, start):
        valid = []
        for km, r in options(site, ids):
            end = _paired_trip_end(p, r, start)
            if end is not None:
                valid.append((km, end, tuple(r.actions)))
        if not valid:
            return None
        return min(valid), min(valid, key=lambda row:(row[1],row[0],row[2]))

    def place(site, ids, arrival, fleet, mode, state):
        jobs = menu(site, ids)[1]
        ranked = []
        for pair in jobs:
            feasible = choices(site, pair, arrival)
            if not feasible:
                return None
            short, fast = feasible
            # Use the least expensive time savings on vehicles needed twice.
            ranked.append((fast[0]-short[0], fast[1], pair))
        finish = 0
        for j, (_, _, pair) in enumerate(sorted(ranked)):
            v = min((v for v,(_,used) in enumerate(fleet) if used < day.e2_max_trips_per_vehicle),
                    key=fleet.__getitem__, default=None)
            if v is None:
                return None
            t, used = fleet[v]
            feasible = choices(site, pair, max(arrival,t))
            if not feasible:
                return None
            quick = mode == 'fast' or (mode == 'balanced' and len(jobs)-j > len(fleet))
            _, end, seq = feasible[int(quick)]
            state.routes['e2'].append(Route('e2',site,v,list(seq)))
            fleet[v] = end + day.e2_turnaround_time, used+1
            finish = max(finish,end)
        return finish
    return place


def paired_state(p, plan, place, mode):
    """Construct actual truck and van calendars, then let the stock decoder retime them."""
    day, f = p.operating_policy, p.fleet
    free = [day.cycle_start]*f.e1_count
    vans = defaultdict(lambda: [(day.cycle_start,0)]*f.e2_per_sat_count)
    st = State()
    for k,band in enumerate(plan):
        vehicles = sorted(range(len(free)), key=free.__getitem__)
        for v, stops in zip(vehicles,sorted(band,key=lambda r:-sum(len(ids) for _,ids in r))):
            truck = Route('e1',p.depot,v,[])
            ready = max(p.order_map[o].release_time or day.cycle_start for _,ids in stops for o in ids)
            t = max(free[v],ready)+day.e1_load_time
            prev, returns = p.depot, {}
            for site, ids in stops:
                truck.actions.extend((o,'d') for o in ids)
                t += p.travel(prev,site)+p.service(site)
                # Keep the middle wave short enough to release the truck for the last one.
                quick = (mode == 'early' and k < len(plan)-1) or (mode == 'middle' and 0 < k < len(plan)-1)
                speed = 'fast' if quick or mode == 'fast' else 'balanced'
                returns[site] = place(site,ids,t,vans[site],speed,st)
                if returns[site] is None:
                    return None
                prev = site
            for site, ids in reversed(stops):
                truck.actions.extend((o,'p') for o in ids)
                t = max(t+p.travel(prev,site),returns[site])+p.service(site)
                prev = site
            free[v] = t+p.travel(prev,p.depot)+day.depot_return_unload_time+day.e1_turnaround_time
            st.routes['e1'].append(truck)
    return st


def candidates(q, stop):
    """Generate mappings from the instance alone. A locked run gets just its paid mapping."""
    bands = defaultdict(list)
    for o in q.orders:
        bands[o.release_time or 0,o.delivery_window[0]].append(o)
    windows = [bands[k] for k in sorted(bands)]
    # A late narrow window can share a departure with the preceding band.
    if (len(windows)>2 and min(o.delivery_window[1] for o in windows[-2]) >
            max(o.delivery_window[0] for o in windows[-1]) and
            len(windows[-2])+len(windows[-1]) <= 24):
        windows[-2:] = [windows[-2]+windows[-1]]
    maps = list(_mappings(q))
    menu = pair_menu(q)
    place = van_planner(q,menu)
    layouts = {}
    by_band = [dict() for _ in windows]
    for mapping in maps:
        if perf_counter() >= stop:
            return
        fixed = q.assigned(mapping) if q.free_assignment else q
        blocks = []
        for i, window in enumerate(windows):
            orders = [fixed.order_map[o.id] for o in window]
            proposal = next(rankings(fixed,orders), None)
            if proposal:
                tours = proposal[1][1]
                by_band[i][tours] = None
                blocks.append(tours)
        if len(blocks) == len(windows):
            layouts[tuple(blocks)] = fixed
        # Also test mappings that need split truck loads within a band.
        waves = _batches(fixed, True)
        if waves:
            for mode in ('distance','fast'):
                if perf_counter() >= stop:
                    return
                yield 'release', fixed, _build(fixed,waves,4,mode,'round',stop)

    if q.free_assignment:
        for group, options in zip(by_band,screen(q,windows,stop,{})):
            for _, tours in options:
                group[tours] = None
        def estimate(tours):
            cost = 0.
            for stops in tours:
                prev = q.depot
                for s,ids in stops:
                    cost += q.distance_cost['e1']*(q.distance(prev,s)+q.distance(s,prev))
                    cost += q.distance_cost['e2']*menu(s,ids)[0]
                    prev = s
            return cost
        ranked = []
        for group in by_band:
            entries = []
            for tours in group:
                if perf_counter() >= stop:
                    return
                entries.append((estimate(tours),tours))
            ranked.append(sorted(entries)[:8])
        for combination in nsmallest(COMBINATIONS,product(*ranked),key=lambda z:sum(x[0] for x in z)):
            plan = tuple(x[1] for x in combination)
            if plan in layouts:
                continue
            mapping = {q.order_map[oid].customer:s for band in plan for stops in band
                       for s,ids in stops for oid in ids}
            if len(mapping) == len(input_assignment(q)) == q.order_count:
                layouts[plan] = q.assigned(mapping)

    for mode in ('balanced','middle','early','fast'):
        for plan,fixed in layouts.items():
            if perf_counter() >= stop:
                return
            yield mode, fixed, paired_state(fixed,plan,place,mode)
