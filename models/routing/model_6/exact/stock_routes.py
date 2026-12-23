"""Optional satellite schedules with a depot return for cleaning and reissue."""
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations, permutations
from math import inf
from time import perf_counter


@dataclass
class _Profile:
    state: object
    latest: int
    offsets: list
    returns: list

    def shift(self, supply):
        """Each new loading time is max(original time, supply + offset)."""
        result = []
        for trip, lag in zip(self.state.trips, self.offsets):
            delta = max(0, supply + lag - trip['loading_start'])
            shifted = dict(trip)
            for key in ('loading_start', 'departure', 'return_complete'):
                shifted[key] += delta
            shifted['events'] = [dict(e, start=e['start']+delta) for e in trip['events']]
            result.append(shifted)
        return result


def _profile(problem, state, due):
    """Propagate delay from a later supply through vehicle and customer
    constraints. Fixed intra-trip times preserve the paid minutes.
    """
    p = problem.operating_policy
    offsets, ready, returns = [], {}, []
    latest, lag = due, 0
    for trip in state.trips:
        start = trip['loading_start']
        for e in trip['events']:
            if e['kind'] == 'p':
                lag = max(lag, ready[e['order_id']] - (e['start']-start))
        offsets.append(lag)
        finish = lag + trip['return_complete'] - start
        latest = min(latest, due - finish)
        for e in trip['events']:
            o = problem.order_map[e['order_id']]
            offset = lag + e['start'] - start
            if e['kind'] == 'd':
                ready[o.id] = offset + o.service_time + o.min_use_time
                latest = min(latest, o.delivery_window[1] - offset)
            else:
                returns.append((trip['return_complete'], finish, o.id))
                latest = min(latest, o.pickup_window[1] - offset)
        lag = finish + p.e2_turnaround_time
    return _Profile(state, latest, offsets, returns)


