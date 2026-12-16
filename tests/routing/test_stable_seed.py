"""Same-seed constructor regression checks on the strict development set only."""
from collections import Counter, defaultdict
from math import inf
import pytest

from experiments.joint_assignment.compare_stability import (ARMS, PREV, V3, instance, read, spec)
from experiments.joint_assignment.stable_seed import construct, identity, screen, TRIALS
from experiments.joint_assignment.verify_strict import trace
from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution


@pytest.fixture(scope='module')
def manifest():
    return spec()


def test_no_seed_expansion_or_unpaid_stage(manifest):
    assert manifest['arms']==list(ARMS) and manifest['iterations']==100000
    assert manifest['repetitions']==2 and len(manifest['tasks'])==280
    assert set(manifest['first'])=={f'CS{hub}_050_R0{r}' for hub in range(1,6) for r in range(1,8)}
    assert all(j['seed']==42 and j['seconds']==6 and j['case'] in manifest['first']
               for j in manifest['tasks'])


def example(manifest,name,locked=False):
    j = next(j for j in manifest['tasks'] if j['case']==name and j['cap']==25)
    p = instance(j).with_options(pool_max=j['cap'],free_assignment=True)
    if locked:
        record = read(V3/manifest['first'][name]['path'])
        p = p.assigned(record['result']['assignment'])
    return p


@pytest.mark.parametrize('name',['CS1_050_R01','CS2_050_R03','CS3_050_R07','CS4_050_R03','CS5_050_R06'])
def test_ranked_menus_cover_every_wave_and_ignore_input_order(manifest,name):
    p = example(manifest,name)
    waves = defaultdict(list)
    for o in p.orders:
        waves[o.release_time,o.delivery_window[0]].append(o)
    bands = [waves[k] for k in sorted(waves)]
    a,b = {},{}
    first = screen(p,bands,inf,a)
    assert first and all(first)
    assert first==screen(p,[g[::-1] for g in bands],inf,b)
    assert a==b and a['target']==a['screened'] and min(a['screened'])>=1
    assert max(a['screened'])<=48
    assert screen(p,bands,0,{})==[]


@pytest.mark.parametrize('name',['CS2_050_R03','CS3_050_R07'])
def test_equal_quota_same_clock_independent_seed(manifest,name):
    p = example(manifest,name)
    results = []
    for _ in range(2):
        log,counts = {},Counter()
        plan = construct(p,None,inf,counts,100000,log)
        assert plan and plan['container_pool_size']<=p.pool_max
        assert counts['wave_plans']==sum(log['planned'])<=sum(TRIALS)
        assert not log['timeout'] and log['planned']==log['attempts']
        fixed = p.assigned(plan['assignment'])
        assert len(trace(fixed,plan,'regression'))==50
        assert audit_solution(fixed,plan,repeat=True)['periodic_replay']['valid']
        results.append((identity(plan,p),log,counts))
    assert results[0]==results[1]


def test_paid_mapping_cannot_change(manifest):
    p = example(manifest,'CS2_050_R01',True)
    log,counts = {},Counter()
    ans = construct(p,None,inf,counts,100000,log)
    assert ans and ans['assignment']==input_assignment(p)
    assert max(log['available'])==1
    assert len(trace(p,ans,'paid'))==50
    for stop,limit in [(0,100),(inf,0)]:
        stats = Counter()
        assert construct(p,ans,stop,stats,limit,{}) is ans
        assert stats['evaluated']==0


def test_regressions_include_all_previous_losses(manifest):
    from tools.data.build_jakarta_v2 import rows
    keys = {j['key'] for j in manifest['tasks']}
    losses = [r for r in rows(PREV/'results/pairs.csv') if r['arm']=='balanced' and r['result']=='loss']
    setbacks = [r for r in rows(PREV/'results/changes.csv') if r['policy']=='sequential' and r['result']=='loss']
    assert len(losses)==32 and len(setbacks)==6
    assert all({r['joint_key'],r['sequential_key']}<=keys for r in losses)
    assert all(r['key'] in keys for r in setbacks)


def test_missing_starts_are_separate_from_reproducible_starts():
    from experiments.joint_assignment.report_stability import repeat_pairs, stability
    record = dict(method='v4',key='a',case='case',hub='1',policy='joint',pct='50',
                  assignment='A',layout_id='L',wave_plans='32',initial_id='',initial_cost='',
                  final_id='F',status='FEASIBLE',objective='100',pool='25',e1_km='10',e2_km='30')
    runs = [dict(record,repeat=1),dict(record,repeat=2)]
    runs.extend([dict(record,key='b',repeat=1,initial_id='I',initial_cost='110'),
                 dict(record,key='b',repeat=2,initial_id='I',initial_cost='110',objective='104',final_id='G')])
    runs.extend([dict(record,key='c',repeat=1,initial_id='I',initial_cost='110'),
                 dict(record,key='c',repeat=2,status='NO_SOLUTION_FOUND',objective='',final_id='')])
    pairs = list(repeat_pairs(runs))
    overall = next(stability(pairs))
    assert overall['both_empty']==overall['one_empty']==overall['same_initial']==1
    assert overall['n']==3 and overall['common']==2 and overall['mae']==2 and overall['p95']==4
    assert overall['initial_mae']==0 and overall['varied_after_identical_start']==1
    assert overall['pooled_pct']==pytest.approx(800/404)
    with pytest.raises(ValueError):
        list(repeat_pairs(runs[:-1]))
    with pytest.raises(ValueError):
        list(repeat_pairs(runs+runs[:1]))


