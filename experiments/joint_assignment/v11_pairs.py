"""V11 van matching and departure order under the candidate's truck handoffs."""
from collections import defaultdict
from functools import lru_cache
from itertools import combinations
from time import perf_counter

from models.routing.model_6.alns.state import Route, State
from models.routing.model_6.alns.warm_start import from_result
from . import van_queue
from .common import EPS
from .return_waves import coordinate
from .wash_schedule import retime

BLOCK = 10
PRIORITIES = ('deadline', 'long', 'return')


def matching(queue, ids):
    """Minimum feasible travel for one block, before coupling different van trips."""
    @lru_cache(None)
    def solve(rest):
        if not rest:
            return 0., ()
        a, tail = rest[0], rest[1:]
        best = None
        for i in range(-1, len(tail)):
            load = (a,) if i < 0 else (a, tail[i])
            options = queue.choices(load)
            if not options:
                continue
            other = solve(tail if i < 0 else tail[:i]+tail[i+1:])
            if other:
                candidate = options[0][0]+other[0], (load,)+other[1]
                if best is None or candidate < best:
                    best = candidate
        return best

    return solve(tuple(sorted(ids)))


def blocks(q, jobs):
    """Keep old pairs intact at block boundaries, including cross-window pairs."""
    group = []
    for job in sorted(jobs, key=lambda ids: (min(q.order_map[i].delivery_window for i in ids), ids)):
        if len(group)+len(job) > BLOCK:
            yield tuple(group)
            group = []
        group.extend(job)
    if group:
        yield tuple(group)


def depart(queue, jobs, priority):
    """Try different trip orders and choose the actual route at each van's ready time."""
    options = [queue.choices(job) for job in jobs]
    if not all(options):
        return None
    day = queue.day
    fleet = [(day.cycle_start, 0)]*queue.p.fleet.e2_per_sat_count

    def key(choices):
        km, seq, latest, duration, earliest = choices[0]
        if priority == 'long':
            return earliest-duration, -duration, latest, seq
        if priority == 'return':
            return min(t[4] for t in choices), latest, seq
        return latest, -km, seq

    trips = []
    for choices in sorted(options, key=key):
        def slots():
            for v, (ready, n) in enumerate(fleet):
                if n >= day.e2_max_trips_per_vehicle:
                    continue
                for km, seq, latest, duration, earliest in choices:
                    if ready <= latest:
                        end = max(earliest, ready+duration)
                        score = (end, km) if priority == 'return' else (km, end)
                        yield score, ready, n, v, seq, end

        move = min(slots(), default=None)
        if not move:
            return None
        _, _, n, v, seq, end = move
        fleet[v] = end, n+1
        trips.append(Route('e2', queue.site, v, list(seq)))
    return trips


def two_loads(planner, q, stop, counts, limit, offer):
    """Let a later customer travel on the early truck to unlock a better pairing."""
    sites = {o.satellite for o in q.orders}
    if q.order_count != 7 or len(sites) != 1:
        return
    site, = sites
    ids = tuple(sorted(o.id for o in q.orders))
    day = q.operating_policy
    earliest = day.cycle_start+day.e1_load_time+q.travel(q.depot, site)+q.service(site)
    queue = van_queue.Queue(planner, q, site, dict.fromkeys(ids, earliest),
                            dict.fromkeys(ids, day.vehicle_deadline))
    ranked = []
    for size in range(1, len(ids)):
        for early in combinations(ids, size):
            if perf_counter() >= stop or counts['evaluated'] >= limit:
                return
            late = tuple(i for i in ids if i not in early)
            if max(q.boxes(early), q.boxes(late)) > q.pool_max:
                continue
            # These two tours collect their own empties. The second load
            # must be able to wait for washing when the cap is binding.
            if (q.pool_max < q.total and
                max(q.order_map[i].pickup_window[0] for i in early)+day.cleaning_duration >
                    min(q.order_map[i].delivery_window[1] for i in late)):
                continue
            counts['evaluated'] += 1
            counts['splits'] += 1
            a, b = matching(queue, early), matching(queue, late)
            if a and b:
                ranked.append((a[0]+b[0], early, late, a[1], b[1]))
    for _, early, late, a, b in sorted(ranked)[:12]:
        trucks = [Route('e1', q.depot, v % q.fleet.e1_count,
                        [(i, k) for k in ('d', 'p') for i in block])
                  for v, block in enumerate((early, late))]
        choices = [queue.choices(job) for job in a+b]
        for fast in (False, True):
            if perf_counter() >= stop or counts['evaluated'] >= limit:
                return
            # Keep early trips ahead in each queue. Recompute actual clock
            # times and inventory via retime, even when mileage is unchanged.
            vans = []
            for opts in choices:
                item = min(opts, key=lambda t: (t[4], t[0])) if fast else opts[0]
                vans.append(Route('e2', site, len(vans) % q.fleet.e2_per_sat_count, list(item[1])))
            offer(retime(q, State(dict(e1=trucks, e2=vans)), limit, stop, counts), 'split')


