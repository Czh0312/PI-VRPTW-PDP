"""Decode joint decisions through the existing independently audited projection."""
from math import floor

from models.common.cycle.joint import lift_result
from models.common.cycle.state import empty_result


def extract_solution(problem, m, ctx, info):
    """Extract routes, allocation, pool and calendar; preserve projection audit."""
    import gurobipy as gp

    def integral(v, factor=1):
        value=v if isinstance(v,int) else v.getValue() if isinstance(v,gp.LinExpr) else v.X
        value *= factor
        if abs(value-round(value))>1e-4:
            raise RuntimeError(f'Nonintegral M5 schedule or quantity: {value}')
        return int(round(value))

    def tick(value):
        scale = ctx.get('time_scale', 1)
        if ctx.get('round_times'):
            # All time offsets are integral on the selected K clock.
            # Use the same translation before flooring all event times.
            raw = value if isinstance(value, (int, float)) else value.X
            return floor(raw*scale + 1e-5)
        return integral(value, scale)

    assignment={oid:bid for (oid,bid),v in ctx['assignments'].items() if v.X>.5}
    pool=integral(ctx['pool'])
    cutoffs={bid:tick(value) for bid,value in ctx['cutoffs'].items()}
    selected_problem = problem
    if getattr(problem, 'variable_calendar', False):
        boundaries = [tick(ctx['batch_starts'][b.id]) for b in problem.operating_policy.batches]
        last = problem.operating_policy.batches[-1].id
        boundaries.append(tick(ctx['batch_ends'][last]))
        selected_problem = problem.with_boundaries(boundaries)
        info['proof_scope'] = 'variable_boundaries_independent_cutoffs_joint_cost_integer_time_MILP'
    fixed=selected_problem.project(assignment,pool,cutoffs)
    raw=empty_result(fixed,'exact')
    raw['info']={**info,'objective':None}
    for layer in ('e1','e2'):
        for r in ctx[layer]:
            if r['used'].X<.5:
                continue
            following={a:b for (a,b),v in r['x'].items() if v.X>.5}
            order,cursor=[],-1
            while following.get(cursor,-2)!=-2:
                cursor=following[cursor]
                if cursor in order:
                    raise RuntimeError('Cycle in M5 incumbent')
                order.append(cursor)
            if set(order)!={i for i,v in r['visit'].items() if v.X>.5}:
                raise RuntimeError('Disconnected M5 incumbent')
            trip=dict(trip_id=r['label'],vehicle_id=r['vehicle'],departure=tick(r['start']),
                      return_complete=tick(r['end']),events=[])
            if layer=='e1':
                trip['batch_id']=r['batch'].id
            else:
                trip.update(satellite_id=r['satellite'],trip_index=r['slot'])
            for i in order:
                n=r['nodes'][i]
                event=dict(kind=n['kind'],start=tick(r['times'][i]),quantity=integral(n['quantity']))
                event['site_id' if layer=='e1' else 'order_id']=n['site'] if layer=='e1' else n['order'].id
                trip['events'].append(event)
            raw[layer+'_trips'].append(trip)
    if ctx.get('e2_paths'):
        from .fleet_paths import extract_fleet_paths
        raw['e2_trips'] = extract_fleet_paths(problem, ctx, tick)
    result=lift_result(selected_problem,raw,assignment,pool,'exact',cutoffs)
    if result['audit']['valid'] and getattr(problem, 'variable_calendar', False):
        from models.routing.model_5.timing import close_schedule
        result = close_schedule(problem.parent, problem.count, result)
    return result
