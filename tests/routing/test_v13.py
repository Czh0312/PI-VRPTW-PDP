"""V13 acceptance protocol, protected work, candidate identity and negative replay checks."""
from collections import Counter
from copy import deepcopy
from time import perf_counter

import pytest

from experiments.joint_assignment import (audit_v13 as audit, run_v12 as protocol, run_v13 as run,
                                           v13_pressure as pressure, v13_search as solver)
from experiments.joint_assignment.gap_panel import ARCHIVE, problem, read, route
from experiments.joint_assignment.stable_seed import identity
from tools.data.build_jakarta_v2 import rows

ROOT = ARCHIVE.parent/'m6_v13_fair_20261219'
RECLAIM = ARCHIVE.parent/'m6_v13_reclaim_20261219'
LOAD = ARCHIVE.parent/'m6_v13_load_20261219'
FULL = 'strict_CS2_050_R04_50_joint'
MIXED = 'mixed_CS3_050_R03_48_joint'
TIGHT = 'tight_CS1_050_R06_40_joint'


def load(key, arm='forward'):
    raw = read(route(ROOT, arm, dict(key=key)))
    j = raw['job']
    return problem(j).with_options(free_assignment=True, pool_max=j['cap']), j, raw


@pytest.fixture(scope='module')
def plan():
    return run.settings()


def test_same_development_protocol(plan):
    old = read(audit.PREVIOUS/'plan.json')
    assert plan == read(ROOT/'plan.json')
    for field in ('tasks', 'workers', 'threads', 'models', 'panel', 'seconds', 'iterations', 'seed',
                  'freight_seconds', 'freight_iterations', 'start_tolerance', 'epsilon', 'arms'):
        assert old[field] == plan[field]
    assert plan['margin'] == .30 and old['margin'] == .60 and plan['seconds'] == 6
    assert plan['gates'][:-2] == old['gates']
    jobs = list(protocol.tasks(plan))
    assert len(jobs) == 2520 and len(plan['tasks']) == 1260
    assert all(1 <= int(j['case'][-2:]) <= 7 for j in plan['tasks'])
    for (a, group), (b, other) in zip(jobs[:1260], reversed(jobs[1260:]), strict=True):
        assert (a, b) == ('forward', 'reverse')
        assert {j['key'] for j in group} == {j['key'] for j in other}
        assert all(x['policy'] != y['policy'] for x, y in zip(group, other, strict=True))
        assert all(j['sha256'] == group[0]['sha256'] for j in group)
    assert set(Counter((i, j['policy']) for _, group in jobs for i, j in enumerate(group)).values()) == {840}


@pytest.mark.parametrize('n', [0, 1, 2])
def test_time_is_reserved_for_pending_work(n):
    stop = 200.
    bounds = solver.budgets(stop, n)
    assert bounds['partners']-bounds['rebuild'] == pytest.approx(solver.PARTNERS)
    assert bounds['locked']-bounds['partners'] == pytest.approx(n*solver.LOCKED)
    assert stop-bounds['locked'] == pytest.approx((n+1)*solver.FINAL)


def test_restore_bindings_on_failure():
    old = (solver.joint.dispatch, solver.joint.MARGIN, solver.base.MARGIN,
           solver.v11_pairs.polish, solver.locked_repair.MARGIN, solver.v11_proposal.proposal)
    with pytest.raises(RuntimeError):
        with solver.protected('joint', [], perf_counter()+5.7):
            assert solver.joint.dispatch is not old[0]
            assert solver.base.MARGIN == solver.joint.MARGIN == .30
            raise RuntimeError
    assert old == (solver.joint.dispatch, solver.joint.MARGIN, solver.base.MARGIN,
                   solver.v11_pairs.polish, solver.locked_repair.MARGIN, solver.v11_proposal.proposal)


def test_cross_site_pairing_survives_exhausted_rebuild():
    p, _, raw = load(MIXED)
    moves = solver.repair_pairs.moves
    tick = perf_counter()
    events = []
    step = solver.partnered(p, raw['core']['prefix'], tick, dict(rebuild=tick-1, partners=tick+5), events)
    assert step['cutoff'] and [e['cutoff'] for e in events] == [True, False]
    assert [e['stage'] for e in events] == ['rebuild', 'partners']
    assert step['counts']['partner_trials'] > 0
    assert solver.repair_search.repair_pairs.moves is moves


def test_earlier_loser_can_win_after_matching():
    p, _, raw = load(FULL)
    c = raw['core']
    original = [c['v9'], *c['candidates']]
    before = deepcopy(original)
    events, work = [], Counter()
    choice, trials = solver.decide(p, original, perf_counter()+6, events, work)
    assert original == before
    assert len(trials) == len(events) == 3 and not any(e['cutoff'] for e in events)
    assert trials[2]['before'] > trials[0]['before'] and choice['slot'] == 2
    assert choice['cost'] < trials[0]['cost']-solver.EPS
    assert choice['cost'] == pytest.approx(59.07871499654013)
    assert work['evaluated'] == sum(t['counts'].get('evaluated', 0) for t in trials)