def _split(problem, groups, profiles, release, last, deadline, *, receiver=None, partial_only=False):
    """Price a delivery tour ending with an early collection, then supply
    a remaining satellite using the freshly cleaned boxes. All visits on
    the first trip precede its collection. Leave the rest for the last tour.
    """
    p, depot = problem.operating_policy, problem.depot
    sites = tuple(sorted(groups))
    rate = problem.cost_profile.rates
    work = rate['e1_work_cost_per_minute'] * p.minutes(1)
    km = problem.distance_cost['e1']
    need = problem.total - problem.pool_max
    nodes = (depot, *sites)
    move = {(s, t): problem.travel(s, t) for s in nodes for t in nodes}
    cost = {(s, t): km * problem.distance(s, t) + work * move[s, t] for s, t in move}
    service = {s: problem.service(s) for s in sites}
    best, result = (inf, 0), None
    # If all sites need an early drop, postpone only the last jobs of
    # a receiver. Its second supply must precede their original van loads.
    later = {}
    for site in sites:
        drops = [(trip['loading_start'], e['order_id']) for trip in profiles[site].state.trips
                 for e in trip['events'] if e['kind'] == 'd']
        later[site] = sorted(drops, reverse=True)
    receivers = sorted(sites, key=lambda s: cost[depot,s] + cost[s,depot])
    holding = rate['container_pool_cost_per_period']
    turn = p.depot_return_unload_time + max(p.cleaning_duration, p.e1_turnaround_time)
    # Two collections can use the same depot return. Try single stops
    # first, then spend the remaining budget on inexpensive pairs.
    postponed_sites = [*receivers, None] if receiver is None else [None if partial_only else receiver]
    for width in (1, 2):
        if width == 2 and (need < 2 or len(sites) > 7):
            break
        for postponed in postponed_sites:
            partial = postponed is None
            if not partial and not need <= len(groups[postponed]) <= problem.pool_max:
                continue
            others = tuple(s for s in sites if s != postponed)
            targets = receivers if partial else [postponed]
            if receiver is not None:
                targets = [receiver]
            receiver_cost = {s: cost[depot,s] + cost[s,depot] + (work*service[s] if partial else 0.)
                             for s in targets}
            maximum = min(problem.pool_max, max(len(groups[s]) for s in targets)-int(partial))
            if maximum < need:
                continue
            # Latest start of the second truck trip for each stock saving.
            # Reject depot returns that cannot serve any such destination
            # before iterating over permutations of the first tour.
            offers = {}
            for r in range(need, maximum+1):
                offers[r] = []
                for s in targets:
                    if r > len(groups[s])-int(partial):
                        continue
                    due = later[s][r-1][0] if partial else profiles[s].latest
                    last_drop = last - move[s,depot] - p.depot_return_unload_time - p.e1_turnaround_time
                    limit = min(due, last_drop) - p.e1_load_time - move[depot,s] - service[s]
                    offers[r].append((receiver_cost[s], s, limit))
            pickup = _stops(others, profiles, width, offers, cost, service, work, depot, move, turn)
            if not pickup:
                continue
            minimum = min(receiver_cost.values()) - maximum*holding
            for path in permutations(others):
                if perf_counter() >= deadline:
                    return best[0], result
                now, at, limit = p.e1_load_time, depot, last
                price, supply = 0., {}
                for s in path:
                    price += cost[at,s]
                    now += move[at,s] + service[s]
                    supply[s] = now
                    limit = min(limit, profiles[s].latest - now)
                    at = s
                if limit < release:
                    continue
                for detour, x, y, counts in pickup[at]:
                    if price + detour + minimum > best[0]:
                        break
                    arrive = now + move[at,x]
                    via = service[x] + move[x,y] if y != x else 0
                    back = service[y] + move[y,depot] + turn
                    for nx, ny, feasible in counts:
                        r = nx + ny
                        early, lag, _ = profiles[x].returns[nx-1]
                        first = max(arrive, supply[x] + lag)
                        offset, opening = first, early
                        if ny:
                            early2, lag2, _ = profiles[y].returns[ny-1]
                            offset = max(first+via, supply[y]+lag2)
                            opening = max(early+via, early2)
                        begin = min(limit, max(release, opening-offset))
                        take = max(begin+offset, opening)
                        again = take + back
                        charge = price + detour + work*(take-begin-arrive-via) - r*holding
                        for amount, dest, cutoff in feasible:
                            key = (charge + amount, -r)
                            if key >= best or again > cutoff:
                                continue
                            best = key
                            stops = [(x, nx, max(begin+first, early))]
                            if ny:
                                stops.append((y, ny, take))
                            deferred = [k for _, k in later[dest][:r]] if partial else []
                            result = path, stops, dest, begin, again, deferred
    return best[0], result


def _stops(sites, profiles, width, offers, cost, service, work, depot, move, turn):
    """Retain a final pickup at each site to preserve the last tour."""
    paths = []
    for seq in permutations(sites, width):
        x, y = seq[0], seq[-1]
        extra = cost[x,y] + work*service[y] if width == 2 else 0.
        counts = []
        for a, (opening, _, _) in enumerate(profiles[x].returns[:-1], 1):
            second = enumerate(profiles[y].returns[:-1], 1) if width == 2 else [(0, (0, 0, None))]
            for b, (other, _, _) in second:
                if a+b not in offers:
                    continue
                pickup = max(opening+service[x]+move[x,y], other) if b else opening
                start = pickup + service[y] + move[y,depot] + turn
                feasible = [v for v in offers[a+b] if v[2] >= start]
                if feasible:
                    counts.append((a, b, feasible))
        if counts:
            paths.append((work*service[x]+extra+cost[y,depot], x, y, counts))
    return {s: sorted((cost[s,x]+amount, x, y, counts) for amount, x, y, counts in paths)
            for s in sites} if paths else {}


