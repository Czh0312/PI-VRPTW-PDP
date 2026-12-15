"""Waiting, pickup precedence and objective bounds of the M6 paid-route network."""
from dataclasses import replace
from time import perf_counter

import pytest

from models.common.no_batch import NoBatchInstance, load_instance
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact import solve_exact
from models.routing.model_6.exact.formulation import build_model
from models.routing.model_6.exact.paid_routes import local_network
from models.routing.model_6.exact.segments import _cost
from models.routing.model_6.exact.work_bounds import (
    _cover, _local_costs, _ordered_cover, service_bound,
)
from tests.routing.test_model6_no_batch import tiny
from tests.routing.test_model6_segment_network import _paths, _replay
from tools.configuration.loader import load_routing_case
from tools.data.build_jakarta import ROOT


def _example(*, trip=0, pool=2, use=2, slots=2, holding=.1):
    base = tiny(objective='total_cost', pool=pool)
    base.fleet.e2_volume_cap = slots
    rates = dict(base.cost_profile.config, e1_work_cost_per_minute=.8, e2_work_cost_per_minute=.6,
                 e1_vehicle_cost_per_cycle=6, e2_vehicle_cost_per_cycle=3,
                 e1_trip_cost=trip, e2_trip_cost=trip, container_pool_cost_per_period=holding)
    orders = [replace(o, min_use_time=use) for o in base.orders]
    return NoBatchInstance(base.network, orders, base.operating_policy, base.options, economic_config=rates)


@pytest.mark.parametrize('params', [{}, {'trip': 100}, {'holding': 90}, {'pool': 1},
                                    {'use': 0}, {'use': 12}, {'slots': 3}])
def test_cost_floor_cannot_cut_off_original_optimum(params):
    p = _example(**params)
    old, new = [solve_exact(p, seed=42, time_limit=10, milp_options={'segment_network': on})
                for on in (False, True)]
    assert old['info']['proven_optimal'] and new['info']['proven_optimal']
    cost = old['info']['objective']
    assert new['info']['objective'] == pytest.approx(cost)
    assert new['info']['native_objective'] == pytest.approx(cost)
    assert not new['info']['mip_start_supplied'] and new['audit']['periodic_replay']['valid']
    bound = new['info']['work_bound']
    assert (bound is None) == (params.get('slots') == 3)
    if bound:
        fixed = sum(p.cost_profile.constant_cost(p.total).values())
        assert fixed + bound['total'] <= cost + 1e-6
    if params.get('trip') or params.get('holding'):
        assert not new['info']['selected_local_routes']
    if params.get('holding'):
        # Screening drops the leading delivery arc. Its orphaned site
        # arcs must not become a new network source.
        assert not new['info']['local_columns'] and new['container_pool_size'] == 1
    if params.get('trip'):
        assert len(new['e2_trips']) == 1
    if params.get('pool') == 1:
        assert not new['info']['local_columns'] and new['container_pool_size'] == 1


def test_ordered_cover_excludes_a_cycle_but_allows_long_same_order_pickup():
    p = _example()
    # Each of two short trips needs the other trip's delivery. Ordinary
    # partitioning would incorrectly price both mixed trips together at 2.
    singles = {1: 4., 2: 4., 4: 4., 8: 4.}
    cyclic = {**singles, 1 | 8: 1., 2 | 4: 1.}
    deadline = perf_counter()+5
    assert _cover(cyclic, 4, deadline) == 2
    assert _ordered_cover(cyclic, {9: 10., 6: 10.}, p.orders, deadline) == 9
    # A long trip can serve both actions of its own order for only 3.
    # The two substitute prices must be discounted even for a single order.
    cheap = {1: 4., 2: 4., 3: 3.}
    assert _ordered_cover(cheap, {3: 3.}, p.orders[:1], deadline) == pytest.approx(3.)


def test_same_trip_prices_use_the_latest_departure_and_minimum_use_time():
    p = _example(use=7)
    prices = _local_costs(p, 'S', p.orders[:1], perf_counter()+3)
    # 2 travel + 2 service + 7 use + 1 prep + 1 unload.
    assert prices[3] == pytest.approx(2*p.distance_cost['e2'] + 13*.6)


def test_fallbacks_and_independent_switches():
    p = _example()
    end = perf_counter()+5
    assert not local_network(p, 0) and service_bound(p, physical_bounds(p), 0) is None
    assert not local_network(p.with_options(e1_max_trips_per_vehicle=1), end)
    assert not local_network(p.with_options(pool_max=1), end)
    for setting in ('paid_routes', 'work_bounds'):
        with pytest.raises(ValueError):
            build_model(p, segment_network=True, **{setting: 1})
    for paid, bound in ((True, False), (False, True), (False, False)):
        _, ctx = build_model(p, segment_network=True, paid_routes=paid, work_bounds=bound)
        assert bool(ctx.get('local_columns')) == paid
        assert bool(ctx.get('work_bound')) == bound
        assert ctx['implicit_e1_load'] == (paid or bound)
    p.fleet.e1_weight_cap = 3
    assert not local_network(p, end)
    _, ctx = build_model(p, segment_network=True)
    assert not ctx['implicit_e1_load']
    assert ctx['work_bound']['total'] > 0


def test_no_column_or_fleet_can_evade_transport_budget():
    p = _example().with_options(transport_budget=0.)
    r = solve_exact(p, seed=42, time_limit=10, milp_options={'segment_network': True})
    assert r['info']['local_columns'] and r['info']['proven_infeasible']
    assert not r['feasible']


@pytest.mark.parametrize('case', [f'CS{i}_050' for i in range(1, 6)])
def test_jakarta_paths_have_no_en_route_wait_and_respect_full_charge(case):
    config, fleet = load_routing_case(ROOT / 'large' / (case+'.csv'), model=6, use_pool_config=False)
    p = load_instance({**config, 'economic_config': str(ROOT / 'economic.json')}, fleet)
    bound = service_bound(p, physical_bounds(p), perf_counter()+15)
    assert bound['separate_tours'] and bound['total'] > 0
    graph = local_network(p, perf_counter()+15)
    assert graph
    for path in _paths(graph):
        _replay(p, path)
        bill = sum(_cost(p, data, v[2]-u[2])[1] for u, v, data in path)
        assert bound['total'] <= bill + 1e-6
        for _, _, segment in path:
            for trip in segment.vans:
                at = home = trip['satellite_id']
                t = trip['departure']
                for event in trip['events']:
                    order = p.order_map[event['order_id']]
                    t += p.travel(at, order.customer)
                    assert event['start'] == t
                    t += order.service_time
                    at = order.customer
                assert trip['return_complete'] == t + p.travel(at, home) + p.operating_policy.e2_return_unload_time
