"""M6 controlled experiments for two tight trucks. All work uses one policy clock."""
from collections import Counter
from time import perf_counter, process_time

from models.routing.model_6.alns import solve_alns
from . import dispatch_v2 as old, phase5
from .return_waves import construct, coordinate
from .strict_experiment import SECONDS, SEED, require

ARMS = ('v2', 'clock', 'wait', 'sweep', 'v3')
RESERVE = .90
END_MARGIN = .030
TRUCK_TIME = .30
SEED_TIME = .64


def schedule(p, policy, first, arm):
    require(arm in ARMS and p.free_assignment and not p.restricted_trip_domain and
            p.objective_mode=='total_cost' and policy in ('sequential','joint') and
            (policy=='sequential') == (first is not None), 'Policy contract')
    if arm=='v2' or p.order_count<32:
        return old.schedule(p,policy,first)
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
    if arm=='v3':
        trial = construct(q,warm,min(deadline-RESERVE-.2,seed_start+SEED_TIME),stats,limit)
        if trial is not warm:
            warm,source = trial,'coordinated'
    seed_wall = perf_counter()-seed_start
    search = deadline-RESERVE-perf_counter()
    require(search>0 and limit>stats['evaluated'],'No ALNS time')
    result = solve_alns(q,seed=SEED,max_time=search,max_iterations=limit-stats['evaluated'],
                        initial_result=warm)
    if prior:
        result['assignment'] = prior['assignment']
    refine = perf_counter()
    remaining = limit-result['info']['iterations']
    cutoff = deadline-END_MARGIN-(TRUCK_TIME if arm!='clock' else 0.)
    result = old.improve(q,result,cutoff,remaining,start,stats)
    info = result['info']
    if 'dispatch' not in info:
        info['iterations'] += stats['evaluated']
        info['evaluations'] += stats['evaluated']
    prior_count = stats['evaluated']
    before = info.get('objective')
    tick = perf_counter()
    if arm!='clock' and result['feasible'] and tick < deadline-END_MARGIN:
        mapping = result['assignment']
        fixed = q.assigned(mapping) if q.free_assignment else q
        winner = coordinate(fixed,result,deadline-END_MARGIN,stats,remaining,arm in ('sweep','v3'))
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
    result.pop('audit',None)
    return dict(result=result, policy=policy, wall=t-start+charge, cpu=cpu_used+
                (first['cpu'] if first else 0.), first_seconds=charge, solver_seconds=search,
                iteration_limit=limit, locked_seed=source, locked_evaluations=locked)
