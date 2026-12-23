"""V9 comparison under a shared six-second clock, with two fresh transport stages."""
from collections import Counter
from math import inf
from time import perf_counter, process_time

import pytest

from experiments.joint_assignment import (audit_fair as audit, check_shortlist, fair_panel as panel,
                                          locked_repair, run_fair)
from experiments.joint_assignment.gap_panel import caps, problem, read, route, sha
from models.common.cycle.assignment import input_assignment

ROOT = panel.V9.parent/'m6_fair_v9_20261217'
SAME = 'strict_CS4_050_R07_25_sequential'
DIFFERENT = 'mixed_CS1_050_R02_60_sequential'


@pytest.fixture(scope='module')
def cfg():
    return panel.plan()


def sample(cfg,name=SAME,arm='forward'):
    j = next(x for x in cfg['tasks'] if x['key']==name)
    p = problem(j)
    paid,code = audit.check_first(ROOT/arm,j,p)
    return j,p,paid,code,read(route(ROOT,arm,j))


def test_schedule_is_paired_and_reversed(cfg):
    spec,dispatch = run_fair.settings(ROOT)
    assert spec==cfg and dispatch==read(ROOT/'dispatch.json')
    assert cfg['seed']==42 and cfg['workers']==3 and cfg['seconds']==6
    assert cfg['freight_seconds']==3 and cfg['freight_iterations']==50000
    assert len(cfg['tasks'])==560 and len(cfg['first'])==70
    assert all(j['case'][-2:]<='07' and j['orders']==50 for j in cfg['tasks'])
    for stage in ('freight','dispatch'):
        forward,reverse = [panel.wave_order(cfg,stage,a) for a in panel.ARMS]
        assert forward==reverse[::-1] and len(forward)==len({j['key'] for j in forward})
    assert Counter(x['policy'] for x in forward)=={'joint':280,'sequential':280}


def test_no_cached_freight_decision_in_either_direction(cfg):
    codes = read(ROOT/'paid.json')
    for j in cfg['first']:
        paths = [caps.first_path(ROOT/a,j) for a in panel.ARMS]
        hashes = [sha(p) for p in paths]
        assert hashes==[codes[a][panel.key(j)] for a in panel.ARMS]
        assert len(set(hashes+[sha(caps.first_path(audit.audit_vans.BASE,j))]))==3


@pytest.mark.parametrize('name',[SAME,DIFFERENT])
def test_time_and_work_paid_in_full_for_each_cap(cfg,name):
    _,p,paid,code,old = sample(cfg,name)
    for j in cfg['tasks']:
        if panel.key(j)!=panel.key(old['job']) or j['policy']!='sequential':
            continue
        r = read(route(ROOT,'forward',j))
        row,trips = audit.check_record(r,j,'forward',p,paid,code)
        assert row['first_seconds']==paid['wall'] and row['wall']==row['schedule_seconds']+paid['wall']
        assert row['wall']<=j['seconds'] and not row['cutoff']
        assert row['first_evaluations']==paid['result']['info']['evaluations']
        assert row['first_iterations']==paid['result']['info']['iterations']
        assert row['first_evaluations']+row['schedule_evaluations']==row['evaluations']
        assert all(t['peak']<=j['cap'] for t in trips)


@pytest.mark.parametrize('name',[SAME,DIFFERENT])
def test_fixed_constructors_and_new_dispatch_preserve_every_customer(cfg,name):
    j,p,paid,code,saved = sample(cfg,name)
    home = paid['result']['assignment']
    free = p.with_options(free_assignment=True,pool_max=j['cap'])
    q = free.assigned(home)
    for fixed,state in locked_repair.LockedPlanner(q).candidates(inf):
        assert input_assignment(fixed)==home
        for v in state.routes['e2']:
            assert all(home[p.order_map[oid].customer]==v.base for oid,_ in v.actions)
    start = process_time()
    trial = locked_repair.schedule(free,paid)
    r = dict(trial,job=j,arm='forward',first_sha256=code,first_seconds=paid['wall'],cpu=process_time()-start)
    row,_ = audit.check_record(r,j,'forward',p,paid,code)
    assert row['final_id']==saved['final_id'] and row['wall']<6 and not row['cutoff']
    assert r['result']['assignment']==r['prefix']['result']['assignment']==home
    assert not r['counts'].get('partner_trials')


def test_no_extension_if_either_limit_is_exhausted(cfg):
    j,p,paid,_,r = sample(cfg)
    q = p.with_options(pool_max=j['cap']).assigned(paid['result']['assignment'])
    base = r['prefix']['result']
    start = perf_counter()
    for end,work in [(start,100000),(inf,0)]:
        best,changes,stages,counts = locked_repair.refine(q,base,start,end,work)
        assert best is base and not changes and not counts['evaluated']
        assert all(s['cutoff'] for s in stages)


@pytest.mark.parametrize('tag',['assignment','first_sha256','first_seconds','final_id','wall',
                                'iterations','evaluations','prefix','cutoff','snapshot'])
def test_locked_replay_rejects_changed_evidence(cfg,tag):
    j,p,paid,code,r = sample(cfg)
    if tag=='assignment':
        r['result']['assignment'].clear()
    elif tag in ('iterations','evaluations'):
        r['result']['info'][tag] -= 1
    elif tag=='prefix':
        r['prefix']['first_seconds'] = 0.
    elif tag=='cutoff':
        r['cutoff'] = True
    elif tag=='snapshot':
        step = next(s for s in r['stages'] if s['snapshot'])
        step['snapshot']['assignment'].clear()
    else:
        r[tag] = 0
    with pytest.raises(ValueError):
        audit.check_record(r,j,'forward',p,paid,code)


