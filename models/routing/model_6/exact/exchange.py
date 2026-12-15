"""Extra travel needed when several boxes must return before reissue.

All values here are incremental charges beyond two base tours, two extra
services, and the second load. This refinement is optional. A zero return
retains the general bound, also for nonmetric or heterogeneous inputs.
"""
from functools import lru_cache
from itertools import combinations
from math import inf


def extra_travel(problem, sites, orders, info, required, tick, extra, tour, route,
                 closed, handling, windows, early, late):
    p = problem.operating_policy
    n = len(sites)
    service = problem.service(sites[0])
    if (required < 2 or n > 7 or service <= 0 or
            any(problem.service(s) != service for s in sites)):
        return 0.
    # Emptying the other visits from a trip can only shorten its clock.
    nodes = (problem.depot, *sites)
    for metric in (problem.travel, problem.distance):
        d = {(i, j): metric(i, j) for i in nodes for j in nodes}
        if any(d[i,j] > d[i,k] + d[k,j] for i in nodes for j in nodes for k in nodes):
            return 0.
    full = (1 << n)-1
    visit = service*tick
    # Three extras and at least three trips, four or more extras, or a
    # second truck are already expensive enough to stop at this ceiling.
    ceiling = min(visit + extra, 2*visit, problem.cost_profile.rates['e1_vehicle_cost_per_cycle'])
    if ceiling <= 0:
        return 0.
    clean, issue, lag = [], [], []
    for x in sites:
        jobs = orders[x]
        clean.append(sorted(info[o.id]['clean_lb'] for o in jobs))
        issue.append(sorted((info[o.id]['issue_ub'] for o in jobs), reverse=True))
        lag.append(min(info[o.id]['transfer_to_customer'] - service + o.service_time
                       + o.min_use_time + info[o.id]['pickup_to_ready'] for o in jobs))
    last_early = max(early) - p.e1_load_time
    first_late = min(late) + service + p.depot_return_unload_time + p.cleaning_duration

    @lru_cache(None)
    def repeat(j, b, other):
        """Price the repeated site j outside a designated trip b.

        Split a same-trip repeat into an outer tour and a loop. If the
        other extra visit is inside the loop it can absorb service time,
        but its location must also be reached. A negative index denotes
        no other visit (-1) or an unknown extra location (-2).
        """
        x = sites[j]
        bit = 1 << j
        rest = full ^ bit ^ b
        middle = rest
        best = inf
        while True:
            outer = (rest ^ middle) | bit
            def loop(mask, count):
                price = route(x, x, mask) if mask else 0.
                km = route(x, x, mask, True) if mask else 0.
                return max(price, km + tick * (lag[j] - handling[middle] - count*service))

            portion = min(loop(middle, 0), closed[middle | bit] + extra)
            if other != -1:
                more = middle | (1 << other) if other >= 0 and other != j else middle
                portion = min(portion, loop(more, 1))
            best = min(best, closed[outer] + portion)
            if not middle:
                break
            middle = (middle-1) & rest
        return max(0., best + (closed[b]+extra if b else 0.) - tour)

    # With only two actual trips, every link runs between them. Three
    # extra visits then consist of two pickups and one drop or vice versa.
    # At least one possible return site and one possible replenishment
    # site must be cheap enough, and all required boxes must fit the clock.
    cheap = [j for j in range(n) if repeat(j, 0, -2) < extra]
    if cheap:
        c = sorted(t for j in cheap for t in clean[j])
        u = sorted((t for j in cheap for t in issue[j]), reverse=True)
        if len(c) >= required and c[required-1] <= u[required-1]:
            ceiling = min(ceiling, visit)

    # Exactly two extras. If both are pickups, all reused boxes originate
    # there. Choose the last receiving trip b. Its sites are disjoint from
    # the donors (each site gets exactly one delivery). All these boxes
    # must be clean by its departure. Reverse the argument for two drops.
    limits = {}
    for b in range(1, full):
        depart, back = windows(b, problem.depot)
        limits[b] = (depart - p.e1_load_time,
                     back + p.depot_return_unload_time + p.cleaning_duration)

    def same_kind():
        best = ceiling
        donors = [(j,) for j in range(n)] + list(combinations(range(n), 2))
        for group in donors:
            c = sorted(t for j in group for t in clean[j])
            if len(c) < required:
                continue
            u = sorted((t for j in group for t in issue[j]), reverse=True)
            mask = sum(1 << j for j in group)
            for b, (out, back) in limits.items():
                if b & mask or closed[b] + closed[full ^ b] - tour + extra >= best:
                    continue
                if c[required-1] > out and u[required-1] < back:
                    continue
                if len(group) == 1:
                    value = repeat(group[0], b, -2)
                else:
                    j, k = group
                    value = max(repeat(j, b, k), repeat(k, b, j))
                best = min(best, value)
        return best

    # One extra pickup and one extra drop. Separate the links which
    # finish on a first drop (early) or start on a last pickup (late).
    # No link can do both. If both kinds occur, their detours lie on
    # disjoint truck trips. Either kind needs another trip b.
    def both_ends():
        pickup = drop = inf
        for j in range(n):
            for b, (out, back) in limits.items():
                if b & (1 << j):
                    continue
                # An extra drop may occur at another site, so the first
                # delivery there need only meet the earliest deadline.
                if clean[j][0] <= out:
                    pickup = min(pickup, repeat(j, b, -1))
                if issue[j][0] >= back:
                    drop = min(drop, repeat(j, b, -1))
        return pickup + drop

    # If only early links and direct links occur, the extra pickup must
    # have cleaned all required boxes by an early departure. For only
    # late and direct links the extra drop follows a late return. If all
    # links are direct, either endpoint may force a repeat, or neither.
    def one_end():
        best = ceiling
        for j in range(n):
            if len(clean[j]) < required:
                continue
            c, u = clean[j][required-1], issue[j][required-1]
            if c <= last_early or u >= first_late:
                best = min(best, repeat(j, 0, -2))
            for k in range(n):
                if len(issue[k]) < required or c > issue[k][required-1]:
                    continue
                # The two linked visits are on distinct trips in this
                # order. A late mark on the first and an early mark on the
                # second cannot coexist. At least one repeat is chargeable.
                left = repeat(j, 0, -1)
                right = repeat(k, 0, -1)
                needed = min(left, right)
                if issue[k][required-1] < first_late:
                    needed = left
                if c > last_early:
                    needed = max(needed, right)
                best = min(best, needed)
        return best

    value = min(ceiling, same_kind(), both_ends(), one_end())
    repeat.cache_clear()
    return value
