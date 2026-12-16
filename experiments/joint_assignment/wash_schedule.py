"""Coordinate every truck issue with washed inventory for a fixed pair of fleets.

The projection only proposes loading times. The regular M6 evaluator is the
authority for costs, capacity, handoffs, service windows and periodic replay.
"""
from collections import deque
from time import perf_counter

from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.state import groups, capacity_ok


def project(p, state):
    """Express each truck's ready time and clean completion as maxima of lagged starts.

    Stop propagation at a truck loading node: the stock search sets its actual
    start. All other events run as early as their windows and predecessors allow.
    Old optional stock links and start floors are deliberately replaced.
    """
    day = p.operating_policy
    fleet = state.routes['e1']
    if not 1 <= len(fleet) <= 10:
        return None
    graph, parents, bounds, loads = [], [], [], {}
    events, vehicle, trips = {}, {}, []

    def node(lo=day.cycle_start, hi=day.cycle_end):
        graph.append([])
        parents.append(0)
        bounds.append((lo, hi))
        return len(bounds)-1

    def link(a, b, duration):
        graph[a].append((b, duration))
        parents[b] += 1

    for layer in ('e1', 'e2'):
        truck = layer == 'e1'
        turn = day.e1_turnaround_time if truck else day.e2_turnaround_time
        unload = day.depot_return_unload_time if truck else day.e2_return_unload_time
        for i, route in enumerate(state.routes[layer]):
            if not route.actions or not capacity_ok(p, route):
                return None
            outgoing = [o for o, kind in route.actions if kind == 'd']
            incoming = [o for o, kind in route.actions if kind == 'p']
            release = day.cycle_start
            deadline = day.vehicle_deadline-turn
            if truck:
                release = max([release]+[p.order_map[o].release_time or release for o in outgoing])
                if incoming:
                    deadline = min(deadline, day.cycle_end-day.cleaning_duration)
            begin, end = node(release), node(hi=deadline)
            if truck:
                loads[begin] = i
                trips.append((begin, end, p.boxes(outgoing), p.boxes(incoming)))
            key = layer, route.base, route.vehicle
            if key in vehicle:
                link(vehicle[key], begin, turn)
            vehicle[key] = end
            prev, last, service = begin, route.base, 0
            if outgoing:
                service = day.e1_load_time if truck else day.e2_dispatch_prep_time
            for site, kind, ids in groups(p, route):
                o = p.order_map[ids[0]]
                visit = node() if truck else node(*(o.delivery_window if kind == 'd' else o.pickup_window))
                link(prev, visit, service+p.travel(last, site))
                prev, last = visit, site
                service = p.service(site) if truck else o.service_time
                for oid in ids:
                    task = layer, oid, kind
                    if task in events:
                        return None
                    events[task] = visit, service, begin, end
            link(prev, end, service+p.travel(last, route.base)+unload)
    for o in p.orders:
        if not all((layer, o.id, k) in events for layer in ('e1','e2') for k in ('d','p')):
            return None
        a,b,c,d = (events[layer, o.id, kind] for layer, kind in
                   (('e1','d'),('e2','d'),('e2','p'),('e1','p')))
        link(a[0], b[2], a[1])
        link(b[0], c[0], b[1]+o.min_use_time)
        link(c[3], d[0], 0)

    ready = deque(i for i, n in enumerate(parents) if not n)
    times = [{-1: lo} for lo,_ in bounds]
    latest = [bounds[begin][1] for begin in loads]
    visited = 0
    while ready:
        i = ready.popleft()
        visited += 1
        hi = bounds[i][1]
        if times[i][-1] > hi:
            return None
        for start, lag in times[i].items():
            if start != -1:
                latest[start] = min(latest[start], hi-lag)
        expr = {loads[i]: 0} if i in loads else times[i]
        for target, lag in graph[i]:
            for start, t in expr.items():
                if t+lag > times[target].get(start, -1):
                    times[target][start] = t+lag
            parents[target] -= 1
            if not parents[target]:
                ready.append(target)
    if visited != len(graph):
        return None
    return [(times[a], latest[i], times[b], out, back)
            for i,(a,b,out,back) in enumerate(trips)]


def fit(calendar, stock, wash, stop):
    """Try chronological interleavings, including simultaneous cleans before loads.

    For a given order, an earlier legal start can only move future returns
    earlier. An unissued load cannot produce clean stock for the current one.
    """
    starts = {-1: 0}
    def known(expr):
        return all(k in starts for k in expr)

    def time_of(expr):
        return max(starts[k]+v for k,v in expr.items())

    def walk(previous, issued):
        if len(starts) == len(calendar)+1:
            return {i:t for i,t in starts.items() if i != -1}
        if perf_counter() >= stop:
            return None
        supply, fresh = stock, []
        for _,_,back,_,qty in calendar:
            if qty and known(back):
                fresh.append((time_of(back)+wash, qty))
        fresh.sort()
        choices = []
        for i,(release,hi,_,out,_) in enumerate(calendar):
            if i in starts or not known(release):
                continue
            t = max(previous, time_of(release))
            if t > hi:
                return None
            available = supply
            if out and issued+out > available:
                for clean, qty in fresh:
                    available += qty
                    if available >= issued+out:
                        t = max(t, clean)
                        break
                else:
                    continue
            if t <= hi:
                choices.append((t, hi, i, out))
        for t, _, i, out in sorted(choices):
            starts[i] = t
            result = walk(t, issued+out)
            del starts[i]
            if result is not None:
                return result
        return None
    return walk(0, 0)


def retime(p, state, limit, stop, counts, ceiling=None):
    """Find a low-stock timetable on this topology, then decode it independently."""
    if perf_counter() >= stop or counts['evaluated'] >= limit:
        return None
    counts['evaluated'] += 1
    counts['projections'] += 1
    calendar = project(p, state)
    if calendar is None:
        return None
    low = max(row[3] for row in calendar)
    high = min(p.pool_max, ceiling if ceiling is not None else p.total)
    selected = None
    while low <= high and perf_counter() < stop:
        mid = (low+high)//2
        trial = fit(calendar, mid, p.operating_policy.cleaning_duration, stop)
        if trial is None:
            low = mid+1
        else:
            selected, high = trial, mid-1
    if selected is None or perf_counter() >= stop or counts['evaluated'] >= limit:
        return None
    timed = state.copy()
    timed.reuse.clear()
    timed.initial_loads = {('e1', i): t for i,t in selected.items()}
    counts['evaluated'] += 1
    counts['decodes'] += 1
    value = evaluate(p, timed)
    if value and value['result']['feasible'] and (ceiling is None or value['pool'] <= ceiling):
        return value
    return None
