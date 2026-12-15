"""Gurobi may select a path of local trips or the original, full M6 formulation."""
from dataclasses import replace
from time import perf_counter

import pytest

from models.common.no_batch import NoBatchInstance, audit_solution, load_instance
from models.routing.model_6.exact import solve_exact
from models.routing.model_6.exact.formulation import build_model
from models.routing.model_6.exact.linear import Expr
from models.routing.model_6.exact.segments import _graph, _cost, unpack
from models.routing.model_6.exact.solution import extract_solution
from tests.routing.test_model6_no_batch import tiny
from tests.routing.test_gurobi_physical_limits import pair
from tools.configuration.loader import load_routing_case


def _paths(graph):
    by_state = {}
    for src, dst, segment in graph:
        by_state.setdefault(src, []).append((dst, segment))

    def walk(node):
        if node not in by_state:
            yield []
        else:
            for to, segment in by_state[node]:
                for rest in walk(to):
                    yield [(node, to, segment)] + rest
    yield from walk(graph[0][0])


def _replay(p, path):
    chosen = [(Expr(constant=1), item) for _, _, item in path]
    result = unpack(dict(model=6, policy_version=p.operating_policy.policy_version,
                         e1_trips=[], e2_trips=[]), chosen, [])
    audit = audit_solution(p, result)
    assert audit['valid'] and audit['periodic_replay']['valid'], audit['errors']
    assert audit['minimum_pool_for_schedule'] == path[-1][1][2]
    rates = p.cost_profile
    fixed = sum(rates.constant_cost(p.total, returned=p.total).values())
    charges = [_cost(p, data, v[2]-u[2]) for u, v, data in path]
    assert sum(km for km, _ in charges) == pytest.approx(audit['transport_cost'])
    assert fixed + sum(cost for _, cost in charges) == pytest.approx(audit['objective'])


@pytest.mark.parametrize('case', ('L03', 'L04', 'L06', 'L07'))
def test_each_network_path_is_clean_at_join_and_billed_once(case):
    p = load_instance(*load_routing_case(case, model=6, use_pool_config=False))
    graph = _graph(p, perf_counter()+10)
    assert graph
    for path in _paths(graph):
        assert len(path) >= 2
        _replay(p, path)


def test_gurobi_has_one_cold_unrestricted_call(monkeypatch):
    import gurobipy as gp
    calls = []
    native = gp.Model.optimize

    def checked(model, *args, **kwargs):
        assert not args and not kwargs
        assert model.NumStart == 0
        switch = model.getVarByName('use_individual_arcs')
        assert (switch.LB, switch.UB) == (0, 1)
        calls.append(model.ModelName)
        return native(model)

    monkeypatch.setattr(gp.Model, 'optimize', checked)
    result = solve_exact(pair(30, 1), time_limit=10, milp_options={'segment_network': True})
    assert calls == ['model6_no_batch']
    info = result['info']
    assert info['proven_optimal'] and info['segment_count'] >= 2
    assert not info['restricted_trip_domain'] and not info['mip_start_supplied']
    assert info['objective'] == pytest.approx(5.62) and info['bound'] == pytest.approx(5.62)
    assert info['solution_count'] and result['audit']['periodic_replay']['valid']


@pytest.mark.parametrize('active', [0, 1])
def test_either_representation_can_return_the_same_valid_schedule(active):
    p = pair(30, 1)
    m, ctx = build_model(p, segment_network=True, compact_e2=True, reuse_prefix=True, mileage_bounds=True)
    free, _ = ctx['segment_network']
    m.eq(free, active)
    raw = m.solve('gurobi', 10)
    assert raw['status'] == 'OPTIMAL'
    checked = audit_solution(p, extract_solution(ctx, raw['x']))
    assert checked['valid'] and checked['periodic_replay']['valid']
    assert m.objective.value(raw['x']) == pytest.approx(checked['objective'])
    assert ctx['pool'].value(raw['x']) == pytest.approx(1)
    assert ctx['transport_cost'].value(raw['x']) == pytest.approx(.6)

def test_cheaper_unconstrained_trips_survive_auxiliary_network():
    # With a high trip fee, waiting in one vehicle all day beats two departures.
    base = tiny(objective='total_cost')
    rates = dict(base.cost_profile.config, e1_trip_cost=100, e2_trip_cost=50)
    p = NoBatchInstance(base.network, base.orders, base.operating_policy, base.options,
                        economic_config=rates)
    new = solve_exact(p, time_limit=10, milp_options={'segment_network': True})
    old = solve_exact(p, time_limit=10, milp_options={'segment_network': False})
    assert new['info']['segment_count'] and old['info']['segment_count'] == 0
    assert old['info']['proven_optimal'] and new['info']['proven_optimal']
    assert new['info']['objective'] == pytest.approx(old['info']['objective'])
    assert new['info']['selected_formulation'] == 'arcs'
    assert len(new['e1_trips']) == len(new['e2_trips']) == 1


