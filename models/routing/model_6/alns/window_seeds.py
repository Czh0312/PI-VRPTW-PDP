"""Candidate routes with coordinated deliveries, van returns and washing.

Time-window components only select trial orders. No group, time or truck
assignment is imposed on the search or on the problem's feasible set.
"""
from collections import defaultdict
from itertools import permutations
from time import perf_counter

from .construction import _pack_customer_trips, _paired_trip_end
from .state import Route, State, capacity_ok, route_distance


def _components(orders):
    groups, end = [], -1
    for o in sorted(orders, key=lambda o: (o.delivery_window, o.id)):
        if o.delivery_window[0] > end:
            groups.append([])
        groups[-1].append(o)
        end = max(end, o.delivery_window[1])
    return groups


def _partitions(groups):
    yield groups
    # In narrow windows one truck may still supply two successive groups.
    # Try balanced loads first. The original, unmerged proposal stays available.
    if len(groups) > 2:
        alternatives = [groups[:i] + [groups[i] + groups[i+1]] + groups[i+2:]
                        for i in range(len(groups)-1)]
        if len(groups) >= 4:
            alternatives.append([a + b for a, b in zip(groups[::2], groups[1::2])]
                                + (groups[-1:] if len(groups) % 2 else []))
        yield from sorted(alternatives, key=lambda g: max(map(len, g)))[:4]


def _truck_layouts(sites, fleet_size):
    # Bounded enumeration for the seed only, independent of solver trip limits.
    for path in permutations(sorted(sites)):
        yield (path,)
        if fleet_size > 1:
            for cut in range(1, len(path)):
                if path[0] < path[cut]:
                    yield path[:cut], path[cut:]


def _profile(problem, by_site, path, finish):
    """Outbound offsets and latest van returns for a truck retracing its stops."""
    p = problem.operating_policy
    route = Route('e1', problem.depot, 0,
                  [(o.id, k) for k, stops in (('d', path), ('p', path[::-1]))
                   for s in stops for o in by_site[s]])
    if not capacity_ok(problem, route):
        return None
    prior = problem.depot
    ahead, back = p.e1_load_time, finish - p.depot_return_unload_time
    latest, limits = finish, {}
    for s in path:
        ahead += problem.travel(prior, s) + problem.service(s)
        back -= problem.travel(s, prior) + problem.service(s)
        prior = s
        limits[s] = (ahead, back)
        for o in by_site[s]:
            last_pick = min(o.pickup_window[1], back - problem.travel(o.customer, s)
                            - o.service_time - p.e2_return_unload_time)
            last_drop = min(o.delivery_window[1], last_pick - o.service_time
                            - max(o.min_use_time, problem.travel(o.customer, o.customer)))
            if last_pick < o.pickup_window[0] or last_drop < o.delivery_window[0]:
                return None
            latest = min(latest, last_drop - ahead - p.e2_dispatch_prep_time
                         - problem.travel(s, o.customer))
    latest = min(latest, back - ahead - problem.travel(prior, prior))
    return route_distance(problem, route), latest, limits, route


def _plans(problem, groups, deadline, *, single=False):
    """Work backwards, keeping cheap layouts and alternatives with more slack."""
    p, f = problem.operating_policy, problem.fleet
    frontier = [(0., p.cycle_end, [])]
    for group in reversed(groups):
        by_site = defaultdict(list)
        for o in group:
            by_site[o.satellite].append(o)
        release = max(p.cycle_start, max(o.release_time or 0 for o in group))
        options = []
        for cost, next_start, tail in frontier:
            finish = next_start - max(p.cleaning_duration, p.e1_turnaround_time)
            profiles = {}
            for paths in _truck_layouts(by_site, 1 if single else f.e1_count):
                if perf_counter() >= deadline:
                    return []
                for path in paths:
                    if path not in profiles:
                        profiles[path] = _profile(problem, by_site, path, finish)
                if not all(profiles[path] for path in paths):
                    continue
                trucks = [profiles[path] for path in paths]
                latest = min(t[1] for t in trucks)
                if latest >= release:
                    options.append((cost + sum(t[0] for t in trucks), latest,
                                    [(by_site, release, trucks)] + tail))
        frontier = []
        for option in sorted(options, key=lambda x: (x[0], -x[1])):
            if not frontier or option[1] > frontier[-1][1]:
                frontier.append(option)
        if not frontier:
            return []
        if single and len(frontier) > 2:
            frontier = [frontier[0], frontier[-1]]
        elif len(frontier) > 5:
            frontier = frontier[:4] + frontier[-1:]
    return [plan for _, _, plan in frontier]


