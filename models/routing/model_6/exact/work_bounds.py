"""Independent lower bounds on paid travel and working time for the full arc model."""
from collections import defaultdict
from functools import lru_cache
from math import ceil, fsum, inf
from time import perf_counter


class BudgetExpired(Exception):
    """The extra relaxation may be omitted without changing the original model."""


def _budget(deadline):
    if perf_counter() >= deadline:
        raise BudgetExpired


def _tour(problem, sites, closure):
    """Shortest round trip in money units. Use shortcuts only for the relaxation."""
    depot = problem.depot
    nodes = (depot, *sites)
    km = problem.distance_cost['e1']
    minute = problem.cost_profile.rates['e1_work_cost_per_minute']
    tick = minute * problem.operating_policy.minutes(1)
    cost = {(a, b): km * problem.distance(a, b) + tick * problem.travel(a, b)
            for a in nodes for b in nodes}
    if closure:
        for k in nodes:
            for i in nodes:
                for j in nodes:
                    cost[i,j] = min(cost[i,j], cost[i,k] + cost[k,j])

    @lru_cache(None)
    def tail(at, pending):
        if not pending:
            return cost[at, depot], ()
        return min((cost[at, site] + value, (site, *seq))
                   for i, site in enumerate(sites) if pending & (1 << i)
                   for value, seq in [tail(site, pending ^ (1 << i))])

    price, path = tail(depot, (1 << len(sites))-1)
    tail.cache_clear()
    return price, path, cost


