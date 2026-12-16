"""Build low-stock incumbents by coordinating van pairs and repeated truck loads.

This is a neighborhood, not a restriction on the regular ALNS search. All
candidates must pass the same time, vehicle, inventory and cost evaluator.
"""
from collections import defaultdict
from functools import lru_cache
from itertools import combinations, product
from time import perf_counter

from .construction import _paired_trip_end
from .evaluator import evaluate
from .state import Route, State, capacity_ok, route_distance


def split_returns(problem, state, value):
    """Free a truck to collect early returns before supplying late van tours.

    Keep every van route and vehicle. Unrelated orders at the same warehouse
    can be supplied early and collected late, bridging the two pickup visits.
    """
    if len(state.routes['e1']) != 1:
        return
    original = state.routes['e1'][0]
    by_site = defaultdict(list)
    for t in value['result']['e2_trips']:
        by_site[t['satellite_id']].append(t)
    if len(by_site) > 1 and problem.fleet.e1_count < 2:
        return
    for site in sorted(by_site, key=lambda s: problem.distance(problem.depot, s)):
        tours = by_site[site]
        if len(tours) < 2:
            continue
        ordered = sorted(tours, key=lambda t: t['return_complete'])
        rest = [a for a in original.actions if problem.order_map[a[0]].satellite != site]
        vehicle = int(bool(rest))
        for k in range(len(tours)-1, 0, -1):
            if ordered[k-1]['return_complete'] == ordered[k]['return_complete']:
                continue
            def ids(part, kind):
                return [e['order_id'] for t in part for e in t['events'] if e['kind'] == kind]
            donors = ids(ordered[:k], 'p')
            tail = sorted(ordered[k:], key=lambda t: t['departure'], reverse=True)
            # Waiting for a late return is worthwhile only if a delivery
            # can still be postponed past it. Try the latest departures first.
            for j in dict.fromkeys((len(tail), min(len(tail), k), 1)):
                late = ids(tail[:j], 'd')
                if not late or not donors or set(late).intersection(donors):
                    continue
                early = ids(ordered[:k]+tail[j:], 'd')
                if not early:
                    continue
                trial = state.copy()
                trial.routes['e1'] = [Route('e1', problem.depot, 0, rest)] if rest else []
                for outgoing, incoming in [(early, donors), (late, ids(tail, 'p'))]:
                    actions = [(oid, 'd') for oid in outgoing] + [(oid, 'p') for oid in incoming]
                    trial.routes['e1'].append(Route('e1', problem.depot, vehicle, actions))
                trial.reuse = [(donors[0], late[0])]
                yield trial


def supply_seed(problem, deadline):
    """Compare release-aware construction and legacy supply under one deadline."""
    from .release import release_seed
    start = perf_counter()
    # Leave time for stitching adjacent bands together when a single truck
    # can cover them after the later release. Split loads remain essential
    # when a whole time band already exceeds truck capacity.
    f = problem.fleet
    constrained = (problem.total*f.container_volume > f.e1_volume_cap+1e-7
                   or problem.total*f.container_weight+sum(o.goods_weight for o in problem.orders)
                   > f.e1_weight_cap+1e-7)
    share = .55 if constrained else .32
    proposal, count = release_seed(problem, start + share*(deadline-start))
    old, checked = _supply_seed(problem, deadline)
    if proposal is None or old is None:
        return proposal or old, count + checked

    def key(candidate):
        plan = candidate[1]
        audit = plan['audit']
        tie = audit['transport_cost'] if problem.objective_mode == 'min_pool' else plan['container_pool_size']
        return round(audit['objective'], 10), tie

    return min((old, proposal), key=key), count + checked


