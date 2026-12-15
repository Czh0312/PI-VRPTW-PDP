"""Optional path formulations alongside the full, unrestricted arc model.

Time segments finish with clean boxes and available vehicles. A separate
branch in paid_routes uses one independent schedule per satellite between
two common truck legs. The branches share only their source.
"""
from collections import defaultdict
from dataclasses import dataclass
from itertools import permutations
from math import ceil, fsum, inf
from time import perf_counter


@dataclass
class Segment:
    trucks: list
    vans: list
    ready: int
    distances: tuple
    boxes: int
    new_vehicles: tuple = (0, 0)


def _groups(orders):
    groups, end = [], -1
    for o in sorted(orders, key=lambda o: (o.delivery_window, o.id)):
        if not groups or (o.delivery_window[0] >= end and o.delivery_window[0] > groups[-1][0].delivery_window[0]):
            groups.append([])
        groups[-1].append(o)
        end = max(end, o.delivery_window[1])
    return groups


def _fits(problem, layer, orders):
    f = problem.fleet
    return (len(orders) * f.container_volume <= getattr(f, layer + '_volume_cap') + 1e-8
            and fsum(o.goods_weight + f.container_weight for o in orders)
            <= getattr(f, layer + '_weight_cap') + 1e-8)


def _trip(problem, base, start, events, end, vehicle, layer):
    p = problem.operating_policy
    prep = p.e1_load_time if layer == 'e1' else p.e2_dispatch_prep_time
    return dict(vehicle_id=vehicle, loading_start=start, departure=start + prep,
                return_complete=end, events=events,
                **({'satellite_id': base} if layer == 'e2' else {}))


def _van(problem, site, begin, orders, vehicle):
    """All deliveries precede all collections, so departure is the capacity peak."""
    if not _fits(problem, 'e2', orders):
        return None
    p = problem.operating_policy
    now, at = begin + p.e2_dispatch_prep_time, site
    visits, available = [], {}
    km = 0.
    for kind in ('d', 'p'):
        for o in orders:
            window = o.delivery_window if kind == 'd' else o.pickup_window
            now = max(now + problem.travel(at, o.customer), window[0], available.get(o.id, 0))
            if now > window[1]:
                return None
            km += problem.distance(at, o.customer)
            at = o.customer
            visits.append(dict(order_id=o.id, kind=kind, start=now))
            now += o.service_time
            if kind == 'd':
                available[o.id] = now + o.min_use_time
    end = now + problem.travel(at, site) + p.e2_return_unload_time
    # Keep all appointments and remove paid waiting before the first stop.
    begin = visits[0]['start'] - problem.travel(site, orders[0].customer) - p.e2_dispatch_prep_time
    return _trip(problem, site, begin, visits, end, vehicle, 'e2'), km + problem.distance(at, site)


def _pack(problem, site, begin, orders, width):
    # Each local vehicle runs at most once during this segment.
    trips, km, i = [], 0., 0
    while i < len(orders):
        if len(trips) >= problem.fleet.e2_per_sat_count:
            return None
        for count in range(min(len(orders)-i, width), 0, -1):
            result = _van(problem, site, begin, orders[i:i+count], len(trips))
            if result is not None:
                trip, distance = result
                trips.append(trip)
                km += distance
                i += count
                break
        else:
            return None
    return trips, km, max(t['return_complete'] for t in trips)


def _sequences(problem, site, orders):
    pending = set(o.id for o in orders)
    sweep, at = [], site
    while pending:
        oid = min(pending, key=lambda k: (problem.distance(at, problem.order_map[k].customer), k))
        pending.remove(oid)
        o = problem.order_map[oid]
        at = o.customer
        sweep.append(o)
    return (sweep, sorted(orders, key=lambda o: (o.delivery_window[1], o.pickup_window[1], o.id)))


def _orders_of_sites(problem, sites):
    if len(sites) <= 4:
        yield from permutations(sorted(sites))
        return
    # Large satellite sets use directed nearest-neighbour sweeps, not n! orders.
    seen = set()
    for first in sorted(sites):
        path = [first]
        todo = set(sites) - {first}
        while todo:
            nxt = min(todo, key=lambda s: (problem.travel(path[-1], s), s))
            path.append(nxt)
            todo.remove(nxt)
        for seq in (tuple(path), tuple(reversed(path))):
            if seq not in seen:
                seen.add(seq)
                yield seq


