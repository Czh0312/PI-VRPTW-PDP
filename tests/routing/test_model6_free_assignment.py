"""Customer assignment, both echelons, conditional collection and shared stock."""
from copy import deepcopy
from dataclasses import replace
from itertools import product
import json

import pytest

from cli.route import main
from experiments.joint_assignment.small import controlled, samples
from models.common.domain.instance import ProblemInstance
from models.common.domain.node import Customer, Satellite
from models.common.no_batch import NoBatchInstance, audit_solution
from models.common.no_batch.audit import audit_reported_solution
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.exact import solve_exact
from models.routing.model_6.exact.model import build_model
from models.routing.model_6.exact.solution import extract_solution
from tests.routing.test_model6_no_batch import codes, tiny


def two_sites(*, same_customer=False, simultaneous=False, nonmetric=False):
    base = tiny()
    nodes = {**base.network.nodes, 'T': Satellite('T', 1, 1, 1),
             'C2': Customer('C2', 2, 1, 0, 1, (0, 120), (0, 120), 'T')}
    fleet = dict(E1_vehicle_count=2, vehicles_per_satellite=2, E1_Qk=10, E1_Ck=10, E2_Qv=10, E2_Cv=10,
                 container_weight=1, container_volume=1)
    network = ProblemInstance(nodes, fleet)
    if nonmetric:
        dist = {i: {j: network.distance(i, j) for j in nodes} for i in nodes}
        dist['D']['T'] = 12
        network = ProblemInstance(nodes, fleet, distance_matrix=dist)
    a, b = base.orders
    b = replace(a if simultaneous else b, id='b', customer='C' if same_customer else 'C2', satellite='T')
    return NoBatchInstance(network, [a, b], base.operating_policy, {**base.options, 'free_assignment': True})


@pytest.mark.parametrize('backend,compact', [('gurobi', False), ('highs', True)])
def test_joint_model_reproduces_enumerated_switch_and_peak(backend, compact):
    base = controlled().with_options(pool_max=2)
    assert not base.free_assignment
    problem = base.with_options(free_assignment=True)
    r = solve_exact(problem, backend=backend, time_limit=15,
                    milp_options={'compact_e2': compact, 'reuse_prefix': compact})
    assert r['info']['proven_optimal'] and r['info']['bound'] == pytest.approx(5.236162178)
    assert r['assignment'] == {'C1': 'B', 'C2': 'B', 'C3': 'A'}
    assert r['container_pool_size'] == 2 and audit_reported_solution(problem, r)['periodic_replay']['valid']
    assert 'FIXED_ASSIGNMENT_MISMATCH' in codes(audit_solution(base, r))
    fixed = problem.assigned(r['assignment'])
    assert not fixed.free_assignment and not fixed.with_options(pool_max=3).free_assignment
    assert audit_reported_solution(fixed, r)['valid']
    assert all(o.satellite == 'B' for o in problem.orders)
    if backend == 'gurobi':
        assert r['info']['gurobi_optimality_tol'] == 1e-9 and not r['info']['mip_start_supplied']
        loose = problem.with_options(pool_max=3)
        assert audit_reported_solution(loose, r)['valid']
        assert solve_exact(loose)['info']['objective'] == pytest.approx(3.537647221)
        assert solve_exact(problem.with_options(pool_max=1))['info']['proven_infeasible']


def test_unusable_input_warehouse_does_not_prune_another_warehouse():
    fixed = controlled(b=1000).with_options(pool_max=2)
    free = fixed.with_options(free_assignment=True)
    assert physical_bounds(fixed)['infeasibility'] and not physical_bounds(free)['infeasibility']
    r = solve_exact(free)
    assert r['info']['proven_optimal'] and set(r['assignment'].values()) == {'A'}
    assert all(t['satellite_id'] == 'A' for t in r['e2_trips'])
    assert all(e['site_id'] == 'A' for t in r['e1_trips'] for e in t['events'])


