"""Guard the matched wash, tariff, and relocation contrasts independently of timing."""
from dataclasses import replace
import json
from math import isclose
from types import SimpleNamespace

import pytest

from experiments.joint_assignment.common import K1, K2
from experiments.joint_assignment.phase8_cap_bounds import limits
from experiments.joint_assignment.phase8_cap_prices import paper_floors
from experiments.joint_assignment.phase8_sensitivity import (PAIRS, RATIOS, WASHES, configure,
                                                             load, percentages, site_pair)
from experiments.joint_assignment.phase8_sensitivity_analysis import differences, estimate, paired
from experiments.joint_assignment.phase8_sensitivity_replay import catalog
from models.common.cycle.assignment import input_assignment


BASE = PAIRS/'base/small/CS1_007_R01.csv'


@pytest.mark.parametrize('name,minutes', [('base',15), ('repeat',15), *WASHES.items()])
def test_cleaning_changes_only_clock(name, minutes):
    p = load(BASE).with_options(free_assignment=True,pool_max=4)
    changed = configure(p,name)
    assert changed.operating_policy == replace(p.operating_policy, cleaning_duration=minutes*60)
    assert changed.cost_profile.hash == p.cost_profile.hash
    assert changed.free_assignment and changed.pool_max == 4
    assert changed.orders == p.orders
    assert all(o.min_use_time == 3600 and o.pickup_window[1]-o.delivery_window[1]-o.service_time==5400
               for o in changed.orders)


@pytest.mark.parametrize('level,ratio', RATIOS.items())
def test_freight_both_paper_controls_and_locked_route(level, ratio):
    base = load(BASE)
    p = configure(base, level).with_options(free_assignment=True)
    q = p.assigned(input_assignment(p))
    assert p.operating_policy==base.operating_policy
    assert q.distance_cost == p.distance_cost == dict(e1=K2*ratio,e2=K2)
    assert q.cost_profile.hash==p.cost_profile.hash!=base.cost_profile.hash
    assert p.orders == q.orders == base.orders
    for model in (1,2):
        x = configure(load(BASE,model),level)
        assert x.cost_profile.hash==p.cost_profile.hash and not x.reusable
        assert x.free_assignment==(model==2)
    assert p.distance_cost['e1'] != K1


def test_price_bounds_are_monotone_with_higher_truck_price():
    p = load(BASE).with_options(free_assignment=True)
    values = []
    for level in ('ratio1','ratio2','base','ratio5'):
        x = configure(p,level)
        bounds = limits(x,input_assignment(x))
        assert bounds['fixed']==bounds['sequential']
        floors = paper_floors(x)
        values.append([min(bounds[m][1].values()) for m in ('fixed','joint')]+list(floors.values()))
    for col in zip(*values):
        assert sorted(col)==list(col)
    assert values[0][0]<values[-1][0] and values[0][2]<values[-1][2]


@pytest.mark.parametrize('hub', ['CS1','CS2','CS3','CS4','CS5'])
def test_move_one_site_no_fleet_change(hub):
    case = hub+'_007_R01.csv'
    old = PAIRS/'base/small'/case
    new = PAIRS/'relocate/small'/case
    coords = json.loads((PAIRS/'design.json').read_bytes())['relocated_sites'][hub]
    info = site_pair(old,new,coords)
    assert info['trucks']==2 and info['vans']==4*info['sites']
    assert info['moved_km']>0 and info['moved_seconds']>0 and info['service_seconds']==900
    assert info['site']==coords['site']


def test_design_does_not_cross_factors():
    assert percentages('relocate')==percentages('base')==(100,80,60,50)
    for level in ('repeat', *WASHES, *RATIOS):
        assert percentages(level)==(60,50)
    with pytest.raises(ValueError):
        configure(load(BASE),'away')
    with pytest.raises(ValueError):
        configure(load(BASE,1),'wash0')


def test_paired_change_is_against_same_case_and_retains_one_sided():
    records = []
    for setting, costs in [('base',[8,7,6]),('wash60',[9,11,7]),('wash30',[9,11,None])]:
        for method, cost in zip(('fixed','sequential','joint'),costs):
            records.append(dict(scenario=setting,case='A',hub='CS1',orders=7,boxes=7,pct=60,cap=5,
                policy=method,objective=cost,cost_lb=1,assignment='S1|S2',packaging=2,e1_rate=1,e2_rate=1,
                e1_km=cost-2 if cost else None,e2_km=0))
    results = {r['scenario']:r for r in paired(records) if r['reference']=='sequential'}
    assert results['wash60']['delta']==3 and results['wash60']['e1_gain']==4
    assert results['wash30']['result']=='left_only' and results['wash30']['delta'] is None
    assert differences('S1|S2','S1|S1')==1 and differences('', 'S1') is None


def test_flip_unit_is_hub_and_not_individual_order_or_size():
    d = [(h,1.) for h in range(5) for _ in range(3)]
    assert estimate(d)==dict(hubs=5,flip_tail=2/32,loo_min=1.,loo_max=1.)
    assert estimate([(0,0.),(1,0.)])['flip_tail']==1.


def test_library_requires_stock_and_original_first_map():
    p = SimpleNamespace(distance_cost={'e1':1.,'e2':.1})
    def option(site, km, n):
        return dict(mapping=site,km1=km,km2=0.,pool=n,cost=km+.28*n,source=site+str(n))
    candidates = [option('A',1,6),option('B',2,4)]
    one = catalog(p,4,candidates)
    assert one['result']=='right_only' and one['admissible']==1
    both = catalog(p,4,candidates+[option('A',3,4)])
    assert both['left_source']=='A4' and both['right_source']=='B4'
    assert both['result']=='win' and isclose(both['gain'],1.)
