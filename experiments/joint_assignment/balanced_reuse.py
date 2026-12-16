"""V3b sensitivity. Keep V3 frozen and split its layout clock between unprocessed waves."""
from collections import Counter, defaultdict
from itertools import product
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns import solve_alns
from . import dispatch_v2 as old, phase5
from .common import EPS
from .dispatch_v3 import RESERVE, END_MARGIN, TRUCK_TIME, SEED_TIME
from .return_waves import layouts, build, coordinate
from .wash_schedule import retime
from .strict_experiment import SECONDS, SEED, require


def band_deadline(now, end, pending):
    """Equal shares for the remaining bands, with unused time left for later ones."""
    if pending < 1:
        raise ValueError('Expected a pending wave')
    return min(end,now+max(0.,end-now)/pending)


def construct(q, prior, stop, counts, limit):
    """Choose a capacitated mapping per band only when assignment is permitted."""
    best, cost = prior, float('inf')
    if prior is not None:
        from models.common.no_batch.audit import audit_solution
        cost = audit_solution(q,prior)['objective']
    ledger = defaultdict(list)
    for o in q.orders:
        ledger[o.release_time or 0,o.delivery_window[0]].append(o)
    if not 2 <= len(ledger) <= 4 or len(q.satellites)>10:
        return best
    orderings = []
    cutoff = perf_counter()+.46*(stop-perf_counter())
    for k in sorted(ledger):
        until = band_deadline(perf_counter(),cutoff,len(ledger)-len(orderings))
        options = layouts(q, ledger[k], until)
        if not options:
            return best
        orderings.append(options)
    plans = sorted(product(*orderings),key=lambda plan:sum(row[0] for row in plan))
    for mode,flip in [('distance',False),('distance',True),('fast',False)]:
        for plan in plans[:32]:
            if perf_counter() >= stop or counts['evaluated'] >= limit:
                return best
            bands = [routes for _,routes in plan]
            mapping = {}
            for band in bands:
                for route in band:
                    for site,ids in route:
                        for oid in ids:
                            customer = q.order_map[oid].customer
                            if mapping.setdefault(customer,site) != site:
                                mapping[customer] = None
            if None in mapping.values():
                continue
            if not q.free_assignment and mapping != input_assignment(q):
                raise ValueError('Cannot reassign a paid satellite')
            fixed = q.assigned(mapping) if q.free_assignment else q
            st = build(fixed,bands,mode,flip)
            counts['wave_plans'] += 1
            if not st:
                continue
            value = retime(fixed,st,limit,stop,counts)
            if value and value['objective'] < cost-EPS:
                cost = value['objective']
                best = dict(value['result'],assignment=mapping)
                counts['seed_accepted'] += 1
    return best


# Preserve the exact V3 order of operations and time/iteration accounting. Source
# equality with the original schedule's full arm is checked in the regression tests.
def schedule(p, policy, first):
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
    result.pop('audit',None)
    return dict(result=result, policy=policy, wall=t-start+charge, cpu=cpu_used+
                (first['cpu'] if first else 0.), first_seconds=charge, solver_seconds=search,
                iteration_limit=limit, locked_seed=source, locked_evaluations=locked)
