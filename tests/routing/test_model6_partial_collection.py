"""Physical and economic checks for partial pickup of ready, indivisible orders."""
from copy import deepcopy
from dataclasses import replace

import pytest

from cli import no_batch
from experiments.joint_assignment.audit_collection import full_on_same_stops, pickup_stock
from models.common.no_batch import NoBatchInstance, audit_solution
from models.common.no_batch.migration import _pickup_orders
from models.routing.model_6.alns import solve_alns
from models.routing.model_6.alns.evaluator import evaluate
from models.routing.model_6.alns.state import Route, State
from models.routing.model_6.exact import solve_exact
from tests.routing.test_model6_no_batch import codes, tiny


def shared_van():
    base = tiny(pool=3, objective='total_cost', e2_max_trips_per_vehicle=1)
    orders = [replace(base.orders[0], count=2), base.orders[1]]
    config = dict(base.cost_profile.config, cleaning_cost_per_return=.10, container_pool_cost_per_period=.28)
    return NoBatchInstance(base.network, orders, base.operating_policy, base.options, economic_config=config)


def separate_pickups():
    return State(dict(e1=[Route('e1','D',0,[('a','d'),('b','d')]),
                          Route('e1','D',0,[('a','p')]),Route('e1','D',0,[('b','p')])],
                      e2=[Route('e2','S',0,[('a','d'),('a','p'),('b','d'),('b','p')])]))


def test_partial_pickup_leaves_inventory_until_next_truck_and_preserves_cleaning_bill():
    p = shared_van()
    assert p.partial_collection and p.options['partial_collection']
    state = separate_pickups()
    r = evaluate(p,state)['result']
    a = audit_solution(p,r)
    assert a['valid'] and a['periodic_replay']['valid']
    one,two = [t['events'][0] for t in r['e1_trips'][1:]]
    assert one['start'] == r['e2_trips'][0]['return_complete'] < two['start']
    assert (one['quantity'],two['quantity']) == (2,1)
    ledger = {e['time']:e['states'] for e in a['container_ledger']}
    assert ledger[one['start']]['sat_empty:S'] == 1
    assert ledger[two['start']]['sat_empty:S'] == 0
    assert a['terminal_state']['clean'] == 3
    assert a['cost']['components']['cleaning'] == pytest.approx(.30)
    assert a['cost']['components']['container_pool'] == pytest.approx(.84)
    legacy = p.with_options(partial_collection=False)
    assert codes(audit_solution(legacy,r)) == {'E1_INCOMPLETE_COLLECTION'}
    state.routes['e1'][1:] = [Route('e1','D',0,[('a','p'),('b','p')])]
    single = evaluate(legacy,state)['result']
    assert audit_solution(p,single)['cost']['components']['cleaning'] == pytest.approx(.30)
    assert audit_solution(legacy,single)['valid']


def test_shortage_duplicate_unloaded_late_and_missing_are_rejected():
    p = shared_van()
    r = evaluate(p,separate_pickups())['result']
    for field,value,code in [('quantity',1,'QUANTITY_MISMATCH'),('order_ids',['b'],'DUPLICATE_TASK'),
                             ('start',r['e2_trips'][0]['return_complete']-1,'E1_UNAVAILABLE_COLLECTION')]:
        bad = deepcopy(r)
        bad['e1_trips'][1]['events'][0][field] = value
        assert code in codes(audit_solution(p,bad))
    r['e1_trips'].pop()
    assert {'MISSING_TASK','TERMINAL_OUTSTANDING'} <= codes(audit_solution(p,r))