def _prefix_options(problem, site, jobs, profile, release, due, deadline):
    """Try a faster first group without touching the later van trips.

    A state tracks which orders have been delivered and collected. Keep
    cheap states and states with early returns or short use-time delays.
    This search proposes feasible columns only, never a lower bound.
    """
    from .paid_routes import _Label, _advance, _templates
    from .segments import Segment, _cost
    if not 2 <= len(jobs) <= 5:
        return
    p = problem.operating_policy
    ids = tuple(o.id for o in jobs)
    trips = profile.state.trips
    cut = next((i for i, t in enumerate(trips)
                if any(e['order_id'] not in ids for e in t['events'])), len(trips))
    tail = trips[cut:]
    if not cut or any(e['order_id'] in ids for t in tail for e in t['events']):
        return
    limit = tail[0]['loading_start']-p.e2_turnaround_time if tail else due
    full = (1 << len(jobs))-1

    @lru_cache(None)
    def pairs(mask):
        todo = [i for i in range(len(ids)) if mask & (1 << i)]
        return [(sum(1 << i for i in part), tuple(ids[i] for i in part))
                for size in range(3) for part in combinations(todo, size)]

    @lru_cache(None)
    def routes(drop, pick):
        return tuple(_templates(problem, site, drop, pick))

    def ready(state):
        return max(state.next_load[0], max(state.collect.values(), default=0))

    states = {(0, 0): [_Label(0., 0., (release,), (0,), {}, [])]}
    for sent in range(full+1):
        for back in range(sent+1):
            batch = states.pop((sent, back), None)
            if not batch:
                continue
            if perf_counter() >= deadline:
                return
            if back == full:
                valid = [v for v in batch if len(v.trips)+len(tail) <= p.e2_max_trips_per_vehicle]
                if not valid:
                    return
                # The least expensive order of the trips can return
                # some boxes sooner even if the last pickup is later.
                fastest = min(valid, key=lambda v: (v.next_load, v.cost))
                options = [fastest]
                if len(jobs) > problem.total - problem.pool_max:
                    cheap = min(valid, key=lambda v: (v.cost, v.next_load))
                    if cheap != fastest:
                        options.append(cheap)
                for state in options:
                    state.trips.extend(tail)
                    for t in tail:
                        path = [site]+[problem.order_map[e['order_id']].customer for e in t['events']]+[site]
                        state.km += sum(problem.distance(a,b) for a,b in zip(path, path[1:]))
                    state.counts = (len(state.trips),)
                    state.next_load = (state.trips[-1]['return_complete'] + p.e2_turnaround_time,)
                    seg = Segment([], state.trips, 0, (0., state.km), 0, (0, 1))
                    state.cost = _cost(problem, seg, 0)[1]
                    yield _profile(problem, state, due)
                return
            keep = {}
            for key in (lambda v: (v.cost, ready(v), v.next_load),
                        lambda v: (ready(v), v.next_load, v.cost),
                        lambda v: (v.next_load, v.cost)):
                for v in sorted(batch, key=key)[:2]:
                    keep[id(v)] = v
            for d, drop in pairs(full ^ sent):
                for r, pick in pairs(sent ^ back):
                    if not (d or r):
                        continue
                    options = routes(drop, pick)
                    rows = states.setdefault((sent | d, back | r), [])
                    for v in keep.values():
                        rows.extend(_advance(problem, site, v, options, limit))


