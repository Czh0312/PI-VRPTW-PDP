"""Tight 50-order development tasks only. Never supply a baseline route to joint search."""
from collections import Counter
from copy import deepcopy
from itertools import combinations
from math import inf

import pytest

from experiments.joint_assignment.audit_search import stage_log
from experiments.joint_assignment.compare_search import ARMS, V3, instance, order, read, spec
from experiments.joint_assignment.report_search import diagnosis, historical, outcomes
from experiments.joint_assignment.search_control_run import control_plan
from experiments.joint_assignment.stable_search import schedule, shortlist, trajectory
from experiments.joint_assignment.verify_strict import trace
from experiments.joint_assignment.wave_candidates import candidates, pair_menu
from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_reported_solution


@pytest.fixture(scope='module')
def plan():
    return spec()


def task(plan,case,cap=25,policy='joint'):
    return next(j for j in plan['tasks'] if j['case']==case and j['policy']==policy and j['cap']==cap)


def setup_case(plan,j):
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    first = read(V3/plan['first'][j['case']]['path']) if j['policy']=='sequential' else None
    return p,first


def test_plan_and_alternating_order(plan):
    assert plan['seed']==42 and plan['seconds']==6 and plan['iterations']==100000
    assert plan['workers']==8 and plan['threads']==1
    assert len(plan['tasks'])==280 and len(plan['first'])==35
    control = control_plan()
    assert control['workers']==3 and control['methods']==['v5']
    assert all(plan[k]==control[k] for k in ('tasks','first','source','seed','seconds','iterations'))
    one,two = [list(order(plan['tasks'],i)) for i in (1,2)]
    assert Counter(arm for arm,_ in one+two)=={arm:280 for arm in ARMS}
    for (a,j),(b,k) in zip(one,two):
        assert j==k and 1<=int(j['case'][-2:])<=7
        assert j['scenario']=='tight' and j['orders']==50
        assert a.split('_')[0]!=b.split('_')[0]


def test_immutable_historical_cohort():
    keys = historical()
    d = list(diagnosis())
    assert len(keys)==23 and len(d)==46 and len({x['case'] for x in d})==10
    assert Counter(x['joint_key'] for x in d)==dict.fromkeys(keys,2)
    assert sum(x['changed_orders']==0 for x in d)==20
    assert sum(x['gap_objective'] for x in d)==pytest.approx(142.65984431)
    assert all(not x['sequential_lower_pool_found'] and not x['joint_lower_pool_found'] for x in d)


def test_incomplete_comparison_is_rejected_and_ties_are_not_wins():
    pair = dict(joint_key='k',case='test',pct=50,hub='test',result='tie',gain=0.)
    records = [dict(pair,arm=a) for a in ARMS]
    records[0].update(result='loss',gain=-1.)
    records[2].update(result='loss',gain=-.5)
    summary = list(outcomes(records,{'k'}))
    assert [t['persistent_loss'] for t in summary]==[1,0]
    assert summary[1]['first']==summary[1]['second']=='tie'
    with pytest.raises(ValueError):
        list(outcomes(records[:-1],{'k'}))


def test_local_pair_cost_matches_exhaustive_pairing(plan):
    p,_ = setup_case(plan,task(plan,'CS4_050_R03'))
    s = sorted(p.satellites)[0]
    ids = tuple(sorted(p.order_map)[:4])
    km, groups = pair_menu(p)(s,ids)
    def cost(pair):
        a,b = [p.order_map[i].customer for i in pair]
        return p.distance(s,a)+p.distance(a,b)+p.distance(b,s)
    assert sorted(x for g in groups for x in g)==list(ids)
    # All four fit pairwise in this unit-demand example with metric distances.
    assert km==pytest.approx(min(cost(ab)+cost(tuple(i for i in ids if i not in ab))
                                 for ab in combinations(ids,2)))


def test_fixed_candidates_keep_paid_mapping_and_check_time(plan):
    j = task(plan,'CS1_050_R02',policy='sequential')
    p,first = setup_case(plan,j)
    mapping = first['result']['assignment']
    q = p.assigned(mapping)
    assert not list(candidates(q,0)) and not list(candidates(p,0))
    generated = list(candidates(q,inf))
    assert any(st for _,_,st in generated)
    assert all(not fixed.free_assignment and input_assignment(fixed)==mapping for _,fixed,_ in generated)
    assert not shortlist({})
    stats = Counter()
    assert trajectory(q.with_options(pool_max=50),first['result'],0,stats,1000) is None
    assert not stats['alns_tried'] and not stats['evaluated']


@pytest.mark.parametrize('case,cap',[('CS4_050_R03',25),('CS3_050_R06',40),('CS5_050_R04',25)])
def test_same_seed_repeats_routes_and_locks(case,cap,plan):
    results = {}
    for policy in ('joint','sequential'):
        j = task(plan,case,cap,policy)
        p,first = setup_case(plan,j)
        q = p.assigned(first['result']['assignment']) if first else p
        with pytest.raises(ValueError):
            schedule(p,'sequential' if first is None else 'joint',first)
        runs = [schedule(p,policy,first) for _ in range(2)]
        for rec in runs:
            r = rec['result']
            assert r['feasible'] and len(trace(q,r,j['key']))==50
            audit = audit_reported_solution(q,r)
            assert audit['valid'] and audit['periodic_replay']['cycles']==2
            assert r['container_pool_size']<=cap
            assert r['info']['seed']==42 and not r['info']['proven_optimal']
            assert r['info']['objective']<=rec['construction']['initial_cost']+1e-6
            assert rec['first_seconds']==(first['wall'] if first else 0)
            assert rec['iteration_limit']==100000-(first['result']['info']['iterations'] if first else 0)
            assert rec['wall']<=6
            assert all(s['reason']=='complete' for s in stage_log(dict(rec,job=j),plan))
            if first:
                assert r['assignment']==first['result']['assignment']
        assert runs[0]['construction']['final_id']==runs[1]['construction']['final_id']
        assert runs[0]['result']['info']['objective']==runs[1]['result']['info']['objective']
        results[policy] = runs[0]['result']['info']['objective']
        bad = deepcopy(runs[0])
        bad['result']['info']['dispatch']['stages'][-1]['solution']='changed'
        with pytest.raises(ValueError):
            stage_log(dict(bad,job=j),plan)
        bad = deepcopy(runs[0])
        bad['result']['info']['dispatch']['stages'][1]['accepted']=100001
        with pytest.raises(ValueError):
            stage_log(dict(bad,job=j),plan)
    assert results['joint']<=results['sequential']+1e-6


def test_elapsed_clock_is_not_trimmed_or_mixed_across_arms(plan):
    from experiments.joint_assignment.audit_search import measured_job
    from experiments.joint_assignment.report_search import punctual
    j = task(plan,'CS4_050_R03')
    p,_ = setup_case(plan,j)
    rec = schedule(p,'joint',None)
    rec.update(solver_seconds=6.01,wall=6.15)
    row = measured_job(rec,j,p,None,None)
    assert row['wall']==6.15 and row['final_replay']==1
    records = [dict(case='example',pct=str(pct),arm=arm,policy=pol,on_time=1)
               for pct in (50,60) for arm in ARMS for pol in ('joint','sequential')]
    records[0]['on_time'] = 0
    assert punctual(records,ARMS)==records[8:]
    with pytest.raises(ValueError):
        punctual(records[1:],ARMS)
    rec['solver_seconds']=6.2
    with pytest.raises(ValueError):
        measured_job(rec,j,p,None,None)