@pytest.mark.parametrize('case,sites', [('CS3', 'S01-S05-S02'), ('CS3', 'S01-S02-S04'), ('CS4', 'S03-S05-S05')])
def test_fixing_y_recovers_corrected_native_bounds_at_every_cap(case, sites):
    base = next(p for name, p in samples() if name == case)
    assignment = dict(zip([o.customer for o in base.orders], sites.split('-')))
    for cap in (1, 2, 3):
        p = base.with_options(free_assignment=True, pool_max=cap)
        fixed = solve_exact(p.assigned(assignment), time_limit=10)
        m, ctx = build_model(p)
        for customer, site in assignment.items():
            m.eq(ctx['assignment'][customer, site], 1)
        raw = m.solve('gurobi', 10)
        assert raw['status'] == 'OPTIMAL' and fixed['info']['proven_optimal']
        plan = extract_solution(ctx, raw['x'])
        checked = audit_solution(p, plan)
        assert checked['valid'] and plan['assignment'] == assignment
        assert raw['bound'] == pytest.approx(checked['objective'], abs=1e-6)
        assert raw['bound'] == pytest.approx(fixed['info']['objective'], abs=1e-6)


def test_one_customer_cannot_split_its_two_orders_across_warehouses():
    p = two_sites(same_customer=True)
    m, ctx = build_model(p)
    assert set(ctx['assignment']) == {('C', 'S'), ('C', 'T')}
    for oid, s in [('a', 'S'), ('b', 'T')]:
        m.eq(sum(t['assignments'][oid, 'd', s] for t in ctx['routes']['e1']), 1)
    assert m.solve('gurobi', 5)['status'] == 'INFEASIBLE'
    r = solve_exact(p)
    assert r['info']['proven_optimal'] and len(r['assignment']) == 1
    assert {t['satellite_id'] for t in r['e2_trips']} == {r['assignment']['C']}


@pytest.mark.parametrize('second', ['S', 'T'])
@pytest.mark.parametrize('partial', [False, True])
def test_simultaneous_collection_is_local_but_two_trucks_share_the_pool(second,partial):
    p = two_sites(simultaneous=True).with_options(partial_collection=partial)
    m, ctx = build_model(p)
    for i, (oid, site) in enumerate([('a', 'S'), ('b', second)]):
        trip = ctx['routes']['e1'][i]
        m.eq(trip['start'], 0)
        for kind in ('d', 'p'):
            m.eq(trip['assignments'][oid, kind, site], 1)
        m.eq(ctx['times']['e1'][oid, 'p'], 25)
    raw = m.solve('gurobi', 5)
    if second == 'S' and not partial:
        assert raw['status'] == 'INFEASIBLE'
        return
    assert raw['status'] == 'OPTIMAL'
    r = extract_solution(ctx, raw['x'])
    audit = audit_solution(p, r)
    assert audit['valid'] and audit['minimum_pool_for_schedule'] == 2
    assert 'POOL_LIMIT' in codes(audit_solution(p.with_options(pool_max=1), r))


def test_clean_box_can_be_reissued_on_the_same_tick_to_another_warehouse():
    p = two_sites().with_options(pool_max=1)
    m, ctx = build_model(p, compact_e2=True, reuse_prefix=True)
    for i, (oid, site) in enumerate([('a', 'S'), ('b', 'T')]):
        for kind in ('d', 'p'):
            m.eq(ctx['routes']['e1'][i]['assignments'][oid, kind, site], 1)
    m.eq(ctx['routes']['e1'][1]['start'], ctx['clean']['a'])
    raw = m.solve('gurobi', 5)
    assert raw['status'] == 'OPTIMAL'
    r = extract_solution(ctx, raw['x'])
    audit = audit_solution(p, r)
    assert audit['valid'] and audit['minimum_pool_for_schedule'] == 1
    assert audit['periodic_replay']['cycles'] == 2


def test_nonmetric_e1_matches_enumeration_and_unused_site_has_no_fixed_fee():
    p = two_sites(nonmetric=True)
    p = NoBatchInstance(p.network, p.orders, p.operating_policy, dict(free_assignment=True, objective='total_cost'),
                        economic_config={**p.cost_profile.config, 'e2_vehicle_cost_per_cycle': 3})
    fixed = [solve_exact(p.assigned(dict(zip(('C', 'C2'), sites)))) for sites in product(p.satellites, repeat=2)]
    r = solve_exact(p, milp_options={'compact_e2': True})
    assert all(x['info']['proven_optimal'] for x in [r, *fixed])
    assert not r['info']['grouped_e1_visits']
    assert r['info']['objective'] == pytest.approx(min(x['info']['objective'] for x in fixed))
    assert r['cost_components']['e2_vehicles'] == 3


