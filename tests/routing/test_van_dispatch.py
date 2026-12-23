"""V8 dispatch, timing and independent ledger regression tests."""
from collections import Counter
from copy import deepcopy
from math import inf

import pytest

from experiments.joint_assignment import audit_vans as audit, run_vans as runner, van_dispatch as solver
from experiments.joint_assignment.gap_panel import problem, read, route
from experiments.joint_assignment.van_queue import Queue, bounds, envelope, repack
from models.common.cycle.assignment import input_assignment
from models.routing.model_6.alns.construction import _paired_trip_end
from models.routing.model_6.alns.state import Route
from models.routing.model_6.alns.warm_start import from_result

V8 = runner.BASE.parent/'m6_joint_vans_20261217'
HALF = 'mixed_CS4_050_R06_30_joint'
FULL = 'mixed_CS3_050_R02_60_joint'


@pytest.fixture(scope='module')
def panel():
    return runner.plan()


def task(panel,key):
    return next(j for j in panel['tasks'] if j['key']==key)


def old(panel,key):
    j = task(panel,key)
    p = problem(j).with_options(free_assignment=True,pool_max=j['cap'])
    r = read(route(runner.V7,'forward',j))['result']
    return j,p,p.assigned(r['assignment']),r


def test_pinned_scope_and_freight_match(panel):
    assert len(panel['tasks'])==560 and len(panel['risk'])==86
    assert len(panel['targets'])==6 and set(panel['targets'])<set(panel['focus'])<set(panel['risk'])
    assert set(panel['targets'])=={HALF,FULL,'mixed_CS2_050_R06_30_joint','strict_CS2_050_R05_40_joint',
                                 'strict_CS4_050_R01_50_joint','strict_CS4_050_R04_50_joint'}
    assert (panel['seed'],panel['seconds'],panel['iterations'],panel['workers'])==(42,6,100000,3)
    assert all(j['orders']==50 and int(j['case'][-2:])<=7 for j in panel['tasks'])
    assert set(Counter(map(runner.joint_key,panel['tasks'])).values())=={2}


