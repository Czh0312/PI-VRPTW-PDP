"""Proof, time lattice and physical checks for the shared M5 calendar."""
from dataclasses import replace

import gurobipy as gp
import pytest

from models.common.cycle import load_instance
from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.routing.model_5.exact import solve_exact
from models.routing.model_5.exact.calendar_prefix import productive_envelope, time_certificate
from models.routing.model_5.exact.model import build_model
from models.routing.model_5.exact.solution import extract_solution
from tests.routing.test_model5_physical_bounds import instance
from tests.routing.test_productive_batches import productive_fixture
from tools.configuration.loader import load_routing_case


def clock_fixture(counts=(1, 2, 3), end=137, *, grid=None, turnaround=0, cleaning=5):
    source = productive_fixture(5, orders=3)
    policy = replace(source.operating_policy, cycle_end=end, e1_turnaround_time=turnaround,
                     cleaning_duration=cleaning)
    return CalendarCycleInstance(source.network, source.orders, policy,
                                 dict(batch_count_candidates=list(counts),
                                      calendar_decision_grid_seconds=grid),
                                 source.cost_profile.config, model=5)


def assemble(problem):
    return build_model(problem, fleet_paths=True, preprocessing=True, shared_calendar=True)


def compare(problem):
    old, new = [solve_exact(problem, shared_calendar=on, time_limit=15, seed=42)
                for on in (False, True)]
    for result in (old, new):
        i = result['info']
        assert i['complete_count_domain'] and not i['mip_start_supplied']
        assert i['batch_count_candidates'] == list(problem.batch_count_candidates)
        assert set(i['built_batch_counts']).union(i['screened_batch_counts']) == set(problem.batch_count_candidates)
        if i['proven_infeasible']:
            continue
        assert i['proven_optimal'] and result['objective_mode'] == 'cost'
        checked = audit_solution(problem, result)
        assert checked['valid'] and checked['periodic_replay']['valid']
        assert i['best_bound'] == pytest.approx(checked['objective'])
    assert old['info']['status'] == new['info']['status']
    if old['info']['proven_optimal']:
        assert old['info']['objective'] == pytest.approx(new['info']['objective'])
    return new


@pytest.mark.parametrize('variant', ['ordinary', 'late_release', 'multiple_satellites', 'unequal_counts'])
def test_shared_calendar_preserves_small_proofs(variant):
    compare(instance(variant))


@pytest.mark.parametrize('counts,end,grid,turn,clean', [
    ((1, 2, 3), 137, None, 0, 5),
    ((2, 3), 137, None, 3, 0),
    ((1, 3), 138, 120, 2, 3),
    ((1, 2), 137, 60, 0, 1),
    ((1, 2, 3), 132, None, 0, 0),
    ((2,), 137, None, 0, 7),
    ((4, 5), 137, None, 0, 5),
])
def test_clock_groups_optional_suffix_and_empty_domain(counts, end, grid, turn, clean):
    result = compare(clock_fixture(counts, end, grid=grid, turnaround=turn, cleaning=clean))
    if min(counts) > 3:
        assert result['info']['proven_infeasible'] and not result['info']['built_batch_counts']


@pytest.mark.parametrize('k,first_return,possible', [
    (1, 33, True), (1, 33.5, False), (2, 33.5, True), (2, 33+1/3, False),
    (3, 33+1/3, True), (3, 33.5, False),
])
def test_activating_a_count_selects_its_own_lattice(k, first_return, possible):
    problem = clock_fixture()
    model, group = assemble(problem)
    try:
        model.Params.TimeLimit = 10
        model.Params.Seed = 42
        block = group['blocks'][k]
        ctx = block['context']
        assert group['clock_groups'] == {1:[1], 2:[2], 3:[3]}
        model.addConstr(group['selectors'][k] == 1)
        # K=3 is the modelling clock. K=2 permits half-ticks even though
        # these cannot be represented by an integer number of thirds.
        model.addConstr(ctx['variables'].pickup_returns['o0'] == first_return * 3)
        model.optimize()
        assert model.Status == (gp.GRB.OPTIMAL if possible else gp.GRB.INFEASIBLE)
        if possible:
            assert group['batch_count'].X == pytest.approx(k)
            result = extract_solution(block['problem'], model, ctx, {})
            assert result['audit']['valid'] and result['audit']['periodic_replay']['valid']
            assert len(result['batches']) == k
            assert result['info']['objective'] == pytest.approx(model.ObjVal)
    finally:
        model.dispose()


