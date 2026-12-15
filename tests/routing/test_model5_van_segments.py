"""Independent checks of multi-piece prices, load peaks and van turnaround."""
from dataclasses import replace
from itertools import permutations

import gurobipy as gp
import pytest

from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance
from models.common.domain.instance import ProblemInstance
from models.routing.model_5.exact import solve_exact
from models.routing.model_5.exact.van_segments import (
    Boundary, _bounds, _fragments, _partitions, _supports, add_fleet_rows, add_piece_rows)
from tests.routing.test_model5_van_windows import sample
from tests.routing.test_productive_batches import productive_fixture


def replay(p, seq):
    """Explicitly load all deliveries before departure and update at every event."""
    n, f = len(p.orders), p.fleet
    weight = sum(p.orders[i].goods_weight+p.orders[i].count*f.container_weight for i in seq if i < n)
    space = sum(p.orders[i].count*f.container_volume for i in seq if i < n)
    releases, picked = {}, set()
    now, km, prev = 0, 0., None
    for k in seq:
        if weight > f.e2_weight_cap or space > f.e2_volume_cap:
            return None
        o = p.orders[k % n]
        if prev is not None:
            km += p.distance(prev, o.customer)
            now += p.travel(prev, o.customer)
        prev = o.customer
        if k < n:
            if o.id in picked:
                return None
            lo, hi = o.delivery_window
            hi = min(hi, o.pickup_window[1]-o.service_time-o.min_use_time)
            weight -= o.goods_weight+o.count*f.container_weight
            space -= o.count*f.container_volume
        else:
            picked.add(o.id)
            lo, hi = o.pickup_window
            earliest = o.delivery_window[0]+o.service_time+o.min_use_time
            lo = max(lo, releases.get(o.id, earliest))
            weight += o.count*f.container_weight
            space += o.count*f.container_volume
        now = max(now, lo)
        if now > hi:
            return None
        now += o.service_time
        if k < n:
            releases[o.id] = now+o.min_use_time
    return km if weight <= f.e2_weight_cap and space <= f.e2_volume_cap else None


@pytest.mark.parametrize('size,count', [(3, 203), (4, 4140)])
def test_unordered_event_partitions(size, count):
    seen = set()
    for group in _partitions(size):
        for masks in group.tolist():
            assert sum(masks) == (1 << (2*size))-1
            assert all(a and not a & b for i, a in enumerate(masks) for b in masks[i+1:])
            seen.add(tuple(sorted(masks)))
    assert len(seen) == count == sum(map(len, _partitions(size)))


@pytest.mark.parametrize('mass,volume,same', [(12, 4, False), (7, 4, False),
                                               (12, 2, True), (6, 2, False)])
def test_fragment_table_matches_loaded_event_permutations(mass, volume, same):
    p = sample(same_address=same)
    p.fleet.e2_weight_cap, p.fleet.e2_volume_cap = mass, volume
    p.orders[0].count = 2
    p.orders[1].goods_weight = 3
    expected = {}
    for length in range(1, 7):
        for seq in permutations(range(6), length):
            km = replay(p, seq)
            if km is not None:
                key = seq[0] % 3, seq[-1] % 3, sum(1 << k for k in seq)
                expected[key] = min(expected.get(key, km), km)
    assert _fragments(p, p.orders) == pytest.approx(expected)


@pytest.mark.parametrize('mass,volume,ok', [(4, 2, True), (3, 2, False), (4, 1, False)])
def test_empty_pickup_before_delivery_counts_towards_peak(mass, volume, ok):
    p = sample(due=20, finish=35)
    p.fleet.e2_weight_cap, p.fleet.e2_volume_cap = mass, volume
    pieces = _fragments(p, p.orders)
    mask = (1 << 3) | (1 << 1)
    assert ((0, 1, mask) in pieces) == ok
    assert (1, 0, mask) in pieces


@pytest.mark.parametrize('front,back', [(True, False), (False, False), (False, True)])
def test_all_compatible_splits_obey_price_lines(front, back):
    p = sample(due=14, finish=24)
    boundary = Boundary({}, {}, front, back)
    lines = list(_bounds(p, p.orders, [], boundary, None))
    assert lines
    # Check against ordered visits, without using the mask table or its partition generator.
    for seq in permutations(range(6)):
        if any(seq.index(i) > seq.index(i+3) for i in range(3)):
            continue
        for cuts in range(32):
            stops = [0]+[i+1 for i in range(5) if cuts & (1 << i)]+[6]
            groups = [seq[i:j] for i, j in zip(stops, stops[1:])]
            travel = [replay(p, part) for part in groups]
            if None in travel:
                continue
            for left, right, discount, supports in lines:
                cost = sum(travel)
                for part in groups:
                    if front or not discount or min(part) < 3:
                        cost += left[part[0] % 3]
                    if back or not discount or max(part) >= 3:
                        cost += right[part[-1] % 3]
                for offset, slope in supports:
                    assert cost+1e-7 >= offset+slope*len(groups)


