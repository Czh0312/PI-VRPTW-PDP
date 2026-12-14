"""Tight clean stock must be feasible before any ALNS iteration or warm start."""
from collections import Counter
from dataclasses import replace

import pytest

from models.common.no_batch import NoBatchInstance, audit_solution
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.evaluator import _wash_links, evaluate, improve_pool
from models.routing.model_6.alns.replenishment import replenishment_states
from models.routing.model_6.alns.state import Route, State
from tests.routing.test_model6_cold_start import jakarta
from tests.routing.test_model6_no_batch import tiny


@pytest.mark.parametrize('hub', range(1, 6))
@pytest.mark.parametrize('size,orders,cap', [('medium', 20, 11), ('large', 50, 25), ('large', 50, 30)])
def test_tight_cold_start_covers_every_hub_without_search(hub, size, orders, cap):
    p = jakarta(f'{size}/CS{hub}_{orders:03}').with_options(pool_max=cap)
    result = solve_alns(p, max_time=5, max_iterations=0)
    info = result['info']
    assert info['iterations'] == 0 and 'warm_start_objective' not in info
    assert result['feasible'] and info['initial_objective'] == info['objective']
    assert info['initial_e1_trips'] <= (6 if orders == 20 else 8)
    a = audit_solution(p, result)
    assert a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles'] == 2
    assert a['minimum_pool_for_schedule'] == result['container_pool_size'] <= cap
    assert a['container_balance'] == dict(issued=orders, returned_to_depot=orders)


def test_each_resupply_is_covered_by_a_distinct_washed_return():
    p = jakarta().with_options(pool_max=11)
    state = next(replenishment_states(p))
    value = evaluate(p, state)
    assert value['result']['feasible'] and len(state.reuse) == 2
    for routes in state.routes.values():
        assert Counter(a for r in routes for a in r.actions) == Counter(
            (o.id, k) for o in p.orders for k in ('d', 'p'))
    trips = value['result']['e1_trips']
    assert [sum(e['quantity'] for e in t['events']) for t in trips] == [11, 8, 8, 1, 1, 11]
    for early, next_load in ((trips[1], trips[2]), (trips[3], trips[4])):
        assert next_load['loading_start'] >= early['return_complete'] + p.operating_policy.cleaning_duration
    assert all(value['clean'][a] <= value['issue'][b] for a, b in state.reuse)


def three_turns(cleaning=5):
    base = tiny(pool=1, e2_max_trips_per_vehicle=6, cleaning_duration=cleaning)
    a, b = base.orders
    c = replace(b, id='c', delivery_window=(96, 106), pickup_window=(101, 113))
    return NoBatchInstance(base.network, (a, b, c), base.operating_policy, base.options)


def test_one_box_can_complete_three_uses_but_never_skip_washing():
    p = three_turns()
    state = next(replenishment_states(p))
    assert state.reuse == [('a', 'b'), ('b', 'c')]
    value = evaluate(p, state)
    assert value['pool'] == 1 and value['result']['audit']['periodic_replay']['valid']
    state.reuse.clear()
    before = evaluate(p, state)
    assert before['pool'] > 1
    partial, kept = improve_pool(p, state, before, attempts=1)
    assert partial is state and kept is before
    repaired, after = improve_pool(p, state, before)
    assert repaired.reuse and after['pool'] == 1 and after['result']['feasible']
    assert not state.reuse
    assert not list(replenishment_states(three_turns(cleaning=60)))


def test_replenishment_is_optional_and_honours_trip_resource_and_time_limits():
    p = three_turns()
    assert not list(replenishment_states(p, deadline=0))
    assert not list(replenishment_states(p.with_options(e1_max_trips_per_vehicle=5)))
    assert not list(replenishment_states(p.with_options(pool_max=0)))
    assert not list(replenishment_states(p.with_options(pool_max=p.total)))
    assert not list(replenishment_states(p.with_options(objective='min_pool')))
    p.fleet.e2_weight_cap = .1
    assert not list(replenishment_states(p))


def test_only_one_wait_per_pair_of_trips_and_no_wait_on_own_returns():
    state = State()
    for ids, kind in [('abc', 'd'), ('ab', 'p'), ('de', 'd'), ('cde', 'p')]:
        state.routes['e1'].append(Route('e1', 'D', 0, [(o, kind) for o in ids]))
    assert _wash_links(state) == [('a', 'd')]
