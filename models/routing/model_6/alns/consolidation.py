"""Build compact two-echelon seeds directly from the unbatched orders."""
from collections import Counter, defaultdict

from .state import Route, State, capacity_ok


def _tour(problem, sites):
    """Insert urgent sites first, pricing directed travel on the truck tour."""
    work = (problem.cost_profile.rates['e1_work_cost_per_minute']
            if problem.objective_mode == 'total_cost' else 0)

    def edge(a, b):
        return (problem.distance_cost['e1'] * problem.distance(a, b)
                + work * problem.operating_policy.minutes(problem.travel(a, b)))

    path = [problem.depot, problem.depot]
    for site in sites:
        def extra(i):
            a, b = path[i-1], path[i]
            return edge(a, site) + edge(site, b) - edge(a, b)
        path.insert(min(range(1, len(path)), key=extra), site)
    return path[1:-1]


def _project(problem, route, available, pickup_ready):
    """Earliest local completion and occupied time for one pure E2 trip."""
    p = problem.operating_policy
    delivery = route.actions[0][1] == 'd'
    prep = p.e2_dispatch_prep_time if delivery else 0
    now = available + prep
    previous = route.base
    starts = {}
    for oid, _ in route.actions:
        o = problem.order_map[oid]
        lo, hi = o.delivery_window if delivery else o.pickup_window
        if not delivery:
            lo = max(lo, pickup_ready[oid])
        travel = problem.travel(previous, o.customer)
        start = max(now + travel, lo)
        if start > hi:
            return None
        if not starts:
            begin = start - travel - prep
        starts[oid] = start
        now = start + o.service_time
        previous = o.customer
    end = now + problem.travel(previous, route.base) + p.e2_return_unload_time
    if end + p.e2_turnaround_time > p.vehicle_deadline:
        return None
    return end, end - begin, starts


def _pack(problem, site, orders, kind, available, pickup_ready):
    """Append compatible stops when the saved return outweighs extra waiting."""
    p = problem.operating_policy
    rates = problem.cost_profile.rates
    work = rates['e2_work_cost_per_minute'] if problem.objective_mode == 'total_cost' else 0
    trip_fee = rates['e2_trip_cost'] if problem.objective_mode == 'total_cost' else 0
    routes, durations = [], []
    for order in orders:
        action = (order.id, kind)
        single = Route('e2', site, 0, [action])
        own = _project(problem, single, available, pickup_ready)
        if not own or not capacity_ok(problem, single):
            return None
        saving, best = 0, None
        for i, route in enumerate(routes):
            trial = Route('e2', site, 0, route.actions + [action])
            if not capacity_ok(problem, trial):
                continue
            joined = _project(problem, trial, available, pickup_ready)
            if not joined:
                continue
            a, b = problem.order_map[route.actions[-1][0]].customer, order.customer
            distance = problem.distance(a, site) + problem.distance(site, b) - problem.distance(a, b)
            gain = (problem.distance_cost['e2'] * distance + trip_fee
                    + work * p.minutes(durations[i] + own[1] - joined[1]))
            if gain > saving:
                saving, best = gain, (i, trial, joined[1])
        if best is None:
            routes.append(single)
            durations.append(own[1])
        else:
            index, route, duration = best
            routes[index], durations[index] = route, duration
    return routes


