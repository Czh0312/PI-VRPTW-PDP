"""Regressions for release-aware truck seeding and matched pool limits."""
from dataclasses import replace
from time import perf_counter

import pytest

from experiments.joint_assignment.phase8_cap_bounds import limits
from experiments.joint_assignment.phase8_caps import caps, plan
from experiments.joint_assignment.phase8_exact import instance
from experiments.joint_assignment.phase8_scenarios import PAIRS, load
from experiments.joint_assignment.verify_phase8_pilot import truck_stats
from models.common.cycle.assignment import input_assignment
from models.common.no_batch import NoBatchInstance, audit_solution
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.release import _batches, _trucks, release_seed, release_states
from models.routing.model_6.alns.state import capacity_ok


def problem(scenario, pct=100, case='CS3_050_R01'):
    p = load(PAIRS / scenario / 'large' / (case+'.csv'))
    return p.with_options(pool_max=(p.total*pct+99)//100)


def test_caps_preserve_labels_after_rounding_by_units():
    assert caps(4) == {4: [100, 80], 3: [60], 2: [50]}
    assert caps(7) == {7: [100], 6: [80], 5: [60], 4: [50]}
    assert caps(8) == {8: [100], 7: [80], 5: [60], 4: [50]}
    assert caps(60) == {60: [100], 48: [80], 36: [60], 30: [50]}


@pytest.mark.parametrize('direction', ['split', 'merge'])
def test_multi_box_bounds_against_three_order_exact_reference(direction):
    p = instance(direction)
    curves = limits(p, dict.fromkeys(input_assignment(p), 'A'))
    for policy, (stock, curve) in curves.items():
        assert stock == 2
        for cap, optimal in [(2, 5.33616217755), (3, 5.33616217755), (4, 3.94991586607)]:
            bound = min(cost for n, cost in curve.items() if n <= cap)
            assert bound > 0
            if policy == 'joint':
                assert bound <= optimal+1e-6
            else:
                assert bound >= curves['joint'][1][cap]-1e-6


def test_plan_pairs_all_development_baselines_and_r01_variations():
    manifest = plan(8)
    tasks = manifest['tasks']
    assert manifest['inputs'] == 210 and len(tasks) == 2520
    assert {t['seed'] for t in tasks} == {42}
    assert all(t['case'][-2:] <= '07' for t in tasks)
    assert len({t['case'] for t in tasks if t['scenario']=='base'}) == 105
    assert all(t['case'].endswith('R01') for t in tasks if t['scenario']!='base')
    assert all(t['cap'] == (t['boxes']*t['labels'][0]+99)//100 for t in tasks)
    assert sum(t['batch']=='pilot' for t in tasks) == 360


@pytest.mark.parametrize('scenario', ['waves', 'stress', 'volume', 'weight', 'tight'])
@pytest.mark.parametrize('pct', [100, 50])
def test_constrained_fifty_order_seed_survives_actual_replay(scenario, pct):
    p = problem(scenario, pct)
    for state in release_states(p, perf_counter()+12):
        v = evaluate(p, state)
        if v and v['result']['feasible']:
            break
    else:
        pytest.fail('No usable pressure seed')
    assert all(capacity_ok(p, r) for routes in state.routes.values() for r in routes)
    r = v['result']
    a = audit_solution(p, r)
    assert a['valid'] and a['periodic_replay']['cycles'] == 2 and a['periodic_replay']['valid']
    assert a['container_balance'] == dict(issued=p.total, returned_to_depot=p.total)
    assert v['pool'] <= p.pool_max
    stats = truck_stats(p, r, input_assignment(p))
    if scenario in ('tight', 'volume'):
        assert stats['out_trips'] >= 5 and stats['back_trips'] >= 5
    if pct == 50:
        assert any(t <= max(v['issue'].values()) for t in v['clean'].values())


def test_overloaded_site_allows_multiple_pickups_without_splitting_orders():
    p = problem('stress')
    p = p.assigned(dict.fromkeys(input_assignment(p), p.satellites[0]))
    tours = _trucks(p, p.orders, 'd', 4)
    assert len(tours) >= 2
    assert sorted(o.id for truck in tours for orders in truck.values() for o in orders) == sorted(p.order_map)
    for truck in tours:
        block = [o for orders in truck.values() for o in orders]
        assert sum(o.count for o in block) <= 32
        assert sum(o.goods_weight+o.count for o in block) <= 100
    assert not _trucks(p.with_options(partial_collection=False), p.orders, 'p', 4)
    pickups = _trucks(p.with_options(partial_collection=True), p.orders, 'p', 4)
    assert len(pickups) >= 2
    assert sorted(o.id for t in pickups for g in t.values() for o in g) == sorted(p.order_map)
    assert all(0 < sum(o.count for g in t.values() for o in g) <= 32 for t in pickups)
    assert not _batches(p.with_options(pool_max=1), True)


def test_release_batches_follow_input_ticks_and_locked_sites():
    p = problem('waves', 60, 'CS1_050_R01')
    orders = [replace(o, release_time=o.release_time+1) for o in p.orders]
    shifted = NoBatchInstance(p.network, orders, p.operating_policy, p.options,
                              economic_config=p.cost_profile.config)
    assert all(len({o.release_time for o in group}) == 1 for group in _batches(shifted, False))
    (mapping, r), count = release_seed(shifted, perf_counter()+8)
    assert count > 0 and mapping == input_assignment(shifted)
    assert audit_solution(shifted, r)['valid']
    assert release_seed(shifted, 0) == (None, 0)
    assert list(release_states(shifted, 0)) == []
