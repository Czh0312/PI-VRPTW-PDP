"""Construct staggered returns and resupply tours for a limited clean pool."""
from collections import Counter, defaultdict
import time

from .consolidation import _pack, _project, _tour
from .state import Route, State, capacity_ok


def _ready(order):
    return max(order.pickup_window[0],
               order.delivery_window[0] + order.service_time + order.min_use_time)


def _loads(problem, split, dense_first, far_first):
    """Match a load to returns from orders already issued, without double counting."""
    p = problem.operating_policy
    counts = Counter((tuple(o.delivery_window), o.satellite) for o in problem.orders)

    def priority(o):
        count = counts[tuple(o.delivery_window), o.satellite]
        travel = problem.travel(o.satellite, problem.depot)
        return (o.delivery_window[1], _ready(o), -count if dense_first else count,
                -travel if far_first else travel, o.satellite, o.id)

    orders = sorted(problem.orders, key=priority)
    if problem.multi_box:
        # Only the clean inventory is divisible. Never truncate the next order
        # to fill a truck or to exhaust a return credit.
        if any(o.count > problem.pool_max for o in orders):
            return
        clean, pending, available = problem.pool_max, list(orders), []
        while pending:
            batch = []
            while pending and pending[0].count <= clean:
                order = pending.pop(0)
                clean -= order.count
                batch.append(order)
            if batch:
                yield 'd', batch
                available.extend(batch)
            if not pending:
                break
            available.sort(key=lambda o: (_ready(o), priority(o)))
            returned = []
            target = min(problem.pool_max, sum(o.count for o in pending))
            while available and clean < target:
                if (split and returned and clean >= pending[0].count
                        and _ready(available[0]) - _ready(returned[-1]) > p.cleaning_duration + p.e1_load_time):
                    break
                order = available.pop(0)
                returned.append(order)
                clean += order.count
            if not returned:
                return
            yield 'p', returned
        if available:
            yield 'p', available
        return
    sent = problem.pool_max
    if sent <= 0:
        return
    available = orders[:sent]
    yield 'd', available
    while sent < len(orders):
        # Collect only as many empties as the remaining deliveries need.
        # A gap in pickup windows is an opportunity to wash a first load
        # instead of holding the truck for the last customer in the group.
        available.sort(key=lambda o: (_ready(o), priority(o)))
        n = min(len(available), len(orders) - sent)
        if split:
            times = [_ready(o) for o in available[:n]]
            gaps = ((times[i] - times[i-1], i) for i in range(1, n))
            gap, cut = max(gaps, default=(0, n))
            if gap > p.cleaning_duration + p.e1_load_time:
                n = cut
        yield 'p', available[:n]
        supply = orders[sent:sent+n]
        yield 'd', supply
        available = available[n:] + supply
        sent += n
    yield 'p', available


def _insert_local(problem, route, release, ready, vehicles):
    """Fit a trip into an actual gap, including before a reserved late delivery."""
    p = problem.operating_policy
    for v, slots in enumerate(vehicles):
        if len(slots) >= p.e2_max_trips_per_vehicle:
            continue
        t = release
        for i in range(len(slots) + 1):
            projected = _project(problem, route, t, ready)
            if not projected:
                break
            end, duration, starts = projected
            free = end + p.e2_turnaround_time
            if i == len(slots) or free <= slots[i][0]:
                route.vehicle = v
                slots.insert(i, (end - duration, free, route))
                if route.actions[0][1] == 'd':
                    for oid, start in starts.items():
                        o = problem.order_map[oid]
                        ready[oid] = max(o.pickup_window[0], start + o.service_time + o.min_use_time)
                return end
            t = max(t, slots[i][1])
    return None


def _serve(problem, site, orders, kind, release, ready, vehicles):
    # Only combine visits whose boxes share a supply or collection trip.
    # Otherwise an early return might itself have to wait for its next load.
    key = (lambda o: o.delivery_window) if kind == 'd' else (lambda o: ready[o.id])
    routes = _pack(problem, site, sorted(orders, key=key), kind, release, ready)
    if not routes:
        return None
    last = release
    for route in routes:
        end = _insert_local(problem, route, release, ready, vehicles)
        if end is None:
            return None
        last = max(last, end)
    return last


def _return_path(problem, path, ready, departure):
    """Prefer an early wash over visiting satellites strictly by availability."""
    def finish(order):
        t, prev = departure, problem.depot
        for site in order:
            t = max(t + problem.travel(prev, site), ready[site]) + problem.service(site)
            prev = site
        return t + problem.travel(prev, problem.depot)

    return min((path, path[::-1], sorted(path, key=ready.get)), key=finish)