def test_supports_consider_all_counts_and_missing_one_piece():
    values = [float('inf'), 32., 30., 42., 33., 47.]
    lines = list(_supports(values))
    assert lines
    assert all(offset+slope*i <= value+1e-8 for offset, slope in lines
               for i, value in enumerate(values, 1))


@pytest.mark.parametrize('scale', [0., .35, 1.])
def test_scaled_delivery_only_and_pickup_only_pieces(scale):
    p = sample(due=20, finish=45)
    with gp.Model() as model:
        model.Params.OutputFlag = 0
        ids = list(range(3))
        # Deliver all orders on one trip and pick them up in reverse on another.
        degree = model.addVars(ids, lb=2*scale, ub=2*scale)
        arcs = [(i, j) for i in ids for j in ids if i != j]
        counts = {a: scale*int(abs(a[0]-a[1]) == 1) for a in arcs}
        x = model.addVars(arcs, lb=counts, ub=counts)
        free = {i: scale*int(i == 2) for i in ids}
        add_piece_rows(p, model, p.orders, ids, [], degree, x, scale, 2*scale,
                       Boundary(free, free, False, False), {}, None)
        model.optimize()
        assert model.NumConstrs and not model.NumIntVars
        assert model.Status == gp.GRB.OPTIMAL


@pytest.mark.parametrize('turn,skip,fleet,ok', [(2, 0, 1, True), (3, 0, 1, False),
                                               (2, 1, 1, False), (2, 1, 2, True)])
def test_van_bridging_window_and_turnaround_equality(turn, skip, fleet, ok):
    p = sample(same_address=True)
    p.fleet.e2_per_sat_count = fleet
    p.operating_policy.e2_max_trips_per_vehicle = 4
    p.operating_policy.e2_turnaround_time = turn
    # Middle order split across two trips. The gap from completion of
    # delivery to pickup is exactly the return, unload, two ticks and outbound.
    o = p.orders[1]
    s = o.satellite
    width = 2*o.service_time+p.travel(0, s)+2+2+p.travel(s, 0)
    o.delivery_window = (30, 30)
    o.pickup_window = (30+width-o.service_time,)*2
    p.orders[2].delivery_window = (80, 85)
    p.orders[2].pickup_window = (90, 95)
    with gp.Model() as model:
        model.Params.OutputFlag = 0
        rank = {i: i for i in range(3)}
        degree = {0: 1, 1: 2, 2: 1}
        first = model.addVars(3, lb=0, ub=0)
        x = model.addVars([(0, 1), (0, 2), (1, 2)], ub=0)
        x[0, 2].LB = x[0, 2].UB = skip
        add_fleet_rows(p, model, p.orders, rank, first, degree, x, 1.)
        model.optimize()
        assert model.Status == (gp.GRB.OPTIMAL if ok else gp.GRB.INFEASIBLE)


def test_deadline_aborts_without_using_an_incomplete_table():
    p = sample()
    with pytest.raises(TimeoutError):
        _fragments(p, p.orders, deadline=0)


def test_three_local_orders_in_full_milp_preserve_optimum_and_replay():
    base = productive_fixture(5, count=2, orders=4)
    orders = [replace(o, delivery_window=(4+t, 10+t), pickup_window=(16+t, 27+t),
                      service_time=1, min_use_time=3) for o, t in zip(base.orders, [0, 0, 0, 60])]
    # A positive approach and return make the two stock witnesses strict.
    # A two-box van cannot carry all three early deliveries.
    for pos, order in enumerate(orders, 1):
        base.network.nodes[order.customer].x = pos
    network = ProblemInstance(base.network.nodes, dict(
        E1_vehicle_count=1, vehicles_per_satellite=2, E1_Qk=100, E1_Ck=100,
        E2_Qv=100, E2_Cv=2, container_weight=1, container_volume=1))
    p = CalendarCycleInstance(network, orders, base.operating_policy,
                              dict(batch_count_candidates=[2]), base.cost_profile.config, model=5)
    objectives = []
    for enabled in (False, True):
        result = solve_exact(p, shared_calendar=True, routing_cuts=True, transport_bounds=enabled,
                             stock_timing=True, calendar_start=False, seed=42, time_limit=15)
        info = result['info']
        assert info['proven_optimal'] and info['complete_count_domain']
        if enabled:
            assert info['transport_bounds']['windows'] == 2
        assert result['objective_mode'] == 'cost'
        assert audit_solution(p, result)['periodic_replay']['valid']
        objectives.append(info['objective'])
    assert objectives[0] == pytest.approx(objectives[1])