def test_joint_cannot_claim_a_paid_first_stage(cfg):
    j = next(x for x in cfg['tasks'] if x['policy']=='joint')
    r = read(route(ROOT,'forward',j))
    r['first_seconds'] = 3.
    with pytest.raises(ValueError):
        audit.check_record(r,j,'forward',problem(j))


def table(name):
    path = ROOT/'audit'/(name+'.csv')
    assert sha(path)==read(ROOT/'evidence/files.json')['audit/'+path.name]
    return audit.rows(path)


def test_both_arms_have_complete_independently_charged_controls(cfg):
    specs = {(a,t['key']) for a in panel.ARMS for t in cfg['tasks']}
    rows = table('runs')
    assert len(rows)==len(specs)==1120 and {(r['arm'],r['key']) for r in rows}==specs
    paid = read(ROOT/'paid.json')
    for r in rows:
        assert r['cutoff']==r['late']=='0' and 0<float(r['wall'])<=6
        assert max(int(r['evaluations']),int(r['iterations']))<=100000
        charge = float(r['first_seconds'])
        assert float(r['wall'])==pytest.approx(charge+float(r['schedule_seconds']))
        if r['policy']=='joint':
            assert not r['first_sha256'] and not charge
        else:
            assert r['first_sha256']==paid[r['arm']][panel.key(r)] and charge>0
            assert int(r['first_evaluations'])+int(r['schedule_evaluations'])==int(r['evaluations'])


def test_freight_changes_survive_the_four_caps():
    inputs = table('freight')
    assert len(inputs)==70 and sum(int(r['same_route']) for r in inputs)==28
    changed = {r['input'] for r in inputs if int(r['changed_orders'])}
    assert changed=={'strict_CS1_050_R01','strict_CS3_050_R05'}
    cases = table('pairs')
    assert len(cases)==280 and all(r['joint_same_final']=='1' for r in cases)
    assert Counter(panel.key(r) for r in cases if int(r['first_changed']))=={k:4 for k in changed}
    assert all(r['sequential_same_final']=='0' for r in cases if panel.key(r) in changed)


def test_three_cost_changes_reconcile_with_final_routes():
    data = table('comparisons')
    assert len(data)==560
    for r in data:
        gap = float(r['gap'])
        assert r['unmodified_v9']=='1'
        assert gap==pytest.approx(sum(float(r[t]) for t in ('old_gap','freight_gain','locked_gain')),abs=1e-6)
        assert gap==pytest.approx(sum(float(r[t]) for t in ('e1','e2','pool_cost')),abs=1e-6)
        assert float(r['locked_gain'])>=-1e-6
    for r in table('progress'):
        counts = Counter(x['result'] for x in data if x['arm']==r['arm'])
        if r['stage']=='exchange':
            assert all(int(r['joint_'+v])==counts[v] for v in ('win','tie','loss'))
        if r['stage']!='prefix':
            assert r['worse']=='0'


def test_diagnostic_reorders_candidates_without_using_the_comparator():
    offers = [dict(rank=i,queue=c) for i,c in enumerate([11,13,14,9,10,6],1)]
    ranked = check_shortlist.probe_fair.ranked_queue(offers)
    assert [r['rank'] for r in ranked]==[4,5,1,2,3]


def test_cpu_roundoff_is_reported_without_mutating_raw_log():
    log = read(ROOT/'dispatch/0131.json')
    raw = log['readings'][-1]
    assert audit.check_admission(log)==1 and -1e-6<raw['busy']<0
    raw['slots'] = 1
    with pytest.raises(ValueError):
        audit.check_admission(log)
    raw['slots'] = log['slots']
    raw['busy'] = -0.001
    with pytest.raises(ValueError):
        audit.check_admission(log)


def test_subsequent_experiment_is_separate_from_official_pairs():
    losses = {(r['key'],r['arm']):r for r in table('losses')}
    probes = {(r['key'],r['arm']):r for r in table('probes')}
    trials = {(r['key'],r['arm']):r for r in table('shortlist')}
    assert {k for k,a in trials}=={k for k,a in losses}
    assert set(trials)==set(probes)=={(k,a) for k,_ in losses for a in panel.ARMS}
    for t,d in trials.items():
        assert float(d['cost'])<=float(d['fresh_joint'])+1e-6
        assert int(d['evaluations'])<=100000 and float(d['wall'])>=float(d['base_wall'])
        if d['prefix_match']=='1' and d['cutoff']=='0':
            assert float(d['cost'])==pytest.approx(float(probes[t]['top_two_cost']))
        if t in losses:
            assert float(d['official_gap'])==pytest.approx(float(losses[t]['gap'])) and float(d['official_gap'])>0
    a = probes[SAME.replace('sequential','joint'),'forward']
    b = probes[DIFFERENT.replace('sequential','joint'),'forward']
    assert a['joint_selected']=='1' and abs(float(a['frozen_joint_gap']))<1e-6
    assert b['joint_selected']=='0' and b['queue_rank']=='2'
    assert float(b['frozen_joint_gap'])>0 and float(b['after_queue'])>float(b['best_queue'])
    assert float(b['after_fixed_repair'])==pytest.approx(float(b['locked']))