def _build(problem, loads, reverse, parallel, deadline):
    p, fleet = problem.operating_policy, problem.fleet
    state = State()
    trucks = [p.cycle_start] * fleet.e1_count
    trips = [0] * fleet.e1_count
    local = defaultdict(lambda: [[] for _ in range(fleet.e2_per_sat_count)])
    sweeps = defaultdict(list)
    ready = {}
    clean, anchor = p.cycle_start, None
    for kind, orders in loads:
        if deadline is not None and time.perf_counter() >= deadline:
            return None
        delivery = kind == 'd'
        sites = defaultdict(list)
        for o in orders:
            sites[o.satellite].append(o)

        due = {}
        if delivery:
            for site, group in sites.items():
                due[site] = min(o.delivery_window[1] - problem.travel(site, o.customer) for o in group)
        else:
            for site, group in sites.items():
                due[site] = _serve(problem, site, group, kind, p.cycle_start, ready, local[site])
                if due[site] is None:
                    return None
        path = _tour(problem, sorted(sites, key=due.get))
        if reverse:
            path.reverse()
        if delivery:
            # Serve the sites with earlier deadlines before late-only sites.
            path.sort(key=lambda s: min(o.delivery_window[1] for o in sites[s]))
        choices = [v for v in range(fleet.e1_count) if trips[v] < problem.e1_max_trips]
        if not choices:
            return None
        v = min(choices, key=trucks.__getitem__) if parallel else choices[0]
        if not delivery:
            path = _return_path(problem, path, due, trucks[v])
        actions = [(o.id, kind) for site in path for o in sites[site]]
        route = Route('e1', problem.depot, v, actions)
        if not capacity_ok(problem, route):
            return None
        state.routes['e1'].append(route)
        now = trucks[v]
        if delivery:
            release = max(o.release_time or p.cycle_start for o in orders)
            now = max(now, clean, release) + p.e1_load_time
            if anchor is not None:
                # All empties on this truck are washed at the same tick.
                state.reuse.append((anchor, orders[0].id))
        prev = problem.depot
        for site in path:
            now += problem.travel(prev, site)
            if not delivery:
                now = max(now, due[site])
                sweeps[site].append((now, route))
            now += problem.service(site)
            if delivery and _serve(problem, site, sites[site], kind, now, ready, local[site]) is None:
                return None
            prev = site
        end = now + problem.travel(prev, problem.depot) + p.depot_return_unload_time
        trips[v] += 1
        trucks[v] = end + p.e1_turnaround_time
        if not delivery:
            clean, anchor = end + p.cleaning_duration, orders[0].id
            if clean > p.cycle_end:
                return None
    for vehicles in local.values():
        for slots in vehicles:
            state.routes['e2'].extend(route for _, _, route in slots)
    # Partial pickup retains the original split between replenishment trips.
    # Only the legacy rule must move an early return to the preceding truck.
    if problem.partial_collection:
        return state
    # Preserve stop order. The normal evaluation rebuilds clocks and capacity.
    for site, visits in sweeps.items():
        if len(visits) < 2:
            continue
        ready_at = {oid: free - p.e2_turnaround_time for slots in local[site]
                    for _, free, van in slots for oid, k in van.actions if k == 'p'}
        visits.sort(key=lambda v: v[0])
        for index, (tick, truck) in enumerate(visits[:-1]):
            for _, later in visits[index+1:]:
                move = [a for a in later.actions if a[0] in ready_at and ready_at[a[0]] <= tick]
                if not move:
                    continue
                position = next((j for j, a in enumerate(truck.actions) if a[0] in ready_at), None)
                if position is None:
                    continue
                truck.actions[position:position] = move
                later.actions[:] = [a for a in later.actions if a not in move]
    if any(not r.actions or not capacity_ok(problem, r) for r in state.routes['e1']):
        return None
    return state


def replenishment_states(problem, deadline=None):
    """Optional seeds only. The normal evaluator rebuilds every clock and stock level."""
    if not 0 < problem.pool_max < problem.total or problem.objective_mode == 'min_pool':
        return
    seen = set()
    # Resolve equal time windows both ways. Reserving the nearby sites for
    # the last load can matter when the last washing finishes very late.
    for split in (True, False):
        for dense, far in ((False, False), (True, False), (False, True), (True, True)):
            if deadline is not None and time.perf_counter() >= deadline:
                return
            loads = list(_loads(problem, split, dense, far))
            # The same selection can result from several gap and tie rules.
            key = tuple(tuple(o.id for o in group) for _, group in loads)
            if not loads or key in seen or len(loads) > problem.e1_max_trips * problem.fleet.e1_count:
                continue
            seen.add(key)
            for parallel in ((False, True) if problem.fleet.e1_count > 1 else (False,)):
                for reverse in (False, True):
                    if deadline is not None and time.perf_counter() >= deadline:
                        return
                    state = _build(problem, loads, reverse, parallel, deadline)
                    if state is not None:
                        yield state