def _revisit_floor(problem, by_site, physical, edge, tour, tick, extra,
                   vans=None, deadline=inf):
    """Extra charge above two tours, with separate cases by visit count.

    Without a trip crossing the early and late marks, an extra pickup x
    must precede a different delivery trip. Every reissue uses this pickup.
    For an extra drop x the same argument runs backwards on the pickup
    tours. In both cases a nonempty group B is served separately from
    BOTH visits to x. The tours below use the original arc directions.
    """
    sites = tuple(sorted(by_site))
    n = len(sites)
    if n > 8:
        fee = tick * min(problem.service(s) for s in sites)
        return min(2*fee, fee + extra)
    if n < 2:
        return 2 * tick * problem.service(sites[0])
    fleet_time = problem.operating_policy
    depot = problem.depot
    info = physical['orders']
    required = max(1, problem.total - problem.pool_max)
    all_sites = (1 << n)-1
    # A loop may have to wait longer than its drive time. In that
    # case we can still charge its unavoidable distance separately.
    distance = {(i, j): problem.distance_cost['e1'] * problem.distance(i, j)
                for i in sites for j in sites}

    @lru_cache(None)
    def route(home, at, mask, km_only=False):
        arc = distance if km_only else edge
        if not mask:
            return arc[at, home]
        return min(arc[at, s] + route(home, s, mask ^ (1 << i), km_only)
                   for i, s in enumerate(sites) if mask & (1 << i))

    closed = [route(depot, depot, m) for m in range(all_sites+1)]
    handling = [sum(problem.service(s) for i, s in enumerate(sites) if m & (1 << i))
                for m in range(all_sites+1)]
    # B is one receiving (or supplying) trip, not a union of trips.
    # Any remaining trips can be joined to the outer tour by shortcutting
    # their depot returns. B must fit its own time windows at the exchange.
    early = [min(info[o.id]['e1_delivery_ub'] for o in by_site[s]) for s in sites]
    late = [max(info[o.id]['ready_lb'] for o in by_site[s]) for s in sites]

    @lru_cache(None)
    def windows(mask, at):
        if not mask:
            return inf, -inf
        latest, earliest = -inf, inf
        for i, s in enumerate(sites):
            if not mask & (1 << i):
                continue
            left, right = windows(mask ^ (1 << i), s)
            # Choose the first delivery (latest outbound departure)
            # or last pickup (earliest inbound arrival) at this step.
            latest = max(latest, min(early[i], left-problem.service(s)) - problem.travel(at, s))
            earliest = min(earliest, max(late[i], right) + problem.service(s) + problem.travel(s, at))
        return latest, earliest

    best = inf
    spans = {}
    for j, x in enumerate(sites):
        jobs = by_site[x]
        if len(jobs) < required:
            continue
        clean = sorted(info[o.id]['clean_lb'] for o in jobs)[required-1]
        issue = sorted(info[o.id]['issue_ub'] for o in jobs)[-required]
        # Each linked order at x must complete its van round trip
        # between the two visits. Use the required-th shortest interval.
        lag = sorted(info[o.id]['transfer_to_customer'] - problem.service(x)
                     + o.service_time + o.min_use_time + info[o.id]['pickup_to_ready']
                     for o in jobs)[required-1]
        bit = 1 << j
        available = all_sites ^ bit
        b = available
        while b:
            depart, back = windows(b, depot)
            if (depart - fleet_time.e1_load_time < clean and
                    back + fleet_time.depot_return_unload_time + fleet_time.cleaning_duration > issue):
                b = (b-1) & available
                continue
            fee, span = 0., 0
            if (vans and required > 1 and
                    back + fleet_time.depot_return_unload_time + fleet_time.cleaning_duration > issue):
                # The extra visit must be a pickup. Cheap one-van returns
                # may require a longer x-to-x loop than a single order.
                from .return_span import forced_span
                fee, span = forced_span(problem, x, jobs, info, required,
                                        depart-fleet_time.e1_load_time, vans, deadline, spans)
            rest = available ^ b
            middle = rest
            while True:
                outer = (rest ^ middle) | bit
                # Same trip: remove the x-to-x loop, retaining both its
                # distance/time cost and the necessary elapsed-time bound.
                loop = route(x, x, middle) if middle else 0.
                km = route(x, x, middle, True) if middle else 0.
                same = max(loop, km + tick * (lag - handling[middle]))
                if fee and span > lag:
                    same = min(same + fee, max(same, km + tick * (span - handling[middle])))
                # Separate trips: each has to visit x from the depot.
                separate = closed[middle | bit] + extra
                travel = closed[b] + closed[outer] + min(same, separate)
                best = min(best, travel - tour + tick * problem.service(x) + extra)
                if not middle:
                    break
                middle = (middle-1) & rest
            b = (b-1) & available
    two = 2 * tick * min(problem.service(s) for s in sites)
    if best > two and required > 1:
        from .exchange import extra_travel
        more = extra_travel(problem, sites, by_site, info, required, tick, extra, tour,
                            route, closed, handling, windows, early, late)
        two += more
    best = min(best, two)
    route.cache_clear()
    windows.cache_clear()
    return best


def _truck_floor(problem, by_site, physical, vans=None, deadline=inf):
    """Price two closed tours only when their intervening time pays for a split.

    Mark one mandatory early drop and one late collection at every satellite.
    Each route spanning the two sets can be cut after its last marked drop
    and before its first marked collection. Between these marks, even the
    time charge alone has to pay for a return, a new trip and its home legs.
    """
    p, depot = problem.operating_policy, problem.depot
    rate = problem.cost_profile.rates
    tick = rate['e1_work_cost_per_minute'] * p.minutes(1)
    sites = tuple(sorted(by_site))
    tour, _, edge = _tour(problem, sites, True)
    early = {s: min(physical['orders'][o.id]['e1_delivery_ub'] for o in group)
             for s, group in by_site.items()}
    late = {s: max(physical['orders'][o.id]['ready_lb'] for o in group)
            for s, group in by_site.items()}
    extra = rate['e1_trip_cost'] + tick * p.depot_return_unload_time
    margin = min(tick * (late[b] - early[a] - problem.service(a))
                 - edge[a, depot] - edge[depot, b] - extra
                 for a in sites for b in sites)
    split = margin >= 1e-7
    # Without that separation we can still charge all marked handling,
    # a single closed tour, one dispatch and one active vehicle.
    cost = tick * (2*sum(problem.service(s) for s in sites) + p.e1_load_time)
    cost += (1 + int(split)) * (tour + extra) + rate['e1_vehicle_cost_per_cycle']
    # Reissuing a clean box requires another loaded departure. If any
    # actual trip spans both kinds of mark, the cut has at least margin
    # left over. Otherwise the first linked pickup or the subsequent drop
    # needs an unmarked visit (all early marks precede all late marks).
    # With only two trips BOTH must be unmarked, or there is a third
    # trip paying its own unload and dispatch charge.
    reuse = tick * p.e1_load_time
    if split:
        detour = _revisit_floor(problem, by_site, physical, edge, tour, tick, extra, vans, deadline)
        reuse += max(0., min(margin, detour))
    return cost, split, reuse


