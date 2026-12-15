"""Time and mileage inequalities for one satellite in one separated time window.

These are continuous witnesses and coefficients in the original M5 model.
No route, calendar or vehicle choice is made here.
"""
from collections import defaultdict
from functools import lru_cache
from math import inf

import numpy as np

from models.common.gurobi_disjunction import check_deadline


def needs_clock(n, lowest):
    """Share the split-visit budget with the arc clock wherever it is built."""
    return (6 if lowest else 8) <= n <= 10


def _clock_rows(problem, model, items, ids, degree, x, boundary, active):
    """Conserve service time at an order, including its second visit if split."""
    import gurobipy as gp

    origin = min(o.delivery_window[0] for o in items)
    earliest, latest, due, ready = {}, {}, {}, {}
    for i, o in zip(ids, items):
        earliest[i] = o.delivery_window[0]-origin
        latest[i] = o.pickup_window[1]+o.service_time-origin
        due[i] = min(o.delivery_window[1]+o.service_time,
                     o.pickup_window[1]-o.min_use_time)-origin
        ready[i] = max(o.pickup_window[0]-origin,
                       earliest[i]+o.service_time+o.min_use_time)

    arrivals, departures = defaultdict(list), defaultdict(list)
    early, late = defaultdict(list), defaultdict(list)
    for i, o in zip(ids, items):
        base = earliest[i]+o.service_time
        for j, other in zip(ids, items):
            if i == j:
                continue
            arc = x[i, j]
            hop = problem.travel(o.customer, other.customer)
            limit = min(latest[i], latest[j]-other.service_time-hop)
            if limit < base:
                model.addConstr(arc == 0)
                continue
            # The same ordered pair can occur twice. Add departure times
            # over all traversals, measuring each relative to base.
            extra = model.addVar()
            model.addConstr(extra <= (limit-base)*arc)
            departures[i].append(extra+base*arc)
            arrivals[j].append(extra+(base+hop)*arc)

            # Only a split delivery can leave before pickup is possible.
            # Only a split pickup can arrive after delivery is due.
            sent = model.addVar()
            early[i].append(sent)
            model.addConstr(extra >= (ready[i]+o.service_time-base)*(arc-sent))
            room = due[j]-other.service_time-hop-base
            if room < 0:
                late[j].append(arc)
            else:
                taken = model.addVar()
                late[j].append(taken)
                model.addConstr(extra <= room*arc+(latest[j]-due[j])*taken)
                # A pickup-to-delivery transition that misses the
                # next deadline must instead use a split endpoint.
                if ready[i]+o.service_time+hop > due[j]-other.service_time:
                    model.addConstr(sent+taken>=arc)

    for i, o in zip(ids, items):
        entry = degree[i]-gp.quicksum(x[j, i] for j in ids if j != i)
        exit_ = degree[i]-gp.quicksum(x[i, j] for j in ids if j != i)
        only_p = boundary.pickup_only[i]
        only_d = boundary.delivery_only[i]
        start = gp.quicksum(arrivals[i])+earliest[i]*entry+(ready[i]-earliest[i])*only_p
        end = gp.quicksum(departures[i])+latest[i]*exit_-(latest[i]-due[i])*only_d
        model.addConstr(end-start >= 2*o.service_time*active+o.min_use_time*(2*active-degree[i]))
        model.addConstr(gp.quicksum(early[i])+only_d <= degree[i]-active)
        model.addConstr(gp.quicksum(late[i])+only_p <= degree[i]-active)


@lru_cache(maxsize=2)
def _layers(n):
    """Admissible extensions of subsets of at most fourteen labeled events."""
    if not 1 <= n <= 7:
        raise ValueError('expected one to seven orders')
    masks = np.arange(1 << (2*n), dtype=np.int32)
    sizes = np.fromiter((m.bit_count() for m in range(len(masks))), dtype=np.int8)
    bits = 1 << np.arange(2*n)
    result = []
    for k in range(1, 2*n+1):
        subsets = masks[sizes == k]
        row, last = np.nonzero((subsets[:, None] & bits) != 0)
        target = subsets[row]
        prev = target ^ bits[last]
        # A pickup can be served separately, but cannot precede its own
        # delivery on a piece containing both events.
        ok = (last >= n) | ((prev & (1 << (last % n+n))) == 0)
        result.append((prev[ok], last[ok], target[ok]))
    return result


