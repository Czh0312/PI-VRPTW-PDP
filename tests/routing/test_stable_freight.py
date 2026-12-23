"""Separate first-stage repeatability, paid scheduling and joint cost effects."""
from collections import Counter

import pytest

from experiments.joint_assignment import (audit_stable_freight as audit, fair_panel, run_stable_freight as run,
                                          stable_freight as freight)
from experiments.joint_assignment.gap_panel import caps, problem, read, route, sha
from tools.data.build_jakarta_v2 import rows

ROOT = run.JOINT.parent/'m6_freight_stable_20261218'


@pytest.fixture(scope='module')
def cfg():
    return run.plan()


def sample(cfg, scenario='strict'):
    j = next(t for t in cfg['first'] if t['scenario'] == scenario)
    q = problem(j).with_options(free_assignment=True, pool_max=j['boxes'], objective='transport')
    return j, q, read(caps.first_path(ROOT/'forward', j))


def test_paired_panel_and_scope(cfg):
    assert cfg == read(ROOT/'plan.json')
    assert cfg['workers'] == 3 and cfg['seconds'] == 6 and cfg['seed'] == 42
    assert cfg['freight_seconds'] == 3 and cfg['freight_iterations'] == 50000
    assert cfg['iterations'] == 100000 and cfg['steps'] == 48
    assert len(cfg['first']) == 70 and len(cfg['tasks']) == 280
    assert len(cfg['seven']) == 7 and set(cfg['old_changed']) <= set(cfg['old_work'])
    assert Counter(j['scenario'] for j in cfg['tasks']) == {'strict': 140, 'mixed': 140}
    assert all(j['policy'] == 'sequential' and j['orders'] == 50 and '01' <= j['case'][-2:] <= '07'
               for j in cfg['tasks'])
    for stage in ('freight', 'dispatch'):
        f, r = (fair_panel.wave_order(cfg, stage, arm) for arm in cfg['arms'])
        assert f == r[::-1]


@pytest.mark.parametrize('level', ['strict', 'mixed'])
def test_fresh_freight_without_archived_solutions(cfg, level, monkeypatch):
    j, q, saved = sample(cfg, level)

    def forbid(*args, **kwargs):
        pytest.fail('A fresh first stage may only use its input problem')

    monkeypatch.setattr(run, 'reference', forbid)
    monkeypatch.setattr(caps, 'transport', forbid)
    monkeypatch.setattr(run.run_fair, 'solve', forbid)
    monkeypatch.setattr(run, 'read', forbid)
    trial = dict(freight.search(q), arm='forward')
    assert audit.check_selection(trial, j, q, cfg, 'forward') == audit.check_selection(saved, j, q, cfg, 'forward')
    assert trial['no_reissue'] == saved['no_reissue']
    assert trial['result']['info']['objective_mode'] == 'transport'
    assert trial['result']['info']['objective'] == pytest.approx(trial['result']['info']['transport_cost'])


def test_freight_rejects_non_protocol_inputs(cfg):
    j, q, _ = sample(cfg)
    for other in (problem(j), q.with_options(pool_max=25), q.with_options(partial_collection=False)):
        with pytest.raises(ValueError, match='full-pool'):
            freight.search(other)


@pytest.mark.parametrize('change', ['time', 'work', 'winner', 'assignment', 'rank', 'price', 'direction', 'truncated'])
def test_reject_damaged_first_stage(cfg, change):
    j, q, rec = sample(cfg)
    i = rec['selected']
    if change == 'time':
        rec['wall'] = 3.01
    elif change == 'work':
        rec['work']['alns_tried'] -= 1
    elif change == 'winner':
        rec['selected'] = (i+1) % len(rec['candidates'])
    elif change == 'assignment':
        rec['candidates'][i]['assignment'].popitem()
    elif change == 'rank':
        rec['ranks'][-1] = rec['ranks'][0]
    elif change == 'price':
        rec['candidates'][i]['vans'] -= .01
    elif change == 'direction':
        rec['arm'] = 'reverse'
    else:
        rec['cutoff'] = True
    with pytest.raises(ValueError):
        audit.check_selection(rec, j, q, cfg, 'forward')


def test_each_cap_pays_full_charge_from_its_own_direction(cfg):
    codes = run.payments(ROOT, cfg)
    assert codes == read(ROOT/'paid.json')
    runs = {(r['key'], r['arm']): r for r in rows(ROOT/'audit/runs.csv')}
    assert len(runs) == 560
    for j in cfg['first']:
        k = fair_panel.key(j)
        assert codes['forward'][k] != codes['reverse'][k]
        for arm in cfg['arms']:
            first = read(caps.first_path(ROOT/arm, j))
            batch = [runs[s['key'], arm] for s in cfg['tasks'] if fair_panel.key(s) == k]
            assert [int(t['pct']) for t in batch] == [100, 80, 60, 50]
            for t in batch:
                assert t['first_sha256'] == codes[arm][k] and first['wall'] == float(t['first_seconds'])
                assert float(t['wall']) == pytest.approx(first['wall']+float(t['schedule_seconds']))
                assert int(t['iterations']) == first['result']['info']['iterations'] + int(t['schedule_evaluations'])
                assert int(t['evaluations']) == first['result']['info']['evaluations'] + int(t['schedule_evaluations'])
                assert t['late'] == t['cutoff'] == '0' and float(t['wall']) <= 6
    j = cfg['tasks'][0]
    rec = read(route(ROOT, 'forward', j))
    first = read(caps.first_path(ROOT/'forward', j))
    rec['first_seconds'] = 0
    with pytest.raises(ValueError):
        audit.audit_fair.check_record(rec, j, 'forward', problem(j), first, codes['forward'][fair_panel.key(j)])


def test_cost_attribution_and_repeatability(cfg):
    base = {r['key']: r for r in rows(run.JOINT/'audit/pairs.csv')}
    pairs = rows(ROOT/'audit/pairs.csv')
    assert len(base) == len(pairs) == 280
    assert {r['key'] for r in rows(ROOT/'audit/prior23.csv')} == set(cfg['old_changed'])
    assert {r['key'] for r in rows(ROOT/'audit/prior59.csv')} == set(cfg['old_work'])
    assert all(r['same_search_id'] == r['same_route'] == '1' for r in rows(ROOT/'audit/freight.csv'))
    assert all(r['same_final'] == r['same_work'] == r['same_result'] == '1' for r in pairs)
    changes = {(t['key'], t['arm']): t for t in rows(ROOT/'audit/control_change.csv')}
    assert len(changes) == 560
    for row in pairs:
        for arm in cfg['arms']:
            change = changes[row['key'], arm]
            old = base[row['key']]
            delta = sum(float(change[t]) for t in ('e1', 'e2', 'pool_cost'))
            assert row[arm+'_joint'] == old[arm+'_joint']
            assert float(row[arm+'_cost']) == pytest.approx(float(old[arm+'_sequential'])+delta)
            assert float(row[arm+'_gap']) == pytest.approx(float(old[arm+'_gap'])-delta, abs=1e-6)
    stats = read(ROOT/'audit/stability.json')
    assert stats['stable'] and stats['joint_no_losses']
    assert stats['freight']['same_old_assignment'] == 65
    assert stats['freight']['same_old_route'] == 26
    assert len(cfg['old_changed']) == 23 and len(cfg['old_work']) == 59
    for name, code in read(ROOT/'evidence/files.json').items():
        assert sha(ROOT/name) == code
