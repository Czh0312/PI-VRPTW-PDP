"""Time-ordered truck loads and clean stock for M6 ALNS initial solutions.

The construction projects vehicle availability to choose a topology. Every
candidate still goes through the regular event scheduler and inventory audit.
"""
from collections import defaultdict
from heapq import heappop, heappush
from itertools import combinations
from time import perf_counter

from models.common.cycle.assignment import input_assignment

from .consolidation import _project, _tour
from .construction import _paired_trip_end
from .evaluator import evaluate, improve_pool
from .state import Route, State, route_distance


def useful(problem):
    f = problem.fleet
    return (4 <= problem.order_count <= 100 and
            (len({o.release_time for o in problem.orders}) > 1
             or problem.total*f.container_volume > f.e1_volume_cap + 1e-7
             or sum(o.goods_weight for o in problem.orders)
             + problem.total*f.container_weight > f.e1_weight_cap + 1e-7
             or problem.order_count >= 32
             or (problem.multi_box and problem.pool_max < problem.total)))


def _batches(problem, by_window):
    """Keep distinct releases apart. Split a band only between whole orders."""
    by_time = defaultdict(list)
    for o in problem.orders:
        by_time[o.release_time or 0, o.delivery_window[0] if by_window else 0].append(o)
    waves = []
    for _, orders in sorted(by_time.items()):
        load, size = [], 0
        for o in sorted(orders, key=lambda x: (x.delivery_window[1], x.satellite, x.id)):
            if o.count > problem.pool_max:
                return []
            if size + o.count > problem.pool_max:
                waves.append(load)
                load, size = [], 0
            size += o.count
            load.append(o)
        waves.append(load)
    return waves


def _trucks(problem, orders, kind, max_sites):
    """Pack nearby sites, splitting a pickup only between whole orders."""
    f = problem.fleet
    groups = defaultdict(list)
    for o in orders:
        groups[o.satellite].append(o)
    sites = sorted(groups, key=lambda s: min(o.delivery_window[1] for o in groups[s]))
    if max_sites > 1:
        sites = _tour(problem, sites)
    loads, group, kg, vol = [], {}, 0., 0.
    for site in sites:
        rows = groups[site]
        w = sum(problem.task(o.id, kind)[1] for o in rows)
        v = sum(o.count for o in rows)*f.container_volume
        split_pickup = kind == 'p' and problem.partial_collection
        if split_pickup or w > f.e1_weight_cap+1e-7 or v > f.e1_volume_cap+1e-7:
            if kind == 'p' and not split_pickup:
                return []
            # Fill any residual payload before opening another truck load.
            for o in rows:
                _, dw, dv = problem.task(o.id, kind)
                if dw > f.e1_weight_cap+1e-7 or dv > f.e1_volume_cap+1e-7:
                    return []
                if (kg+dw > f.e1_weight_cap+1e-7 or vol+dv > f.e1_volume_cap+1e-7
                        or site not in group and len(group) >= max_sites):
                    loads.append(group)
                    group, kg, vol = {}, 0., 0.
                group.setdefault(site, []).append(o)
                kg += dw
                vol += dv
            continue
        if len(group) >= max_sites or kg+w > f.e1_weight_cap+1e-7 or vol+v > f.e1_volume_cap+1e-7:
            loads.append(group)
            group, kg, vol = {}, 0., 0.
        group[site] = rows
        kg += w
        vol += v
    if group:
        loads.append(group)
    return loads


def _jobs(problem, site, orders):
    """Pair customers by saved radial distance, respecting both van capacities."""
    dist, f = problem.distance, problem.fleet
    choices = []
    for a, b in combinations(orders, 2):
        size = a.count + b.count
        if (size*f.container_volume > f.e2_volume_cap+1e-7 or
                a.goods_weight+b.goods_weight+size*f.container_weight > f.e2_weight_cap+1e-7):
            continue
        gain = dist(a.customer, site)+dist(site, b.customer)-dist(a.customer, b.customer)
        if gain > 0:
            choices.append((-gain, a.id, b.id))
    unused = {o.id for o in orders}
    jobs = []
    for _, a, b in sorted(choices):
        if a in unused and b in unused:
            jobs.append((a, b))
            unused.difference_update((a, b))
    jobs.extend((oid,) for oid in sorted(unused))
    return sorted(jobs, key=lambda ids: min(problem.order_map[i].delivery_window[1] for i in ids))


