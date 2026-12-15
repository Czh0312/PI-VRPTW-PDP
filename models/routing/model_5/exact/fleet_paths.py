"""M5 E2 path cover over physical tasks, without vehicle-by-trip copies.

A direct edge stays on a trip. A turn edge unloads at the satellite and
starts the next trip of the same vehicle. Paths begin and end at the base.
All decisions are made inside the MILP, including the number of vehicles.
"""
from .return_windows import service_window


def _weight_redundant(orders, fleet, box_cap):
    """At most one distinct undelivered order per full box, even en route."""
    from fractions import Fraction
    from math import ceil

    limit = ceil(box_cap)
    heaviest = sorted((o.goods_weight for o in orders), reverse=True)[:limit]
    mass = sum(map(Fraction, heaviest)) + limit*Fraction(fleet.container_weight)
    return mass <= Fraction(fleet.e2_weight_cap)


def add_fleet_paths(parameters, variables, budget):
    problem = parameters.problem
    for site in problem.satellites:
        orders = [o for o in problem.orders if o.satellite == site]
        if orders:
            variables.e2_paths[site] = _site_paths(parameters, variables, site, orders, budget)


def _site_paths(parameters, variables, site, orders, budget):
    import gurobipy as gp
    from gurobipy import GRB

    m, problem, p, f = variables.model, parameters.problem, parameters.policy, parameters.fleet
    tasks = [(o.id, kind) for o in orders for kind in ('d', 'p')]
    n, horizon = len(tasks), parameters.horizon
    vertices = range(n)
    name = f'e2_paths_{site}_'
    times = [variables.task_times[key] for key in tasks]
    steps = [variables.task_steps[key] for key in tasks]
    items = [problem.order_map[oid] for oid, kind in tasks]
    nodes = [o.customer for o in items]
    windows = [o.delivery_window if kind == 'd' else o.pickup_window
               for o, (_, kind) in zip(items, tasks)]
    if getattr(problem, 'shared_calendar', False):
        clipped = [service_window(problem, o) for o in orders]
        windows = [w for o in clipped for w in (o.delivery_window, o.pickup_window)]
        for time, (lo, hi) in zip(times, windows):
            time.LB, time.UB = lo, hi
    first = m.addVars(n, vtype=GRB.BINARY, name=name+'first')
    last = m.addVars(n, vtype=GRB.BINARY, name=name+'last')
    loaded = m.addVars(n, vtype=GRB.BINARY, name=name+'loaded_departure')
    depart = m.addVars(n, vtype=GRB.INTEGER, lb=p.cycle_start, ub=horizon, name=name+'depart')
    finish = m.addVars(n, vtype=GRB.INTEGER, lb=p.cycle_start, ub=horizon, name=name+'finish')
    prep = p.e2_dispatch_prep_time
    cap = min(p.e2_max_trips_per_vehicle, n)
    trip = m.addVars(n, lb=1, ub=cap, name=name+'trip_number')
    batches = {b.id: i+1 for i, b in enumerate(p.batches)}
    batch = m.addVars(n, lb=1, ub=len(batches), name=name+'supply_batch')
    direct, turns = [], []
    for i in vertices:
        budget()
        for j in vertices:
            if i == j or (tasks[i][1] == 'p' and tasks[i][0] == tasks[j][0]):
                continue
            after = windows[i][0] + items[i].service_time
            if after + problem.travel(nodes[i], nodes[j]) <= windows[j][1]:
                direct.append((i, j))
            via = (problem.travel(nodes[i], site) + p.e2_return_unload_time
                   + p.e2_turnaround_time + problem.travel(site, nodes[j]))
            if cap > 1 and after + via + (prep if tasks[j][1] == 'd' else 0) <= windows[j][1]:
                turns.append((i, j))
    x = m.addVars(direct, vtype=GRB.BINARY, name=name+'within')
    turn = m.addVars(turns, vtype=GRB.BINARY, name=name+'next_trip')

    # Three nonnegative commodities on internal arcs. At a trip boundary
    # full boxes and goods can only enter, and empties can only leave.
    q = sum(o.count for o in orders)
    cw, cv = f.container_weight, f.container_volume
    # All three bounds apply to the same box count. Keep only their minimum.
    # Goods still share the weight limit with those boxes.
    box_cap = min(q, f.e2_volume_cap/cv if cv > 0 else q,
                  f.e2_weight_cap/cw if cw > 0 else q)
    full = m.addVars(direct, ub=q, name=name+'full')
    empty = m.addVars(direct, ub=q, name=name+'empty')
    goods = None
    if not _weight_redundant(orders, f, box_cap):
        goods = m.addVars(direct, ub=f.e2_weight_cap, name=name+'goods')
    starts, work = [], gp.LinExpr()
    distance, driven = gp.LinExpr(), gp.LinExpr()
    pay_time = problem.cost_profile.rates['e2_work_cost_per_minute'] > 0
    paid = m.addVars(n, ub=horizon, name=name+'duration') if pay_time else None
    for i, (oid, kind) in enumerate(tasks):
        budget()
        o = items[i]
        m.addConstr(first[i] + x.sum('*', i) == 1)
        m.addConstr(last[i] + x.sum(i, '*') == 1)
        m.addConstr(turn.sum('*', i) <= first[i])
        m.addConstr(turn.sum(i, '*') <= last[i])
        starts.append(first[i] - turn.sum('*', i))
        m.addConstr(loaded[i] <= first[i])
        m.addConstr(depart[i] >= p.cycle_start + prep * loaded[i])
        m.addConstr(finish[i] + p.e2_turnaround_time <= variables.calendar['completion_deadline'])
        m.addConstr(times[i] >= depart[i] + problem.travel(site, nodes[i]) * first[i])
        back = problem.travel_bounds['inward'][site][nodes[i]]
        m.addConstr(finish[i] >= times[i] + o.service_time + p.e2_return_unload_time
                    + back + (problem.travel(nodes[i], site)-back) * last[i])
        if kind == 'd':
            ys = [(bid, variables.assignments[oid, bid]) for bid in problem.legal_batches[oid]]
            m.addConstr(batch[i] == gp.quicksum(batches[bid] * y for bid, y in ys))
            for bid, y in ys:
                m.addConstr((y == 1) >> (depart[i] >= variables.supply_times[site, bid] + prep))
        else:
            m.addConstr(finish[i] == variables.pickup_returns[oid])

        d = o.count if kind == 'd' else 0
        w = o.goods_weight if kind == 'd' else 0.
        pickup = o.count if kind == 'p' else 0
        boxes_out = d + full.sum(i, '*') - full.sum('*', i)
        boxes_back = pickup + empty.sum('*', i) - empty.sum(i, '*')
        if goods is None:
            # Store just the residual flows. On i -> j the delivery at j
            # and any boxes just picked up at i must already be on board.
            boxes_out += gp.quicksum(items[j].count*x[i, j] for j in vertices
                                     if (i, j) in x and tasks[j][1] == 'd') - d*x.sum('*', i)
            boxes_back += gp.quicksum(items[j].count*x[j, i] for j in vertices
                                      if (j, i) in x and tasks[j][1] == 'p') - pickup*x.sum(i, '*')
        m.addConstr(boxes_out >= loaded[i])
        m.addConstr(boxes_out <= box_cap * loaded[i])
        if goods is not None:
            mass_out = w + goods.sum(i, '*') - goods.sum('*', i)
            m.addConstr(mass_out >= 0)
            m.addConstr(mass_out + cw * boxes_out <= f.e2_weight_cap * loaded[i])
        m.addConstr(boxes_back >= 0)
        m.addConstr(boxes_back <= box_cap * last[i])
        distance += problem.distance(site, nodes[i])*first[i] + problem.distance(nodes[i], site)*last[i]
        if pay_time:
            # Pay each trip exactly once, including preparation and return unloading.
            m.addConstr(paid[i] <= horizon * first[i])
            m.addConstr((first[i] == 1) >> (paid[i] == finish[i] - depart[i]))
            work += paid[i] + prep * loaded[i]
            driven += problem.travel(site, nodes[i])*first[i] + problem.travel(nodes[i], site)*last[i]

    for index, ((i, j), arc) in enumerate(x.items()):
        if index % 128 == 0:
            budget()
        transit = problem.travel(nodes[i], nodes[j])
        count = full[i, j] + empty[i, j]
        if goods is None:
            if tasks[i][1] == 'p':
                count += items[i].count*arc
            if tasks[j][1] == 'd':
                count += items[j].count*arc
        m.addConstr(count <= box_cap * arc)
        if goods is not None:
            m.addConstr(goods[i, j] + cw * count <= f.e2_weight_cap * arc)
        # Time is nondecreasing on every path and every delivery-to-pickup
        # precedence. Only zero-duration arcs can participate in a cycle.
        elapsed = items[i].service_time+transit
        if elapsed == 0:
            m.addConstr((arc == 1) >> (steps[j] >= steps[i] + 1))
        if windows[i][1]+elapsed > windows[j][0]:
            m.addConstr((arc == 1) >> (times[j] >= times[i]+elapsed))
        m.addConstr((arc == 1) >> (depart[j] == depart[i]))
        m.addConstr((arc == 1) >> (finish[j] == finish[i]))
        m.addConstr((arc == 1) >> (batch[j] == batch[i]))
        if cap > 1:
            # Labels count trips along a path. A direct arc cannot decrease
            # the label, a turn increases it, and an unused pair is free.
            m.addConstr(trip[j] >= trip[i]+(cap-1)*(arc-1)+cap*turn.get((i, j), 0))
        distance += problem.distance(nodes[i], nodes[j]) * arc
        if pay_time:
            driven += transit * arc
    for index, ((i, j), link) in enumerate(turn.items()):
        if index % 128 == 0:
            budget()
        elapsed = (items[i].service_time+problem.travel(nodes[i], site)+p.e2_return_unload_time
                   + p.e2_turnaround_time+problem.travel(site, nodes[j]))
        if elapsed == 0:
            m.addConstr((link == 1) >> (steps[j] >= steps[i] + 1))
        if (i, j) not in x:
            m.addConstr(trip[j] >= trip[i]+1-cap*(1-link))
        m.addConstr((link == 1) >> (depart[j] >= finish[i] + p.e2_turnaround_time + prep * loaded[j]))

    vehicles, trips = gp.quicksum(starts), first.sum()
    m.addConstr(vehicles >= 1)
    m.addConstr(vehicles <= f.e2_per_sat_count)
    m.addConstr(trips <= cap * vehicles)
    if pay_time:
        m.addConstr(work >= driven + sum(o.service_time for o in items)
                    + p.e2_return_unload_time * trips + prep * loaded.sum())
    return dict(tasks=tasks, first=first, last=last, direct=x, turns=turn,
                depart=depart, finish=finish, vehicles=vehicles, trips=trips,
                distance=distance, work_ticks=work)


