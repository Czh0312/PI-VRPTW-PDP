"""V13 development search. Reserve the last dispatch passes on one wall clock."""
from collections import Counter
from contextlib import contextmanager, ExitStack
from time import perf_counter, process_time
from types import SimpleNamespace

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from . import (dispatch_v2, locked_repair, phase5, repair_pairs, repair_search, retained_search as retained,
               v11_pairs, v11_proposal, v11_search as joint, v12_search as base, van_dispatch, van_queue)
from .common import EPS
from .gap_panel import require
from .stable_seed import identity
from .strict_experiment import SECONDS, SEED

LIMIT = base.LIMIT
MARGIN = .30
FINAL = .15        # per still pending timetable
LOCKED = .22       # per still pending retained map
PARTNERS = .24     # cross-site partner exchanges
REBUILD = .45      # free-assignment rebuild, before the exchanges
RESERVES = dict(export=MARGIN, final=FINAL, locked=LOCKED, partners=PARTNERS, rebuild=REBUILD)


@contextmanager
def bindings(*changes):
    """Scope experimental hooks to the current single-threaded worker."""
    with ExitStack() as stack:
        for module, name, new in changes:
            stack.callback(setattr, module, name, getattr(module, name))
            setattr(module, name, new)
        yield


def record(events, stage, begin, stop, interrupted, slot=None):
    end = perf_counter()
    events.append(dict(stage=stage, slot=slot, begin=begin, stop=stop, end=end,
                       cutoff=bool(interrupted or end >= stop)))


def budgets(end, n):
    """Unused allowances pass on immediately. All deadlines refer to the same origin."""
    final = end-(n+1)*FINAL
    partners = final-n*LOCKED
    return dict(rebuild=partners-PARTNERS, partners=partners, locked=final)


def partnered(p, prefix, start, deadlines, events):
    """Run the V9 reconstruction, then give its last neighbourhood its own deadline.

    The frozen routine invokes partner search inside the reconstruction deadline.
    Defer this one generator and replace its empty checkpoint with the actual
    V13 pass. A missed earlier stage remains a cutoff even if this pass succeeds.
    """
    seed = prefix['result']
    limit = LIMIT-seed['info']['iterations']
    tick = perf_counter()
    deferred = SimpleNamespace(moves=lambda *args: ())
    with bindings((repair_search, 'repair_pairs', deferred)):
        fixed, incumbent, moves, stages, counts = repair_search.refine(p, seed, start, deadlines['rebuild'])
    require(stages.pop()['stage'] == 'partners', 'Unexpected V9 neighbourhood order')
    record(events, 'rebuild', tick, deadlines['rebuild'], stages[-1]['cutoff'])
    price = stages[-1]['objective']
    tick, stop = perf_counter(), deadlines['partners']
    planner = repair_search.Planner(p)
    visits = {}
    if tick < stop and counts['evaluated'] < limit:
        for q, state in repair_pairs.moves(planner, fixed, incumbent, stop, counts, limit):
            if perf_counter() >= stop or counts['evaluated'] >= limit:
                break
            trial = repair_search.relevant(q, state, price, visits, counts, limit, stop)
            if trial and trial['objective'] < price-EPS:
                fixed, incumbent, price = q, trial['result'], trial['objective']
                moves.append(dict(stage='partners', objective=price, pool=trial['pool'],
                                  transport_cost=incumbent['audit']['transport_cost'], seconds=perf_counter()-start))
    record(events, 'partners', tick, stop, counts['evaluated'] >= limit)
    stages.append(dict(stage='partners', objective=price, elapsed=events[-1]['end']-start,
                       evaluated=counts['evaluated'], cutoff=events[-1]['cutoff'], snapshot=None))
    return dict(result=retained.snapshot(fixed, incumbent), objective=price, counts=dict(counts),
                changes=moves, stages=stages, cutoff=any(e['cutoff'] for e in events), elapsed=perf_counter()-start)


def dispatch_map(p, item, slot, start, stop, limit, events):
    tick = perf_counter()
    fixed = p.assigned(item['assignment'])
    seed = retained.snapshot(fixed, item['schedule'])
    seed['info'] = dict(objective=item['cost'])
    solution, moves, stages, work = locked_repair.refine(fixed, seed, start, stop, limit)
    record(events, 'locked', tick, stop, stages[-1]['cutoff'], slot)
    return dict(slot=slot, source=item['source'], rank=item['rank'], seed=seed,
                result=retained.snapshot(fixed, solution), objective=stages[-1]['objective'],
                stages=stages, history=moves, counts=dict(work), cutoff=events[-1]['cutoff'],
                elapsed=perf_counter()-start)


def decide(p, options, end, events, work):
    """Polish the incumbent and every retained dispatch before comparing prices.

    Two different timetables on the same assignment still get their own turn.
    Exact duplicates share only the completed pass for that timetable.
    """
    planner = repair_search.Planner(p)
    tokens = [identity(t['result'], p) for t in options]
    pending = len(set(tokens))
    seen, trials = {}, []
    for slot, (t, token) in enumerate(zip(options, tokens, strict=True)):
        before = t['result']
        q = p.assigned(before['assignment'])
        extra = Counter()
        reused = token in seen
        if not reused:
            tick = perf_counter()
            pending -= 1
            stop = end-pending*FINAL
            seed = dict(before, audit=audit_solution(q, before))
            require(seed['audit']['valid'] and abs(joint.price(seed)-t['objective']) < EPS, 'Bad final seed')
            limit = LIMIT-joint.spent(work)
            winner, moves = v11_pairs.polish(planner, q, seed, stop, extra, limit)
            work.update(extra)
            record(events, 'polish', tick, stop, joint.spent(extra) >= limit, slot)
            seen[token] = retained.snapshot(q, winner), joint.price(winner), moves
        result, price, moves = seen[token]
        trials.append(dict(slot=slot, before=t['objective'], cost=price, reused=reused,
                           changes=moves, counts=dict(extra), after=result if moves else None))
    require(not pending and len(trials) == len(options), 'Missing final candidate')
    # Stable ties prefer the lower pre-polish cost, then the original slot.
    order = sorted(trials, key=lambda t: (t['before'], t['slot']))
    chosen = order[0]
    for t in order[1:]:
        if t['cost'] < chosen['cost']-EPS:
            chosen = t
    return chosen, trials


