"""Controls for the V7 scheduling experiment. Use the locked development release only."""
from collections import Counter
from copy import deepcopy
from math import inf
from time import perf_counter

import pytest

from experiments.joint_assignment import audit_routes as audit, guard_routes, route_search as search, run_routes
from experiments.joint_assignment.gap_panel import problem, read, route
from experiments.joint_assignment.audit_gap import check_first, v5row
from experiments.joint_assignment.stable_seed import identity
from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.warm_start import from_result

ROOT = run_routes.BASE.parent/'m6_joint_routes_20261217'


@pytest.fixture(scope='module')
def release():
    return read(ROOT/'plan.json')


@pytest.fixture(scope='module')
def inputs():
    return audit.verified_inputs()


def job(release,key='strict_CS4_050_R03_25_joint'):
    return next(j for j in release['tasks'] if j['key']==key)


def sample(release,key):
    j = job(release,key)
    q = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    record = read(route(ROOT,'forward',j))
    return j,q,record


def test_frozen_targets_are_unique_and_overlaps_are_explicit(release):
    assert len({j['key'] for j in release['tasks']})==280
    assert (release['seed'],release['workers'],release['seconds'],release['iterations'])==(42,3,6,100000)
    assert all(j['orders']==50 and j['scenario'] in ('mixed','strict')
               and 1<=int(j['case'][-2:])<=7 for j in release['tasks'])
    focus,half,same = (set(release[k]) for k in ('focus','half','same'))
    assert len(focus)==37 and len(half)==len(same)==12 and len(half&same)==4
    assert half|same<=focus
    assert all(job(release,k)['labels']==[50] for k in half)


@pytest.mark.parametrize('key',['strict_CS4_050_R03_25_joint','mixed_CS2_050_R06_30_joint',
                               'strict_CS4_050_R07_25_joint','mixed_CS4_050_R03_60_joint'])
def test_truck_patterns_conserve_orders_before_timing(release,key):
    j,p,rec = sample(release,key)
    base = rec['prefix']['result']
    q = p.assigned(base['assignment'])
    vans = from_result(q,base).routes['e2']
    groups = search.bands(q,vans)
    assert {t for g in groups.values() for _,t in g}=={0,1,2}
    if key in ('mixed_CS2_050_R06_30_joint','strict_CS4_050_R07_25_joint'):
        assert len({o.delivery_window[0] for o in q.orders})==4
    planner = search.Planner(p)
    patterns = list(search.patterns(planner,q,vans,inf))
    assert patterns and not list(search.patterns(planner,q,vans,0))
    for lower,state in patterns:
        assert lower>0 and state.routes['e2']==vans
        fleet = state.routes['e1']
        assert all(0<=r.vehicle<2 for r in fleet)
        for kind in ('d','p'):
            assert sorted(o for r in fleet for o,k in r.actions if k==kind)==sorted(q.order_map)
        for r in fleet:
            assert q.boxes([o for o,k in r.actions if k=='d'])<=j['cap']
            assert [k for _,k in r.actions]==sorted(k for _,k in r.actions)


def test_can_merge_only_one_branch_and_wash_before_next_load(release):
    _,p,rec = sample(release,'strict_CS4_050_R03_25_joint')
    base = rec['prefix']['result']
    q = p.assigned(base['assignment'])
    vans = from_result(q,base).routes['e2']
    choices = list(search.patterns(search.Planner(p),q,vans,inf))
    assert any(sorted(Counter(r.vehicle for r in state.routes['e1']).values())==[2,3] for _,state in choices)
    fixed = rec['stages'][1]
    assert fixed['assignment']==base['assignment'] and fixed['objective']<=base['info']['objective']
    assert fixed['pool']<=25 and fixed['trucks']<len(base['e1_trips'])
    assert fixed['snapshot']
    events = audit.ledger('fixed',job(release),fixed['snapshot'])
    assert any(t['just_washed']>0 for t in events)
    assert all(t['in_use_after_tick']<=25 for t in events)


