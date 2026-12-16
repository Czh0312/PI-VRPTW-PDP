"""Keep the audited timetable independently of the topology used for search."""
from copy import deepcopy

from models.common.no_batch.audit import audit_solution
from models.common.no_batch.instance import VERSION
from .state import Route, State


def from_result(problem, result):
    """Recover the route state with the original loading times as lower bounds."""
    return prepare_warm_start(problem, result)[0]


def prepare_warm_start(problem, result):
    audit = audit_solution(problem, result)
    if not audit['valid']:
        raise ValueError(f"M6 warm start failed independent audit: {audit['errors'][:3]}")
    # Never trust an imported objective, feasibility flag, or proof. The same
    # physical plan can be supplied under new prices or a different objective.
    pool = audit['minimum_pool_for_schedule']
    plan = dict(schema_version=3, model=6, policy_version=VERSION, batch_mode='no_batch',
                time_unit='ticks', feasible=True, container_pool_size=pool,
                e1_trips=deepcopy(result['e1_trips']), e2_trips=deepcopy(result['e2_trips']))
    incumbent = dict(result=plan, pool=pool, cost=audit['transport_cost'], objective=audit['objective'])
    state=State()
    for layer in ('e1','e2'):
        for trip in sorted(result[layer+'_trips'],key=lambda r:r['loading_start']):
            state.initial_loads[layer, len(state.routes[layer])] = trip['loading_start']
            actions=[]
            for event in trip['events']:
                ids=event['order_ids'] if layer=='e1' else [event['order_id']]
                actions.extend((oid,event['kind']) for oid in ids)
            state.routes[layer].append(Route(layer,problem.depot if layer=='e1' else trip['satellite_id'],trip['vehicle_id'],actions))
    # Reuse successor matching reproduces the incumbent's available stock even
    # when an earliest schedule would otherwise move later load operations up.
    issued=[];returned=[]
    for t in result['e1_trips']:
        for e in t['events']:
            for oid in e['order_ids']:
                units = problem.order_map[oid].count
                if e['kind'] == 'd':
                    issued.extend([(t['loading_start'], oid)] * units)
                else:
                    returned.extend([(t['return_complete'] + problem.operating_policy.cleaning_duration, oid)] * units)
    free=list(sorted(returned))
    for time,oid in sorted(issued):
        eligible=[(i,t,a) for i,(t,a) in enumerate(free) if t<=time and a!=oid]
        if eligible:
            i, _, a = max(eligible, key=lambda x:x[1])
            free.pop(i)
            if (a, oid) not in state.reuse:
                state.reuse.append((a, oid))
    return state, incumbent
