"""Optional local delivery and collection paths with waiting at the home base."""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import permutations
from time import perf_counter

from .work_bounds import _tour, _two_boxes


def _truck(problem, by_site, route, begin, kind):
    p = problem.operating_policy
    prep = p.e1_load_time if kind == 'd' else 0
    now, at = begin + prep, problem.depot
    km, visits = 0., []
    for s in route:
        now += problem.travel(at, s)
        ids = [o.id for o in by_site[s]]
        visits.append(dict(site_id=s, order_ids=ids, quantity=len(ids), kind=kind, start=now))
        now += problem.service(s)
        km += problem.distance(at, s)
        at = s
    end = now + problem.travel(at, problem.depot) + p.depot_return_unload_time
    trip = dict(vehicle_id=0, loading_start=begin, departure=begin + prep,
                return_complete=end, events=visits)
    return trip, km + problem.distance(at, problem.depot)


def _bundles(problem, site, orders):
    """Pair jobs with the same windows by a small minimum-distance matching."""
    from .segments import _fits
    buckets = defaultdict(list)
    for o in orders:
        buckets[o.delivery_window, o.pickup_window].append(o.id)
    bundles = []
    for key in sorted(buckets, key=lambda k: (k[0][1], k[1][1], k)):
        ids = tuple(sorted(buckets[key]))
        @lru_cache(None)
        def pair(left):
            if not left:
                return 0., ()
            best = None
            for partner in range(len(left)):
                batch = (left[0], left[partner]) if partner else (left[0],)
                jobs = [problem.order_map[k] for k in batch]
                if len(batch) == 2 and not _fits(problem, 'e2', jobs):
                    continue
                via = [site] + [o.customer for o in jobs] + [site]
                cost = sum(problem.distance(a, b) for a, b in zip(via, via[1:]))
                rest = left[1:partner]+left[partner+1:] if partner else left[1:]
                other, tail = pair(rest)
                option = (cost+other, (batch,)+tail)
                if best is None or (option[0],len(option[1])) < (best[0],len(best[1])):
                    best = option
            return best
        bundles.extend(pair(ids)[1])
        pair.cache_clear()
    return bundles


def _templates(problem, site, drop, pickup):
    """Orders on the return leg were served on an earlier trip.

    Shift departure until all travel and service can be consecutive.
    Check the load after each operation, including interleaved pickups.
    """
    p, f = problem.operating_policy, problem.fleet
    rate = problem.cost_profile.rates
    prep = p.e2_dispatch_prep_time if drop else 0
    actions = [(k, 'd') for k in drop]+[(k, 'p') for k in pickup]
    outward = sum(problem.task(k, 'd')[1] for k in drop)
    if outward > f.e2_weight_cap+1e-8 or len(drop)*f.container_volume > f.e2_volume_cap+1e-8:
        return
    for sequence in permutations(actions):
        mass, count, at, elapsed = outward, len(drop), site, 0
        visits, km = [], 0.
        lo, hi = p.cycle_start+prep, p.cycle_end
        for oid, kind in sequence:
            o, weight, _ = problem.task(oid, kind)
            sign = -1 if kind == 'd' else 1
            count += sign
            mass += sign*weight
            if count*f.container_volume > f.e2_volume_cap+1e-8 or mass > f.e2_weight_cap+1e-8:
                break
            elapsed += problem.travel(at, o.customer)
            km += problem.distance(at, o.customer)
            at = o.customer
            opening, close = o.delivery_window if kind == 'd' else o.pickup_window
            lo, hi = max(lo, opening-elapsed), min(hi, close-elapsed)
            if lo > hi:
                break
            visits.append((oid, kind, elapsed))
            elapsed += o.service_time
        else:
            elapsed += problem.travel(at, site) + p.e2_return_unload_time
            km += problem.distance(at, site)
            cost = (problem.distance_cost['e2']*km + rate['e2_trip_cost']
                    + rate['e2_work_cost_per_minute']*p.minutes(elapsed+prep))
            yield (cost, km, lo, hi, prep, elapsed, visits)


