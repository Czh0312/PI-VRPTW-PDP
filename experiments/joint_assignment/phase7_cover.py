"""Tight stock witnesses using a restricted set of five dispatch intervals."""
from collections import defaultdict
from itertools import combinations, permutations

from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.state import Route, State, route_distance
from .common import K1, K2


def trip(p, s, ids, start, stop):
    """Use at most two boxes. A dedicated truck waits for all vans of this site."""
    day = p.operating_policy
    out = start+day.e1_load_time+p.travel(p.depot, s)+p.service(s)+day.e2_dispatch_prep_time
    back = (day.e2_return_unload_time+p.service(s)+p.travel(s, p.depot)+day.depot_return_unload_time
            + day.cleaning_duration)
    best = None
    for order in permutations(ids):
        options = [[(i, k) for i in order for k in ('d', 'p')]]
        if len(ids) == 2:
            for returns in (order, order[::-1]):
                options.append([(i, 'd') for i in order]+[(i, 'p') for i in returns])
        for seq in options:
            now, node, due = out, s, {}
            for i, kind in seq:
                o = p.order_map[i]
                left, right = o.delivery_window if kind == 'd' else o.pickup_window
                now = max(left, now+p.travel(node, o.customer), due.get(i, 0))
                if now > right:
                    break
                now += o.service_time
                due[i], node = now+o.min_use_time, o.customer
            else:
                if now+p.travel(node, s)+back <= stop:
                    cost = K2*route_distance(p, Route('e2', s, 0, seq))
                    if best is None or cost < best[0]:
                        best = cost, seq
    return best


def cover(p, times, env, cache, second=None):
    import gurobipy as gp
    with gp.Model(env=env) as model:
        model.Params.Threads = 1
        model.Params.TimeLimit = 4
        model.Params.Seed = 42
        visits, by_round = defaultdict(list), []
        count = model.addVar(vtype='I', lb=1, ub=p.total, obj=10000)
        # Stagger the two vehicles if a midday customer holds a box across
        # the usual boundary. Each truck then has its own reserved stock.
        calendars = [times, second] if second else [times]
        reserve = [model.addVar(vtype='I') for _ in calendars] if second else [count]
        if second:
            model.addConstr(gp.quicksum(reserve) == count)
        site_use = defaultdict(list)
        for step, track in ((k, v) for k in range(len(times)-1) for v in range(len(calendars))):
            start, stop = calendars[track][step:step+2]
            ids = [o.id for o in p.orders if o.delivery_window[1] >= start and o.delivery_window[0] < stop]
            used, layer = [], []
            for site in p.satellites:
                key = site, start, stop
                if key not in cache:
                    cache[key] = [(job, t) for k in (1, 2) for job in combinations(ids, k)
                                  if (t := trip(p, site, job, start, stop))]
                if not cache[key]:
                    continue
                truck = model.addVar(vtype='B', obj=K1*(p.distance(p.depot, site)+p.distance(site, p.depot)))
                used.append(truck)
                site_use[step, site].append(truck)
                vans = []
                for job, (cost, actions) in cache[key]:
                    x = model.addVar(vtype='B', obj=cost)
                    vans.append(x)
                    layer.append((site, job, actions, x))
                    for i in job:
                        visits[i].append(x)
                model.addConstr(gp.quicksum(vans) <= p.fleet.e2_per_sat_count*truck)
            model.addConstr(gp.quicksum(used) <= (1 if second else p.fleet.e1_count))
            model.addConstr(gp.quicksum(len(job)*x for _, job, _, x in layer) <= reserve[track])
            by_round.append((track, layer))
        if second:
            for assigned in site_use.values():
                model.addConstr(gp.quicksum(assigned) <= 1)
        for o in p.orders:
            model.addConstr(gp.quicksum(visits[o.id]) == 1)
        model.optimize()
        if not model.SolCount:
            return
        state, mapping, prior = State(), {}, defaultdict(list)
        for track, layer in by_round:
            groups = defaultdict(list)
            for s, job, actions, x in layer:
                if x.X > .5:
                    groups[s].append((job, actions))
            current = []
            for v, (site, jobs) in enumerate(groups.items()):
                ids = [i for job, _ in jobs for i in job]
                mapping.update({p.order_map[i].customer: site for i in ids})
                for j, (_, actions) in enumerate(jobs):
                    state.routes['e2'].append(Route('e2', site, j, actions))
                state.routes['e1'].append(Route('e1', p.depot, track if second else v,
                                                [(i, k) for k in ('d', 'p') for i in ids]))
                state.reuse.extend((prev, ids[0]) for prev in prior[track])
                current.append(ids[0])
            if current:
                prior[track] = current
        val = evaluate(p.assigned(mapping), state)
        if not val or not val['result']['feasible'] or val['pool'] > count.X+1e-6:
            raise ValueError('Restricted wave cover failed physical replay')
        return val['pool'], val['objective'], {k: val['result'][k] for k in ('model', 'policy_version', 'e1_trips', 'e2_trips')} | dict(assignment=mapping)


def additional_plans(p):
    import gurobipy as gp
    best, cache = {}, {}
    with gp.Env(params={'OutputFlag': 0}) as env:
        for t1, t2, t3, t4 in [(735, 900, 1090, 1250), (735, 900, 1100, 1260),
                               (735, 900, 1095, 1260), (735, 900, 1105, 1260),
                               (740, 915, 1100, 1265), (740, 915, 1100, 1270),
                               (740, 915, 1110, 1270), (740, 915, 1080, 1245)]:
            times = [t*60 for t in (420, t1, t2, t3, t4, 1860)]
            result = cover(p, times, env, cache)
            if result:
                n, cost, plan = result
                if n not in best or cost < best[n][0]:
                    best[n] = cost, plan
        # A 14:00–16:00 order can return on truck 2 while truck 1 is
        # already supplying the 16:00 band. Retain disjoint box reserves.
        if any(o.delivery_window == (14*3600, 16*3600) for o in p.orders):
            result = cover(p, [t*60 for t in (420, 735, 900, 1100, 1260, 1860)], env, cache,
                           second=[t*60 for t in (420, 735, 970, 1125, 1280, 1860)])
            if result:
                n, cost, plan = result
                if n not in best or cost < best[n][0]:
                    best[n] = cost, plan
    return best
