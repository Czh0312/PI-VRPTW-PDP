"""Apply the V5 quotas to fixed assignments, ordinary fleets and multi-box orders.

The original V5 experiment hashes its own source and only admits 50 single
boxes. Keep that implementation intact. The common timed loop below is checked
against it in the acceptance tests.
"""
from collections import Counter, defaultdict
from functools import lru_cache
from heapq import nsmallest
from itertools import islice, product
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.common.no_batch.instance import VERSION
from models.routing.model_6.alns.release import _batches, _build, _jobs, _mappings, release_states

from . import dispatch_v2 as old, phase5, recovery_seed, stable_search, wave_candidates as waves
from .common import EPS
from .return_waves import coordinate
from .stable_search import MARGIN, shortlist, trajectory, van_search
from .stable_seed import identity, screen
from .strict_experiment import SECONDS, SEED, require
from .wash_schedule import retime


def bounded_menu(p):
    """Keep V5 exact pairing up to 12 orders. Larger blocks use M6 savings pairs."""
    exact = waves.pair_menu(p)

    @lru_cache(None)
    def menu(site, ids):
        if len(ids) <= 12:
            return exact(site, ids)
        jobs = _jobs(p, site, [p.order_map[i] for i in ids])
        distance = 0.
        for job in jobs:
            a, b = (p.order_map[i].customer for i in (job[0],job[-1]))
            distance += p.distance(site,a) + p.distance(a,b) + p.distance(b,site)
        return distance, tuple(jobs)
    return menu


def compact_bands(q):
    """Combine adjacent windows if the whole load fits, always count physical boxes."""
    groups = defaultdict(list)
    for order in q.orders:
        groups[order.release_time or 0,order.delivery_window[0]].append(order)
    bands = [groups[k] for k in sorted(groups)]
    yield bands
    if q.total <= q.pool_max:
        yield [list(q.orders)]
    for k in range(1,len(bands)):
        early = [o for g in bands[:k] for o in g]
        late = [o for g in bands[k:] for o in g]
        if len(bands)>2 and max(sum(o.count for o in g) for g in (early,late)) <= q.pool_max:
            yield [early,late]


def candidates(q, stop):
    """Use the sealed V5 neighbourhood on its original fleet, including fixed runs."""
    if q.order_count == 50 and q.fleet.e1_volume_cap <= 12*q.fleet.container_volume+EPS:
        yield from waves.candidates(q,stop)
        return
    # The legacy neighbourhood only splits by time window. Add departures
    # carrying several windows when capacity permits, including on fixed maps.
    for mapping in _mappings(q):
        fixed = q.assigned(mapping) if q.free_assignment else q
        previous = None
        for by_window in (True, False):
            bands = _batches(fixed,by_window)
            if not bands or previous == bands:
                continue
            previous = bands
            for mode in ('distance','fast'):
                if perf_counter() >= stop:
                    return
                yield 'release',fixed,_build(fixed,bands,len(q.satellites),mode,'round',stop)
                if len(set(mapping.values())) > 4 and perf_counter() < stop:
                    yield 'release',fixed,_build(fixed,bands,4,mode,'round',stop)
    menu = bounded_menu(q)
    place = waves.van_planner(q,menu)

    def estimate(tours):
        cost = 0.
        for stops in tours:
            prev = q.depot
            for s,ids in stops:
                cost += q.distance_cost['e1']*(q.distance(prev,s)+q.distance(s,prev))
                cost += q.distance_cost['e2']*menu(s,ids)[0]
                prev = s
        return cost

    for bands in compact_bands(q):
        ranked = []
        for options in screen(q,bands,stop,{}):
            if perf_counter() >= stop:
                return
            ranked.append(sorted((estimate(tours),tours) for _,tours in options)[:8])
        if len(ranked) != len(bands):
            return
        for combination in nsmallest(waves.COMBINATIONS,product(*ranked),key=lambda z:sum(x[0] for x in z)):
            if perf_counter() >= stop:
                return
            plan = tuple(x[1] for x in combination)
            mapping = {q.order_map[oid].customer:s for band in plan for stops in band
                       for s,ids in stops for oid in ids}
            require(len(mapping)==q.order_count and (q.free_assignment or mapping==input_assignment(q)),
                    'Incomplete or changed locked map')
            fixed = q.assigned(mapping) if q.free_assignment else q
            for mode in ('balanced','middle','early','fast'):
                if perf_counter() >= stop:
                    return
                yield mode,fixed,waves.paired_state(fixed,plan,place,mode)


