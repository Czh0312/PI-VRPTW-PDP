"""Time, cargo and inventory checks for the M5 start and shared truck bound."""
from dataclasses import replace
from types import SimpleNamespace

import gurobipy as gp
import pytest

from models.common.cycle.audit import audit_solution
from models.common.cycle.calendar import CalendarCycleInstance, attach_calendar_decisions
from models.common.domain.instance import ProblemInstance
from models.routing.model_5.alns.evaluator import JointEvaluator
from models.routing.model_5.alns.wave_seeds import _simulate
from models.routing.model_5.exact.transport_bounds import _same_stock, _segment_rows
from models.routing.model_5.exact.van_links import _path, changes, revise
from models.routing.model_5.exact.van_savings import _catalog, _SHAPES
from models.routing.model_5.exact.wave_choices import _trim
from tests.routing.test_model5_van_windows import sample
from tests.routing.test_productive_batches import productive_fixture


@pytest.mark.parametrize('same', [False, True])
def test_five_order_profiles_replay_at_last_feasible_dispatch(same):
    p = sample(5, due=30, finish=55, same_address=same)
    p.fleet.e2_weight_cap = p.fleet.e2_volume_cap = 100
    p.operating_policy.e2_dispatch_prep_time = 3
    p.orders[1].pickup_window = (28, 55)
    s = p.orders[0].satellite
    for n, shapes in _SHAPES.items():
        for pattern in shapes:
            assert sorted(map(int, pattern)) == sorted(list(range(n))*2)
    tours = _catalog(p, s, p.orders, float('inf'))
    assert {r.mask.bit_count() for r in tours} == set(range(1, 6))
    for r in tours:
        for t in {0, r.latest}:
            assert _simulate(p, s, r.visits, t) == (r.distance, max(r.floor, t+r.offset))
        assert _simulate(p, s, r.visits, r.latest+1) is None


def test_calendar_alternatives_keep_earliest_and_cheapest():
    states = [(8, 2), (9, 2), (2, 9), (5, 4), (3, 7), (3, 8)]
    assert _trim(states, 6) == [(8, 2), (5, 4), (3, 7), (2, 9)]
    assert _trim(states, 2) == [(8, 2), (2, 9)]
    assert _trim(states, 1) == [(2, 9)]


def test_pickups_can_overload_an_initially_feasible_van():
    p = sample(2, due=30, finish=55)
    p.order_map = {o.id: o for o in p.orders}
    p.fleet.e2_volume_cap = 1
    s = p.orders[0].satellite
    assert _path(p, s, [(1, 'p')], 0, 55) is None
    assert _path(p, s, [(1, 'p'), (0, 'd')], 0, 55, {1: 5}) is None
    assert _path(p, s, [(0, 'd'), (1, 'p')], 0, 55, {1: 5})
    assert _path(p, s, [(0, 'd'), (1, 'p')], 0, 55, {1: 55}) is None


def test_cross_wave_link_replays_without_increasing_peak_or_mixing_loads():
    base = productive_fixture(5, count=2, orders=4)
    orders = [replace(o, delivery_window=(5+t, 11+t), pickup_window=(20+t, 26+t),
                      service_time=1, min_use_time=3) for o, t in zip(base.orders, [0, 0, 60, 60])]
    for i, o in enumerate(orders):
        base.network.nodes[o.customer].x = 1+i % 2
    network = ProblemInstance(base.network.nodes, dict(
        E1_vehicle_count=1, vehicles_per_satellite=4, E1_Qk=100, E1_Ck=100,
        E2_Qv=100, E2_Cv=2, container_weight=1, container_volume=1))
    p = CalendarCycleInstance(network, orders, base.operating_policy,
                              dict(batch_count_candidates=[2]), base.cost_profile.config, model=5)
    bounds = [0, 55, 132]
    child = p.fixed_calendar(2, bounds)
    a, b = [z.id for z in child.operating_policy.batches]
    assignment = {o.id: a if i < 2 else b for i, o in enumerate(orders)}
    state = dict(deliveries={t: [['S']] for t in (a, b)},
                 pickup_order={t: ['S'] for t in (a, b)},
                 pickup_vehicle={t: {'S': 0} for t in (a, b)}, cutoffs={a: 33, b: 95},
                 e2=[dict(satellite='S', vehicle=i, tasks=[(o.id, 'd'), (o.id, 'p')])
                     for i, o in enumerate(orders)])
    evaluate = JointEvaluator(child)
    old_cost, plan, _ = evaluate(assignment, state)
    assert plan and plan['container_pool_size'] == 2
    assert not changes(child, assignment, state, plan, 0)
    moves = changes(child, assignment, state, plan, float('inf'))
    assert any(kind == 'link' for _, _, kind in moves)
    for _, patch, kind in moves:
        if kind != 'link':
            continue
        adjusted = revise(state, patch)
        cost, proposal, _ = evaluate(assignment, adjusted)
        if proposal and cost < old_cost:
            break
    else:
        pytest.fail('No improving cross-wave link')
    assert len(state['e2']) == 4 and len(adjusted['e2']) == 3
    trips = [r['tasks'] for r in adjusted['e2']]
    assert all(len({assignment[i] for i, k in seq if k == 'd'}) <= 1 for seq in trips)
    assert any(len({assignment[i] for i, _ in seq}) == 2 for seq in trips)
    assert proposal['container_pool_size'] == 2
    attach_calendar_decisions(p, proposal, 2, bounds)
    audit = audit_solution(p, proposal)
    assert audit['valid'] and audit['periodic_replay']['valid']


@pytest.mark.parametrize('scale', [0., .25, 1.])
@pytest.mark.parametrize('n,early,late,visits', [
    (4, 0, 0, 6), (4, 2, 0, 5), (4, 0, 2, 5), (4, 2, 2, 4), (3, 2, 0, 6)])
def test_missing_truck_visit_needs_eligible_stock_and_matching_occupied_boxes(
        scale, n, early, late, visits):
    p = SimpleNamespace(depot='D', satellites=['S'], distance=lambda i, j: 2)
    groups = [[SimpleNamespace(satellite='S', count=2)] for _ in range(3)]
    credited = {'S': ([early*scale, 0., 0.], [0., 0., late*scale])}
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        m.Params.Seed = 42
        m.setObjective(_same_stock(p, m, groups, scale, {n: scale}, credited))
        m.optimize()
        assert m.Status == gp.GRB.OPTIMAL and m.NumIntVars == 0
        assert m.ObjVal == pytest.approx(2*visits*scale)


@pytest.mark.parametrize('both', [False, True])
def test_pure_pieces_cannot_host_an_adjacent_delivery_and_pickup(both):
    p = sample(2, due=30, finish=55)
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        m.Params.Seed = 42
        values = {0: 1., 1: 2.}
        degree = m.addVars([0, 1], lb=values, ub=values)
        hops = {(0, 1): 1., (1, 0): 0.}
        x = m.addVars(list(hops), lb=hops, ub=hops)
        exemptions = ({0: 0., 1: 1.}, {0: 0., 1: float(both)})
        _segment_rows(p, m, p.orders, [0, 1], degree, x, 1., {}, None, exemptions)
        m.optimize()
        assert m.Status == (gp.GRB.INFEASIBLE if both else gp.GRB.OPTIMAL)
