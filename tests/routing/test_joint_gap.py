"""Phase 8 development panel. Protect the cohort, schedule, costs and clock."""
from collections import Counter
from copy import deepcopy
from math import inf
from time import perf_counter

import pytest

from experiments.joint_assignment import audit_gap, diagnose_gap, full_load, gap_panel, gap_search
from experiments.joint_assignment.audit_gap import EPS, read, route
from experiments.joint_assignment.stable_seed import identity


ROOT = gap_panel.ARCHIVE.parent/'m6_joint_gap_20261217'
FULL = ROOT.parent/'m6_joint_full_20261217'


@pytest.fixture(scope='module')
def panel():
    return gap_panel.plan()


def sample(panel,scenario='mixed',pct=50):
    j = next(j for j in panel['tasks'] if j['policy']=='joint' and j['scenario']==scenario
             and j['case']=='CS1_050_R01' and j['labels']==[pct])
    return j,gap_panel.problem(j).with_options(free_assignment=True,pool_max=j['cap'])


def test_membership_and_budgets(panel):
    archived = read(ROOT/'plan.json')
    assert all(panel[k]==archived[k] for k in ('cohort','tasks','previous','archive'))
    assert (panel['workers'],panel['seed'],panel['seconds'],panel['iterations'])==(3,42,6,100000)
    assert len(panel['tasks'])==560
    assert len(set(panel['cohort']))==180
    assert Counter(j['scenario'] for j in panel['tasks'] if j['key'] in panel['cohort'])=={
        'strict':86,'mixed':94}
    assert Counter((j['scenario'],j['policy'],j['labels'][0]) for j in panel['tasks'])=={
        (s,p,k):35 for s in ('strict','mixed') for p in ('joint','sequential') for k in (50,60,80,100)}
    assert {j['case'][-3:] for j in panel['tasks']}=={f'R0{i}' for i in range(1,8)}


@pytest.mark.parametrize('scenario',['strict','mixed'])
@pytest.mark.parametrize('pct',[50,60,80,100])
def test_time_groups_cover_whole_orders_once(panel,scenario,pct):
    j,p = sample(panel,scenario,pct)
    blocks = list(gap_search.partitions(p))
    assert blocks
    for groups in blocks:
        assert 1<=len(groups)<=3
        assert all(0<p.boxes(g)<=j['cap'] for g in groups)
        assert sorted(i for g in groups for i in g)==sorted(p.order_map)
        assert all(max(p.order_map[i].delivery_window[0] for i in a)<=
                   min(p.order_map[i].delivery_window[0] for i in b) for a,b in zip(groups,groups[1:]))


def test_van_menu_preserves_weight_volume_and_mixed_orders(panel):
    _,p = sample(panel)
    planner = gap_search.Planner(p)
    assert not list(planner.day_maps(0)) and not list(planner.candidates(0))
    ids = tuple(p.order_map)
    plans = planner.menu(ids,inf)
    assert 1<=len(plans)<=gap_search.LAYOUTS
    for _,stops in plans:
        assert 1<=len(stops)<=gap_search.SITES
        assert sorted(i for _,loads in stops for pair in loads for i in pair)==sorted(ids)
        for site,loads in stops:
            for pair in loads:
                assert p.boxes(pair)<=2 and planner.options(site,pair)
                assert sum(p.task(i,'d')[1] for i in pair)<=p.fleet.e2_weight_cap+EPS
                if any(p.order_map[i].count==2 for i in pair):
                    assert len(pair)==1


def test_no_clock_left_retains_entire_incumbent(panel):
    j,p = sample(panel)
    base = read(route(ROOT,'joint',j))['result']
    start = perf_counter()
    result,_,_,stages,counts = gap_search.improve(p,base,start,start)
    assert not counts['evaluated']
    assert all(s['objective']==base['info']['objective'] for s in stages)
    assert identity(result,p)==identity(base,p)
    with pytest.raises(ValueError):
        gap_search.schedule(p.with_options(partial_collection=False))


