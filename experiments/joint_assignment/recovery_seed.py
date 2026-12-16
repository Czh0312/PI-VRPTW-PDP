"""V4b. Stagger empty returns only if the fixed layout quota supplied no warm start."""
from collections import Counter
from itertools import islice
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.release import _mappings, release_states
from . import dispatch_v2 as old, phase5
from .common import EPS
from .dispatch_v3 import RESERVE, END_MARGIN, TRUCK_TIME, SEED_TIME
from .return_waves import coordinate
from .stable_seed import construct, identity
from .strict_experiment import SECONDS, SEED, require
from .wash_schedule import retime

MAX_MAPS = 3
PER_MAP = 12


def recover(q, stop, counts, limit, log):
    """Use the first feasible calendar per mapping, then compare actual total costs."""
    best,cost = None,float('inf')
    log.update(recovery_attempts=[],recovery_ok=0,recovery_cutoff=False)
    for mapping in islice(_mappings(q),MAX_MAPS):
        if perf_counter()>=stop or counts['evaluated']>=limit:
            log['recovery_cutoff'] = True
            break
        require(q.free_assignment or mapping==input_assignment(q),'Paid assignment changed')
        fixed = q.assigned(mapping)
        log['recovery_attempts'].append(0)
        for state in islice(release_states(fixed,stop),PER_MAP):
            if perf_counter()>=stop or counts['evaluated']>=limit:
                break
            log['recovery_attempts'][-1] += 1
            val = retime(fixed,state,limit,stop,counts)
            if val:
                log['recovery_ok'] += 1
                if val['objective'] < cost-EPS:
                    cost = val['objective']
                    best = dict(val['result'],assignment=mapping)
                break
        if perf_counter()>=stop or counts['evaluated']>=limit:
            log['recovery_cutoff'] = True
            break
    return best


def initial(q, warm, stop, stats, limit, evidence):
    trial = construct(q,warm,stop,stats,limit,evidence)
    if trial is None and perf_counter()<stop and stats['evaluated']<limit:
        trial = recover(q,stop,stats,limit,evidence)
    return trial


# Keep the original clock, iteration accounting and search logic frozen.
# Regression tests compare this timed block to the previously sealed V4 code.
def schedule(p, policy, first):
    evidence = {}
    require(p.order_count==50 and p.free_assignment and not p.restricted_trip_domain and
            p.objective_mode=='total_cost' and policy in ('sequential','joint') and
            (policy=='sequential') == (first is not None), 'Policy contract')
    start,cpu = perf_counter(), process_time()
    charge = first['wall'] if first else 0.
    prior = first['result'] if first else None
    limit = phase5.ITERATIONS-(prior['info']['iterations'] if prior else 0)
    deadline = start+SECONDS-charge
    stats = Counter()
    warm = source = None
    locked = 0
    q = p
    if prior:
        q = p.assigned(prior['assignment'])
        warm,source,locked = old.locked_seed(q,prior,start+.22*(SECONDS-charge),limit,stats)
    seed_start = perf_counter()
    trial = initial(q,warm,min(deadline-RESERVE-.2,seed_start+SEED_TIME),stats,limit,evidence)
    if trial is not warm:
        warm,source = trial,'recovery' if 'recovery_attempts' in evidence else 'coordinated'
    seed_wall = perf_counter()-seed_start
    search = deadline-RESERVE-perf_counter()
    require(search>0 and limit>stats['evaluated'],'No ALNS time')
    result = solve_alns(q,seed=SEED,max_time=search,max_iterations=limit-stats['evaluated'],
                        initial_result=warm)
    if prior:
        result['assignment'] = prior['assignment']
    refine = perf_counter()
    remaining = limit-result['info']['iterations']
    cutoff = deadline-END_MARGIN-TRUCK_TIME
    result = old.improve(q,result,cutoff,remaining,start,stats)
    info = result['info']
    if 'dispatch' not in info:
        info['iterations'] += stats['evaluated']
        info['evaluations'] += stats['evaluated']
    prior_count = stats['evaluated']
    before = info.get('objective')
    tick = perf_counter()
    if result['feasible'] and tick < deadline-END_MARGIN:
        mapping = result['assignment']
        fixed = q.assigned(mapping) if q.free_assignment else q
        winner = coordinate(fixed,result,deadline-END_MARGIN,stats,remaining,True)
        if winner is not None:
            result = old._finalize(q,result,winner,mapping,Counter(),start)
    additional = stats['evaluated']-prior_count
    info.update(dispatch=dict(stats), iterations=info['iterations']+additional,
                evaluations=info['evaluations']+additional)
    t = perf_counter()
    info['dispatch'].update(search_seconds=search,reserved=RESERVE,refine_wall=t-refine,
                            seed_wall=seed_wall,truck_wall=t-tick,pre_truck=before,
                            after=info.get('objective'))
    require(info['iterations']<=limit and info['seed']==SEED and info['objective_mode']=='total_cost',
            'Seed, objective or iterations changed')
    cpu_used = process_time()-cpu
    phase5.check(q,result)
    evidence.update(method='v4b', seed_id=identity(warm,q), waves=stats['wave_plans'],
                    source=source, initial_cost=info.get('warm_start_objective'),
                    final_id=identity(result,q) if result['feasible'] else None)
    if warm is not None:
        # Preserve the actual start independently of the timed final solution.
        fields = ('schema_version','model','policy_version','batch_mode','time_unit',
                  'e1_trips','e2_trips','container_pool_size','feasible')
        evidence['initial'] = {k:warm[k] for k in fields}
        evidence['initial']['assignment'] = warm.get('assignment',input_assignment(q))
    result.pop('audit',None)
    return dict(result=result, policy=policy, wall=t-start+charge, cpu=cpu_used+
                (first['cpu'] if first else 0.), first_seconds=charge, solver_seconds=search,
                iteration_limit=limit, locked_seed=source, locked_evaluations=locked, construction=evidence)
