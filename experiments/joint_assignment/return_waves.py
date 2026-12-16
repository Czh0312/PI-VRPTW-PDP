"""Capacity-aware dispatch bands, outbound replenishment and independent empty sweeps."""
from collections import defaultdict
from functools import lru_cache
from itertools import combinations, permutations, product
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.release import _jobs, _vans
from models.routing.model_6.alns.state import State, Route, groups, route_distance, capacity_ok
from models.routing.model_6.alns.warm_start import from_result
from .common import EPS
from .wash_schedule import retime


def layouts(q, orders, stop):
    """Try nearby sites and two-site cuts ranked by extra distance, subject to truck payload."""
    f, depot, dist = q.fleet, q.depot, q.distance
    sites = sorted(q.satellites)
    orders = sorted(orders, key=lambda o:o.id)
    units = {o.id:o.count for o in orders}
    weights = {o.id:o.count*f.container_weight+o.goods_weight for o in orders}

    def possible(ids):
        return (sum(units[o] for o in ids)*f.container_volume <= f.e1_volume_cap+EPS
                and sum(weights[o] for o in ids) <= f.e1_weight_cap+EPS)

    @lru_cache(None)
    def radial(s, ids):
        jobs = _jobs(q, s, [q.order_map[i] for i in ids])
        if len(jobs) > f.e2_per_sat_count*q.operating_policy.e2_max_trips_per_vehicle:
            return float('inf')
        def km(job):
            a,b = (q.order_map[i].customer for i in (job[0],job[-1]))
            return dist(s,a)+dist(a,b)+dist(b,s)
        return sum(map(km,jobs))

    def assignments():
        yield [o.satellite for o in orders]
        if not q.free_assignment:
            return
        for s in sites:
            yield [s]*len(orders)
        for s,t in combinations(sites,2):
            prices = [dist(s,o.customer)-dist(t,o.customer) for o in orders]
            indices = sorted(range(len(orders)), key=prices.__getitem__)
            # Nearby assignments and balanced truckloads even when nearest overloads one site.
            for cut in sorted(range(1,len(orders)),key=lambda i:abs(i-sum(v<=0 for v in prices))):
                left = set(indices[:cut])
                yield [s if i in left else t for i in range(len(orders))]
        for choices in combinations(sites,3):
            yield [min(choices,key=lambda s:(dist(s,o.customer),s)) for o in orders]

    seen, plans = set(), []
    for proposal in assignments():
        if perf_counter() >= stop:
            break
        key = tuple(proposal)
        if key in seen:
            continue
        seen.add(key)
        blocks = defaultdict(list)
        for site,o in zip(proposal,orders):
            blocks[site].append(o.id)
        if len(blocks)>4 or not all(possible(ids) for ids in blocks.values()):
            continue
        names = sorted(blocks)
        choices = [tuple([tuple(names)])]
        if f.e1_count >= 2:
            for n in range(len(names)-1):
                for more in combinations(names[1:],n):
                    a = (names[0],)+more
                    choices.append((a,tuple(s for s in names if s not in a)))
        cheapest = None
        for partition in choices:
            if not all(possible([oid for s in g for oid in blocks[s]]) for g in partition):
                continue
            routes, km = [], 0.
            for subset in partition:
                def length(order):
                    path = (depot,)+order
                    return sum(dist(a,b)+dist(b,a) for a,b in zip(path,path[1:]))
                tour = min(permutations(subset),key=length)
                km += length(tour)
                routes.append(tuple((s,tuple(blocks[s])) for s in tour))
            candidate = km, tuple(routes)
            if cheapest is None or candidate < cheapest:
                cheapest = candidate
        if cheapest:
            km,routes = cheapest
            local = sum(radial(s, tuple(blocks[s])) for s in names)
            score = q.distance_cost['e1']*km+q.distance_cost['e2']*local
            if score < float('inf'):
                plans.append((score, routes))
    return sorted(plans)[:10]


def build(p, bands, mode, flip):
    """Schedule both fleets forward. Actual loading waits are recomputed across all waves."""
    day,f = p.operating_policy,p.fleet
    free = [day.cycle_start]*f.e1_count
    vans = defaultdict(lambda: [(day.cycle_start,0)]*f.e2_per_sat_count)
    st = State()
    for band in bands:
        indices = sorted(range(len(free)), key=lambda v:(free[v],v))
        routes = sorted(band,key=lambda r:-sum(len(ids) for _,ids in r), reverse=flip)
        for vehicle,blocks in zip(indices,routes):
            truck = Route('e1',p.depot,vehicle,[])
            ready = max(p.order_map[o].release_time or day.cycle_start for _,ids in blocks for o in ids)
            t = max(free[vehicle],ready)+day.e1_load_time
            prev, returns = p.depot, {}
            for s,ids in blocks:
                truck.actions.extend((o,'d') for o in ids)
                t += p.travel(prev,s)+p.service(s)
                done = _vans(p,st,s,[p.order_map[o] for o in ids],t,vans[s],mode)
                if done is None:
                    return None
                prev,returns[s] = s,done
            for s,ids in reversed(blocks):
                truck.actions.extend((o,'p') for o in ids)
                t = max(t+p.travel(prev,s),returns[s])+p.service(s)
                prev = s
            free[vehicle] = t+p.travel(prev,p.depot)+day.depot_return_unload_time+day.e1_turnaround_time
            st.routes['e1'].append(truck)
    return st


