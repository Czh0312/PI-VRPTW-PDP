"""V10 joint search. Carry the two best distinct post-queue assignments into fixed dispatch.

The V8/V9 implementations are content-addressed. The joint constructor below
retains each map's schedule at the point where V8 discards the local runner-up.
No second construction pass or transport-first solution is needed.
"""
from collections import Counter
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.state import route_distance
from models.routing.model_6.alns.supply import _supply_seed
from . import acceptance_search, dispatch_v2, locked_repair, phase5, repair_search, route_search
from .common import EPS, WASH
from .gap_search import Planner, exchanges
from .stable_seed import identity
from .strict_experiment import SECONDS, SEED, require
from .van_dispatch import KEEP, PAIR_KEEP, PATTERNS, SUPPLY_KEEP, entry, pairing_menu
from .van_queue import repack
from .van_screen import collect, relevant, screened, shorten
from .wash_schedule import retime

RETAIN = 2
MARGIN = repair_search.MARGIN


def snapshot(q, result):
    return dict({k: v for k, v in result.items() if k not in ('info', 'audit')},
                assignment=input_assignment(q))


def templates(planner, q, menu, stop, counts, limit):
    """Yield in discovery order so ties in the V9 incumbent remain unchanged."""
    seen, cache = set(), {}
    for mode in ('within', 'daily', 'early', 'late'):
        pick = pairing_menu(q, menu, mode)
        for fast, order in ((False, 0), (True, -1), (True, 0)):
            if perf_counter() >= stop or counts['evaluated'] >= limit:
                return
            vans = route_search.make_vans(planner, q, pick, False, fast, stop, order)
            if not vans:
                continue
            token = tuple((v.vehicle, tuple(v.actions)) for v in vans)
            if token in seen:
                continue
            seen.add(token)
            counts['templates'] += 1
            km = sum(route_distance(q, v) for v in vans)
            charge = WASH*q.total + q.distance_cost['e2']*km
            best = None
            for lower, state in screened(planner, q, vans, cache, stop, PATTERNS, counts, limit):
                if best and lower + charge >= best['objective'] - EPS:
                    continue
                val = retime(q, state, limit, stop, counts)
                if val and (not best or val['objective'] < best['objective'] - EPS):
                    best = val
            if not best:
                continue
            low = sum(planner.options(v.base, tuple(i for i, k in v.actions if k == 'd'))[0][0]
                      for v in vans)
            projected = best['objective'] - (km-low)*q.distance_cost['e2']
            yield (projected, best['objective']), best, fast
            if mode != 'within' or q.pool_max == q.total or (fast and order == -1):
                break


def rank_distinct(rows):
    """Stable ties use projected rank. Fall back to replenishment only if needed."""
    ranked, seen = [], set()
    for r in sorted(rows, key=lambda x: (x['source'] != 'template', x['cost'], x['rank'])):
        key = tuple(sorted(r['assignment'].items()))
        if key not in seen:
            ranked.append(r)
            seen.add(key)
    return ranked[:RETAIN]


def construct(p, start, stop, limit):
    planner = Planner(p)
    menu = acceptance_search.bounded_menu(p)
    counts = Counter(evaluated=0)
    history, pools, ranked = [], [], []
    best = fixed = None

    def active():
        return counts['evaluated'] < limit and perf_counter() < stop

    def offer(q, val, stage):
        nonlocal best, fixed
        if val and (not best or val['objective'] < best['objective'] - EPS):
            fixed, best = q, val
            history.append(dict(stage=stage, objective=val['objective'], pool=val['pool'],
                                transport_cost=val['result']['audit']['transport_cost'],
                                seconds=perf_counter()-start))
            return True
        return False

    maps = list(route_search.alternatives(planner, stop))
    daily = list(planner.day_maps(stop)) if p.pool_max < p.total else []
    present = [input_assignment(q) for q in maps]
    maps.extend(q for q in daily[:3] if input_assignment(q) not in present)
    for q in maps:
        if not active():
            break
        counts['maps'] += 1
        items = []
        for score, val, fast in templates(planner, q, menu, stop, counts, limit):
            offer(q, val, 'templates')
            items.append((score, val, fast))
        if items:
            items.sort(key=lambda t: t[0])
            pools.append((items[0][0], q, items))

    # Restricted pools can also require multiple replenishments at a site.
    extra, visits, seen = {}, {}, set()

    def supply(q, val):
        if val:
            key = tuple(o.satellite for o in q.orders)
            if key not in extra or val['objective'] < extra[key][0] - EPS:
                extra[key] = val['objective'], q, val
            offer(q, val, 'replenish')

    for q in daily:
        if not active():
            break
        seed, n = _supply_seed(q, stop)
        counts.update(evaluated=n, supply_checks=n)
        if seed:
            mapping, result = seed
            require(mapping == input_assignment(q), 'Supply changed assignment')
            supply(q, entry(result))
    if p.pool_max < p.total:
        for stream in (planner.day_layouts(daily, stop), planner.candidates(stop)):
            for q, state in stream:
                if not active():
                    break
                if not state:
                    continue
                token = tuple((r.base, r.vehicle, tuple(r.actions))
                              for routes in state.routes.values() for r in routes)
                if token in seen:
                    continue
                seen.add(token)
                key = tuple(o.satellite for o in q.orders)
                top = sorted(t[0] for t in extra.values())
                ceiling = top[SUPPLY_KEEP-1] if len(top) >= SUPPLY_KEEP else None
                if key in extra:
                    ceiling = min(extra[key][0], ceiling or float('inf'))
                supply(q, relevant(q, state, ceiling, visits, counts, limit, stop))

    def remember(source, rank, q, cur, initial, score):
        ranked.append(dict(source=source, rank=rank, assignment=input_assignment(q),
                           projected=score, initial=initial, cost=cur['objective'],
                           token=identity(cur['result'], q), schedule=cur['result']))

    for rank, (initial, q, val) in enumerate(sorted(extra.values(), key=lambda t: t[0])[:SUPPLY_KEEP], 1):
        if not active():
            break
        val = shorten(q, val['result'], stop, counts, limit) or val
        offer(q, val, 'shorten')
        if active():
            val = collect(q, val, stop, counts, limit, visits)
            offer(q, val, 'truck')
        if active() and val['objective'] <= best['objective'] + 3.:
            move = repack(planner, q, val['result'], stop, counts, limit, relax=True)
            if move and move['objective'] < val['objective'] - EPS:
                val = move
                offer(q, val, 'queue')
        remember('supply', rank, q, val, initial, initial)

    for rank, (score, q, items) in enumerate(sorted(pools, key=lambda t: t[0])[:KEEP], 1):
        local = min((t[1] for t in items), key=lambda v: v['objective'])
        initial = local['objective']
        for _, cur, fast in items[:PAIR_KEEP]:
            if not active():
                break
            if fast:
                cur = shorten(q, cur['result'], stop, counts, limit) or cur
                offer(q, cur, 'shorten')
            for relax in (True, False):
                if not active():
                    break
                move = repack(planner, q, cur['result'], stop, counts, limit, rounds=12, relax=relax)
                if move and move['objective'] < cur['objective'] - EPS:
                    cur = move
                    offer(q, cur, 'queue')
                    break
            if cur['objective'] < local['objective'] - EPS:
                local = cur
        remember('template', rank, q, local, initial, score[0])
    require(best is not None, 'No feasible initial schedule')
    retained = rank_distinct(ranked)
    summary = [{k: v for k, v in r.items() if k != 'schedule'} for r in ranked]
    for _ in range(8):
        if not active():
            break
        for q, trial, cross in exchanges(planner, fixed, best['result'], stop):
            if not active():
                break
            if offer(q, retime(q, trial, limit, stop, counts), 'cross' if cross else 'swap'):
                break
        else:
            break
    if active():
        offer(fixed, repack(planner, fixed, best['result'], stop, counts, limit), 'finish')
    base = snapshot(fixed, best['result'])
    base['info'] = dict(objective=best['objective'], iterations=counts['evaluated'])
    prefix = dict(counts=dict(counts), result=base, history=history, ranked=summary,
                  elapsed=perf_counter()-start, cutoff=not active())
    return prefix, retained


