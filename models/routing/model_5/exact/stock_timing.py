"""Inventory deadlines and batch timing links for the shared M5 calendar."""
from bisect import bisect_left
from collections import defaultdict

from models.common.gurobi_disjunction import check_deadline


def _thresholds(problem, envelope):
    """Combine events only within the same deadline class and type.

    An order due exactly at an event can still load at the event. Only
    strictly earlier deadlines must already have loaded in earlier batches.
    """
    deadlines = sorted(set(envelope['latest'].values()))
    wash = problem.operating_policy.cleaning_duration
    loaded = defaultdict(list)
    for oid, tick in envelope['latest'].items():
        loaded[bisect_left(deadlines, tick)].append(oid)
    floors = {}
    for tick in envelope['clean'].values():
        for kind, event in (('depot', tick-wash), ('clean', tick)):
            key = kind, bisect_left(deadlines, event)
            floors[key] = min(event, floors.get(key, event))
    events = {t: bisect_left(deadlines, t) for t in sorted(set(floors.values()))}
    depot, clean = {}, defaultdict(list)
    for oid, tick in envelope['clean'].items():
        depot[oid] = floors['depot', bisect_left(deadlines, tick-wash)]
        clean[floors['clean', bisect_left(deadlines, tick)]].append(oid)
    return events, loaded, depot, clean


def add_stock_timing(problem, ctx, envelope, scale, deadline):
    """Give each load an optimistic credit for already recovered, washed boxes.

    At an integer schedule choose z[t,b] = 1 exactly when batch b loads
    at or after t. This witness also works with a refined clock. Relaxing
    z to continuous leaves all such schedules feasible.
    """
    import gurobipy as gp
    v = ctx['variables']
    m = v.model
    bids = list(v.calendar['prefix_active'])
    events, loaded, depot, clean = _thresholds(problem, envelope)
    q = {o.id: o.count for o in problem.orders}
    quota = {t: sum(q[i] for i in group) for t, group in clean.items()}
    previous = {}
    prior = {o: gp.LinExpr() for o in q}
    for a, b in zip(bids, bids[1:]):
        check_deadline(deadline)
        for oid in q:
            prior[oid] += ctx['assignments'].get((oid, a), 0)
        z = m.addVars(list(events), ub=1, name=f'event_possible_{b}')
        credits = m.addVars(list(clean), ub=quota, name=f'clean_credit_{b}')
        first = problem.operating_policy.cycle_start
        last, left = first, 0
        earliest = gp.LinExpr(first)
        for j, (tick, rank) in enumerate(events.items()):
            if j:
                m.addConstr(z[tick] <= z[last])
            if previous:
                m.addConstr(previous[tick] <= z[tick])
            for index in range(left, rank):
                for oid in loaded[index]:
                    m.addConstr(z[tick] <= prior[oid])
            earliest += (tick-last) * z[tick]
            last, left = tick, rank
        m.addConstr(ctx['batch_starts'][b] >= scale*earliest, name=f'event_clock_{b}')
        for oid, tick in depot.items():
            m.addConstr(v.calendar['recovered'][oid, a] <= z[tick])
        for tick, group in clean.items():
            m.addConstr(credits[tick] <= quota[tick]*z[tick])
            m.addConstr(credits[tick] <= gp.quicksum(
                q[i]*v.calendar['recovered'][i, a] for i in group))
        m.addConstr(v.calendar['available_returns'][b] <= credits.sum(), name=f'washed_by_{b}')
        if problem.operating_policy.cleaning_duration:
            _wash_span(problem, ctx, a, b, scale)
        previous = z
    return dict(event_groups=len(events), load_positions=len(bids)-1, clean_groups=len(clean))


def _wash_span(problem, ctx, a, b, scale):
    """If a previous-batch box is credited, allow the return AND the wash."""
    from gurobipy import GRB
    v = ctx['variables']
    m = v.model
    p = problem.operating_policy
    travel = problem.travel_bounds['outward']
    inbound = min(problem.service(s) + travel[s][problem.depot] + p.depot_return_unload_time
                  for s in problem.satellites)
    # Even if *all* earlier batches were already clean, a shortage must
    # come from the immediately preceding cutoff.
    cap = min(problem.total, problem.pool_max)
    needs_wash = m.addVar(vtype=GRB.BINARY, name=f'needs_previous_{b}')
    stock_deficit = v.calendar['loaded_to'][b] - v.pool - v.calendar['collected_before'][a]
    m.addConstr(stock_deficit <= cap*needs_wash, name=f'previous_credit_{b}')
    m.addConstr(ctx['batch_starts'][b] - ctx['cutoffs'][a] >= scale*(
        inbound*v.calendar['prefix_active'][a] + p.cleaning_duration*needs_wash),
        name=f'previous_wash_time_{b}')
