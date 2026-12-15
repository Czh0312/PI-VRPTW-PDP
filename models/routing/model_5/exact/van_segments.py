"""Multi-piece inequalities for the continuous M5 van projection.

Only coefficients for small neighborhoods are computed here. The original
MILP selects all trips, calendar events, stock levels and vehicle sequences.
"""
from functools import lru_cache
from math import inf
from typing import NamedTuple

import numpy as np

from models.common.gurobi_disjunction import check_deadline


class Boundary(NamedTuple):
    pickup_only: dict      # enters from an earlier window with no local delivery
    delivery_only: dict    # leaves for a later window with no local pickup
    first_window: bool
    last_window: bool


@lru_cache(maxsize=3)
def _partitions(n):
    """Unordered partitions of six, eight or ten labeled events by piece count."""
    if n not in (3, 4, 5):
        raise ValueError('expected three to five orders')

    def split(mask):
        if not mask:
            yield ()
            return
        # Require the lowest remaining bit in the next piece to break symmetry.
        anchor = mask & -mask
        subset = mask
        while subset:
            if subset & anchor:
                for rest in split(mask ^ subset):
                    yield (subset, *rest)
            subset = (subset-1) & mask

    parts = [[] for _ in range(2*n)]
    for masks in split((1 << (2*n))-1):
        parts[len(masks)-1].append(masks)
    return tuple(np.asarray(group, dtype=np.intp) for group in parts)


def _fragments(problem, items, deadline=None, *, max_prefixes=350000):
    """Lower costs for uninterrupted local pieces, including partial orders.

    Each row of a frontier is one feasible prefix. Bits 0..n-1 represent
    deliveries and n..2n-1 pickups. Work on at most ten events. If the
    frontier gets too large, discard this neighborhood's entire price table.
    """
    n = len(items)
    if n not in (3, 4, 5):
        raise ValueError('expected three to five orders')
    check_deadline(deadline)
    nodes = [o.customer for o in items]
    dist = np.asarray([[problem.distance(a, b) if i != j else 0. for j, b in enumerate(nodes)]
                       for i, a in enumerate(nodes)])
    travel = np.asarray([[problem.travel(a, b) if i != j else 0 for j, b in enumerate(nodes)]
                         for i, a in enumerate(nodes)])
    service = np.asarray([o.service_time for o in items])
    wait = service + [o.min_use_time for o in items]
    early = np.asarray([o.delivery_window[0] for o in items])
    until = np.asarray([o.pickup_window[1] for o in items])
    latest = np.minimum([o.delivery_window[1] for o in items], until-wait)
    ready = np.maximum([o.pickup_window[0] for o in items], early+wait)
    lo = np.concatenate((early, ready))
    hi = np.concatenate((latest, until))
    bits = 1 << np.arange(n)
    f = problem.fleet
    boxes = np.asarray([o.count for o in items])
    mass = boxes*f.container_weight + [o.goods_weight for o in items]
    tight = mass.sum() > f.e2_weight_cap or boxes.sum()*f.container_volume > f.e2_volume_cap

    # Index by mask and both endpoints. Keep different orders at the same
    # address distinct. Prices depend only on this triple, not the prefix.
    best = np.full((1 << (2*n), n, n), inf)
    masks = head = tail = now = np.array([0])
    release = ready[None, :]
    km = peak_weight = peak_boxes = empties = np.array([0.])
    total = 0
    for depth in range(2*n):
        check_deadline(deadline)
        picked = masks >> n
        # A pickup may refer to a delivery outside this piece. A delivery
        # cannot follow its own pickup, even if both times can coincide.
        send = ((masks | picked)[:, None] & bits) == 0
        take = (picked[:, None] & bits) == 0
        row, task = np.nonzero(np.concatenate((send, take), axis=1))
        delivery, i = task < n, task % n
        start = np.where(delivery, lo[task], release[row, i])
        if depth:
            start = np.maximum(start, now[row]+travel[tail[row], i])
        ok = start <= hi[task]
        if tight:
            # New deliveries have been on board for the entire prefix.
            # A pickup affects only the new endpoint (plus future goods).
            back = empties[row]+np.where(delivery, 0, boxes[i])
            weight = np.maximum(peak_weight[row]+np.where(delivery, mass[i], 0),
                                back*f.container_weight)
            count = np.maximum(peak_boxes[row]+np.where(delivery, boxes[i], 0), back)
            ok &= ((weight <= f.e2_weight_cap+1e-6)
                   & (count*f.container_volume <= f.e2_volume_cap+1e-6))
            peak_weight, peak_boxes, empties = weight[ok], count[ok], back[ok]
        if not ok.any():
            break
        total += int(ok.sum())
        if total > max_prefixes:
            return {}
        row, task, i, delivery, start = (v[ok] for v in (row, task, i, delivery, start))
        release = release[row]
        served = i[delivery]
        release[delivery, served] = np.maximum(ready[served], start[delivery]+wait[served])
        now = start+service[i]
        masks = masks[row] | (1 << task)
        km = km[row]+dist[tail[row], i] if depth else km[row]
        head = head[row] if depth else i
        tail = i
        np.minimum.at(best, (masks, head, tail), km)

    masks, head, tail = np.nonzero(np.isfinite(best))
    return dict(zip(zip(head, tail, masks), best[masks, head, tail]))


