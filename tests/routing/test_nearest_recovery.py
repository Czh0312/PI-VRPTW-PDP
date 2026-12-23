"""The nearest-site comparison keeps the timed V5 prefix and never reads a witness to solve."""
from collections import Counter

import pytest

from experiments.joint_assignment import audit_nearest_recovery as audit, fair_panel, nearest_recovery as solver
from experiments.joint_assignment.gap_panel import problem, read, route, sha
from tools.data.build_jakarta_v2 import rows

ROOT = solver.ARCHIVE.parent/'m6_nearest_recovery_20261218'
MISSED = ('strict_CS4_020_R02_10_fixed', 'strict_CS4_020_R07_10_fixed')
SIMPLE = 'strict_CS1_020_R02_20_fixed'
PARTIAL = 'strict_CS1_020_R02_10_fixed'


@pytest.fixture(scope='module')
def cfg():
    return solver.plan()


def sample(cfg, name):
    j = next(t for t in cfg['tasks'] if t['key'] == name)
    return j, problem(j), read(route(ROOT, 'forward', j))


def test_nearest_development_panel(cfg):
    assert cfg == read(ROOT/'plan.json')
    assert cfg['workers'] == 3 and cfg['seconds'] == 6 and cfg['seed'] == 42 and cfg['iterations'] == 100000
    assert cfg['partial_collection'] and cfg['attempts'] == 12
    tasks = cfg['tasks']
    assert len(tasks) == 140 and Counter(t['case'] for t in tasks).most_common()[-1][1] == 4
    assert len({j['case'] for j in tasks}) == 35
    assert all(j['scenario'] == 'strict' and j['policy'] == 'fixed' and j['orders'] == 20 and
               '01' <= j['case'][-2:] <= '07' for j in tasks)
    f, r = (fair_panel.wave_order(cfg, 'dispatch', arm) for arm in cfg['arms'])
    assert f == r[::-1]


@pytest.mark.parametrize('key', [*MISSED, PARTIAL, SIMPLE])
def test_fresh_solve_on_original_clock(cfg, key, monkeypatch):
    j, p, saved = sample(cfg, key)
    original = solver.initial_states
    calls = []

    def states(q, stop):
        calls.append(1)
        assert not q.free_assignment and q.partial_collection and q.pool_max == j['cap']
        yield from original(q, stop)

    def forbid(*args, **kwargs):
        pytest.fail('Archived routes cannot be used as warm starts')

    monkeypatch.setattr(solver, 'initial_states', states)
    monkeypatch.setattr(solver, 'read', forbid)
    monkeypatch.setattr(solver.caps, 'transport', forbid)
    fresh = dict(solver.schedule(p.with_options(pool_max=j['cap'], free_assignment=True)), job=j, arm='forward')
    actual = audit.check(fresh, j, 'forward', p, cfg)
    ref = audit.check(saved, j, 'forward', p, cfg)
    assert actual['final_id'] == ref['final_id'] and actual['work_id'] == ref['work_id']
    assert actual['wall'] <= 6 and actual['pool'] <= j['cap']
    assert fresh['result']['assignment'] == solver.input_assignment(p)
    if key in MISSED:
        assert actual['result'] == 'recovered' and not actual['prefix_final']
        assert actual['prefix_trials'] == 8 and not actual['prefix_evaluations']
        assert actual['cost'] < actual['best_start'] and calls == [1]
    elif key == PARTIAL:
        assert actual['result'] == 'win' and actual['prefix_final'] and calls == [1]
    else:
        assert not calls and actual['prefix_id'] == actual['final_id']
        assert actual['result'] == 'tie' and not actual['missing_start']


def test_nearest_scope(cfg):
    j, p, _ = sample(cfg, SIMPLE)
    q = p.with_options(pool_max=j['cap'], free_assignment=True)
    for other in (q.with_options(partial_collection=False), q.with_options(free_assignment=False),
                  q.with_options(objective='transport')):
        with pytest.raises(ValueError, match='20-order'):
            solver.schedule(other)


@pytest.mark.parametrize('change', ['reassigned', 'start', 'moves', 'limit', 'charge', 'step', 'cutoff', 'direction'])
def test_reject_damaged_fallback(cfg, change):
    j, p, rec = sample(cfg, MISSED[1])
    if change == 'reassigned':
        rec['result']['assignment'].popitem()
    elif change == 'start':
        rec['runs'][0]['initial']['e1_trips'].pop()
    elif change == 'moves':
        rec['runs'][0]['moves'].append(500.)
    elif change == 'limit':
        rec['wall'] = 6.1
    elif change == 'charge':
        rec['search_seconds'] = 0
    elif change == 'step':
        rec['result']['info']['dispatch']['alns_tried'] += 1
    elif change == 'cutoff':
        rec['cutoff'] = True
    else:
        rec['arm'] = 'reverse'
    with pytest.raises(ValueError):
        audit.check(rec, j, 'forward', p, cfg)


def test_full_archive_and_common_cost_denominator(cfg):
    pairs = rows(ROOT/'audit/pairs.csv')
    assert len(pairs) == 140
    assert all(r['same_work_id'] == r['same_final_id'] == r['same_result'] == '1' for r in pairs)
    assert {t['key'] for t in pairs if t['historical_failed'] == '1'} == set(MISSED)
    assert all(t['vs_v1'] == 'win' for t in pairs if t['key'] in MISSED)
    assert len(rows(ROOT/'audit/missing.csv')) == 32
    runs = rows(ROOT/'audit/runs.csv')
    for arm in cfg['arms']:
        data = [r for r in runs if r['arm'] == arm]
        assert len(data) == 140
        assert {t['key'] for t in data if t['result'] == 'recovered'} == set(MISSED)
        assert all(not t['saving'] and not t['prefix_cost'] for t in data if t['result'] == 'recovered')
        common = [t for t in data if t['prefix_cost']]
        assert len(common) == 138 and all(float(t['saving']) >= -1e-6 for t in common)
        assert sum(float(t['saving']) for t in common) == pytest.approx(382.041, abs=.001)
        assert all(float(r['wall']) <= 6 and r['cutoff'] == '0' for r in data)
    for name, code in read(ROOT/'evidence/files.json').items():
        assert sha(ROOT/name) == code