@dataclass
class _Label:
    cost: float
    km: float
    next_load: tuple
    counts: tuple
    collect: dict
    trips: list


def _advance(problem, site, state, choices, back_by):
    p = problem.operating_policy
    fleet = [v for v, n in enumerate(state.counts) if n < p.e2_max_trips_per_vehicle]
    if not fleet:
        return
    v = min(fleet, key=lambda i: (state.next_load[i], state.counts[i], i))
    for cost, km, lo, hi, prep, duration, visits in choices:
        depart = max(lo, state.next_load[v] + prep)
        for k, kind, lag in visits:
            if kind == 'p':
                depart = max(depart, state.collect[k]-lag)
        finish = depart+duration
        if depart > hi or finish > back_by:
            continue
        ready = state.collect.copy()
        events = []
        for k, kind, lag in visits:
            events.append(dict(order_id=k, kind=kind, start=depart+lag))
            if kind == 'd':
                o = problem.order_map[k]
                ready[k] = depart + lag + o.service_time + o.min_use_time
            else:
                del ready[k]
        trip = dict(satellite_id=site, vehicle_id=v, loading_start=depart-prep,
                    departure=depart, return_complete=finish, events=events)
        available, counts = list(state.next_load), list(state.counts)
        available[v] = finish + p.e2_turnaround_time
        if counts[v] == 0:
            cost += problem.cost_profile.rates['e2_vehicle_cost_per_cycle']
        counts[v] += 1
        yield _Label(state.cost+cost, state.km+km, tuple(available), tuple(counts),
                     ready, state.trips+[trip])


def _shortlist(states):
    if len(states) <= 4:
        return states
    def key(s):
        return max(s.next_load), max(s.collect.values(), default=0), s.cost
    cheap = sorted(states, key=lambda s: (s.cost, key(s)))[:3]
    early = min(states, key=key)
    if all(early is not s for s in cheap):
        cheap.append(early)
    return cheap


def _schedule(problem, site, stream, supply, due, fleet, deadline, templates):
    # Each state covers prefixes of the delivery and collection streams.
    # Combine up to two new drops with up to two earlier orders' pickups.
    n = len(stream)
    states = defaultdict(list)
    states[0,0].append(_Label(0., 0., (supply,)*fleet, (0,)*fleet, {}, []))
    for i in range(n+1):
        if perf_counter() >= deadline:
            return None
        for j in range(i+1):
            if not states[i,j] or (i,j) == (n,n):
                continue
            labels = _shortlist(states.pop((i,j)))
            for d in range(min(2, n-i)+1):
                for r in range(min(2, i-j)+1):
                    if d+r == 0:
                        continue
                    key = stream[i:i+d], stream[j:j+r]
                    if key not in templates:
                        templates[key] = tuple(_templates(problem, site, *key))
                    for prior in labels:
                        states[i+d,j+r].extend(_advance(problem, site, prior, templates[key], due))
    return min(states[n,n], key=lambda s: s.cost, default=None)


def _schedule_partition(problem, site, pattern, supply, due, deadline):
    """Rebuild the cover as actual trips. Costs and times from the
    relaxation never enter the network. A missing schedule is harmless.
    """
    if not pattern or len(pattern) > min(14, problem.operating_policy.e2_max_trips_per_vehicle):
        return None
    choices = [tuple(_templates(problem, site, drop, pickup)) for drop, pickup in pattern]
    if not all(choices):
        return None
    front = {0: [_Label(0., 0., (supply,), (0,), {}, [])]}
    for _ in pattern:
        next_front = defaultdict(list)
        for done, labels in front.items():
            if perf_counter() >= deadline:
                return None
            for i, (_, pickup) in enumerate(pattern):
                bit = 1 << i
                if done & bit or not all(k in labels[0].collect for k in pickup):
                    continue
                for state in labels:
                    for nxt in _advance(problem, site, state, choices[i], due):
                        next_front[done | bit].append(nxt)
        if not next_front:
            return None
        front = {k: _shortlist(v) for k, v in next_front.items()}
    return min(front[(1 << len(pattern))-1], key=lambda s: s.cost)