def _tours(problem, site, orders, ready, limit, fraction, deadline, cache):
    direct = [_paired_trip_end(problem, Route('e2', site, 0, [(o.id,'d'), (o.id,'p')]), ready)
              for o in orders]
    if None in direct or max(direct) > limit:
        return None
    target = max(direct) + int((limit - max(direct)) * fraction)
    key = tuple(o.id for o in orders), ready, target
    if key not in cache:
        choices = []
        sequences = [orders, orders[::-1]]
        if len(orders) >= 4:
            # A remote customer is hard to add after nearby stops fill a van.
            sequences.append(sorted(orders, key=lambda o: -problem.distance(site, o.customer)))
            sequences.append(sorted(orders, key=lambda o: (o.pickup_window[1], o.id)))
        if 8 <= len(orders) <= 32:
            # Cluster nearby stops before insertion when several vans are
            # needed. Use directed distances and a stable order for ties.
            pending = {o.id: o for o in orders}
            sweep = []
            current = site
            while pending:
                order = min(pending.values(), key=lambda o: (problem.distance(current, o.customer), o.id))
                sweep.append(pending.pop(order.id))
                current = order.customer
            sequences.extend((sweep, sweep[::-1]))
        seen = set()
        for sequence in sequences:
            ids = tuple(o.id for o in sequence)
            if ids in seen:
                continue
            seen.add(ids)
            trips = _pack_customer_trips(problem, site, sequence, ready, deadline, return_by=target)
            if trips:
                choices.append(trips)
        def score(trips):
            return (sum(route_distance(problem, t) for t in trips),
                    max(_paired_trip_end(problem, t, ready) for t in trips))
        cache[key] = min(choices, key=score, default=None)
    return cache[key]


def _construct(problem, plan, fraction, deadline, cache):
    p, f = problem.operating_policy, problem.fleet
    state = State()
    available = defaultdict(lambda: p.cycle_start)
    used = defaultdict(int)
    next_load, washed = p.cycle_start, []
    for by_site, release, trucks in plan:
        load = max(release, next_load)
        donors = []
        for _, latest, limits, template in trucks:
            if load > latest or perf_counter() >= deadline:
                return None
            vans_back = {}
            for site, (offset, limit) in limits.items():
                ready = load + offset
                tours = _tours(problem, site, by_site[site], ready, limit, fraction, deadline, cache)
                if not tours:
                    return None
                vans_back[site] = ready
                for t in tours:
                    vehicles = [(site, i) for i in range(f.e2_per_sat_count)
                                if used[site, i] < p.e2_max_trips_per_vehicle]
                    if not vehicles:
                        return None
                    v = min(vehicles, key=lambda a: (available[a], used[a], a))
                    end = _paired_trip_end(problem, t, max(ready, available[v]))
                    if end is None or end > limit:
                        return None
                    state.routes['e2'].append(Route('e2', site, v[1], t.actions.copy()))
                    available[v] = end + p.e2_turnaround_time
                    used[v] += 1
                    vans_back[site] = max(vans_back[site], end)
            fleet = [i for i in range(f.e1_count) if used[i] < problem.e1_max_trips and available[i] <= load]
            if not fleet:
                return None
            vehicle = min(fleet, key=lambda i: (available[i], used[i], i))
            route = Route('e1', problem.depot, vehicle, template.actions.copy())
            state.routes['e1'].append(route)
            # A single precedence link waits for the entire return load.
            state.reuse.extend((donor, route.actions[0][0]) for donor in washed)
            donors.append(route.actions[-1][0])
            prior = next(reversed(limits))
            now = load + limits[prior][0]
            for s in reversed(limits):
                now = max(vans_back[s], now + problem.travel(prior, s)) + problem.service(s)
                prior = s
            end = now + problem.travel(prior, problem.depot) + p.depot_return_unload_time
            available[vehicle] = end + p.e1_turnaround_time
            used[vehicle] += 1
            next_load = max(next_load, end + p.cleaning_duration, available[vehicle])
        washed = donors
    return state


def window_seeds(problem, deadline):
    """Yield topologies to the regular M6 evaluator within the construction budget."""
    if problem.objective_mode != 'total_cost' or problem.order_count < 10 or perf_counter() >= deadline:
        return
    groups = _components(problem.orders)
    site_count = len({o.satellite for o in problem.orders})
    if not 2 <= len(groups) <= 12 or site_count > 5:
        return
    cache, seen, ranked = {}, set(), []
    rates = problem.cost_profile.rates
    now = perf_counter()
    planning_limit = now + .35 * (deadline - now)
    for partition in _partitions(groups):
        peak = max(sum(o.count for o in group) for group in partition)
        if peak > problem.pool_max:
            continue
        # At five sites the split layouts can consume the planning budget
        # before even one complete plan. Check single-truck tours first.
        plans = _plans(problem, partition, planning_limit, single=True) if site_count == 5 else []
        if not plans:
            plans = _plans(problem, partition, planning_limit)
        for plan in plans[:2]:
            # Rank only. Waiting for the last wash need not be optimal, and
            # actual occupancy, work and van costs come from the M6 evaluator.
            estimate = peak * rates['container_pool_cost_per_period'] + sum(
                km * problem.distance_cost['e1'] + rates['e1_trip_cost']
                for _, _, trucks in plan for km, *_ in trucks)
            ranked.append((estimate, plan))
    for _, plan in sorted(ranked, key=lambda item: item[0]):
        for fraction in (.75, 1., .5):
            if perf_counter() >= deadline:
                return
            state = _construct(problem, plan, fraction, deadline, cache)
            if state is None:
                continue
            key = tuple((t.vehicle, tuple(t.actions)) for layer in ('e1','e2') for t in state.routes[layer])
            if key not in seen:
                seen.add(key)
                yield state
