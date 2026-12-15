"""Independent checks of the bounded five-order time and load tables."""
from dataclasses import replace

import gurobipy as gp
import numpy as np
import pytest

from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.common.domain.instance import ProblemInstance
from models.routing.model_5.exact import solve_exact
from models.routing.model_5.exact.routing_bounds import _clusters
from models.routing.model_5.exact.transport_bounds import _window_clusters
from models.routing.model_5.exact.van_segments import (
    Boundary, _fragments, _partitions, add_piece_rows)
from tests.routing.test_model5_van_segments import replay
from tests.routing.test_model5_van_windows import sample
from tests.routing.test_productive_batches import productive_fixture


def test_ten_events_partitioned_once_per_unordered_cover():
    # Stirling recurrence counts partitions without generating task sequences.
    counts = [1] + [0]*10
    for _ in range(10):
        counts = [0] + [counts[k-1]+k*counts[k] for k in range(1, 11)]
    parts = _partitions(5)
    assert [len(p) for p in parts] == counts[1:]
    for k, rows in enumerate(parts, 1):
        assert rows.shape[1] == k and (rows > 0).all()
        assert np.all(np.bitwise_or.reduce(rows, axis=1) == 1023)
        assert np.all(rows.sum(axis=1) == 1023)
        assert len(np.unique(np.sort(rows, axis=1), axis=0)) == len(rows)


def reference(p):
    """Replay cargo explicitly. Stop extending a prefix only upon infeasibility."""
    found = {}
    n = len(p.orders)

    def visit(path, unused):
        for event in unused:
            leg = path+(event,)
            distance = replay(p, leg)
            if distance is not None:
                key = leg[0] % n, event % n, sum(1 << i for i in leg)
                found[key] = min(found.get(key, distance), distance)
                visit(leg, unused-{event})

    visit((), set(range(2*n)))
    return found


@pytest.mark.parametrize('n,same,mass,volume', [
    (4, True, 7, 2), (4, False, 100, 100),
    (5, False, 8, 4), (5, True, 6, 2), (5, False, 100, 100)])
def test_multi_order_prices_match_independent_cargo_replay(n, same, mass, volume):
    p = sample(n=n, due=5, finish=10, same_address=same)
    p.fleet.e2_weight_cap = mass
    p.fleet.e2_volume_cap = volume
    p.orders[0].count = 2
    p.orders[1].goods_weight = 4
    p.orders[0].pickup_window = (9, 10)
    table = _fragments(p, p.orders)
    assert table and table == pytest.approx(reference(p))


def test_late_pickup_opening_cannot_be_replaced_by_minimum_use():
    p = sample(n=5, due=6, finish=16, same_address=True)
    mask = (1 << 0) | (1 << 5) | (1 << 1)
    p.orders[0].pickup_window = (5, 16)
    assert (0, 1, mask) in _fragments(p, p.orders)
    p.orders[0].pickup_window = (6, 16)
    assert (0, 1, mask) not in _fragments(p, p.orders)


def test_incomplete_prefixes_never_price_a_neighborhood():
    p = sample(n=5)
    assert _fragments(p, p.orders, max_prefixes=15) == {}
    with pytest.raises(TimeoutError):
        _fragments(p, p.orders, deadline=0)
    with pytest.raises(ValueError):
        _partitions(6)


def test_radius_additions_are_local_and_preserve_all_old_subsets():
    p = sample(n=7)
    original = set(_clusters(p, p.orders))
    assert set(_window_clusters(p, p.orders, False)) == original
    expanded = set(_window_clusters(p, p.orders, True))
    assert original < expanded
    assert len(expanded-original) <= 2*len(p.orders)
    assert all(len(ids) in (3, 4) and len(set(ids)) == len(ids) for ids in expanded-original)
    large = sample(n=11)
    assert _window_clusters(large, large.orders, True) == _clusters(large, large.orders)


@pytest.mark.parametrize('scale', [0., .4, 1.])
def test_five_split_orders_allow_delivery_only_exit_and_pickup_only_entry(scale):
    p = sample(n=5, due=18, finish=40)
    p.fleet.e2_weight_cap = p.fleet.e2_volume_cap = 30
    # Separate trips. All deliveries finish before pickups begin.
    ids = range(5)
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        m.Params.Threads = 1
        m.Params.Seed = 42
        d = m.addVars(ids, lb=2*scale, ub=2*scale)
        arcs = [(i, j) for i in ids for j in ids if i != j]
        values = {a: scale*int(abs(a[0]-a[1]) == 1) for a in arcs}
        x = m.addVars(arcs, lb=values, ub=values)
        exempt = {i: scale*int(i == 4) for i in ids}
        add_piece_rows(p, m, p.orders, list(ids), [], d, x, scale, 2*scale,
                       Boundary(exempt, exempt, False, False), {}, None)
        m.optimize()
        assert m.NumConstrs > 0 and m.NumIntVars == 0 and m.Status == gp.GRB.OPTIMAL


def test_five_order_window_in_full_gurobi_model(monkeypatch):
    base = productive_fixture(5, count=2, orders=6)
    orders = [replace(o, delivery_window=(12+t, 12+t), pickup_window=(23+t, 23+t),
                      service_time=1, min_use_time=3) for o, t in zip(base.orders, [0]*5+[60])]
    for pos, o in enumerate(orders, 1):
        base.network.nodes[o.customer].x = pos
    network = ProblemInstance(base.network.nodes, dict(
        E1_vehicle_count=1, vehicles_per_satellite=6, E1_Qk=100, E1_Ck=100,
        E2_Qv=100, E2_Cv=2, container_weight=1, container_volume=1))
    p = CalendarCycleInstance(network, orders, base.operating_policy,
                              dict(batch_count_candidates=[2]), base.cost_profile.config, model=5)
    original = gp.Model.optimize
    calls = []

    def observe(model, *args, **kwargs):
        calls.append(model.NumIntVars)
        return original(model, *args, **kwargs)

    monkeypatch.setattr(gp.Model, 'optimize', observe)
    costs = []
    for on in (False, True):
        result = solve_exact(p, shared_calendar=True, routing_cuts=True, stock_timing=True,
                             transport_bounds=on, calendar_start=False, time_limit=15, seed=42)
        info = result['info']
        assert info['proven_optimal'] and info['complete_count_domain']
        assert info['solver_config']['formulation_options']['transport_bounds'] is on
        if on:
            assert info['transport_bounds']['windows'] == 2
        assert audit_solution(p, result)['periodic_replay']['valid']
        costs.append(info['objective'])
    assert len(calls) == 2 and calls[0] == calls[1]
    assert costs[0] == pytest.approx(costs[1])
