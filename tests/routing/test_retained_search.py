"""V10 keeps two independent dispatch candidates on the original joint clock."""
from collections import Counter
from time import perf_counter, process_time

import pytest

from experiments.joint_assignment import (audit_retained as audit, cache_retained as memo, fair_panel,
                                          guard_retained as guard, probe_fair, retained_search as search,
                                          run_cached, run_retained)
from experiments.joint_assignment.gap_panel import caps, problem, read, route, sha

ROOT = run_retained.PREVIOUS.parent/'m6_joint_v10_20261217'
GUARDED = ROOT.parent/'m6_joint_v10_guarded_20261217'
CACHED = ROOT.parent/'m6_joint_v10_cached_20261218'
SECOND = 'mixed_CS1_050_R02_60_joint'
SAME = 'strict_CS4_050_R07_25_joint'
RESTRICTED = 'mixed_CS3_050_R03_30_joint'


@pytest.fixture(scope='module')
def panel():
    return run_retained.settings(ROOT)


@pytest.fixture(scope='module')
def baseline():
    return {(r['key'], r['arm']): r for r in audit.rows(run_retained.PREVIOUS/'audit/runs.csv')}


def sample(name=SECOND, arm='forward'):
    record = read(ROOT/arm/'routes'/(name+'.json'))
    job = record['job']
    return record, job, problem(job)


def test_fixed_comparison_and_two_independent_directions(panel):
    cfg, dispatch = panel
    assert dispatch == read(ROOT/'dispatch.json') and dispatch['retain'] == 2
    assert cfg['workers'] == 3 and cfg['seconds'] == 6 and cfg['iterations'] == 100000
    assert cfg['seed'] == 42 and dispatch['margin'] == .6
    assert len(cfg['first']) == 70 and len(cfg['tasks']) == 560
    assert len(dispatch['targets']) == 7 and SECOND in dispatch['targets'] and SAME in dispatch['targets']
    assert all(j['orders'] == 50 and '01' <= j['case'][-2:] <= '07' for j in cfg['tasks'])
    a, b = [fair_panel.wave_order(cfg, 'dispatch', arm) for arm in cfg['arms']]
    assert a == b[::-1] and Counter(t['policy'] for t in a) == {'joint': 280, 'sequential': 280}
    for job in cfg['first']:
        hashes = {sha(caps.first_path(r/d, job)) for d in cfg['arms'] for r in (ROOT, run_retained.PREVIOUS)}
        assert len(hashes) == 4


def test_queue_rank_distinctness_and_sparse_fallback():
    def row(site, price, rank, source='template'):
        return dict(source=source, assignment={'A': site}, cost=price, rank=rank)
    a, b, c = row('x', 11, 1), row('y', 10, 2), row('z', 10, 3)
    duplicate = row('y', 10.1, 4)
    reserve = row('w', 8, 1, 'supply')
    assert search.rank_distinct([c, a, duplicate, b, reserve]) == [b, c]
    assert search.rank_distinct([duplicate, b, reserve]) == [b, reserve]
    assert search.rank_distinct([duplicate, b]) == [b]
    assert not search.rank_distinct([])


@pytest.mark.parametrize('name,expected', [(SECOND, 2), (SAME, 1), (RESTRICTED, 0)])
def test_fresh_joint_solver_without_control_or_reconstruction(name, expected, baseline, monkeypatch):
    saved, j, p = sample(name)
    q = p.with_options(free_assignment=True, pool_max=j['cap'])
    original = search.route_search.alternatives
    calls = []

    def once(*args):
        calls.append(1)
        return original(*args)

    def forbid(*args):
        pytest.fail('No archived route, transport stage or diagnostic re-ranking inside V10')

    monkeypatch.setattr(search.route_search, 'alternatives', once)
    monkeypatch.setattr(probe_fair, 'rank_maps', forbid)
    monkeypatch.setattr(caps, 'transport', forbid)
    monkeypatch.setattr(search.locked_repair, 'schedule', forbid)
    start = process_time()
    fresh = search.schedule(q)
    rec = dict(fresh, arm='forward', job=j, first_seconds=0., first_sha256=None, cpu=process_time()-start)
    row, details, trucks, _ = audit.check_joint(rec, j, 'forward', p, baseline[name, 'forward'])
    assert calls == [1] and row['v9_match'] and row['selected'] == expected
    assert row['final_id'] == saved['final_id'] and row['wall'] <= 6 and not row['cutoff']
    assert row['evaluations'] == row['v9_work'] + sum(r['evaluations'] for r in details)
    assert all(r['peak'] <= j['cap'] for r in trucks)
    if name == RESTRICTED:
        assert [r['source'] for r in details] == ['template', 'supply']


