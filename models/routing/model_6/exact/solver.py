"""One native MILP optimization over the entire declared M6 domain."""
import math
import time

from models.common.no_batch.audit import audit_solution
from models.common.no_batch.instance import VERSION


def solve_exact(problem, time_limit=60, seed=42, verbose=False, *, backend='gurobi',
                strategy='milp', milp_options=None):
    if problem.model_number != 6 or strategy not in ('milp','auto'):
        raise ValueError('M6 exact requires its own problem and direct MILP strategy')
    if not math.isfinite(time_limit) or time_limit <= 0:
        raise ValueError('time_limit must be positive and finite')
    options = dict(milp_options or {})
    allowed = {'threads', 'compact_e2', 'reuse_prefix', 'mileage_bounds', 'segment_network',
               'paid_routes', 'work_bounds', 'free_bounds'}
    if set(options) - allowed:
        raise ValueError(f'M6 milp_options supports {sorted(allowed)}')
    network = options.get('segment_network')
    if network is None:
        network = (not problem.free_assignment and backend == 'gurobi'
                   and problem.total >= 50 and problem.objective_mode == 'total_cost')
    begun = time.perf_counter()
    from .formulation import build_model
    from .solution import extract_solution
    result = dict(schema_version=3, model=6, policy_version=VERSION, batch_mode='no_batch',
                  solver='exact', model_module='models.routing.model_6.exact', solver_module=__name__,
                  e1_trips=[], e2_trips=[], feasible=False)
    info = dict(method='exact', backend=backend, seed=seed, time_limit=time_limit,
                objective_mode=problem.objective_mode, pool_max=problem.pool_max, free_assignment=problem.free_assignment,
                partial_collection=problem.partial_collection,
                restricted_trip_domain=problem.restricted_trip_domain, proven_optimal=False,
                proven_infeasible=False)
    result['info'] = info
    try:
        m, ctx = build_model(problem, deadline=begun+time_limit, compact_e2=options.get('compact_e2'),
                             free_bounds=options.get('free_bounds'), build_info=info,
                             reuse_prefix=options.get('reuse_prefix'), mileage_bounds=options.get('mileage_bounds'),
                             segment_network=network, paid_routes=options.get('paid_routes', True),
                             work_bounds=options.get('work_bounds', True))
        count = len(ctx['segment_network'][1]) if 'segment_network' in ctx else 0
        m.direct_root = bool(count and problem.total >= 50 and backend == 'gurobi')
        info.update(segment_network_requested=network, segment_count=count,
                    implicit_e1_load=ctx['implicit_e1_load'],
                    local_columns=ctx.get('local_columns', 0), work_bound=ctx.get('work_bound'),
                    reuse_total_floor=ctx.get('reuse_total_floor'),
                    segment_seconds=ctx.get('segment_seconds', 0.),
                    operation_floor=ctx.get('operation_floor'), common_floor=ctx.get('common_floor'))
        info.update(variables=len(m.variables), constraints=len(m.rows),
                    nonzeros=sum(len(row[0]) for row in m.rows),
                    compact_e2=ctx['compact_e2'], reuse_prefix=ctx['reuse_prefix'],
                    mileage_bounds=ctx['mileage_bounds'], free_bounds=ctx['free_bounds'],
                    grouped_e1_visits=ctx['grouped_e1_visits'])
        info['build_seconds'] = time.perf_counter()-begun
        remaining = time_limit-(time.perf_counter()-begun)
        if remaining <= 0:
            raise TimeoutError('MILP construction exhausted budget')
        raw = m.solve(backend, remaining, seed, options.get('threads',1), verbose)
        info.update(status=raw['status'], message=raw.get('message'), **raw.get('metrics', {}))
        for key in ('bound','gap'):
            value = raw.get(key)
            info[key] = float(value) if value is not None and math.isfinite(value) else None
        info['proven_infeasible'] = raw['status'] == 'INFEASIBLE'
        if raw['x'] is not None:
            selected = count and ctx['segment_network'][0].value(raw['x']) < .5
            info['selected_formulation'] = 'segments' if selected else 'arcs'
            info['selected_local_routes'] = bool('local_flow' in ctx and ctx['local_flow'].value(raw['x']) > .5)
            result.update(extract_solution(ctx, raw['x']))
            audit = audit_solution(problem, result)
            result['audit'] = audit
            result['feasible'] = audit['valid']
            native_objective=m.objective.value(raw['x'])
            physical_objective = audit['objective']
            info['native_objective']=native_objective
            info['native_pool_certificate']=ctx['pool'].value(raw['x'])
            mismatch=(not math.isclose(native_objective,physical_objective,rel_tol=1e-6,abs_tol=1e-5)
                      if problem.objective_mode=='transport' or raw['status']=='OPTIMAL'
                      else physical_objective>native_objective+1e-5)
            if (info['bound'] is not None and info['bound'] > physical_objective + 1e-5
                    and not math.isclose(info['bound'], physical_objective, rel_tol=1e-6)):
                audit['valid'] = False
                audit['errors'].append(dict(code='MILP_BOUND_ABOVE_PLAN', bound=info['bound'],
                                            physical=physical_objective))
                result['feasible'] = False
            if mismatch:
                audit['valid']=False
                audit['errors'].append(dict(code='MILP_OBJECTIVE_MISMATCH',native=native_objective,physical=physical_objective))
                result['feasible']=False
            elif physical_objective<native_objective-1e-5:
                info['postprocessed_pool_improvement']=native_objective-physical_objective
                info['native_gap']=info.get('gap')
                if info.get('bound') is not None:
                    info['gap']=max(0.,(physical_objective-info['bound'])/max(abs(physical_objective),1e-10))
            if audit['valid']:
                result['container_pool_size'] = audit['minimum_pool_for_schedule']
                result.update(cost=audit['cost'], cost_components=audit['cost']['components'],
                              economic_profile_hash=problem.cost_profile.hash,
                              total_distance=sum(audit['distances'].values()))
                info.update(transport_cost=audit['transport_cost'],
                            objective=physical_objective,
                            proven_optimal=raw['status']=='OPTIMAL')
            else:
                info['status'] = 'AUDIT_FAILED'
        elif raw['status'] == 'TIME_LIMIT':
            info['status'] = 'NO_SOLUTION_FOUND'
    except TimeoutError as exc:
        info.update(status='NO_SOLUTION_FOUND', message=str(exc))
    if info.get('free_bounds'):
        floor = info['free_bounds'][problem.objective_mode]
        native = info.get('bound')
        info['best_bound'] = max(floor, native) if native is not None else floor
        if result['feasible']:
            objective = info['objective']
            info['best_gap'] = max(0., (objective-info['best_bound']) / max(1e-10, abs(objective)))
    info['runtime'] = time.perf_counter()-begun
    return result
