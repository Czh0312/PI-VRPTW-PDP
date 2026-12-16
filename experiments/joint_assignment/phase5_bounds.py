"""Post-run bounds for the actual warehouse commitments in the Jakarta comparison."""
from collections import defaultdict
from functools import lru_cache
from math import fsum

import numpy as np

from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import _closure, _cover, _pool_floor, _safe, bound_info, site_floors
from models.routing.model_6.exact.mileage import mileage_limits
from .common import BOX, K1, K2, PROFILE, WASH


def stock_floor(p, physical):
    """A box is busy around its delivery. Integrate unavoidable usage over each interval."""
    spans = []
    for o in p.orders:
        b = physical['orders'][o.id]
        pre = b['issue_to_delivery'] + b['transfer_to_customer']
        post = o.service_time + o.min_use_time + b['pickup_to_ready'] + b['ready_to_clean']
        lo, hi = b['delivery_lb'], o.delivery_window[1]
        spans.append((lo-pre, lo+post, hi-pre, hi+post))
    # The overlap is unimodal as the busy interval shifts. It suffices to
    # check the two extreme delivery times against each candidate interval.
    ticks = np.unique(spans)
    i, j = np.triu_indices(len(ticks), 1)
    a, b = ticks[i], ticks[j]
    unavoidable = np.zeros(len(i), dtype=np.int64)
    for x, y, u, v in spans:
        early = np.minimum(b, y) - np.maximum(a, x)
        late = np.minimum(b, v) - np.maximum(a, u)
        unavoidable += np.maximum(0, np.minimum(early, late))
    return max(_pool_floor(p, physical), int(((unavoidable + b-a-1)//(b-a)).max()))


def truck_floor(p, physical, d):
    """Cut each truck's entire day at the same time; shortcut on either side."""
    sites = sorted({o.satellite for o in p.orders})
    windows = [(1 << sites.index(o.satellite), physical['orders'][o.id]) for o in p.orders]

    @lru_cache(None)
    def path(node, remaining, reverse):
        if not remaining:
            return 0.
        return min((d[s][node] if reverse else d[node][s]) + path(s, remaining ^ (1 << j), reverse)
                   for j, s in enumerate(sites) if remaining & (1 << j))

    @lru_cache(None)
    def cover(mask, trucks, reverse):
        if trucks == 1 or not mask:
            return path(p.depot, mask, reverse)
        best, part = path(p.depot, mask, reverse), mask
        while part:
            # The vehicle labels do not matter. Include the first site on this path.
            if part & (mask & -mask):
                best = min(best, path(p.depot, part, reverse) + cover(mask ^ part, trucks-1, reverse))
            part = (part-1) & mask
        return best

    lower = 0.
    for t in {b[k] for _, b in windows for k in ('e1_delivery_ub', 'ready_lb')}:
        early = late = 0
        for bit, b in windows:
            if b['e1_delivery_ub'] <= t:
                early |= bit
            if b['ready_lb'] >= t:
                late |= bit
        count = p.fleet.e1_count
        lower = max(lower, cover(early, count, False) + cover(late, count, True))
    return _safe(lower)


def van_floor(p, d):
    """Drop pickups and cover only deliveries belonging to each locked site."""
    by_site = defaultdict(list)
    for o in p.orders:
        by_site[o.satellite].append(o.customer)
    total = 0.
    for s, group in by_site.items():
        matrix = [[d[s][x]+d[x][s] if i == j else
                   min(d[s][x]+d[x][y]+d[y][s], d[s][y]+d[y][x]+d[x][s])/2
                   for j, y in enumerate(group)] for i, x in enumerate(group)]
        total += _cover(matrix)
    return _safe(total)


def policy_bounds(p):
    """Return the free bounds and a memoized bound for any actual locked mapping."""
    if (not p.free_assignment or p.cost_profile.hash != PROFILE.hash or
            not 2*p.fleet.container_volume <= p.fleet.e2_volume_cap < 3*p.fleet.container_volume-1e-6):
        raise ValueError('Expected the free Jakarta M6 and two-box vans')
    physical = physical_bounds(p)
    floors = site_floors(p, physical)
    free = bound_info(p, floors)
    constants = WASH*p.total
    free['total_cost'] = max(free['total_cost'], free['transport'] + BOX*stock_floor(p, physical) + constants)
    subsets = {row[0]: row for row in floors[1]}
    d = _closure(p)

    @lru_cache(None)
    def bound(pairs):
        fixed = p.assigned(dict(pairs))
        active = {o.satellite for o in fixed.orders}
        mask = sum(1 << j for j, s in enumerate(p.satellites) if s in active)
        _, truck, _, _, subtotal = subsets[mask]
        limits = physical_bounds(fixed)
        minimum = stock_floor(fixed, limits)
        mileage = mileage_limits(fixed, minimum)
        if not mileage:
            raise ValueError('The locked stock lower bound already exceeds the tested cap')
        by_pool, radial = mileage
        truck = max(truck, truck_floor(fixed, limits, d))
        van = max(radial, van_floor(fixed, d))
        joint = min(K1*max(km, truck) + BOX*pool for pool, km in by_pool.items())
        return max(free['total_cost'], subtotal + constants, fsum((joint, K2*van, constants)))

    return free, lambda assignment: bound(tuple(sorted(assignment.items())))
