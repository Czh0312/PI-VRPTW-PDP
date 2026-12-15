"""Inventory deadlines and a nonbinding MIP start for the shared M5 model."""
from dataclasses import replace

import gurobipy as gp
import pytest

from models.common.cycle import load_instance
from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.routing.model_5.exact import solve_exact
from models.routing.model_5.exact.calendar_prefix import productive_envelope
from models.routing.model_5.exact.model import build_model
from models.routing.model_5.exact.parameters import resolve_calendar_options, resolve_routing_cuts
from models.routing.model_5.exact.stock_timing import _thresholds
from tests.routing.test_model5_decision_grid import gridded
from tests.routing.test_model5_physical_bounds import instance
from tests.routing.test_model5_routing_bounds import spaced_orders
from tests.routing.test_model5_shared_calendar import clock_fixture, unpaid_fixture
from tests.routing.test_productive_batches import productive_fixture
from tools.configuration.loader import load_routing_case


def two_loads(due=25, wash=5):
    base = productive_fixture(5, count=2)
    orders = [replace(base.orders[0], delivery_window=(0, 10), pickup_window=(12, 16)),
              replace(base.orders[1], delivery_window=(16, due), pickup_window=(31, 36))]
    return CalendarCycleInstance(base.network, orders, replace(base.operating_policy, cleaning_duration=wash),
                                 dict(batch_count_candidates=[2]), base.cost_profile.config, model=5)


def assembled(problem, enhanced=True):
    return build_model(problem, preprocessing=True, fleet_paths=True, shared_calendar=True,
                       routing_cuts=False, stock_timing=enhanced)


@pytest.mark.parametrize('deadline,prior', [(16, 2), (17, 1), (18, 1)])
def test_an_order_due_exactly_at_wash_can_use_the_clean_box(deadline, prior):
    p = two_loads(deadline)
    events, loaded, _, clean = _thresholds(p, productive_envelope(p))
    # With both deadlines before tick 17, the two clean events imply
    # identical prerequisites and can share the earlier optimistic bound.
    assert clean[17] == (['o0', 'o1'] if deadline == 16 else ['o0'])
    assert sum(len(loaded[i]) for i in range(events[17])) == prior


@pytest.mark.parametrize('cutoff,pool,possible', [(15, 1, True), (16, 1, False), (16, 2, True)])
def test_wash_exactly_on_time_one_tick_late_and_no_reuse(cutoff, pool, possible):
    for enabled in (False, True):
        m, group = assembled(two_loads(), enabled)
        try:
            ctx = group['blocks'][2]['context']
            m.Params.Seed = 42
            m.Params.TimeLimit = 10
            m.addConstr(ctx['cutoffs']['b1'] == cutoff)
            m.addConstr(ctx['batch_starts']['b2'] == 20)
            m.addConstr(ctx['pool'] == pool)
            m.optimize()
            assert m.Status == (gp.GRB.OPTIMAL if possible else gp.GRB.INFEASIBLE)
        finally:
            m.dispose()


def test_uncollected_boxes_may_cross_a_batch_when_stock_is_sufficient():
    # o0 and o1 both load in b1. Only o0 returns in b1. Its box must
    # cover the new load in b2 while o1 is still with its customer.
    base = productive_fixture(5, count=2, orders=3)
    orders = [replace(o, delivery_window=d, pickup_window=p) for o, d, p in zip(
        base.orders, [(0, 5), (0, 5), (20, 25)], [(12, 15), (35, 40), (32, 40)])]
    problem = CalendarCycleInstance(base.network, orders, base.operating_policy,
                                    dict(batch_count_candidates=[2], pool_max=2),
                                    base.cost_profile.config, model=5)
    m, group = assembled(problem)
    try:
        ctx = group['blocks'][2]['context']
        m.addConstr(ctx['cutoffs']['b1'] == 15)
        m.addConstr(ctx['batch_starts']['b2'] == 20)
        m.Params.Seed = 42
        m.Params.TimeLimit = 10
        m.optimize()
        assert m.Status == gp.GRB.OPTIMAL
        assert ctx['pool'].X == pytest.approx(2)
        h = ctx['variables'].calendar['recovered']
        assert h['o1', 'b1'].X == pytest.approx(0) and h['o1', 'b2'].X == pytest.approx(1)
    finally:
        m.dispose()