def _paths(problem, sites):
    for path in _orders_of_sites(problem, sites):
        yield (path,)
        if problem.fleet.e1_count > 1:
            for i in range(1, len(path)):
                if len(sites) > 4 or path[0] < path[i]:
                    yield path[:i], path[i:]


def _frontier(options, limit):
    # Retain quick returns as well as cheap trips for subsequent flow decisions.
    best, lowest = [], float('inf')
    for finish, cost, item in sorted(options, key=lambda x: x[:2]):
        if cost < lowest - 1e-8:
            best.append(item)
            lowest = cost
    if len(best) <= limit:
        return best
    return [best[i*(len(best)-1)//(limit-1)] for i in range(limit)]


def _layouts(problem, by_site, begin, deadline):
    """Screen layouts using the direct trip to each customer as a timing estimate."""
    p, depot = problem.operating_policy, problem.depot
    estimates, paths = {}, {}

    def path_data(path):
        if path in paths:
            return paths[path]
        paths[path] = None
        if not _fits(problem, 'e1', [o for site in path for o in by_site[site]]):
            return None
        at, now, km = depot, begin + p.e1_load_time, 0.
        release = {}
        for site in path:
            now += problem.travel(at, site) + problem.service(site)
            km += problem.distance(at, site)
            at = site
            key = site, now
            if key not in estimates:
                estimates[key] = None
                direct = [_van(problem, site, now, [o], 0) for o in by_site[site]]
                if all(direct):
                    estimates[key] = max(v[0]['return_complete'] for v in direct)
            if estimates[key] is None:
                return None
            release[site] = estimates[key]
        for site in reversed(path):
            now = max(now + problem.travel(at, site), release[site]) + problem.service(site)
            km += problem.distance(at, site)
            at = site
        paths[path] = (now + problem.travel(at, depot), km + problem.distance(at, depot))
        return paths[path]

    options = []
    for layout in _paths(problem, by_site):
        if perf_counter() >= deadline:
            return []
        profiles = [path_data(path) for path in layout]
        if all(profiles):
            options.append((max(t for t, _ in profiles), sum(km for _, km in profiles), layout))
    return _frontier(options, 6)

def _retime(problem, trucks, vans):
    """Keep the issue event simultaneous, and preserve every handoff and pickup."""
    p = problem.operating_policy
    supply_by = {}
    for trip in vans:
        site = trip['satellite_id']
        supply_by[site] = min(supply_by.get(site, p.cycle_end), trip['loading_start'])
    latest = p.cycle_end
    for truck in trucks:
        events = truck['events']
        mid = len(events)//2
        following = events[mid]
        for visit in reversed(events[:mid]):
            site = visit['site_id']
            reach = following['start'] - problem.travel(site, following['site_id'])
            visit['start'] = min(reach, supply_by[site]) - problem.service(site)
            following = visit
        first = events[0]
        latest = min(latest, first['start'] - problem.travel(problem.depot, first['site_id']))
    for truck in trucks:
        truck.update(departure=latest, loading_start=latest - p.e1_load_time)


def _segment(problem, by_site, begin, layout, menus, slack):
    p, depot = problem.operating_policy, problem.depot
    trucks, vans = [], []
    dist1 = dist2 = 0.
    ready = begin
    for vehicle, path in enumerate(layout):
        at, now, events, menu = depot, begin + p.e1_load_time, [], {}
        for kind, sites in (('d', path), ('p', reversed(path))):
            for site in sites:
                dist1 += problem.distance(at, site)
                now += problem.travel(at, site)
                if kind == 'p':
                    # While the truck waits at another satellite, a van may make
                    # a cheaper, longer trip without delaying this collection.
                    choices = menu[site]
                    due = max(now, min(v[2] for v in choices) + slack)
                    trips, km, back = min((v for v in choices if v[2] <= due),
                                          key=lambda v: (v[1], len(v[0]), v[2]))
                    vans.extend(trips)
                    dist2 += km
                    ready = max(ready, back + p.e2_turnaround_time)
                    now = max(now, back)
                at = site
                orders = by_site[site]
                events.append(dict(site_id=site, kind=kind, start=now, quantity=len(orders),
                                   order_ids=[o.id for o in orders]))
                now += problem.service(site)
                if kind == 'd':
                    menu[site] = menus(site, now)
                    if not menu[site]:
                        return None
        dist1 += problem.distance(at, depot)
        end = now + problem.travel(at, depot) + p.depot_return_unload_time
        ready = max(ready, end + max(p.cleaning_duration, p.e1_turnaround_time))
        trucks.append(_trip(problem, depot, begin, events, end, vehicle, 'e1'))
    if ready <= p.cycle_end:
        if problem.cost_profile.rates['e1_work_cost_per_minute']:
            _retime(problem, trucks, vans)
        return Segment(trucks, vans, ready, (dist1, dist2), sum(map(len, by_site.values())))


def _segments(problem, orders, begin, deadline):
    by_site = defaultdict(list)
    for o in orders:
        by_site[o.satellite].append(o)
        begin = max(begin, o.release_time or 0)
    sequences = {s: _sequences(problem, s, group) for s, group in by_site.items()}
    cache, candidates = {}, []

    def menus(site, begin):
        key = site, begin
        if key not in cache:
            choices = []
            for seq, width in ((0, 1), (0, 2), (0, 3), (0, 5), (1, 2), (1, 4)):
                trips = _pack(problem, site, begin, sequences[site][seq], width)
                if trips:
                    choices.append(trips)
            cache[key] = choices
        return cache[key]

    p = problem.operating_policy
    for layout in _layouts(problem, by_site, begin, deadline):
        for slack in (0, p.ticks(10), p.ticks(20), p.ticks(35), p.ticks(60), p.cycle_end):
            if perf_counter() >= deadline:
                return []
            item = _segment(problem, by_site, begin, layout, menus, slack)
            if item:
                estimate = _cost(problem, item, 0)[1]
                candidates.append((item.ready, estimate, item))
    return _frontier(candidates, 6)


def _graph(problem, deadline):
    groups = _groups(problem.orders)
    p = problem.operating_policy
    n = len(groups)
    if not 2 <= n <= min(10, problem.e1_max_trips, p.e2_max_trips_per_vehicle):
        return []
    if len({o.satellite for o in problem.orders}) > 10 or max(map(len, groups)) > problem.pool_max:
        return []
    # Trip indices are reused after the previous segment has fully reset.
    # Carry forward the identities already charged for this operating day.
    charge_vehicles = any(problem.cost_profile.rates[k+'_vehicle_cost_per_cycle'] for k in ('e1', 'e2'))
    source = (0, p.cycle_start, 0, ())
    front = [set() for _ in range(n+1)]
    front[0].add(source)
    prefix = {source: 0.}
    arcs = []
    for i in range(n):
        choices = _frontier([(v[1], prefix[v], v) for v in sorted(front[i])], 6)
        if front[i]:
            cheapest = min(front[i], key=lambda v: (v[2], prefix[v], v[1], v[3]))
            if cheapest not in choices:
                choices.append(cheapest)
        for node in choices:
            _, t, peak, vehicles = node
            for j in range(i+1, min(i+2, n)+1):
                if i == 0 and j == n:
                    continue
                orders = [o for group in groups[i:j] for o in group]
                if len(orders) > problem.pool_max:
                    continue
                for segment in _segments(problem, orders, t, deadline):
                    billed = vehicles
                    if charge_vehicles:
                        used = {('e1', problem.depot, trip['vehicle_id']) for trip in segment.trucks}
                        used.update(('e2', trip['satellite_id'], trip['vehicle_id']) for trip in segment.vans)
                        new = used.difference(vehicles)
                        segment.new_vehicles = tuple(sum(a[0] == k for a in new) for k in ('e1','e2'))
                        billed = tuple(sorted(used.union(vehicles)))
                    to = j, segment.ready, max(peak, len(orders)), billed
                    front[j].add(to)
                    prefix[to] = min(prefix.get(to, float('inf')),
                                     prefix[node] + _cost(problem, segment, to[2]-peak)[1])
                    arcs.append((node, to, segment))
                if perf_counter() >= deadline:
                    return []
    # Prune unreachable ends in this auxiliary network only.
    live = set(front[n])
    kept = []
    for src, dst, data in reversed(arcs):
        if dst in live:
            live.add(src)
            kept.append((src, dst, data))
    return kept[::-1]


def _cost(problem, segment, extra_pool):
    p = problem.operating_policy
    layers = dict(e1=segment.trucks, e2=segment.vans)
    parts = problem.cost_profile.period_components(
        distances=dict(zip(layers, segment.distances)),
        working_minutes={k: p.minutes(sum(t['return_complete'] - t['loading_start'] for t in trips))
                         for k, trips in layers.items()},
        vehicles=dict(zip(layers, segment.new_vehicles)), trips={k: len(v) for k, v in layers.items()},
        pool=extra_pool, issued=0, returned=0)
    transport = parts['e1_distance'] + parts['e2_distance']
    return transport, problem.objective(transport, extra_pool, sum(parts.values()))


def _operation_floor(problem):
    """Minimum work, trips and paid vehicles, excluding distance and pool fees."""
    from .mileage import _mileage, _profile
    rates = problem.cost_profile.rates
    by_site = defaultdict(list)
    for order in problem.orders:
        by_site[order.satellite].append(order)
    p, f = problem.operating_policy, problem.fleet

    def charge(layer, home, orders, handling, prep, unload, cap):
        work = rates[layer + '_work_cost_per_minute']
        fixed = rates[layer + '_vehicle_cost_per_cycle']
        trip = rates[layer + '_trip_cost']
        if not (work or fixed or trip):
            return 0.
        # Covering the delivery load alone already requires this many departures.
        n = len(orders)
        trips = (n + problem.pool_max - 1) // problem.pool_max
        weight = fsum(o.goods_weight + f.container_weight for o in orders)
        for amount, capacity in ((weight, getattr(f, layer + '_weight_cap')),
                                 (n * f.container_volume, getattr(f, layer + '_volume_cap'))):
            if capacity > 0:
                trips = max(trips, ceil((amount - n*1e-7) / capacity))
        vehicles = (trips + cap - 1) // cap
        travel = _mileage(_profile(problem, home, orders, layer, metric=problem.travel), problem.pool_max)
        ticks = handling + travel + trips * (prep + unload)
        return work * p.minutes(ticks) + fixed * vehicles + trip * trips

    # Each active satellite has a delivery AND a collection. Customers are
    # handled separately per order, even if two orders share a location.
    truck = charge('e1', problem.depot, problem.orders,
                   2*sum(problem.service(s) for s in by_site), p.e1_load_time,
                   p.depot_return_unload_time, problem.e1_max_trips)
    vans = fsum(charge('e2', s, orders, 2*sum(o.service_time for o in orders),
                       p.e2_dispatch_prep_time, p.e2_return_unload_time, p.e2_max_trips_per_vehicle)
                for s, orders in by_site.items())
    return max(0., (truck + vans) * (1. - 1e-9))


def _activate(model, active):
    """Scale all rhs and finite bounds by the binary flow on the free arc.

    At one the original model is intact. At zero every original variable
    vanishes. Variables without explicit upper bounds are totals defined by
    equalities in terms of bounded variables. No additional big-M is used.
    """
    index, = active.terms
    for i, (terms, lo, hi) in enumerate(model.rows):
        if i % 2048 == 0:
            model.budget()
        if lo != -inf and hi != inf and lo != hi:
            raise ValueError('Split ranged rows before scaling the arc model')
        rhs = hi if hi != inf else lo
        if rhs:
            row = terms.copy()
            row[index] = -rhs
            model.rows[i] = (row, -inf if lo == -inf else 0., inf if hi == inf else 0.)
    for i, (name, lo, hi, integer) in enumerate(model.variables[:index]):
        if i % 2048 == 0:
            model.budget()
        if lo:
            model.variables[i] = name, 0., hi, integer
            model.rows.append(({i: 1., index: -lo}, 0., inf))
        if hi < inf:
            model.rows.append(({i: 1., index: -hi}, -inf, 0.))


def add_segments(model, ctx, deadline, *, paid_routes=True, work_bounds=True):
    problem = ctx['problem']
    priced = (problem.objective_mode == 'total_cost' and
              problem.cost_profile.rates['e2_work_cost_per_minute'] > 0)
    local = []
    patterns = {} if paid_routes and priced else None
    bound = None
    if work_bounds and priced:
        from .work_bounds import service_bound
        # Reserve time for constructing the feasible columns.
        now = perf_counter()
        until = now + .55 * (deadline-now) if paid_routes else deadline
        bound = service_bound(problem, ctx['physical_bounds'], until, patterns)
        if bound is not None:
            ctx['work_bound'] = bound
            ctx['reuse_total_floor'] = model.objective.constant + bound['with_reuse']
    if paid_routes and priced:
        from .paid_routes import local_network
        local = local_network(problem, deadline, patterns)
    graph = local + _graph(problem, deadline)
    if not graph:
        if bound is not None:
            ctx['common_floor'] = model.objective.constant + bound['total']
            model.ge(model.objective, ctx['common_floor'])
        return
    # Filtering can discard an entire branch at its first arc while
    # retaining its interior arcs. Never promote such an interior node
    # to the source, even when the first surviving row starts there.
    source = graph[0][0]
    ctx['local_columns'] = 0
    limits = ctx['mileage_bounds']
    lower = 0.
    if problem.objective_mode == 'min_pool':
        lower = ctx['physical_bounds']['pool_lower_bound']
    elif limits:
        lower = limits['e2_distance'] * problem.distance_cost['e2']
        lower += (limits['truck_and_pool'] if problem.objective_mode == 'total_cost'
                  else limits['e1_distance'] * problem.distance_cost['e1'])
    if problem.objective_mode == 'total_cost':
        ctx['operation_floor'] = _operation_floor(problem)
        lower += ctx['operation_floor']
        if bound is not None:
            lower = max(lower, bound['total'])
    # Backward prices in this DAG apply to the optional columns only. They
    # are not a dual bound on the unrestricted routing problem.
    remaining = {}
    for src, dst, data in reversed(graph):
        charge = _cost(problem, data, dst[2]-src[2])[1]
        remaining[src] = min(remaining.get(src, float('inf')), charge + remaining.get(dst, 0.))
    lower = max(0., min(lower, remaining[source]))
    # Only the extra columns use this cost screen. All arc decisions remain available.
    if problem.transport_budget is None:
        graph = [(s, t, d) for s, t, d in graph if _cost(problem, d, t[2]-s[2])[1] +
                 remaining.get(t, 0.) <= 1.04*remaining[s] + 1e-7]
    # Potential differences telescope along any path. Its source price
    # is the common physical lower bound, its sink price is zero. The
    # fixed charge per order is already in the original objective constant.
    remaining[source] = lower
    free = model.var('use_individual_arcs')
    _activate(model, free)
    incoming, outgoing = defaultdict(list), defaultdict(list)
    chosen, pool, distance, cost = [], 0, 0, 0
    for i, (src, dst, data) in enumerate(graph):
        if src != source and src not in incoming:
            continue
        x = model.var(f'segment_{i}')
        if dst[0] == 'site':
            ctx['local_columns'] += 1
            if src == source:
                ctx['local_flow'] = x
        incoming[dst].append(x)
        outgoing[src].append(x)
        increase = dst[2] - src[2]
        travel, amount = _cost(problem, data, increase)
        distance += travel*x
        cost += (amount + remaining.get(dst, 0.) - remaining[src])*x
        pool += increase*x
        chosen.append((x, data))
    model.eq(free + sum(outgoing[source]), 1)
    for v in outgoing:
        if v in incoming:
            model.eq(sum(outgoing[v]), sum(incoming[v]))
    if problem.transport_budget is not None:
        model.le(distance, problem.transport_budget*(1-free))
    fixed = model.objective.constant
    residual = model.var('excess_cost', 0, float('inf'), False)
    model.eq(residual, model.objective - fixed - lower*free)
    model.objective = cost + residual + fixed + lower
    ctx['common_floor'] = fixed + lower
    ctx['pool'] += pool
    ctx['transport_cost'] += distance
    ctx['segment_network'] = (free, chosen)


def unpack(result, chosen, x):
    for var, data in chosen:
        if var.value(x) > .5:
            for k, trips in (('e1', data.trucks), ('e2', data.vans)):
                target = result[k + '_trips']
                for trip in trips:
                    target.append(dict(trip, trip_id=f'{k}_segment_{len(target)}'))
    return result