def _vans(problem, state, site, orders, supply, vehicles, mode):
    """Schedule combined tours or short delivery/collection tours for busy sites."""
    p = problem.operating_policy
    ready = {}
    jobs = _jobs(problem, site, orders)
    separate = mode == 'separate' or (mode == 'auto' and len(jobs) > 2*len(vehicles))
    phases = ('d', 'p') if separate else ('both',)
    finish = 0
    for phase in phases:
        if phase == 'p':
            jobs.sort(key=lambda ids: min(ready[i] for i in ids))
        for ids in jobs:
            v = min((k for k, (_, used) in enumerate(vehicles) if used < p.e2_max_trips_per_vehicle),
                    key=vehicles.__getitem__, default=None)
            if v is None:
                return None
            free, used = vehicles[v]
            start = max(free, supply) if phase != 'p' else free
            options = []
            for pair in (ids, ids[::-1]) if len(ids) > 1 else (ids,):
                if separate:
                    route = Route('e2', site, v, [(i, phase) for i in pair])
                    trial = _project(problem, route, start, ready)
                    if trial:
                        end, _, starts = trial
                        options.append((end, route_distance(problem, route), route, starts))
                else:
                    actions = [[(i, k) for i in pair for k in ('d', 'p')]]
                    if len(pair) == 2:
                        for tail in (pair, pair[::-1]):
                            actions.append([(i, 'd') for i in pair] + [(i, 'p') for i in tail])
                    for seq in actions:
                        route = Route('e2', site, v, seq)
                        end = _paired_trip_end(problem, route, start)
                        if end is not None:
                            options.append((end, route_distance(problem, route), route, {}))
            if not options:
                return None
            end, _, route, starts = min(options, key=lambda x: x[:2] if mode == 'fast' else (x[1], x[0]))
            if phase == 'd':
                for oid, t in starts.items():
                    o = problem.order_map[oid]
                    ready[oid] = t + o.service_time + o.min_use_time
            state.routes['e2'].append(route)
            vehicles[v] = end+p.e2_turnaround_time, used+1
            finish = max(finish, end)
    return finish