def large_joint(p, start, events):
    end = start+SECONDS-MARGIN
    tick = perf_counter()
    prefix_stop = budgets(end, retained.RETAIN)['rebuild']-REBUILD
    prefix, items = retained.construct(p, start, prefix_stop, LIMIT)
    record(events, 'construct', tick, prefix_stop, prefix['cutoff'])
    deadlines = budgets(end, len(items))
    free = partnered(p, prefix, start, deadlines, events)
    work = Counter(prefix['counts']) + Counter(free['counts'])
    candidates = []
    for i, item in enumerate(items, 1):
        stop = deadlines['locked']-(len(items)-i)*LOCKED
        trial = dispatch_map(p, item, i, start, stop, LIMIT-joint.spent(work), events)
        work.update(trial['counts'])
        candidates.append(trial)
    options = [free, *candidates]
    selected, trials = decide(p, options, end, events, work)
    elapsed = perf_counter()-start
    chosen = selected['slot']
    winner = selected['after'] or options[chosen]['result']
    total = joint.spent(work)
    info = dict(method='joint_v13', seed=SEED, free_assignment=True, partial_collection=True,
                objective_mode=p.objective_mode, pool_max=p.pool_max, proven_optimal=False, proven_infeasible=False,
                iterations=total-work['evaluated'], evaluations=0, incumbent_history=[])
    r = dispatch_v2._finalize(p, dict(info=info), winner, winner['assignment'], work, start)
    r.update(solver=info['method'], solver_module=__name__)
    r.pop('audit')
    phase5.check(p, r)
    require(abs(info['objective']-selected['cost']) < EPS and info['iterations'] == total <= LIMIT
            and selected['cost'] <= min(t['before'] for t in trials)+EPS, 'Final selection or budget')
    core = dict(prefix=prefix, v9=free, candidates=candidates, trials=trials, selected=chosen)
    return dict(core=core, result=r, final_id=identity(r, p), iterations=total, search_seconds=elapsed,
                cutoff=any(t['cutoff'] for t in events) or elapsed >= SECONDS-MARGIN or total >= LIMIT)


@contextmanager
def protected(policy, events, deadline):
    """The sealed V11 search already keeps all final schedules. Protect their time."""
    dispatch, proposal, retain, polish = joint.dispatch, v11_proposal.proposal, joint.retain, v11_pairs.polish
    pending = 1
    hold = FINAL*(3 if policy == 'joint' else 1)

    def guarded_dispatch(p, stop, limit, prior=None):
        tick = perf_counter()
        stop = min(stop, deadline)
        result = dispatch(p, stop-hold, limit, prior)
        record(events, 'dispatch' if p.free_assignment else 'locked', tick, stop-hold, result[2]['cutoff'])
        return result

    def guarded_proposal(p, stop, limit):
        tick = perf_counter()
        stop = min(stop, deadline)
        result = proposal(p, stop-hold, limit)
        record(events, 'proposal', tick, stop-hold, result[1]['cutoff'])
        return result

    def retained_slots(*args):
        nonlocal pending
        slots = retain(*args)
        pending = len({identity(joint.capture(q, r), q) for _, rows in slots for _, q, r in rows})
        return slots

    def guarded_polish(planner, q, seed, stop, counts, limit):
        nonlocal pending
        tick = perf_counter()
        pending -= 1
        require(pending >= 0, 'Unexpected final timetable')
        stop = min(stop, deadline)-pending*FINAL
        result = polish(planner, q, seed, stop, counts, limit)
        record(events, 'polish', tick, stop, joint.spent(counts) >= limit)
        return result

    with bindings((joint, 'MARGIN', MARGIN), (base, 'MARGIN', MARGIN),
                  (van_dispatch, 'MARGIN', MARGIN+FINAL), (locked_repair, 'MARGIN', MARGIN+FINAL),
                  (joint, 'dispatch', guarded_dispatch), (joint, 'retain', retained_slots),
                  (v11_proposal, 'proposal', guarded_proposal), (v11_pairs, 'polish', guarded_polish)):
        yield
        require(pending == 0, 'Unprocessed schedules')


def solve(p, policy):
    require(policy in phase5.POLICIES and p.free_assignment and p.partial_collection
            and p.objective_mode == 'total_cost' and not p.restricted_trip_domain, policy)
    start, cpu = perf_counter(), process_time()
    events = []
    large = p.order_count == 50 and p.fleet.e1_volume_cap >= p.total*p.fleet.container_volume-EPS
    if large and policy == 'joint':
        stats = Counter()
        with base.local_search(p, start, stats), bindings((repair_pairs, 'Queue', van_queue.Queue)):
            rec = large_joint(p, start, events)
        rec['cache'] = dict(stats)
    else:
        with protected(policy, events, start+SECONDS-MARGIN):
            rec = base.solve(p, policy)
        if any(e['cutoff'] for e in events):
            rec['cutoff'] = True
            if 'proposal' in rec['core']:
                rec['core']['cutoff'] = True
    rec.update(protection=events, origin=start, cpu=process_time()-cpu, wall=perf_counter()-start)
    return rec
