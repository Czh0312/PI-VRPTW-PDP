"""Regression checks for the isolated layout-clock sensitivity."""
from collections import Counter
from inspect import getsource

from experiments.joint_assignment import balanced_reuse as split, dispatch_v3, return_waves
from experiments.joint_assignment.compare_balanced import spec


def test_leftover_time_is_shared_without_extending_the_deadline():
    assert split.band_deadline(10,22,4)==13
    assert split.band_deadline(10,22,3)==14
    assert split.band_deadline(16,22,1)==22
    assert split.band_deadline(23,22,2)==22


def test_only_the_wave_screening_deadline_is_changed():
    original = getsource(return_waves.construct)
    assert getsource(split.construct)==original.replace(
        'options = layouts(q, ledger[k], cutoff)',
        'until = band_deadline(perf_counter(),cutoff,len(ledger)-len(orderings))\n'
        '        options = layouts(q, ledger[k], until)')


def test_full_arm_uses_exact_v3_time_and_iteration_accounting():
    body = getsource(dispatch_v3.schedule).split('    start,cpu =',1)[1]
    body = body.replace("    if arm=='v3':\n",'')
    begin,end = body.index('        trial = construct'),body.index('    seed_wall')
    body = body[:begin]+''.join(s[4:] for s in body[begin:end].splitlines(True))+body[end:]
    body = body.replace("(TRUCK_TIME if arm!='clock' else 0.)",'TRUCK_TIME')
    body = body.replace("if arm!='clock' and result['feasible']","if result['feasible']")
    body = body.replace("arm in ('sweep','v3')",'True')
    assert getsource(split.schedule).split('    start,cpu =',1)[1]==body


def test_no_omitted_hub_or_cross_policy_sharing():
    settings = spec()
    jobs = settings['tasks']
    assert settings['seed']==42 and settings['seconds']==6 and len(settings['first'])==35
    assert settings['arms']==['v3','balanced']
    assert all(j['scenario']=='tight' and j['orders']==50 and j['case'] in settings['first']
               and 1<=int(j['case'][-2:])<=7 for j in jobs)
    assert Counter((j['case'][:3],j['policy']) for j in jobs)=={
        ('CS'+str(i),p):28 for i in range(1,6) for p in ('joint','sequential')}


def test_wave_candidate_reaches_the_stock_decoder():
    from math import inf
    from experiments.joint_assignment.compare_balanced import instance
    j = next(j for j in spec()['tasks'] if j['key']=='tight_CS2_050_R01_25_joint')
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    stats = Counter()
    r = split.construct(p,None,inf,stats,120)
    assert r and stats['decodes']>0 and stats['seed_accepted']>0
    assert r['container_pool_size']<=j['cap'] and r['audit']['periodic_replay']['cycles']==2