def test_vehicle_turnaround_release_and_work_charges():
    base = tiny(objective='total_cost', e1_turnaround_time=12, e2_turnaround_time=23)
    rates = dict(base.cost_profile.config, e1_work_cost_per_minute=.25, e2_work_cost_per_minute=.51,
                 e1_trip_cost=3, e2_trip_cost=4, container_pool_cost_per_period=9)
    orders = [base.orders[0], replace(base.orders[1], release_time=46)]
    p = NoBatchInstance(base.network, orders, base.operating_policy, base.options, economic_config=rates)
    graph = _graph(p, perf_counter()+5)
    assert graph
    for path in _paths(graph):
        assert path[-1][2].trucks[0]['loading_start'] >= 46
        _replay(p, path)


def test_network_cannot_bypass_price_limits_or_a_tight_stockout():
    for p in (pair(30, 1).with_options(transport_budget=.59), pair(29, 1)):
        r = solve_exact(p, time_limit=10, milp_options={'segment_network': True})
        assert r['info']['proven_infeasible'] and not r['feasible']
    with pytest.raises(ValueError):
        solve_exact(tiny(), milp_options={'segment_network': 'on'})


def test_no_network_is_required_if_there_is_no_feasible_column():
    p = pair(30, 1)
    assert not _graph(p, 0)
    assert not _graph(p.with_options(e1_max_trips_per_vehicle=1), perf_counter()+10)
    assert not _graph(p.with_options(pool_max=0), perf_counter()+10)
    assert not _graph(pair(29, 1), perf_counter()+10)
    p.fleet.e2_weight_cap = .1
    assert not _graph(p, perf_counter()+10)


@pytest.mark.parametrize('case', ('CS1_050', 'CS2_050', 'CS3_050', 'CS4_050', 'CS5_050'))
def test_real_rates_charge_reused_vehicles_once_and_bound_work(case):
    from models.routing.model_6.exact.segments import _operation_floor
    from tools.data.build_jakarta import ROOT
    config, fleet = load_routing_case(ROOT / 'large' / (case + '.csv'), model=6)
    p = load_instance({**config, 'economic_config': str(ROOT / 'economic.json')}, fleet)
    limit = _operation_floor(p)
    assert limit > 0
    graph = _graph(p, perf_counter()+10)
    assert graph
    for path in _paths(graph):
        _replay(p, path)
        vehicle_ids = {(k, t.get('satellite_id'), t['vehicle_id'])
                       for _, _, item in path for k, trips in enumerate((item.trucks, item.vans))
                       for t in trips}
        assert sum(sum(item.new_vehicles) for _, _, item in path) == len(vehicle_ids)
        assert sum(cost - travel for travel, cost in
                   (_cost(p, s, v[2]-u[2]) for u, v, s in path)) >= limit - 1e-6


def test_sparse_gurobi_rows_preserve_senses_and_column_order():
    import gurobipy as gp
    from models.routing.model_6.exact.linear import _load_sparse_rows
    with gp.Model() as model:
        model.Params.OutputFlag = 0
        model.Params.Threads = 1
        model.Params.Seed = 42
        a, b = model.addVar(), model.addVar()
        # Include a range, an equality and a row crossing the block boundary.
        rows = [({0: 1.}, 1., 3.), ({1: 1., 0: 1.}, 5., 5.)]
        rows.extend([({1: 1.}, 0., float('inf'))] * (8192-len(rows)))
        rows.append(({0: 2.}, -float('inf'), 4.))
        _load_sparse_rows(model, rows, lambda: None)
        model.setObjective(b)
        model.optimize()
        assert model.Status == gp.GRB.OPTIMAL and model.NumConstrs == len(rows)+1
        assert (a.X, b.X) == pytest.approx((2., 3.))


@pytest.mark.parametrize('objective', ['transport', 'min_pool', 'total_cost'])
def test_switch_preserves_other_objectives_and_native_proof(objective):
    p = tiny(objective=objective)
    a, b = [solve_exact(p, time_limit=10, milp_options={'segment_network': value})
            for value in (False, True)]
    assert a['info']['proven_optimal'] and b['info']['proven_optimal']
    assert b['info']['common_floor'] <= a['info']['objective'] + 1e-6
    assert a['info']['objective'] == pytest.approx(b['info']['objective'])
    assert b['info']['native_objective'] == pytest.approx(b['audit']['objective'])