def _local_routes(problem, site, orders, supply):
    p = problem.operating_policy
    ready = {o.id: max(o.pickup_window[0], o.delivery_window[0] + o.service_time + o.min_use_time)
             for o in orders}
    deliveries = _pack(problem, site, sorted(orders, key=lambda o: o.delivery_window), 'd', supply, ready)
    pickups = _pack(problem, site, sorted(orders, key=lambda o: ready[o.id]), 'p', p.cycle_start, ready)
    if not deliveries or not pickups:
        return None

    def due(route):
        return min((problem.order_map[oid].delivery_window if kind == 'd'
                    else problem.order_map[oid].pickup_window)[1] for oid, kind in route.actions)

    # First fit reuses a physical vehicle until its clock or trip cap binds.
    free = [p.cycle_start] * problem.fleet.e2_per_sat_count
    counts = [0] * len(free)
    pending = sorted(deliveries + pickups, key=due)
    routes, delivered = [], set()
    while pending:
        # A grouped pickup may have an earlier due date than one of its
        # constituent deliveries. Schedule it only after all suppliers.
        route = next(r for r in pending if all(k == 'd' or oid in delivered for oid, k in r.actions))
        pending.remove(route)
        routes.append(route)
        delivery = route.actions[0][1] == 'd'
        for v, available in enumerate(free):
            if counts[v] >= p.e2_max_trips_per_vehicle:
                continue
            schedule = _project(problem, route, max(available, supply) if delivery else available, ready)
            if schedule:
                end, _, starts = schedule
                route.vehicle = v
                free[v] = end + p.e2_turnaround_time
                counts[v] += 1
                if delivery:
                    delivered.update(starts)
                    for oid, start in starts.items():
                        o = problem.order_map[oid]
                        ready[oid] = start + o.service_time + o.min_use_time
                break
        else:
            return None
    return routes


def _replenishment(problem, shortage):
    """Cover the shortfall with early returns and a later outbound load."""
    def select(orders, priority):
        # For equal dates concentrate handoffs at the busiest sites.
        counts = Counter((priority(o), o.satellite) for o in orders)

        def key(o):
            t = priority(o)
            return t, -counts[t, o.satellite], o.satellite

        selected, units = [], 0
        for o in sorted(orders, key=key):
            selected.append(o.id)
            units += o.count
            if units >= shortage:
                break
        return selected

    early = select(problem.orders, lambda o: max(
        o.pickup_window[0], o.delivery_window[0] + o.service_time + o.min_use_time))
    collected = set(early)
    late = select([o for o in problem.orders if o.id not in collected], lambda o: -o.delivery_window[1])
    # All these empties return together. One precedence edge is sufficient
    # to defer the second load until cleaning ends. The ledger prices the pool.
    if not late or problem.boxes(late) < shortage or problem.boxes(late) > problem.pool_max:
        return None
    return collected, set(late), (early[0], late[0])


def consolidated_states(problem):
    """Build supply and return tours, optionally with one replenishment.

    This is an optional topology. The regular split seeds and search still
    allow arbitrary trips, partial collections and reuse during the day.
    """
    shortage = max(0, problem.total - problem.pool_max)
    if shortage > problem.pool_max or problem.objective_mode == 'min_pool':
        return
    if problem.e1_max_trips * problem.fleet.e1_count < (4 if shortage else 2):
        return
    if shortage:
        supplement = _replenishment(problem, shortage)
        if supplement is None:
            return
        early, late, wait = supplement
    p = problem.operating_policy
    by_site = defaultdict(list)
    for o in problem.orders:
        by_site[o.satellite].append(o)
    urgent = sorted(by_site, key=lambda s: min(o.delivery_window[1] for o in by_site[s]))
    tour = _tour(problem, urgent)
    start = max([p.cycle_start] + [o.release_time or p.cycle_start for o in problem.orders])
    for path in dict.fromkeys((tuple(tour), tuple(reversed(tour)), tuple(urgent))):
        state = State()
        orders = [o.id for site in path for o in by_site[site]]
        if shortage:
            jobs = [('d', [oid for oid in orders if oid not in late]),
                    ('p', [oid for oid in orders if oid in early]),
                    ('d', [oid for oid in orders if oid in late]),
                    ('p', [oid for oid in orders if oid not in early])]
            state.reuse.append(wait)
        else:
            jobs = [('d', orders), ('p', orders)]
        for index, (kind, ids) in enumerate(jobs):
            vehicle = index // problem.e1_max_trips
            truck = Route('e1', problem.depot, vehicle, [(oid, kind) for oid in ids])
            if not capacity_ok(problem, truck):
                return
            state.routes['e1'].append(truck)
        # Project a direct supply tour for local grouping. The precedence
        # evaluator then enforces the actual replenishment and vehicle times.
        t, previous = start + p.e1_load_time, problem.depot
        for site in path:
            t += problem.travel(previous, site) + problem.service(site)
            previous = site
            routes = _local_routes(problem, site, by_site[site], t)
            if not routes:
                break
            state.routes['e2'].extend(routes)
        else:
            yield state