def test_late_improvement_of_second_map_matches_independent_v9_probe():
    saved, j, p = sample()
    q = p.with_options(free_assignment=True, pool_max=j['cap'])
    prefix = read(route(run_retained.PREVIOUS, 'forward', j))['prefix']
    _, maps = probe_fair.rank_maps(j, q, prefix)
    ranked = probe_fair.ranked_queue(maps)[:2]
    a, b = saved['candidates']
    assert [r['assignment'] for r in ranked] == [a['seed']['assignment'], b['seed']['assignment']]
    assert [r['queue'] for r in ranked] == pytest.approx([x['seed']['info']['objective'] for x in (a, b)])
    assert 0 < ranked[1]['queue'] - ranked[0]['queue'] < .014
    assert b['objective'] < saved['v9']['objective'] < a['objective']
    assert saved['selected'] == 2 and b['objective'] == pytest.approx(82.602836)


@pytest.mark.parametrize('resource', ['time', 'work'])
def test_exhaustion_keeps_incumbent_and_records_truncation(resource, monkeypatch):
    saved, j, p = sample()
    q = p.with_options(free_assignment=True, pool_max=j['cap'])
    base = saved['prefix']
    monkeypatch.setattr(search, 'construct', lambda *args: (base, [{}]))
    if resource == 'work':
        monkeypatch.setattr(search.phase5, 'ITERATIONS', base['counts']['evaluated'])
    else:
        monkeypatch.setattr(search, 'SECONDS', 0.)
    result = search.schedule(q)
    assert result['cutoff'] and result['v9']['cutoff'] and result['selected'] == 0
    assert not result['candidates'] and result['counts']['evaluated'] == base['counts']['evaluated']
    assert result['final_id'] == audit.identity(base['result'], q)


@pytest.mark.parametrize('field', ['slot', 'rank', 'assignment', 'cost', 'work', 'selection', 'missing',
                                   'first', 'deadline', 'wall', 'v9', 'token', 'history', 'seed', 'cutoff'])
def test_replay_rejects_corrupt_branch_or_clock(field, baseline):
    rec, j, p = sample()
    t = rec['candidates'][1]
    if field == 'slot':
        t['slot'] = 1
    elif field == 'rank':
        t['rank'] = 1
    elif field == 'assignment':
        t['result']['assignment'] = rec['candidates'][0]['result']['assignment']
    elif field == 'cost':
        t['objective'] -= 1
    elif field == 'work':
        t['counts']['evaluated'] -= 1
    elif field == 'selection':
        rec['selected'] = 0
    elif field == 'missing':
        rec['candidates'].pop()
    elif field == 'first':
        rec['first_seconds'] = 1.
    elif field == 'deadline':
        t['elapsed'] = 5.5
    elif field == 'wall':
        rec['wall'] = 0
    elif field == 'v9':
        rec['v9']['objective'] += 1
    elif field == 'token':
        rec['final_id'] = ''
    elif field == 'history':
        rec['result']['info']['incumbent_history'].pop()
    elif field == 'seed':
        t['seed']['info']['objective'] -= 1
    else:
        rec['cutoff'] = True
    with pytest.raises(ValueError):
        audit.check_joint(rec, j, 'forward', p, baseline[SECOND, 'forward'])