def _build(problem, waves, max_sites, mode, returns, deadline):
    p, f, depot = problem.operating_policy, problem.fleet, problem.depot
    state = State()
    trucks = [p.cycle_start]*f.e1_count
    vans = defaultdict(lambda: [(p.cycle_start, 0)]*f.e2_per_sat_count)
    clean, washing = problem.pool_max, []
    pending, received = [], {}
    recovered = 0

    def collect(route, t, prev, groups):
        for s in groups:
            t = max(t+problem.travel(prev, s), max(received[o.id] for o in groups[s])) + problem.service(s)
            route.actions.extend((o.id, 'p') for o in groups[s])
            prev = s
        end = t + problem.travel(prev, depot) + p.depot_return_unload_time
        trucks[route.vehicle] = end + p.e1_turnaround_time
        heappush(washing, (end+p.cleaning_duration, route.actions[-1][0],
                           sum(o.count for g in groups.values() for o in g)))

    for number, wave in enumerate(waves):
        if perf_counter() >= deadline:
            return None
        loads = _trucks(problem, wave, 'd', max_sites)
        if not loads:
            return None
        loads.sort(key=lambda g: min(o.delivery_window[1] for rows in g.values() for o in rows))
        # A combined tour holds its truck until the last van is back. Use
        # separate collections if other urgent loads need the same truck.
        combine = returns == 'round' and len(loads) <= f.e1_count and (
            len({s for g in loads for s in g}) == sum(map(len, loads)))
        for groups in loads:
            # Keep the geometric tour for equal deadlines, but serve an
            # exceptional earlier closing site before its less urgent peers.
            groups = dict(sorted(groups.items(), key=lambda x: min(o.delivery_window[1] for o in x[1])))
            if perf_counter() >= deadline:
                return None
            v = min(range(len(trucks)), key=trucks.__getitem__)
            route = Route('e1', depot, v, [])
            state.routes['e1'].append(route)
            rows = [o for g in groups.values() for o in g]
            t = max(trucks[v], max(o.release_time or p.cycle_start for o in rows))
            need = sum(o.count for o in rows)
            while clean < need:
                if not washing:
                    return None
                washed, anchor, units = heappop(washing)
                clean += units
                t = max(t, washed)
                # The whole return becomes clean at the same instant.
                state.reuse.append((anchor, rows[0].id))
            clean -= need
            t += p.e1_load_time
            prev = depot
            for s, orders in groups.items():
                t += problem.travel(prev, s) + problem.service(s)
                prev = s
                route.actions.extend((o.id, 'd') for o in orders)
                finish = _vans(problem, state, s, orders, t, vans[s], mode)
                if finish is None:
                    return None
                for o in orders:
                    received[o.id] = finish
            if combine:
                collect(route, t, prev, {s: groups[s] for s in reversed(groups)})
            else:
                trucks[v] = t + problem.travel(prev, depot) + p.depot_return_unload_time + p.e1_turnaround_time
                pending.extend(rows)
        last = number == len(waves)-1
        if not pending or (returns == 'end' and not last):
            continue
        pickup = pending
        if returns == 'partial' and not last:
            # Cover only the remaining shortfall. An early complete sweep
            # can otherwise occupy both trucks through the next release.
            needed = problem.total - problem.pool_max - recovered
            available = defaultdict(list)
            for o in pending:
                available[o.satellite].append(o)
            future = defaultdict(int)
            for later in waves[number+1:]:
                for o in later:
                    future[o.satellite] += o.count
            ranked = []
            for s, block in available.items():
                units = sum(o.count for o in block)
                total = units + future[s]
                mandatory = (total*f.container_volume > f.e1_volume_cap+1e-7
                             or total*f.container_weight > f.e1_weight_cap+1e-7)
                ranked.append((not mandatory, (problem.distance(depot, s)+problem.distance(s, depot))/units,
                               max(received[o.id] for o in block), s, units))
            pickup = []
            for optional, _, _, s, units in sorted(ranked):
                if optional and needed <= 0:
                    break
                if problem.partial_collection:
                    # Leave the unused suffix for a later visit. The last
                    # wave can split a site's stock over several trucks.
                    for o in sorted(available[s],key=lambda o:(received[o.id],o.id)):
                        if needed <= 0:
                            break
                        pickup.append(o)
                        needed -= o.count
                else:
                    pickup.extend(available[s])
                    needed -= units
            if not pickup:
                continue
        tours = _trucks(problem, pickup, 'p', max_sites)
        if not tours:
            return None
        for groups in sorted(tours, key=lambda g: max(received[o.id] for rows in g.values() for o in rows)):
            v = min(range(len(trucks)), key=trucks.__getitem__)
            route = Route('e1', depot, v, [])
            state.routes['e1'].append(route)
            collect(route, trucks[v], depot, groups)
        recovered += sum(o.count for o in pickup)
        done = {o.id for o in pickup}
        pending = [o for o in pending if o.id not in done]
    return state


