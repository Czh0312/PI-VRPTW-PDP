"""Indivisible delivery, fungible clean stock and a separate vehicle clock."""
from copy import deepcopy
from dataclasses import replace

import pytest

from experiments.joint_assignment.phase8_exact import instance
from experiments.joint_assignment.phase8_scenarios import PAIRS, check_case, load, transform
from experiments.joint_assignment.small import no_reissue_ledger
from models.common.no_batch import NoBatchInstance, audit_solution
from models.common.no_batch.audit import audit_reported_solution
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.evaluator import evaluate, _uncovered_loads
from models.routing.model_6.alns.state import capacity_ok, Route
from models.routing.model_6.alns.warm_start import prepare_warm_start
from models.routing.model_6.exact import solve_exact
from models.routing.model_6.exact.formulation import build_model
from tests.routing.test_model6_no_batch import tiny, codes, hand_state
from tools.data.build_jakarta_v2 import ROOT, rows


def doubles(pool=2, **kwargs):
    base = tiny(pool=pool, objective='total_cost', **kwargs)
    return NoBatchInstance(base.network, [replace(o, count=2, goods_weight=3) for o in base.orders],
                           base.operating_policy, base.options, economic_config=base.cost_profile.config)


def test_charge_goods_once_and_reject_infeasible_pairs_and_oversize():
    p = doubles()
    assert p.task('a', 'd')[1:] == (5, 2) and p.task('a', 'p')[1:] == (2, 2)
    p.fleet.e2_volume_cap = 2
    assert not capacity_ok(p, Route('e2', 'S', 0, [('a','d'), ('b','d')]))
    assert not capacity_ok(p, Route('e2', 'S', 0, [('a','p'), ('b','p')]))
    assert capacity_ok(p, Route('e2', 'S', 0, [('a','d'), ('b','p')]))
    for field, limit in [('e2_volume_cap', 1), ('e1_volume_cap', 1), ('e2_weight_cap', 4), ('e1_weight_cap', 4)]:
        bad = doubles()
        setattr(bad.fleet, field, limit)
        with pytest.raises(ValueError, match='indivisible'):
            bad.with_options(free_assignment=True)


def test_weighted_peak_wash_and_independent_replay():
    p = doubles()
    v = evaluate(p, hand_state())
    r = v['result']
    assert v['pool'] == physical_bounds(p)['pool_lower_bound'] == 2
    assert not _uncovered_loads(v, 2)
    # A one-box pool is short by one at each of the two loading events.
    assert _uncovered_loads(v, 1) == [v['issue']['a'], v['issue']['b']]
    assert r['audit']['container_balance'] == {'issued': 4, 'returned_to_depot': 4}
    assert r['audit']['terminal_state']['clean'] == 2
    assert all(sum(event['states'].values()) == 2 for event in r['audit']['container_ledger'])
    assert all(e['quantity'] == 2 for layer in ('e1_trips', 'e2_trips') for trip in r[layer] for e in trip['events'])
    assert no_reissue_ledger(p, r)[-1]['held'] == 4
    assert r['e1_trips'][1]['loading_start'] == r['e1_trips'][0]['return_complete'] + 5
    early = deepcopy(r)
    early['e1_trips'][1]['loading_start'] -= 1
    assert 'POOL_LIMIT' in codes(audit_solution(p, early))
    decoded, _ = prepare_warm_start(p, r)
    assert evaluate(p, decoded)['pool'] == 2
    for layer in ('e1_trips', 'e2_trips'):
        split = deepcopy(r)
        split[layer][0]['events'][0]['quantity'] = 1
        assert 'QUANTITY_MISMATCH' in codes(audit_solution(p, split))
    duplicate = deepcopy(r)
    duplicate['e2_trips'][0]['events'].append(deepcopy(duplicate['e2_trips'][0]['events'][0]))
    assert 'DUPLICATE_TASK' in codes(audit_solution(p, duplicate))
    p.fleet.e1_volume_cap = 1
    assert 'CAPACITY' in codes(audit_solution(p, r))


@pytest.mark.parametrize('backend', ['gurobi', 'highs'])
def test_two_units_can_use_the_same_reuse_arc(backend):
    p = doubles()
    r = solve_exact(p, time_limit=12, backend=backend, seed=42)
    assert r['info']['proven_optimal'] and r['container_pool_size'] == 2
    assert r['info']['native_pool_certificate'] == pytest.approx(2)
    assert audit_reported_solution(p, r)['valid']
    assert solve_exact(doubles(pool=1), time_limit=12, backend=backend)['info']['proven_infeasible']


@pytest.mark.parametrize('direction', ['merge', 'split'])
@pytest.mark.parametrize('free', [False, True])
def test_mixed_order_search_and_exact_agree_on_required_stock(direction, free):
    p = instance(direction).with_options(pool_max=2, free_assignment=free)
    settings = {} if free else dict(mileage_bounds=True, segment_network=True)
    _, ctx = build_model(p, **settings)
    assert 'segment_network' not in ctx and ctx['mileage_bounds'] is None
    exact = solve_exact(p, time_limit=15, seed=42, milp_options=settings)
    assert exact['info']['proven_optimal']
    result = solve_alns(p, max_time=2, max_iterations=500, seed=42)
    for r in (result, exact):
        assert r['feasible'] and r['container_pool_size'] == 2
        a = audit_reported_solution(p, r)
        assert a['valid'] and a['periodic_replay']['cycles'] == 2
        assert a['cost']['components']['cleaning'] == pytest.approx(.4)
        assert a['cost']['components']['container_pool'] == pytest.approx(.56)
    assert exact['info']['objective'] <= result['info']['objective'] + 1e-6


def test_vehicles_can_stop_while_cleaning_continues():
    p = doubles()
    route = evaluate(p, hand_state())['result']
    end = route['e1_trips'][-1]['return_complete']
    q = doubles(vehicle_end=end)
    assert end < end + q.operating_policy.cleaning_duration <= q.operating_policy.cycle_end
    assert audit_solution(q, route)['valid'] and evaluate(q, hand_state())
    late = doubles(vehicle_end=end-1)
    assert 'VEHICLE_NOT_READY_AT_END' in codes(audit_solution(late, route))
    assert evaluate(late, hand_state()) is None
    assert solve_exact(late, time_limit=10)['info']['proven_infeasible']


def test_customer_clock_and_release_are_applied_to_whole_orders():
    p = doubles()
    r = evaluate(p, hand_state())['result']
    a, b = p.orders
    changed = NoBatchInstance(p.network, [replace(a, release_time=1, min_use_time=15), b],
                              p.operating_policy, p.options)
    assert {'MIN_USE_TIME','ORDER_NOT_RELEASED'} <= codes(audit_solution(changed, r))


@pytest.mark.parametrize('size,n', [('small',7), ('medium',20), ('large',50)])
def test_paired_ids_clocks_fleet_and_paper_inputs(size, n):
    rel = f'{size}/CS1_{n:03d}_R01.csv'
    p = load(ROOT / rel)
    for name in ('base','mixed','waves','use','hours','weight','volume','medium','tight','relocate','stress'):
        result = check_case(PAIRS / name / rel, name, p, n)
        assert result['colocated_sites'] == (name != 'relocate')
    a, b, c = [rows(PAIRS / name / rel) for name in ('mixed', 'use', 'stress')]
    assert [r['container_count'] for r in a] == [r['container_count'] for r in c]
    assert [r['pickup_due'] for r in b] == [r['pickup_due'] for r in c]
    assert transform(rows(ROOT / rel), 'stress')[0] == c
    assert load(PAIRS / 'mixed' / rel, 1).total == n + round(.2*n)