def rewrite(planner, q, seed, stop, counts, limit, offer):
    """Compare queue changes alone, block rematching and the V10 two-trip neighbourhood."""
    site_trips = defaultdict(list)
    state = from_result(q, seed)
    for r in state.routes['e2']:
        load = tuple(i for i, k in r.actions if k == 'd')
        if not 1 <= len(load) <= 2 or sorted(load) != sorted(i for i, k in r.actions if k == 'p'):
            return
        site_trips[r.base].append((r, load))

    def token(routes):
        fleet = defaultdict(list)
        for r in routes:
            fleet[r.base, r.vehicle].append(tuple(r.actions))
        return tuple((k, tuple(fleet[k])) for k in sorted(fleet))

    seen = {token(state.routes['e2'])}
    base = state.routes['e2']
    for relaxed in (False, True):
        ready, due = van_queue.bounds(q, seed, relaxed)
        for site, group in sorted(site_trips.items()):
            if perf_counter() >= stop or counts['evaluated'] >= limit:
                return
            queue = van_queue.Queue(planner, q, site, ready, due)
            jobs = tuple(ids for _, ids in group)
            plans = [('order', jobs)]
            alternatives = []
            for block in blocks(q, jobs):
                match = matching(queue, block)
                counts['blocks'] += 1
                if not match:
                    break
                alternatives.extend(match[1])
            else:
                if sorted(tuple(sorted(t)) for t in jobs) != sorted(alternatives):
                    plans.append(('match', alternatives))
            for label, loads in plans:
                for priority in PRIORITIES:
                    if perf_counter() >= stop or counts['evaluated'] >= limit:
                        return
                    counts['departures'] += 1
                    vans = depart(queue, loads, priority)
                    if not vans:
                        continue
                    replacement = [v for v in base if v.base != site]+vans
                    key = token(replacement)
                    if key in seen:
                        continue
                    seen.add(key)
                    trial = state.copy()
                    trial.routes['e2'] = replacement
                    counts[label+'_trials'] += 1
                    if offer(retime(q, trial, limit, stop, counts), label+'_'+priority):
                        base = replacement


def polish(planner, q, seed, stop, counts, limit):
    """Only strict improvements after full re-timing, including the final truck wash."""
    best, changes = seed, []

    def offer(value, stage):
        nonlocal best
        if value and value['objective'] < best['audit']['objective']-EPS:
            best = value['result']
            changes.append(dict(stage=stage, objective=value['objective'], pool=value['pool'],
                                transport=best['audit']['transport_cost']))
            return True
        return False

    two_loads(planner, q, stop, counts, limit, offer)
    rewrite(planner, q, best, stop, counts, limit, offer)
    for relaxed in (True, False):
        if perf_counter() >= stop or counts['evaluated'] >= limit:
            break
        offer(van_queue.repack(planner, q, best, stop, counts, limit, rounds=8, relax=relaxed), 'queue')
    if changes and perf_counter() < stop and counts['evaluated'] < limit:
        updated = coordinate(q, dict(best, info=dict(objective=best['audit']['objective'])), stop, counts, limit, True)
        if updated:
            offer(dict(result=updated, objective=updated['audit']['objective'],
                       pool=updated['container_pool_size']), 'truck')
    return best, changes