def test_identical_schedule_reuses_one_pass_without_losing_a_slot():
    p, _, raw = load(FULL)
    option = raw['core']['v9']
    events = []
    winner, trials = solver.decide(p, [option, deepcopy(option)], perf_counter()+6, events, Counter())
    assert len(events) == 1 and len(trials) == 2 and winner['slot'] == 0
    assert trials[1]['reused'] and not trials[1]['counts']
    assert trials[0]['cost'] == trials[1]['cost']


def test_no_history_or_other_policy_needed(monkeypatch):
    p, _, _ = load('strict_CS1_007_R01_7_joint')

    def blocked(*args, **kwargs):
        pytest.fail('No historical solution can be read during search')

    calls = []
    original = solver.base.panel_search.freight

    def fresh(full):
        assert full.objective_mode == 'transport' and full.pool_max == full.total
        result = original(full)
        calls.append(result)
        return result

    monkeypatch.setattr(audit, 'history', blocked)
    monkeypatch.setattr(protocol, 'read', blocked)
    monkeypatch.setattr(solver.base.panel_search, 'freight', fresh)
    for cap in (6, 7):
        r = solver.solve(p.with_options(pool_max=cap), 'sequential')
        assert r['freight'] is calls[-1] and r['wall'] > r['freight']['wall']
        assert r['iterations'] > r['freight']['result']['info']['iterations']
        assert r['result']['assignment'] == r['freight']['result']['assignment']
    assert len(calls) == 2 and calls[0] is not calls[1]
    solver.solve(p, 'joint')
    assert len(calls) == 2


@pytest.mark.parametrize('fault', ['slot', 'missing', 'alias', 'seed', 'clock', 'stage', 'late', 'winner',
                                   'counts', 'fee', 'iteration', 'freight', 'order', 'before'])
def test_replay_refuses_corrupt_finalists(plan, fault):
    p, j, r = load(FULL)
    c, spans = r['core'], r['protection']
    if fault == 'slot':
        c['trials'][1]['slot'] = 2
    elif fault == 'missing':
        c['trials'].pop()
    elif fault == 'alias':
        c['trials'][1]['reused'] = True
    elif fault == 'seed':
        c['candidates'][0]['rank'] += 1
    elif fault == 'clock':
        spans[1]['stop'] += .15
    elif fault == 'stage':
        spans.pop(2)
    elif fault == 'late':
        spans[-1]['end'] = spans[-1]['stop']+.01
    elif fault == 'winner':
        c['selected'] = 0 if c['selected'] else 1
    elif fault == 'counts':
        c['trials'][1]['counts']['evaluated'] = 999
    elif fault == 'fee':
        r['result']['info']['objective'] += .1
    elif fault == 'iteration':
        r['iterations'] += 3
    elif fault == 'freight':
        r['freight'] = {}
    elif fault == 'order':
        c['candidates'].reverse()
    else:
        c['trials'][1]['before'] -= .1
    with pytest.raises(ValueError):
        audit.examine(p, j, 'forward', r, plan)


def test_locked_pairing_replayed(plan):
    p, j, raw = load(TIGHT)
    row, _, events, candidates = audit.examine(p, j, 'forward', raw, plan)
    assert row['slots'] == 2 and row['final_id'] == identity(raw['result'], p)
    assert sum(r['stage'] == 'polish' for r in events) == sum(1-t['cached'] for t in candidates)
    assert sum(t['selected'] for t in candidates) == 1
    raw['protection'][-1]['stop'] += .15
    with pytest.raises(ValueError):
        audit.examine(p, j, 'forward', raw, plan)


@pytest.mark.parametrize('root', [ROOT, RECLAIM])
def test_panel_coverage_and_decision(plan, root):
    summary = read(root/'audit/stability.json')
    assert summary['runs'] == summary['initial'] == summary['feasible'] == 7560
    assert summary['groups'] == summary['inputs'] == 2520 and summary['pairs'] == 3780
    assert summary['accepted'] == all(summary['gates'].values())
    assert list(summary['gates']) == plan['gates']
    assert len(rows(root/'audit/inputs.csv')) == 315
    assert len(rows(root/'audit/focus.csv')) == 22
    assert len([r for r in rows(root/'audit/groups.csv') if int(r['pct']) and r['matched'] == '35']) == 144
    data = rows(root/'audit/runs.csv')
    assert all(0 <= float(r['export']) < float(r['wall']) for r in data)
    assert max(float(r['export']) for r in data) == summary['export']['maximum']
    assert summary['gates'][plan['gates'][-2]] == all(int(r['protected']) for r in data)
    assert summary['gates'][plan['gates'][-1]] == (not rows(root/'audit/persistent.csv'))
    large = [t for t in data if t['policy']=='joint' and t['orders']=='50' and t['scenario']!='tight']
    assert len(large) == 560
    assert all(int(t['cutoff']) or int(t['finalists']) == 3 for t in large)


