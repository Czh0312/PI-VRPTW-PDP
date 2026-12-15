"""Deterministic physical certificates for the current per-period objective.

All expected values below follow from the raw capacities, service windows
and rates. Production evaluation and solver routines do not set the answers.
"""
from dataclasses import replace

import pytest

from models.common.cycle.instance import Order
from models.common.cycle.policy import MultiBatchPolicy
from models.common.cycle.single_batch_cost import SingleBatchCostInstance
from models.common.domain.instance import ProblemInstance
from models.common.domain.node import Customer, Depot, Satellite
from models.common.no_batch import NoBatchInstance
from models.routing.service import solve_routing
from tests.routing.test_model6_no_batch import tiny
from tools.configuration.loader import load_json


@pytest.fixture
def direct_call(monkeypatch):
    import gurobipy as gp
    calls = []
    original = gp.Model.optimize

    def checked(model, *args, **kwargs):
        assert not args and not kwargs
        model.update()
        assert model.NumStart == 0
        calls.append(model.ModelName)
        return original(model)

    monkeypatch.setattr(gp.Model, 'optimize', checked)
    yield
    assert len(calls) == 1, calls


@pytest.mark.parametrize("model", [1, 2, 3, 4])
def test_two_satellites_one_order_cost(model, direct_call):
    """The closest satellite to the client need not minimize weighted distance."""
    nodes = {'D': Depot('D', 0, 0), 'S': Satellite('S', 9, 0, 1),
             'T': Satellite('T', 1, 0, 1),
             'C': Customer('C', 10, 0, 0, 1, (0, 60), (30, 70), 'S')}
    network = ProblemInstance(nodes, dict(E1_vehicle_count=1, vehicles_per_satellite=1,
        E1_Qk=10, E1_Ck=10, E2_Qv=10, E2_Cv=10, container_weight=2, container_volume=1, speed=1))
    policy = MultiBatchPolicy.from_config(dict(policy_version='multi_batch_cutoff_v1',
        cycle_start=0, cycle_end=150, time_tick_seconds=60, container_pool_size=1,
        batches=[dict(id='b1', delivery_duration=80, return_duration=60)],
        cleaning_duration=5, e1_load_time=1, e2_dispatch_prep_time=1,
        depot_return_unload_time=1, e2_return_unload_time=1, e2_max_trips_per_vehicle=1))
    order = Order('order','C','S','b1',1,1,(0,60),(30,70),1,2)
    p = SingleBatchCostInstance(network, [order], policy, load_json('data/basetest/economic.json'), model=model)
    # One trip per level suffices. A reusable box can be collected by
    # waiting at the customer and at the transfer satellite respectively.
    travel = {'S': .1*18 + .05*2, 'T': .1*2 + .05*18}
    site = 'S' if model in (1,3) else min(travel,key=travel.get)
    expected = travel[site] + 5 + (.01 if model in (3,4) else 0)
    r = solve_routing(model=model, problem=p, method='exact', exact_time=10, seed=42)
    assert r['info']['proven_optimal'] and r['audit']['periodic_replay']['valid'], r['info']
    assert r['info']['objective'] == pytest.approx(expected)
    assert r['info']['best_bound'] == pytest.approx(expected)
    assert {t['satellite_id'] for t in r['e2_trips']} == {site}


def pair(second_delivery, cap):
    base = tiny(pool=cap, objective='total_cost')
    a,b = base.orders
    times = (second_delivery,second_delivery)
    orders = [replace(a,delivery_window=(10,10),pickup_window=(13,13)),
              replace(b,delivery_window=times,pickup_window=(second_delivery+3,)*2)]
    return NoBatchInstance(base.network, orders, base.operating_policy, base.options,
                           economic_config=load_json('data/basetest/economic.json'))


