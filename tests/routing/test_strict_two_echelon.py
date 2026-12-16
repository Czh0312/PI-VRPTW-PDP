"""Strict-network regression tests. Never read a holdout or require archived solutions."""
from copy import deepcopy
from math import dist
from types import SimpleNamespace

import pytest

from experiments.joint_assignment.phase7_waves import search
from experiments.joint_assignment.strict_analysis import network_effect
from experiments.joint_assignment.strict_experiment import PUBLISHED, caps_for
from experiments.joint_assignment.strict_inputs import (
    DATA, PAIRS, PHYSICAL, load, location, matrices, relocate, rows, sha, strict_network,
)
from experiments.joint_assignment.strict_interval import overlaps
from experiments.joint_assignment.strict_stock import probe_caps
from experiments.joint_assignment.verify_strict import trace
from models.common.no_batch.audit import audit_solution

CASE = 'small/CS1_007_R01.csv'


def test_no_extra_cases_or_holdout():
    assert sha(DATA/'checksums.json') == PUBLISHED
    table = rows(DATA/'case_index.csv')
    assert len(table)==735 and len({r['case'] for r in table})==105
    assert all(r['split']=='development' and 1<=int(r['case'][-2:])<=7 for r in table)
    for level in PHYSICAL:
        subset = [r for r in table if r['scenario']==level]
        assert len(subset)==105 and len({r['case'] for r in subset})==105
        assert all(sha(DATA/r['file'])==r['sha256'] for r in subset)
    assert caps_for('strict')==(100,80,60,50)
    assert caps_for('wash60')==caps_for('ratio2')==(60,50)


@pytest.mark.parametrize('hub', range(1,6))
def test_midpoint_uses_only_other_facilities(hub):
    name = f'small/CS{hub}_007_R01.csv'
    original = rows(PAIRS/'base'/name)
    actual = rows(DATA/name)
    assert (DATA/name).read_bytes()==(PAIRS/'relocate'/name).read_bytes()
    a = deepcopy(original)
    changed = relocate(a)
    assert a == actual
    assert [r for r in a if r not in original] == [r for r in a if r['node_id']==changed['site']]
    assert relocate([deepcopy(r) for r in original[::-1] if r['node_type']!='c'])==changed
    old = {r['node_id']:location(r) for r in original if r['node_type']=='s'}
    p = load(DATA/name)
    assert old.pop(changed['site']) == (0.,0.)
    assert strict_network(p, min(dist((0.,0.),s) for s in old.values()))==p.depot
    assert matrices(p,actual)==matrices(load(DATA/name,1),actual)


@pytest.mark.parametrize('model', range(1,7))
def test_same_sites_orders_clocks_and_fleets(model):
    a, b = load(DATA/CASE), load(DATA/CASE,model)
    assert strict_network(b, 3.08)==a.depot and a.satellites==b.satellites
    assert vars(a.fleet)==vars(b.fleet)
    assert [(o.id,o.satellite,o.count,o.delivery_window) for o in a.orders] == [
        (o.id,o.satellite,o.count,o.delivery_window) for o in b.orders]
    assert all(b.distance(b.depot,s)>0 and b.travel(s,b.depot)>0 for s in b.satellites)


@pytest.mark.parametrize('fault', ['tiny','zero','virtual','direct'])
def test_no_epsilon_virtual_or_colocated_candidates(fault):
    p = load(DATA/CASE)
    if fault=='direct':
        with pytest.raises(ValueError):
            strict_network(load(PAIRS/'base'/CASE),3.08)
        return
    q = SimpleNamespace(**{k:getattr(p,k) for k in
                        ('network','operating_policy','orders','satellites','travel','distance')})
    if fault=='tiny':
        q.distance = lambda a,b: 1e-5 if a==p.depot else p.distance(a,b)
    elif fault=='zero':
        q.travel = lambda a,b: 0 if b==p.depot else p.travel(a,b)
    else:
        q.satellites = [*p.satellites,'VIRTUAL']
    with pytest.raises(ValueError):
        strict_network(q,3.08)


@pytest.fixture(scope='module')
def witness():
    p = load(DATA/CASE).with_options(free_assignment=True)
    routes = search(p,False)
    assert routes
    result = routes[min(routes)]
    a = audit_solution(p,result,repeat=True)
    assert a['valid'] and a['periodic_replay']['cycles']==2 and a['periodic_replay']['valid']
    return p,result


def test_custody_and_clean_return(witness):
    p,r = witness
    lines = trace(p,r,'valid')
    assert len(lines)==len(p.orders)
    assert all(x['truck_out'] is not None and x['site']!=p.depot and
               x['clean_ready']>=x['depot_return']>=x['truck_pickup']>=x['site_return']>=
               x['collection']>=x['delivered']>=x['site_ready']>x['issued'] for x in lines)


@pytest.mark.parametrize('fault', ['customer_by_truck','van_from_depot','wrong_return','missing_return',
                                   'no_clean_time','teleport','wrong_quantity'])
def test_invalid_handoffs_rejected(witness,fault):
    p,r = witness
    bad = deepcopy(r)
    van = bad['e2_trips'][0]
    truck = bad['e1_trips'][0]
    first = truck['events'][0]
    back = next(e for t in bad['e1_trips'] for e in t['events'] if e['kind']=='p')
    if fault=='customer_by_truck':
        first['site_id']=p.orders[0].customer
    elif fault=='van_from_depot':
        van['satellite_id']=p.depot
    elif fault=='wrong_return':
        back['site_id']=next(s for s in p.satellites if s!=back['site_id'])
    elif fault=='missing_return':
        back['order_ids']=[]
    elif fault=='no_clean_time':
        for t in bad['e1_trips']:
            t['return_complete']=p.operating_policy.cycle_end
    elif fault=='teleport':
        first['start']=truck['departure']
    else:
        first['quantity']+=1
    with pytest.raises(ValueError):
        trace(p,bad,fault)


def test_integer_overlap_certificate():
    # Five 3-second jobs movable inside an 8-second window need at least three boxes.
    proof = overlaps([(0,3,5,8)]*5)
    assert proof['count_lb']==3 and proof['per_box']==2 and proof['units']==5
    assert proof['energy_lb']==2
    assert overlaps([(0,3,0,3),(3,6,3,6)])['count_lb']==1


def test_probe_grid_never_relabels_a_formal_point():
    assert probe_caps(2,7)==[2,3]
    assert probe_caps(4,20)==[4,7,9]
    assert probe_caps(10,20)==[]


def test_effect_uses_four_way_matches_and_signed_gains():
    def score(case,gain):
        return dict(case=case,orders='7',hub='CS1',reference='sequential',pct='50',
                    left_cost=10.,gain=gain,result='loss' if gain is not None and gain<0 else
                    'left_only' if gain is None else 'win')
    result = next(network_effect([score('a',-1),score('b',None)],
                                 [score('a',2),score('b',20)],'test'))
    assert result['common']==1 and result['n']==2 and result['new_losses']==1
    assert result['delta']==-3 and result['delta_pp']==-30
