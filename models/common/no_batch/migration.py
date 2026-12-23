"""Read-only migration of independently valid fixed-assignment cycle results."""
from copy import deepcopy
from dataclasses import fields

from models.common.cycle.assignment import input_assignment
from models.common.cycle.audit import audit_solution as audit_cycle
from .instance import NoBatchInstance, NoBatchPolicy, VERSION
from .audit import audit_solution


def _pickup_orders(problem, available, quantity):
    """Match a quantity-only legacy pickup to whole, already unloaded orders."""
    if problem.boxes(available) == quantity:
        return available
    if problem.partial_collection:
        # One predecessor per reachable quantity. Prefer earlier returns.
        previous = {0: None}
        for oid in available:
            units = problem.order_map[oid].count
            for n in tuple(previous):
                if n+units <= quantity:
                    previous.setdefault(n+units, (n, oid))
            if quantity in previous:
                result = []
                while quantity:
                    quantity, selected = previous[quantity]
                    result.append(selected)
                return result[::-1]
    raise ValueError('M6 migration cannot match the pickup quantity to available whole orders')


def migrate_cycle_result(source, result, *, options=None):
    if source.model_number not in (3, 5) or source.free_assignment:
        raise ValueError('M6 conversion requires a fixed-assignment reusable cycle model')
    original_audit=audit_cycle(source,result)
    if not original_audit['valid']:
        raise ValueError(f'Source cycle failed audit: {original_audit["errors"][:3]}')
    fixed=source
    if getattr(source,'calendar_cycle',False):
        fixed=source.selected_problem(result)
    if getattr(fixed,'joint_batch',False):
        fixed=fixed.project(result['order_batch_assignment'],result['container_pool_size'],
                            result.get('batch_cutoffs'),result.get('batch_loading_starts'))
    p=fixed.operating_policy
    if p.time_tick_subdivision!=1:
        raise ValueError('Source uses subsecond ticks; explicit clock conversion is required')
    names={x.name for x in fields(NoBatchPolicy)}-{'repeat_interval','policy_version','terminal_policy','vehicle_end'}
    policy=NoBatchPolicy(**{name:getattr(p,name) for name in names},
                         repeat_interval=p.repeat_interval or 1440*60//p.time_tick_seconds)
    profile = getattr(source, 'cost_profile', None)
    problem=NoBatchInstance(fixed.network,fixed.orders,policy,options,
                            no_work_window=p.consolidated_handoff or p.repeat_interval is not None,
                            economic_config=profile.config if profile is not None else None)
    new=dict(schema_version=3,model=6,policy_version=VERSION,batch_mode='no_batch',time_unit='ticks',
             e1_trips=[],e2_trips=[],source_model=source.model_number,
             source_container_pool=p.container_pool_size)
    if problem.free_assignment:
        new['assignment'] = input_assignment(problem)
    empty=[]
    for trip in result['e2_trips']:
        t=deepcopy(trip);t.pop('trip_index',None)
        delivery=any(e['kind']=='d' for e in t['events'])
        t['loading_start']=t['departure']-(p.e2_dispatch_prep_time if delivery else 0)
        new['e2_trips'].append(t)
        for event in t['events']:
            if event['kind']=='p':empty.append((t['return_complete'],event['order_id'],t['satellite_id']))
    collected=set()
    for trip in sorted(result['e1_trips'],key=lambda r:r['departure']):
        t=deepcopy(trip);bid=t.pop('batch_id')
        delivery=any(e['kind']=='d' for e in t['events'])
        t['loading_start']=t['departure']-(p.e1_load_time if delivery else 0)
        new['e1_trips'].append(t)
        for event in t['events']:
            if event['kind']=='d':
                event['order_ids']=[o.id for o in fixed.orders if o.satellite==event['site_id'] and o.batch==bid]
            else:
                event['order_ids']=[]
    # Allocate returned orders in collection-event order.
    pickups=sorted((e['start'],t['trip_id'],j,e) for t in new['e1_trips'] for j,e in enumerate(t['events']) if e['kind']=='p')
    for start,_,_,event in pickups:
        available=[oid for when,oid,s in sorted(empty) if when<=start and s==event['site_id'] and oid not in collected]
        event['order_ids'] = _pickup_orders(problem, available, event['quantity'])
        collected.update(event['order_ids'])
    checked=audit_solution(problem,new)
    if not checked['valid']:
        raise ValueError(f'M6 migrated solution failed audit: {checked["errors"][:3]}')
    if checked['minimum_pool_for_schedule']>p.container_pool_size:
        raise ValueError('Migration unexpectedly increased the initial pool')
    new.update(container_pool_size=checked['minimum_pool_for_schedule'],audit=checked,feasible=True)
    return problem,new
