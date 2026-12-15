"""Capacity and distance bounds for one depot and its assigned destinations."""
from collections import defaultdict
from math import ceil, fsum, inf


def _profile(problem, base, orders, layer, *, metric=None):
    """Return two lists of (distance increment, obligatory trips, deliveries).

    Both use deliveries only. Pickups and intermediate visits can never
    invalidate a lower bound on the length of a closed trip.
    """
    fleet = problem.fleet
    if layer == 'e1':
        weight, volume = fleet.e1_weight_cap, fleet.e1_volume_cap
    else:
        weight, volume = fleet.e2_weight_cap, fleet.e2_volume_cap
    loads = defaultdict(list)
    for o in orders:
        loads[o.satellite if layer == 'e1' else o.customer].append(o)
    # The home can itself be an action site on unusual networks.
    nodes = [base] + [s for s in loads if s != base]

    def step(delta, group):
        items = [o for s in group for o in loads[s]]
        count = len(items)
        mass = fsum(o.goods_weight + fleet.container_weight for o in items)
        required = 1
        for amount, capacity in ((mass, weight), (count*fleet.container_volume, volume)):
            if capacity > 0:
                required = max(required, ceil((amount - count*1e-7) / capacity))
        return delta, required, count

    # Use shortest directed distances, even when direct arcs violate the
    # triangle inequality. A route reaching s must pay for both directions.
    metric = problem.distance if metric is None else metric
    d = {(a,b): metric(a,b) if a != b else 0. for a in nodes for b in nodes}
    edges = sorted((min(d[a,b], d[b,a]), i, j) for i, a in enumerate(nodes)
                   for j, b in enumerate(nodes) if i < j)
    for k in nodes:
        for a in nodes:
            for b in nodes:
                d[a,b] = min(d[a,b], d[a,k] + d[k,b])
    ordered = sorted((d[base,s] + d[s,base], s) for s in nodes[1:])
    radial = []
    previous = 0.
    for i, (length, _) in enumerate(ordered):
        if length > previous:
            radial.append(step(length - previous, [s for _, s in ordered[i:]]))
            previous = length

    # Before joining components at distance h, every crossing costs at
    # least h in either direction. Charge entries to each remote component
    # and returns to the home component, integrated over increasing h.
    crossings = []
    groups = [{node} for node in nodes]
    previous = 0.
    for length, i, j in edges:
        left, right = groups[i], groups[j]
        if left is right:
            continue
        if length > previous:
            outside = [g for g in {id(g): g for g in groups}.values() if base not in g]
            for group in outside + [set().union(*outside)]:
                crossings.append(step(length - previous, group))
            previous = length
        combined = left | right
        groups = [combined if g is left or g is right else g for g in groups]
    return radial, crossings


def _mileage(profile, pool):
    # Do not turn floating point roundoff into a tighter physical cut.
    value = max(fsum(delta * max(trips, (count+pool-1)//pool)
                     for delta, trips, count in parts) for parts in profile)
    return max(0., value - 1e-9 * max(1., value))


def mileage_limits(problem, pool_min):
    """All possible pool sizes, with no restriction on visit order or returns."""
    by_site = defaultdict(list)
    for order in problem.orders:
        by_site[order.satellite].append(order)
    max_pool = min(problem.total, problem.pool_max)
    if max_pool < pool_min:
        return None
    vans = fsum(_mileage(_profile(problem, site, orders, 'e2'), max_pool)
                for site, orders in by_site.items())
    trucks = _profile(problem, problem.depot, problem.orders, 'e1')
    by_pool = {n: _mileage(trucks, n) for n in range(pool_min, max_pool + 1)}
    return by_pool, vans


def add_mileage_bounds(model, problem, pool, distances, pool_min):
    limits = mileage_limits(problem, pool_min)
    if limits is None:
        return None
    by_pool, vans = limits
    hull = []
    for n, km in by_pool.items():
        while len(hull) >= 2:
            (a, x), (b, y) = hull[-2:]
            if (y - x)*(n - b) < (km - y)*(b - a):
                break
            hull.pop()
        hull.append((n, km))
    for layer, lower in (('e1', min(by_pool.values())), ('e2', vans)):
        total = model.var('distance_' + layer, lower, inf, False)
        model.eq(total, distances[layer])
        distances[layer] = total
    for (a, x), (b, y) in zip(hull, hull[1:]):
        model.ge(distances['e1'], x + ((y - x)/(b - a))*(pool - a))
    truck = problem.distance_cost['e1']
    box = problem.cost_profile.rates['container_pool_cost_per_period']
    joint = min(truck*km + box*n for n, km in by_pool.items())
    return dict(e1_distance=min(by_pool.values()), e2_distance=vans,
                truck_and_pool=joint, hull=hull)
