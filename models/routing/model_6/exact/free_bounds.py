"""Assignment-independent valid inequalities for the free M6 arc formulation."""
from functools import lru_cache
from math import ceil, floor, fsum

from .linear import Expr


def _closure(problem):
    # Shortcuts must also be valid on directed, nonmetric input matrices.
    nodes = tuple(problem.network.nodes)
    d = {a: {b: problem.distance(a, b) if a != b else 0. for b in nodes} for a in nodes}
    for k in nodes:
        for a in nodes:
            for b in nodes:
                d[a][b] = min(d[a][b], d[a][k] + d[k][b])
    return d


def _pool_floor(problem, physical):
    # Consecutive deliveries using one box are separated by pickup, return,
    # cleaning, issue and transfer. Count deliveries forced into each interval.
    rows = physical['orders']
    back = min(o.service_time + o.min_use_time + rows[o.id]['pickup_to_ready']
               + rows[o.id]['ready_to_clean'] for o in problem.orders)
    ahead = min(b['issue_to_delivery'] + b['transfer_to_customer'] for b in rows.values())
    windows = [(*o.delivery_window, o.count) for o in problem.orders]
    need = physical['pool_lower_bound']
    for a in {x for x, _, _ in windows}:
        for b in {x for _, x, _ in windows if x >= a}:
            per_box = 1 + (b-a) // (back+ahead)
            need = max(need, ceil(sum(q for lo, hi, q in windows if lo >= a and hi <= b) / per_box))
    return need


def _cover(cost):
    """Minimize single and paired deliveries without any time restrictions."""
    n = len(cost)
    if n > 10:
        # Each partition induces a permutation of fixed points and swaps.
        # Longer cycles in the assignment relaxation can only lower its cost.
        from scipy.optimize import linear_sum_assignment
        i, j = linear_sum_assignment(cost)
        return fsum(cost[a][b] for a, b in zip(i, j))

    @lru_cache(None)
    def best(mask):
        if not mask:
            return 0.
        bit = mask & -mask
        i = bit.bit_length() - 1
        rest = mask ^ bit
        minimum = cost[i][i] + best(rest)
        left = rest
        while left:
            other = left & -left
            minimum = min(minimum, 2 * cost[i][other.bit_length()-1] + best(rest ^ other))
            left ^= other
        return minimum
    return best((1 << n) - 1)


def _safe(value):
    return max(0., value - 1e-9 * max(1., value))