def test_isolated_helpers_restore_originals_on_error():
    _, j, p = sample()
    q = p.with_options(free_assignment=True, pool_max=j['cap'])
    sites = [search, search.repair_search, memo.dispatch_v2, memo.gap_search, memo.van_queue,
             memo.van_screen, memo.route_search, memo.acceptance_search]
    before = [vars(m).copy() for m in sites]
    with pytest.raises(RuntimeError, match='aborted'):
        with memo.local_tables(q, perf_counter()) as setup:
            assert search.SECONDS + setup == pytest.approx(6.)
            assert search.Planner(q) is search.repair_search.Planner(q)
            with pytest.raises(ValueError, match='Nested'):
                with memo.local_tables(q, perf_counter()):
                    pytest.fail('Re-entrant cache')
            raise RuntimeError('aborted')
    assert all(vars(m) == old for m, old in zip(sites, before))


def test_route_cache_distinguishes_truck_assignment_and_van_windows():
    _, j, p = sample()
    q = p.with_options(free_assignment=True, pool_max=j['cap'])
    oid = next(o.id for o in p.orders if o.count == 1)
    site = p.order_map[oid].satellite
    van = memo.gap_search.Route('e2', site, 0, [(oid, 'd'), (oid, 'p')])
    truck = memo.gap_search.Route('e1', p.depot, 0, [(oid, 'd')])
    calls = []

    def calculate(problem, route, start):
        calls.append((problem, route.layer, route.vehicle))
        return start

    lookup = memo.van_value(calculate, p)
    assert lookup(q, van, 1) == lookup(q, van, 1) == 1 and lookup(q, van, 2) == 2
    assert lookup(p, truck, 1) == lookup(q, truck, 1) == 1
    assert calls == [(p, 'e2', 0), (p, 'e2', 0), (p, 'e1', 0), (q, 'e1', 0)]
    queue = memo.queue_type()
    planner = search.Planner(q)
    day = q.operating_policy
    ready = {oid: day.cycle_start}
    assert queue(planner, q, site, ready, {oid: day.vehicle_deadline}).choices([oid])
    assert not queue(planner, q, site, ready, ready).choices([oid])
    assert not memo.queue_type().options


@pytest.mark.parametrize('name', [SECOND, RESTRICTED])
def test_cached_replay_from_input_has_same_search_and_cost(name):
    saved, j, p = sample(name)
    q = p.with_options(free_assignment=True, pool_max=j['cap'])
    current = dict(memo.schedule(q), job=j)
    assert current['wall'] <= 6 and not current['cutoff']
    assert 0 < current['table_seconds'] < current['wall']
    assert current['final_id'] == saved['final_id']
    assert audit.fingerprints(current) == audit.fingerprints(saved)


def table(name, root=CACHED):
    path = root/'audit'/(name+'.csv')
    assert sha(path) == read(root/'evidence/files.json')['audit/'+path.name]
    return audit.rows(path)


def test_long_cap_uses_an_exclusive_slot_in_both_directions(panel):
    cfg, _ = panel
    a, b = [guard.sequence(cfg, arm) for arm in cfg['arms']]
    assert a == b[::-1] and len({j['key'] for j in a}) == 280
    for ordered in (a, b):
        assert not guard.batch(ordered, 0)
        for slots in (1, 2, 3):
            pending = list(ordered)
            while pending:
                tasks = guard.batch(pending, slots)
                assert 0 < len(tasks) <= slots
                assert len(tasks) == 1 or all(t['labels'][0] != 80 for t in tasks)
                del pending[:len(tasks)]