def extract_fleet_paths(problem, context, integral):
    """Decode the chosen vehicle paths and reject missing or repeated tasks."""
    routes = []
    for site, data in context['e2_paths'].items():
        tasks = data['tasks']
        direct = {i:j for (i, j), x in data['direct'].items() if x.X > .5}
        turns = {i:j for (i, j), x in data['turns'].items() if x.X > .5}
        starts = sorted({i for i, x in data['first'].items() if x.X > .5} - set(turns.values()))
        visited = set()
        for vehicle, first in enumerate(starts):
            slot, cursor = 0, first
            while cursor is not None:
                start, events = cursor, []
                while True:
                    if cursor in visited:
                        raise RuntimeError('Repeated task on selected M5 vehicle path')
                    visited.add(cursor)
                    oid, kind = tasks[cursor]
                    events.append(dict(order_id=oid, kind=kind,
                                       start=integral(context['variables'].task_times[oid, kind]),
                                       quantity=problem.order_map[oid].count))
                    if cursor not in direct:
                        break
                    cursor = direct[cursor]
                routes.append(dict(trip_id=f'e2_{site}_{vehicle}_{slot}', satellite_id=site,
                                   vehicle_id=vehicle, trip_index=slot, events=events,
                                   departure=integral(data['depart'][start]),
                                   return_complete=integral(data['finish'][cursor])))
                cursor = turns.get(cursor)
                slot += 1
        if len(visited) != len(tasks):
            raise RuntimeError('Missing task on selected M5 vehicle path')
    return routes
