"""All three policies use one paid clock in each direction. Prior slices stay immutable."""
from collections import Counter

import pytest

from experiments.joint_assignment import audit_panel_acceptance as audit, panel_acceptance as runner
from experiments.joint_assignment.gap_panel import ARCHIVE, caps, problem, read, route, sha
from tools.data.build_jakarta_v2 import rows

ROOT = ARCHIVE.parent/'m6_joint_panel_20261218'


@pytest.fixture(scope='module')
def cfg():
    return runner.plan()


def test_development_only_and_no_duplicate_costs(cfg):
    assert cfg == read(ROOT/'plan.json')
    assert cfg['seed'] == 42 and cfg['seconds'] == 6 and cfg['workers'] == 3 and cfg['iterations'] == 100000
    jobs = read(ARCHIVE/'panel.json')['tasks']
    assert len(jobs) == len({t['key'] for t in jobs}) == 3780
    assert Counter(runner.archive(t) for t in jobs) == {
        None: 3080, runner.JOINT: 280, runner.SEQUENTIAL: 280, runner.NEAREST: 140}
    assert Counter((t['scenario'], t['orders'], t['policy'], t['labels'][0]) for t in jobs) == {
        (s, n, p, cap): 35 for s in ('strict', 'mixed', 'tight') for n in (7, 20, 50)
        for p in ('fixed', 'sequential', 'joint') for cap in (100, 80, 60, 50)}
    assert all('01' <= j['case'][-2:] <= '07' for j in jobs)
    assert len(cfg['first']) == len({runner.key(t) for t in cfg['first']}) == 245
    for stage in ('freight', 'dispatch'):
        assert runner.order(cfg, stage, 'forward') == list(reversed(runner.order(cfg, stage, 'reverse')))


def sample(cfg, level, size, policy):
    j = next(t for t in cfg['tasks'] if t['policy']==policy and t['orders']==size and t['scenario']==level
             and t['labels']==[50])
    p = problem(j)
    first, code = (audit.check_first(ROOT/'forward', j, p) if policy=='sequential' else (None, None))
    return j, p, first, code


@pytest.mark.parametrize('level,size,policy', [('mixed', 7, 'fixed'), ('strict', 20, 'joint'),
                                                ('tight', 20, 'sequential'), ('tight', 50, 'joint')])
def test_fresh_dispatch_is_legal_and_improvement_keeps_assignment(cfg, level, size, policy, monkeypatch):
    j, p, first, code = sample(cfg, level, size, policy)

    def forbid(*args, **kwargs):
        pytest.fail('The solver must not import another policy or reference solution')

    monkeypatch.setattr(runner, 'archive', forbid)
    monkeypatch.setattr(runner, 'read', forbid)
    fresh = runner.panel_search.schedule(p.with_options(pool_max=j['cap'], free_assignment=True), policy, first)
    rec = dict(fresh, arm='forward', job=j)
    if first:
        rec['first_sha256'] = code
    row = audit.run_record(rec, j, 'forward', p, cfg, first, code)
    assert row['feasible'] and row['wall'] <= cfg['seconds']
    assert row['cost'] <= row['before']+1e-6
    assert rec['result']['assignment'] == rec['prefix']['result']['assignment']
    assert row['first_seconds'] == (first['wall'] if first else 0)
    if size == 50:
        assert not rec['shapes']


def test_independent_transport_feasibility(cfg):
    j = cfg['first'][0]
    q = problem(j).with_options(pool_max=j['boxes'], free_assignment=True, objective='transport')
    rec = runner.panel_search.freight(q)
    assert rec['result']['feasible'] and rec['wall'] < cfg['freight_seconds']
    assert rec['result']['info']['objective_mode'] == 'transport'
    assert abs(rec['result']['info']['transport_cost']-rec['result']['info']['objective']) < 1e-6
    assert rec['no_reissue'] == runner.panel_search.no_reissue_ledger(q, rec['result'])
    with pytest.raises(ValueError):
        runner.panel_search.freight(q.with_options(pool_max=j['boxes']-1))


