"""V5 scope, fleet/box boundaries and acceptance gates, development inputs only."""
from collections import Counter
from copy import deepcopy
from inspect import getsource
from math import inf

import pytest

from experiments.joint_assignment import acceptance_panel as panel, acceptance_search as solver
from experiments.joint_assignment import report_acceptance as report, run_acceptance as runner
from experiments.joint_assignment.audit_acceptance import replay
from experiments.joint_assignment.stable_seed import identity
from models.common.cycle.assignment import input_assignment


@pytest.fixture(scope='module')
def spec():
    return panel.panel()


def job(spec,scenario='mixed',n=7,pct=50,policy='fixed'):
    return next(j for j in spec['tasks'] if j['scenario']==scenario and j['orders']==n
                and j['labels']==[pct] and j['policy']==policy and j['case'].endswith('R01'))


def test_panel_matches_released_development_inputs(spec):
    jobs = spec['tasks']
    assert spec['workers']==3 and spec['threads']==1 and spec['seed']==42
    assert spec['seconds']==6 and spec['iterations']==100000
    assert len(panel.first_jobs(spec))==315 and len(spec['archived'])==165
    assert len(jobs)==len({j['key'] for j in jobs})==3780
    assert {j['case'][-3:] for j in jobs}=={f'R0{i}' for i in range(1,8)}
    assert Counter((j['scenario'],j['orders'],j['policy'],j['labels'][0]) for j in jobs)=={
        (s,n,p,k):35 for s in ('strict','tight','mixed') for n in (7,20,50)
        for p in ('fixed','sequential','joint') for k in (100,80,60,50)}
    for j in jobs:
        assert j['cap']==(j['boxes']*j['labels'][0]+99)//100
        assert j['boxes']==j['orders']+(j['orders']//5 if j['scenario']=='mixed' else 0)


def test_locked_loop_and_original_search_are_unchanged(spec,monkeypatch):
    start = '    seed_start = perf_counter()'
    assert getsource(solver.schedule).split(start)[1]==getsource(solver.stable_search.schedule).split(start)[1]
    j = job(spec,'tight',50,policy='joint')
    p = panel.instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    monkeypatch.setattr(solver.stable_search,'schedule',lambda *args:args)
    assert solver.schedule(p,'joint',None)==(p,'joint',None)
    for policy,prior in [('fixed',{}),('joint',{}),('sequential',None),('other',None)]:
        with pytest.raises(ValueError):
            solver.schedule(p,policy,prior)


@pytest.mark.parametrize('count',[7,12,13,50])
def test_pairing_preserves_whole_orders_and_both_limits(spec,count):
    q = panel.instance(job(spec,n=50))
    ids = tuple(sorted(q.order_map))[:count]
    site = sorted(q.satellites)[0]
    value,jobs = solver.bounded_menu(q)(site,ids)
    assert value>0 and sorted(i for pair in jobs for i in pair)==list(ids)
    if count<=12:
        assert (value,jobs)==solver.waves.pair_menu(q)(site,ids)
    for pair in jobs:
        assert 1<=len(pair)<=2
        assert sum(q.task(i,'d')[1] for i in pair)<=q.fleet.e2_weight_cap+1e-7
        assert sum(q.task(i,'d')[2] for i in pair)<=q.fleet.e2_volume_cap+1e-7


@pytest.mark.parametrize('n',[7,20,50])
def test_batches_count_units_and_abort_on_deadline(spec,n):
    j = job(spec,n=n)
    p = panel.instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    assert p.total=={7:8,20:24,50:60}[n]
    assert list(solver.candidates(p,0))==[]
    for bands in solver.compact_bands(p):
        assert sorted(o.id for band in bands for o in band)==sorted(p.order_map)
        assert len(bands)>1
        assert all(sum(o.count for o in band)<=j['cap'] for band in bands)
    q = p.assigned(input_assignment(p))
    assert all(input_assignment(fixed)==input_assignment(q) for _,fixed,_ in solver.candidates(q,inf))


@pytest.mark.parametrize('policy',['fixed','sequential','joint'])
def test_mixed_replay_and_lock(spec,policy):
    j = job(spec,policy=policy)
    p = panel.instance(j)
    path = panel.caps.first_path(panel.BASE,j)
    code = panel.sha(path)
    first = panel.check_first(path,j,code)
    paid = policy=='sequential'
    rec = dict(job=j,repeat=1,**solver.schedule(p.with_options(pool_max=j['cap'],free_assignment=True),
                                              policy,first if paid else None))
    if paid:
        rec['first_sha256'] = code
    contract = dict(spec,finalists=4,alns_steps=48)
    row,events,trucks,stages = replay(rec,j,1,p,first,code,contract)
    assert row['status']=='FEASIBLE' and row['final_replay']==row['initial_feasible']==1
    assert len(events)==7 and sum(e['units'] for e in events)==8
    assert sum(t['outbound'] for t in trucks)==sum(t['empties'] for t in trucks)==8
    assert [s['stage'] for s in stages]==['assignment','alns','vans','truck']
    assert row['charge']==(first['wall'] if paid else 0)
    assert row['first_iterations']==(first['result']['info']['iterations'] if paid else 0)
    if policy!='joint':
        expected = first['result']['assignment'] if paid else input_assignment(p)
        assert rec['result']['assignment']==expected
        tampered = deepcopy(rec)
        start = tampered['construction']['initial']
        customer = next(iter(start['assignment']))
        start['assignment'][customer] = next(s for s in p.satellites if s!=expected[customer])
        tampered['construction']['seed_id'] = identity(start,p)
        with pytest.raises(ValueError):
            replay(tampered,j,1,p,first,code,contract)
    broken = deepcopy(rec)
    broken['result']['info']['dispatch']['stages'][-1]['objective'] += .1
    with pytest.raises(ValueError):
        replay(broken,j,1,p,first,code,contract)
    if paid:
        broken = deepcopy(rec)
        broken['first_seconds'] = 0.
        with pytest.raises(ValueError):
            replay(broken,j,1,p,first,code,contract)


def test_failure_is_retained_and_unpaired_comparisons_are_not_wins():
    row = dict(scenario='strict',case='CS1_020_R01',hub='CS1',orders='20',boxes='20',
               cap='10',pct='50',assignment='|'.join(['s']*20),e1_rate=1,e2_rate=1,
               e1_km=1,e2_km=1,transport=2,packaging=1,pool=2,ddpp=0,dpdp=0,e1_trips=1,e2_trips=10,
               initial_cost='',after_assignment=3,before=3,pre_truck=3)
    runs = [dict(row,policy=p,repeat=i,key=p,objective='' if p=='fixed' else 3) for i in (1,2)
            for p in ('fixed','sequential','joint')]
    results = list(report.pairs(runs,set()))
    assert [x['result'] for x in results]==['right_only','tie']*2
    assert all(not x['persistent_win'] for x in report.persistent(results))
    with pytest.raises(ValueError):
        list(report.pairs(runs[:-1],set()))
    with pytest.raises(ValueError):
        list(report.persistent(results[:-1]))


def test_each_freeze_gate_is_required():
    checks = dict(initial=7560,final=7560,tasks=7560,over_6=0,max_iterations=100000)
    same = dict.fromkeys(['tasks','same_initial','same_cost','same_map','same_final'],3780)
    cells = [dict(total_gain=0) for _ in range(144)]
    outcomes = [dict(control='sequential',scenario='tight',orders='50',persistent_loss=0,
                     historical_23=int(i<23)) for i in range(140)]
    assert report.decision(checks,same,cells,outcomes)['freeze']
    for i,(target,key,value) in enumerate([(checks,'initial',7559),(checks,'over_6',1),
            (same,'same_final',3779),(cells[0],'total_gain',-.01),(outcomes[0],'persistent_loss',1)]):
        saved = target[key]
        target[key] = value
        verdict = report.decision(checks,same,cells,outcomes)
        assert not verdict['freeze'] and not verdict['gates'][runner.GATES[i]]
        target[key] = saved


@pytest.mark.parametrize('case',['CS4_020_R02','CS4_020_R07'])
def test_failed_band_screen_is_not_proof_of_infeasibility(spec,case):
    from collections import defaultdict
    from experiments.joint_assignment.audit_acceptance import ordered_stop_identity
    from experiments.joint_assignment.stable_seed import rankings
    from experiments.joint_assignment.verify_phase8_caps import check_solution
    from models.routing.model_6.alns.release import useful

    j = next(j for j in spec['tasks'] if j['key']==f'strict_{case}_10_fixed')
    p = panel.instance(j).with_options(free_assignment=False,pool_max=10)
    bands = defaultdict(list)
    for o in p.orders:
        bands[o.delivery_window[0]].append(o)
    wide = [b for b in bands.values() if len({o.satellite for o in b})>4]
    assert wide and all(not list(rankings(p,b)) for b in wide)
    assert not useful(p)
    path = panel.BASE/'routes'/(j['key']+'.json')
    assert panel.sha(path)==panel.reference()['routes/'+path.name]
    record = panel.read(path)
    assert record['job']==j
    r = record['result']
    assert check_solution(p,r,j['key'])['minimum_pool_for_schedule']==10
    changed = deepcopy(r)
    stop = next(e for t in changed['e1_trips'] for e in t['events'] if len(e['order_ids'])>1)
    stop['order_ids'].reverse()
    assert identity(changed,p)!=identity(r,p)
    assert ordered_stop_identity(changed,p)==ordered_stop_identity(r,p)
    changed['e2_trips'][0]['departure']+=1
    assert ordered_stop_identity(changed,p)!=ordered_stop_identity(r,p)
