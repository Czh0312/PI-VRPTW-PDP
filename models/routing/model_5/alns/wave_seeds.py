"""Cold M5 proposals with coordinated satellite tours, cutoff times and reuse.

Only propose assignments and routes. The regular calendar projection, joint
decoder, and independent physical audit determine their feasibility and cost.
"""
from collections import defaultdict
import time

from .polish import _request_sequences
from .state import clone_joint_state


def _partitions(problem, deadline):
    """Consider demand gaps, balanced group sizes, and overlapping appointments."""
    orders = sorted(problem.orders, key=lambda o: (o.delivery_window, o.id))
    n, k = len(orders), problem.count
    if not 1 < k <= n:
        return
    gaps = sorted(range(1, n), key=lambda i: orders[i-1].delivery_window[0] - orders[i].delivery_window[0])
    choices = [sorted(gaps[:k-1]), [(j*n)//k for j in range(1, k)],
               [(j*n+k-1)//k for j in range(1, k)], [round(j*n/k) for j in range(1, k)]]
    if len(gaps) >= k:
        choices.append(sorted(gaps[:k-2] + [gaps[k-1]]))
    groups, seen = [], set()
    for cuts in choices:
        if tuple(cuts) in seen:
            continue
        seen.add(tuple(cuts))
        partition = [orders[a:b] for a,b in zip([0]+cuts, cuts+[n])]
        groups.append(partition)
        yield partition
    # Moving an early delivery need not move its eventual return batch.
    for partition in groups:
        for index, (left, right) in enumerate(zip(partition, partition[1:])):
            for i, a in enumerate(left):
                for j, b in enumerate(right):
                    if time.perf_counter() >= deadline:
                        return
                    if max(a.delivery_window[0], b.delivery_window[0]) > min(a.delivery_window[1], b.delivery_window[1]):
                        continue
                    changed = [list(group) for group in partition]
                    changed[index][i], changed[index+1][j] = b, a
                    yield changed


def _simulate(problem, site, sequence, ready):
    p, f = problem.operating_policy, problem.fleet
    w = sum(o.goods_weight + o.count*f.container_weight for o, kind in sequence if kind == 'd')
    v = sum(o.count*f.container_volume for o, kind in sequence if kind == 'd')
    if w > f.e2_weight_cap + 1e-7 or v > f.e2_volume_cap + 1e-7:
        return None
    now, previous, distance, release = ready + p.e2_dispatch_prep_time, site, 0., {}
    for o, kind in sequence:
        distance += problem.distance(previous, o.customer)
        now += problem.travel(previous, o.customer)
        if kind == 'd':
            now = max(now, o.delivery_window[0])
            if now > o.delivery_window[1]:
                return None
            release[o.id] = now + o.service_time + o.min_use_time
            w -= o.goods_weight + o.count*f.container_weight
            v -= o.count*f.container_volume
        else:
            now = max(now, o.pickup_window[0], release[o.id])
            if now > o.pickup_window[1]:
                return None
            w += o.count*f.container_weight
            v += o.count*f.container_volume
            if w > f.e2_weight_cap + 1e-7 or v > f.e2_volume_cap + 1e-7:
                return None
        previous, now = o.customer, now + o.service_time
    finish = now + problem.travel(previous, site) + p.e2_return_unload_time
    if finish + p.e2_turnaround_time > p.cycle_end:
        return None
    return distance + problem.distance(previous, site), finish


def _pack(problem, site, orders, ready, reverse, deadline, return_by=None):
    """Insert delivery and pickup together, allowing intervening tasks."""
    routes = []
    for order in sorted(orders, key=lambda o: (o.delivery_window[1], o.id), reverse=reverse):
        best = None
        single = _simulate(problem, site, [(order, 'd'), (order, 'p')], ready)
        for index in range(len(routes)+1):
            old, sequence, prior_end = routes[index] if index < len(routes) else (0., [], None)
            keep_early = (return_by is not None and prior_end is not None
                          and (prior_end <= return_by or (single and single[1] <= return_by)))
            for a in range(len(sequence)+1):
                if time.perf_counter() >= deadline:
                    return None
                with_d = sequence[:a] + [(order, 'd')] + sequence[a:]
                for b in range(a+1, len(with_d)+1):
                    trial = with_d[:b] + [(order, 'p')] + with_d[b:]
                    cost = _simulate(problem, site, trial, ready)
                    if cost and not (keep_early and cost[1] > return_by):
                        key = (cost[0]-old, cost[1], index)
                        if best is None or key < best[0]:
                            best = key, index, cost[0], trial
        if best is None:
            return None
        key, index, distance, trial = best
        routes[index:index+1] = [(distance, trial, key[1])]
    # Polish the local route before placing its cutoff. A shorter route
    # can finish later, and would be rejected after the calendar is fixed.
    polished = []
    for distance, sequence, end in routes:
        keys = [(o.id, kind) for o, kind in sequence]
        best = distance, end
        for alternate in _request_sequences(keys, deadline):
            trial = [(problem.order_map[oid], kind) for oid, kind in alternate]
            cost = _simulate(problem, site, trial, ready)
            if cost is None or cost >= best:
                continue
            if return_by is not None and end <= return_by < cost[1]:
                continue
            best, sequence = cost, trial
        polished.append(sequence)
    return _improve_tours(problem, site, polished, ready, return_by, deadline)


def _improve_tours(problem, site, tours, ready, return_by, deadline):
    """Reinsert a paired request or exchange two requests before fixing the cutoff."""
    # Only the two affected routes need to be simulated. Use the returned
    # box count as a guard against missing an early replenishment.
    def metrics(sequence):
        if not sequence:
            return 0., 0
        decoded = _simulate(problem, site, sequence, ready)
        if decoded is None:
            return None
        early = return_by is not None and decoded[1] <= return_by
        return decoded[0], sum(o.count for o, k in sequence if k == 'p') if early else 0

    for _ in range(2):
        baseline = [metrics(seq) for seq in tours]
        best_gain, best = 1e-8, None
        for i, source in enumerate(tours):
            if time.perf_counter() >= deadline:
                return tours
            # A long use interval can enclose several short customer visits.
            # Try both directions without changing the set of loaded orders.
            visits = [o for o, kind in source if kind == 'd']
            if len(visits) >= 3:
                for anchor in visits:
                    if time.perf_counter() >= deadline:
                        return tours
                    others = [o for o in visits if o.id != anchor.id]
                    for middle in (others, reversed(others)):
                        trial = [(anchor, 'd')]
                        trial.extend((o, k) for o in middle for k in ('d', 'p'))
                        trial.append((anchor, 'p'))
                        value = metrics(trial)
                        if value and value[1] >= baseline[i][1] and baseline[i][0] - value[0] > best_gain:
                            best_gain = baseline[i][0] - value[0]
                            best = {i: trial}
            for order, kind in source:
                if kind != 'd':
                    continue
                left = [task for task in source if task[0].id != order.id]
                remaining = metrics(left)
                for j, target in enumerate(tours):
                    if time.perf_counter() >= deadline:
                        return tours
                    if i < j:
                        for other, op in target:
                            if op != 'd':
                                continue
                            a = [(other if o.id == order.id else o,k) for o,k in source]
                            b = [(order if o.id == other.id else o,k) for o,k in target]
                            ma, mb = metrics(a), metrics(b)
                            if ma and mb and ma[1]+mb[1] >= baseline[i][1]+baseline[j][1]:
                                gain = baseline[i][0]+baseline[j][0]-ma[0]-mb[0]
                                if gain > best_gain:
                                    best_gain, best = gain, {i:a, j:b}
                    if i == j:
                        destinations = [left]
                        cost, early = baseline[i]
                    elif remaining is not None:
                        destinations = [target]
                        if not left:
                            tasks = [(o.id,k) for o,k in target]
                            destinations.extend([(problem.order_map[oid],k) for oid,k in seq]
                                                for seq in _request_sequences(tasks, deadline))
                        cost = baseline[i][0]+baseline[j][0]-remaining[0]
                        early = baseline[i][1]+baseline[j][1]-remaining[1]
                    else:
                        continue
                    for seq in destinations:
                        for u in range(len(seq)+1):
                            if time.perf_counter() >= deadline:
                                return tours
                            with_d = seq[:u] + [(order,'d')] + seq[u:]
                            for v in range(u+1, len(with_d)+1):
                                trial = with_d[:v] + [(order,'p')] + with_d[v:]
                                value = metrics(trial)
                                if value and value[1] >= early and cost-value[0] > best_gain:
                                    best_gain = cost-value[0]
                                    best = {j:trial} if i == j else {i:left, j:trial}
        if best is None:
            break
        tours = [best.get(i, seq) for i, seq in enumerate(tours) if best.get(i, seq)]
    return tours


def _proposal(problem, groups, reverse, deadline, protect, cache):
    p, f, depot = problem.operating_policy, problem.fleet, problem.depot
    phase = problem.minimum_phase_ticks
    step = problem.calendar_decision_step

    def allowed_at_or_after(tick):
        # Never round the planned collection down past the van's return.
        return -(-tick // step) * step

    by_site, paths, latest = [], [], []
    for group in groups:
        local = defaultdict(list)
        for order in group:
            local[order.satellite].append(order)
        path = sorted(local, key=lambda s: (problem.distance(depot, s), s))
        offset, previous, limit = p.e1_load_time, depot, p.cycle_end
        for s in path:
            offset += problem.travel(previous, s) + problem.service(s)
            previous = s
            for order in local[s]:
                limit = min(limit, order.delivery_window[1] - offset
                            - p.e2_dispatch_prep_time - problem.travel(s, order.customer))
        by_site.append(local)
        paths.append(path)
        latest.append(limit)

    initial = p.cycle_start
    if problem.parent.no_work_window:
        initial = max(initial, max(o.release_time for o in groups[0]))
    bounds, assignment = [allowed_at_or_after(initial)], {}
    state = dict(deliveries={}, pickup_order={}, pickup_vehicle={}, cutoffs={}, e2=[])
    available = defaultdict(lambda: p.cycle_start)
    visits = defaultdict(int)
    pending = []
    for i, batch in enumerate(p.batches):
        bid, start = batch.id, bounds[-1]
        if start > latest[i] or time.perf_counter() >= deadline:
            return None
        path = paths[i]
        truck = i % f.e1_count
        state['deliveries'][bid] = [path if k == truck else [] for k in range(f.e1_count)]
        state['pickup_vehicle'][bid] = dict.fromkeys(problem.satellites, truck)
        state['pickup_order'][bid] = path[::-1] + [s for s in problem.satellites if s not in path]
        t, previous = start + p.e1_load_time, depot
        for s in path:
            t += problem.travel(previous, s) + problem.service(s)
            previous = s
            local = by_site[i][s]
            for order in local:
                assignment[order.id] = bid
            return_by = None
            if protect and i+1 < len(groups):
                return_by = (latest[i+1] - problem.service(s) - problem.travel(s, depot)
                             - p.depot_return_unload_time - p.cleaning_duration)
            key = s, tuple(sorted(o.id for o in local)), t, reverse, return_by
            if key not in cache:
                cache[key] = _pack(problem, s, local, t, reverse, deadline, return_by)
            tours = cache[key]
            if not tours:
                return None
            for tour in sorted(tours, key=lambda seq: min(o.delivery_window[1] for o,k in seq if k=='d')):
                eligible = [v for v in range(f.e2_per_sat_count) if visits[s,v] < p.e2_max_trips_per_vehicle]
                if not eligible:
                    return None
                van = min(eligible, key=lambda v:(available[s,v], visits[s,v], v))
                decoded = _simulate(problem, s, tour, max(t, available[s,van]))
                if not decoded:
                    return None
                visits[s,van] += 1
                available[s,van] = decoded[1] + p.e2_turnaround_time
                pending.append((decoded[1], s))
                state['e2'].append(dict(satellite=s, vehicle=van, tasks=[(o.id,k) for o,k in tour]))

        # A late van may miss this collection. Carry its empties to the next
        # cutoff instead of forcing a complete return in the delivery batch.
        last = i+1 == len(groups)
        due = p.cycle_end if last else latest[i+1]
        for end in sorted({end for end, _ in pending}, reverse=True):
            cutoff = allowed_at_or_after(max(end, t, start + phase))
            stops = {s for when,s in pending if when <= cutoff}
            arrival, node = cutoff, previous
            for s in state['pickup_order'][bid]:
                if s in stops:
                    arrival += problem.travel(node, s) + problem.service(s)
                    node = s
            returned = arrival + problem.travel(node, depot) + p.depot_return_unload_time
            reset = returned + max(p.cleaning_duration, p.e1_turnaround_time)
            following = max(cutoff+phase, reset)
            if not last:
                following = allowed_at_or_after(max(following, max(o.release_time for o in groups[i+1])))
            if following <= due:
                break
        else:
            return None
        state['cutoffs'][bid] = cutoff
        pending = [(when,s) for when,s in pending if when > cutoff]
        bounds.append(p.cycle_end if last else following)
    if pending:
        return None
    try:
        bounds = problem.parent.proposed_boundaries(problem.count, bounds)
    except ValueError:
        return None
    return bounds, assignment, state


def _later_returns(problem, assignment, state, deadline):
    """A deliberate van wait can avoid an extra satellite stop on the first truck."""
    for b in problem.operating_policy.batches[:-1]:
        sites = {o.satellite for o in problem.orders if assignment[o.id] == b.id}
        if len(sites) < 2:
            continue
        for site in sorted(sites):
            if time.perf_counter() >= deadline:
                return
            held = clone_joint_state(state)
            for route in held['e2']:
                oid, _ = route['tasks'][0]
                if route['satellite'] == site and assignment[oid] == b.id:
                    route['return_after'] = state['cutoffs'][b.id] + 1
            yield held


def _separate_returns(problem, deadline):
    """For paid work, release the truck and vans during long customer use times."""
    p, f, depot = problem.operating_policy, problem.fleet, problem.depot
    if f.e1_count < 2 or not problem.orders or time.perf_counter() >= deadline:
        return
    bid = p.batches[0].id
    local = defaultdict(list)
    for order in problem.orders:
        local[order.satellite].append(order)
    # Build a short truck tour by inserting remote sites first. Reverse it
    # as another proposal if a supply deadline might be tight.
    path = [depot, depot]
    for site in sorted(local, key=lambda s: (-problem.distance(depot, s), s)):
        if time.perf_counter() >= deadline:
            return

        def detour(j):
            a, b = path[j-1], path[j]
            return problem.distance(a, site) + problem.distance(site, b) - problem.distance(a, b)

        path.insert(min(range(1, len(path)), key=detour), site)
    assignment = dict.fromkeys((o.id for o in problem.orders), bid)
    start = max(p.cycle_start, max(o.release_time for o in problem.orders))
    step = problem.calendar_decision_step
    start = -(-start // step) * step
    try:
        bounds = problem.parent.proposed_boundaries(1, [start, p.cycle_end])
    except ValueError:
        return
    tasks = {}
    for site, orders in local.items():
        tasks[site] = sorted((window[0], kind, window[1], order.id)
                             for order in orders
                             for kind, window in (('d', order.delivery_window), ('p', order.pickup_window)))
    seen = set()
    for tour in (path[1:-1], path[-2:0:-1]):
        pickup = tour[::-1]
        transit = sum(problem.travel(a, b) for a, b in zip([depot]+pickup, pickup+[depot]))
        reserve = (transit + sum(problem.service(s) for s in pickup) + p.depot_return_unload_time
                   + max(p.cleaning_duration, p.e1_turnaround_time))
        cutoff = (bounds[-1] - reserve) // step * step
        for combine, vans in ((False, 1), (True, 1), (True, 2), (False, 2)):
            if time.perf_counter() >= deadline:
                return
            trips = []
            for site, visits in tasks.items():
                groups, previous_due = [], None
                for lo, kind, hi, oid in visits:
                    # Adjacent requests of the same kind can share a trip
                    # when their windows overlap. Recheck capacity on decode.
                    if (combine and groups and len(groups[-1]) == 1
                            and groups[-1][0][1] == kind and lo <= previous_due):
                        groups[-1].append((oid, kind))
                    else:
                        groups.append([(oid, kind)])
                    previous_due = hi
                for i, group in enumerate(groups):
                    v = i % min(vans, f.e2_per_sat_count)
                    trips.append(dict(satellite=site, vehicle=v, tasks=group))
            key = tuple(tour), tuple((r['vehicle'], tuple(r['tasks'])) for r in trips)
            if key in seen:
                continue
            seen.add(key)
            yield bounds, assignment, dict(
                deliveries={bid: [tour] + [[] for _ in range(f.e1_count-1)]},
                pickup_order={bid: pickup + [s for s in problem.satellites if s not in local]},
                pickup_vehicle={bid: dict.fromkeys(problem.satellites, 1)},
                cutoffs={bid: cutoff}, e2=trips)


def wave_seeds(problem, deadline):
    if problem.count == 1:
        if problem.parent.no_work_window and problem.cost_profile.rates['e2_work_cost_per_minute'] > 0:
            yield from _separate_returns(problem, deadline)
        return
    seen, cache = set(), {}
    for groups in _partitions(problem, deadline):
        for reverse, protect in ((False, True), (True, True), (False, False), (True, False)):
            if time.perf_counter() >= deadline:
                return
            proposal = _proposal(problem, groups, reverse, deadline, protect, cache)
            if proposal is not None:
                bounds, assignment, state = proposal
                key = (bounds, tuple(sorted(assignment.items())), tuple(state['cutoffs'].values()),
                       tuple((r['vehicle'], tuple(r['tasks'])) for r in state['e2']))
                if key not in seen:
                    seen.add(key)
                    yield proposal
                    for held in _later_returns(problem, assignment, state, deadline):
                        yield bounds, assignment, held