def _two_boxes(problem):
    f = problem.fleet
    # Three empties must exceed at least one capacity. Full boxes are no lighter.
    return (3*f.container_volume > f.e2_volume_cap + 1e-6 or
            3*f.container_weight > f.e2_weight_cap + 1e-6)


def _local_costs(problem, site, orders, deadline, long_trips=None):
    """Cheapest possible charge for each subset of a single trip (<= 4 actions).

    With two slots, at most two deliveries leave the site and two empties
    come back. For each order of the actions the earliest service as a
    function of departure t has form max(t + offset, release). Propagate
    that form through both travel and customer use, and the latest possible
    departure through all upper windows. This allows free choice of departure
    and drops all cross-trip dependencies, including the vehicle identity.
    """
    p = problem.operating_policy
    rates = problem.cost_profile.rates
    tick = p.minutes(1)*rates['e2_work_cost_per_minute']
    km = problem.distance_cost['e2']
    n = len(orders)
    locations = [o.customer for o in orders] + [site]
    drive = [[problem.travel(a, b) for b in locations] for a in locations]
    distance = [[problem.distance(a, b)*km for b in locations] for a in locations]
    actions = [(1 << (2*i+k), i, k, lo, hi, o.service_time, o.min_use_time)
               for i,o in enumerate(orders)
               for k,(lo,hi) in enumerate((o.delivery_window, o.pickup_window))]
    handling = rates['e2_trip_cost'] + tick*p.e2_return_unload_time
    costs = {}
    lag = min(o.min_use_time + o.service_time for o in orders)
    delivery = [None] * n

    def extend(mask, at, drops, picks, peak, offset, release, latest, charge, first_drive):
        if at == n or drops + picks == 1:
            _budget(deadline)
        for bit, j, pickup, lo, hi, service, use in actions:
            if mask & bit:
                continue
            nd = drops + (1-pickup)
            np = picks + pickup
            # At departure all deliveries, including future ones, are aboard.
            high = max(peak, np-nd)
            if nd + high > 2:
                continue
            if not pickup and mask & (bit << 1) and (service or use):
                continue
            travel = drive[at][j]
            initial = travel if at == n else first_drive
            a, b = offset + travel, max(lo, release + travel)
            if pickup and delivery[j] is not None:
                left, right = delivery[j]
                a, b = max(a, left+use), max(b, right+use)
            last = min(latest, hi-a)
            if b > hi:
                continue
            a += service
            b += service
            dist = charge + distance[at][j]
            bill = (handling + dist + distance[j][n] +
                    tick * (max(a, b-last) + drive[j][n] + (p.e2_dispatch_prep_time if nd else 0)))
            new = mask | bit
            if bill < costs.get(new, inf):
                costs[new] = bill
            if long_trips is not None and nd and np:
                # A trip with service-start span >= lag must also pay for
                # the home legs, last service, dispatch and unloading.
                extended = max(bill, handling + dist + distance[j][n] + tick *
                               (initial + lag + service + drive[j][n] + p.e2_dispatch_prep_time))
                if extended < long_trips.get(new, inf):
                    long_trips[new] = extended
            if nd+np < 4:
                if not pickup:
                    delivery[j] = a,b
                extend(new, j, nd, np, high, a, b, last, dist, initial)
                if not pickup:
                    delivery[j] = None
    extend(0, n, 0, 0, 0, 0, -inf, inf, 0., 0)
    return costs