def _labels(problem, items, deadline):
    """Independent lower estimates for finish, distance and open-entry distance.

    Earlier and cheaper prefixes may differ. A non-adjacent pickup keeps
    only its optimistic opening time. This deliberately relaxes pairing.
    """
    n = len(items)
    levels = _layers(n)
    site = items[0].satellite
    tasks = items*2
    low = np.array([o.delivery_window[0] for o in items] +
                   [max(o.pickup_window[0], o.delivery_window[0]+o.service_time+o.min_use_time)
                    for o in items])
    high = np.array([min(o.delivery_window[1], o.pickup_window[1]-o.service_time-o.min_use_time)
                     for o in items] + [o.pickup_window[1] for o in items])
    service = np.array([o.service_time for o in tasks])
    access = np.array([problem.distance(site, o.customer) for o in tasks])
    back = np.array([problem.distance(o.customer, site) for o in tasks])
    hop = np.array([[problem.travel(u.customer, v.customer) for v in tasks] for u in tasks])
    for i, o in enumerate(items):
        hop[i, i+n] = max(hop[i, i+n], o.min_use_time)
    distance = np.array([[problem.distance(u.customer, v.customer) if i % n != j % n else 0.
                          for j, v in enumerate(tasks)] for i, u in enumerate(tasks)])
    finish = np.full((1 << (2*n), 2*n), inf)
    paid, free = finish.copy(), finish.copy()
    for depth, (prev, last, subset) in enumerate(levels):
        check_deadline(deadline)
        if not depth:
            finish[subset, last] = low[last]+service[last]
            paid[subset, last] = access[last]
            free[subset, last] = 0.
            continue
        arrival = finish[prev]+hop.T[last]
        valid = arrival <= high[last, None]
        keep = valid.any(axis=1)
        if not keep.any():
            break
        prev, last, subset = (v[keep] for v in (prev, last, subset))
        finish[subset, last] = np.maximum(low[last], arrival[keep].min(axis=1))+service[last]
        step = np.where(valid[keep], distance.T[last], inf)
        paid[subset, last] = (paid[prev]+step).min(axis=1)
        free[subset, last] = (free[prev]+step).min(axis=1)
    return paid, free, back


def _split_blocks(n):
    """Stream the largest price table instead of caching every mask pair."""
    if not 1 <= n <= 8:
        raise ValueError('expected one to eight orders')
    masks = np.arange(1 << (2*n), dtype=np.int32)
    sizes = np.fromiter((m.bit_count() for m in range(len(masks))), dtype=np.int8)
    for k in range(1, 2*n+1):
        layer = masks[sizes == k]
        width = 1 << (k-1)
        step = max(1, (1 << 18)//width) if n == 8 else len(layer)
        for offset in range(0, len(layer), step):
            target = layer[offset:offset+step]
            # The complementary block always contains the lowest set bit.
            left = np.zeros((len(target), width), dtype=np.int32)
            rest = target & (target-1)
            for i in range(k-1):
                left[:, 1 << i:2 << i] = left[:, :1 << i]+(rest & -rest)[:, None]
                rest &= rest-1
            yield target, left, target[:, None] ^ left


@lru_cache(maxsize=2)
def _splits(n):
    if not 1 <= n <= 7:
        raise ValueError('expected one to seven orders')
    return list(_split_blocks(n))


def _cover_costs(table, n, deadline):
    """Lower bounds for every residual set of tasks, including the empty set."""
    values = table.copy()
    values[0] = 0.
    blocks = _split_blocks(n) if n == 8 else _splits(n)
    for target, left, right in blocks:
        check_deadline(deadline)
        values[target] = (values[left]+table[right]).min(axis=1)
    return values


def _intercept(table, n, deadline):
    """Bound the sum of adjusted local prices for any number of pieces."""
    return float(_cover_costs(table, n, deadline)[-1])


def _prices(problem, items, boundary, deadline):
    n = len(items)
    paid, free, back = _labels(problem, items, deadline)
    masks = np.arange(len(paid))
    if not boundary.first_window:
        pickup_only = (masks & ((1 << n)-1)) == 0
        paid[pickup_only] = free[pickup_only]
    table = (paid+back).min(axis=1)
    if not boundary.last_window:
        delivery_only = (masks >> n) == 0
        table[delivery_only] = paid[delivery_only].min(axis=1)
    # Price extra pieces at several rates for six orders. Keep just the
    # constant bound for seven, where a pricing pass costs much more.
    radius = float(back.min())
    slopes = (0., radius, -radius, 2*radius) if n == 6 and radius else (0.,)
    lines = [(slope, _intercept(table-slope, n, deadline)) for slope in slopes]
    return not np.isfinite(table[-1]), lines


def add_chains(problem, model, items, ids, degree, x, first, last, inbound, outbound,
               boundary, active, cache, deadline, *, lowest):
    """Use the whole site-window. A subset would have other entry and exit points."""
    import gurobipy as gp

    n = len(items)
    if not 6 <= n <= 10:
        return
    check_deadline(deadline)
    if needs_clock(n, lowest):
        _clock_rows(problem, model, items, ids, degree, x, boundary, active)
    if n > 7:
        return
    key = 'chain_prices', tuple(o.id for o in items), boundary.first_window, boundary.last_window
    if key not in cache:
        cache[key] = _prices(problem, items, boundary, deadline)
    multiple, lines = cache[key]
    site = items[0].satellite
    arcs = [(i, j) for i in ids for j in ids if i != j]
    pieces = gp.quicksum(degree[i] for i in ids)-gp.quicksum(x[edge] for edge in arcs)
    if multiple:
        model.addConstr(pieces >= 2*active)
    # Segment entries minus pickup-only exemptions equal first+inbound
    # by node balance. Use the sparse expression, likewise on exit.
    km = gp.quicksum(problem.distance(site, o.customer)*(first[i]+inbound[i]) +
                     problem.distance(o.customer, site)*(last[i]+outbound[i])
                     for i, o in zip(ids, items))
    km += gp.quicksum(problem.distance(a.customer, b.customer)*x[i, j]
                      for i, a in zip(ids, items) for j, b in zip(ids, items) if i != j)
    for slope, intercept in lines:
        model.addConstr(km >= intercept*active+slope*pieces)