def test_replay_rejects_changed_start_and_inflated_counts(manifest):
    from experiments.joint_assignment.audit_stability import check_start
    j = next(j for j in manifest['tasks'] if j['case']=='CS2_050_R01' and
             j['policy']=='sequential' and j['cap']==25)
    q = instance(j)
    p = example(manifest,j['case'],True)
    prior = read(V3/manifest['first'][j['case']]['path'])['result']
    log,counts = {},Counter()
    r = construct(p,None,inf,counts,100000,log)
    cost = audit_solution(p,r)['objective']
    log.update(method='v4',source='coordinated',initial_cost=cost,seed_id=identity(r,p),
               final_id=identity(r,p),initial=r,waves=counts['wave_plans'])
    info = dict(dispatch=counts,warm_start_objective=cost,objective=cost)
    rec = dict(locked_seed='coordinated',construction=log,result=dict(feasible=True,info=info))
    assert check_start(q,j,rec,'v4_1',prior)['initial_feasible']==1
    with pytest.raises(ValueError):
        check_start(q,j,rec,'v4_1',dict(prior,assignment={}))
    with pytest.raises(ValueError):
        check_start(q,j,dict(rec,construction=dict(log,seed_id='bad')),'v4_1',prior)
    log['attempts'][0] += 1
    with pytest.raises(ValueError):
        check_start(q,j,rec,'v4_1',prior)


def test_v3b_matched_budget_and_search_are_unchanged():
    import inspect
    from experiments.joint_assignment import balanced_reuse, stable_seed
    def timed(module):
        body = inspect.getsource(module.schedule)
        body = body[body.index('    require(p.order_count'):body.index('    phase5.check')]
        return body.replace('trial = constructor(', 'trial = construct(').replace('stats,limit,*params)', 'stats,limit)')
    assert timed(stable_seed)==timed(balanced_reuse)
    for name in ('RESERVE','SEED_TIME','END_MARGIN','TRUCK_TIME','SECONDS','SEED'):
        assert getattr(stable_seed,name)==getattr(balanced_reuse,name)


def test_recovery_uses_the_same_timed_search_as_v4():
    import inspect
    from experiments.joint_assignment import recovery_seed, stable_seed
    from experiments.joint_assignment.compare_recovery import spec as recovery
    def timed(module):
        body = inspect.getsource(module.schedule)
        body = body[body.index('    require(p.order_count'):body.index('    phase5.check')]
        return (body.replace('trial = constructor(', 'trial = initial(')
                .replace('stats,limit,*params)', 'stats,limit,evidence)')
                .replace("'recovery' if 'recovery_attempts' in evidence else ", ''))
    assert timed(stable_seed)==timed(recovery_seed)
    assert spec()['tasks']==recovery()['tasks']
    assert spec()['first']==recovery()['first']


@pytest.mark.parametrize('name',['CS1_050_R04','CS3_050_R02','CS3_050_R03','CS3_050_R06','CS4_050_R03'])
def test_staggered_recovery_is_feasible_and_repeatable(manifest,name):
    from experiments.joint_assignment.recovery_seed import initial, MAX_MAPS, PER_MAP
    p = example(manifest,name)
    proof = []
    for _ in range(2):
        log,stats = {},Counter()
        result = initial(p,None,inf,stats,100000,log)
        assert result and not stats['seed_accepted'] and log['recovery_ok']>=1
        assert not log['recovery_cutoff'] and len(log['recovery_attempts'])<=MAX_MAPS
        assert max(log['recovery_attempts'])<=PER_MAP
        assert sum(log['recovery_attempts'])<=stats['evaluated']
        fixed = p.assigned(result['assignment'])
        assert len(trace(fixed,result,'recovery'))==50
        assert audit_solution(fixed,result,repeat=True)['periodic_replay']['valid']
        proof.append((identity(result,p),log,stats))
    assert proof[0]==proof[1]


def test_recovery_respects_budget_and_never_replaces_an_existing_start(manifest):
    from experiments.joint_assignment.recovery_seed import initial, recover
    p = example(manifest,'CS2_050_R01',True)
    log,stats = {},Counter()
    ans = initial(p,None,inf,stats,100000,log)
    assert ans and ans['assignment']==input_assignment(p) and 'recovery_attempts' not in log
    for stop,limit in [(0,100000),(inf,0)]:
        log,stats = {},Counter()
        assert recover(p,stop,stats,limit,log) is None
        assert log['recovery_cutoff'] and not stats['evaluated']
        assert initial(p,ans,stop,stats,limit,log) is ans
    solved = recover(p,inf,Counter(),100000,{})
    assert solved and solved['assignment']==input_assignment(p)
