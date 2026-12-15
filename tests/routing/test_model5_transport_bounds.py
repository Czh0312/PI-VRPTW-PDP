"""Stock-dependent transport bounds never choose a calendar or a route."""
from dataclasses import replace
from itertools import permutations, product
from types import SimpleNamespace

import gurobipy as gp
import pytest

from models.common.cycle import load_instance
from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.routing.model_5.exact import solve_exact
from models.routing.model_5.exact.calendar_prefix import productive_envelope
from models.routing.model_5.exact.model import build_model
from models.routing.model_5.exact.transport_bounds import (
    _components, _joint_visits, _pair_limit, _truck_curve, _windows)
from tests.routing.test_model5_physical_bounds import instance
from tests.routing.test_productive_batches import productive_fixture
from tools.configuration.loader import load_routing_case


def separated(n=3, counts=None, two_sites=False):
    base = productive_fixture(5, count=2, orders=n, two_sites=two_sites)
    orders = [replace(o, delivery_window=(35*i, 35*i+5), pickup_window=(35*i+12, 35*i+18),
                      service_time=1, min_use_time=2) for i, o in enumerate(base.orders)]
    return CalendarCycleInstance(base.network, orders, replace(base.operating_policy, cleaning_duration=6),
                                 dict(batch_count_candidates=counts or list(range(1, n+1))),
                                 base.cost_profile.config, model=5)


def build(p, enabled):
    return build_model(p, shared_calendar=True, preprocessing=True, fleet_paths=True,
                       routing_cuts=True, stock_timing=True, transport_bounds=enabled)


def test_asymmetric_nonmetric_distance_layers_are_lower_bounds_for_both_legs():
    matrix = [[0, 17, 5, 9], [9, 0, 1, 6], [8, 2, 0, 8], [3, 6, 15, 0]]
    p = SimpleNamespace(depot=0, satellites=[1, 2, 3], distance=lambda i, j: matrix[i][j])
    layers = list(_components(p))
    for size in range(1, 4):
        for seq in permutations(p.satellites, size):
            paid = sum(w for w, parts in layers for part in parts if set(seq).intersection(part))
            legs = list(zip((0,)+seq, seq))
            assert paid <= sum(matrix[i][j] for i, j in legs)
            assert paid <= sum(matrix[j][i] for i, j in legs)


def test_shared_slack_charges_advanced_loads_and_delayed_pickups_once():
    # Enumerate 1296 complete physical histories of three peaks at two sites.
    # For each order choose any earlier load and any later return.
    sites = ('A', 'B')
    groups = [[SimpleNamespace(satellite=s, count=q) for s, q in zip(sites, amounts)]
              for amounts in [(1, 2), (2, 1), (1, 1)]]
    rows = [(g, o) for g, group in enumerate(groups) for o in group]
    choices = [list(product(range(g+1), range(g, 3))) for g, _ in rows]
    for history in product(*choices):
        peak = max(sum(o.count for (_, o), (a, b) in zip(rows, history) if a <= g <= b)
                   for g in range(3))
        for parts in [[('A',), ('B',)], [('A', 'B')], [('B',)]]:
            actual = sum(len({span[k] for (_, o), span in zip(rows, history)
                              if o.satellite in part}) for part in parts for k in [0, 1])
            assert _joint_visits(groups, parts, peak) <= actual


def test_witness_equality_does_not_impose_strict_order():
    problem = separated()
    env = productive_envelope(problem)
    assert len(_windows(problem, env)) == 3
    env['satellite']['o0'] = env['latest']['o0']
    assert not _windows(problem, env)


@pytest.mark.parametrize('span,expected', [(1, 0), (2, 1), (4, 1), (5, 2), (8, 3)])
def test_one_segment_waits_and_last_delivery_deadline(span, expected):
    p = separated()
    group = [replace(o, delivery_window=(0, span), pickup_window=(0, 35)) for o in p.orders]
    assert _pair_limit(p, group) == expected