def schedule(p, policy, first):
    require(p.order_count in (7,20,50) and p.free_assignment and not p.restricted_trip_domain and
            p.objective_mode=='total_cost' and policy in phase5.POLICIES and
            (policy=='sequential') == (first is not None),'V5 acceptance')
    if policy!='fixed' and p.order_count==p.total==50 and p.fleet.e1_volume_cap<=12*p.fleet.container_volume+EPS:
        return stable_search.schedule(p,policy,first)
    start,cpu = perf_counter(),process_time()
    charge = first['wall'] if first else 0.
    prior = first['result'] if first else None
    limit = phase5.ITERATIONS - (prior['info']['iterations'] if prior else 0)
    finish = start + SECONDS - charge - MARGIN
    counts,log = Counter(),{}
    q = p.assigned(prior['assignment']) if prior else p
    if policy=='fixed':
        q = p.assigned(input_assignment(p))
    warm = source = None
    locked = 0
    if prior:
        warm,source,locked = old.locked_seed(q,prior,min(finish,start+.22*(SECONDS-charge)),limit,counts)
        counts['evaluated'] += locked
    elif policy=='fixed':
        # Use the same supply constructor as the locked branch, without access
        # to a paid transport plan. Some small inputs skip release_states.
        proposal,locked = phase5.supply_seed(q,min(finish,start+.22*SECONDS))
        counts['evaluated'] += locked
        if proposal:
            mapping,warm = proposal
            require(mapping == input_assignment(q),'Nearest sites changed')
            source = 'supply'
    seed_start = perf_counter()
    trial = recovery_seed.initial(q,warm,min(finish,seed_start+recovery_seed.SEED_TIME),counts,limit,log)
    if trial is not warm:
        warm,source = trial,'recovery' if 'recovery_attempts' in log else 'coordinated'
    seed_wall = perf_counter()-seed_start
    search_start = perf_counter()
    phases,history = [],[]
    best,fixed,cost = None,None,float('inf')
    pool = {}

    def offer(problem, r, stage):
        nonlocal best,fixed,cost
        a = r['audit']
        key = tuple(o.satellite for o in problem.orders)
        if a['valid'] and (key not in pool or a['objective'] < pool[key][1]['audit']['objective']-EPS):
            pool[key] = problem,r
        if a['valid'] and a['objective'] < cost-EPS:
            best,fixed,cost = r,problem,a['objective']
            counts[stage+'_improvements'] += 1
            history.append(dict(seconds=perf_counter()-start,stage=stage,objective=cost,
                                pool=r['container_pool_size'],transport_cost=a['transport_cost']))

    if warm:
        assigned = q.assigned(warm['assignment']) if q.free_assignment else q
        a = audit_solution(assigned,warm)
        require(a['valid'],a['errors'])
        offer(assigned,dict(warm,audit=a),'initial')
    initial_cost = cost if best else None

    def record(stage,tick,stop,tried,accepted):
        now = perf_counter()
        reason = 'iterations' if counts['evaluated']>=limit else 'deadline' if now>=stop else 'complete'
        phases.append(dict(stage=stage,seconds=now-tick,reason=reason,tried=tried,accepted=accepted,
                           objective=cost if best else None,evaluated=counts['evaluated'],
                           solution=identity(best,fixed) if best else None))

    # The ending guards are fallbacks only. Completing the quota returns immediately.
    stop = finish-1.20
    seen = set()
    for mode,problem,state in candidates(q,stop):
        if perf_counter()>=stop or counts['evaluated']>=limit:
            break
        counts['assignment_tried'] += 1
        counts[mode+'_layouts'] += 1
        if not state:
            continue
        token = tuple((r.layer,r.base,r.vehicle,tuple(r.actions)) for routes in state.routes.values() for r in routes)
        if token in seen:
            continue
        seen.add(token)
        value = retime(problem,state,limit,stop,counts)
        if value:
            counts['assignment_feasible'] += 1
            offer(problem,value['result'],'assignment')
    if not best:
        # Preserve feasibility when construction could not finish the screened layouts.
        fallback = q.assigned(input_assignment(q)) if q.free_assignment else q
        for state in islice(release_states(fallback,finish),12):
            value = retime(fallback,state,limit,finish,counts)
            counts['assignment_tried'] += 1
            if value:
                offer(fallback,value['result'],'assignment')
                break
    counts['assignment_accepted'] = counts['assignment_improvements']
    record('assignment',search_start,stop,counts['assignment_tried'],counts['assignment_accepted'])

    tick,stop = perf_counter(),finish-.78
    beam = shortlist(pool)
    counts['finalists'] = len(beam)
    for i,(problem,r) in enumerate(beam):
        if perf_counter() >= stop:
            break
        value = trajectory(problem,r,stop,counts,limit-counts['alns_tried'])
        if value and value['objective'] < r['audit']['objective']-EPS:
            beam[i] = problem,value['result']
            offer(problem,value['result'],'alns')
    record('alns',tick,stop,counts['alns_tried'],counts['alns_accepted'])
    limit_after_alns = limit-counts['alns_tried']
    before = cost if best else None

    tick,stop = perf_counter(),finish-.35
    for i,(problem,r) in enumerate(beam):
        if perf_counter() >= stop:
            break
        value = van_search(problem,r,stop,counts,limit_after_alns)
        if value:
            beam[i] = problem,value['result']
            offer(problem,value['result'],'vans')
    record('vans',tick,stop,counts['vans_tried']+counts['exchange_tried'],
           counts['vans_accepted']+counts['exchange_accepted'])
    pre_truck = cost if best else None
    truck = perf_counter()
    for problem,r in sorted(beam,key=lambda x:x[1]['audit']['objective']):
        if perf_counter() >= finish:
            break
        candidate = coordinate(problem,dict(r,info=dict(objective=r['audit']['objective'])),finish,counts,limit_after_alns,True)
        if candidate:
            offer(problem,candidate,'truck')
    record('truck',truck,finish,sum(v for k,v in counts.items() if k.endswith('_attempts')),
           sum(counts[k+'_accepted'] for k in ('merge','shift','tail','retime')))
    info = dict(method='alns',seed=SEED,free_assignment=q.free_assignment,objective_mode=q.objective_mode,
                pool_max=q.pool_max,proven_optimal=False,proven_infeasible=False,status='NO_SOLUTION_FOUND',
                warm_start_objective=initial_cost,incumbent_history=history,iterations=counts['evaluated']+
                counts['alns_tried'],evaluations=counts['evaluated'],accepted=counts['alns_accepted'])
    result = dict(info=info,feasible=False,model=6,policy_version=VERSION,schema_version=3,
                  batch_mode='no_batch',e1_trips=[],e2_trips=[])
    if best:
        result = old._finalize(q,result,best,input_assignment(fixed),Counter(),start)
        history.pop()  # _finalize appends a duplicate entry for the exported incumbent.
        info['warm_start_retained'] = len(history)==1 and warm is not None
        result['solver_module'] = __name__
    t = perf_counter()
    info['dispatch'] = dict(counts,before=before,pre_truck=pre_truck,after=info.get('objective'),
                            search_seconds=t-search_start,seed_wall=seed_wall,
                            refine_wall=t-tick,truck_wall=t-truck,stages=phases)
    require(info['iterations']<=limit,'Iteration budget exceeded')
    cpu_used = process_time()-cpu
    phase5.check(q,result)
    log.update(method='v5',seed_id=identity(warm,q),waves=counts['wave_plans'],source=source,
               initial_cost=initial_cost,final_id=identity(result,q) if best else None)
    if warm:
        fields = ('schema_version','model','policy_version','batch_mode','time_unit',
                  'e1_trips','e2_trips','container_pool_size','feasible')
        log['initial'] = {k:warm[k] for k in fields}
        log['initial']['assignment'] = warm.get('assignment',input_assignment(q))
    result.pop('audit',None)
    return dict(result=result,policy=policy,wall=t-start+charge,cpu=cpu_used+
                (first['cpu'] if first else 0.),first_seconds=charge,solver_seconds=t-search_start,
                iteration_limit=limit,locked_seed=source,locked_evaluations=locked,construction=log)
