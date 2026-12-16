"""Distance relaxations independent of the M6 formulation, for three unit orders."""
from itertools import permutations

from .common import BOX, K1, K2, WASH


def distance_floor(p, sites, n, *, e1_rate=K1):
    """Drop time windows and pickups, except for a separate E1 return bound.

    Each E1 trip first delivers and then collects. Both its outward prefix
    and its reversed pickup suffix start at the depot and carry <= n boxes.
    The link between the two may be dropped. E2 delivery trips are closed.
    """
    if p.total != 3 or p.fleet.e2_volume_cap >= 3*p.fleet.container_volume:
        raise ValueError('Expected three unit orders and E2 capacity at most two')

    def outward(seq):
        route = (p.depot,) + tuple(sites[i] for i in seq)
        return sum(p.distance(i, j) for i, j in zip(route, route[1:]))

    def delivery(seq):
        s = sites[seq[0]]
        if any(sites[i] != s for i in seq):
            return float('inf')
        route = (s,) + tuple(p.orders[i].customer for i in seq) + (s,)
        return sum(p.distance(i, j) for i, j in zip(route, route[1:]))

    def cover(length, cap):
        cost = sum(length([i]) for i in range(3))
        if cap >= 2:
            for seq in permutations(range(3)):
                cost = min(cost, length(seq[:2])+length(seq[2:]))
                if cap >= 3:
                    cost = min(cost, length(seq))
        return cost

    return 2*e1_rate*cover(outward, n) + K2*cover(delivery, min(n, 2)) + n*BOX + 3*WASH


def floor(p, sites, mode, cap):
    sizes = [p.total] if mode == 'transport' else range(1, cap+1)
    return min(distance_floor(p, sites, n) for n in sizes)
