"""Free M6 lower bounds, independent upper bounds and inventory neighborhoods."""
from dataclasses import replace
from time import perf_counter

import pytest

from experiments.joint_assignment.common import DATA, problems
from experiments.joint_assignment.small import controlled
from models.common.no_batch import NoBatchInstance, audit_solution
from models.common.no_batch.audit import audit_reported_solution
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.supply import supply_seed
from models.routing.model_6.exact import solve_exact
from models.routing.model_6.exact.free_bounds import _cover, bound_info, site_floors
from models.routing.model_6.exact.linear import LinearModel
from models.routing.model_6.exact.model import build_model
from models.routing.model_6.exact.van_cover import _supply_possible, _trips
from tests.routing.test_model6_free_assignment import two_sites
from tests.routing.test_model6_no_batch import tiny


@pytest.mark.parametrize('case,cap,boxes,expected', [
    ('CS1', 7, 2, 13.574297873), ('CS2', 7, 7, 9.003989934), ('CS2', 5, 3, 9.169694889),
    ('CS3', 7, 4, 10.865881183), ('CS4', 7, 4, 9.349425381), ('CS5', 7, 4, 12.028189081),
])
def test_seven_order_lower_bound_has_a_witness_from_independent_search(case, cap, boxes, expected):
    p = problems(DATA / f'small/{case}_007.csv')[6].with_options(free_assignment=True, pool_max=cap)
    floors = site_floors(p, physical_bounds(p))
    lb = bound_info(p, floors)
    (assignment, result), count = supply_seed(p, perf_counter()+3)
    checked = audit_solution(p, {**result, 'assignment': assignment})
    assert count > 0 and checked['valid'] and checked['periodic_replay']['valid']
    assert checked['minimum_pool_for_schedule'] == boxes
    assert checked['objective'] == pytest.approx(expected, abs=1e-6)
    assert 0 <= checked['objective'] - lb['total_cost'] < 1e-6
    assert lb['transport'] <= checked['transport_cost'] + 1e-8
    if case == 'CS1':
        assert len(result['e1_trips']) == 4


def test_cover_relaxation_retains_singles_pairs_and_allows_longer_cycles_at_scale():
    # The cheapest permutation is a three-cycle, whereas actual delivery
    # tours on the three customers must contain a singleton and a pair.
    small = [[6 if i == j else 2 for j in range(3)] for i in range(3)]
    assert _cover(small) == 10
    large = [[20 if i != j else 1 for j in range(11)] for i in range(11)]
    for i in range(3):
        large[i][:3] = small[i]
    assert _cover(large) == 6 + 8


def test_partial_collection_can_leave_two_empties_for_a_later_truck():
    p = problems(DATA / 'medium/CS5_020.csv')[6].with_options(free_assignment=True, pool_max=12)
    (assignment, result), _ = supply_seed(p, perf_counter()+10)
    audit = audit_solution(p, {**result, 'assignment': assignment})
    assert audit['valid'] and audit['periodic_replay']['valid']
    assert audit['objective'] <= 30.504217 and audit['minimum_pool_for_schedule'] <= 9
    loads = [[len(e['order_ids']) for e in t['events']] for t in result['e1_trips']]
    assert loads == [[7, 7], [6, 4], [7, 9]]


def test_independent_floor_survives_model_construction_timeout(monkeypatch):
    p = problems(DATA / 'large/CS1_050.csv')[6].with_options(free_assignment=True)

    def timeout(*args, **kwargs):
        raise TimeoutError('no time for arc variables')

    monkeypatch.setattr(LinearModel, 'var', timeout)
    r = solve_exact(p)
    i = r['info']
    assert i['status'] == 'NO_SOLUTION_FOUND' and not r['feasible']
    assert not i['proven_infeasible'] and not i['proven_optimal']
    assert i.get('bound') is None and i['free_bounds']['site_sets'] == 127
    assert i['best_bound'] == pytest.approx(48.522379212, abs=1e-6)


def test_virtual_wash_at_issue_tick_and_pure_pickup_visits():
    first = (0., 1, 1, 0, 60, 60)
    second = (0., 1, 1, 60, 80, 20)
    assert _supply_possible([second, first], 1, 0)
    assert not _supply_possible([first, (0., 1, 1, 59, 80, 20)], 1, 0)
    assert _supply_possible([(0., 2, 0, 60, 0, 0), (0., 0, 1, 0, 60, 0)], 1, 0)
    p = tiny()
    p._travel['S', 'C'] = 29
    # Dispatching an empty van at opening can reach a pickup whose
    # direct road would be too slow after the first E1 drop.
    assert 1 << p.total in _trips(p, 'S', lambda: None)


@pytest.mark.parametrize('objective', ['min_pool', 'transport', 'total_cost'])
def test_enhancement_is_optional_for_each_objective_and_nonmetric_roads(objective):
    p = two_sites(nonmetric=True).with_options(objective=objective)
    plain = solve_exact(p, time_limit=10, milp_options={'free_bounds': False})
    strengthened = solve_exact(p, time_limit=10)
    i = strengthened['info']
    assert i['proven_optimal'] and plain['info']['proven_optimal']
    assert i['objective'] == pytest.approx(plain['info']['objective'], abs=1e-6)
    assert i['free_bounds'][objective] <= i['objective'] + 1e-6
    assert i['best_bound'] == pytest.approx(i['objective'], abs=1e-6)
    assert plain['info']['free_bounds'] is None
    assert audit_reported_solution(p, strengthened)['valid']


def test_non_two_box_fleet_uses_safe_distance_fallback_without_changing_fixed_solver():
    p = tiny()
    assert site_floors(p, physical_bounds(p)) is None
    base = controlled()
    generic = NoBatchInstance(base.network, [replace(o, min_use_time=0) for o in base.orders],
                              base.operating_policy, {'free_assignment': True}, economic_config=base.cost_profile.config)
    generic.fleet.e2_volume_cap = 3 * generic.fleet.container_volume
    floor = bound_info(generic, site_floors(generic, physical_bounds(generic)))
    r = solve_exact(generic, milp_options={'free_bounds': False})
    assert r['info']['proven_optimal'] and floor['total_cost'] <= r['info']['objective'] + 1e-6
    with pytest.raises(ValueError, match='free assignment'):
        build_model(p, free_bounds=True)


def test_constructive_neighborhood_and_disabled_baseline_have_no_optimality_claims():
    p = problems(DATA / 'small/CS4_007.csv')[6].with_options(free_assignment=True)
    new = solve_alns(p, max_time=2, max_iterations=0)
    old = solve_alns(p, max_time=2, max_iterations=0, pool_search=False)
    assert old['info']['supply_evaluations'] == 0 and new['info']['supply_evaluations'] > 0
    assert new['info']['iterations'] == 0 and new['info']['supply_pool'] == 4
    assert new['info']['objective'] == pytest.approx(9.349425381, abs=1e-6)
    assert not new['info']['proven_optimal'] and not new['info']['proven_infeasible']
    assert audit_reported_solution(p, new)['valid']
    with pytest.raises(ValueError, match='pool_search'):
        solve_alns(p, pool_search='false')
