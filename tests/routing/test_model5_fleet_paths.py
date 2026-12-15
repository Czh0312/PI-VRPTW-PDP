"""Independent equivalence and physical checks for the M5 E2 path formulation."""
from dataclasses import replace
import math

import pytest

from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.routing.model_5.exact import solve_exact
from tests.routing.calendar_fixtures import joint_fixture
from tests.routing.test_model5_physical_bounds import instance


def compare(problem, feasible=True):
    original = solve_exact(problem, time_limit=15, seed=42, fleet_paths=False)
    result = solve_exact(problem, time_limit=15, seed=42)
    for expected, r in ((False, original), (True, result)):
        i = r['info']
        options = i['solver_config']['formulation_options']
        assert options['fleet_paths'] is expected
        assert not i['mip_start_supplied'] and i['complete_count_domain']
        if not feasible:
            assert i['proven_infeasible'] and not i['proven_optimal'], i
            continue
        assert i['proven_optimal'] and r['objective_mode'] == 'cost', i
        check = audit_solution(problem, r)
        assert check['valid'] and check['periodic_replay']['valid']
        assert i['best_bound'] == pytest.approx(check['objective'])
        assert i['objective'] == pytest.approx(sum(r['cost_components'].values()))
    if feasible:
        assert original['info']['objective'] == pytest.approx(result['info']['objective'])
    return result


@pytest.mark.parametrize('variant', ['ordinary','late_release','multiple_satellites','unequal_counts'])
def test_paths_agree_with_vehicle_slots(variant):
    compare(instance(variant))


def forced_trips(vehicles=1, limit=2, *, staggered=False, weight_only=False, simultaneous=False):
    source = joint_fixture(one_batch=True)
    fleet = source.network.fleet
    fleet.e2_per_sat_count = vehicles
    fleet.e2_weight_cap = 2 if weight_only else 100
    fleet.container_volume = 0 if weight_only else 1
    fleet.e2_volume_cap = 100 if weight_only else 1
    first, second = source.orders
    order1 = replace(first, delivery_window=(15,15), pickup_window=(70,70) if staggered else (20,20))
    order2 = replace(second, delivery_window=(15,15) if simultaneous else (40,40),
                     pickup_window=(20,20) if simultaneous else (45,45))
    policy = replace(source.operating_policy, e2_max_trips_per_vehicle=limit,
                     e2_dispatch_prep_time=2, e2_return_unload_time=1, e2_turnaround_time=3)
    return CalendarCycleInstance(source.network, [order1,order2], policy,
                                 dict(batch_count_candidates=[1]), source.cost_profile.config, model=5)


@pytest.mark.parametrize('vehicles,limit,staggered,simultaneous,expected', [
    (1, 1, False, False, None),
    (1, 2, False, False, (1, 2)),
    (2, 1, False, False, (2, 2)),
    (1, 2, True,  False, None),
    (1, 3, True,  False, (1, 3)),
    (1, 2, False, True, None),
    (2, 1, False, True, (2, 2)),
])
def test_trip_limits_preparation_and_return_costs(vehicles, limit, staggered, simultaneous, expected):
    p = forced_trips(vehicles, limit, staggered=staggered, simultaneous=simultaneous)
    r = compare(p, expected is not None)
    if expected is None:
        return
    trips = r['e2_trips']
    assert (len({t['vehicle_id'] for t in trips}), len(trips)) == expected
    assert r['cost_components']['e2_vehicles'] == 5*expected[0]
    assert r['cost_components']['e2_trips'] == expected[1]
    starts, paid = {}, 0.
    for t in sorted(trips, key=lambda v:(v['vehicle_id'], v['trip_index'])):
        v = t['vehicle_id']
        loaded = any(e['kind'] == 'd' for e in t['events'])
        start = t['departure'] - (2 if loaded else 0)
        assert starts.get(v, 0) <= start
        starts[v] = t['return_complete'] + 3
        paid += t['return_complete'] - start
    assert math.isclose(r['cost_components']['e2_work'], .1*paid, abs_tol=1e-6)


def test_zero_volume_weight_only_still_requires_two_trips():
    r = compare(forced_trips(weight_only=True))
    assert len(r['e2_trips']) == 2


@pytest.mark.parametrize('paths', [True, False])
def test_returns_exactly_at_and_one_tick_after_the_cutoff(paths):
    from gurobipy import GRB
    from models.routing.model_5.exact.model import build_model
    from tests.routing.test_productive_batches import productive_fixture

    problem = productive_fixture(5, orders=3)
    model, ctx = build_model(problem, batch_count=2, compact_e2=True, fleet_paths=paths)
    try:
        model.Params.TimeLimit = 10
        model.Params.Seed = 42
        model.addConstr(ctx['cutoffs']['b1'] == 33)
        model.addConstr(ctx['batch_starts']['b2'] == 66)
        model.addConstr(ctx['cutoffs']['b2'] == 99)
        for i, tick in enumerate((33, 34, 80)):
            model.addConstr(ctx['variables'].pickup_returns[f'o{i}'] == tick)
        model.optimize()
        assert model.Status == GRB.OPTIMAL
        quantities = ctx['variables'].expected_returns
        assert [quantities['S', b].getValue() for b in ('b1', 'b2')] == pytest.approx([1, 2])
        assert ctx['pool'].X == pytest.approx(2)
    finally:
        model.dispose()


def test_explicit_compact_formulation_keeps_vehicle_slot_diagnostic():
    result = solve_exact(instance('ordinary'), time_limit=10, milp_options={'formulation': 'compact'})
    assert not result['info']['solver_config']['formulation_options']['fleet_paths']
    with pytest.raises(ValueError, match='fleet_paths'):
        solve_exact(instance('ordinary'), fleet_paths='yes')