@pytest.mark.parametrize('count,capacity,edges', [
    (1, 2, [(0, 1), (1, 2), (2, 3)]),   # through trip with both types of box
    (2, 1, [(0, 3)]),                     # delivery then a later pickup, no boxes in transit
])
def test_cross_window_arcs_can_remain_in_the_actual_solution(count, capacity, edges):
    p = separated(2, [count])
    for enabled in (False, True):
        model, meta = build(p, enabled)
        try:
            model.Params.Seed = 42
            model.Params.TimeLimit = 15
            if enabled:
                assert meta['transport_bounds']['windows'] == 2
            ctx = meta['blocks'][count]['context']
            model.addConstr(ctx['pool'] == capacity)
            for edge in edges:
                model.addConstr(ctx['e2_paths']['S']['direct'][edge] == 1)
            model.optimize()
            assert model.Status == gp.GRB.OPTIMAL
        finally:
            model.dispose()


@pytest.mark.parametrize('factory', [
    lambda: instance('ordinary'), lambda: instance('late_release'),
    lambda: instance('unequal_counts'), lambda: instance('multiple_satellites'),
    separated, lambda: separated(two_sites=True), lambda: separated(3, [1])])
def test_original_optima_and_replay_are_preserved(factory):
    p = factory()
    costs = []
    for enabled in (False, True):
        sol = solve_exact(p, time_limit=15, seed=42, shared_calendar=True,
                          calendar_start=False, stock_timing=True, transport_bounds=enabled)
        info = sol['info']
        assert info['proven_optimal'] and info['complete_count_domain']
        assert info['solver_config']['formulation_options']['transport_bounds'] is enabled
        assert sol['objective_mode'] == 'cost' and audit_solution(p, sol)['periodic_replay']['valid']
        assert not info['mip_start_supplied']
        costs.append(info['objective'])
    assert costs[0] == pytest.approx(costs[1])


def test_one_native_optimization_no_new_integer_variables(monkeypatch):
    p = separated()
    m, _ = build(p, False)
    try:
        previous = m.NumIntVars
    finally:
        m.dispose()
    original = gp.Model.optimize
    calls = []

    def observe(model, *args, **kwargs):
        assert not args and not kwargs
        assert model.NumIntVars == previous
        assert model.getConstrByName('van_joint') is not None
        assert model.getConstrByName('truck_joint') is not None
        calls.append(model.NumStart)
        return original(model)

    monkeypatch.setattr(gp.Model, 'optimize', observe)
    sol = solve_exact(p, shared_calendar=True, routing_cuts=True, stock_timing=True,
                      calendar_start=True, transport_bounds=True, seed=42, time_limit=15)
    assert sol['info']['proven_optimal'] and len(calls) == 1
    assert sol['info']['transport_bounds']['bands'] == [(1, 2), (3, 3)]


@pytest.mark.parametrize('case,floor,expected', [('L03', 17, 739.4893744), ('L04', 13, 632.4628576)])
def test_truck_distance_at_stock_floor_from_inputs(case, floor, expected):
    cfg, fleet = load_routing_case(case, model=5, use_pool_config=False)
    problem = load_instance(cfg, fleet)
    env = productive_envelope(problem)
    groups = _windows(problem, env)
    curve = _truck_curve(problem, env, floor, problem.total, None, groups)
    assert curve[floor] == pytest.approx(expected)
    assert all(curve[n] >= curve[n+1]-1e-8 for n in range(floor, problem.total))


@pytest.mark.parametrize('start,forced,expected', [
    (False, None, False), (False, True, True), (True, False, False), (True, None, None)])
def test_cold_start_keeps_prior_formulation_unless_explicit(monkeypatch, start, forced, expected):
    cfg, fleet = load_routing_case('L04', model=5, use_pool_config=False)
    problem = load_instance(cfg, fleet)
    from models.routing.model_5.exact import calendar_prefix

    class Checked(Exception):
        pass

    def capture(*args, **settings):
        assert settings['transport_bounds'] is expected
        raise Checked

    monkeypatch.setattr(calendar_prefix, 'build_shared_calendar', capture)
    with pytest.raises(Checked):
        solve_exact(problem, calendar_start=start, transport_bounds=forced)


@pytest.mark.parametrize('option', [True, 1, 'auto'])
def test_invalid_or_incompatible_transport_switch(option):
    with pytest.raises(ValueError, match='transport_bounds'):
        solve_exact(separated(), shared_calendar=False, transport_bounds=option)
    with pytest.raises(ValueError, match='transport_bounds'):
        build_model(separated(), transport_bounds=option)
