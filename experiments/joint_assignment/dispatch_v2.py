"""Strict M6 dispatch variant. Rebuild vans and truck replenishments inside the paid budget."""
from collections import Counter
from itertools import combinations, permutations
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.construction import _paired_trip_end
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.release import _batches, _build, _mappings, release_states, useful
from models.routing.model_6.alns.state import Route, State, capacity_ok, route_distance
from models.routing.model_6.alns.supply import supply_seed
from models.routing.model_6.alns.warm_start import from_result
from . import phase5
from .common import EPS
from .strict_experiment import SECONDS, SEED, require


def _blocks(p, result, kind):
    """A van trip cannot depart with only part of its deliveries or unload piecemeal."""
    rank = []
    for t in result['e2_trips']:
        group = [e for e in t['events'] if e['kind']==kind]
        if group:
            ready = min(e['start'] for e in group) if kind=='d' else t['return_complete']
            ids = tuple(e['order_id'] for e in group)
            rank.append((ready, t['trip_id'], ids, p.boxes(ids)))
    return sorted(rank)


def _cuts(out, cap, total):
    # Prefer true gaps in the delivery schedule, then cuts near equal-size loads.
    units = [0]
    for *_, count in out:
        units.append(units[-1]+count)
    ranked = []
    for segments in (2,3):
        for cuts in combinations(range(1,len(out)),segments-1):
            borders = (0,*cuts,len(out))
            sizes = [units[b]-units[a] for a,b in zip(borders,borders[1:])]
            if max(sizes)>cap:
                continue
            idle = sum(out[i][0]-out[i-1][0] for i in cuts)
            imbalance = sum(abs(s*segments-total) for s in sizes)
            ranked.append((-idle,imbalance,borders))
    return [row[-1] for row in sorted(ranked)]


def replenish(p, prior, deadline):
    """Keep the paid first-stage van tours at one busy depot satellite and split its truck load.

    Only enough returned units to cover the next cumulative deficit are required.
    Release times, washing, capacities, vehicle calendars and return inventory are
    re-evaluated from scratch. A late pickup can ride a later truck.
    """
    if p.free_assignment or len(set(input_assignment(p).values()))!=1:
        return
    if not prior or p.pool_max>=prior['container_pool_size']:
        return
    out, back = _blocks(p,prior,'d'), _blocks(p,prior,'p')
    templates = sorted(prior['e2_trips'],key=lambda t:t['loading_start'])
    for borders in _cuts(out,p.pool_max,p.total):
        if perf_counter()>=deadline:
            return
        state = State()
        for t in templates:
            actions = [(e['order_id'],e['kind']) for e in t['events']]
            state.routes['e2'].append(Route('e2',t['satellite_id'],t['vehicle_id'],actions))
        loaded = returned = start = 0
        anchor = None
        for n,(a,b) in enumerate(zip(borders,borders[1:])):
            delivery = [oid for row in out[a:b] for oid in row[2]]
            loaded += p.boxes(delivery)
            last = b==len(out)
            required = p.total if last else loaded+sum(x[3] for x in out[b:borders[n+2]])-p.pool_max
            collected = []
            while returned<required and start<len(back):
                collected.extend(back[start][2])
                returned += back[start][3]
                start += 1
            actions = [(i,'d') for i in delivery]+[(i,'p') for i in collected]
            route = Route('e1',p.depot,n%p.fleet.e1_count,actions)
            if not capacity_ok(p,route):
                break
            state.routes['e1'].append(route)
            if anchor is not None:
                state.reuse.append((anchor,delivery[0]))
            if collected:
                anchor = collected[-1]
        else:
            if start==len(back):
                yield state


def paired_orders(route):
    d = [i for i,k in route.actions if k=='d']
    back = {i for i,k in route.actions if k=='p'}
    if len(route.actions)==4 and len(set(d))==2 and set(d)==back:
        return d
    return []


def tour_choices(p, route):
    """Test both delivery orders, both pickup orders and in-place wait-and-collect."""
    old = route_distance(p,route)
    for a,b in permutations(paired_orders(route),2):
        for seq in (((a,'d'),(a,'p'),(b,'d'),(b,'p')),
                    ((a,'d'),(b,'d'),(a,'p'),(b,'p')),
                    ((a,'d'),(b,'d'),(b,'p'),(a,'p'))):
            trial = Route('e2',route.base,route.vehicle,list(seq))
            gain = old-route_distance(p,trial)
            if gain>EPS and capacity_ok(p,trial):
                finish = _paired_trip_end(p,trial,p.operating_policy.cycle_start)
                if finish is not None:
                    yield -gain,finish,seq


def van_moves(p, state, deadline):
    """Batch compatible changes, then allow a failing batch to be split by the caller."""
    rows = []
    for i,route in enumerate(state.routes['e2']):
        if perf_counter()>=deadline:
            break
        candidates = sorted(tour_choices(p,route))
        if candidates:
            rows.append((candidates[0][0],i,candidates))
    return sorted(rows)


