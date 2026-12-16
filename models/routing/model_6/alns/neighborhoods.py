"""Order destroy/repair and route/reuse neighborhoods for M6."""
from collections import defaultdict
from heapq import nsmallest
import time

from .state import Route, capacity_ok, groups, route_distance
from .construction import priority, local_windows_ok


DESTROY = ('random_orders','related_orders','peak_orders','route_orders')
REPAIR = ('greedy','regret2','randomized')


def truck_blocks(problem, state, value, rng):
    """Reorder complete satellite visits without breaking grouped handoffs."""
    rows = state.routes['e1']
    index = rng.randrange(len(rows))
    blocks = [[(oid, kind) for oid in ids] for _, kind, ids in groups(problem, rows[index])]
    if len(blocks) < 2:
        return None
    i, j = rng.sample(range(len(blocks)), 2)
    if rng.random() < .5:
        blocks.insert(j, blocks.pop(i))
    else:
        left, right = sorted((i, j))
        blocks[left:right+1] = reversed(blocks[left:right+1])
    new = state.copy()
    new.routes['e1'][index].actions = [a for block in blocks for a in block]
    return new


def paired_swap(problem, state, value, rng):
    """Swap both customer visits together at a common satellite."""
    a = rng.choice(problem.orders)
    peers = [b for b in problem.orders if b.satellite == a.satellite and b.id != a.id
             and a.delivery_window[0] <= b.delivery_window[1]
             and b.delivery_window[0] <= a.delivery_window[1]]
    if not peers:
        return None
    b = rng.choice(peers)
    swap = {a.id: b.id, b.id: a.id}
    new = state.copy()
    for r in new.routes['e2']:
        if r.base == a.satellite and any(oid in swap for oid, _ in r.actions):
            r.actions = [(swap.get(oid, oid), k) for oid, k in r.actions]
            if not capacity_ok(problem, r) or not local_windows_ok(problem, r):
                return None
    return new


def local_exchange(problem, state, value, rng):
    """Recombine nearby E2 trips at one satellite, keeping E1 intact."""
    rows = state.routes['e2']
    i = rng.randrange(len(rows))
    a = rows[i]
    peers = [j for j, r in enumerate(rows) if r.base == a.base and i != j]
    if not peers:
        return None
    trips = value['result']['e2_trips']
    peers.sort(key=lambda j: abs(trips[i]['departure'] - trips[j]['departure']))
    j = rng.choice(peers[:4])
    new = state.copy()
    source, target = (new.routes['e2'][k] for k in (i, j))
    mode = rng.choice(('swap', 'move', 'join', 'reverse'))
    if mode == 'swap':
        k, l = rng.randrange(len(source.actions)), rng.randrange(len(target.actions))
        source.actions[k], target.actions[l] = target.actions[l], source.actions[k]
    elif mode == 'move':
        action = source.actions.pop(rng.randrange(len(source.actions)))
        target.actions.insert(rng.randrange(len(target.actions)+1), action)
    elif mode == 'join':
        target.actions = source.actions + target.actions
        source.actions = []
    elif len(source.actions) > 1:
        source.actions.reverse()
    else:
        return None
    if not source.actions:
        new.routes['e2'].pop(i)
    for route in (source, target):
        if route.actions and (not capacity_ok(problem, route) or not local_windows_ok(problem, route)):
            return None
    return new


def compact_fleet(problem, state, value, rng):
    """Try first-fit vehicle reuse on non-overlapping, already timed trips."""
    p = problem.operating_policy
    new = state.copy()
    changed = False
    for layer in ('e1', 'e2'):
        rows = new.routes[layer]
        trips = value['result'][layer+'_trips']
        turn = p.e1_turnaround_time if layer == 'e1' else p.e2_turnaround_time
        limit = problem.e1_max_trips if layer == 'e1' else p.e2_max_trips_per_vehicle
        fleet = problem.fleet.e1_count if layer == 'e1' else problem.fleet.e2_per_sat_count
        free, counts = defaultdict(lambda: p.cycle_start), defaultdict(int)
        order = sorted(range(len(rows)), key=lambda i: trips[i]['loading_start'])
        for i in order:
            r = rows[i]
            for v in range(fleet):
                key = (r.base, v)
                if counts[key] < limit and free[key] <= trips[i]['loading_start']:
                    free[key] = trips[i]['return_complete'] + turn
                    counts[key] += 1
                    changed |= r.vehicle != v
                    r.vehicle = v
                    break
            else:
                return None
        new.routes[layer] = [rows[i] for i in order]
    return new if changed else None


