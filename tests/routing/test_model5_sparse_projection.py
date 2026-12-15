"""Regression checks for the sparse M5 path and stock formulations."""
from dataclasses import replace
from fractions import Fraction
from itertools import combinations
from math import nextafter
from types import SimpleNamespace

import gurobipy as gp
import pytest

from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.routing.model_5.exact import solve_exact
from models.routing.model_5.exact.model import build_model
from models.routing.model_5.exact.solver import _root_presolve
from models.routing.model_5.exact.transport_bounds import _stock_bands, _stock_knots
from tests.routing.test_model5_fleet_paths import compare, forced_trips
from tests.routing.test_model5_transport_bounds import separated
from tests.routing.test_productive_batches import productive_fixture


def envelope(curve, points, stock):
    # Independent minimum over every two-point mixture at a fixed stock.
    values = [Fraction(curve[stock])] if stock in points else []
    for a, b in combinations(points, 2):
        if a <= stock <= b:
            values.append(((b-stock)*Fraction(curve[a]) + (stock-a)*Fraction(curve[b]))/(b-a))
    return min(values)


@pytest.mark.parametrize('costs', [
    [13], [9, 6], [10, 8, 6, 4], [15, 14, 6, 6, 5, 2, 1],
    [3., nextafter(2., 0.), 1.], [3., nextafter(2., 3.), 1.],
])
def test_pruning_keeps_exact_truck_envelope(costs):
    curve = dict(enumerate(costs, 17))
    knots = _stock_knots(curve, sorted(curve))
    assert knots[0] == min(curve) and knots[-1] == max(curve)
    for n in curve:
        assert envelope(curve, knots, n) == envelope(curve, sorted(curve), n)


def test_peak_separation_is_local_to_one_band():
    curve = {n: 50-n for n in range(17, 22)}
    groups = [[SimpleNamespace(count=q)] for q in [16, 17, 17]]
    assert _stock_bands(curve, groups, 50) == [[17], [18, 21]]
    assert _stock_bands(curve, groups, 49) == [[17, 18], [19, 21]]
    assert _stock_bands(curve, [], 80) == [[17, 21]]
    assert _stock_bands({17: 33}, groups, 50) == [[17]]
    assert _stock_bands({18: 32, 19: 31, 20: 30}, groups, 80) == [[18, 19], [20]]


@pytest.mark.parametrize('closed', [False, True])
def test_zero_time_precedence_cycle(closed):
    # With one batch there is no separate first-batch return requirement.
    p = productive_fixture(5, count=1)
    model, ctx = build_model(p, batch_count=1, compact_e2=True, fleet_paths=True)
    try:
        # D0 precedes P0 and D1 precedes P1 even on different vehicles.
        # P0 -> D1 is possible. Adding P1 -> D0 closes a causal cycle.
        arcs = ctx['e2_paths']['S']['direct']
        arcs[1, 2].LB = 1
        if closed:
            arcs[3, 0].LB = 1
        model.Params.DualReductions = 0
        model.Params.Threads = 1
        model.Params.Seed = 42
        model.optimize()
        assert model.Status == (gp.GRB.INFEASIBLE if closed else gp.GRB.OPTIMAL)
    finally:
        model.dispose()


@pytest.mark.parametrize('limit', [2, 3])
def test_trip_cap_is_per_vehicle_even_if_fleet_has_spare_trips(limit):
    base = productive_fixture(5, orders=4)
    p = CalendarCycleInstance(base.network, base.orders,
                              replace(base.operating_policy, e2_max_trips_per_vehicle=limit),
                              dict(batch_count_candidates=[2]), base.cost_profile.config, model=5)
    model, ctx = build_model(p, batch_count=2, compact_e2=True, fleet_paths=True)
    try:
        data = ctx['e2_paths']['S']
        for i in range(0, 8, 2):
            data['direct'][i, i+1].LB = 1
        for i in (1, 3):
            data['turns'][i, i+1].LB = 1
        model.addConstr(data['vehicles'] == 2)
        model.Params.DualReductions = 0
        model.Params.Threads = 1
        model.Params.Seed = 42
        model.optimize()
        assert model.Status == (gp.GRB.INFEASIBLE if limit == 2 else gp.GRB.OPTIMAL)
    finally:
        model.dispose()


@pytest.mark.parametrize('weight,volume', [(0, 1), (1, 0), (0, 0)])
def test_zero_capacity_coefficients_match_vehicle_slots(weight, volume):
    p = forced_trips()
    p.network.fleet.container_weight = weight
    p.network.fleet.container_volume = volume
    if weight == volume == 0:
        with pytest.raises(ValueError, match='positive weight or volume'):
            solve_exact(p, time_limit=10, seed=42)
    else:
        compare(p)


def test_auto_presolve_requires_short_warm_run_and_two_bands():
    def select(n=50, limit=60, warm=True, windows=3, bands=2, forced=None):
        return _root_presolve(forced, n, limit, dict(windows=windows, bands=range(bands)),
                              dict(supplied=warm))

    assert select() == select(100) == 0
    for default in [select(49), select(101), select(limit=61), select(warm=False),
                    select(windows=2), select(bands=1), select(forced=-1)]:
        assert default == -1
    assert select(forced=2) == 2


@pytest.mark.parametrize('param', [True, 'auto', 3, -2, 0.0])
def test_invalid_presolve(param):
    with pytest.raises(ValueError, match='gurobi_presolve'):
        solve_exact(separated(), shared_calendar=True, gurobi_presolve=param)
    with pytest.raises(ValueError, match='shared_calendar'):
        solve_exact(separated(), shared_calendar=False, gurobi_presolve=0)


@pytest.mark.parametrize('param', [-1, 0, 1, 2])
def test_presolve_applies_to_one_native_solve(monkeypatch, param):
    p = separated()
    original = gp.Model.optimize
    calls = []

    def observe(model, *args, **kwargs):
        calls.append(model.Params.Presolve)
        return original(model, *args, **kwargs)

    monkeypatch.setattr(gp.Model, 'optimize', observe)
    result = solve_exact(p, time_limit=15, seed=42, shared_calendar=True, routing_cuts=True,
                         stock_timing=True, calendar_start=False, transport_bounds=True,
                         gurobi_presolve=param)
    assert calls == [param]
    info = result['info']
    assert info['solver_config']['gurobi_presolve'] == ('default' if param == -1 else param)
    assert info['proven_optimal'] and not info['mip_start_supplied']
    assert audit_solution(p, result)['periodic_replay']['valid']
