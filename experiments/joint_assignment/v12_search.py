"""V12. One raw instance, one policy, and one end-to-end wall/iteration budget."""
from collections import Counter
from contextlib import contextmanager, ExitStack
from itertools import islice
from time import perf_counter, process_time
from types import FunctionType

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns.construction import initial_states
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.release import release_seed
from models.routing.model_6.alns.state import route_distance
from models.routing.model_6.alns.supply import _supply_seed
from . import (cache_retained, dispatch_v2, locked_repair, panel_search, phase5, recovery_seed, repair_search,
               retained_search, return_waves, stable_freight, stable_search, stable_seed, turnover_search,
               v11_pairs, v11_proposal, v11_search as joint, van_dispatch, van_queue, van_screen, wash_schedule)
from .common import EPS
from .gap_panel import require
from .gap_search import Planner
from .strict_experiment import SECONDS, SEED

LIMIT, MARGIN = joint.LIMIT, joint.MARGIN


def freight_seed(q, deadline, stats):
    """Skip an expensive replay only when exact mileage already excludes that candidate.

    The original generator also explores split returns after decoding one-truck
    plans. Always decode those and all ties, including ties decided on pool size.
    Give this one generator a private evaluator binding, without modifying M6.
    """
    require(q.objective_mode == 'transport' and q.pool_max == q.total, 'Freight bound domain')
    incumbent = float('inf')

    def screen(fixed, state):
        nonlocal incumbent
        if len(state.routes['e1']) > 1 and incumbent < float('inf'):
            fare = sum(fixed.distance_cost[k]*sum(route_distance(fixed, r) for r in group)
                       for k, group in state.routes.items())
            if fare > incumbent+EPS:
                stats['dominated_freight'] += 1
                return None
        value = evaluate(fixed, state)
        if value and value['result']['feasible']:
            incumbent = min(incumbent, value['objective'])
        return value

    bindings = dict(_supply_seed.__globals__, evaluate=screen)
    bindings['_paired_trip_end'] = cache_retained.van_value(bindings['_paired_trip_end'], q)
    generate = FunctionType(_supply_seed.__code__, bindings, _supply_seed.__name__)
    return generate(q, deadline)


def supply(q, deadline, stats=None):
    """Run both original seed streams to exhaustion under their common deadline."""
    released, a = release_seed(q, deadline)
    if q.objective_mode == 'transport' and stats is not None:
        old, b = freight_seed(q, deadline, stats)
    else:
        old, b = _supply_seed(q, deadline)
    options = [t for t in (old, released) if t]
    best = min(options, key=lambda t: (round(t[1]['audit']['objective'], 10),
                                       t[1]['container_pool_size']), default=None)
    return best, a+b


def cached_retime(stats):
    """Memoize identical wash projections within a solve, still charging logical evaluations.

    retime rebuilds reuse links and loading floors from the route lists. Assignment,
    objective, cap, optional ceiling, route order and every action remain in the key.
    Shared decoded events are read-only, just like incumbents in the original search.
    """
    memo = {}

    def retime(q, state, limit, stop, counts, ceiling=None):
        if perf_counter() >= stop or counts['evaluated'] >= limit:
            return None
        if len(state.routes['e1']) > 10:
            # The stock projection has a 10-truck-trip domain. Long nearest-site
            # timetables can still be decoded with their explicit loading floors.
            # Never cache these by topology alone.
            counts['evaluated'] += 1
            counts['direct_decodes'] += 1
            value = evaluate(q, state)
            if value and value['result']['feasible'] and (ceiling is None or value['pool'] <= ceiling):
                return value
            return None
        routes = tuple(tuple((r.layer, r.base, r.vehicle, tuple(r.actions)) for r in state.routes[k])
                       for k in ('e1', 'e2'))
        key = (q.objective_mode, q.pool_max, ceiling, tuple(o.satellite for o in q.orders), routes)
        if key in memo and limit-counts['evaluated'] >= 2:
            value, decodes = memo[key]
            stats['hits'] += 1
            counts['evaluated'] += 1+decodes
            counts['projections'] += 1
            if decodes:
                counts['decodes'] += 1
            return dict(value, result=dict(value['result'])) if value else None
        stats['misses'] += 1
        before = counts['decodes']
        value = wash_schedule.retime(q, state, limit, stop, counts, ceiling)
        if perf_counter() < stop and counts['evaluated'] < limit:
            saved = dict(value, result=dict(value['result'])) if value else None
            memo[key] = saved, counts['decodes']-before
        return value

    return retime


@contextmanager
def local_search(p, start, stats):
    """Dedicated single-thread worker only. Restore every historical binding on exit."""
    with cache_retained.local_tables(p, start), ExitStack() as restore:
        def bind(module, name, new):
            restore.callback(setattr, module, name, getattr(module, name))
            setattr(module, name, new)

        fn = cached_retime(stats)
        for mod in (joint, v11_proposal, v11_pairs, stable_search, stable_seed, recovery_seed, return_waves,
                    stable_freight, panel_search, turnover_search, van_queue, van_screen, retained_search,
                    locked_repair, repair_search, van_dispatch):
            if getattr(mod, 'retime', None) is wash_schedule.retime:
                bind(mod, 'retime', fn)
        bind(phase5, 'supply_seed', lambda q, end: supply(q, end, stats))
        bind(dispatch_v2, 'supply_seed', supply)
        yield


