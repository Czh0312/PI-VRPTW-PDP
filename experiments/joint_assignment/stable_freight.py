"""Bounded freight-only search for the ordinary 50-order development panel.

Each call starts from its own full-pool problem. The wall clock can veto
unfinished work but never decides which prefix to accept as a complete run.
"""
from collections import Counter
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.state import route_distance
from . import acceptance_search, dispatch_v2, phase5, route_search, stable_search
from .common import EPS
from .gap_search import Planner
from .small import no_reissue_ledger
from .stable_seed import identity
from .strict_experiment import SECONDS, SEED, require
from .van_dispatch import pairing_menu
from .van_queue import repack
from .van_screen import screened
from .wash_schedule import retime

LIMIT = phase5.ITERATIONS // 2
BUDGET = SECONDS / 2
RESERVE = .15
MODES = ('within', 'daily', 'early', 'late')
# Full pool, three delivery windows. At most three truck partitions,
# with four choices of trip boundaries on each of up to two branches.
PATTERNS = 3 * 4**2
ROUNDS = 12


def maps(planner, stop):
    seen = set()
    for name, stream in (('distance', route_search.alternatives(planner, stop)),
                         ('daily', planner.day_maps(stop))):
        for q in stream:
            key = tuple(o.satellite for o in q.orders)
            if key not in seen:
                seen.add(key)
                yield name, q


def template(planner, q, menu, stop, counts):
    """Compare actual truck and van freight. Ignore stock-based ranking bounds."""
    best, seen, cache = None, set(), {}
    for mode in MODES:
        pick = pairing_menu(q, menu, mode)
        for fast, order in ((False, 0), (True, -1), (True, 0)):
            if perf_counter() >= stop or counts['evaluated'] >= LIMIT:
                return best
            vans = route_search.make_vans(planner, q, pick, False, fast, stop, order)
            if not vans:
                continue
            token = tuple((v.base, v.vehicle, tuple(v.actions)) for v in vans)
            if token in seen:
                continue
            seen.add(token)
            counts['templates'] += 1
            charge = q.distance_cost['e2'] * sum(route_distance(q, v) for v in vans)
            feasible = []
            for _, state in screened(planner, q, vans, cache, stop, PATTERNS, counts, LIMIT):
                freight = charge + q.distance_cost['e1'] * sum(route_distance(q, v) for v in state.routes['e1'])
                feasible.append((freight, state))
            for fare, state in sorted(feasible, key=lambda row: row[0]):
                if best and fare >= best['objective'] - EPS:
                    break
                trial = retime(q, state, LIMIT, stop, counts)
                if trial:
                    require(abs(trial['objective']-fare) < EPS, 'Freight projection')
                    best = trial
                    break
    return best


def search(p):
    require(p.objective_mode == 'transport' and p.free_assignment and p.partial_collection
            and p.pool_max == p.total and p.order_count == 50 and p.fleet.e1_count == 2
            and p.fleet.e2_per_sat_count == 4 and not p.restricted_trip_domain
            and p.fleet.e1_volume_cap >= p.total*p.fleet.container_volume-EPS, 'Expected full-pool M6 freight')
    start, cpu = perf_counter(), process_time()
    stop = start + BUDGET - RESERVE
    counts = Counter(evaluated=0)
    planner, menu = Planner(p), acceptance_search.bounded_menu(p)
    history, candidates, pool = [], [], {}
    winner = fixed = None

    def active():
        return perf_counter() < stop and counts['evaluated'] + counts['alns_tried'] < LIMIT

    def offer(q, r, stage):
        nonlocal winner, fixed
        price = r['audit']['objective']
        require(abs(price-r['audit']['transport_cost']) < EPS, 'Expected transportation objective')
        if not winner or price < winner['audit']['objective'] - EPS:
            winner, fixed = r, q
            history.append(dict(stage=stage, objective=price, seconds=perf_counter()-start,
                                pool=r['container_pool_size'], transport_cost=r['audit']['transport_cost']))

    for name, q in maps(planner, stop):
        if not active():
            break
        value = template(planner, q, menu, stop, counts)
        counts['maps'] += 1
        candidates.append(dict(source=name, assignment=input_assignment(q),
                               initial=value['objective'] if value else None))
        if value:
            pool[len(candidates)-1] = q, value['result']
            offer(q, value['result'], 'construct')
    require(winner is not None, 'No feasible freight seed')
    beam = stable_search.shortlist(pool)
    index = {q: i for i, (q, r) in pool.items()}
    ranks = []
    for q, r in beam:
        if not active():
            break
        i = index[q]
        ranks.append(i)
        row = candidates[i]
        for relax in (True, False):
            trial = repack(planner, q, r, stop, counts, LIMIT, rounds=ROUNDS, relax=relax)
            if trial and trial['objective'] < r['audit']['objective'] - EPS:
                r = trial['result']
                offer(q, r, 'queue')
                break
        row['queue'] = r['audit']['objective']
        for name, fn in (('alns', stable_search.trajectory), ('vans', stable_search.van_search)):
            if not active():
                break
            trial = fn(q, r, stop, counts, LIMIT-counts['alns_tried'])
            if trial and trial['objective'] < r['audit']['objective'] - EPS:
                r = trial['result']
                offer(q, r, name)
            row[name] = r['audit']['objective']
        row['final_id'] = identity(r, q)
    elapsed = perf_counter()-start
    cutoff = not active() or len(ranks) != len(beam) or counts['alns_tried'] != len(beam)*stable_search.ALNS_STEPS
    info = dict(method='stable_freight', seed=SEED, free_assignment=True, partial_collection=True,
                objective_mode=p.objective_mode, pool_max=p.total, proven_optimal=False,
                proven_infeasible=False, iterations=counts['alns_tried'], evaluations=0,
                incumbent_history=history)
    result = dispatch_v2._finalize(p, dict(info=info), winner, input_assignment(fixed), counts, start)
    history.pop()
    result['solver'], result['solver_module'] = info['method'], __name__
    result.pop('audit')
    phase5.check(p, result)
    ledger = no_reissue_ledger(p, result)
    return dict(result=result, no_reissue=ledger, candidates=candidates, ranks=ranks,
                work=dict(counts), final_id=identity(result, p), selected=index[fixed],
                search_seconds=elapsed, cutoff=cutoff, wall=perf_counter()-start, cpu=process_time()-cpu)