@pytest.mark.parametrize('change', ['charge', 'seed', 'effort', 'prefix', 'map', 'payment', 'price'])
def test_detect_unpaid_or_corrupted_run(cfg, change):
    j, p, first, code = sample(cfg, 'strict', 7, 'sequential')
    rec = read(route(ROOT, 'forward', j))
    if change == 'charge':
        rec['first_seconds'] = 0.
    elif change == 'seed':
        rec['result']['info']['seed'] += 1
    elif change == 'effort':
        rec['result']['info']['iterations'] -= 1
    elif change == 'prefix':
        rec['search_seconds'] = 0.
    elif change == 'map':
        rec['result']['assignment'].popitem()
    elif change == 'payment':
        rec['first_sha256'] = 'replaced'
    elif change == 'price':
        rec['result']['info']['objective'] -= .1
    with pytest.raises(ValueError):
        audit.run_record(rec, j, 'forward', p, cfg, first, code)


def test_missing_and_losses_are_not_charged_as_savings():
    a = dict(arm='forward', key='k', case='c', scenario='strict', orders=7, cap=4, pct=50,
             comparable=1, result='loss', benchmark='sequential', saving=-2., joint=21., control=19.,
             main='e1', changed_orders=2)
    b = dict(a, key='b', result='unpaired', comparable=0, joint=None, control=300., saving=None)
    c = dict(a, key='c', result='win', saving=3., joint=10., control=13.)
    d = dict(a, arm='reverse')
    groups = list(audit.summarize([a, b, c]))
    assert all(r['matched'] == 2 and r['missing'] == 1 and r['saving'] == 1 and not r['passed'] for r in groups)
    assert not list(audit.persistent([a, dict(d, result='tie')]))
    assert list(audit.persistent([a, d]))[0]['reverse_gap'] == 2


def test_archive_covers_every_policy_and_pair(cfg):
    stats = read(ROOT/'audit/stability.json')
    assert stats['runs'] == 7560 and stats['fresh'] == 6160 and stats['paired'] == 3780
    assert stats['freight']['n'] == 315 and stats['comparisons'] == 5040
    assert stats['accepted'] == (all(stats['gates'].values()) and stats['complete_work'])
    groups = rows(ROOT/'audit/groups.csv')
    blocks = [r for r in groups if int(r['pct'])]
    assert len(blocks) == 144 and all(int(r['n']) == 35 for r in blocks)
    assert stats['failed_groups'] == sum(int(t['passed']) == 0 for t in blocks)
    attempts = rows(ROOT/'audit/runs.csv')
    assert len({(t['key'], t['arm']) for t in attempts}) == 7560
    for row in attempts:
        assert bool(row['first_sha256']) == (row['policy']=='sequential')
        assert (float(row['first_seconds']) > 0) == (row['policy']=='sequential')
    for name, digest in read(ROOT/'evidence/files.json').items():
        assert sha(ROOT/name) == digest


def test_recheck_covers_changed_work_and_original_cutoffs():
    from experiments.joint_assignment import recheck_panel_time as retest
    folder = ROOT.parent/'m6_panel_retest_20261218'
    cfg = retest.settings()
    assert cfg == read(folder/'plan.json') and cfg['original_seconds'] == .64
    assert cfg['seed_seconds'] == 1.8 and cfg['seconds'] == 6 and retest.recovery_seed.SEED_TIME == .64
    issues = {r['key'] for r in rows(ROOT/'audit/differences.csv')}
    issues.update(r['key'] for r in rows(ROOT/'audit/runs.csv') if int(r['cutoff']) or int(r['late']))
    assert len(issues) == 49 and issues == {j['key'] for j in cfg['tasks']}
    probes = rows(folder/'audit/pairs.csv')
    assert {r['key'] for r in probes} == issues
    assert all(r['same_final_id'] == r['same_start_id'] == r['same_work_id'] == '1' for r in probes)
    assert all(r['new_cutoff'] == r['new_late'] == '0' for r in rows(folder/'audit/runs.csv'))
    for name, digest in read(folder/'evidence/files.json').items():
        assert sha(folder/name) == digest