def test_inactive_suffix_cannot_collect_after_last_active_cutoff():
    problem = clock_fixture()
    model, group = assemble(problem)
    try:
        ctx = group['blocks'][1]['context']
        model.Params.TimeLimit = 10
        model.Params.Seed = 42
        model.addConstr(group['selectors'][1] == 1)
        model.addConstr(ctx['cutoffs']['b1'] == 33*3)
        model.addConstr(ctx['variables'].pickup_returns['o0'] == 34*3)
        model.optimize()
        assert model.Status == gp.GRB.INFEASIBLE
    finally:
        model.dispose()


def test_public_medium_solve_still_calls_native_gurobi_once(monkeypatch):
    cfg, fleet = load_routing_case('M01', model=5, use_pool_config=False)
    problem = load_instance(cfg, fleet)
    envelope = productive_envelope(problem)
    assert time_certificate(envelope, 9, problem.operating_policy.cycle_end) is None
    assert time_certificate(envelope, 10, problem.operating_policy.cycle_end)['remaining_batches'] == 1
    optimize = gp.Model.optimize
    calls = []

    def inspect(model, *args, **kwargs):
        assert not args and not kwargs and not model.NumStart
        assert model.getVarByName('batch_count') is not None
        calls.append(model.ModelName)
        # Terminate after model inspection. The contract is independent of machine speed.
        model.Params.TimeLimit = 0
        return optimize(model)

    monkeypatch.setattr(gp.Model, 'optimize', inspect)
    result = solve_exact(problem, time_limit=25, seed=42)
    info = result['info']
    assert len(calls) == 1 and info['complete_count_domain']
    assert info['built_batch_counts'] == list(range(1, 10))
    assert set(info['screened_batch_counts']) == set(range(10, 21))
    assert info['clock_groups'][7] == [7]
    assert info['objective'] is None and not info['proven_infeasible']
    assert info['solver_config']['formulation_options']['shared_calendar']


def unpaid_fixture(*, grid=None, turnaround=0, volume=3):
    source = clock_fixture(end=137, grid=grid, turnaround=turnaround)
    rates = dict(source.cost_profile.config, e1_work_cost_per_minute=0,
                 e2_work_cost_per_minute=0, e1_vehicle_cost_per_cycle=0)
    source.fleet.e1_count = 2
    source.fleet.e1_volume_cap = volume
    return CalendarCycleInstance(source.network, source.orders, source.operating_policy,
                                 dict(batch_count_candidates=[1, 2, 3],
                                      calendar_decision_grid_seconds=grid),
                                 rates, model=5)


@pytest.mark.parametrize('grid,turnaround,volume', [
    (None, 0, 3), (60, 0, 1), (None, 3, 2), (60, 1, 0.5),
])
def test_unpaid_times_preserve_cost_capacity_and_grid(grid, turnaround, volume):
    compare(unpaid_fixture(grid=grid, turnaround=turnaround, volume=volume))


@pytest.mark.parametrize('second,possible', [(33.625, True), (33.375, False)])
def test_unpaid_time_projection_preserves_cutoff_partition(second, possible):
    problem = unpaid_fixture()
    model, group = assemble(problem)
    try:
        model.Params.TimeLimit = 10
        model.Params.Seed = 42
        block = group['blocks'][2]
        ctx = block['context']
        assert ctx['round_times']
        model.addConstr(group['selectors'][2] == 1)
        model.addConstr(ctx['cutoffs']['b1'] == 33.125*3)
        model.addConstr(ctx['batch_starts']['b2'] == 66.125*3)
        model.addConstr(ctx['cutoffs']['b2'] == 99.125*3)
        for i, t in enumerate((33.125, second, 80.125)):
            model.addConstr(ctx['variables'].pickup_returns[f'o{i}'] == t*3)
        model.optimize()
        # The selected K=2 needs a full half-tick strictly after the cutoff.
        # A quarter-tick cannot fall in either return bin.
        assert model.Status == (gp.GRB.OPTIMAL if possible else gp.GRB.INFEASIBLE)
        if possible:
            result = extract_solution(block['problem'], model, ctx, {})
            assert result['audit']['valid'] and result['audit']['periodic_replay']['valid']
            assert result['batch_cutoffs'] == {'b1': 66, 'b2': 198}
            assert [e['quantity'] for e in result['cutoff_snapshots']] == [1, 2]
            assert result['info']['objective'] == pytest.approx(model.ObjVal)
    finally:
        model.dispose()


def test_invalid_combinations_are_rejected():
    problem = clock_fixture()
    for options in ({'fleet_paths': False}, {'preprocessing': False}):
        with pytest.raises(ValueError, match='shared_calendar'):
            solve_exact(problem, shared_calendar=True, **options)
    with pytest.raises(ValueError, match='shared_calendar'):
        solve_exact(problem, shared_calendar='yes')
    with pytest.raises(ValueError, match='shared_calendar'):
        build_model(problem, batch_count=1, shared_calendar=True)
