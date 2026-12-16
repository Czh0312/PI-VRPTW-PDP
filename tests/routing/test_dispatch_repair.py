"""Seed-free unit checks and frozen seed-42 regression witnesses. No holdout loading."""
from collections import Counter
from copy import deepcopy
from math import inf

import pytest

from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from experiments.joint_assignment.audit_dispatch import metrics, patterns
from experiments.joint_assignment.compare_dispatch import BASE, instance, read, scope
from experiments.joint_assignment.dispatch_v2 import (
    _cuts, evaluate, locked_seed, paired_orders, replenish, Route,
)
from experiments.joint_assignment.diagnose_dispatch import same_tours
from experiments.joint_assignment.report_dispatch import compare
from experiments.joint_assignment.verify_strict import trace


@pytest.fixture(scope='module')
def jobs():
    return {j['key']:j for j in read(BASE/'plan.json')['tasks'] if scope(j)}


def test_declared_panel(jobs):
    assert len(jobs)==1020
    assert len({j['case'] for j in jobs.values()})==105
    assert all(j['seed']==42 and j['seconds']==6 and 1<=int(j['case'][-2:])<=7 for j in jobs.values())


@pytest.mark.parametrize('prefix',['strict_CS2_050_R03','ratio2_CS1_050_R01'])
@pytest.mark.parametrize('cap',[25,30])
def test_replenish_respects_paid_warehouse_and_inventory(jobs,prefix,cap):
    j = jobs[f'{prefix}_{cap}_sequential']
    prior = read(BASE/'transport'/(prefix+'.json'))['result']
    original = deepcopy(prior)
    p = instance(j).with_options(pool_max=cap).assigned(prior['assignment'])
    assert len(set(prior['assignment'].values()))==1 and prior['container_pool_size']==50
    assert not list(replenish(p,prior,0))
    for i,st in enumerate(replenish(p,prior,inf)):
        assert i<25
        value = evaluate(p,st)
        if value and value['result']['feasible']:
            r = value['result']
            assert st.reuse and r['container_pool_size']<=cap
            a = audit_solution(p,r,repeat=True)
            assert a['valid'] and a['periodic_replay']['valid'] and a['periodic_replay']['cycles']==2
            assert len(trace(p,r,'probe'))==50 and input_assignment(p)==prior['assignment']
            break
    else:
        pytest.fail('No paid-map reconstruction')
    assert prior==original


def test_locked_seed_refuses_changed_map(jobs):
    j = jobs['strict_CS2_050_R03_25_sequential']
    p = instance(j).with_options(pool_max=25)
    prior = read(BASE/'transport/strict_CS2_050_R03.json')['result']
    with pytest.raises(ValueError,match='Changed paid assignment'):
        locked_seed(p,prior,inf,1,Counter())


def test_indivisible_van_loads_and_mixed_counts():
    out = [(0,'a',(),2),(1,'b',(),2),(2,'c',(),1)]
    assert _cuts(out,2,5)==[(0,1,2,3)]
    assert not _cuts(out,1,5)


def test_unpaired_visits_cannot_be_relabelled():
    route = Route('e2','S01',0,[('a','d'),('b','d'),('c','p'),('a','p')])
    assert not paired_orders(route)


def test_cs5_regression_shorter_tours_retain_trucks_and_customers(jobs):
    key = 'strict_CS5_050_R04_25_joint'
    r = read(BASE/'routes'/(key+'.json'))['result']
    old = deepcopy(r)
    p = instance(jobs[key]).with_options(pool_max=25).assigned(r['assignment'])
    solution,details = same_tours(p,r)
    assert solution and details['saving']>0 and old==r
    assert patterns(solution)['ddpp']<patterns(r)['ddpp']
    def groups(rec,layer):
        def shape(t):
            ids = [(oid,e['kind']) for e in t['events'] for oid in
                   (e['order_ids'] if layer=='e1' else [e['order_id']])]
            return (t['vehicle_id'],t.get('satellite_id'),tuple(sorted(ids)))
        return Counter(shape(t) for t in rec[layer+'_trips'])
    assert all(groups(solution,k)==groups(r,k) for k in ('e1','e2'))
    assert len(trace(p,solution,key))==50
    assert solution['audit']['periodic_replay']['cycles']==2


def test_budget_checks_do_not_ignore_the_freight_charge():
    job = dict(key='check')
    record = dict(solver_seconds=3.,first_seconds=3.,result={'info':{'dispatch':
                  dict(search_seconds=3.,reserved=.1)}})
    with pytest.raises(ValueError):
        metrics(job,record,'v2')


def test_unmatched_records_are_not_cost_wins():
    record = dict(scenario='strict',case='sample',orders='7',hub='CS1',pct='50',cap='4',arm='v2')
    pair = list(compare([dict(record,key='s',policy='sequential',objective=''),
                         dict(record,key='j',policy='joint',objective='10')]))[0]
    assert pair['result']=='right_only' and pair['gain'] is None