def construct(q, prior, stop, counts, limit):
    """Choose a capacitated mapping per band only when assignment is permitted."""
    best, cost = prior, float('inf')
    if prior is not None:
        from models.common.no_batch.audit import audit_solution
        cost = audit_solution(q,prior)['objective']
    ledger = defaultdict(list)
    for o in q.orders:
        ledger[o.release_time or 0,o.delivery_window[0]].append(o)
    if not 2 <= len(ledger) <= 4 or len(q.satellites)>10:
        return best
    orderings = []
    cutoff = perf_counter()+.46*(stop-perf_counter())
    for k in sorted(ledger):
        options = layouts(q, ledger[k], cutoff)
        if not options:
            return best
        orderings.append(options)
    plans = sorted(product(*orderings),key=lambda plan:sum(row[0] for row in plan))
    for mode,flip in [('distance',False),('distance',True),('fast',False)]:
        for plan in plans[:32]:
            if perf_counter() >= stop or counts['evaluated'] >= limit:
                return best
            bands = [routes for _,routes in plan]
            mapping = {}
            for band in bands:
                for route in band:
                    for site,ids in route:
                        for oid in ids:
                            customer = q.order_map[oid].customer
                            if mapping.setdefault(customer,site) != site:
                                mapping[customer] = None
            if None in mapping.values():
                continue
            if not q.free_assignment and mapping != input_assignment(q):
                raise ValueError('Cannot reassign a paid satellite')
            fixed = q.assigned(mapping) if q.free_assignment else q
            st = build(fixed,bands,mode,flip)
            counts['wave_plans'] += 1
            if not st:
                continue
            value = retime(fixed,st,limit,stop,counts)
            if value and value['objective'] < cost-EPS:
                cost = value['objective']
                best = dict(value['result'],assignment=mapping)
                counts['seed_accepted'] += 1
    return best


def truck_moves(p, state, result, stop):
    """Merge truck visits or move a whole van's late empties to another sweep."""
    trucks = state.routes['e1']
    vans = result['e2_trips']
    returned = {}
    for van in vans:
        ids = [e['order_id'] for e in van['events'] if e['kind']=='p']
        for oid in ids:
            returned[oid] = van['return_complete'], ids
    moves = []
    mileage = [route_distance(p,r) for r in trucks]
    seen = set()

    def offer(i,j,actions,kind,priority):
        source = [a for a in trucks[i].actions if a not in actions]
        merged = trucks[j].actions+sorted(actions)
        rank = {}
        for oid,k in merged:
            rank.setdefault((p.order_map[oid].satellite,k),len(rank))
        merged.sort(key=lambda a:(a[1],rank[p.order_map[a[0]].satellite,a[1]]))
        r,s = Route('e1',p.depot,trucks[i].vehicle,source), Route('e1',p.depot,trucks[j].vehicle,merged)
        signature = i,j,tuple(source),tuple(merged)
        if signature in seen or not capacity_ok(p,s):
            return
        seen.add(signature)
        diff = (route_distance(p,r) if source else 0)+route_distance(p,s)-mileage[i]-mileage[j]
        if diff <= EPS:
            moves.append((diff, priority, kind, i,j,r,s))

    for i,r in enumerate(trucks):
        for j,s in enumerate(trucks):
            if perf_counter() >= stop:
                return
            if i == j:
                continue
            offer(i,j,set(r.actions),'merge',0)
            for site,kind,ids in groups(p,r):
                offer(i,j,{(o,kind) for o in ids},'shift',1)
                if kind != 'p' or j < i:
                    continue
                # Delaying the last van only can let other empties reach the washer earlier.
                latest = max(ids,key=lambda o:returned[o][0])
                late = returned[latest][1]
                if set(late) < set(ids):
                    offer(i,j,{(o,'p') for o in late},'tail',2)
    for _,_,kind,i,j,r,s in sorted(moves,key=lambda m:m[:5]):
        if perf_counter() >= stop:
            return
        trial = state.copy()
        trial.routes['e1'][i] = r
        trial.routes['e1'][j] = s
        if not r.actions:
            del trial.routes['e1'][i]
        yield kind,trial


def coordinate(p, result, stop, counts, limit, rebuild):
    """Retain the incumbent on failure. Re-time every accepted route change as a whole."""
    current = from_result(p,result)
    best,winner = result['info']['objective'],None

    def accept(kind,trial,ceiling=None):
        nonlocal best,winner
        counts[kind+'_attempts'] += 1
        value = retime(p,trial,limit,stop,counts,ceiling)
        if value and value['objective'] < best-EPS:
            best,winner = value['objective'], value['result']
            counts[kind+'_accepted'] += 1
            return True
        return False

    accept('retime',current,result['container_pool_size']-1)
    if rebuild:
        for _ in range(3):
            if perf_counter() >= stop or counts['evaluated'] >= limit:
                break
            for kind,trial in truck_moves(p,current,winner or result,stop):
                if perf_counter() >= stop or counts['evaluated'] >= limit:
                    return winner
                if accept(kind,trial):
                    current = from_result(p,winner)
                    break
            else:
                break
    return winner
