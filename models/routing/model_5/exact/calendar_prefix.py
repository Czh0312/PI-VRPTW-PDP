"""A single M5 path/calendar model with the original integer clock for each K.

A K-selector activates positions 1..K. Unused positions have length zero
and no vehicles. No route, solution or cost cap is supplied from outside.
"""
from collections import defaultdict
from copy import copy

from models.common.gurobi_disjunction import check_deadline
from models.common.cycle.count_screening import infeasible_count_certificate
from .parameters import necessary_time_bounds
from .preprocessing import temporal_assignment_bounds


def productive_envelope(problem):
    """Necessary times in original ticks. Use shortest paths, including on nonmetric inputs."""
    p = problem.operating_policy
    travel = problem.travel_bounds['outward']
    intervals = necessary_time_bounds(problem)['intervals']
    latest = {r['order']: r['latest_loading'] for r in intervals}
    depot = {r['order']: r['earliest_clean'] - p.cleaning_duration for r in intervals}
    inward = {s: problem.service(s) + travel[s][problem.depot] + p.depot_return_unload_time
              for s in problem.satellites}
    satellite = {o.id: depot[o.id] - inward[o.satellite] for o in problem.orders}
    first = max(problem.minimum_phase_ticks, min(
        p.e1_load_time + travel[problem.depot][s] + problem.service(s) for s in problem.satellites))
    last = max(problem.minimum_phase_ticks, min(inward.values()))
    # Each productive batch needs a distinct delivery and a distinct return.
    # An order's pickup has a single return time, even for multiple boxes.
    starts, cuts = [p.cycle_start], []
    for sat_tick, depot_tick in zip(sorted(satellite.values()), sorted(depot.values())):
        cuts.append(max(starts[-1] + first, sat_tick))
        starts.append(max(cuts[-1] + last, depot_tick))
    return dict(starts=starts, cutoffs=cuts, latest=latest, satellite=satellite,
                clean={r['order']: r['earliest_clean'] for r in intervals},
                delivery_span=first, return_span=last)


def time_certificate(envelope, count, horizon):
    starts, deadlines = envelope['starts'], sorted(envelope['latest'].values(), reverse=True)
    if count > len(deadlines):
        return dict(reason='more_productive_batches_than_orders', batch_count=count,
                    order_count=len(deadlines))
    for pos in range(count):
        # Positions pos..K-1 still require K-pos different deliverable orders.
        limit = deadlines[count-pos-1]
        if starts[pos] > limit:
            return dict(reason='productive_start_after_deadline', batch=pos+1,
                        earliest_start=starts[pos], remaining_batches=count-pos,
                        latest_possible_start=limit, clock='original_ticks')
    if starts[count] > horizon:
        return dict(reason='productive_end_after_horizon', earliest_end=starts[count],
                    horizon=horizon, clock='original_ticks')
    return None


def _screen(problem, deadline):
    envelope = productive_envelope(problem)
    retained, screened = {}, {}
    for k in problem.batch_count_candidates:
        check_deadline(deadline)
        proof = time_certificate(envelope, k, problem.operating_policy.cycle_end)
        if proof is None:
            child = problem.for_count(k)
            proof = infeasible_count_certificate(child)
            if proof is None:
                bounds = temporal_assignment_bounds(child)
                proof = bounds['certificate']
            if proof is None:
                retained[k] = (child, bounds)
                continue
        screened[k] = proof
    return retained, screened, envelope


def _prefix_child(problem, retained, envelope, factors):
    n = max(retained)
    child = copy(retained[n][0])
    p = child.operating_policy
    bids = [b.id for b in p.batches]
    child.optional_batch_prefix = True
    child.shared_calendar = True
    child.prefix_original_counts = tuple(problem.batch_count_candidates)
    child.prefix_retained_counts = tuple(retained)
    child.clock_steps = {k: factors[n]/f for k, f in factors.items()}
    lo, hi = p.cycle_start, p.cycle_end
    child.start_bounds = {b: ((lo, lo) if i == 0 and not child.no_work_window else (lo, hi))
                          for i, b in enumerate(bids)}
    child.end_bounds = {b: ((hi, hi) if i == n-1 and not child.no_work_window else (lo, hi))
                        for i, b in enumerate(bids)}
    child.cutoff_bounds = dict.fromkeys(bids, (lo, hi))
    child.legal_batches = {
        o.id: tuple(b for i, b in enumerate(bids)
                    if envelope['starts'][i] <= envelope['latest'][o.id]
                    and any(b in bounds['domains'][o.id] for _, bounds in retained.values()))
        for o in child.orders
    }
    return child


