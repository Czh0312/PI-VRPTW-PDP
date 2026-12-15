"""Behavioral regressions for bounded ALNS moves, independent of runtime."""
from collections import Counter
import math
import random

import pytest

from models.common.no_batch import load_instance, audit_solution
from models.routing.model_5.alns.polish import _rotate_requests
from models.routing.model_6.alns import neighborhoods as moves
from models.routing.model_6.alns.construction import lean_initial_states
from models.routing.model_6.alns.evaluator import evaluate, improve_pool
from models.routing.model_6.alns.state import State, Route
from tools.configuration.loader import load_routing_case


def case(key):
    cfg, fleet = load_routing_case(key, model=6, use_pool_config=False)
    return load_instance(cfg, fleet)


def test_closed_task_block_and_collection_order_can_move_together():
    events = [('a','d'),('b','d'),('a','p'),('b','p'),('c','d'),('c','p')]
    route = dict(satellite='S', vehicle=0, tasks=events.copy())
    state = dict(deliveries={}, pickup_order={}, pickup_vehicle={}, e2=[route], cutoffs={'b': 5})
    neighbors = list(_rotate_requests(state, math.inf))
    target = events[4:] + events[:2] + events[2:4][::-1]
    assert any(n['e2'][0]['tasks'] == target for n in neighbors)
    for candidate in neighbors:
        tasks = candidate['e2'][0]['tasks']
        assert Counter(tasks) == Counter(events) and candidate['cutoffs'] == {'b': 5}
        assert all(tasks.index((oid, 'd')) < tasks.index((oid, 'p')) for oid in 'abc')
    assert route['tasks'] == events


def test_proposed_pool_is_not_the_actual_limit():
    p = case('S07')
    limit = p.pool_max
    seeds = list(lean_initial_states(p, math.inf))
    assert seeds and p.pool_max == limit == p.total and p.objective_mode == 'total_cost'
    assert any(v and v['result']['feasible'] and v['pool'] < limit
               for v in (evaluate(p, state) for state in seeds))
    assert not list(lean_initial_states(p.with_options(pool_max=4), math.inf))
    assert not list(lean_initial_states(p, 0.))


def test_wave_seed_preserves_orders_and_timing_across_two_sites():
    from models.routing.model_6.alns.construction import coordinated_initial_states
    p = case('S04')
    expected = Counter((oid, kind) for oid in p.order_map for kind in ('d', 'p'))
    for state in coordinated_initial_states(p, math.inf):
        trucks = state.routes['e1']
        if len(trucks) != 2 or not all(len({p.order_map[oid].satellite for oid, _ in t.actions}) > 1
                                      for t in trucks):
            continue
        assert all(Counter(a for route in routes for a in route.actions) == expected
                   for routes in state.routes.values())
        value = evaluate(p, state)
        if value:
            _, value = improve_pool(p, state, value)
            if value['pool'] < p.total and value['result']['feasible']:
                assert audit_solution(p, value['result'])['periodic_replay']['valid']
                return
    pytest.fail('No reusable two-site seed found')


def three_trips():
    def route(layer, base, vehicle, tokens):
        return Route(layer, base, vehicle, [('C'+t[0]+'_order', t[1]) for t in tokens.split()])
    return State(dict(e1=[
        route('e1','D0',0,'4d 6d 1d 4p 6p 1p'),
        route('e1','D0',1,'5d 5p'),
        route('e1','D0',0,'3d 0d 2d 2p 3p 0p')],
        e2=[route('e2','S0',0,'5d 5p'), route('e2','S1',0,'1d 4d 4p 6d 6p 1p'),
            route('e2','S0',0,'2d 2p 3d 0d 0p 3p')]))


def test_split_handoff_saves_one_truck_trip_after_full_replay():
    p, state = case('S07'), three_trips()
    original = evaluate(p, state)
    assert original and original['result']['feasible']
    for trial in moves.short_route_proposals(p, state, math.inf):
        if len(trial.routes['e1']) != 2:
            continue
        proposed = evaluate(p, trial)
        if not proposed:
            continue
        _, proposed = improve_pool(p, trial, proposed)
        if proposed['result']['feasible'] and proposed['objective'] < original['objective'] - 1e-6:
            assert trial.routes['e2'] == state.routes['e2']
            assert audit_solution(p, proposed['result'])['periodic_replay']['valid']
            assert state == three_trips()
            return
    pytest.fail('No feasible two-truck-trip improvement found')


@pytest.mark.parametrize('method', moves.REPAIR)
def test_incremental_repair_matches_fresh_rebuild(monkeypatch, method):
    p = case('S07')
    def repaired():
        state = three_trips()
        removed = ['C1_order', 'C2_order']
        for layer in state.routes.values():
            for route in layer:
                route.actions[:] = [a for a in route.actions if a[0] not in removed]
        return moves.repair(p, state, removed, method, random.Random(42))

    real = moves._insertion_tables
    counters = []
    def record(problem, state, layer, targets, cache=None):
        counters.append(sum(id(r) not in cache for r in state.routes[layer]))
        return real(problem, state, layer, targets, cache)
    monkeypatch.setattr(moves, '_insertion_tables', record)
    incremental = repaired()
    counts = []
    def fresh(problem, state, layer, targets, cache=None):
        counts.append(len(state.routes[layer]))
        return real(problem, state, layer, targets)
    monkeypatch.setattr(moves, '_insertion_tables', fresh)
    assert incremental is not None and incremental == repaired()
    assert sum(counters) < sum(counts)