def _supports(values):
    """Lower supporting lines touching one or two pieces, safe for all counts."""
    points = [(r, v) for r, v in enumerate(values, 1) if v < inf]
    hull = []
    for r, value in points:
        while len(hull) >= 2:
            (a, x), (b, y) = hull[-2:]
            if (y-x)*(r-b) < (value-y)*(b-a):
                break
            hull.pop()
        hull.append((r, value))
    for (a, x), (b, y) in zip(hull, hull[1:]):
        if a > 2:
            break
        slope = (y-x)/(b-a)
        offset = min(v-slope*r for r, v in points)
        if offset > 1e-8 or slope > 1e-8:
            yield offset, slope


def _bounds(problem, items, outside, boundary, deadline):
    """Price entry and exit nodes without assuming a metric or common depot legs."""
    n = len(items)
    visits = _fragments(problem, items, deadline)
    if not visits:
        return
    s = items[0].satellite
    nodes = [o.customer for o in items]
    neighbors = [s]+[o.customer for o in outside]
    left = [problem.distance(s, i) for i in nodes]
    right = [problem.distance(i, s) for i in nodes]
    near_in = [min(problem.distance(j, i) for j in neighbors) for i in nodes]
    near_out = [min(problem.distance(i, j) for j in neighbors) for i in nodes]
    # Nonnegative endpoint coefficients are arbitrary. These few choices
    # capture both short connections and expensive legs to the satellite.
    half_in, half_out = [v/2 for v in left], [v/2 for v in right]
    prices = [(near_in, near_out, True), (left, right, True),
              (half_in, half_out, False), (half_in, half_out, True)]

    # An exempt entry is possible only on an all-pickup piece. Similarly
    # an exempt exit requires all deliveries. Grant those exemptions even
    # when the surrounding trip would in fact forbid them.
    heads, tails, masks = np.asarray(list(visits), dtype=np.intp).T
    km = np.fromiter(visits.values(), dtype=float)
    no_delivery = (masks & ((1 << n)-1)) == 0
    no_pickup = (masks >> n) == 0
    seen = set()
    for left, right, discount in prices:
        check_deadline(deadline)
        key = tuple(left), tuple(right), discount
        if key in seen:
            continue
        seen.add(key)
        a, b = np.asarray(left)[heads], np.asarray(right)[tails]
        if discount and not boundary.first_window:
            a[no_delivery] = 0.
        if discount and not boundary.last_window:
            b[no_pickup] = 0.
        table = np.full(1 << (2*n), inf)
        np.minimum.at(table, masks, km+a+b)
        values = [float(table[parts].sum(axis=1).min()) for parts in _partitions(n)]
        lines = tuple(_supports(values))
        if lines:
            yield left, right, discount, lines


def add_piece_rows(problem, model, orders, ids, outside, degree, x, active, pieces,
                   boundary, cache, deadline):
    """All constants are scaled by the current stock-band weight."""
    from gurobipy import quicksum

    if len(ids) not in (3, 4, 5):
        return
    items = [orders[i] for i in ids]
    key = 'fragments', tuple(o.id for o in items)
    if key not in cache:
        cache[key] = list(_bounds(problem, items, [orders[i] for i in outside], boundary, deadline))
    km = quicksum(problem.distance(orders[i].customer, orders[j].customer)*x[i, j]
                  for i in ids for j in ids if i != j)
    entry = [degree[i]-quicksum(x[j, i] for j in ids if i != j) for i in ids]
    exit_ = [degree[i]-quicksum(x[i, j] for j in ids if i != j) for i in ids]
    for left, right, discount, lines in cache[key]:
        value = km + quicksum(v*d for v, d in zip(left, entry))
        value += quicksum(v*d for v, d in zip(right, exit_))
        if discount:
            value -= quicksum(a*boundary.pickup_only[i]+b*boundary.delivery_only[i]
                              for a, b, i in zip(left, right, ids))
        for offset, slope in lines:
            model.addConstr(value >= offset*active+slope*pieces)


def add_fleet_rows(problem, model, orders, rank, first, degree, x, active):
    """A trip bridging a window without stopping still occupies one van."""
    from gurobipy import quicksum

    p = problem.operating_policy
    vehicles = problem.fleet.e2_per_sat_count
    if not orders:
        return
    site = orders[0].satellite
    if vehicles*p.e2_max_trips_per_vehicle < 2*len(orders):
        model.addConstr(first.sum() <= vehicles*p.e2_max_trips_per_vehicle*active)
    for g in sorted(set(rank.values())):
        ids = [i for i in rank if rank[i] == g]
        before = [i for i in rank if rank[i] < g]
        after = [i for i in rank if rank[i] > g]
        if 2*(len(ids)+min(len(before), len(after))) <= vehicles:
            continue
        available = vehicles*active-quicksum(x[i, j] for i in before for j in after)
        items = [orders[i] for i in ids]
        width = (max(o.pickup_window[1]+o.service_time for o in items)
                 - min(o.delivery_window[0] for o in items))
        gap = (min(problem.travel(o.customer, site) for o in items)
               + p.e2_return_unload_time+p.e2_turnaround_time
               + min(problem.travel(site, o.customer) for o in items))
        internal = [(i, j) for i in ids for j in ids if i != j]
        trips = quicksum(degree[i] for i in ids)-quicksum(x[a] for a in internal)
        limit = p.e2_max_trips_per_vehicle
        step = min(o.service_time for o in items)+gap
        if step > 0:
            limit = min(limit, max(1, (width+gap)//step))
        model.addConstr(trips <= limit*available)
        # Only the first trip of each available vehicle gets a free start.
        elapsed = quicksum(2*orders[i].service_time*active
                           + orders[i].min_use_time*(2*active-degree[i]) for i in ids)
        elapsed += quicksum(problem.travel(orders[i].customer, orders[j].customer)*x[i, j]
                            for i, j in internal)
        model.addConstr(elapsed+gap*trips <= (width+gap)*available)
