"""Build a transport-oriented second assignment from the current input alone."""
from collections import Counter, defaultdict
from itertools import combinations, islice
from time import perf_counter

from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.release import _mappings, release_states
from models.routing.model_6.alns.state import route_distance
from models.routing.model_6.alns.supply import _supply_seed
from . import acceptance_search, stable_search
from .common import EPS
from .gap_search import Planner
from .strict_experiment import require
from .wash_schedule import retime

MAPS = 12
LAYOUTS = 48


def direct(planner, stop):
    """Shortlist tours visiting up to three sites, then place actual paired van jobs."""
    p = planner.p
    menu = acceptance_search.bounded_menu(p)
    ranked = []
    for n in range(1, 2 if p.order_count == 7 else 4):
        for sites in combinations(planner.sites, n):
            if perf_counter() >= stop:
                return
            groups = defaultdict(list)
            for o in p.orders:
                s = min(sites, key=lambda s: (p.distance(s, o.customer), s))
                groups[s].append(o.id)
            if len(groups) != n:
                continue
            length, path = planner.tour(sites)
            jobs = tuple((s, menu(s, tuple(groups[s]))) for s in path)
            price = length*p.distance_cost['e1']+sum(m[0] for s, m in jobs)*p.distance_cost['e2']
            ranked.append((price, tuple((s, m[1]) for s, m in jobs)))
    for item in sorted(ranked)[:MAPS]:
        if perf_counter() >= stop:
            return
        for mode in ('short', 'fast'):
            trial = planner.build([item], mode)
            if trial:
                yield trial


def alternatives(p, stop):
    if p.order_count <= 20 and p.total*p.fleet.container_volume <= p.fleet.e1_volume_cap+EPS:
        yield from direct(Planner(p), stop)
    else:
        if p.order_count == 20:
            for mapping in _mappings(p):
                q = p.assigned(mapping)
                for state in release_states(q, stop):
                    yield q, state
        for _, q, state in islice(acceptance_search.candidates(p, stop), LAYOUTS):
            if state:
                yield q, state


def proposal(p, stop, limit):
    """One in-clock seed, not an imported control solution. Reprice under the real cap later."""
    tick = perf_counter()
    q = p.with_options(free_assignment=True, pool_max=p.total, objective='transport')
    work = Counter(evaluated=0)
    seen, best, winner = set(), None, None
    # A single-site consolidation can pair deliveries on different waves.
    # Build that alternative even if the nearest-site tour ranking omits it.
    if p.order_count == 20:
        site = min(q.satellites, key=lambda s: (q.distance(q.depot, s)+q.distance(s, q.depot), s))
        fixed = q.assigned({o.customer: site for o in q.orders})
        candidate, checked = _supply_seed(fixed, stop)
        work.update(supply=checked, evaluated=checked)
        if candidate:
            r = candidate[1]
            best, winner = dict(objective=r['audit']['objective'], result=r), fixed
    for fixed, state in alternatives(q, stop):
        if perf_counter() >= stop or work['evaluated'] >= limit:
            break
        token = tuple((r.layer, r.base, r.vehicle, tuple(r.actions))
                      for layer in state.routes.values() for r in layer)
        if token in seen:
            continue
        seen.add(token)
        work.update(evaluated=1, layouts=1)
        fare = sum(q.distance_cost[r.layer]*route_distance(fixed, r)
                   for layer in state.routes.values() for r in layer)
        if best and fare >= best['objective']-EPS:
            continue
        value = retime(fixed, state, limit, stop, work)
        if value and (not best or value['objective'] < best['objective']-EPS):
            require(abs(fare-value['objective']) < EPS, 'Transport ranking')
            best, winner = value, fixed
    if best and p.order_count != 7:
        for fn in (stable_search.trajectory, stable_search.van_search):
            if perf_counter() >= stop or work['evaluated']+work['alns_tried'] >= limit:
                break
            value = fn(winner, best['result'], stop, work, limit-work['alns_tried'])
            if value and value['objective'] < best['objective']-EPS:
                best = value
    result = dict(best['result'], assignment=input_assignment(winner)) if best else None
    return result, dict(counts=dict(work), elapsed=perf_counter()-tick,
                        cutoff=perf_counter() >= stop or work['evaluated']+work['alns_tried'] >= limit,
                        cost=best['objective'] if best else None)
