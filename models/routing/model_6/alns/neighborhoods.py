"""Order destroy/repair and route/reuse neighborhoods for M6."""
from collections import defaultdict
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
        t=max(value['issue'].values(),key=lambda t:sum(value['issue'][a]<=t<value['clean'][a] for a in ids))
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


def _ordered(actions, oid):
    """On a mixed trip, delivery must precede collection of the same box."""
    return (oid, 'd') not in actions or (oid, 'p') not in actions or (
        actions.index((oid, 'd')) < actions.index((oid, 'p')))


def insertion_options(problem,state,layer,action,rng,deadline=None):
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
            return proposals
    for i,r in enumerate(rows):
        if deadline is not None and time.perf_counter()>=deadline:return []
        if r.base!=base:continue
        old=route_distance(problem,r)
        oldspan=max(priority(problem,layer,a) for a in r.actions)-min(priority(problem,layer,a) for a in r.actions)
        for j in range(len(r.actions)+1):
            acts=r.actions[:j]+[action]+r.actions[j:]
            if not _ordered(acts, action[0]):continue
            rr=Route(layer,base,r.vehicle,acts)
            if not capacity_ok(problem,rr) or not local_windows_ok(problem,rr):continue
            spread=max(priority(problem,layer,a) for a in acts)-min(priority(problem,layer,a) for a in acts)
            score=problem.distance_cost[layer]*(route_distance(problem,rr)-old)+.001*(spread-oldspan)/60
            proposals.append((score,('insert',i,j,r.vehicle)))
    n=problem.fleet.e1_count if layer=='e1' else problem.fleet.e2_per_sat_count
    cap=problem.e1_max_trips if layer=='e1' else problem.operating_policy.e2_max_trips_per_vehicle
    for v in range(n):
        if sum(r.base==base and r.vehicle==v for r in rows)>=cap:continue
        rr=Route(layer,base,v,[action])
        if not capacity_ok(problem,rr):continue
        distance=problem.distance_cost[layer]*route_distance(problem,rr)
        target=priority(problem,layer,action)
        # Only the order on this vehicle matters. Crossing another vehicle
        # would duplicate a proposal without changing the precedence graph.
        chain = [(i, min(priority(problem,layer,a) for a in r.actions))
                 for i,r in enumerate(rows) if r.base==base and r.vehicle==v]
        inversion = sum(max(0, target - t) for _, t in chain)
        for i, t in chain:
            proposals.append((distance+.001*inversion/60,('new',i,0,v)))
            inversion += t - target
        proposals.append((distance+.001*inversion/60,('new',len(rows),0,v)))
    return sorted(proposals,key=lambda x:x[0])


def repair(problem,state,removed,name,rng,deadline=None):
    for layer in ('e1','e2'):
        pending=[(oid,k) for oid in sorted(removed) for k in ('d','p')]
        while pending:
            if deadline is not None and time.perf_counter()>=deadline:return None
            if name=='regret2':
                choices=[]
                for action in pending:
                    options=insertion_options(problem,state,layer,action,rng,deadline)
                    if not options:return None
                    regret=(options[1][0]-options[0][0]) if len(options)>1 else 1e6
                    choices.append((regret,action,options))
                _,action,options=max(choices,key=lambda x:x[0])
            else:
                action=(rng.choice(pending) if name=='randomized' else min(pending,key=lambda a:priority(problem,layer,a)))
                options=insertion_options(problem,state,layer,action,rng,deadline)
                if not options:return None
            option=options[rng.randrange(min(4,len(options)))] if name=='randomized' else options[0]
            _,(mode,i,j,v)=option
            if mode=='insert':state.routes[layer][i].actions.insert(j,action)
            else:
                base=problem.depot if layer=='e1' else problem.order_map[action[0]].satellite
                state.routes[layer].insert(i,Route(layer,base,v,[action]))
            pending.remove(action)
    return state


def mutate(problem,state,value,rng):
    new=state.copy();mode=rng.choice(('split','merge','relocate','trip_order','reuse'))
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
    elif mode=='relocate':
        a=r.actions.pop(rng.randrange(len(r.actions)))
        choices=[j for j,s in enumerate(rows) if s.base==r.base]
        s=rows[rng.choice(choices)];s.actions.insert(rng.randrange(len(s.actions)+1),a)
        new.routes[layer]=[r for r in rows if r.actions]
    elif mode=='trip_order':
        rows.pop(i);rows.insert(rng.randrange(len(rows)+1),r)
        if rng.random()<.3:r.vehicle=rng.randrange(problem.fleet.e1_count if layer=='e1' else problem.fleet.e2_per_sat_count)
    else:return None,mode
    return new,mode