def test_pressure_protocol_and_charged_time():
    cfg = pressure.settings()
    assert cfg == read(LOAD/'plan.json') and len(cfg['tasks']) == 12
    assert len(list(pressure.order(cfg))) == 60
    data = rows(LOAD/'audit/runs.csv')
    assert len(data) == 120
    for t in data:
        assert float(t['paused']) <= float(t['wall'])
        if not int(t['cutoff']):
            assert float(t['paused'])+.005 >= float(t['requested'])


def test_cached_topology_is_local_validated_and_independent():
    from experiments.joint_assignment import v13_reclaim as v
    p, _, raw = load('mixed_CS1_050_R06_48_joint')
    r = raw['result']
    fixed = p.assigned(r['assignment'])
    stats = Counter()
    get = v.warm_starts(stats)
    x = get(fixed, r)
    x.routes['e1'][0].actions.clear()
    x.initial_loads.clear()
    x.reuse.clear()
    assert get(fixed, r) == v.from_result(fixed, r)
    assert stats == {'warm_hits': 1, 'warm_misses': 1}
    corrupted = deepcopy(r)
    corrupted['e1_trips'][0]['loading_start'] = -1
    with pytest.raises(ValueError):
        get(fixed, corrupted)
    separate = Counter()
    v.warm_starts(separate)(fixed, r)
    assert separate == {'warm_misses': 1}


def test_reclaim_requires_complete_timetable_equality():
    from experiments.joint_assignment import v13_reclaim as v
    _, _, raw = load('mixed_CS1_050_R06_48_joint')
    x = raw['core']['v9']['result']
    y = raw['core']['candidates'][0]['result']
    assert v.identical(x, y)
    for layer in ('e1', 'e2'):
        changed = deepcopy(y)
        changed[layer+'_trips'][0]['loading_start'] += 1
        assert not v.identical(x, changed)
    assert not v.identical(x, dict(y, assignment={}))


def test_returned_time_stays_inside_the_original_budget():
    from experiments.joint_assignment import v13_reclaim as v
    folder = RECLAIM
    cfg = v.settings()
    assert cfg == read(folder/'plan.json')
    original = run.settings()
    assert {k for k, value in cfg.items() if original.get(k) != value} == {
        'sources', 'release_duplicate', 'version'}
    for key, delta in (('mixed_CS1_050_R06_48_joint', .15), (FULL, 0.)):
        p, j, first = load(key)
        raw = read(route(folder, 'forward', j))
        row, _, events, _ = audit.examine(p, j, 'forward', raw, cfg)
        assert row['released'] == delta
        assert events[4]['limit'] == pytest.approx(5.25+delta)
        assert events[-1]['limit'] == pytest.approx(5.7)
        assert raw['final_id'] == first['final_id']
        raw['released'] += .15
        with pytest.raises(ValueError):
            audit.examine(p, j, 'forward', raw, cfg)


def test_freight_cut_is_visible_even_with_an_identical_final_schedule():
    key = 'tight_CS3_020_R02_16_sequential'
    samples = [read(route(RECLAIM, a, dict(key=key))) for a in protocol.ARMS]
    left, right = samples
    assert left['final_id'] == right['final_id']
    assert left['freight']['result']['assignment'] == right['freight']['result']['assignment']
    assert left['freight']['final_id'] != right['freight']['final_id']
    assert not left['cutoff'] and right['freight']['cutoff'] and right['cutoff']
    j = right['job']
    row, paid, _, _ = audit.examine(problem(j), j, 'reverse', right, read(RECLAIM/'plan.json'))
    assert row['stage'] == 'freight' and paid['cutoff'] and row['protected']
    assert row['iterations']-paid['iterations'] == left['iterations']-left['freight']['result']['info']['iterations']


def test_freight_cut_can_change_the_locked_assignment_and_final_cost():
    key = 'tight_CS1_050_R05_25_sequential'
    left, right = [read(route(RECLAIM, a, dict(key=key))) for a in protocol.ARMS]
    for t in (left, right):
        assert t['freight']['result']['assignment'] == t['result']['assignment']
    x, y = left['result'], right['result']
    assert sum(s != y['assignment'][c] for c, s in x['assignment'].items()) == 18
    assert y['info']['objective']-x['info']['objective'] == pytest.approx(7.092180407)
    assert not left['cutoff'] and right['freight']['cutoff'] and right['cutoff']
    assert left['final_id'] == read(route(ROOT, 'reverse', dict(key=key)))['final_id']
    assert read(RECLAIM/'audit/stability.json')['accepted'] is False


def test_three_lane_recheck_covers_all_caps_of_both_panels_flags():
    from experiments.joint_assignment import v13_recheck
    folder = ARCHIVE.parent/'m6_v13_recheck_20261219'
    cfg, _ = v13_recheck.inputs()
    assert cfg == read(folder/'plan.json')
    flagged = {(x['case'], x['scenario']) for d in (ROOT, RECLAIM) for x in rows(d/'audit/flagged.csv')}
    cases = Counter((j['case'], j['scenario']) for j in cfg['tasks'])
    assert cases == {k: 4 for k in flagged}
    assert len(rows(folder/'audit/runs.csv')) == 6*len(cfg['tasks'])
    assert len(rows(folder/'audit/freight.csv')) == 2*len(cfg['tasks'])
