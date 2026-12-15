"""M5 stock and capacity inequalities, with and without native user cuts."""
from dataclasses import replace
from itertools import combinations, product

import gurobipy as gp
import pytest

from models.common.cycle import load_instance
from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.routing.model_5.exact import solve_exact
from models.routing.model_5.exact.model import build_model
from models.routing.model_5.exact.parameters import resolve_routing_cuts
from models.routing.model_5.exact.routing_bounds import (
    Window, _required_trips, _supports, _thresholds, _visits)
from tests.routing.test_model5_physical_bounds import instance
from tests.routing.test_productive_batches import productive_fixture
from tools.configuration.loader import load_routing_case


def test_shared_stock_can_force_extra_visits_at_another_site():
    rows = [Window('A', 2, 10, 12, 17), Window('B', 1, 8, 11, 20),
            Window('A', 2, 20, 21, 25), Window('B', 1, 20, 23, 28),
            Window('A', 3, 30, 32, 37)]
    table = _thresholds(rows, ('A',))
    assert _visits(table, 3) == (3, 3)
    assert _visits(table, 9) == (1, 1)
    # A box already clean at a deadline is available at that load.
    assert _visits(_thresholds([Window('A', 1, 10, 15, 20),
                                Window('A', 1, 20, 25, 30)], ('A',)), 1) == (2, 2)


def test_support_lines_hold_for_all_stocks_including_a_fixed_cap():
    points = [(3, 4), (4, 4), (5, 2), (6, 2), (7, 2), (8, 1)]
    lines = list(_supports(points))
    assert len(lines) == 2
    for n, visits in points + [(9, 1), (100, 1)]:
        assert all(w*visits+d*n >= w*k+d*a for a, k, w, d in lines)
    assert list(_supports([(3, 4)])) == [(3, 4, 1, 0)]


def test_bounds_against_explicit_box_histories():
    # Independent histories with three loading and pickup slots. Vary actual
    # return cutoffs, latest-loading slack and earliest-release slack. Count
    # the true peak directly, including returns washed exactly at the next load.
    starts, cuts, clean = (0, 10, 20), (4, 14, 24), (10, 20, 30)
    sites, qty = ('A', 'B', 'A'), (1, 2, 3)
    histories = list(combinations(range(4), 2))
    for pairs in product(histories, repeat=3):
        loads = [starts[i] for i, _ in pairs]
        recover = [cuts[j-1] for _, j in pairs]
        washed = [clean[j-1] for _, j in pairs]
        stock = max(sum(q for q, a, b in zip(qty, loads, washed) if a <= t < b) for t in starts)
        for delay, early in ((0, 0), (3, 1), (12, 7)):
            rows = [Window(s, q, a+delay, b-early, c-early)
                    for s, q, a, b, c in zip(sites, qty, loads, recover, washed)]
            for group in (('A',), ('B',), ('A', 'B')):
                table = _thresholds(rows, group)
                expected = [len({t for t, s in zip(times, sites) if s in group})
                            for times in (loads, recover)]
                points = {n: _visits(table, n) for n in range(stock, 7)}
                for side, actual in enumerate(expected):
                    assert points[stock][side] <= actual
                    for n, k, w, d in _supports((n, v[side]) for n, v in points.items()):
                        assert w*actual + d*stock >= w*k + d*n


@pytest.mark.parametrize('load,capacity,lower', [
    (0.1+0.2, 0.1, 3), (120, 120, 1), (121, 120, 2), (0, 0, 0)])
def test_tolerant_capacity_rounding(load, capacity, lower):
    assert _required_trips(load, capacity) == lower


def spaced_orders():
    base = productive_fixture(5, count=3, orders=3)
    orders = [replace(o, delivery_window=(40*i, 40*i+10), pickup_window=(40*i+15, 40*i+25))
              for i, o in enumerate(base.orders)]
    base.fleet.e2_volume_cap = 2
    return CalendarCycleInstance(base.network, orders, base.operating_policy,
                                 dict(batch_count_candidates=[1, 2, 3]),
                                 base.cost_profile.config, model=5)


@pytest.mark.parametrize('case', [
    'ordinary', 'multiple_satellites', 'late_release', 'unequal_counts', 'spaced'])
def test_cuts_as_ordinary_rows_preserve_proofs(case):
    p = spaced_orders() if case == 'spaced' else instance(case)
    base = solve_exact(p, time_limit=15, seed=42, shared_calendar=True, routing_cuts=False)
    assert base['info']['proven_optimal']
    assert audit_solution(p, base)['periodic_replay']['valid']
    m, ctx = build_model(p, shared_calendar=True, preprocessing=True, fleet_paths=True,
                         routing_cuts=True)
    try:
        rows = [c for c in m.getConstrs() if c.Lazy == -1]
        assert len(rows) == sum(ctx['routing_cut_counts'].values())
        if case == 'spaced':
            assert min(ctx['routing_cut_counts'].values()) >= 1
            assert any(c.ConstrName.startswith('trip_crossing_') and c.RHS == 4 for c in rows)
        # Force all user cuts to participate, independent of solver cut selection.
        for row in rows:
            row.Lazy = 0
        m.Params.TimeLimit = 15
        m.Params.Seed = 42
        m.optimize()
        assert m.Status == gp.GRB.OPTIMAL
        assert m.ObjVal == pytest.approx(base['info']['objective'])
    finally:
        m.dispose()


def test_one_native_call_and_explicit_metadata(monkeypatch):
    p = spaced_orders()
    optimize = gp.Model.optimize
    calls = []

    def check(model, *args, **kwargs):
        assert not args and not kwargs and not model.NumStart
        calls.append(sum(c.Lazy == -1 for c in model.getConstrs()))
        return optimize(model)

    monkeypatch.setattr(gp.Model, 'optimize', check)
    result = solve_exact(p, time_limit=15, seed=42, shared_calendar=True, routing_cuts=True)
    info = result['info']
    assert calls == [sum(info['routing_cut_counts'].values())] and calls[0] > 0
    assert info['solver_config']['formulation_options']['routing_cuts']
    assert info['proven_optimal'] and info['complete_count_domain']
    assert audit_solution(p, result)['periodic_replay']['valid']


@pytest.mark.parametrize('case,enabled', [('M01', False), ('L01', True), ('L02', False), ('L03', True)])
def test_default_only_for_substantial_reuse_in_large_models(case, enabled):
    cfg, fleet = load_routing_case(case, model=5, use_pool_config=False)
    problem = load_instance(cfg, fleet)
    assert resolve_routing_cuts(problem, None, True, 'physical_time') is enabled
    assert not resolve_routing_cuts(problem, None, True, 'none')
    assert not resolve_routing_cuts(problem, None, False, 'physical_time')
    assert not resolve_routing_cuts(problem, False, True, 'physical_time')


def test_reject_misleading_options():
    p = spaced_orders()
    with pytest.raises(ValueError, match='routing_cuts'):
        build_model(p, shared_calendar=False, routing_cuts=True)
    with pytest.raises(ValueError, match='routing_cuts'):
        solve_exact(p, shared_calendar=True, routing_cuts=1)