def _retime(problem, groups, profiles, release, last, deadlines, deadline):
    """Compare splits with faster early returns, pricing both fleets."""
    from .segments import _groups
    price, plan = _split(problem, groups, profiles, release, last, deadline)
    need = problem.total - problem.pool_max
    if need < 2 or (plan and len(plan[1]) == 1 and not plan[-1]):
        return plan, profiles
    p, home = problem.operating_policy, problem.depot
    winners = profiles

    @lru_cache(None)
    def options(s):
        due = min(deadlines[s], p.cycle_end - p.e2_turnaround_time)
        first = _groups(groups[s])[0]
        return tuple(_prefix_options(problem, s, first, profiles[s], release, due, deadline))

    receivers = sorted((s for s in groups if need <= len(groups[s]) <= problem.pool_max),
                       key=lambda s: problem.distance(home, s)+problem.distance(s, home))
    # First try the nearest eligible receiver. Changed van schedules
    # allow either earlier collection or later supply, sometimes both.
    for donor, orders in groups.items():
        if perf_counter() >= deadline:
            break
        size = len(_groups(orders)[0])
        if not max(2, (need+1)//2) <= size <= 5:
            continue
        receiver = next((s for s in receivers if s != donor), None)
        if receiver is None:
            continue
        trials = [{donor: a} for a in options(donor)]
        for b in options(receiver)[:1]:
            trials.append({receiver: b})
            trials.extend({donor: a, receiver: b} for a in options(donor))
        for changed in trials:
            candidate = {**profiles, **changed}
            delta = sum(v.state.cost-profiles[s].state.cost for s,v in changed.items())
            for partial in (False, True):
                if partial and (donor not in changed or receiver in changed or
                                len(groups[receiver]) <= need):
                    continue
                bill, trial = _split(problem, groups, candidate, release, last, deadline,
                                     receiver=receiver, partial_only=partial)
                if trial and bill + delta < price:
                    price, plan, winners = bill + delta, trial, candidate
    return plan, winners


def reuse_network(problem, groups, path, release, final_start, deadlines, patterns, deadline):
    """A stock-constrained branch for a single early return to the depot."""
    from .paid_routes import _site_options, _truck
    from .segments import Segment
    p, depot = problem.operating_policy, problem.depot
    if (not 2 <= len(groups) <= 8 or problem.e1_max_trips < 3 or
            not 0 < problem.total - problem.pool_max <= max(map(len, groups.values()))):
        return []
    profiles = {}
    for s, jobs in groups.items():
        if perf_counter() >= deadline:
            return []
        due = min(deadlines[s], p.cycle_end - p.e2_turnaround_time)
        pattern = patterns.get(s) if patterns else None
        options = _site_options(problem, s, jobs, release, due, deadline, pattern)
        state = next((row for row in options if len(row.counts) == 1), None)
        if not state:
            return []
        profiles[s] = _profile(problem, state, due)

    plan, profiles = _retime(problem, groups, profiles, release, final_start, deadlines, deadline)
    if plan is None:
        return []
    first_path, stops, receiver, begin, again, deferred = plan
    wave1, wave2 = dict(groups), dict(groups)
    if deferred:
        wave1[receiver] = [o for o in groups[receiver] if o.id not in deferred]
        wave2[receiver] = [o for o in groups[receiver] if o.id in deferred]
    first, km = _truck(problem, wave1, first_path, begin, 'd')
    outstanding = dict(groups)
    at = first_path[-1]
    km -= problem.distance(at, depot)
    peak = problem.total
    for s, count, take in stops:
        ids = [oid for _, _, oid in profiles[s].returns[:count]]
        first['events'].append(dict(site_id=s, order_ids=ids, quantity=count, kind='p', start=take))
        km += problem.distance(at, s)
        outstanding[s] = [o for o in groups[s] if o.id not in ids]
        peak -= count
        at = s
    km += problem.distance(at, depot)
    first['return_complete'] = (stops[-1][2] + problem.service(at) + problem.travel(at, depot)
                                + p.depot_return_unload_time)
    second, km2 = _truck(problem, wave2, (receiver,), again, 'd')
    last, km3 = _truck(problem, outstanding, path, final_start, 'p')

    def node(i):
        return ('site', i, peak, ())

    origin = (0, p.cycle_start, 0, ())
    trips = [first, second]
    arcs = [(origin, node(0), Segment(trips, [], second['return_complete'], (km+km2, 0.),
                                       peak, (1, 0)))]
    supply = {e['site_id']: e['start'] + problem.service(e['site_id'])
              for trip in reversed(trips) for e in trip['events'] if e['kind'] == 'd'}
    # Retiming can move other returns before the proposed partial pickup.
    for site, count, take in stops:
        released = {e['order_id'] for trip in profiles[site].shift(supply[site])
                    if trip['return_complete'] <= take
                    for e in trip['events'] if e['kind'] == 'p'}
        chosen = {oid for _, _, oid in profiles[site].returns[:count]}
        if not chosen <= released or (not problem.partial_collection and chosen != released):
            return []
    for i, s in enumerate(path):
        profile = profiles[s]
        vans = profile.shift(supply[s])
        end = vans[-1]['return_complete'] + p.e2_turnaround_time
        arcs.append((node(i), node(i+1), Segment([], vans, end, (0., profile.state.km),
                                                 0, (0, 1))))
    arcs.append((node(len(path)), node(len(path)+1),
                 Segment([last], [], p.cycle_end, (km3, 0.), 0)))
    return arcs
