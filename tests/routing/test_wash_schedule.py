"""Strict development-only M6 coordination tests. Archived schedules are diagnostic inputs only."""
from collections import Counter
from copy import deepcopy
from math import inf

import pytest

from experiments.joint_assignment.compare_reuse import PREVIOUS, instance, plan, read
from experiments.joint_assignment.return_waves import construct, from_result, truck_moves
from experiments.joint_assignment.wash_schedule import fit, project, retime
from experiments.joint_assignment.verify_strict import trace
from models.common.no_batch.audit import audit_solution


@pytest.fixture(scope='module')
def spec():
    return plan()


def origin(spec,hub,cap,policy):
    key = f'tight_CS{hub}_050_R01_{cap}_{policy}'
    job = next(j for j in spec['tasks'] if j['key']==key)
    r = read(PREVIOUS/'v2/routes'/(key+'.json'))['result']
    p = instance(job).with_options(pool_max=cap).assigned(r['assignment'])
    return p,r


def test_same_panels_and_budget(spec):
    assert spec['seed']==42 and spec['seconds']==6 and spec['iterations']==100000
    assert len(spec['first'])==15 and len(spec['tasks'])==120
    a = spec['arms']
    assert a['v3']==a['v2'] and a['clock']==a['wait']==a['sweep']
    assert len(a['wait'])==40 and all('_050_R01_' in k for k in a['wait'])


def test_distinct_peaks_need_two_waits_and_clean_before_reissue():
    calendar = [({-1:0},0,{0:10},2,2),({0:10},15,{1:10},2,2),({1:10},30,{2:10},2,2)]
    assert fit(calendar,2,5,inf)=={0:0,1:15,2:30}
    assert fit(calendar,2,6,inf) is None
    assert fit(calendar,4,6,inf) is not None
    assert fit(calendar,2,5,0) is None


def test_stock_cannot_be_borrowed_from_dependent_return():
    # Truck 0 needs truck 1's van to finish before its own pickup.
    calendar = [({-1:0},20,{1:1,0:1},3,3),({-1:4},20,{1:1},3,3)]
    assert fit(calendar,3,5,inf)=={1:4,0:10}
    calendar[1] = ({-1:4},20,{0:1,1:1},3,3)
    assert fit(calendar,5,5,inf) is None
    assert fit(calendar,6,5,inf) is not None


@pytest.mark.parametrize('hub',[1,2,3,4,5])
@pytest.mark.parametrize('policy',['joint','sequential'])
def test_full_routes_retime_without_extra_travel(spec,hub,policy):
    p,r = origin(spec,hub,50,policy)
    saved = deepcopy(r)
    state = from_result(p,r)
    value = retime(p,state,200,inf,Counter())
    assert value and value['pool']<=r['container_pool_size']
    if hub==2 and policy=='joint':
        assert r['container_pool_size']==31 and value['pool']<=21
    assert saved==r
    plan = value['result']
    assert len(trace(p,plan,'checked'))==50
    a = audit_solution(p,plan,repeat=True)
    assert a['valid'] and a['periodic_replay']['cycles']==2
    for layer in ('e1','e2'):
        def shape(rec):
            return Counter((t['vehicle_id'],tuple((e['kind'],tuple(e.get('order_ids',[e.get('order_id')])))
                          for e in t['events'])) for t in rec[layer+'_trips'])
        assert shape(r)==shape(plan)


def test_bad_topology_and_expired_clock(spec):
    p,r = origin(spec,2,50,'joint')
    state = from_result(p,r)
    assert retime(p,state,0,inf,Counter()) is None
    assert retime(p,state,100,0,Counter()) is None
    assert not list(truck_moves(p,state,r,0))
    state.routes['e1'][0].actions.pop()
    assert project(p,state) is None


@pytest.mark.parametrize('free',[False,True])
def test_constructor_with_clean_return_and_fixed_map(spec,free):
    p,r = origin(spec,2,25,'sequential')
    if free:
        p = p.with_options(free_assignment=True)
    counts = Counter()
    trial = construct(p,None,inf,counts,200)
    assert trial and trial['container_pool_size']<=25
    if not free:
        assert trial['assignment']==r['assignment']
    fixed = p.assigned(trial['assignment'])
    assert len(trace(fixed,trial,'wave'))==50
    assert audit_solution(fixed,trial,repeat=True)['valid']
    assert counts['evaluated']<=200 and counts['seed_accepted']>0


@pytest.mark.parametrize('wash',[0,1,2])
def test_projection_against_integer_time_enumeration(wash):
    from itertools import product
    # Two vehicles. The first collection depends on orders from both trucks.
    calendar = [({-1:0},3,{0:2,1:1},2,3),({-1:1},4,{1:1},2,1),
                ({-1:2,1:1},6,{2:1},1,1)]
    best = 6
    for x,y,z in product(range(4),range(1,5),range(2,7)):
        if z<y+1:
            continue
        changes = Counter()
        for t,n in [(x,2),(y,2),(z,1),(max(x+2,y+1)+wash,-3),(y+1+wash,-1),(z+1+wash,-1)]:
            changes[t] += n
        best = min(best,max(sum(v for k,v in changes.items() if k<=t) for t in changes))
    assert [s for s in range(1,6) if fit(calendar,s,wash,inf)]==list(range(best,6))


def test_ledger_detects_early_reuse_and_misreported_stock(spec):
    from experiments.joint_assignment.audit_reuse import ledger
    _,r = origin(spec,2,50,'joint')
    job = next(j for j in spec['tasks'] if j['key']=='tight_CS2_050_R01_50_joint')
    records = ledger('archive',job,r)
    assert sum(t['next_clean_in']==900 for t in records)==3
    assert max(t['in_use_after_tick'] for t in records)==31
    with pytest.raises(ValueError):
        ledger('archive',job,dict(r,container_pool_size=21))


def test_rejects_unpaid_time_and_wrong_variant(spec):
    from experiments.joint_assignment.audit_reuse import vet
    key = 'tight_CS1_050_R01_50_sequential'
    job = next(j for j in spec['tasks'] if j['key']==key)
    record = read(PREVIOUS/'v2/routes'/(key+'.json'))
    record['arm'] = 'v2'
    vet(spec,'v2',job,record)
    with pytest.raises(ValueError):
        vet(spec,'v3',job,record)
    with pytest.raises(ValueError):
        vet(spec,'v2',job,dict(record,solver_seconds=6))


def test_all_development_repetitions_are_predeclared(spec,tmp_path):
    from tools.data.build_jakarta_v2 import json_bytes
    from experiments.joint_assignment.development_reuse import extension
    (tmp_path/'plan.json').write_bytes(json_bytes(spec))
    additional = extension(tmp_path)
    jobs = additional['tasks']
    assert set(additional['arms'])=={'v2','v3'}
    assert {j['case'] for j in jobs}=={f'CS{h}_050_R0{i}' for h in range(1,6) for i in range(2,8)}
    assert {j['case'] for j in jobs}.isdisjoint(j['case'] for j in spec['tasks'])
    assert Counter((j['cap'],j['policy']) for j in jobs)=={
        (cap,policy):30 for cap in (50,40,30,25) for policy in ('sequential','joint')}