def schedule(p):
    require(p.free_assignment and p.partial_collection and not p.restricted_trip_domain
            and p.fleet.e1_count == 2 and p.fleet.e2_per_sat_count == 4 and p.order_count == 50
            and p.fleet.e1_volume_cap >= p.total*p.fleet.container_volume - EPS
            and p.objective_mode == 'total_cost', 'Expected ordinary M6 development panel')
    start = perf_counter()
    stop, limit = start + SECONDS - MARGIN, phase5.ITERATIONS
    prefix, retained = construct(p, start, stop, limit)
    counts = Counter(prefix['counts'])
    q, solution, changes, stages, used = repair_search.refine(p, prefix['result'], start, stop)
    counts.update(used)
    winner = snapshot(q, solution)
    history = [*prefix['history'], *changes]
    price = stages[-1]['objective']
    cutoff = prefix['cutoff'] or stages[-1]['cutoff']
    v9 = dict(result=winner, objective=price, counts=dict(used), changes=changes, stages=stages,
              cutoff=cutoff, elapsed=perf_counter()-start)
    trials, chosen = [], 0
    for slot, item in enumerate(retained, 1):
        if cutoff or perf_counter() >= stop or counts['evaluated'] >= limit:
            cutoff = True
            break
        home = item['assignment']
        fixed = p.assigned(home)
        seed = snapshot(fixed, item['schedule'])
        seed['info'] = dict(objective=item['cost'])
        remaining = limit-counts['evaluated']
        best, moves, checkpoints, work = locked_repair.refine(fixed, seed, start, stop, remaining)
        counts.update(work)
        proposal = snapshot(fixed, best)
        cost = checkpoints[-1]['objective']
        elapsed = perf_counter()-start
        cutoff = checkpoints[-1]['cutoff'] or elapsed >= SECONDS-MARGIN or counts['evaluated'] >= limit
        trials.append(dict(slot=slot, source=item['source'], rank=item['rank'], seed=seed, result=proposal,
                           objective=cost, history=moves, stages=checkpoints, counts=dict(work),
                           cutoff=cutoff, elapsed=elapsed))
        if cost < price-EPS:
            winner, price, chosen = proposal, cost, slot
            history.append(dict(stage='fixed'+str(slot), objective=price, seconds=elapsed,
                                pool=proposal['container_pool_size'],
                                transport_cost=(best if moves else item['schedule'])['audit']['transport_cost']))
    info = dict(method='retained_v10', seed=SEED, free_assignment=True, objective_mode=p.objective_mode,
                pool_max=p.pool_max, proven_optimal=False, proven_infeasible=False, partial_collection=True,
                iterations=0, evaluations=0, incumbent_history=history)
    result = dispatch_v2._finalize(p, dict(info=info), winner, winner['assignment'], counts, start)
    history.pop()
    result.pop('audit')
    result.update(solver='retained_v10', solver_module=__name__)
    require(abs(info['objective']-price) < EPS and info['iterations'] <= limit and
            price <= v9['objective'] + EPS, 'V10 incumbent or budget')
    phase5.check(p, result)
    token = identity(result, p)
    return dict(prefix=prefix, v9=v9, candidates=trials, selected=chosen, counts=dict(counts),
                result=result, final_id=token, cutoff=cutoff, wall=perf_counter()-start)