def _site_options(problem, site, orders, supply, due, deadline, pattern=None):
    from .segments import _sequences
    matched = tuple(k for group in _bundles(problem, site, orders) for k in group)
    sweep, timed = _sequences(problem, site, orders)
    def by_window(o):
        return o.delivery_window[1], o.pickup_window[1]
    streams = dict.fromkeys((matched, tuple(o.id for o in sorted(sweep, key=by_window)),
                             tuple(o.id for o in sorted(reversed(sweep), key=by_window)),
                             tuple(o.id for o in timed)))
    choices, templates = [], {}
    guided = _schedule_partition(problem, site, pattern, supply, due, deadline)
    if guided:
        choices.append(guided)
    for size in range(1, min(4, problem.fleet.e2_per_sat_count)+1):
        for stream in streams:
            state = _schedule(problem, site, stream, supply, due, size, deadline, templates)
            if state:
                choices.append(state)
        if choices or perf_counter() >= deadline:
            break
    best_km = float('inf')
    for state in sorted(choices, key=lambda s: (s.cost, s.km)):
        if state.km < best_km - 1e-7:
            yield state
            best_km = state.km


def local_network(problem, deadline, patterns=None):
    """A parallel branch with a bulk delivery and a late pickup.

    It fits into the same unit flow as the other columns. Its interior
    vertices count satellites, not consecutive fully reset time periods.
    Vehicle identities are local to a satellite. Between the two truck
    legs no site depends on any other's choice of van schedule.
    """
    from .segments import Segment, _fits
    p = problem.operating_policy
    if (perf_counter() >= deadline or not _two_boxes(problem)
            or problem.e1_max_trips < 2 or not _fits(problem, 'e1', problem.orders)):
        return []
    by_site = defaultdict(list)
    for o in problem.orders:
        by_site[o.satellite].append(o)
    if len(by_site) > 10 or max(map(len, by_site.values())) > 14:
        return []
    sites = tuple(sorted(by_site))
    _, path, _ = _tour(problem, sites, False)
    release = max(p.cycle_start, max(o.release_time or 0 for o in problem.orders))
    truck, km = _truck(problem, by_site, path, release, 'd')
    last = p.cycle_end - max(p.cleaning_duration, p.e1_turnaround_time)
    pickup, _ = _truck(problem, by_site, path, 0, 'p')
    start = last-pickup['return_complete']
    if start < truck['return_complete'] + p.e1_turnaround_time:
        return []
    pickup, back_km = _truck(problem, by_site, path, start, 'p')
    delivered = {v['site_id']: v['start'] + problem.service(v['site_id']) for v in truck['events']}
    collect = {v['site_id']: v['start'] for v in pickup['events']}
    if problem.total > problem.pool_max:
        from .stock_routes import reuse_network
        return reuse_network(problem, by_site, path, release, start, collect, patterns, deadline)
    source = (0, p.cycle_start, 0, ())
    def node(i):
        return ('site', i, problem.total, ())
    arcs = [(source, node(0), Segment([truck], [], truck['return_complete'], (km, 0.),
                                       problem.total, (1, 0)))]
    for i, site in enumerate(sites):
        if perf_counter() >= deadline:
            return []
        due = min(collect[site], p.cycle_end - p.e2_turnaround_time)
        pattern = patterns.get(site) if patterns else None
        choices = list(_site_options(problem, site, by_site[site], delivered[site], due, deadline, pattern))
        if not choices:
            return []
        for state in choices:
            count = sum(n > 0 for n in state.counts)
            seg = Segment([], state.trips, max(state.next_load), (0., state.km), 0, (0, count))
            arcs.append((node(i), node(i+1), seg))
    arcs.append((node(len(sites)), node(len(sites)+1),
                 Segment([pickup], [], p.cycle_end, (back_km, 0.), 0)))
    return arcs
