"""Reconstruct V5's candidate pool after the timed solves. Never feeds the search."""
from collections import Counter
from itertools import islice
from math import inf

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns.release import release_states
from .acceptance_search import candidates, shortlist
from .common import EPS
from .gap_panel import require
from .stable_seed import identity
from .wash_schedule import retime


def vector(p, mapping):
    return tuple(mapping[o.customer] for o in p.orders)


def funnel(q, record, targets):
    """Rebuild the actual shortlist, checking the logged stage winner and counts.

    Compare the unrestricted search with named reference assignments *only*
    after screening. No reference affects generation, pricing or selection.
    """
    dispatch = record['result']['info']['dispatch']
    stage = dispatch['stages'][0]
    if stage['reason']!='complete':
        return {k:dict(gate='incomplete') for k in targets}
    pool, seen, proposed, built = {},set(),set(),set()
    counts = Counter()
    best,leader = inf,None

    def offer(fixed,result):
        nonlocal best,leader
        key = tuple(o.satellite for o in fixed.orders)
        proposed.add(key)
        built.add(key)
        cost = result['audit']['objective']
        if key not in pool or cost<pool[key][1]['audit']['objective']-EPS:
            pool[key] = fixed,result
        if cost<best-EPS:
            best,leader = cost,identity(result,fixed)

    start = record['construction'].get('initial')
    if start:
        fixed = q.assigned(start['assignment'])
        audit = audit_solution(fixed,start)
        require(audit['valid'],audit['errors'])
        offer(fixed,dict(start,audit=audit))
    tried = feasible = 0
    for _,fixed,state in candidates(q,inf):
        tried += 1
        key = tuple(o.satellite for o in fixed.orders)
        proposed.add(key)
        if not state:
            continue
        token = tuple((r.layer,r.base,r.vehicle,tuple(r.actions)) for v in state.routes.values() for r in v)
        if token in seen:
            continue
        seen.add(token)
        built.add(key)
        value = retime(fixed,state,record['iteration_limit'],inf,counts)
        if value:
            feasible += 1
            offer(fixed,value['result'])
    if not pool:
        fixed = q.assigned(input_assignment(q))
        for state in islice(release_states(fixed,inf),12):
            tried += 1
            value = retime(fixed,state,record['iteration_limit'],inf,counts)
            if value:
                offer(fixed,value['result'])
                break
    beam = {tuple(o.satellite for o in fixed.orders) for fixed,_ in shortlist(pool)}
    require(leader==stage['solution'] and tried==stage['tried']
            and feasible==dispatch.get('assignment_feasible',0) and len(beam)==dispatch['finalists'],
            (record['job']['key'],'V5 assignment stage differs',tried,feasible,leader))
    final = vector(q,record['result']['assignment'])
    result = {}
    for name,target in targets.items():
        key = vector(q,target)
        if key==final:
            gate = 'same_map'
        elif key in beam:
            gate = 'finalist'
        elif key in pool:
            gate = 'screened_out'
        elif key in built:
            gate = 'no_feasible_timetable'
        elif key in proposed:
            gate = 'no_topology'
        else:
            gate = 'absent'
        best_on_map = pool[key][1]['audit']['objective'] if key in pool else None
        result[name] = dict(gate=gate,trial_maps=len(proposed),feasible_maps=len(pool),
                            beam_maps=len(beam),best_on_map=best_on_map,
                            min_changed_orders=min(sum(a!=b for a,b in zip(key,obs)) for obs in proposed),
                            same_sites=int(any(set(key)==set(obs) for obs in proposed)))
    return result


def physical(p, result):
    """Decompose actual distance relative to direct van service, one visit per customer."""
    assignment = result['assignment']
    radial = sum(p.distance(s,c)+p.distance(c,s) for c,s in assignment.items())
    trucks,vans = result['e1_trips'],result['e2_trips']
    drop = [e for t in trucks for e in t['events'] if e['kind']=='d']
    back = [e for t in trucks for e in t['events'] if e['kind']=='p']
    return dict(d_stops=len(drop),p_stops=len(back),trucks=len(trucks),vans=len(vans),
                used_sites=len(set(assignment.values())),radial=radial,
                paired=sum(len({e['order_id'] for e in t['events'] if e['kind']=='d'})==2 for t in vans),
                single_vans=sum(len({e['order_id'] for e in t['events'] if e['kind']=='d'})==1 for t in vans))


def excess(j, control, candidate):
    """Positive values are extra joint cost in CNY. Keep signed offsets."""
    out = {}
    for field in ('objective','e1_km','e2_km','pool','packaging','transport','radial','d_stops',
                  'p_stops','trucks','vans','used_sites','paired','single_vans'):
        out[field+'_delta'] = candidate[field]-control[field]
    out['e1'] = j['e1_rate']*out['e1_km_delta']
    out['e2'] = j['e2_rate']*out['e2_km_delta']
    out['pool_cost'] = .28*out['pool_delta']
    out['radial_cost'] = j['e2_rate']*out['radial_delta']
    out['van_route_cost'] = out['e2']-out['radial_cost']
    gap = out['objective_delta']
    require(abs(out['pool_cost']-out['packaging_delta'])<EPS and
            abs(out['e1']+out['e2']-out['transport_delta'])<EPS and
            abs(out['e1']+out['e2']+out['pool_cost']-gap)<EPS,j['key'])
    old,new = control['assignment'].split('|'),candidate['assignment'].split('|')
    require(len(old)==len(new)==j['orders'],j['key'])
    out['changed_orders'] = sum(a!=b for a,b in zip(old,new))
    out['largest_extra'] = max(('e1','e2','pool_cost'),key=out.get) if gap>EPS else ''
    return out
