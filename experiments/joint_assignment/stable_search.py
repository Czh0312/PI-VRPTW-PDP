"""V5. Count-based M6 search after the V4b warm start, with real wall limits."""
from collections import Counter
from itertools import islice
from random import Random
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.common.no_batch.instance import VERSION
from models.routing.alns.engine import Evaluation, OperatorWeights, Proposal, run_search
from models.routing.alns.search_control import ALNSParameters, SearchControl
from models.routing.model_6.alns.neighborhoods import DESTROY, REPAIR, FOCUSED, destroy, repair
from models.routing.model_6.alns.release import release_states
from models.routing.model_6.alns.warm_start import from_result

from . import dispatch_v2 as old, phase5, recovery_seed
from .common import EPS
from .return_waves import coordinate
from .stable_seed import identity
from .strict_experiment import SECONDS, SEED, require
from .wash_schedule import retime
from .wave_candidates import candidates

ALNS_STEPS = 48
EXCHANGES = 16
MARGIN = .12
FINALISTS = 4


def shortlist(pool):
    """Preserve cheap raw layouts and layouts with scope to shorten paired trips."""
    def potential(pair):
        problem, result = pair
        km = 0.
        for t in result['e2_trips']:
            path = [problem.order_map[e['order_id']].customer for e in t['events']]
            unique = list(dict.fromkeys(path))
            if len(unique)==2 and len(path)==4:
                s = t['satellite_id']
                def length(nodes):
                    return sum(problem.distance(a,b) for a,b in zip([s]+nodes,nodes+[s]))
                km += length(path)-min(length(unique),length(unique[::-1]))
        return result['audit']['objective'] - km*problem.distance_cost['e2']

    by_cost = sorted(pool,key=lambda k:pool[k][1]['audit']['objective'])
    by_proxy = sorted(pool,key=lambda k:potential(pool[k]))
    keys = dict.fromkeys(k for pair in zip(by_cost,by_proxy) for k in pair)
    return [pool[k] for k in list(keys)[:FINALISTS]]



def trajectory(fixed, result, stop, counts, limit):
    """Restart from the incumbent and cool by step number, never by elapsed fraction."""
    rng = Random(SEED)
    start = perf_counter()
    n = min(ALNS_STEPS, max(0,(limit-counts['evaluated'])//3))
    control = SearchControl(ALNSParameters(max(stop-start,1e-9),n,SEED,segment_period=12),start,perf_counter)
    weights = OperatorWeights(control,DESTROY+REPAIR+tuple(FOCUSED),segmented=True,keep_unused=True)
    state = from_result(fixed,result)
    first = retime(fixed,state,limit,stop,counts)
    if not first:
        return None
    best = first
    current = Evaluation(first['objective'],state,first)

    def propose(cur,i):
        counts['alns_tried'] += 1
        if rng.random() < .20:
            a,b = weights.choose(rng,DESTROY),weights.choose(rng,REPAIR)
            draft, removed = destroy(fixed,cur.state,cur.result,a,rng)
            trial = repair(fixed,draft,removed,b,rng,stop)
            ops = a,b
        else:
            op = weights.choose(rng,tuple(FOCUSED))
            trial = FOCUSED[op](fixed,cur.state,cur.result,rng)
            ops = (op,)
        value = retime(fixed,trial,limit,stop,counts) if trial is not None else None
        tested = Evaluation(value['objective'],trial,value) if value else None
        return Proposal(cur,tested,ops)

    def remember(proposal,_):
        nonlocal best
        if proposal.candidate.score < best['objective']-EPS:
            best = proposal.candidate.result
            counts['alns_improved'] += 1
            return True
        return False

    def accept(proposal,i,_):
        cost = proposal.current.score
        temperature = max(.001, cost*.03*(.01**(i/max(1,n))))
        return control.accept(rng,cost,proposal.candidate.score,temperature,joint=True)

    _,_,accepted = run_search(current,control,weights,propose,remember,accept,deadline=stop)
    counts['alns_accepted'] += accepted
    return best


def van_search(fixed, result, stop, counts, limit):
    """Re-time the entire system after route and pair moves, including all washes."""
    state = from_result(fixed,result)
    winner, best = None,result['audit']['objective']

    def available():
        return perf_counter() < stop and counts['evaluated'] < limit

    def accept(trial,name):
        nonlocal state,best,winner
        if not available():
            return False
        counts[name+'_tried'] += 1
        value = retime(fixed,trial,limit,stop,counts)
        if value and value['objective'] < best-EPS:
            state,best,winner = trial,value['objective'],value
            counts[name+'_accepted'] += 1
            return True
        return False

    for _ in range(3):
        if not available():
            break
        pending = [old.van_moves(fixed,state,stop)]
        while pending and available():
            batch = pending.pop()
            if not batch or accept(old._offer(state,batch),'vans'):
                continue
            mid = len(batch)//2
            if mid:
                pending.extend((batch[mid:],batch[:mid]))
            else:
                for i in range(1,len(batch[0][2])):
                    if accept(old._offer(state,batch,i),'vans'):
                        break
        if not available() or not any(accept(t,'exchange') for t in
                                      islice(old.pair_moves(fixed,state,stop),EXCHANGES)):
            break
    return winner


def schedule(p, policy, first):
    require(p.order_count==p.total==50 and p.free_assignment and not p.restricted_trip_domain and
            p.objective_mode=='total_cost' and policy in ('joint','sequential') and
            (policy=='sequential') == (first is not None),'V5 panel')
    start,cpu = perf_counter(),process_time()
    charge = first['wall'] if first else 0.
    prior = first['result'] if first else None
    limit = phase5.ITERATIONS - (prior['info']['iterations'] if prior else 0)
    finish = start + SECONDS - charge - MARGIN
    counts,log = Counter(),{}
    q = p.assigned(prior['assignment']) if prior else p
    warm = source = None
    locked = 0
    if prior:
        warm,source,locked = old.locked_seed(q,prior,min(finish,start+.22*(SECONDS-charge)),limit,counts)
        counts['evaluated'] += locked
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
