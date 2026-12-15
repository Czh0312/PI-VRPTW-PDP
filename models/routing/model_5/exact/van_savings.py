"""Short van tours for a partial calendar MIP start. No constraints use this catalogue."""
import time
from typing import NamedTuple


# First visit delivers and second visit picks up. Four and five orders
# use sampled patterns only. These are never used as MILP restrictions.
_SHAPES = {
    1: ('00',),
    2: ('0011', '0101', '0110'),
    3: (
        '001122',
        '001212',
        '001221',
        '010122',
        '010212',
        '010221',
        '011022',
        '011202',
        '011220',
        '012012',
        '012021',
        '012102',
        '012120',
        '012201',
        '012210',
    ),
    4: (
        '01233210',
        '01230123',
        '01213230',
        '01221033',
        '01012323',
        '01102332',
        '01232103',
        '01231230',
        '01230213',
        '01230231',
        '01231023',
        '01232013',
        '01231320',
        '01232310',
        '01233012',
        '01233102',
        '01233201',
        '01230132',
        '01231302',
        '01203321',
        '01203213',
    ),
    5: (
        '0123401234',
        '0123443210',
        '0123401324',
        '0123423410',
        '0123443120',
        '0123041234',
        '0123434210',
        '0123140234',
        '0123404321',
        '0123412340',
        '0123432104',
    ),
}


class _Tour(NamedTuple):
    distance: float
    floor: int
    offset: int
    latest: int
    mask: int
    visits: list


def _catalog(problem, site, orders, deadline):
    """Batch a small sample of local tour shapes, retaining time/distance tradeoffs."""
    import numpy as np

    p, f = problem.operating_policy, problem.fleet
    n = len(orders)
    points = [o.customer for o in orders] + [site]
    dist = np.asarray([[problem.distance(a, b) for b in points] for a in points])
    hops = np.asarray([[problem.travel(a, b) for b in points] for a in points])
    near = [sorted((j for j in range(n) if i != j), key=lambda j: dist[i, j])[:4] for i in range(n)]
    mass = np.asarray([o.goods_weight + f.container_weight * o.count for o in orders])
    volume = np.asarray([o.count * f.container_volume for o in orders])
    service = np.asarray([o.service_time for o in orders])
    use = np.asarray([o.min_use_time for o in orders])
    lo, hi = np.array(
        [[o.delivery_window if k == 0 else o.pickup_window for o in orders] for k in range(2)]
    ).transpose(2, 0, 1)
    kept = {}
    choices = [(i,) for i in range(n)]
    for k in range(1, min(5, n) + 1):
        if time.perf_counter() >= deadline:
            return None
        if k >= 2:
            choices = [
                v + (j,)
                for v in choices
                for j in (range(n) if k == 2 else near[v[-1]])
                if j not in v
            ]
        if not choices:
            break
        ids = np.asarray(choices)
        ok = (mass[ids].sum(axis=1) <= f.e2_weight_cap + 1e-7) & (
            volume[ids].sum(axis=1) <= f.e2_volume_cap + 1e-7
        )
        ids = ids[ok]
        if not len(ids):
            continue
        masks = (1 << ids).sum(axis=1)
        shapes = _SHAPES[k]
        keys = np.asarray([[int(x) for x in z] for z in shapes])
        kinds = np.asarray([[int(x in z[:i]) for i, x in enumerate(z)] for z in shapes])
        ar = np.arange(len(keys))
        for start in range(0, len(ids), 512):
            if time.perf_counter() >= deadline:
                return None
            legs = ids[start : start + 512]
            seq = legs[:, keys]
            shape = seq.shape[:2]
            # At every visit, start = max(floor, ready + offset).
            # The latest feasible ready time is the minimum over visits.
            floor = np.full(shape, p.cycle_start)
            offset = np.full(shape, p.e2_dispatch_prep_time)
            latest = np.full(shape, p.cycle_end)
            available = np.zeros(shape + (k,), dtype=floor.dtype)
            delay = np.zeros_like(available)
            node = -1
            cost = np.zeros(shape)
            valid = np.ones(shape, dtype=bool)
            for j in range(2 * k):
                i = seq[:, :, j]
                label = keys[:, j]
                kind = kinds[:, j]
                cost += dist[node, i]
                floor = np.maximum(floor + hops[node, i], lo[kind, i])
                offset = offset + hops[node, i]
                floor = np.where(kind == 1, np.maximum(floor, available[:, ar, label]), floor)
                offset = np.where(kind == 1, np.maximum(offset, delay[:, ar, label]), offset)
                latest = np.minimum(latest, hi[kind, i] - offset)
                valid &= (floor <= hi[kind, i]) & (latest >= p.cycle_start)
                floor += service[i]
                offset += service[i]
                available[:, ar, label] = floor + use[i]
                delay[:, ar, label] = offset + use[i]
                node = i
            cost += dist[node, -1]
            back = hops[node, -1] + p.e2_return_unload_time
            floor += back
            offset += back
            for r, c in zip(*np.nonzero(valid)):
                mask = int(masks[start + r])
                a, b, u, h = (
                    float(cost[r, c]),
                    int(floor[r, c]),
                    int(offset[r, c]),
                    int(latest[r, c]),
                )
                front = kept.setdefault(mask, [])
                if any(
                    t.distance <= a and t.floor <= b and t.offset <= u and t.latest >= h
                    for t in front
                ):
                    continue
                front[:] = [
                    t
                    for t in front
                    if not (a <= t.distance and b <= t.floor and u <= t.offset and h >= t.latest)
                ]
                visits = [(orders[i], 'p' if flag else 'd') for i, flag in zip(seq[r, c], kinds[c])]
                front.append(_Tour(a, b, u, h, mask, visits))
    return [t for front in kept.values() for t in front]


def savings_tours(problem, site, orders, ready, target, deadline, cache):
    """Greedily combine disjoint tours by absolute and per-trip savings."""
    n = len(orders)
    if n > 12 or time.perf_counter() >= deadline:
        return []
    key = site, tuple(o.id for o in orders)
    if key not in cache:
        cache[key] = _catalog(problem, site, orders, deadline)
    if not cache[key]:
        return []
    pool = {}
    for km, floor, offset, latest, mask, visits in cache[key]:
        finish = max(floor, ready + offset)
        if ready > latest or finish > target:
            continue
        if mask not in pool or (km, finish) < pool[mask][:2]:
            pool[mask] = km, finish, visits
    if any(1 << i not in pool for i in range(n)):
        return []
    singles = [pool[1 << i][0] for i in range(n)]
    items = []
    for mask, (km, _, _) in pool.items():
        if mask.bit_count() < 2:
            continue
        gain = sum(s for i, s in enumerate(singles) if mask & (1 << i)) - km
        if gain > 1e-7:
            items.append((gain, mask))
    candidates = set()
    for per_trip in (False, True):

        def priority(item):
            gain, mask = item
            return gain / (mask.bit_count() - 1) if per_trip else gain

        ranked = sorted(items, key=priority, reverse=True)
        for lead in [0] + [m for _, m in ranked[:12]]:
            picked = [lead] if lead else []
            served = lead
            for _, mask in ranked:
                if not mask & served:
                    picked.append(mask)
                    served |= mask
            picked.extend(1 << i for i in range(n) if not served & (1 << i))
            candidates.add(tuple(sorted(picked)))

    def score(masks):
        return sum(pool[m][0] for m in masks), max(pool[m][1] for m in masks), masks

    return [pool[m][2] for m in min(candidates, key=score)]