def site_floors(problem, physical, budget=lambda: None):
    """Return valid bounds conditioned on the set of active warehouses.

    Demand points may choose unrelated sites for different delivery pairs.
    E1 concatenates closed trips, shortcutting every repeated stop. E2 drops
    pickups. Neither relaxation requires an input assignment or a route seed.
    """
    sites = problem.satellites
    n = problem.order_count
    if not problem.free_assignment or len(sites) > 10 or n > 100:
        return None
    budget()
    d = _closure(problem)
    depot = problem.depot
    k1, k2 = (problem.distance_cost[layer] for layer in ('e1', 'e2'))
    box = problem.cost_profile.rates['container_pool_cost_per_period']
    min_pool = _pool_floor(problem, physical)
    f = problem.fleet
    max_drop = min(problem.pool_max, n)
    if f.container_volume > 0:
        max_drop = min(max_drop, floor((f.e2_volume_cap + 1e-6) / f.container_volume))
    max_drop = max(1, max_drop)
    # A pair can share an outbound trip only if the *whole* orders fit.
    # Replacing an impossible edge with the cost of two singletons is
    # still a relaxation of any feasible partition into pairs and singles.
    def pair_floor(s, i, j):
        a, b = problem.orders[i], problem.orders[j]
        x, y = a.customer, b.customer
        boxes = a.count + b.count
        if (i == j or boxes > problem.pool_max or boxes*f.container_volume > f.e2_volume_cap + 1e-7
                or a.goods_weight + b.goods_weight + boxes*f.container_weight > f.e2_weight_cap + 1e-7):
            return (d[s][x]+d[x][s]+d[s][y]+d[y][s]) / 2
        return min(d[s][x]+d[x][y]+d[y][s], d[s][y]+d[y][x]+d[x][s]) / 2

    costs = []
    for s in sites:
        costs.append([[pair_floor(s, i, j) for j in range(n)] for i in range(n)])

    @lru_cache(None)
    def tour(start, remaining):
        if not remaining:
            return d[start][depot]
        return min(d[start][s] + tour(s, remaining ^ (1 << i))
                   for i, s in enumerate(sites) if remaining & (1 << i))

    if max_drop == 2 and n > 10:
        import numpy as np
        arrays = np.asarray(costs)
    records = []
    for mask in range(1, 1 << len(sites)):
        budget()
        indices = tuple(i for i in range(len(sites)) if mask & (1 << i))
        if len(indices) > n:
            continue
        truck = tour(depot, mask)
        if max_drop == 2:
            if n > 10:
                matrix = np.minimum.reduce(arrays[list(indices)], axis=0)
            else:
                matrix = [[min(costs[k][i][j] for k in indices) for j in range(n)] for i in range(n)]
            van = _cover(matrix)
        else:
            # At most max_drop deliveries share any closed van tour.
            van = fsum(min(costs[k][i][i] for k in indices) for i in range(n)) / max_drop
        transport = truck*k1 + van*k2
        records.append((mask, _safe(truck), _safe(van), _safe(transport), _safe(transport + box*min_pool)))
    # Tighten the cheapest one-site alternative. All other subsets keep
    # their own valid bound even if the special cover is inapplicable.
    if max_drop == 2 and n <= 7 and not problem.multi_box and problem.operating_policy.vehicle_end is None:
        from .van_cover import joint_van_floor
        idx = min(range(len(records)), key=lambda i: records[i][4])
        mask, truck, van, transport, joint = records[idx]
        if mask & (mask-1) == 0:
            tighter = joint_van_floor(problem, sites[mask.bit_length()-1], min_pool, budget)
            if tighter is not None:
                records[idx] = mask, truck, van, transport, max(joint, _safe(k1*truck + tighter))
    return min_pool, records


def add_free_bounds(model, problem, assignment, distances, pool, floors):
    if not floors:
        return None
    minimum, records = floors
    model.ge(pool, minimum)
    # y is binary. Thus at an integral solution only the exact active
    # subset can carry weight. No extra binary choices are necessary.
    indices = {}
    for mask, *_ in records:
        w = model.var(f'site_mix_{mask}', integer=False)
        indices[mask], = w.terms
    model.eq(Expr({index: 1 for index in indices.values()}), 1)
    for i, site in enumerate(problem.satellites):
        active = model.var(f'site_used_{i}', integer=False)
        choices = [v for (c, s), v in assignment.items() if s == site]
        model.eq(active, Expr({j: 1 for mask, j in indices.items() if mask & (1 << i)}))
        model.le(active, sum(choices))
        for y in choices:
            model.ge(active, y)
    for layer, col in (('e1', 1), ('e2', 2)):
        model.ge(distances[layer], Expr({indices[rec[0]]: rec[col] for rec in records}))
    transport = sum(problem.distance_cost[l] * distances[l] for l in distances)
    price = problem.cost_profile.rates['container_pool_cost_per_period']
    bill = transport + price * pool
    model.ge(bill, Expr({indices[rec[0]]: rec[4] for rec in records}))
    return bound_info(problem, floors)


def bound_info(problem, floors):
    minimum, records = floors
    constant = sum(problem.cost_profile.constant_cost(problem.total).values())
    return dict(site_sets=len(records), min_pool=minimum,
                transport=min(rec[3] for rec in records),
                total_cost=min(rec[4] for rec in records) + constant)
