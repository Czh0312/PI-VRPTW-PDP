"""Joint V11 for the 7/20-order and tight 50-order development domains.

One clock covers both map generators, all locked repairs and van queues.
The ordinary and mixed 50-order V10 implementation remains sealed.
"""
from collections import Counter, defaultdict
from heapq import nsmallest
from itertools import islice, product
from time import perf_counter, process_time

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns.release import release_states
from . import (acceptance_search, dispatch_v2, phase5, recovery_seed, retained_search, stable_search, stable_seed,
               turnover_search, v11_pairs, v11_proposal)
from .common import EPS
from .gap_search import Planner
from .return_waves import coordinate
from .stable_seed import identity
from .strict_experiment import SECONDS, SEED, require
from .wash_schedule import retime

MARGIN = retained_search.MARGIN
LIMIT = phase5.ITERATIONS


def spent(counts):
    return counts['evaluated']+counts['alns_tried']+counts['plans']


def price(r):
    return r['audit']['objective']


def capture(q, r):
    return dict(assignment=input_assignment(q), **{k: r[k] for k in (
        'schema_version', 'model', 'policy_version', 'batch_mode', 'time_unit',
        'e1_trips', 'e2_trips', 'container_pool_size', 'feasible')})


def joint_seed(p, stop, work, limit, log):
    """Keep the first feasible departure as well as the cheapest completed start.

    A low-stock start can displace an early dispatch with better pairing
    potential. Do not reproduce the old behaviour by stopping a trial list early.
    """
    by_time = defaultdict(list)
    for o in p.orders:
        by_time[o.release_time or 0, o.delivery_window[0]].append(o)
    windows = [by_time[k] for k in sorted(by_time)]
    log.update(attempts=[0, 0, 0], planned=[0, 0, 0], timeout='')
    menus = stable_seed.screen(p, windows, stop, log)
    log['layout_id'] = stable_seed.signature(menus)
    best = early = None
    if menus and all(menus):
        quota = stable_seed.TRIALS
        plans = nsmallest(max(quota), product(*menus), key=lambda rows: sum(v for v, _ in rows))
        log['planned'] = [min(n, len(plans)) for n in quota]
        for index, plan in enumerate(plans):
            bands = [tours for _, tours in plan]
            home = {p.order_map[i].customer: s for tours in bands for stops in tours for s, ids in stops for i in ids}
            require(len(home) == p.order_count, 'Incomplete M6 placement')
            q = p.assigned(home)
            for k, (mode, flip) in enumerate(stable_seed.MODES):
                if index >= quota[k]:
                    continue
                if perf_counter() >= stop or work['evaluated'] >= limit:
                    log['timeout'] = 'trials'
                    return best, early
                state = stable_seed.build(q, bands, mode, flip)
                work['wave_plans'] += 1
                log['attempts'][k] += 1
                val = retime(q, state, limit, stop, work) if state else None
                if val and (not best or val['objective'] < price(best)-EPS):
                    best = dict(val['result'], assignment=home)
                    work['seed_accepted'] += 1
                    if early is None:
                        early = q, best
    if not best and perf_counter() < stop and work['evaluated'] < limit:
        best = recovery_seed.recover(p, stop, work, limit, log)
    return best, early


def construct(p, prior, stop, work, limit):
    """The fixed 16/8/8 quota is bounded by the job deadline, not a 0.64 s slice."""
    start = perf_counter()
    warm = source = None
    if prior and perf_counter() < stop:
        warm, source, n = dispatch_v2.locked_seed(p, prior, stop, limit, work)
        work.update(evaluated=n, supply=n)
    log = {}
    begin = perf_counter()
    early = None
    if p.free_assignment:
        trial, early = joint_seed(p, stop, work, limit, log)
    else:
        trial = recovery_seed.initial(p, warm, stop, work, limit, log)
    if trial is not warm:
        source = 'recovery' if 'recovery_attempts' in log else 'coordinated'
    incomplete = (bool(log.get('timeout') or log.get('recovery_cutoff')) or
                  log['attempts'] != log['planned'] or perf_counter() >= stop)
    log.update(source=source, cutoff=incomplete, seconds=perf_counter()-begin, wall=perf_counter()-start)
    if trial:
        q = p.assigned(trial['assignment']) if p.free_assignment else p
        a = audit_solution(q, trial)
        require(a['valid'], a['errors'])
        log.update(initial=capture(q, trial), objective=a['objective'])
        # A transport proposal has its own objective. Always replace that audit.
        return (q, dict(trial, audit=a)), early, log
    return None, early, log