@pytest.mark.parametrize('key',[HALF,FULL,'strict_CS2_050_R05_40_joint'])
def test_envelope_matches_exact_visit_timing_and_handoff(panel,key):
    _,p,q,r = old(panel,key)
    ready,due = bounds(q,r)
    pl = solver.Planner(p)
    for trip in from_result(q,r).routes['e2']:
        ids = tuple(o for o,k in trip.actions if k=='d')
        lo = max(ready[o] for o in ids)
        hi = min(due[o] for o in ids)
        for _,actions in pl.options(trip.base,ids):
            spec = envelope(q,trip.base,actions,lo,hi)
            route_ = Route('e2',trip.base,trip.vehicle,list(actions))
            first = _paired_trip_end(q,route_,lo)
            if spec is None:
                assert first is None or first>hi
                continue
            latest,duration,floor = spec
            for start in (lo,(lo+latest)//2,latest):
                end = _paired_trip_end(q,route_,start)
                assert end is not None and end<=hi
                assert end+q.operating_policy.e2_turnaround_time==max(start+duration,floor)
            later = _paired_trip_end(q,route_,latest+1)
            assert later is None or later>hi


def test_two_box_order_is_indivisible_and_trip_limit_respected(panel):
    _,p,q,r = old(panel,HALF)
    a = next(o for o in q.orders if o.count==2)
    b = next(o for o in q.orders if o.satellite==a.satellite and o.count==1)
    fleet = Queue(solver.Planner(p),q,a.satellite,*bounds(q,r))
    assert not fleet.choices((a.id,b.id))
    single = fleet.choices((a.id,))[0]
    assert not list(fleet.slots([(single,)*q.operating_policy.e2_max_trips_per_vehicle]))
    assert fleet.initial([Route('e2',a.satellite,0,[(a.id,'d')])]) is None


def test_reordering_alone_improves_identical_pair_case(panel):
    j,p,q,r = old(panel,HALF)
    before = deepcopy(r)
    pl = solver.Planner(p)
    assert repack(pl,q,r,0,Counter(),100000) is None
    assert repack(pl,q,r,inf,Counter(),0) is None
    val = repack(pl,q,r,inf,Counter(),100000,allow_pairs=False,rounds=12)
    new = dict(val['result'],assignment=input_assignment(q))
    assert r==before and not audit.changes(r,new)
    delta = audit.excess(j,audit.measure(q,r,j),audit.measure(q,new,j,True))
    assert abs(delta['e1'])<1e-8 and delta['pool_cost']==0 and delta['e2']<-.10
    assert [e['path'] for e in audit.ledger('before',j,r)]==[e['path'] for e in audit.ledger('after',j,new)]


def test_relaxing_last_collection_replays_both_cycles(panel):
    j,p,q,r = old(panel,FULL)
    ready,due = bounds(q,r)
    later,extended = bounds(q,r,True)
    assert ready==later and all(extended[o]>=due[o] for o in due)
    assert any(extended[o]>due[o] for o in due)
    val = repack(solver.Planner(p),q,r,inf,Counter(),100000,relax=True)
    new = dict(val['result'],assignment=r['assignment'])
    assert audit.changes(r,new)==4 and audit.measure(q,new,j,True)['objective']<r['info']['objective']-.12


def test_fresh_solve_does_not_need_archive_and_replays_paid_time(panel):
    j,p,_,_ = old(panel,FULL)
    rec = solver.schedule(p)
    saved = read(route(V8,'forward',j))
    assert rec['final_id']==saved['final_id'] and rec['counts']==saved['counts']
    assert rec['first_seconds']==rec['first_iterations']==0
    sj = task(panel,FULL.removesuffix('joint')+'sequential')
    paid,code = audit.check_first(runner.BASE,sj,problem(sj))
    actual = solver.schedule(p,paid)
    assert actual['result']['assignment']==paid['result']['assignment']
    audited,_ = audit.check_run(dict(actual,job=sj,arm='forward',first_sha256=code),
                              sj,'forward',problem(sj),paid,code)
    assert audited['iterations']==audited['evaluated']+paid['result']['info']['iterations']
    assert audited['wall']>=paid['wall']>0


@pytest.mark.parametrize('field',['final_id','counts','first_seconds','snapshot','assignment'])
def test_reject_changed_evidence(panel,field):
    j = task(panel,HALF.removesuffix('joint')+'sequential')
    p = problem(j)
    paid,code = audit.check_first(runner.BASE,j,p)
    rec = read(route(V8,'forward',j))
    if field=='snapshot':
        rec['stages'][0]['snapshot']=None
    elif field=='assignment':
        rec['result']['assignment'].clear()
    elif field=='counts':
        rec['counts']['evaluated']+=1
    else:
        rec[field]=0
    with pytest.raises(ValueError):
        audit.check_run(rec,j,'forward',p,paid,code)


def test_all_six_in_both_orders_against_both_strengthened_controls(panel):
    rows = audit.rows(V8/'audit/six.csv')
    assert len(rows)==12 and {r['key'] for r in rows}==set(panel['targets'])
    for arm in panel['arms']:
        cases = [r for r in rows if r['arm']==arm]
        assert all(float(r['old_gap'])>0 and float(r['v7_gap'])<0 for r in cases)
        assert Counter(r['vs_stronger'] for r in cases)=={'win':5,'tie':1}
        assert Counter(r['result'] for r in cases)=={'win':1,'tie':5}


@pytest.mark.parametrize('key',[HALF,FULL,'strict_CS2_050_R05_40_joint','mixed_CS2_050_R06_30_joint'])
def test_compact_screen_never_discards_a_feasible_truck_pattern(panel,key):
    from experiments.joint_assignment import van_screen
    from experiments.joint_assignment.wash_schedule import fit,project
    _,p,q,r = old(panel,key)
    day = q.operating_policy
    pl = solver.Planner(p)
    vans = from_result(q,r).routes['e2']
    def possible(calendar,stock):
        return calendar is not None and fit(calendar,stock,day.cleaning_duration,inf) is not None
    loads = [((v.base,v.vehicle),tuple(o for o,k in v.actions if k=='d'),
              envelope(q,v.base,v.actions,day.cycle_start,day.vehicle_deadline)) for v in vans]
    options = list(solver.route_search.patterns(pl,q,vans,inf))
    assert len(options)>1
    feasible = 0
    for lower,state in options:
        full = project(q,state)
        small = van_screen.Branches(q,state.routes['e1']).calendar(q,loads)
        for stock in (q.pool_max,r['container_pool_size'],r['container_pool_size']-1):
            if possible(full,stock):
                feasible += 1
                assert possible(small,stock)
    assert feasible>0
    cache,counts = {},Counter()
    accepted = list(van_screen.screened(pl,q,vans,cache,inf,16,counts,100000))
    assert counts['screened']==counts['evaluated']==min(len(options),16)
    assert not list(van_screen.screened(pl,q,vans,cache,inf,16,counts,0))
    repeated = list(van_screen.screened(pl,q,vans,cache,inf,16,counts,100000))
    assert len(cache)==1 and repeated==accepted


@pytest.mark.parametrize('key',[HALF,FULL,'strict_CS2_050_R05_40_joint','mixed_CS2_050_R06_30_joint'])
def test_compressed_local_improvement_matches_full_projection(panel,key):
    from experiments.joint_assignment.van_screen import shorten
    _,p,q,_ = old(panel,key)
    planner = solver.Planner(p)
    menu = solver.acceptance_search.bounded_menu(q)
    vans = solver.route_search.make_vans(planner,q,menu,True,True,inf,order=-1)
    assert vans
    for _,state in solver.route_search.patterns(planner,q,vans,inf):
        val = solver.retime(q,state,100000,inf,Counter())
        if val:
            break
    assert val
    slow = solver.acceptance_search.van_search(q,val['result'],inf,Counter(),100000) or val
    fast = shorten(q,val['result'],inf,Counter(),100000) or val
    assert fast['objective']==pytest.approx(slow['objective'],abs=1e-7)
    assert fast['pool']==slow['pool']


@pytest.mark.parametrize('key',[HALF,FULL,'strict_CS2_050_R05_40_joint','mixed_CS2_050_R06_30_joint'])
def test_supply_screen_checks_profitable_stock_before_decoding(panel,key):
    from experiments.joint_assignment.van_screen import collect, relevant
    from experiments.joint_assignment.return_waves import coordinate
    _,_,q,r = old(panel,key)
    state = from_result(q,r)
    baseline = solver.retime(q,state,100000,inf,Counter())
    assert baseline
    cache,counts = {},Counter()
    assert relevant(q,state,baseline['objective'],cache,counts,100000,inf) is None
    assert counts['decodes']==0
    admitted = relevant(q,state,baseline['objective']+.01,cache,counts,100000,inf)
    assert admitted['objective']==baseline['objective']
    timed = dict(baseline['result'],info=dict(objective=baseline['objective']))
    reference = coordinate(q,timed,inf,Counter(),100000,True) or timed
    best = collect(q,baseline,inf,Counter(),100000,cache)
    assert best['objective']==pytest.approx(reference['audit']['objective'],abs=1e-7)


def test_separate_work_and_timing_verdicts_for_primary_runs():
    from experiments.joint_assignment.verify_van_timing import stable
    stats = read(V8/'audit/stability.json')
    pairs = audit.rows(V8/'audit/pairs.csv')
    assert stats['all']['n']==len(pairs)==280 and stats['batches']['resumed']==0
    assert stats['all']['late']==0
    assert len([p for p in pairs if int(p['focus']) and stable(p)])==37
    for p in pairs:
        if int(p['cutoff']):
            assert not stable(p)
        else:
            assert stable(p)
    for policy in ('joint','sequential'):
        assert stats[policy]['n']==560 and stats[policy]['max_wall']<=6


def test_recheck_covers_every_primary_exception_including_equal_cost_cutoffs():
    from experiments.joint_assignment.verify_van_timing import plan,stable
    extra = V8.parent/'m6_vans_timing_20261217'
    cfg = plan(V8)
    assert read(extra/'plan.json')==cfg
    checks = {r['key']:r for r in audit.rows(extra/'audit/pairs.csv')}
    tagged = {p['key'] for p in audit.rows(V8/'audit/pairs.csv') if not stable(p)}
    assert set(checks)==tagged|set(cfg['targets'])
    assert tagged==set(cfg['exceptions'])
    for row in checks.values():
        assert int(row['verified'])==int(stable(row) and int(row['matches_prior_complete']))
    assert all(int(checks[k]['verified']) for k in cfg['targets'])
    assert read(extra/'audit/stability.json')['covered']==280-sum(not int(r['verified']) for r in checks.values())


def test_guarded_admission_checks_all_cases_without_importing_prior_winners(panel):
    from experiments.joint_assignment import guarded_vans
    root = V8.parent/'m6_vans_guarded_20261217'
    assert read(root/'plan.json')==panel and read(root/'admission.json')==guarded_vans.header()
    groups = list(guarded_vans.batches(panel))
    assert len(groups)==96
    for arm in panel['arms']:
        keys = [j['key'] for _,a,jobs in groups if a==arm for j in jobs]
        assert len(set(keys))==len(keys)==560
    for name,arm,batch in groups:
        log = read(root/'batches'/name)
        assert log['keys']==[j['key'] for j in batch]
        assert log['idle']>=panel['pause']
        assert log['load_launch']<=guarded_vans.LOAD_LIMIT or log['wait']>=guarded_vans.MAX_WAIT
    stats = read(root/'audit/stability.json')
    assert stats['all']['n']==280 and stats['all']['cutoff']==stats['all']['late']==0
    assert all(stats[p]['n']==560 and stats[p]['max_wall']<=6 for p in ('joint','sequential'))
    assert all(stats['all'][p+'_same_'+metric]==280 for p in ('joint','sequential')
               for metric in ('work','cost','final'))
    assert all(r['result']!='loss' for r in audit.rows(root/'audit/comparisons.csv'))
    prior = {(r['arm'],r['key']):r for r in audit.rows(V8/'audit/runs.csv')}
    for r in audit.rows(root/'audit/runs.csv'):
        start = prior[r['arm'],r['key']]
        if not int(start['cutoff']) and not int(r['cutoff']):
            assert start['final_id']==r['final_id']
            assert start['iterations']==r['iterations']