@pytest.mark.parametrize("delivery, cap, boxes", [(29,1,None),(29,2,2),(30,1,1),(30,2,1),(31,2,1)])
def test_m6_reuse_boundary_from_raw_clock(delivery, cap, boxes, direct_call):
    # After pickup at 13: service, travel, unload, E1 service, travel, unload,
    # then wash for 5 minutes. The first box is clean at 24. Relaying it
    # takes 2+1+1+1+1 = 6 minutes. One minute earlier forces two boxes.
    assert 13 + 6 + 5 + 6 == 30
    p = pair(delivery, cap)
    r = solve_routing(model=6, problem=p, method='exact', exact_backend='gurobi',
                      exact_time=10, seed=42)
    i = r['info']
    assert i['backend'] == 'gurobi'
    assert i['gurobi_build_seconds'] >= 0 and i['mip_runtime'] >= 0
    assert i['gurobi_variables'] == i['variables'] and not i['mip_start_supplied']
    if not boxes:
        assert i['proven_infeasible'] and not r['feasible'], i
        return
    # With one box both levels need two round trips. Two boxes fit together
    # and can be handed out and collected in a single visit to the customer.
    trips = 2 if boxes == 1 else 1
    expected = boxes * 5 + .02 + trips * (.1*2 + .05*2)
    assert i['proven_optimal'] and r['audit']['periodic_replay']['valid'], i
    assert r['container_pool_size'] == boxes
    assert i['objective'] == pytest.approx(expected)
    assert i['bound'] == pytest.approx(expected)


def test_pool_sweep_compares_selected_objective_and_rechecks_feasibility():
    from cli.no_batch import share_frontier_incumbents
    from models.routing.model_6.alns.evaluator import evaluate
    from models.routing.model_6.alns.state import Route, State
    from tests.routing.test_model6_no_batch import hand_result
    p = pair(30, 2)
    joint = State(dict(e1=[Route('e1','D',0,[('a','d'),('b','d'),('a','p'),('b','p')])],
                       e2=[Route('e2','S',0,[('a','d'),('a','p'),('b','d'),('b','p')])]))
    cheap_trip = evaluate(p,joint)['result']
    low_stock = hand_result(p.with_options(pool_max=1))
    assert cheap_trip['audit']['transport_cost'] < low_stock['audit']['transport_cost']
    assert cheap_trip['audit']['objective'] > low_stock['audit']['objective']
    rows = [dict(pool_cap=cap, actual_pool=r['container_pool_size'],
                 transport_cost=r['audit']['transport_cost'], objective_value=r['audit']['objective'],
                 status='FEASIBLE', proven_optimal=False, proven_infeasible=False)
            for cap,r in [(2,cheap_trip),(1,low_stock)]]
    shared = share_frontier_incumbents(p,rows,[cheap_trip,low_stock])
    assert shared[0]['actual_pool']==1
    assert shared[0]['objective_value']==pytest.approx(5.62)
    assert shared[0]['transport_cost']==pytest.approx(.6)
    assert shared[0]['source_pool_cap']==1 and not shared[0]['proven_optimal']
    assert shared[0]['search_objective_value']==pytest.approx(10.32)


def test_pool_sweep_uses_the_regular_objective_by_default(monkeypatch):
    from cli import no_batch
    monkeypatch.setattr(no_batch,'run_case',lambda config, fleet, **kw:config)
    for args in (['--pool-caps','7','5'], ['--frontier']):
        cfg = no_batch.main(['--case','S01','--solver','exact',*args])
        assert cfg['no_batch_options']['objective']=='total_cost'
        assert cfg['exact_backend']=='gurobi'


def test_published_cost_must_match_schedule_but_warm_starts_reprice():
    from copy import deepcopy
    from models.common.no_batch.audit import audit_reported_solution
    from models.routing.model_6.alns.warm_start import prepare_warm_start
    p = pair(30, 2)
    r = solve_routing(model=6, problem=p, method='exact', exact_time=10, seed=42)
    assert r['info']['backend']=='gurobi'
    assert audit_reported_solution(p,r)['valid']
    for change in ['objective','rate','distance','components','pool']:
        damaged = deepcopy(r)
        if change=='objective':
            damaged['info']['objective'] = 0
        elif change=='rate':
            damaged['economic_profile_hash'] = 'stale'
        elif change=='distance':
            damaged['total_distance'] += 1
        elif change=='components':
            damaged['cost_components']['container_pool'] += 1
        else:
            damaged['container_pool_size'] = 2
        assert not audit_reported_solution(p,damaged)['valid']
    r['info']['objective'] = -1000
    _, rep = prepare_warm_start(p,r)
    assert rep['objective'] == pytest.approx(5.62)