def dispatch(p, stop, limit, prior=None):
    """Preserve the panel's joint trajectory and the best timetable of each distinct map."""
    work, pool = Counter(evaluated=0), {}
    initial, early, seed = construct(p, prior, stop, work, limit)
    best = None

    def active():
        return perf_counter() < stop and spent(work) < limit

    def offer(q, r):
        nonlocal best
        key = tuple(o.satellite for o in q.orders)
        if key not in pool or price(r) < price(pool[key][1])-EPS:
            pool[key] = q, r
        if not best or price(r) < price(best[1])-EPS:
            best = q, r

    if initial:
        offer(*initial)
    seen = set()
    for _, q, state in acceptance_search.candidates(p, stop):
        if not active():
            break
        if not state:
            continue
        key = tuple((r.layer, r.base, r.vehicle, tuple(r.actions))
                    for layer in state.routes.values() for r in layer)
        if key in seen:
            continue
        seen.add(key)
        work['layouts'] += 1
        val = retime(q, state, limit, stop, work)
        if val:
            offer(q, val['result'])
    if not best and active():
        q = p.assigned(input_assignment(p)) if p.free_assignment else p
        for state in islice(release_states(q, stop), 12):
            val = retime(q, state, limit, stop, work)
            if val:
                offer(q, val['result'])
                break
    beam = stable_search.shortlist(pool)
    if early and p.order_count == 50 and all(input_assignment(q) != input_assignment(early[0]) for q, _ in beam):
        beam.append(early)
        offer(*early)
        work['early_start'] += 1
    work['finalists'] = len(beam)
    for fn in (stable_search.trajectory, stable_search.van_search):
        for i, (q, r) in enumerate(beam):
            if not active():
                break
            trial = fn(q, r, stop, work, limit-work['alns_tried'])
            if trial and trial['objective'] < price(r)-EPS:
                beam[i] = q, trial['result']
                offer(*beam[i])
    for q, r in sorted(beam, key=lambda item: price(item[1])):
        if not active():
            break
        candidate = coordinate(q, dict(r, info=dict(objective=price(r))), stop, work,
                               limit-work['alns_tried'], True)
        if candidate:
            offer(q, candidate)
    shapes = []
    if best and p.order_count <= 20 and active():
        q = best[0]
        extra = Counter()
        shapes, _ = turnover_search.search(q, stop, extra, limit-spent(work), lambda r, _: offer(q, r))
        work.update(extra)
    incomplete = seed['cutoff'] or not active() or work['alns_tried'] != len(beam)*stable_search.ALNS_STEPS
    log = dict(seed=seed, counts=dict(work), shapes=shapes, cutoff=incomplete,
               maps=len(pool), objective=price(best[1]) if best else None)
    return best, pool, log


def retain(base, alternate, pool):
    """Keep distinct maps. Two origins on one map can have different truck handoffs."""
    items = [('joint', base)]
    if alternate:
        items.append(('transport', alternate))
    if not alternate or input_assignment(base[0]) == input_assignment(alternate[0]):
        # Reuse V10's stable ranking to fill the duplicate slot from the joint pool.
        rows = [dict(source='template', cost=price(r), rank=i, assignment=input_assignment(q), pair=(q, r))
                for i, (q, r) in enumerate(pool.values())]
        home = input_assignment(base[0])
        runner = next((s['pair'] for s in retained_search.rank_distinct(rows) if s['assignment'] != home), None)
        if runner:
            items.append(('runner', runner))
    slots = []
    for label, (q, r) in items:
        home = input_assignment(q)
        found = next((s for s in slots if s[0] == home), None)
        if not found:
            found = (home, [])
            slots.append(found)
        found[1].append((label, q, r))
    require(len(slots) <= retained_search.RETAIN, 'Too many assignments')
    return slots


def schedule(p):
    require(p.free_assignment and p.partial_collection and not p.restricted_trip_domain
            and (p.order_count in (7, 20) or (p.order_count == p.total == 50 and
                 p.fleet.e1_volume_cap <= 12*p.fleet.container_volume+EPS))
            and p.objective_mode == 'total_cost', 'V11 development domain')
    start, cpu = perf_counter(), process_time()
    stop = start+SECONDS-MARGIN
    base, pool, prefix = dispatch(p, stop, LIMIT)
    require(base is not None, 'No feasible joint schedule')
    work = Counter(prefix['counts'])
    prior, proposal = v11_proposal.proposal(p, stop, LIMIT-spent(work))
    work.update(proposal['counts'])
    locked = alternate = None
    if prior and perf_counter() < stop and spent(work) < LIMIT:
        fixed = p.assigned(prior['assignment'])
        alternate, _, locked = dispatch(fixed, stop, LIMIT-spent(work), prior)
        work.update(locked['counts'])
        proposal['schedule'] = capture(fixed, prior)
    slots = retain(base, alternate, pool)
    planner, trials, cache = Planner(p), [], {}
    winner, label, chosen = base, 'joint', 1
    for slot, (_, variants) in enumerate(slots, 1):
        for source, q, r in variants:
            token = identity(capture(q, r), q)
            extra = Counter()
            reused = token in cache
            if not reused:
                cache[token] = v11_pairs.polish(planner, q, r, stop, extra, LIMIT-spent(work))
                work.update(extra)
            polished, changes = cache[token]
            trials.append(dict(slot=slot, source=source, before=capture(q, r), initial=price(r),
                               counts=dict(extra), reused=reused, changes=changes, cost=price(polished),
                               after=capture(q, polished) if changes else None))
            if price(polished) < price(winner[1])-EPS:
                winner, label, chosen = (q, polished), source, slot
    elapsed = perf_counter()-start
    incomplete = (prefix['cutoff'] or proposal['cutoff'] or not locked or locked['cutoff'] or
                  perf_counter() >= stop or spent(work) >= LIMIT)
    home = input_assignment(winner[0])
    info = dict(method='joint_v11', seed=SEED, free_assignment=True, partial_collection=True,
                objective_mode=p.objective_mode, pool_max=p.pool_max, proven_optimal=False,
                proven_infeasible=False, iterations=work['plans']+work['alns_tried'], evaluations=0,
                incumbent_history=[])
    result = dispatch_v2._finalize(p, dict(info=info), winner[1], home, work, start)
    result.update(solver='joint_v11', solver_module=__name__)
    result.pop('audit')
    phase5.check(p, result)
    require(info['iterations'] == spent(work) <= LIMIT and info['objective'] <= price(base[1])+EPS,
            'Budget or incumbent regression')
    return dict(prefix=prefix, proposal=proposal, locked=locked, candidates=trials, slots=len(slots),
                selected=chosen, source=label, result=result, final_id=identity(result, p),
                search_seconds=elapsed, cutoff=incomplete, cpu=process_time()-cpu, wall=perf_counter()-start)