def test_partial_start_rescales_an_initial_two_batch_plan_to_three_batch_clock():
    source = clock_fixture(counts=(1, 2, 3), end=137)
    orders = [replace(o, delivery_window=d, pickup_window=p) for o, d, p in zip(
        source.orders, [(0, 5), (3, 32), (60, 65)], [(12, 16), (22, 39), (80, 90)])]
    p = CalendarCycleInstance(source.network, orders, source.operating_policy,
                              dict(batch_count_candidates=[1, 2, 3]), source.cost_profile.config, model=5)
    sol = solve_exact(p, shared_calendar=True, stock_timing=True, calendar_start=True,
                      time_limit=12, seed=42)
    assert sol['info']['clock_groups'] == {1: [1], 2: [2], 3: [3]}
    assert sol['info']['calendar_start']['count'] == 2
    assert sol['info']['mip_start_supplied'] and sol['info']['proven_optimal']
    assert audit_solution(p, sol)['periodic_replay']['valid']


def test_new_linear_rows_exclude_credit_after_a_late_cutoff_in_relaxation():
    # Both integer models disallow this plan. The old indicator-only wash
    # test disappears in the raw LP. The new shortage link survives.
    for enabled in (False, True):
        m, group = assembled(two_loads(), enabled)
        relaxed = None
        try:
            ctx = group['blocks'][2]['context']
            m.addConstr(ctx['cutoffs']['b1'] == 19)
            m.addConstr(ctx['batch_starts']['b2'] == 20)
            m.addConstr(ctx['pool'] == 1)
            m.update()
            relaxed = m.relax()
            relaxed.Params.Seed = 42
            relaxed.Params.TimeLimit = 10
            relaxed.optimize()
            assert relaxed.Status == (gp.GRB.INFEASIBLE if enabled else gp.GRB.OPTIMAL)
        finally:
            if relaxed is not None:
                relaxed.dispose()
            m.dispose()


@pytest.mark.parametrize('factory', [
    lambda: instance('multiple_satellites'), lambda: instance('unequal_counts'),
    lambda: clock_fixture(counts=(1, 3), end=137), lambda: unpaid_fixture(turnaround=3),
    lambda: unpaid_fixture(volume=0.5), lambda: clock_fixture(cleaning=0),
    lambda: gridded(2), lambda: two_loads(17), spaced_orders])
def test_inventory_links_preserve_optimum_or_infeasibility(factory):
    p = factory()
    old, new = [solve_exact(p, time_limit=15, seed=42, shared_calendar=True, routing_cuts=True,
                            stock_timing=enabled, calendar_start=False) for enabled in (False, True)]
    for result in old, new:
        info = result['info']
        assert not info['mip_start_supplied'] and info['complete_count_domain']
        if not info['proven_infeasible']:
            assert info['proven_optimal'] and audit_solution(p, result)['periodic_replay']['valid']
            assert info['best_bound'] == pytest.approx(info['objective'])
    assert old['info']['status'] == new['info']['status']
    assert old['info']['objective'] == pytest.approx(new['info']['objective'])


def test_nonbinding_calendar_start_single_gurobi_call(monkeypatch):
    p = spaced_orders()
    cold = solve_exact(p, time_limit=12, shared_calendar=True, stock_timing=True, calendar_start=False)
    optimize = gp.Model.optimize
    calls = []

    def observe(m, *args, **kwargs):
        assert not args and not kwargs
        assert m.NumStart == 1
        assert m.getVarByName('container_pool').Start >= 1
        assert set(cold['info']['built_batch_counts']) == {1, 2, 3}
        assert all(m.getVarByName(f'prefix_count[{k}]').UB == 1 for k in (1, 2, 3))
        calls.append((m.NumVars, m.NumConstrs + m.NumGenConstrs))
        return optimize(m)

    monkeypatch.setattr(gp.Model, 'optimize', observe)
    warm = solve_exact(p, shared_calendar=True, time_limit=12, stock_timing=True, calendar_start=True)
    info = warm['info']
    assert calls == [(cold['info']['variables'], cold['info']['constraints'])]
    assert info['mip_start_supplied'] and info['solver_config']['mip_start']
    assert info['calendar_start']['audited'] and info['calendar_start']['count'] == 3
    assert info['proven_optimal'] and info['objective'] == pytest.approx(cold['info']['objective'])
    assert info['objective'] <= info['calendar_start']['objective'] + 1e-6
    assert audit_solution(p, warm)['periodic_replay']['valid']


