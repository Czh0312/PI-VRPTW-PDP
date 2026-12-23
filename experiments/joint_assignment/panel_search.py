"""Extend the development acceptance to the remaining M6 policy/size combinations.

For 7 and 20 orders, keep the V5 assignment and apply the same linked
truck repair to all three policies. Tight 50 and large fixed sites use V5.
V10 and V9 have their own ordinary and multi-box 50-order domains.
"""
from collections import Counter
from itertools import islice
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from . import acceptance_search as v5, dispatch_v2, phase5, stable_search, turnover_search
from .common import EPS
from .small import no_reissue_ledger
from .stable_seed import identity
from .strict_experiment import SEED, SECONDS, require
from .wash_schedule import retime

FREIGHT_LAYOUTS = 48
LIMIT = phase5.ITERATIONS


def freight(p):
    """Free assignment, transport only, full pool. No historic solution or paid map is read."""
    require(p.free_assignment and p.partial_collection and p.pool_max == p.total
            and p.objective_mode == 'transport', 'Transport input')
    start, cpu = perf_counter(), process_time()
    stop, limit = start + SECONDS/2-.15, LIMIT//2
    proposed, checked = phase5.supply_seed(p, stop)
    work = Counter(evaluated=checked, supply=checked)
    winner = fixed = None
    history = []

    def offer(q, r, stage):
        nonlocal winner, fixed
        price = r['audit']['objective']
        require(abs(price-r['audit']['transport_cost']) < EPS, 'Freight price')
        if not winner or price < winner['audit']['objective']-EPS:
            winner, fixed = r, q
            history.append(dict(stage=stage, objective=price, seconds=perf_counter()-start,
                                transport_cost=price, pool=r['container_pool_size']))

    if proposed:
        mapping, r = proposed
        offer(p.assigned(mapping), r, 'supply')
    seen = set()
    for _, q, state in islice(v5.candidates(p, stop), FREIGHT_LAYOUTS):
        if perf_counter() >= stop or work['evaluated'] >= limit:
            break
        work['layouts'] += 1
        if not state:
            continue
        token = tuple((r.layer, r.base, r.vehicle, tuple(r.actions))
                      for layer in state.routes.values() for r in layer)
        if token in seen:
            continue
        seen.add(token)
        trial = retime(q, state, limit, stop, work)
        if trial:
            offer(q, trial['result'], 'layout')
    require(winner is not None, 'No feasible transport seed')
    for stage, fn in (('alns', stable_search.trajectory), ('vans', stable_search.van_search)):
        trial = fn(fixed, winner, stop, work, limit-work['alns_tried'])
        if trial:
            offer(fixed, trial['result'], stage)
    elapsed = perf_counter()-start
    cut = (elapsed >= SECONDS/2-.15 or work['alns_tried'] != stable_search.ALNS_STEPS or
           work['evaluated']+work['alns_tried'] >= limit)
    info = dict(method='panel_freight', seed=SEED, free_assignment=True, partial_collection=True,
                objective_mode='transport', pool_max=p.total, proven_optimal=False, proven_infeasible=False,
                iterations=work['alns_tried'], evaluations=0, incumbent_history=history)
    r = dispatch_v2._finalize(p, dict(info=info), winner, input_assignment(fixed), work, start)
    history.pop()
    r.update(solver='panel_freight', solver_module=__name__)
    r.pop('audit')
    phase5.check(p, r)
    ledger = no_reissue_ledger(p, r)
    return dict(result=r, no_reissue=ledger, final_id=identity(r, p), cutoff=cut, search_seconds=elapsed,
                wall=perf_counter()-start, cpu=process_time()-cpu)


def schedule(p, policy, first):
    """Keep the actual prefix, including failures. Charge freight exactly once per cap."""
    require(p.partial_collection and p.free_assignment and p.objective_mode == 'total_cost'
            and (p.order_count in (7, 20) or policy == 'fixed'
                 or p.fleet.e1_volume_cap < p.total*p.fleet.container_volume-EPS), 'Panel domain')
    start, cpu = perf_counter(), process_time()
    charge = first['wall'] if first else 0.
    paid = first['result']['info'] if first else {}
    prefix = v5.schedule(p, policy, first)
    baseline = prefix['result']
    before = baseline['info']
    seed = prefix['construction']
    cutoff = (any(t['reason'] != 'complete' for t in before['dispatch']['stages']) or
              bool(seed.get('timeout') or seed.get('recovery_cutoff')))
    best = None
    price = before.get('objective', float('inf'))
    extra = Counter(plans=0, evaluated=0)
    changes, shapes = [], []
    used_i = before['iterations']+paid.get('iterations', 0)
    used_e = before['evaluations']+paid.get('evaluations', 0)

    def offer(r, stage):
        nonlocal price, best
        a = r['audit']
        if a['objective'] < price-EPS:
            price, best = a['objective'], r
            changes.append(dict(stage=stage, objective=price, seconds=perf_counter()-start+charge,
                                transport_cost=a['transport_cost'], pool=r['container_pool_size']))

    assignment = (baseline['assignment'] if baseline['feasible'] else
                  first['result']['assignment'] if first else input_assignment(p))
    q = p.assigned(assignment)
    if p.order_count <= 20:
        shapes, incomplete = turnover_search.search(q, start+SECONDS-charge-.6, extra, LIMIT-max(used_i, used_e), offer)
        cutoff |= incomplete
    elapsed = perf_counter()-start+charge
    info = dict(before, method='panel_dispatch', partial_collection=True,
                iterations=used_i+extra['plans'], evaluations=used_e,
                incumbent_history=before['incumbent_history']+changes)
    winner = best or (baseline if baseline['feasible'] else None)
    target = p if policy == 'joint' else q
    result = dispatch_v2._finalize(target, dict(baseline, info=info), winner, assignment, extra, start-charge)
    if winner:
        info['incumbent_history'].pop()
        info['warm_start_retained'] = before.get('warm_start_retained', False) and best is None
        result.pop('audit')
    result.update(solver='panel_dispatch', solver_module=__name__)
    phase5.check(target, result)
    return dict(prefix=prefix, result=result, shapes=shapes, search_seconds=elapsed, cutoff=cutoff,
                final_id=identity(result, q) if winner else None, wall=perf_counter()-start+charge,
                cpu=process_time()-cpu, first_seconds=charge)
