"""Small one-warehouse relaxation with two-box vans and unlimited vehicles.

All real schedules induce a partition of delivery and return actions into
van trips. The relaxation retains undominated distance and timing profiles
for each action set. It drops the coupling between different
vehicles, except for the common clean stock.
"""
from functools import lru_cache
from itertools import permutations
from math import inf


def _trips(problem, site, budget):
    p, orders = problem.operating_policy, problem.orders
    n = len(orders)
    before = p.e1_load_time + problem.travel(problem.depot, site) + problem.service(site) + p.e2_dispatch_prep_time
    after = (p.e2_return_unload_time + problem.service(site) + problem.travel(site, problem.depot)
             + p.depot_return_unload_time + p.cleaning_duration)
    trips = {}
    for count in range(1, 5):
        for index, seq in enumerate(permutations(range(2*n), count)):
            if index % 1024 == 0:
                budget()
            drops = sum(a < n for a in seq)
            if max(drops, count-drops) > 2:
                continue
            mask = sum(1 << a for a in seq)
            distance = 0.
            # A pickup-only van can leave at opening, even before any
            # outbound truck reaches the site (important on nonmetric roads).
            span = before if drops else 0
            prev, earliest = site, p.cycle_start + span
            latest, delivered = p.cycle_end, {}
            for a in seq:
                o = orders[a % n]
                lo, hi = o.delivery_window if a < n else o.pickup_window
                drive = problem.travel(prev, o.customer)
                distance += problem.distance(prev, o.customer)
                prev = o.customer
                earliest = max(lo, earliest + drive)
                span += drive
                if a < n:
                    delivered[a] = earliest + o.service_time, span + o.service_time
                elif mask & (1 << (a-n)):
                    if a-n not in delivered:
                        break
                    first, delta = delivered[a-n]
                    earliest = max(earliest, first + o.min_use_time)
                    span = max(span, delta + o.min_use_time)
                if earliest > hi:
                    break
                latest = min(latest, hi - span)
                earliest += o.service_time
                span += o.service_time
            else:
                distance += problem.distance(prev, site)
                end = problem.travel(prev, site) + after
                # Consumption is shifted forward to (van departure - before).
                # All drops are still in stock use then. Pickups in the van
                # cannot become available before either return-time bound.
                profile = (distance, drops, count-drops, latest, earliest+end, span+end)
                options = trips.setdefault(mask, [])
                if not any(_dominates(old, profile) for old in options):
                    options[:] = [old for old in options if not _dominates(profile, old)]
                    options.append(profile)
    return trips


def _dominates(a, b):
    # Same action mask. The replacement can start whenever b could start
    # and the optimistic wash time max(earliest, load+span) is no later.
    return a[0] <= b[0] and a[3] >= b[3] and a[4] <= b[4] and a[5] <= b[5]


def _supply_possible(tasks, pool, start):
    """Schedule virtual loads in chronological order, returning boxes optimistically."""
    ready, pending = [start] * pool, []
    for _, need, returns, latest, washed, span in tasks:
        if not need:
            ready.extend([washed] * returns)
        else:
            pending.append((need, returns, latest, washed, span))

    def place(todo, stock, now):
        if not todo:
            return True
        for i, (need, returns, latest, washed, span) in enumerate(todo):
            if len(stock) < need:
                continue
            load = max(now, stock[need-1])
            if load > latest:
                continue
            after = sorted(stock[need:] + [max(washed, load + span)] * returns)
            if place(todo[:i]+todo[i+1:], after, load):
                return True
        return False

    return place(pending, sorted(ready), start)


def joint_van_floor(problem, site, min_pool, budget):
    """Lower bound on van mileage cost plus pool cost, conditional on one site.

    Applies when both outbound and inbound quantities per van are at most two
    and a pickup must strictly follow its delivery. Search only the relaxed
    cover. A work limit abandons the cut entirely, never a hard subdomain.
    """
    n = problem.total
    van = problem.distance_cost['e2']
    box = problem.cost_profile.rates['container_pool_cost_per_period']
    if n > 7 or not box or not van or any(o.service_time + o.min_use_time <= 0 for o in problem.orders):
        return None
    trips = _trips(problem, site, budget)
    full = (1 << (2*n))-1
    by_first = {1 << i: [] for i in range(2*n)}
    for mask, options in trips.items():
        by_first[mask & -mask].append((mask, min(t[0] for t in options)*van))

    @lru_cache(None)
    def cover(mask):
        if not mask:
            return 0.
        return min((cost + cover(mask ^ bits) for bits, cost in by_first[mask & -mask]
                    if bits & mask == bits), default=inf)

    # If no cheaper partition exists, this threshold itself is a valid cut.
    maximum = min(n, problem.pool_max)
    if min_pool > maximum or cover(full) == inf:
        return None
    best = cover(full) + n*box if maximum == n else inf
    start = problem.operating_policy.cycle_start
    explored = 0

    def search(mask, cost, plan):
        nonlocal best, explored
        explored += 1
        if explored > 12000:
            return False
        if explored % 128 == 0:
            budget()
        if not mask:
            for size in range(min_pool, maximum+1):
                if cost + size*box >= best:
                    break
                if _supply_possible(plan, size, start):
                    best = cost + size*box
                    break
            return True
        options = [(t[0]*van + cover(mask ^ b), b, t) for b, _ in by_first[mask & -mask]
                   if b & mask == b for t in trips[b]]
        for relaxed, b, t in sorted(options):
            if cost + relaxed + min_pool*box >= best:
                break
            if not search(mask ^ b, cost + t[0]*van, plan + [t]):
                return False
        return True

    return best if search(full, 0., []) and best < inf else None