@pytest.mark.parametrize('free', [False,True])
def test_exact_counterexample_one_van_three_boxes_two_box_truck(free):
    # A single van unloads all three boxes at once. No pickup can carry all three.
    base = shared_van()
    base.fleet.e1_volume_cap = 2
    p = base.with_options(free_assignment=free)
    legacy = p.with_options(partial_collection=False)
    old = solve_exact(legacy,time_limit=10)
    assert old['info']['proven_infeasible'] and not old['info']['partial_collection']
    r = solve_exact(p,time_limit=10)
    assert r['info']['proven_optimal'] and r['info']['partial_collection']
    assert audit_solution(p,r)['valid'] and len(r['e2_trips'])==1
    loads = [e['quantity'] for t in r['e1_trips'] for e in t['events'] if e['kind']=='p']
    assert sorted(loads)==[1,2] and r['cost_components']['cleaning']==pytest.approx(.30)
    cold = solve_alns(p,max_iterations=0,max_time=.5)
    assert cold['feasible'] and audit_solution(p,cold)['valid']
    assert len(cold['e2_trips'])==1 and cold['cost_components']['cleaning']==pytest.approx(.30)
    assert codes(audit_solution(legacy,cold))=={'E1_INCOMPLETE_COLLECTION'}
    warm = solve_alns(p,initial_result=r,max_iterations=0,max_time=.5)
    assert warm['info']['partial_collection'] and audit_solution(p,warm)['valid']
    assert warm['info']['objective']==pytest.approx(r['info']['objective'])
    assert 'E1_INCOMPLETE_COLLECTION' in codes(audit_solution(legacy,warm))


def test_quantity_only_migration_and_config_keep_whole_orders():
    p = shared_van()
    assert _pickup_orders(p,['a','b'],1)==['b']
    assert _pickup_orders(p,['a','b'],2)==['a']
    with pytest.raises(ValueError,match='whole orders'):
        _pickup_orders(p,['a'],1)
    full = p.with_options(partial_collection=False,free_assignment=True).assigned({'C':'S'})
    assert not full.partial_collection and not full.with_options(pool_max=3).partial_collection
    with pytest.raises(ValueError,match='whole orders'):
        _pickup_orders(full,['a','b'],1)
    with pytest.raises(ValueError,match='boolean'):
        p.with_options(partial_collection=1)


def test_cli_switches_and_config_precedence(monkeypatch):
    config = dict(model=6,no_batch_options=dict(partial_collection=False))
    fleet = dict(operating_policy=dict(policy_version='no_batch_container_cycle_v1'))
    monkeypatch.setattr(no_batch,'load_routing_case',lambda *args,**kw:(config.copy(),fleet))
    monkeypatch.setattr(no_batch,'run_case',lambda cfg,*args,**kw:cfg['no_batch_options']['partial_collection'])
    assert not no_batch.main([])
    assert no_batch.main(['--partial-collection'])
    assert not no_batch.main(['--full-collection'])
    with pytest.raises(SystemExit):
        no_batch.main(['--partial-collection','--full-collection'])


def test_stock_replay_keeps_simultaneous_pickups_and_sites_separate():
    def row(site,tick,trip):
        return dict(site=site,site_return=10,truck_pickup=tick,truck_back=trip,units=1)
    visits = list(pickup_stock([row('S',10,'A'),row('S',10,'B'),row('S',11,'C'),row('T',10,'A')]))
    assert [(x['available'],x['collected'],x['left'],x['split']) for x in visits] == [
        (3,2,1,1),(1,1,0,0),(1,1,0,0)]
    with pytest.raises(ValueError):
        list(pickup_stock([row('S',9,'A')]))


def test_counterfactual_never_drops_a_visit_or_replaces_the_raw_plan():
    p = shared_van()
    r = evaluate(p,separate_pickups())['result']
    original = deepcopy(r)
    chains = [dict(order=o.id,site=o.satellite,units=o.count,site_return=r['e2_trips'][0]['return_complete'])
              for o in p.orders]
    assert full_on_same_stops(p.with_options(partial_collection=False),r,chains)==('empty_stop',None)
    assert r==original


def test_three_process_comparison_reuses_only_development_joint_tasks():
    from experiments.joint_assignment.compare_collection import instance, plan

    config = plan()
    assert config['arms']==['full','partial'] and config['workers']==3
    assert config['seconds']==6 and config['seed']==42 and config['iterations']==100000
    assert len(config['tasks'])==1260
    assert all(j['policy']=='joint' and 1<=int(j['case'][-2:])<=7 for j in config['tasks'])
    assert not instance(config['tasks'][0]).partial_collection