def _offer(state, rows, choice=0):
    trial = state.copy()
    for _,i,options in rows:
        trial.routes['e2'][i].actions = list(options[choice][2])
    return trial


def pair_moves(p, state, deadline):
    """Exchange whole customers between paired trips at the same satellite."""
    pairs = [(i,r,paired_orders(r)) for i,r in enumerate(state.routes['e2']) if paired_orders(r)]
    options = []
    for (i,u,(a,b)),(j,v,(c,d)) in combinations(pairs,2):
        if perf_counter()>=deadline:
            break
        if u.base!=v.base:
            continue
        old = route_distance(p,u)+route_distance(p,v)
        for x,y in (((a,c),(b,d)),((a,d),(b,c)),((b,c),(a,d)),((b,d),(a,c))):
            # Retain each trip's service pattern and vehicle. Replace both visits at once.
            replacements = []
            for r,group in ((u,x),(v,y)):
                mapping = dict(zip(paired_orders(r),group))
                candidate = Route('e2',r.base,r.vehicle,[(mapping[k],kind) for k,kind in r.actions])
                if (not capacity_ok(p,candidate) or
                        _paired_trip_end(p,candidate,p.operating_policy.cycle_start) is None):
                    break
                replacements.append(candidate)
            if len(replacements)==2:
                change = sum(route_distance(p,r) for r in replacements)-old
                if change < -EPS:
                    options.append((change,i,j,replacements))
    for _,i,j,new in sorted(options,key=lambda r:r[0]):
        if perf_counter()>=deadline:
            break
        trial = state.copy()
        trial.routes['e2'][i],trial.routes['e2'][j] = new
        yield trial


def _finalize(q, result, winner, mapping, counters, started):
    """Export cost components from a fresh independent replay, never from a surrogate."""
    info = result['info']
    info['dispatch'] = dict(counters)
    info['evaluations'] += counters['evaluated']
    info['iterations'] += counters['evaluated']
    if winner is None:
        return result
    r = dict(winner)
    r.update(info=info,assignment=mapping,solver='alns',solver_module=__name__,
             model_module='models.routing.model_6.alns')
    a = audit_solution(q,r)
    require(a['valid'] and a['periodic_replay']['valid'], a['errors'])
    r.update(feasible=True, container_pool_size=a['minimum_pool_for_schedule'],cost=a['cost'],
             cost_components=a['cost']['components'],economic_profile_hash=q.cost_profile.hash,
             total_distance=sum(a['distances'].values()),audit=a)
    info.update(status='FEASIBLE',objective=a['objective'],transport_cost=a['transport_cost'],
                runtime=perf_counter()-started, warm_start_retained=False)
    info['incumbent_history'].append(dict(seconds=info['runtime'],objective=a['objective'],
                                    pool=r['container_pool_size'],transport_cost=a['transport_cost']))
    return r


def improve(q, result, deadline, allowance, started, counts):
    """Reconstruct short tours at the selected assignment and keep only full-system gains."""
    if not result['feasible'] or perf_counter()>=deadline:
        return result
    mapping = result['assignment']
    fixed = q.assigned(mapping) if q.free_assignment else q
    best = result['info']['objective']
    counts['before'] = best
    current = from_result(fixed,result)
    current.initial_loads.clear()
    winner = None

    def time_left():
        return perf_counter()<deadline and counts['evaluated']<allowance

    def accept(candidate,kind):
        nonlocal winner,best,current
        if not time_left():
            return False
        value = evaluate(fixed,candidate)
        counts['evaluated'] += 1
        counts[kind+'_tried'] += 1
        if value and value['result']['feasible'] and value['objective']<best-EPS:
            counts[kind+'_accepted'] += 1
            best,current,winner = value['objective'],candidate,value['result']
            return True
        return False

    def revise():
        # A simultaneous change can release an entire vehicle or block a return.
        pending = [van_moves(fixed,current,deadline)]
        while pending and time_left():
            batch = pending.pop()
            if not batch or accept(_offer(current,batch),'vans'):
                continue
            if len(batch)==1:
                for j in range(1,len(batch[0][2])):
                    if not time_left() or accept(_offer(current,batch,j),'vans'):
                        break
            else:
                mid = len(batch)//2
                pending.extend((batch[mid:],batch[:mid]))

    revise()
    if time_left() and useful(fixed):
        # The free solver's warm-start branch otherwise skips release_states for this mapping.
        until = perf_counter()+.65*(deadline-perf_counter())
        waves = _batches(fixed,True)
        if waves:
            for policy in ('round','partial','each'):
                if perf_counter()>=until or not time_left():
                    break
                trial = _build(fixed,waves,4,'distance',policy,until)
                if trial:
                    accept(trial,'rebuild')
        for trial in release_states(fixed,until):
            if not time_left() or perf_counter()>=until:
                break
            accept(trial,'rebuild')
        if counts['rebuild_accepted'] and time_left():
            revise()
    if q.free_assignment and time_left() and useful(q):
        # A fast incumbent is useful for timing but can overprice a compact assignment.
        # Rebuild nearby configurations using the distance-first ordering before choosing.
        until = perf_counter()+.56*(deadline-perf_counter())
        for proposed in _mappings(q):
            if perf_counter()>=until or not time_left():
                break
            if proposed==mapping:
                continue
            other = q.assigned(proposed)
            groups = _batches(other,True)
            if not groups:
                continue
            for returns in ('round','partial'):
                if perf_counter()>=until or not time_left():
                    break
                candidate = _build(other,groups,4,'distance',returns,until)
                if candidate is not None:
                    old = fixed
                    fixed = other
                    if accept(candidate,'assignment'):
                        mapping = proposed
                    else:
                        fixed = old
        if counts['assignment_accepted'] and time_left():
            revise()
    for _ in range(3):
        if not time_left():
            break
        if not any(accept(trial,'exchange') for trial in pair_moves(fixed,current,deadline)):
            break
    counts['after'] = best
    return _finalize(q,result,winner,mapping,counts,started)


