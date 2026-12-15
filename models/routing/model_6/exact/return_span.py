"""Elapsed time needed to supply several clean boxes with one cheap van."""
from functools import lru_cache
from itertools import permutations
from math import inf

from .work_bounds import _budget, _cover, _local_costs, _ordered_cover


def forced_span(problem, site, jobs, info, required, issue, floor, deadline, cache):
    """Return (extra fee, elapsed time if the fee has not been paid).

    Only a single extra truck collection is possible in this case. If
    exactly the required orders can be cleaned in time, all their pickups
    must have returned by the collection. No later order may use these
    same van trips. Two vans pay another fixed fee. For one cheaper van,
    bound the elapsed time of its forced prefix, including time at home.
    """
    p = problem.operating_policy
    fee = problem.cost_profile.rates['e2_vehicle_cost_per_cycle']
    if (not 2 <= required <= 5 or len(jobs) > 2*p.e2_max_trips_per_vehicle or
            fee <= 0 or site not in floor):
        return 0., 0
    first = [o for o in jobs if info[o.id]['clean_lb'] <= issue]
    if len(first) != required or any(o.service_time + o.min_use_time <= 0 for o in first):
        return 0., 0
    later = [o for o in jobs if info[o.id]['clean_lb'] > issue]
    cutoff = issue - min(info[o.id]['ready_to_clean'] for o in first)
    if any(info[o.id]['delivery_lb'] <= cutoff for o in later):
        return 0., 0
    if site not in cache:
        rest = 0.
        if later:
            long = {}
            costs = _local_costs(problem, site, later, deadline, long)
            rest = max(_cover(costs, 2*len(later), deadline),
                       _ordered_cover(costs, long, later, deadline))
        # One fee is already in floor[site]. To pay less than floor+fee,
        # the prefix, excluding the fee, has to cost less than floor-rest.
        cache[site] = _minimum_span(problem, site, first, floor[site]-rest, deadline)
    return fee, cache[site]


def _minimum_span(problem, site, jobs, limit, deadline):
    """Exhaust all potentially cheap trip sequences on up to five orders.

    A trip-mask cover prices the unexplored suffix. For surviving masks
    enumerate action permutations, ignoring windows and allowing free
    waiting to get a lower bound on elapsed time. Never trim by a heuristic.
    """
    p = problem.operating_policy
    rate = problem.cost_profile.rates
    tick = rate['e2_work_cost_per_minute'] * p.minutes(1)
    n = len(jobs)
    costs = _local_costs(problem, site, jobs, deadline)
    full = (1 << (2*n))-1
    drops = sum(1 << (2*i) for i in range(n))
    points = [o.customer for o in jobs] + [site]
    move = [[problem.travel(a,b) for b in points] for a in points]
    price = [[problem.distance(a,b)*problem.distance_cost['e2'] + tick*move[i][j]
              for j,b in enumerate(points)] for i,a in enumerate(points)]
    limit += 1e-7 * max(1., abs(limit))

    @lru_cache(None)
    def tail(left):
        if not left:
            return 0.
        if tail.cache_info().misses % 64 == 0:
            _budget(deadline)
        return min(c + tail(left ^ m) for m,c in costs.items()
                   if m & (left & -left) and m & left == m)

    @lru_cache(None)
    def choices(left):
        _budget(deadline)
        return sorted((c + tail(left ^ m), m) for m,c in costs.items()
                      if m & left == m and not ((m >> 1) & drops & left & ~m))

    @lru_cache(None)
    def routes(mask):
        result = []
        prep = p.e2_dispatch_prep_time if mask & drops else 0
        for seq in permutations(i for i in range(2*n) if mask & (1 << i)):
            load = (mask & drops).bit_count()
            at, visited = n, 0
            cost = rate['e2_trip_cost'] + tick*(prep+p.e2_return_unload_time)
            for action in seq:
                i = action // 2
                bit = 1 << action
                load += 1 if action % 2 else -1
                if load > 2 or (action % 2 and (bit >> 1) & mask & ~visited):
                    break
                visited |= bit
                cost += price[at][i] + tick*jobs[i].service_time
                at = i
            else:
                result.append((seq, prep, max(costs[mask], cost + price[at][n])))
        return result

    best = inf
    nodes = 0

    def search(left, spent, start, ready):
        nonlocal best, nodes
        nodes += 1
        if nodes % 128 == 0:
            _budget(deadline)
        for bound, mask in choices(left):
            if spent + bound >= limit:
                break
            rest = left ^ mask
            for seq, prep, bill in routes(mask):
                if spent + bill + tail(rest) >= limit:
                    continue
                t, at, next_ready = start+prep, n, ready.copy()
                for action in seq:
                    i = action // 2
                    t += move[at][i]
                    if action % 2:
                        t = max(t, next_ready[i])
                    t += jobs[i].service_time
                    if not action % 2:
                        next_ready[i] = t + jobs[i].min_use_time
                    at = i
                t += move[at][n] + p.e2_return_unload_time
                if t < best:
                    if rest:
                        search(rest, spent+bill, t+p.e2_turnaround_time, next_ready)
                    else:
                        best = t

    search(full, 0., 0, [0]*n)
    choices.cache_clear()
    routes.cache_clear()
    tail.cache_clear()
    return best
