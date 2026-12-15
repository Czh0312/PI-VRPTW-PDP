"""Independent checks of M5 whole-window prices and continuous arc clocks."""
from collections import Counter
from dataclasses import replace
from itertools import groupby, permutations

import gurobipy as gp
import numpy as np
import pytest

from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.common.domain.instance import ProblemInstance
from models.routing.model_5.exact import solve_exact
from models.routing.model_5.exact.van_chains import (
    _intercept, _labels, _layers, _prices, _splits, add_chains)
from models.routing.model_5.exact.van_segments import Boundary
from tests.routing.test_model5_van_segments import replay
from tests.routing.test_model5_van_windows import sample
from tests.routing.test_productive_batches import productive_fixture


@pytest.mark.parametrize('n', [2, 3, 6, 7])
def test_splits_are_complete_and_include_the_anchor_once(n):
    count = 0
    for target, left, right in _splits(n):
        assert np.all((left | right) == target[:, None])
        assert np.all((left & right) == 0)
        assert np.all(right & (target & -target)[:, None])
        assert np.all(np.diff(left, axis=1) > 0)
        count += left.size
    assert count == (3**(2*n)-1)//2
    with pytest.raises(ValueError):
        _layers(8)
    with pytest.raises(ValueError):
        _splits(8)


@pytest.mark.parametrize('same', [False, True])
def test_bounds_are_optimistic_for_every_feasible_short_walk(same):
    p = sample(3, due=11, finish=16, same_address=same)
    n = len(p.orders)
    paid, free, back = _labels(p, p.orders, None)
    site = p.orders[0].satellite
    # Replay loads, openings and use times without the subset relaxation.
    for length in range(1, 2*n+1):
        for seq in permutations(range(2*n), length):
            km = replay(p, seq)
            if km is None:
                continue
            mask = sum(1 << i for i in seq)
            start, end = (p.orders[i % n].customer for i in (seq[0], seq[-1]))
            assert free[mask, seq[-1]] <= km+1e-7
            assert paid[mask, seq[-1]] <= km+p.distance(site, start)+1e-7
            assert back[seq[-1]] == p.distance(end, site)


@pytest.mark.parametrize('slope', [-3., 0., 2.])
def test_linear_support_matches_direct_partition_prices(slope):
    n = 3
    rng = np.random.default_rng(42)
    table = rng.uniform(0, 9, 1 << (2*n))
    table[7] = table[11] = np.inf

    def costs(events, blocks):
        if not events:
            yield sum(table[m] for m in blocks)-slope*len(blocks)
            return
        last = 1 << (events-1)
        yield from costs(events-1, blocks+[last])
        for i in range(len(blocks)):
            yield from costs(events-1, blocks[:i]+[blocks[i] | last]+blocks[i+1:])

    assert _intercept(table-slope, n, None) == pytest.approx(min(costs(2*n, [])))


def check_projection(p, paths, scale, *, cycle=False):
    n = len(p.orders)
    ids = list(range(n))
    degree, edges, first, last, pure_p, pure_d = (Counter() for _ in range(6))
    for path in paths:
        walk = [i for i, _ in groupby(k % n for k in path)]
        degree.update(walk)
        edges.update(zip(walk, walk[1:]))
        if all(k >= n for k in path):
            pure_p[walk[0]] += 1
        else:
            first[walk[0]] += 1
        if all(k < n for k in path):
            pure_d[walk[-1]] += 1
        else:
            last[walk[-1]] += 1
    if cycle:
        edges[1, 0] += 1
        last[1] -= 1
        first[0] -= 1
    with gp.Model() as model:
        model.Params.OutputFlag = 0
        model.Params.Seed = 42

        def locked(keys, counts):
            values = {key: counts[key]*scale for key in keys}
            return model.addVars(list(values), lb=values, ub=values)

        arcs = locked(permutations(ids, 2), edges)
        d, starts, ends, ins, outs = (locked(ids, v) for v in
                                      (degree, first, last, pure_p, pure_d))
        zero = dict.fromkeys(ids, 0.)
        boundary = Boundary(ins, outs, False, False)
        add_chains(p, model, p.orders, ids, d, arcs, starts, ends, zero, zero,
                   boundary, scale, {}, None, lowest=True)
        model.optimize()
        assert model.NumIntVars == 0 and model.NumConstrs
        return model.Status


@pytest.mark.parametrize('scale', [0., .3, 1.])
@pytest.mark.parametrize('n', [6, 7, 8, 10])
def test_repeated_arcs_split_pairs_and_pure_crossings_are_legal(n, scale):
    p = sample(n, due=65, finish=130)
    p.fleet.e2_weight_cap = p.fleet.e2_volume_cap = 100
    # 0 -> 1 occurs twice on a single path. Another pair of trips
    # delivers only and collects only, so both exemptions are required.
    paths = [[0, 1, n, n+1], [2, 3], [n+2, n+3]] + [[i, i+n] for i in range(4, n)]
    assert all(replay(p, seq) is not None for seq in paths)
    assert check_projection(p, paths, scale) == gp.GRB.OPTIMAL


def test_positive_service_cycle_fails_clock_conservation():
    p = sample(8, due=60, finish=120, same_address=True)
    paths = [[0, 8, 1, 9]] + [[i, 8+i] for i in range(2, 8)]
    assert check_projection(p, paths, 1.) == gp.GRB.OPTIMAL
    assert check_projection(p, paths, 1., cycle=True) == gp.GRB.INFEASIBLE


def test_one_piece_requires_compatible_delivery_deadlines():
    p = sample(6, due=0, finish=55, same_address=True)
    multiple, lines = _prices(p, p.orders, Boundary({}, {}, True, True), None)
    assert multiple and lines
    assert all(np.isfinite(value) for _, value in lines)
    # With positive service and simultaneous delivery appointments six
    # separate trips can still perform all tasks.
    assert check_projection(p, [[i, i+6] for i in range(6)], 1.) == gp.GRB.OPTIMAL


def test_six_orders_in_one_window_keep_the_full_model_optimum(monkeypatch):
    base = productive_fixture(5, count=2, orders=7)
    orders = [replace(o, delivery_window=(12+t, 12+t), pickup_window=(23+t, 23+t),
                      service_time=1, min_use_time=3) for o, t in zip(base.orders, [0]*6+[65])]
    for i, o in enumerate(orders):
        base.network.nodes[o.customer].x = i+1
    network = ProblemInstance(base.network.nodes, dict(
        E1_vehicle_count=1, vehicles_per_satellite=7, E1_Qk=100, E1_Ck=100,
        E2_Qv=100, E2_Cv=2, container_weight=1, container_volume=1))
    p = CalendarCycleInstance(network, orders, base.operating_policy,
                              dict(batch_count_candidates=[2]), base.cost_profile.config, model=5)
    original = gp.Model.optimize
    calls = []

    def observe(model, *args, **kwargs):
        calls.append(model.NumIntVars)
        return original(model, *args, **kwargs)

    monkeypatch.setattr(gp.Model, 'optimize', observe)
    values = []
    for enable in [False, True]:
        result = solve_exact(p, time_limit=15, seed=42, shared_calendar=True, routing_cuts=True,
                             calendar_start=False, stock_timing=True, transport_bounds=enable)
        info = result['info']
        assert info['proven_optimal'] and info['complete_count_domain']
        assert result['objective_mode'] == 'cost' and audit_solution(p, result)['periodic_replay']['valid']
        values.append(info['objective'])
    assert len(calls) == 2 and calls[0] == calls[1]
    assert values[0] == pytest.approx(values[1])
