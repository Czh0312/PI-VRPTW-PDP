"""Window construction, aggregate arcs, cumulative reuse cuts and distance floors."""
from dataclasses import replace
from itertools import permutations
from time import perf_counter

import pytest

from models.common.no_batch import NoBatchInstance, audit_solution, load_instance
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.window_seeds import _components, window_seeds
from models.routing.model_6.exact import solve_exact
from models.routing.model_6.exact.formulation import build_model
from models.routing.model_6.exact.mileage import _mileage, _profile, mileage_limits
from tests.routing.test_gurobi_physical_limits import pair
from tests.routing.test_model6_no_batch import tiny
from tools.configuration.loader import load_routing_case


def case(key):
    return load_instance(*load_routing_case(key, model=6, use_pool_config=False))


def test_overlapping_and_touching_windows_form_one_component():
    template = tiny().orders[0]
    orders = [replace(template, id=str(i), delivery_window=w)
              for i,w in enumerate(((10,16), (4,10), (19,20), (6,9)))]
    assert [[o.id for o in group] for group in _components(orders)] == [['1','3','0'],['2']]


@pytest.mark.parametrize('key', ['M02','L03','L04','L06','L07'])
def test_window_seeds_use_native_order_actions_and_wash_times(key):
    p = case(key)
    state = next(window_seeds(p, perf_counter()+15))
    result = evaluate(p, state)
    assert result and result['result']['feasible'] and state.reuse
    assert all(result['clean'][a] <= result['issue'][b] for a,b in state.reuse)
    audit = audit_solution(p, result['result'])
    assert audit['valid'] and audit['periodic_replay']['valid']
    assert result['result']['batch_mode'] == 'no_batch'
    assert not state.initial_loads
    assert p.pool_max == p.total


def test_seed_guards_and_restricted_resources():
    p = case('M01')
    assert not list(window_seeds(p, 0))
    for variant in (p.with_options(objective='transport'), p.with_options(objective='min_pool'),
                    p.with_options(pool_max=0)):
        assert not list(window_seeds(variant, perf_counter()+2))
    p.fleet.e1_weight_cap = 0
    assert not list(window_seeds(p, perf_counter()+2))


@pytest.mark.parametrize('prefix', [False,True])
@pytest.mark.parametrize('compact', [False,True])
@pytest.mark.parametrize('delivery,cap,boxes', [(29,1,None),(29,2,2),(30,1,1),(31,2,1)])
def test_all_expressions_preserve_reuse_boundary(prefix, compact, delivery, cap, boxes):
    p = pair(delivery, cap)
    options = dict(compact_e2=compact, reuse_prefix=prefix, mileage_bounds=True, threads=1)
    r = solve_exact(p, time_limit=10, seed=42, milp_options=options)
    i = r['info']
    assert i['compact_e2'] is compact and i['reuse_prefix'] is prefix
    assert i['objective_mode'] == 'total_cost' and not i['mip_start_supplied']
    if boxes is None:
        assert i['proven_infeasible'] and not r['feasible']
    else:
        assert i['proven_optimal'] and r['audit']['periodic_replay']['valid']
        assert i['objective'] == pytest.approx(5.62 if boxes == 1 else 10.32)
        assert r['container_pool_size'] == boxes


@pytest.mark.parametrize('mode,expected', [('min_pool',1), ('transport',.3), ('total_cost',5.62)])
def test_other_objectives_and_one_vehicle(mode, expected):
    p = tiny(objective=mode)
    r = solve_exact(p, time_limit=10, milp_options=dict(compact_e2=True, reuse_prefix=True,
                                                       mileage_bounds=True))
    assert r['info']['proven_optimal']
    assert r['info']['objective'] == pytest.approx(expected)
    assert r['audit']['valid'] and r['audit']['periodic_replay']['valid']


def test_no_switch_can_relax_a_budget_or_vehicle_limit():
    p = tiny(pool=1, objective='total_cost')
    for case_p in (p.with_options(transport_budget=.3), p.with_options(e1_max_trips_per_vehicle=1)):
        r = solve_exact(case_p, time_limit=10, milp_options=dict(compact_e2=True, reuse_prefix=True,
                                                                 mileage_bounds=True))
        assert r['info']['proven_infeasible']


def test_aggregate_arcs_cannot_join_two_different_trips():
    m, ctx = build_model(tiny(), compact_e2=True, reuse_prefix=True)
    r0, r1 = ctx['routes']['e2'][:2]
    assert r0['arcs'] is r1['arcs']
    a, b = ('a','d'), ('b','d')
    m.eq(r0['assignments'][a], 1)
    m.eq(r1['assignments'][b], 1)
    m.eq(r0['arcs'][a,b], 1)
    assert m.solve('gurobi', 10, seed=42)['status'] == 'INFEASIBLE'