def consolidated_returns(problem, deadline):
    """Try fewer round trips when one site can contribute to several pickups."""
    if not problem.partial_collection or not useful(problem) or perf_counter() >= deadline:
        return
    waves = _batches(problem, True)
    if not waves:
        return
    # A narrow stop limit can force an extra truck for a nearly empty site.
    for width in range(5, min(len(problem.satellites), 8)+1):
        if perf_counter() >= deadline:
            return
        state = _build(problem, waves, width, 'fast', 'round', deadline)
        if state:
            yield state
    # Join adjacent windows only within the same release, respecting stock.
    for k in range(1, len(waves)):
        if perf_counter() >= deadline:
            return
        pair = waves[k-1]+waves[k]
        if pair[0].release_time != pair[-1].release_time or sum(o.count for o in pair) > problem.pool_max:
            continue
        state = _build(problem, waves[:k-1]+[pair]+waves[k+1:], 4, 'fast', 'round', deadline)
        if state:
            yield state


def release_states(problem, deadline):
    """Yield fixed-assignment states, interleaving alternative ways to stagger returns."""
    if not useful(problem) or perf_counter() >= deadline:
        return
    waves = _batches(problem, True)
    if not waves:
        return
    releases = _batches(problem, False)
    distinct = [waves, releases] if waves != releases else [waves]
    for mode, policy, n in [('fast', 'round', 4), ('auto', 'partial', 5),
                            ('separate', 'partial', 3), ('separate', 'each', 4),
                            ('auto', 'round', 8), ('separate', 'end', 1),
                            ('fast', 'each', 2), ('auto', 'end', 6),
                            ('separate', 'round', 3), ('fast', 'end', 3),
                            ('auto', 'each', 1), ('fast', 'partial', 2), ('separate', 'each', 2)]:
        if policy == 'end' and problem.pool_max < problem.total:
            continue
        for grouping in distinct:
            if perf_counter() >= deadline:
                return
            state = _build(problem, grouping, n, mode, policy, deadline)
            if state is not None:
                yield state


def _mappings(problem):
    home = input_assignment(problem)
    yield home
    if not problem.free_assignment:
        return
    sites = sorted(problem.satellites, key=lambda s: (problem.distance(problem.depot, s), s))
    customers = tuple(home)
    dist = problem.distance
    # Try short truck tours with enough local van fleets before consolidating
    # to one site. The price proxy is for ranking mappings only.
    seen = {tuple(home.values())}
    for size in (3, 2, 4, 1):
        ranked = []
        for tail in combinations(sites[1:], size-1):
            choice = (sites[0],) + tail
            nearest = {c: min(choice, key=lambda s: (dist(s, c), s)) for c in customers}
            key = tuple(nearest.values())
            if key in seen:
                continue
            seen.add(key)
            score = (problem.distance_cost['e1'] * sum(dist(problem.depot, s)+dist(s, problem.depot)
                                                       for s in sorted(set(key)))
                     + problem.distance_cost['e2'] * sum(dist(s, c) for c, s in nearest.items()))
            ranked.append((score, key, nearest))
        for _, _, mapping in sorted(ranked)[:3]:
            yield mapping


def release_seed(problem, deadline):
    """Within a single shared budget compare audited seeds at several assignments."""
    checked, best, score = 0, None, None
    if not useful(problem) or len(problem.satellites) > 10:
        return best, checked
    streams = []
    for mapping in _mappings(problem):
        if perf_counter() >= deadline:
            break
        fixed = problem.assigned(mapping)
        stream = release_states(fixed, deadline)
        streams.append((mapping, fixed, stream))
    while streams and perf_counter() < deadline:
        pending = []
        for mapping, fixed, stream in streams:
            if perf_counter() >= deadline:
                break
            state = next(stream, None)
            if state is None:
                continue
            pending.append((mapping, fixed, stream))
            value = evaluate(fixed, state)
            checked += 1
            if not value:
                continue
            if value['pool'] > fixed.pool_max or len(streams) <= 2:
                state, value = improve_pool(fixed, state, value, deadline, attempts=4)
            key = (round(value['objective'], 10),
                   value['cost'] if fixed.objective_mode == 'min_pool' else value['pool'])
            if value['result']['feasible'] and (score is None or key < score):
                best, score = (mapping, value['result']), key
        streams = pending
    return best, checked
