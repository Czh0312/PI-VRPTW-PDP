"""Static stock and trip cuts for M5. Times use the original input clock.

Every row is redundant for integer solutions. Lazy = -1 registers a Gurobi
user cut, so the solver can choose whether to add it to the relaxation.
"""
import math
from itertools import combinations
from typing import NamedTuple

from models.common.gurobi_disjunction import check_deadline


class Window(NamedTuple):
    site: str
    quantity: int
    due: int          # latest possible batch loading
    returned: int     # earliest possible E2 return to the satellite
    clean: int        # earliest possible release of clean boxes at the depot


def _thresholds(rows, sites):
    """Stock required if no batch touches the group in a given interval."""
    group = [r for r in rows if r.site in sites]
    ticks = sorted({r.due for r in rows})
    required = {t: sum(r.quantity for r in rows if r.due <= t < r.clean) for t in ticks}
    delivery, pickup = {}, {}
    for j, hi in enumerate(ticks):
        for lo in ticks[:j]:
            # No delivery batch load in (lo, hi] means all loads due there
            # occurred by lo. Add only boxes not yet clean then.
            delivery[lo, hi] = required[lo] + sum(
                r.quantity for r in group if lo < r.due <= hi and r.clean > lo)
        for lo in [None, *ticks[:j]]:
            # With no pickup cutoff in (lo, hi], boxes not back at the site
            # by lo cannot be reused by hi. Exclude those already in required.
            pickup[lo, hi] = required[hi] + sum(
                r.quantity for r in group if r.due <= hi and r.clean <= hi
                and (lo is None or r.returned > lo))
    return ticks, delivery, pickup, min(r.due for r in group), max(r.returned for r in group)


def _visits(table, stock):
    """Count pairwise disjoint intervals requiring a delivery or a pickup."""
    ticks, delivery, pickup, first_due, last_return = table
    right = ticks[-1]
    loads = 0
    for lo in reversed(ticks[:-1]):
        if delivery[lo, right] > stock:
            loads += 1
            right = lo
    if first_due <= right:
        loads += 1  # A further load by the remaining upper endpoint.

    left = None
    cuts = 0
    for hi in ticks:
        if pickup[left, hi] > stock:
            cuts += 1
            left = hi
    if left is None or last_return > left:
        cuts += 1  # Later returns need a later cutoff, even in the last batch.
    return loads, cuts


def _supports(points):
    """Integer coefficients for lower supporting lines of the visit counts."""
    hull = []
    for n, k in points:
        while len(hull) >= 2:
            a, x = hull[-2]
            b, y = hull[-1]
            if (y-x)*(n-b) < (k-y)*(b-a):
                break
            hull.pop()
        hull.append((n, k))
    for (a, x), (b, y) in zip(hull, hull[1:]):
        if x > y:
            yield a, x, b-a, x-y
    n, k = hull[-1]
    if k > 1:
        yield n, k, 1, 0


def _crossings(routes, sites, kind):
    """Each distinct batch must enter the delivery set or leave the pickup set."""
    for route in routes:
        inside = {i for i, node in enumerate(route['nodes'])
                  if node['site'] in sites and node['kind'] == kind}
        for (i, j), arc in route['x'].items():
            source, target = (i, j) if kind == 'd' else (j, i)
            if source not in inside and target in inside:
                yield arc


def add_stock_crossings(problem, ctx, envelope, retained, deadline):
    """Tighten E1 across the whole horizon, sharing the original integer pool."""
    import gurobipy as gp
    model = ctx['variables'].model
    rows = [Window(o.satellite, o.count, envelope['latest'][o.id],
                   envelope['satellite'][o.id], envelope['clean'][o.id]) for o in problem.orders]
    sites = sorted({r.site for r in rows})
    lo = min(bounds['pool_lower_bound'] for _, bounds in retained.values())
    hi = max(lo, min(problem.total, problem.pool_max))
    # Cap only the work spent deriving redundant cuts, never a decision domain.
    if hi-lo > 128 or len(rows) > 100:
        return 0
    max_size = len(sites) if len(sites) <= 5 else 1
    added = 0
    for size in range(1, max_size+1):
        for subset in combinations(sites, size):
            check_deadline(deadline)
            table = _thresholds(rows, subset)
            bounds = {n: _visits(table, n) for n in range(lo, hi+1)}
            for pos, kind in enumerate(('d', 'p')):
                lines = list(_supports((n, visits[pos]) for n, visits in bounds.items()))
                if not lines:
                    continue
                count = gp.quicksum(_crossings(ctx['e1'], subset, kind))
                for n, visits, width, drop in lines:
                    row = model.addConstr(
                        width*count + drop*ctx['pool'] >= width*visits + drop*n,
                        name=f'stock_crossing_{kind}_{"_".join(subset)}_{n}')
                    row.Lazy = -1
                    added += 1
    return added


def _clusters(problem, orders):
    """Bound the number of cuts by using a few neighborhoods per customer."""
    groups = set()
    for order in orders:
        near = sorted(range(len(orders)),
                      key=lambda j: problem.distance(order.customer, orders[j].customer))
        for size in (2, 3, 4, 5, 6, 7, 8, 10, 12, len(orders)):
            if size <= len(orders):
                groups.add(tuple(sorted(near[:size])))
    return sorted(groups)


def _required_trips(load, capacity):
    # Round down near multiples rather than spuriously requiring another trip.
    if capacity <= 0:
        return 0
    return math.ceil((load - max(1e-6, 1e-12*abs(load))) / capacity)


def add_trip_crossings(problem, ctx, deadline):
    """Cut off fractional subtours using the delivery capacity of each E2 trip."""
    import gurobipy as gp
    model, f = ctx['variables'].model, problem.fleet
    added = 0
    for site, path in ctx['e2_paths'].items():
        orders = [o for o in problem.orders if o.satellite == site]
        position = {task: i for i, task in enumerate(path['tasks'])}
        x = path['direct']
        for num, group in enumerate(_clusters(problem, orders)):
            if num % 32 == 0:
                check_deadline(deadline)
            count = sum(orders[j].count for j in group)
            mass = sum(orders[j].goods_weight for j in group) + f.container_weight * count
            need = max(1, _required_trips(mass, f.e2_weight_cap),
                       _required_trips(count*f.container_volume, f.e2_volume_cap))
            tasks = [position[orders[j].id, kind] for j in group for kind in ('d', 'p')]
            # Each task has indegree 1. An entry from the satellite (also
            # after a turnaround) or another group starts a new passage.
            internal = gp.quicksum(x[i, j] for i in tasks for j in tasks if (i, j) in x)
            row = model.addConstr(internal <= len(tasks)-need, name=f'trip_crossing_{site}_{num}')
            row.Lazy = -1
            added += 1
    return added