def test_prefixes_are_continuous_and_shrink_the_position_cuts():
    p = case('M01')
    old, _ = build_model(p, compact_e2=False, reuse_prefix=False)
    new, ctx = build_model(p)
    assert ctx['compact_e2'] and ctx['reuse_prefix']
    assert len(new.variables) < len(old.variables)
    assert len(new.rows) < len(old.rows)
    assert sum(len(t) for t,_,_ in new.rows) < sum(len(t) for t,_,_ in old.rows)
    prefixes = [v for v in new.variables if v[0].startswith('prefix_')]
    assert prefixes and all(v[1:] == (0.,1.,False) for v in prefixes)


@pytest.mark.parametrize('name', ['compact_e2','reuse_prefix','mileage_bounds'])
def test_switches_do_not_coerce_strings(name):
    with pytest.raises(ValueError):
        solve_exact(tiny(), milp_options={name: 'no'})


def test_directed_nonmetric_shortcuts_and_closed_tour_floor():
    p = case('M02')
    sites = sorted({o.satellite for o in p.orders})
    assert len(sites) == 3
    costs = {(a,b): float((i*5 + j*7) % 11 + 1) if a != b else 0.
             for i,a in enumerate([p.depot]+sites) for j,b in enumerate([p.depot]+sites)}
    costs[p.depot, sites[0]] = 1000.
    p.distance = lambda a,b: costs[a,b]
    p.fleet.e1_weight_cap = 1e6
    p.fleet.e1_volume_cap = 1e6
    profile = _profile(p, p.depot, p.orders, 'e1')
    for order in permutations(sites):
        path = [p.depot, *order, p.depot]
        assert _mileage(profile, p.total) <= sum(costs[a,b] for a,b in zip(path, path[1:])) + 1e-7


def test_each_size_including_small_pool_keeps_its_mileage_bound():
    p = tiny(objective='total_cost')
    by_pool, vans = mileage_limits(p, 1)
    assert by_pool[1] == pytest.approx(4.)
    assert by_pool[2] == pytest.approx(2.)
    assert vans == pytest.approx(2.)
    assert mileage_limits(p.with_options(pool_max=0), 1) is None


def test_relocation_filter_matches_full_repricing_on_directed_arcs():
    from models.routing.model_6.alns.construction import local_windows_ok
    from models.routing.model_6.alns.neighborhoods import _shorter_routes
    from models.routing.model_6.alns.state import Route, State, capacity_ok, route_distance
    p = case('M01')
    state = next(window_seeds(p, perf_counter()+10))
    vans = state.routes['e2']
    ids = {s:i for i,s in enumerate(p.network.nodes)}
    p.distance = lambda a,b: 0. if a == b else float(1 + (ids[a]*7 + ids[b]*13) % 31)
    state = State(dict(e1=[], e2=vans))
    measured = list(_shorter_routes(p, state, float('inf')))
    expected = []
    for i, source in enumerate(vans):
        for j, action in enumerate(source.actions):
            remaining = source.actions[:j] + source.actions[j+1:]
            shorter = Route('e2',source.base,source.vehicle,remaining)
            saved = route_distance(p, source) - (route_distance(p,shorter) if remaining else 0.)
            for k, target in enumerate(vans):
                if target.base != source.base:
                    continue
                partial = remaining if k == i else target.actions
                for pos in range(len(partial)+1):
                    sequence = partial[:pos]+[action]+partial[pos:]
                    trial = Route('e2',target.base,target.vehicle,sequence)
                    change = route_distance(p,trial)-route_distance(p,target)-(saved if i != k else 0.)
                    if change < -1e-7 and capacity_ok(p, trial) and local_windows_ok(p,trial):
                        updates = ((k,sequence),) if k == i else ((i,remaining),(k,sequence))
                        expected.append((change*p.distance_cost['e2'],'e2',updates))
    assert expected and measured == expected


def test_infeasible_pool_and_zero_cleaning_have_no_spurious_links():
    p = tiny(objective='total_cost', cleaning_duration=0)
    for compact in (False, True):
        opt = dict(compact_e2=compact, reuse_prefix=compact, mileage_bounds=compact)
        r = solve_exact(p.with_options(pool_max=0), time_limit=10, milp_options=opt)
        assert r['info']['proven_infeasible']
        r = solve_exact(p, time_limit=10, milp_options=opt)
        assert r['info']['proven_optimal'] and r['audit']['periodic_replay']['valid']
        assert r['info']['objective'] == pytest.approx(5.62)