def _supply_seed(problem, deadline):
    """Rank candidate supply splits, then construct and audit actual vehicle trips."""
    p, f = problem.operating_policy, problem.fleet
    if (problem.order_count < 4 or problem.order_count > 100 or len(problem.satellites) > 10
            or perf_counter() >= deadline):
        return None, 0
    dist, depot = problem.distance, problem.depot
    orders = problem.orders
    items = tuple(range(len(orders)))
    # Avoid exhausting the seed budget ranking layouts without constructing
    # any. This applies to the initial heuristic only, not the search domain.
    now = perf_counter()
    ranking_stop = now + .48*(deadline-now) if len(items) >= 32 else deadline
    # A locked-policy comparison may use the same route construction.
    # Never propose a different customer mapping for a fixed problem.
    allowed = problem.satellites if problem.free_assignment else {o.satellite for o in orders}
    sites = tuple(sorted(allowed, key=lambda s: (dist(depot, s)+dist(s, depot), s)))
    k1, k2 = problem.distance_cost['e1'], problem.distance_cost['e2']
    box = problem.cost_profile.rates['container_pool_cost_per_period']
    if problem.objective_mode == 'transport':
        box = 0.

    @lru_cache(None)
    def path(first, remaining):
        if not remaining:
            return 0., ()
        options = []
        for i, s in enumerate(remaining):
            length, tail = path(s, remaining[:i]+remaining[i+1:])
            options.append((length + dist(first, s) + dist(s, first), (s,) + tail))
        return min(options)

    @lru_cache(None)
    def pair(site, i, j):
        a, b = orders[i].customer, orders[j].customer
        return dist(site, a) + dist(a, b) + dist(b, site)

    def demand(group):
        return sum(orders[i].count for i in group)

    def pair_fits(i, j):
        boxes = orders[i].count + orders[j].count
        return (boxes*f.container_volume <= f.e2_volume_cap+1e-7 and
                boxes*f.container_weight + orders[i].goods_weight + orders[j].goods_weight <= f.e2_weight_cap+1e-7)

    @lru_cache(None)
    def match(site, group):
        # Minimum distance pairs for a small set, or greedy savings for
        # larger ones. Travel here only ranks layouts, not acceptance.
        if not group:
            return 0., ()
        if len(group) > 12:
            edges = sorted((min(pair(site, i, j), pair(site, j, i))-pair(site, i, i)-pair(site, j, j), i, j)
                           for i, j in combinations(group, 2) if pair_fits(i, j))
            unused, trips = set(group), []
            for saving, i, j in edges:
                if saving < 0 and i in unused and j in unused:
                    trips.append((i, j))
                    unused.difference_update((i, j))
            trips.extend((i,) for i in sorted(unused))
            return sum(pair(site, t[0], t[-1]) for t in trips), tuple(trips)
        i = group[0]
        cost, tail = match(site, group[1:])
        best = cost + pair(site, i, i), ((i,),) + tail
        for k in range(1, len(group)):
            j = group[k]
            if not pair_fits(i, j):
                continue
            cost, tail = match(site, group[1:k] + group[k+1:])
            choice = cost + min(pair(site, i, j), pair(site, j, i)), ((i, j),) + tail
            best = min(best, choice)
        return best

    @lru_cache(None)
    def layout(blocks):
        km, stops = path(depot, tuple(s for s, _ in blocks))
        estimate = k1*km + k2*sum(match(s, group)[0] for s, group in blocks)
        return estimate, stops, blocks

    @lru_cache(None)
    def fixed_layout(group):
        blocks = defaultdict(list)
        for i in group:
            blocks[orders[i].satellite].append(i)
        return layout(tuple(sorted((s, tuple(v)) for s, v in blocks.items())))

    @lru_cache(None)
    def alternatives(group):
        if not problem.free_assignment:
            return [fixed_layout(group)]
        plans = {}
        max_sites = min(len(group), len(sites))
        if len(items) >= 32:
            max_sites = min(max_sites, 3)
        for count in range(1, max_sites+1):
            for selected in combinations(sites, count):
                if perf_counter() >= ranking_stop:
                    break
                blocks = defaultdict(list)
                for i in group:
                    c = orders[i].customer
                    blocks[min(selected, key=lambda s: (dist(s, c), s))].append(i)
                key = tuple(sorted((s, tuple(v)) for s, v in blocks.items()))
                if key not in plans:
                    plans[key] = layout(key)
        return sorted(plans.values())[:10]

    @lru_cache(None)
    def van_options(site, job):
        choices = []
        for seq in (job, job[::-1]) if len(job) == 2 else (job,):
            ids = [orders[i].id for i in seq]
            lists = [[(oid, k) for oid in ids for k in ('d', 'p')]]
            if len(ids) == 2:
                a, b = ids
                for pickups in ((a, b), (b, a)):
                    lists.append([(a, 'd'), (b, 'd')] + [(x, 'p') for x in pickups])
            for actions in lists:
                route = Route('e2', site, 0, actions)
                if capacity_ok(problem, route):
                    choices.append((route_distance(problem, route), route))
        return choices

    def construct(plan, mode):
        state = State()
        available = defaultdict(lambda: p.cycle_start)
        trips = defaultdict(int)
        ready, prior = p.cycle_start, None
        assignment = {}
        for index, (_, stops, blocks) in enumerate(plan):
            if perf_counter() >= deadline:
                return
            by_site = dict(blocks)
            load = max(ready, max(orders[i].release_time or p.cycle_start for _, group in blocks for i in group))
            t, prev = load + p.e1_load_time, depot
            truck = Route('e1', depot, index % f.e1_count, [])
            returned = {}
            for s in stops:
                group = by_site[s]
                t += problem.travel(prev, s) + problem.service(s)
                prev = s
                truck.actions.extend((orders[i].id, 'd') for i in group)
                for i in group:
                    c = orders[i].customer
                    if assignment.setdefault(c, s) != s:
                        return
                clusters = defaultdict(list)
                for i in group:
                    clusters[orders[i].delivery_window[0] if mode else 0].append(i)
                jobs = [job for cluster in clusters.values() for job in match(s, tuple(cluster))[1]]
                jobs.sort(key=lambda job: (min(orders[i].delivery_window[1] for i in job),
                                           max(orders[i].delivery_window[0] for i in job)))
                returned[s] = t
                for job in jobs:
                    v = min((v for v in range(f.e2_per_sat_count) if trips[s, v] < p.e2_max_trips_per_vehicle),
                            key=lambda v: (available[s, v], trips[s, v]), default=None)
                    if v is None:
                        return
                    begin = max(t, available[s, v])
                    choices = []
                    for km, route in van_options(s, job):
                        end = _paired_trip_end(problem, route, begin)
                        if end is not None:
                            choices.append((km, end, route.actions))
                    if not choices:
                        return
                    _, end, actions = min(choices, key=lambda x: (x[1], x[0]) if mode == 2 else (x[0], x[1]))
                    state.routes['e2'].append(Route('e2', s, v, actions.copy()))
                    available[s, v] = end + p.e2_turnaround_time
                    trips[s, v] += 1
                    returned[s] = max(returned[s], end)
            for s in reversed(stops):
                t = max(t + problem.travel(prev, s), returned[s]) + problem.service(s)
                prev = s
                truck.actions.extend((orders[i].id, 'p') for i in by_site[s])
            ready = t + problem.travel(prev, depot) + p.depot_return_unload_time + max(
                p.cleaning_duration, p.e1_turnaround_time)
            if prior:
                state.reuse.append((prior, truck.actions[0][0]))
            prior = truck.actions[-1][0]
            state.routes['e1'].append(truck)
        return assignment, state

    def plans():
        def rank(plan):
            count = max(sum(demand(g) for _, g in blocks) for _, _, blocks in plan)
            cost = sum(row[0] for row in plan)
            return (count, cost) if problem.objective_mode == 'min_pool' else (cost + count*box, count)

        candidates = []
        if len(items) <= 7:
            # Partial returns can be valuable even inside one delivery window.
            # Vary order membership freely, without requiring contiguous bands.
            for count in (1, 2, 3, 4):
                for labels in product(range(count), repeat=len(items)):
                    if perf_counter() >= deadline:
                        break
                    groups = tuple(tuple(i for i in items if labels[i] == k) for k in range(count))
                    if not all(groups) or max(map(demand, groups)) > problem.pool_max:
                        continue
                    if any(max(orders[i].pickup_window[0] for i in a) >=
                           min(orders[i].delivery_window[1] for i in b) for a, b in zip(groups, groups[1:])):
                        continue
                    candidates.append(tuple(layout(((sites[0], g),)) if problem.free_assignment
                                            else fixed_layout(g) for g in groups))
        starts = sorted({o.delivery_window[0] for o in orders})
        partitions = [()]
        partitions += [(cut,) for cut in starts[1:]]
        if len(starts) >= 3:
            partitions += list(combinations(starts[1:6], 2))
        for cuts in partitions:
            if perf_counter() >= deadline:
                break
            groups = defaultdict(list)
            for i in items:
                groups[sum(orders[i].delivery_window[0] >= cut for cut in cuts)].append(i)
            # This constructor sends one truck per band. Discard only that
            # topology when no truck can carry it or a release is too late.
            if any(demand(g) > problem.pool_max
                   or demand(g)*f.container_volume > f.e1_volume_cap+1e-7
                   or sum(orders[i].goods_weight for i in g)+demand(g)*f.container_weight > f.e1_weight_cap+1e-7
                   or max(orders[i].release_time or p.cycle_start for i in g)+p.e1_load_time
                   > min(orders[i].delivery_window[1] for i in g)
                   for g in groups.values()):
                continue
            choices = [alternatives(tuple(groups[k]))[:4 if len(cuts) == 2 else 10] for k in sorted(groups)]
            candidates.extend(product(*choices))
        return sorted((rank(plan), plan) for plan in set(candidates))

    def bridge_candidates(site):
        # A van may leave with a box for the next window, stay out past the
        # first truck collection and hand both empties to a later truck.
        bands = defaultdict(list)
        for i in items:
            bands[orders[i].delivery_window[1]].append(i)
        if len(items) <= 7 or not 2 <= len(bands) <= 5 or max(map(len, bands.values())) > 12:
            return
        dates = sorted(bands)
        for a, b in zip(dates, dates[1:]):
            for left, right in product(bands[a], bands[b]):
                if not pair_fits(left, right):
                    continue
                if perf_counter() >= deadline:
                    return
                state, prior = State(), None
                free = [p.cycle_start] * f.e2_per_sat_count
                load = delayed = p.cycle_start
                for step, date in enumerate(dates):
                    local = tuple(i for i in bands[date] if i not in (left, right))
                    jobs = list(match(site, local)[1])
                    if date == a:
                        jobs.append((left, right))
                    out = [orders[i].id for job in jobs for i in job]
                    back = [orders[i].id for i in local] + ([orders[left].id, orders[right].id] if date == b else [])
                    if not out or not back:
                        break
                    truck = Route('e1', depot, step % f.e1_count,
                                  [(i, 'd') for i in out] + [(i, 'p') for i in back])
                    state.routes['e1'].append(truck)
                    if prior:
                        state.reuse.append((prior, out[0]))
                    prior = back[0]
                    ready = load + p.e1_load_time + problem.travel(depot, site) + problem.service(site)
                    complete = delayed if date == b else ready
                    for job in jobs:
                        v = min(range(len(free)), key=free.__getitem__)
                        options = [(km, finish, route.actions) for km, route in van_options(site, job)
                                   if (finish := _paired_trip_end(problem, route, max(ready, free[v]))) is not None]
                        if not options:
                            break
                        _, end, actions = min(options)
                        state.routes['e2'].append(Route('e2', site, v, actions.copy()))
                        free[v] = end + p.e2_turnaround_time
                        if job == (left, right):
                            delayed = end
                        else:
                            complete = max(complete, end)
                    else:
                        load = (complete + problem.service(site) + problem.travel(site, depot)
                                + p.depot_return_unload_time + p.cleaning_duration)
                        continue
                    break
                else:
                    yield state

    def score(v):
        return round(v['objective'], 10), v['cost'] if problem.objective_mode == 'min_pool' else v['pool']

    best, key, checked = None, None, 0
    if 7 < problem.order_count <= 30 and (problem.free_assignment or len(sites) == 1):
        anchor = dict.fromkeys((o.customer for o in orders), sites[0])
        fixed = problem.assigned(anchor)
        for state in bridge_candidates(sites[0]):
            value = evaluate(fixed, state)
            checked += 1
            if value and value['result']['feasible'] and (key is None or score(value) < key):
                best, key = (anchor, value['result']), score(value)
    for estimate, plan in plans():
        if (best and problem.order_count <= 7 and problem.objective_mode == 'total_cost'
                and estimate[0] >= best[1]['audit']['transport_cost'] + box*best[1]['container_pool_size'] - 1e-8):
            break
        for mode in (0, 1, 2):
            if perf_counter() >= deadline:
                return best, checked
            candidate = construct(plan, mode)
            if not candidate:
                continue
            assignment, state = candidate
            fixed = problem.assigned(assignment)
            value = evaluate(fixed, state)
            checked += 1
            if not value or not value['result']['feasible']:
                continue
            if key is None or score(value) < key:
                best, key = (assignment, value['result']), score(value)
            if len(plan) == 1 and (value['objective'] <= key[0] + box*value['pool'] + 1e-8):
                for trial in split_returns(fixed, state, value):
                    if perf_counter() >= deadline:
                        return best, checked
                    improved = evaluate(fixed, trial)
                    checked += 1
                    if improved and improved['result']['feasible'] and score(improved) < key:
                        best, key = (assignment, improved['result']), score(improved)
    return best, checked