def locked_seed(q, prior, stop, allowance, counts):
    """Use the paid assignment, including when its original high-stock timetable cannot run."""
    mapping = input_assignment(q)
    require(prior['assignment']==mapping,'Changed paid assignment')
    solution = None
    cost = float('inf')
    source = None
    if prior['container_pool_size']<=q.pool_max:
        a = audit_solution(q,prior)
        require(a['valid'],a['errors'])
        solution,cost,source = prior,a['objective'],'transport'
    else:
        until = perf_counter()+.5*max(0.,stop-perf_counter())
        for state in replenish(q,prior,until):
            if counts['evaluated']>=allowance or perf_counter()>=until:
                break
            value = evaluate(q,state)
            counts['evaluated'] += 1
            counts['replenish_tried'] += 1
            if value and value['result']['feasible']:
                solution,cost,source = value['result'],value['objective'],'replenish'
                counts['replenish_accepted'] += 1
                break
    candidate,n = supply_seed(q,stop)
    if candidate:
        selected,proposal = candidate
        require(selected==mapping,'Changed paid assignment')
        if proposal['audit']['objective']<cost-EPS:
            solution,source = proposal,'supply'
    return solution,source,n


def schedule(p, policy, first=None):
    """Fixed experiment contract: one seed, one clock and one iteration allowance per policy."""
    require(policy in ('sequential','joint') and (policy=='sequential')==(first is not None),policy)
    require(p.free_assignment and p.objective_mode=='total_cost' and not p.restricted_trip_domain,'Domain')
    charge = first['wall'] if first else 0.
    prior = first['result'] if first else None
    limit = phase5.ITERATIONS-(prior['info']['iterations'] if prior else 0)
    start,cpu = perf_counter(),process_time()
    seconds = SECONDS-charge
    deadline = start+seconds
    stats = Counter()
    warm = source = None
    locked = 0
    q = p
    if prior:
        q = p.assigned(prior['assignment'])
        warm,source,locked = locked_seed(q,prior,start+.22*seconds,limit,stats)
    # Keep the regular initialization. Budget the new construction like a neighbourhood.
    reserve = min(.2*seconds,.012*q.order_count) if q.order_count>=12 else .02
    search = deadline-reserve-perf_counter()
    require(search>0 and limit>stats['evaluated'],'No ALNS time left')
    r = solve_alns(q,seed=SEED,max_time=search,max_iterations=limit-stats['evaluated'],initial_result=warm)
    if prior:
        r['assignment'] = prior['assignment']
    pre = perf_counter()
    remaining = limit-r['info']['iterations']
    r = improve(q,r,deadline-.009,remaining,start,stats)
    info = r['info']
    if 'dispatch' not in info:
        info.update(dispatch=dict(stats),iterations=info['iterations']+stats['evaluated'],
                    evaluations=info['evaluations']+stats['evaluated'])
    spent = perf_counter()-start
    used = process_time()-cpu
    info['dispatch'].update(search_seconds=search,refine_wall=perf_counter()-pre,reserved=reserve)
    require(info['iterations']<=limit and info['seed']==42 and info['objective_mode']=='total_cost',policy)
    phase5.check(q,r)
    r.pop('audit',None)
    return dict(result=r,policy=policy,wall=spent+charge,cpu=used+(first['cpu'] if first else 0.),
                first_seconds=charge,solver_seconds=search,iteration_limit=limit,
                locked_seed=source,locked_evaluations=locked)