def test_incompatible_wave_count_uses_cold_model_without_a_false_incumbent():
    # Delivery windows overlap but the only allowed calendar has two batches.
    p = productive_fixture(5, count=2)
    r = solve_exact(p, shared_calendar=True, stock_timing=True, calendar_start=True, time_limit=12)
    assert not r['info']['mip_start_supplied']
    assert not r['info']['solver_config']['mip_start']
    assert not r['info']['calendar_start']['supplied']
    assert r['info']['proven_optimal'] and r['cycle_batch_count'] == 2


def test_timeout_does_not_publish_the_proposal(monkeypatch):
    def no_time(m, *args, **kwargs):
        assert m.NumStart == 1
        m.Params.TimeLimit = 0
        return optimize(m)
    optimize = gp.Model.optimize
    monkeypatch.setattr(gp.Model, 'optimize', no_time)
    result = solve_exact(spaced_orders(), shared_calendar=True, calendar_start=True, time_limit=12)
    info = result['info']
    assert info['mip_start_supplied'] and info['calendar_start']['objective'] > 0
    if not info['sol_count']:
        assert info['objective'] is None and info['mip_gap'] is None
    assert not info['proven_optimal']


@pytest.mark.parametrize('case,expected', [
    ('M01', False), ('L01', True), ('L02', False), ('L03', True), ('L04', True)])
def test_large_calendar_defaults_and_explicit_cold_option(case, expected):
    cfg, fleet = load_routing_case(case, model=5, use_pool_config=False)
    problem = load_instance(cfg, fleet)
    cuts = resolve_routing_cuts(problem, None, True, 'physical_time')
    assert resolve_calendar_options(problem, True, cuts, None, None) == (expected, expected)
    assert resolve_calendar_options(problem, True, cuts, True, False) == (True, False)
    assert resolve_calendar_options(problem, True, False, None, None) == (False, False)


@pytest.mark.parametrize('kwargs', [
    dict(stock_timing=True), dict(calendar_start=True), dict(stock_timing='on'), dict(calendar_start=1)])
def test_invalid_calendar_options(kwargs):
    with pytest.raises(ValueError):
        solve_exact(spaced_orders(), shared_calendar=False, **kwargs)


def test_service_cold_choice_is_local_to_m5_exact(monkeypatch):
    from models.routing.model_5 import exact
    from models.routing.service import solve_routing

    p = spaced_orders()
    monkeypatch.setattr(exact, 'solve_exact', lambda instance, **kw: kw)
    opts = solve_routing(model=5, method='exact', problem=p, m5_calendar_start=False)
    assert opts['calendar_start'] is False
    assert 'calendar_start' not in solve_routing(model=5, method='exact', problem=p)
    with pytest.raises(ValueError, match='m5_calendar_start'):
        solve_routing(model=5, method='alns', problem=p, m5_calendar_start=True)
    with pytest.raises(ValueError, match='m5_calendar_start'):
        solve_routing(model=3, method='exact', problem=p, m5_calendar_start=False)


def test_cold_cli_switch(monkeypatch):
    from cli import route, multibatch
    monkeypatch.setattr(route, 'load_config', lambda *a, **kw: (
        dict(model=5, solver='exact'), dict(operating_policy=dict(policy_version='multi_batch_cutoff_v1'))))
    monkeypatch.setattr(route, 'apply_pool_config', lambda config, fleet, path: (config, fleet))
    monkeypatch.setattr(multibatch, 'run_case', lambda config, fleet, **kw: config)
    config = route.main(['--model', '5', '--solver', 'exact', '--m5-cold-start'])
    assert config['m5_calendar_start'] is False
    with pytest.raises(ValueError, match='requires M5'):
        route.main(['--model', '4', '--solver', 'exact', '--m5-cold-start'])


def test_formal_benchmark_explicitly_keeps_m5_cold(tmp_path, monkeypatch):
    from experiments.runs import run_current_benchmark as runner

    def capture(config, fleet, **kwargs):
        assert config['m5_calendar_start'] is False
        return dict(info=dict(status='CHECKED'))

    monkeypatch.setattr(runner, 'run_case', capture)
    monkeypatch.setattr(runner, 'project_source_files', lambda: [])
    monkeypatch.setattr(runner, 'git_provenance', lambda: {})
    rows = runner.main(['--models', '5', '--cases', 'L03', '--solver', 'exact', '--seconds', '5',
                        '--output', str(tmp_path)])
    assert rows[0]['status'] == 'CHECKED'