def _cover(costs, n, deadline):
    """Exact partition on small components. Fall back to feasible action prices."""
    rows = [[] for _ in range(n)]
    links = [0]*n
    for mask, cost in costs.items():
        # Replacing this route by two cheaper subsets is allowed in the
        # relaxation. No such deletion is made in the actual arc model.
        first = mask & -mask
        half = (mask-1) & mask
        while half:
            if (half & first and
                    costs.get(half, inf) + costs.get(mask ^ half, inf) <= cost):
                break
            half = (half-1) & mask
        if half:
            continue
        rest = mask
        while rest:
            bit = rest & -rest
            j = bit.bit_length()-1
            links[j] |= mask
            rows[j].append((mask, cost))
            rest ^= bit

    @lru_cache(None)
    def exact(mask):
        if not mask:
            return 0.
        if exact.cache_info().misses % 512 == 0:
            _budget(deadline)
        i = (mask & -mask).bit_length()-1
        return min(c + exact(mask ^ group) for group, c in rows[i] if group & mask == group)

    todo = (1 << n)-1
    value = 0.
    while todo:
        _budget(deadline)
        group = 0
        frontier = todo & -todo
        while frontier:
            bit = frontier & -frontier
            group |= bit
            frontier = (frontier | links[bit.bit_length()-1]) & ~group
        todo ^= group
        if group.bit_count() <= 18:
            value += exact(group)
            exact.cache_clear()
        else:
            # For every surviving trip, the sum of the following prices
            # is at most its cost. Dominated trips have the same property.
            value += fsum(min(c / mask.bit_count() for mask, c in rows[i])
                          for i in range(n) if group & (1 << i))
    return value


def _split_price(prices, parts, allowance):
    """Give disjoint replacement sets a combined charge <= allowance."""
    total = sum(prices.get(part, 0.) for part in parts)
    factor = min(1., allowance/total) if total else 1.
    for part in parts:
        prices[part] = prices.get(part, 0.) * factor