def test_no_wall_or_iteration_room_preserves_v6(release):
    _,p,rec = sample(release,'mixed_CS2_050_R06_30_joint')
    for expired in (True,False):
        base = deepcopy(rec['prefix']['result'])
        now = perf_counter()
        if not expired:
            base['info']['iterations'] = release['iterations']
        q,winner,changes,stages,counts = search.improve(p,base,now,now if expired else now+1.)
        assert not changes and counts['evaluated']==0
        assert input_assignment(q)==base['assignment']
        assert identity(winner,q)==identity(base,p)
        assert all(s['cutoff'] and s['snapshot'] is None for s in stages)


@pytest.mark.parametrize('error',['accounting','assignment','custody','cost'])
def test_audit_detects_corrupted_checkpoint(release,inputs,error):
    cfg,_,jobs,_ = inputs
    j = job(release)
    p = problem(j)
    sj = jobs[j['key'].removesuffix('joint')+'sequential']
    first = check_first(run_routes.BASE,sj,p)
    control = v5row(read(route(run_routes.BASE,'sequential',sj)),sj,p,first,cfg,'sequential')
    record = read(route(ROOT,'forward',j))
    fixed = record['stages'][1]
    if error=='accounting':
        record['result']['info']['iterations'] += 1
    elif error=='assignment':
        fixed['assignment'].pop(next(iter(fixed['assignment'])))
    elif error=='cost':
        fixed['objective'] -= .1
    else:
        fixed['snapshot']['e1_trips'][0]['events'][0]['quantity'] += 1
    with pytest.raises(ValueError):
        audit.checkpoints(record,j,p,cfg,'forward',control,True)


def test_both_directions_and_no_selection_between_runs(release,inputs):
    j = job(release,'mixed_CS4_050_R03_60_joint')
    runs,stages,events,pair = audit.inspect(ROOT,j,release,inputs)
    assert len(runs)==2 and len(stages)==8 and events
    for r in runs:
        assert pair[r['arm']+'_objective_delta']==r['objective_delta']
        assert r['saved_e1']+r['saved_e2']+r['saved_pool']==pytest.approx(r['saving'])
        assert r['saving']>=-1e-6
        assert r['wall']<=j['seconds'] and not r['late']


def test_empty_counter_requires_a_retained_incumbent(release,inputs):
    j = job(release,'strict_CS2_050_R07_50_joint')
    run = read(route(ROOT,'forward',j))
    assert not run['counts'] and run['final_id']==run['prefix']['final_id']
    records,_,_,_ = audit.inspect(ROOT,j,release,inputs)
    assert records[0]['saving']==0 and records[0]['cutoffs']=='truck|fixed|remap|polish'
    bad = deepcopy(run)
    bad['history'].append({})
    cfg,_,jobs,_ = inputs
    p = problem(j)
    sj = jobs[j['key'].removesuffix('joint')+'sequential']
    control = v5row(read(route(run_routes.BASE,'sequential',sj)),sj,p,
                    check_first(run_routes.BASE,sj,p),cfg,'sequential')
    with pytest.raises(ValueError):
        audit.checkpoints(bad,j,p,cfg,'forward',control,False)


def test_guard_margin_is_scoped_to_one_solve(monkeypatch):
    old = search.MARGIN
    def fail(root,arm,j):
        assert search.MARGIN==guard_routes.RESERVE>old
        raise RuntimeError('Test exception')
    monkeypatch.setattr(run_routes,'solve',fail)
    with pytest.raises(RuntimeError,match='Test exception'):
        guard_routes.solve(ROOT,'forward',{})
    assert search.MARGIN==old


def test_locked_probe_uses_only_the_two_fixed_stages(release):
    for arm in run_routes.ARMS:
        records = list((ROOT/'locked'/arm).glob('*.json'))
        assert len(records)==len(release['focus'])
        for path in records:
            r = read(path)
            assert r['job']['policy']=='sequential' and r['arm']==arm
            assert [s['stage'] for s in r['stages']]==['truck','fixed']
            assert all(s['assignment']==r['prefix']['result']['assignment'] for s in r['stages'])
            assert r['iterations']<=release['iterations']
            assert r['prefix']['first_seconds']<=r['prefix']['wall']<=r['wall']<=release['seconds']