def test_entire_timing_repeat_restores_work_without_replacing_first_scores():
    prior = table('runs', ROOT)
    cuts = {(r['key'], r['arm']) for r in prior if r['cutoff'] == '1'}
    repeat = table('retest')
    assert len(repeat) == 560 and cuts
    assert cuts == {(r['key'], r['arm']) for r in repeat if int(r['original_cutoff'])}
    assert all(r['guarded_cutoff'] == '0' and r['same_final'] == r['same_work'] == r['same_search'] == '1'
               for r in repeat)
    assert all(float(r['table_seconds']) > 0 for r in repeat)
    assert all(r['evaluations'] == r['full_evaluations'] for r in repeat)
    assert all(int(r['evaluations']) >= int(r['original_evaluations']) for r in repeat)
    assert all(int(r['n']) <= int(r['slots']) <= 3 for r in table('admission'))
    assert run_cached.settings()[1] == read(CACHED/'dispatch.json')
    assert {r['n'] for r in table('admission')} >= {'1', '3'}


def test_diagnostics_keep_raw_failures_separate_from_final_scores():
    for root in (ROOT, GUARDED, CACHED):
        status = read(root/'audit/stability.json')
        assert status['accepted'] == (root == CACHED)
        assert len(table('pairs', root)) == 280
        assert status['joint']['cutoff'] == sum(int(r['cutoff']) for r in table('runs', root) if r['policy'] == 'joint')
        assert status['joint']['n'] == 560
    assert any(int(r['guarded_cutoff']) for r in table('retest', GUARDED))


def test_all_280_pairs_in_both_orders_with_the_same_budget(panel):
    cfg, _ = panel
    runs = table('runs')
    assert len(runs) == 1120
    assert {(r['key'], r['arm']) for r in runs} == {(j['key'], a) for j in cfg['tasks'] for a in cfg['arms']}
    paid = read(ROOT/'paid.json')
    for r in runs:
        assert 0 < float(r['wall']) <= 6 and r['late'] == r['cutoff'] == '0'
        assert max(int(r['iterations']), int(r['evaluations'])) <= 100000
        if r['policy'] == 'joint':
            assert float(r['first_seconds']) == 0 and not r['first_sha256']
            assert r['v9_match'] == '1' and int(r['evaluations']) >= int(r['v9_work'])
        else:
            assert float(r['wall']) == pytest.approx(float(r['first_seconds'])+float(r['schedule_seconds']))
            assert r['first_sha256'] == paid[r['arm']][fair_panel.key(r)]
            assert int(r['evaluations']) == int(r['first_evaluations'])+int(r['schedule_evaluations'])


def test_all_seven_recovered_without_losing_any_previous_advantage(panel):
    _, plan = panel
    pairs, seven = table('pairs'), table('seven')
    assert len(pairs) == 280 and len(seven) == 14
    assert Counter(r['key'] for r in seven) == {k: 2 for k in plan['targets']}
    assert all(r['v9_result'] == 'loss' and r['fixed_result'] != 'loss' for r in seven)
    assert all(r['trial_match'] == '1' for r in seven)
    assert all(int(r['any_loss']) == 0 for r in pairs)
    for a in fair_panel.ARMS:
        assert all(float(r[a+'_gain']) >= -1e-6 and r[a+'_fixed_result'] != 'loss' for r in pairs)
    assert all(r[k] == '1' for r in pairs for k in r if k.startswith('joint_same'))


def test_all_candidate_gains_and_control_drift_reconcile():
    data = table('comparisons')
    options = {(r['key'], r['arm'], int(r['slot'])): r for r in table('candidates')}
    assert len(data) == 560 and len(options) == 1120
    for r in data:
        a, b = [options[r['key'], r['arm'], i] for i in (1, 2)]
        assert a['seed_id'] != b['seed_id']
        assert int(r['extra_work']) == int(a['evaluations'])+int(b['evaluations'])
        assert float(r['joint']) == pytest.approx(min(float(r['v9']), float(a['cost']), float(b['cost'])), abs=1e-6)
        assert float(r['gain']) == pytest.approx(float(r['first_gain'])+float(r['second_gain']), abs=1e-6)
        assert float(r['gap']) == pytest.approx(float(r['v9_gap'])-float(r['gain'])-float(r['control_change']), abs=1e-6)
        assert float(r['gap']) == pytest.approx(sum(float(r[f]) for f in ('e1', 'e2', 'pool_cost')), abs=1e-6)