def _ordered_cover(costs, long_trips, orders, deadline, pattern=None):
    """Lower bound from necessary pickup dependencies between short trips.

    A short trip spans strictly less than the smallest delivery-to-pickup
    lag, measured between service starts. Its pickups must have been
    delivered by trips whose first service is strictly earlier. Long mixed
    trips are replaced by a delivery group at the beginning and a pickup
    group at the end. Their two prices are reduced, if necessary, so that
    they never cost more than the original long trip.
    """
    n = len(orders)
    dmask = sum(1 << (2*i) for i in range(n))
    pmask = dmask << 1
    prices = {m: c for m,c in costs.items() if not (m & (m >> 1) & dmask)}
    # A pure projection may itself span distant windows. Two independent
    # singles are always an allowed alternative in this relaxation.
    # Cap its charge before allocating any discount to the other part.
    for m, price in prices.items():
        if m.bit_count() == 2 and not (m & dmask and m & pmask):
            bit = m & -m
            prices[m] = min(price, prices[bit] + prices[m ^ bit])
    for m, c in long_trips.items():
        _split_price(prices, (m & dmask, m & pmask), c)

    # Split large local problems between orders, never between an order's
    # two actions. Project a crossing trip into each group, with the same
    # price safeguard. All projected precedence relations are retained.
    def divide(index):
        if len(index) <= 7:
            yield sum(3 << (2*i) for i in index)
            return
        def gap(j):
            return (orders[index[j]].delivery_window[0]-orders[index[j-1]].delivery_window[0],
                    -abs(2*j-len(index)))
        cut = max(range(1, len(index)), key=gap)
        yield from divide(index[:cut])
        yield from divide(index[cut:])

    groups = list(divide(sorted(range(n), key=lambda i: orders[i].delivery_window)))
    parts = {group: {} for group in groups}
    for mask, amount in prices.items():
        for group in groups:
            if mask & group == mask:
                parts[group][mask] = amount
                break
    for mask, amount in prices.items():
        projections = [(g, g & mask) for g in groups if g & mask]
        if len(projections) > 1:
            val = {m: parts[g].get(m, 0.) for g,m in projections}
            _split_price(val, tuple(val), amount)
            for g, m in projections:
                parts[g][m] = val[m]

    def minimum(group, columns):
        moves = []
        for mask,c in columns.items():
            sub = (mask-1) & mask
            while sub and columns.get(sub, inf) + columns.get(mask ^ sub, inf) > c:
                sub = (sub-1) & mask
            if not sub:
                moves.append((mask, (mask & pmask) >> 1, c))

        @lru_cache(None)
        def tail(left):
            if left == 0:
                return 0.
            if tail.cache_info().misses % 512 == 0:
                _budget(deadline)
            return min(price + tail(left ^ m) for m, need, price in moves
                       if (left & m) == m and not (left & need))
        value = tail(group)
        if pattern is not None:
            # Reconstruct a relaxed partition. The route generator must
            # independently schedule and price any use of these masks.
            left = group
            while left:
                _, mask = min((price + tail(left ^ m), m) for m, need, price in moves
                              if (left & m) == m and not (left & need))
                pattern.append(tuple(tuple(o.id for i, o in enumerate(orders)
                                           if mask & (1 << (2*i+k))) for k in (0, 1)))
                left ^= mask
        tail.cache_clear()
        return value

    total = 0.
    for group, columns in parts.items():
        _budget(deadline)
        total += minimum(group, columns)
    return total


def service_bound(problem, physical, deadline, patterns=None):
    """Return the combined nonconstant cost floor or None if out of scope."""
    if problem.objective_mode != 'total_cost' or not _two_boxes(problem):
        return None
    rates = problem.cost_profile.rates
    if not rates['e2_work_cost_per_minute']:
        return None
    by_site = defaultdict(list)
    for order in problem.orders:
        by_site[order.satellite].append(order)
    if len(by_site) > 10 or max(map(len, by_site.values())) > 14:
        return None
    try:
        _budget(deadline)
        vans = {}
        for site, orders in by_site.items():
            orders.sort(key=lambda o: (o.delivery_window, o.pickup_window, o.id))
            long_trips = {}
            costs = _local_costs(problem, site, orders, deadline, long_trips)
            simple = _cover(costs, 2*len(orders), deadline)
            pattern = [] if patterns is not None else None
            ordered = _ordered_cover(costs, long_trips, orders, deadline, pattern)
            if patterns is not None:
                patterns[site] = pattern
            needed = ceil(len(orders) / (2 * problem.operating_policy.e2_max_trips_per_vehicle))
            vans[site] = (max(simple, ordered)
                          + rates['e2_vehicle_cost_per_cycle'] * needed)
        truck, split, reuse = _truck_floor(problem, by_site, physical, vans, deadline)
        _budget(deadline)
    except BudgetExpired:
        return None
    # The no-reuse branch necessarily buys all boxes. Any smaller pool
    # pays for an additional issuance. Only the latter branch is possible
    # when the caller has already imposed a strict stock limit.
    base = truck + fsum(vans.values())
    unit = rates['container_pool_cost_per_period']
    holding = physical['pool_lower_bound'] * unit
    with_reuse = base + reuse + holding
    without_reuse = base + problem.total * unit
    total = with_reuse if problem.pool_max < problem.total else min(without_reuse, with_reuse)
    safe = 1. - 1e-9
    return dict(total=total*safe, truck=truck, separate_tours=split, vans=vans, pool=holding,
                reuse_extra=reuse, with_reuse=with_reuse*safe, without_reuse=without_reuse*safe)