FOCUSED = {op.__name__: op for op in (truck_blocks, local_exchange, paired_swap, compact_fleet)}


def destroy(problem,state,value,name,rng):
    ids=list(problem.order_map)
    # Each order needs four insertions. Regret repair revisits every pending
    # action, so a whole consolidated truck can otherwise consume the budget.
    limit = min(4, max(1, len(ids)//3))
    count = rng.randint(1, limit)
    if name=='related_orders':
        anchor=problem.order_map[rng.choice(ids)]
        ids.sort(key=lambda oid:(problem.order_map[oid].satellite!=anchor.satellite,
                                 abs(problem.order_map[oid].delivery_window[0]-anchor.delivery_window[0])))
    elif name=='peak_orders' and value:
        t=max(value['issue'].values(),key=lambda t:sum(problem.order_map[a].count for a in ids if value['issue'][a]<=t<value['clean'][a]))
        ids.sort(key=lambda a:(not(value['issue'][a]<=t<value['clean'][a]),-value['issue'][a]))
    elif name=='route_orders':
        routes=state.routes[rng.choice(('e1','e2'))]
        if routes:
            selected=list(dict.fromkeys(a for a,k in rng.choice(routes).actions))
            if len(selected) > limit:
                selected = rng.sample(selected, limit)
            ids=[a for a in ids if a in selected]+[a for a in ids if a not in selected]
            count=max(count,len(selected))
    else:rng.shuffle(ids)
    removed=set(ids[:count]);new=state.copy()
    for layer in new.routes:
        for r in new.routes[layer]:r.actions=[a for a in r.actions if a[0] not in removed]
        new.routes[layer]=[r for r in new.routes[layer] if r.actions]
    new.reuse=[(a,b) for a,b in new.reuse if a not in removed and b not in removed]
    return new,removed


def _load_peaks(loads):
    peaks = []
    w, v = 0., 0.
    for weight, volume in loads:
        w, v = max(w, weight), max(v, volume)
        peaks.append((w, v))
    return peaks


class _InsertionRoute:
    """Reusable route slack and marginal distance for a single insertion."""

    def __init__(self, problem, route, targets):
        self.route = route
        self.index = {action: i for i, action in enumerate(route.actions)}
        self.first = min(targets[a] for a in route.actions)
        self.last = max(targets[a] for a in route.actions)
        self.visits = [(route.base, None)]
        weights = []
        for oid, kind in route.actions:
            order, w, v = problem.task(oid, kind)
            self.visits.append((order.satellite if route.layer == 'e1' else order.customer, kind))
            weights.append((w, v))
        self.visits.append((route.base, None))
        w = sum(weights[i][0] for i, (_, kind) in enumerate(route.actions) if kind == 'd')
        v = sum(weights[i][1] for i, (_, kind) in enumerate(route.actions) if kind == 'd')
        loads = [(w, v)]
        for (_, kind), (dw, dv) in zip(route.actions, weights):
            sign = -1 if kind == 'd' else 1
            w, v = w + sign * dw, v + sign * dv
            loads.append((w, v))
        self.before = _load_peaks(loads)
        self.after = _load_peaks(reversed(loads))[::-1]
        self.has_delivery = any(kind == 'd' for _, kind in route.actions)
        if route.layer == 'e2':
            self._customer_slack(problem)

    def _customer_slack(self, problem):
        p = problem.operating_policy
        actions = self.route.actions
        times = [(o.delivery_window if k == 'd' else o.pickup_window, o.service_time)
                 for oid, k in actions for o in (problem.order_map[oid],)]
        self.latest = [p.vehicle_deadline - p.e2_return_unload_time] * (len(actions) + 1)
        for j in range(len(actions) - 1, -1, -1):
            (lower, upper), service = times[j]
            tail = self.latest[j + 1]
            if tail is not None:
                upper = min(upper, tail - problem.travel(self.visits[j + 1][0], self.visits[j + 2][0]) - service)
            self.latest[j] = upper if tail is not None and lower <= upper else None
        self.earliest = {}
        for prepare in {self.has_delivery, True}:
            t = p.cycle_start + (p.e2_dispatch_prep_time if prepare else 0)
            completed = [t]
            for j, ((lower, upper), service) in enumerate(times):
                if t is not None:
                    t = max(lower, t + problem.travel(self.visits[j][0], self.visits[j + 1][0]))
                    t = t + service if t <= upper else None
                completed.append(t)
            self.earliest[prepare] = completed

    def positions(self, problem, action, target, cap_w, cap_v):
        oid, kind = action
        order, weight, volume = problem.task(oid, kind)
        e1 = self.route.layer == 'e1'
        site = order.satellite if e1 else order.customer
        in_group = (site, kind)
        lower, upper = (order.delivery_window if kind == 'd' else order.pickup_window)
        if kind == 'd':
            allowed = range(self.index.get((oid, 'p'), len(self.route.actions)) + 1)
            peak = self.before
        else:
            allowed = range(self.index.get((oid, 'd'), -1) + 1, len(self.route.actions) + 1)
            peak = self.after
        if self.before[-1][0] > cap_w + 1e-7 or self.before[-1][1] > cap_v + 1e-7:
            return
        extra_span = max(0, self.first - target, target - self.last)
        for j in allowed:
            w, v = peak[j]
            if w + weight > cap_w + 1e-7 or v + volume > cap_v + 1e-7:
                continue
            left, right = self.visits[j:j+2]
            if e1 and left == in_group and j - 1 in allowed:
                # These insertions belong to the same simultaneous warehouse operation.
                continue
            if not e1:
                start, finish = self.earliest[self.has_delivery or kind == 'd'][j], self.latest[j]
                if start is None or finish is None:
                    continue
                arrival = max(lower, start + problem.travel(left[0], site))
                if arrival > upper or arrival + order.service_time + problem.travel(site, right[0]) > finish:
                    continue
            delta = 0.
            if not e1 or in_group not in (left, right):
                replaced = 0. if e1 and left == right else problem.distance(left[0], right[0])
                delta = problem.distance(left[0], site) + problem.distance(site, right[0]) - replaced
            score = problem.distance_cost[self.route.layer] * delta + .001 * problem.operating_policy.minutes(extra_span)
            yield score, j


def _insertion_tables(problem, state, layer, targets, cache=None):
    """Cache only within one repair and layer. Indices can shift after a new trip."""
    by_base, by_vehicle = defaultdict(list), defaultdict(list)
    for i, route in enumerate(state.routes[layer]):
        cached = cache.get(id(route)) if cache is not None else None
        if cached is None:
            cached = _InsertionRoute(problem, route, targets)
            if cache is not None:
                cache[id(route)] = cached
        by_base[route.base].append((i, cached))
        by_vehicle[route.base, route.vehicle].append((i, cached.first))
    return by_base, by_vehicle


def _ordered(actions, oid):
    """On a mixed trip, delivery must precede collection of the same box."""
    return (oid, 'd') not in actions or (oid, 'p') not in actions or (
        actions.index((oid, 'd')) < actions.index((oid, 'p')))


def insertion_options(problem, state, layer, action, rng, deadline=None, *, targets=None, tables=None, limit=None):
    rows=state.routes[layer];o=problem.order_map[action[0]]
    base=problem.depot if layer=='e1' else o.satellite
    proposals=[]
    if layer == 'e1' and problem.pool_max >= problem.total and problem.objective_mode != 'min_pool':
        # One placement per matching visit. Box identities within the same
        # handoff have identical time, mileage and service cost.
        for i, r in enumerate(rows):
            if deadline is not None and time.perf_counter() >= deadline:
                return []
            offset = 0
            for site, kind, ids in groups(problem, r):
                j = offset
                offset += len(ids)
                if kind != action[1] or site != o.satellite:
                    continue
                acts = r.actions[:j] + [action] + r.actions[j:]
                if not _ordered(acts, action[0]):
                    continue
                if capacity_ok(problem, Route(layer, base, r.vehicle, acts)):
                    proposals.append((0., ('insert', i, j, r.vehicle)))
        if proposals:
            return proposals[:limit]
    if targets is None:
        targets = {(oid, kind): priority(problem, layer, (oid, kind))
                   for oid in problem.order_map for kind in ('d', 'p')}
    if tables is None:
        tables = _insertion_tables(problem, state, layer, targets)
    target = targets[action]
    by_base, by_vehicle = tables
    order, weight, volume = problem.task(*action)
    e1 = layer == 'e1'
    base = problem.depot if e1 else order.satellite
    f, p = problem.fleet, problem.operating_policy
    cap_w, cap_v = (f.e1_weight_cap, f.e1_volume_cap) if e1 else (f.e2_weight_cap, f.e2_volume_cap)
    for i, cached in by_base[base]:
        if deadline is not None and time.perf_counter() >= deadline:
            return []
        proposals.extend((score, ('insert', i, j, cached.route.vehicle))
                         for score, j in cached.positions(problem, action, target, cap_w, cap_v))
    if weight <= cap_w + 1e-7 and volume <= cap_v + 1e-7:
        fleet_size = f.e1_count if e1 else f.e2_per_sat_count
        cap = problem.e1_max_trips if e1 else p.e2_max_trips_per_vehicle
        site = order.satellite if e1 else order.customer
        distance = problem.distance_cost[layer] * (problem.distance(base, site) + problem.distance(site, base))
        used_empty = False
        for v in range(fleet_size):
            trips = by_vehicle[base, v]
            if len(trips) >= cap or (limit is not None and not trips and used_empty):
                continue
            used_empty |= not trips
            inversion = sum(max(0, target - first) for _, first in trips)
            proposals.append((distance + .001 * p.minutes(inversion), ('new', 0, 0, v)))
            for i, first in trips:
                # Only passing a trip of the same vehicle changes its route order.
                inversion += first - target
                proposals.append((distance + .001 * p.minutes(inversion), ('new', i + 1, 0, v)))
    if limit is None:
        return sorted(proposals, key=lambda choice: choice[0])
    return nsmallest(limit, proposals, key=lambda choice: choice[0])


def repair(problem,state,removed,name,rng,deadline=None,priorities=None):
    for layer in ('e1','e2'):
        targets = priorities[layer] if priorities is not None else {
            (oid, kind): priority(problem, layer, (oid, kind)) for oid in problem.order_map for kind in ('d', 'p')
        }
        pending=[(oid,k) for oid in sorted(removed) for k in ('d','p')]
        cache = {}
        while pending:
            if deadline is not None and time.perf_counter()>=deadline:return None
            tables = _insertion_tables(problem, state, layer, targets, cache)
            if name=='regret2':
                choices=[]
                for action in pending:
                    options = insertion_options(problem, state, layer, action, rng, deadline,
                                                targets=targets, tables=tables, limit=2)
                    if not options:return None
                    regret=(options[1][0]-options[0][0]) if len(options)>1 else 1e6
                    choices.append((regret,action,options))
                _,action,options=max(choices,key=lambda x:x[0])
            else:
                action=(rng.choice(pending) if name=='randomized' else min(pending,key=targets.__getitem__))
                options = insertion_options(problem, state, layer, action, rng, deadline,
                                            targets=targets, tables=tables, limit=4 if name=='randomized' else 1)
                if not options:return None
            option=options[rng.randrange(min(4,len(options)))] if name=='randomized' else options[0]
            _,(mode,i,j,v)=option
            if mode == 'insert':
                changed = state.routes[layer][i]
                changed.actions.insert(j, action)
                cache.pop(id(changed), None)
            else:
                base=problem.depot if layer=='e1' else problem.order_map[action[0]].satellite
                state.routes[layer].insert(i,Route(layer,base,v,[action]))
            pending.remove(action)
    return state


def _split_handoffs(problem, trucks, distances, deadline):
    """Eliminate a visit by sending its deliveries and returns on different trucks."""
    if len(trucks) < 3:
        return
    for i, source in enumerate(trucks):
        if time.perf_counter() >= deadline:
            return
        sites = {problem.order_map[oid].satellite for oid, _ in source.actions}
        if len(sites) != 1:
            continue
        deliveries = [a for a in source.actions if a[1] == 'd']
        pickups = [a for a in source.actions if a[1] == 'p']
        if not deliveries or not pickups:
            continue
        options = {'d': [], 'p': []}
        for j, target in enumerate(trucks):
            if time.perf_counter() >= deadline:
                return
            if i == j:
                continue
            # Try the ends and the boundary before collections, plus existing
            # visits to the same satellite. Check the full signed load profile.
            pivot = next((k for k, (_, kind) in enumerate(target.actions) if kind == 'p'),
                         len(target.actions))
            for kind, block in (('d', deliveries), ('p', pickups)):
                positions = {0, pivot, len(target.actions)}
                positions.update(k for k, (oid, task) in enumerate(target.actions)
                                 if task == kind and problem.order_map[oid].satellite in sites)
                seen = set()
                for pos in sorted(positions):
                    actions = target.actions[:pos] + block + target.actions[pos:]
                    route = Route('e1', target.base, target.vehicle, actions)
                    key = tuple((s, op) for s, op, _ in groups(problem, route))
                    if key in seen or not capacity_ok(problem, route):
                        continue
                    seen.add(key)
                    change = route_distance(problem, route) - distances[j]
                    options[kind].append((change, j, actions))
        for out_cost, j, outbound in nsmallest(8, options['d']):
            for back_cost, k, inbound in nsmallest(8, options['p']):
                delta = out_cost + back_cost - distances[i]
                if j != k and delta < -1e-7:
                    yield delta * problem.distance_cost['e1'], 'e1', ((i, []), (j, outbound), (k, inbound))


def _shorter_routes(problem, state, deadline):
    """Rank distance-saving changes before the full two-echelon schedule check."""
    layer = 'e1'
    trucks = state.routes[layer]
    distances = [route_distance(problem, route) for route in trucks]
    yield from _split_handoffs(problem, trucks, distances, deadline)
    for i, first in enumerate(trucks):
        if time.perf_counter() >= deadline:
            return
        for j, second in enumerate(trucks):
            if j == i:
                continue
            original = first.actions + second.actions
            together = sorted(original, key=lambda a: a[1] != 'd')
            if not capacity_ok(problem, Route(layer, first.base, first.vehicle, together)):
                continue
            for actions in (together, original):
                route = Route(layer, first.base, first.vehicle, actions)
                delta = route_distance(problem, route) - distances[i] - distances[j]
                if delta < -1e-7 and capacity_ok(problem, route):
                    yield delta * problem.distance_cost[layer], layer, ((i, actions), (j, []))

    layer = 'e2'
    vans = state.routes[layer]
    distances = [route_distance(problem, route) for route in vans]
    stops = [[r.base, *(problem.order_map[oid].customer for oid, _ in r.actions), r.base]
             for r in vans]
    # An E2 action always occupies one visit. Price only the affected
    # directed edges before constructing a candidate, including a move
    # within a trip. Use the full original distance for ranking and ties.
    distance = problem.distance
    for i, source in enumerate(vans):
        if time.perf_counter() >= deadline:
            return
        for j, action in enumerate(source.actions):
            remaining = source.actions[:j] + source.actions[j + 1:]
            shorter = Route(layer, source.base, source.vehicle, remaining)
            reduction = distances[i] - route_distance(problem, shorter) if remaining else distances[i]
            site = stops[i][j+1]
            shortened = stops[i][:j+1] + stops[i][j+2:]
            for k, dest in enumerate(vans):
                if dest.base != source.base:
                    continue
                actions = remaining if i == k else dest.actions
                path = shortened if i == k else stops[k]
                for pos in range(len(actions) + 1):
                    if i == k and j == pos:
                        continue
                    a, b = path[pos], path[pos+1]
                    added = distance(a, site) + distance(site, b) - distance(a, b)
                    if added - reduction > 1e-8:
                        continue
                    revised = actions[:pos] + [action] + actions[pos:]
                    route = Route(layer, dest.base, dest.vehicle, revised)
                    delta = route_distance(problem, route) - distances[k] - (reduction if i != k else 0.)
                    if delta >= -1e-7 or not capacity_ok(problem, route) or not local_windows_ok(problem, route):
                        continue
                    updates = ((k, revised),) if i == k else ((i, remaining), (k, revised))
                    yield delta * problem.distance_cost[layer], layer, updates


def short_route_proposals(problem, state, deadline, limit=64):
    candidates = nsmallest(limit, _shorter_routes(problem, state, deadline), key=lambda item: item[0])
    for _, layer, updates in candidates:
        if time.perf_counter() >= deadline:
            break
        candidate = state.copy()
        for i, actions in updates:
            candidate.routes[layer][i].actions = list(actions)
        candidate.routes[layer] = [route for route in candidate.routes[layer] if route.actions]
        yield candidate


def mutate(problem,state,value,rng):
    new=state.copy();mode=rng.choice(('split','merge','relocate','trip_order','reuse','reorder','exchange'))
    if mode=='reuse':
        pairs=[(a,b) for a in problem.order_map for b in problem.order_map if a!=b and
               value['issue'][b]<value['clean'][a]<=value['issue_latest'][b]]
        if pairs and (not new.reuse or rng.random()<.75):new.reuse.append(rng.choice(pairs))
        elif new.reuse:new.reuse.pop(rng.randrange(len(new.reuse)))
        return new,mode
    layer=rng.choice(('e1','e2'));rows=new.routes[layer]
    if not rows:return None,mode
    i=rng.randrange(len(rows));r=rows[i]
    if mode=='split' and len(r.actions)>1:
        at=rng.randrange(1,len(r.actions));actions=r.actions[at:];r.actions=r.actions[:at]
        v=rng.randrange(problem.fleet.e1_count if layer=='e1' else problem.fleet.e2_per_sat_count)
        rows.insert(i+1,Route(layer,r.base,v,actions))
    elif mode=='merge':
        choices=[j for j,s in enumerate(rows) if j!=i and s.base==r.base]
        if not choices:return None,mode
        j=rng.choice(choices);r.actions+=rows[j].actions;rows.pop(j)
        if layer == 'e1' and rng.random() < .5:
            r.actions.sort(key=lambda a: a[1] != 'd')
    elif mode=='relocate':
        a=r.actions.pop(rng.randrange(len(r.actions)))
        choices=[j for j,s in enumerate(rows) if s.base==r.base]
        s=rows[rng.choice(choices)];s.actions.insert(rng.randrange(len(s.actions)+1),a)
        new.routes[layer]=[r for r in rows if r.actions]
    elif mode=='trip_order':
        rows.pop(i);rows.insert(rng.randrange(len(rows)+1),r)
        if rng.random()<.3:r.vehicle=rng.randrange(problem.fleet.e1_count if layer=='e1' else problem.fleet.e2_per_sat_count)
    elif mode == 'reorder' and len(r.actions) > 1:
        a, b = sorted(rng.sample(range(len(r.actions)), 2))
        r.actions[a:b + 1] = reversed(r.actions[a:b + 1])
        if not local_windows_ok(problem, r):
            return None, mode
    elif mode == 'exchange':
        candidates = [other for j, other in enumerate(rows) if i != j and other.base == r.base]
        if not candidates:
            return None, mode
        other = rng.choice(candidates)
        a = rng.randrange(len(r.actions))
        compatible = [j for j, act in enumerate(other.actions) if act[1] == r.actions[a][1]]
        if not compatible:
            return None, mode
        b = rng.choice(compatible)
        r.actions[a], other.actions[b] = other.actions[b], r.actions[a]
        if not local_windows_ok(problem, r) or not local_windows_ok(problem, other):
            return None, mode
    else:return None,mode
    return new,mode
