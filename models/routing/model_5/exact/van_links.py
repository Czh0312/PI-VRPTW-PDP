"""Bounded van trip changes for an initial proposal only."""
from collections import defaultdict
from itertools import combinations, permutations
import time


def _merge(order, extra):
    for addition in permutations(extra):
        for slots in combinations(range(len(order) + len(extra)), len(extra)):
            x, y = iter(order), iter(addition)
            yield tuple(next(y) if i in slots else next(x) for i in range(len(order) + len(extra)))


def _path(p, s, seq, depart, target, released=None):
    """Return distance and earliest pickup times, including in-trip capacity."""
    orders, fleet, policy = p.order_map, p.fleet, p.operating_policy
    load = sum(
        orders[oid].goods_weight + orders[oid].count * fleet.container_weight
        for oid, k in seq
        if k == 'd'
    )
    boxes = sum(orders[oid].count for oid, k in seq if k == 'd')
    if (
        load > fleet.e2_weight_cap + 1e-6
        or boxes * fleet.container_volume > fleet.e2_volume_cap + 1e-6
    ):
        return
    when = dict(released or {})
    node = s
    t = depart
    km = 0.0
    for oid, k in seq:
        o = orders[oid]
        km += p.distance(node, o.customer)
        t += p.travel(node, o.customer)
        node = o.customer
        if k == 'd':
            lo, hi = o.delivery_window
            t = max(t, lo)
            when[oid] = t + o.service_time + o.min_use_time
            boxes -= o.count
            load -= o.goods_weight + o.count * fleet.container_weight
        else:
            if oid not in when:
                return
            lo, hi = o.pickup_window
            t = max(t, lo, when[oid])
            boxes += o.count
            load += o.count * fleet.container_weight
            if (
                load > fleet.e2_weight_cap + 1e-6
                or boxes * fleet.container_volume > fleet.e2_volume_cap + 1e-6
            ):
                return
        if t > hi:
            return
        t += o.service_time
    if t + p.travel(node, s) + policy.e2_return_unload_time > target:
        return
    return km + p.distance(node, s), when


def changes(p, assigned, state, plan, deadline):
    """Rank changes from paired, single-wave tours. Re-evaluate before accepting."""
    policy = p.operating_policy
    orders = p.order_map
    ready = {
        (e['site_id'], t['batch_id']): e['start']
        + p.service(e['site_id'])
        + policy.e2_dispatch_prep_time
        for t in plan['e1_trips']
        for e in t['events']
        if e['kind'] == 'd'
    }
    tasks = [tuple(r['tasks']) for r in state['e2']]
    grouped = defaultdict(list)
    vans = defaultdict(set)
    reused = set()
    for i, trip in enumerate(state['e2']):
        site = trip['satellite']
        if trip['vehicle'] in vans[site]:
            reused.add(site)
        vans[site].add(trip['vehicle'])
        grouped[site, assigned[tasks[i][0][0]]].append(i)
    slack = {b['id']: plan['container_pool_size'] - b['container_demand'] for b in plan['batches']}
    steps = {b.id: i for i, b in enumerate(policy.batches)}
    move = []
    fronts, backs = defaultdict(list), defaultdict(list)
    for (s, bid), idx in grouped.items():
        if s in reused:
            continue
        depart = ready[s, bid]
        target = state['cutoffs'][bid]

        def path(seq, released=None):
            return _path(p, s, seq, depart, target, released)

        old = {i: path(tasks[i]) for i in idx}
        if not all(old.values()):
            continue
        for i in idx:
            source = tasks[i]
            q = sum(orders[oid].count for oid, k in source if k == 'p')
            fronts[s].append((bid, i, source, 0.0, {i: source}, q))
            for j in idx:
                if i == j:
                    continue
                if time.perf_counter() >= deadline:
                    return sorted(move, key=lambda r: -r[0])
                other = tasks[j]
                prior = old[i][0] + old[j][0]
                for kind in ('p', 'd'):
                    bundle = tuple(e for e in source if e[1] == kind)
                    groups = [(e,) for e in bundle]
                    if len(bundle) == 2:
                        groups.append(bundle)
                    for shifted in groups:
                        stub = tuple(e for e in source if e not in shifted)
                        early = path(stub) if kind == 'p' else None
                        if kind == 'p' and not early:
                            continue
                        best = None
                        for merged in _merge(other, shifted):
                            if kind == 'p':
                                second = path(merged, early[1])
                                if not second:
                                    continue
                                dist = early[0] + second[0]
                            else:
                                first = path(merged)
                                if not first:
                                    continue
                                second = path(stub, first[1])
                                if not second:
                                    continue
                                dist = first[0] + second[0]
                            if best is None or dist < best[0]:
                                best = dist, merged
                        if not best:
                            continue
                        gain = prior - best[0]
                        patch = {i: stub, j: best[1]}
                        if gain > 1e-6:
                            move.append((gain, patch, 'local'))
                        if kind == 'p':
                            amount = sum(orders[oid].count for oid, k in stub if k == 'p')
                            fronts[s].append((bid, i, stub, gain, patch, amount))
                        elif len(bundle) == len(shifted):
                            backs[s].append((bid, i, stub, gain, patch, 0))
    for s in fronts:
        # The later trip now has pickups only. A through van can carry
        # earlier empties across zero or more intervening deliveries.
        for b, i, left, a, first, q in fronts[s]:
            if time.perf_counter() >= deadline:
                break
            for c, j, right, g, second, _ in backs[s]:
                if steps[c] <= steps[b]:
                    continue
                if any(slack[t.id] < q for t in policy.batches[steps[b] + 1 : steps[c] + 1]):
                    continue
                x, y = orders[left[-1][0]].customer, orders[right[0][0]].customer
                gain = a + g + p.distance(x, s) + p.distance(s, y) - p.distance(x, y)
                if gain <= 1e-6:
                    continue
                patch = {**first, **second, i: left + right, j: ()}
                move.append((gain, patch, 'link'))
    return sorted(move, key=lambda r: -r[0])


def revise(state, patch):
    routes = []
    for i, trip in enumerate(state['e2']):
        tasks = patch.get(i, trip['tasks'])
        if tasks:
            routes.append(dict(trip, tasks=list(tasks)))
    return dict(state, e2=routes)