def test_replay_rejects_extra_work_and_worsening(panel):
    j,p = sample(panel,'strict',80)
    data = read(route(ROOT,'v6',j))
    prefix,row = audit_gap.v6rows(data,j,p,panel,'v6')
    assert row['objective']<=prefix['objective']+EPS
    assert sum(row[n+'_saving'] for n in ('daily','layout','polish','exchange'))==pytest.approx(
        prefix['objective']-row['objective'])
    for field in ('iterations','objective'):
        rec = deepcopy(data)
        if field=='iterations':
            rec['result']['info'][field] += 1
        else:
            rec['stages'][1][field] = prefix[field]+1.
        with pytest.raises(ValueError):
            audit_gap.v6rows(rec,j,p,panel,'v6')


def test_screening_evidence_and_decomposition(panel):
    j,p = sample(panel,'strict',80)
    sj = next(t for t in panel['tasks'] if t['key']==j['key'][:-5]+'sequential')
    control = read(route(ROOT,'sequential',sj))['result']
    record = read(route(ROOT,'joint',j))
    targets = dict(control=control['assignment'],joint=record['result']['assignment'])
    gates = diagnose_gap.funnel(p,record,targets)
    assert gates['control']['gate']=='screened_out' and gates['joint']['gate']=='same_map'
    record['result']['info']['dispatch']['stages'][0]['reason']='deadline'
    assert diagnose_gap.funnel(p,record,targets)['control']=={'gate':'incomplete'}
    rows = [r for r in audit_gap.rows(ROOT/'audit/comparisons.csv') if r['key']==j['key']]
    assert len(rows)==4
    for r in rows:
        assert sum(float(r[k]) for k in ('e1','e2','pool_cost'))==pytest.approx(float(r['objective_delta']))
        assert float(r['radial_cost'])+float(r['van_route_cost'])==pytest.approx(float(r['e2']))


def test_full_stock_specialization_and_tour(panel):
    _,partial = sample(panel,'strict',80)
    with pytest.raises(ValueError):
        full_load.schedule(partial)
    _,p = sample(panel,'mixed',100)
    planner = gap_search.Planner(p)
    assert not list(full_load.layouts(planner,0))
    (fixed,state),within = next(full_load.layouts(planner,inf))
    assert len(state.routes['e1'])==1
    truck = state.routes['e1'][0]
    for kind in ('d','p'):
        assert sorted(i for i,k in truck.actions if k==kind)==sorted(p.order_map)
    for van in state.routes['e2']:
        ids = [i for i,k in van.actions if k=='d']
        assert fixed.boxes(ids)<=2
        assert all(fixed.order_map[i].satellite==van.base for i in ids)
        if within:
            assert len({fixed.order_map[i].delivery_window[0] for i in ids})==1


def test_full_stock_updates_retain_candidates_without_selecting_a_repeat():
    records = audit_gap.rows(FULL/'audit/combined.csv')
    lookup = {r['key']:r for r in audit_gap.rows(ROOT/'audit/details.csv')}
    full = {(r['key'],r['arm']):r for r in audit_gap.rows(FULL/'audit/pairs.csv')}
    assert len(records)==len(lookup)==280 and len(full)==140
    for r in records:
        key = r['key']
        assert (r['pct']=='100')==(r['method']=='full_load')
        assert int(r['both_loss'])==int(r['reverse_result']==r['forward_result']=='loss')
        for arm,earlier in [('reverse','v6'),('forward','repeat')]:
            if r['pct']=='100':
                result = full[key,arm]
                assert float(result['saving'])>=-EPS
                assert float(result['wall'])<=6 and int(result['iterations'])<=100000
                assert float(result['saving'])==pytest.approx(sum(float(result['saved_'+n])
                                                               for n in ('e1','e2','pool')))
                assert r[arm+'_gap']==result['objective_delta']
            else:
                assert r[arm+'_gap']==lookup[key][earlier+'_gap']