def fixed_start(q, stop, work):
    """Build a nearest-site seed before local search, even for split stock releases."""
    candidate, n = supply(q, stop)
    work.update(evaluated=n, supply=n)
    best = candidate[1] if candidate else None
    if q.order_count == q.total == 20 and q.fleet.e1_count == 2:
        for state in islice(initial_states(q, stop), 12):
            if perf_counter() >= stop or work['evaluated'] >= LIMIT:
                break
            work['initial_states'] += 1
            value = joint.retime(q, state, LIMIT, stop, work)
            if value and (not best or value['objective'] < joint.price(best)-EPS):
                best = value['result']
    return joint.capture(q, best) if best else None


def finish(p, q, policy, initial, start, used, interrupted):
    """Apply the same final neighbourhood, never changing the supplied mapping."""
    stop = start+SECONDS-MARGIN
    work = Counter(evaluated=0)
    original = dict(initial, audit=audit_solution(q, initial))
    require(original['audit']['valid'], 'Invalid pre-polish schedule')
    winner, moves = v11_pairs.polish(Planner(q), q, original, stop, work, LIMIT-used)
    search = perf_counter()-start
    total = used+joint.spent(work)
    require(total <= LIMIT, 'Iteration cap')
    info = dict(method='v12_'+policy, seed=SEED, free_assignment=policy == 'joint', partial_collection=True,
                objective_mode='total_cost', pool_max=q.pool_max, proven_optimal=False, proven_infeasible=False,
                iterations=total-work['evaluated'], evaluations=0, incumbent_history=[])
    target = p if policy == 'joint' else q
    r = dispatch_v2._finalize(target, dict(info=info), winner, input_assignment(q), work, start)
    r.update(solver=info['method'], solver_module=__name__)
    r.pop('audit')
    phase5.check(target, r)
    require(r['assignment'] == initial['assignment'] and info['objective'] <= joint.price(original)+EPS,
            'Changed home or discarded incumbent')
    return dict(result=r, changes=moves, counts=dict(work), before=joint.price(original),
                final_id=stable_seed.identity(r, q), search_seconds=search, iterations=total,
                cutoff=interrupted or search >= SECONDS-MARGIN or total >= LIMIT)


def solve(p, policy):
    """No predecessor argument. Even the freight phase is recomputed for each cap."""
    require(policy in phase5.POLICIES and p.free_assignment and p.partial_collection
            and p.objective_mode == 'total_cost' and not p.restricted_trip_domain, policy)
    ordinary = p.order_count == 50 and p.fleet.e1_volume_cap >= p.total*p.fleet.container_volume-EPS
    start, cpu = perf_counter(), process_time()
    stop = start+SECONDS-MARGIN
    stats = Counter()
    first = None
    with local_search(p, start, stats):
        if policy == 'sequential':
            full = p.with_options(pool_max=p.total, objective='transport')
            first = (stable_freight.search if ordinary else panel_search.freight)(full)
            first['wall'] = perf_counter()-start
            first['cpu'] = process_time()-cpu
        if policy == 'joint' and not ordinary:
            setup = perf_counter()-start
            with ExitStack() as restore:
                restore.callback(setattr, joint, 'SECONDS', joint.SECONDS)
                joint.SECONDS = SECONDS-setup
                core = joint.schedule(p)
            rec = dict(core=core, result=core['result'], final_id=core['final_id'],
                       search_seconds=setup+core['search_seconds'], cutoff=core['cutoff'],
                       iterations=core['result']['info']['iterations'])
        else:
            initial_work = Counter()
            used = first['result']['info']['iterations'] if first else 0
            if ordinary and policy != 'fixed':
                core = locked_repair.schedule(p, first) if first else retained_search.schedule(p)
                initial = core['result']
                q = p.assigned(initial['assignment'])
                used = initial['info']['iterations']
            else:
                q = p.assigned(first['result']['assignment'] if first else input_assignment(p))
                prior = first['result'] if first else fixed_start(q, stop, initial_work)
                used += joint.spent(initial_work)
                best, _, core = joint.dispatch(q, stop, LIMIT-used, prior)
                require(best is not None, 'Missing locked timetable')
                initial = joint.capture(*best)
                core.update(initial_work=dict(initial_work), result=initial)
                used += joint.spent(Counter(core['counts']))
            if first:
                require(initial['assignment'] == first['result']['assignment'], 'Freight map changed')
            rec = finish(p, q, policy, initial, start, used, core['cutoff'])
            rec['core'] = core
    if first:
        rec['freight'] = first
        rec['cutoff'] |= first['cutoff'] or first['wall'] > stable_freight.BUDGET
    rec.update(cache=dict(stats), cpu=process_time()-cpu, wall=perf_counter()-start)
    return rec