def _time_variables(ctx, include_calendar):
    v = ctx['variables']
    if include_calendar:
        yield from ctx['batch_starts'].values()
        yield from ctx['cutoffs'].values()
        yield v.calendar['completion_deadline']
    yield from v.supply_times.values()
    yield from v.task_times.values()
    yield from v.pickup_returns.values()
    for route in ctx['e1']:
        yield route['start']
        yield route['end']
        yield from route['times'].values()
    for path in ctx['e2_paths'].values():
        yield from path['depart'].values()
        yield from path['finish'].values()


def _link_clocks(model, ctx, child, factors, selectors):
    """T / scale = integer + r_f/f, 0 <= r_f < f only for the selected refinement.

    Represent all physical times in the largest K's units. This avoids
    rounding a refined clock, or multiplying all data by a large LCM.
    Explicit calendar grids already impose their own integer coordinates.
    """
    import gurobipy as gp
    from gurobipy import GRB

    rates = child.cost_profile.rates
    if not rates['e1_work_cost_per_minute'] and not rates['e2_work_cost_per_minute']:
        # With no price on time, all physical timing constraints (for
        # fixed binaries) are differences of times with integral offsets
        # on the selected clock. A common floor preserves every inequality.
        for t in _time_variables(ctx, child.parent.calendar_decision_grid_seconds is None):
            if isinstance(t, gp.Var):
                t.VType = GRB.CONTINUOUS
        ctx['round_times'] = True
        return
    if len(set(factors.values())) == 1:
        return
    scale = factors[child.count]
    active = {f: gp.quicksum(selectors[k] for k in factors if factors[k] == f)
              for f in sorted(set(factors.values())) if f > 1}
    include_calendar = child.parent.calendar_decision_grid_seconds is None
    for t in _time_variables(ctx, include_calendar):
        if not isinstance(t, gp.Var):
            continue
        t.VType = GRB.CONTINUOUS
        whole = model.addVar(vtype=GRB.INTEGER, ub=child.operating_policy.cycle_end//scale)
        value = scale * whole
        for f, chosen in active.items():
            part = model.addVar(vtype=GRB.INTEGER, ub=f-1)
            model.addConstr(part <= (f-1)*chosen)
            value += (scale/f)*part
        model.addConstr(t == value)


def _strengthen(model, ctx, child, retained, envelope, factors):
    import gurobipy as gp
    v = ctx['variables']
    selectors = v.calendar['prefix_count_selectors']
    active = v.calendar['prefix_active']
    scale = factors[child.count]
    bids = list(active)
    model.addConstr(ctx['pool'] >= gp.quicksum(
        bounds['pool_lower_bound']*selectors[k] for k, (_, bounds) in retained.items()))
    latest = sorted(envelope['latest'].values(), reverse=True)
    for i, b in enumerate(bids):
        start, cutoff, end = ctx['batch_starts'][b], ctx['cutoffs'][b], ctx['batch_ends'][b]
        model.addConstr(active[b] == gp.quicksum(selectors[k] for k in retained if k > i))
        model.addConstr(cutoff >= start + scale * envelope['delivery_span'] * active[b])
        model.addConstr(end >= cutoff + scale * envelope['return_span'] * active[b])
        model.addConstr(start >= scale * envelope['starts'][i] * active[b])
        model.addConstr(start <= gp.quicksum(
            (scale*latest[k-i-1] if k > i else child.operating_policy.cycle_end)*selectors[k]
            for k in retained))
        model.addConstr(cutoff >= scale * envelope['cutoffs'][i] * active[b])
    for (oid, b), y in ctx['assignments'].items():
        legal = [k for k, (_, bounds) in retained.items() if b in bounds['domains'][oid]]
        if len(legal) < len(retained):
            model.addConstr(y <= gp.quicksum(selectors[k] for k in legal))
        model.addConstr((y == 1) >> (ctx['batch_starts'][b] <= scale * envelope['latest'][oid]))
    for oid, tick in envelope['satellite'].items():
        v.pickup_returns[oid].LB = scale * tick
    count = model.addVar(vtype=gp.GRB.INTEGER, lb=min(retained), ub=max(retained), name='batch_count')
    model.addConstr(count == active.sum())
    _link_clocks(model, ctx, child, factors, selectors)
    return selectors, count


def build_shared_calendar(problem, *, build_fixed, verbose, deadline, compact_e2,
                          routing_cuts=False, stock_timing=False, transport_bounds=False, **unused):
    """Build once, with one selected prefix and a shared vehicle fleet."""
    import gurobipy as gp
    from gurobipy import GRB

    retained, screened, envelope = _screen(problem, deadline)
    check_deadline(deadline)
    if not retained:
        # Retain one explicit contradiction for Gurobi's infeasibility proof.
        model = gp.Model('model5_empty_calendar')
        model.Params.OutputFlag = int(verbose)
        model.Params.Threads = 1
        model.Params.MIPGap = 0
        model.Params.MIPGapAbs = 0
        selectors = model.addVars(problem.batch_count_candidates, vtype=GRB.BINARY, ub=0)
        count = model.addVar(vtype=GRB.INTEGER, lb=1, name='batch_count')
        pool = model.addVar(vtype=GRB.INTEGER, lb=problem.pool_min, ub=problem.pool_max,
                            name='container_pool')
        model.addConstr(selectors.sum() == 1)
        model.addConstr(count == gp.quicksum(k*x for k, x in selectors.items()))
        model.update()
        return model, dict(blocks={}, selectors=selectors, batch_count=count, pool=pool,
                           screened_counts=screened, clock_groups={})
    base = problem.operating_policy.time_tick_subdivision
    factors = {k: p.operating_policy.time_tick_subdivision//base for k, (p, _) in retained.items()}
    child = _prefix_child(problem, retained, envelope, factors)
    model, ctx = build_fixed(child, verbose=verbose, deadline=deadline,
                             compact_e2=compact_e2, preprocessing=False)
    try:
        selectors, count = _strengthen(model, ctx, child, retained, envelope, factors)
        timing = {}
        if stock_timing:
            from .stock_timing import add_stock_timing
            timing = add_stock_timing(problem, ctx, envelope, factors[child.count], deadline)
        cut_counts = {}
        if routing_cuts:
            from .routing_bounds import add_stock_crossings, add_trip_crossings
            cut_counts['stock'] = add_stock_crossings(problem, ctx, envelope, retained, deadline)
            cut_counts['trip'] = add_trip_crossings(problem, ctx, deadline)
        transport = {}
        if transport_bounds is not False:
            from .transport_bounds import add_transport_bounds
            transport = add_transport_bounds(problem, ctx, envelope, retained, deadline, transport_bounds)
        blocks, groups = {}, defaultdict(list)
        for k, (original, _) in retained.items():
            groups[factors[k]].append(k)
            sub = dict(ctx, time_scale=factors[k]/factors[child.count])
            sub['cutoffs'] = {b.id: ctx['cutoffs'][b.id] for b in original.operating_policy.batches}
            blocks[k] = dict(problem=original, context=sub)
        model.update()
        check_deadline(deadline)
        return model, dict(blocks=blocks, selectors=selectors, batch_count=count, pool=ctx['pool'],
                           screened_counts=screened, clock_groups=dict(groups), routing_cut_counts=cut_counts,
                           stock_timing=timing, transport_bounds=transport)
    except BaseException:
        model.dispose()
        raise