def test_one_warehouse_and_min_pool_reduce_to_fixed_domain():
    p = tiny(objective='min_pool').with_options(transport_budget=.61)
    fixed = solve_exact(p)
    r = solve_exact(p.with_options(free_assignment=True))
    assert fixed['info']['proven_optimal'] and r['info']['proven_optimal']
    assert r['assignment'] == {'C': 'S'}
    assert fixed['info']['objective'] == r['info']['objective'] == 1
    assert solve_exact(p.with_options(free_assignment=True, transport_budget=.01))['info']['proven_infeasible']


def test_audit_checks_declared_ownership_against_both_layers():
    p = controlled().with_options(free_assignment=True, pool_max=2)
    r = solve_exact(p)
    for malformed in [None, {'C1': 'A'}, {**r['assignment'], 'extra': 'B'}, {**r['assignment'], 'C3': 'X'}]:
        assert 'INVALID_ASSIGNMENT' in codes(audit_solution(p, {**r, 'assignment': malformed}))
    assert 'INVALID_ASSIGNMENT' in codes(audit_solution(p, {k: v for k, v in r.items() if k != 'assignment'}))
    for layer in ['e1', 'e2']:
        bad = deepcopy(r)
        if layer == 'e1':
            record, key = bad['e1_trips'][0]['events'][0], 'site_id'
        else:
            record, key = bad['e2_trips'][0], 'satellite_id'
        record[key] = 'B' if record[key] == 'A' else 'A'
        assert 'WRONG_SATELLITE' in codes(audit_solution(p, bad))


def test_alns_shares_budget_and_rechecks_warm_assignment():
    p = controlled().with_options(free_assignment=True, pool_max=2)
    r = solve_alns(p, max_time=2, max_iterations=50)
    assert r['info']['iterations'] <= 50 and r['info']['assignment_candidates'] > 1
    assert r['assignment'] == {'C1': 'B', 'C2': 'B', 'C3': 'A'}
    assert not r['info']['proven_optimal'] and not r['info']['proven_infeasible']
    assert audit_reported_solution(p, r)['valid']
    warm = solve_alns(p, max_time=.01, max_iterations=0, initial_result=r)
    assert warm['info']['objective'] <= r['info']['objective'] + 1e-6
    assert warm['info']['warm_start_objective'] == r['info']['objective']
    with pytest.raises(ValueError, match='Missing customer'):
        solve_alns(p, initial_result={k: v for k, v in r.items() if k != 'assignment'})
    with pytest.raises(ValueError, match='audit'):
        solve_alns(p, initial_result={**r, 'assignment': dict.fromkeys(r['assignment'], 'A')})


def test_fixed_cycle_plan_can_seed_a_free_search_without_changing_its_routes():
    from models.common.no_batch.migration import migrate_cycle_result
    from tests.routing.test_unrestricted_work_window import daily_problem, solve
    old = daily_problem(3)
    source = solve(old, 'alns')
    p, result = migrate_cycle_result(old, source, options={'free_assignment': True})
    assert result['assignment'] == {o.customer: o.satellite for o in old.orders}
    assert p.free_assignment and audit_solution(p, result)['valid']
    assert solve_alns(p, max_time=.05, max_iterations=0, initial_result=result)['feasible']


def test_free_assignment_cli_preserves_distinct_input_and_selected_sites(tmp_path):
    path = tmp_path / 'free'
    r = main(['--model', '6', '--case', 'data/jakarta/small/CS4_007.csv', '--solver', 'alns',
              '--free-assignment', '--time', '2', '--iterations', '0', '--no-snapshot', '--output', str(path)])
    manifest = json.loads((path / 'manifest.json').read_text())
    assert manifest['assignment_mode'] == 'free' and manifest['options']['free_assignment']
    assert 'order_satellites' not in manifest and len(manifest['input_order_satellites']) == 7
    assert r['feasible'] and len(r['assignment']) == 7
    assert json.loads((path / 'result.json').read_text())['assignment'] == r['assignment']


def test_invalid_options_and_fixed_site_enhancements_are_rejected():
    with pytest.raises(ValueError, match='free_assignment'):
        tiny().with_options(free_assignment='false')
    for opt in ('segment_network', 'mileage_bounds'):
        with pytest.raises(ValueError, match='fixed assignment'):
            solve_exact(tiny().with_options(free_assignment=True), milp_options={opt: True})
