"""Regression and budget tests for the V11 experiments, independent of the default solver."""
from collections import Counter
from copy import deepcopy
from time import perf_counter

import pytest

from experiments.joint_assignment import (audit_v11, guard_v11, run_v11, stable_seed, v11_control, v11_pairs, v11_pressure,
                                           v11_proposal, v11_search, v11_supply)
from experiments.joint_assignment.gap_panel import ARCHIVE, problem, read
from experiments.joint_assignment.gap_search import Planner
from experiments.joint_assignment.van_queue import Queue
from tools.data.build_jakarta_v2 import rows

STRESS = ARCHIVE.parent/'m6_v11_pressure_20261218'
ROOT = ARCHIVE.parent/'m6_joint_v11_acceptance_20261218'


def data(name, root=STRESS, mode='normal'):
    raw = read(root/mode/'routes'/(name+'_joint.json'))
    j = raw['job']
    p = problem(j).with_options(pool_max=j['cap'], free_assignment=True)
    return p, j, dict(raw, arm=mode)


def test_scope_order_and_sealed_inputs():
    cfg = run_v11.settings()
    assert cfg == read(ROOT/'plan.json')
    assert (cfg['workers'], cfg['threads'], cfg['seconds'], cfg['iterations'], cfg['seed']) == (3, 1, 6, 100000, 42)
    ordered = run_v11.order(cfg)
    assert len(ordered) == 1960
    assert [j for _, j in ordered[:980]] == [j for _, j in reversed(ordered[980:])]
    assert Counter(j['orders'] for j in cfg['tasks']) == {7: 420, 20: 420, 50: 140}
    assert all(j['policy'] == 'joint' and 1 <= int(j['case'][-2:]) <= 7 and
               (j['orders'] != 50 or j['scenario'] == 'tight') for j in cfg['tasks'])
    _, focus, cuts, _ = audit_v11.references()
    assert len(focus) == 155 and len(cuts) == 7
    assert (set(focus) | cuts) <= {j['key'] for j in cfg['tasks']}


@pytest.mark.parametrize('size,expected', [(1, 1), (2, 2), (4, 2)])
def test_candidate_limit_and_same_map_timetables(size, expected):
    p, _, rec = data('tight_CS3_050_R04_30')
    maps = [c['before']['assignment'] for c in rec['candidates']]
    maps.extend({o.customer: s for o in p.orders} for s in sorted(p.satellites)[:2])
    pool = {i: (p.assigned(m), dict(audit=dict(objective=30.+i))) for i, m in enumerate(maps[:size])}
    slots = v11_search.retain(pool[0], pool[0], pool)
    assert len(slots) == expected
    assert [label for label, _, _ in slots[0][1]] == ['joint', 'transport']
    if size > 1:
        assert slots[1][0] == maps[1] != slots[0][0]
        assert slots[1][1][0][0] == 'runner'


def test_van_menu_respects_box_capacity_and_ready_times():
    p, _, _ = data('mixed_CS3_020_R07_24')
    ids = [o.id for o in p.orders]
    site = sorted(p.satellites)[0]
    q = p.assigned({o.customer: site for o in p.orders})
    day = p.operating_policy
    ready = dict.fromkeys(ids, day.cycle_start)
    due = dict.fromkeys(ids, day.vehicle_deadline)
    queue = Queue(Planner(p), q, site, ready, due)
    two = next(o.id for o in q.orders if o.count == 2)
    one = next(o.id for o in q.orders if o.count == 1)
    assert not queue.choices((one, two))
    _, jobs = v11_pairs.matching(queue, (one, two))
    assert sorted(jobs) == sorted([(one,), (two,)])
    late = Queue(Planner(p), q, site, {**ready, one: day.vehicle_deadline}, due)
    assert v11_pairs.matching(late, (one,)) is None
    assert v11_pairs.depart(late, [(one,)], 'deadline') is None


def test_new_trip_order_changes_a_seven_order_handoff():
    p, j, rec = data('strict_CS1_007_R02_6', ROOT, 'forward')
    row, trials = audit_v11.examine(p, j, 'forward', rec)
    assert row['slots'] == 2 and row['cost'] < row['prefix']-.15
    assert 'split' in trials[0]['stages'] and trials[0]['pairs_changed']
    assert rec['candidates'][0]['before']['assignment'] == rec['result']['assignment']


def test_departure_order_can_improve_with_the_same_pairs():
    p, j, rec = data('strict_CS5_020_R01_16', ROOT, 'forward')
    row, trials = audit_v11.examine(p, j, 'forward', rec)
    winner = next(t for t in trials if t['source'] == row['source'])
    assert winner['stages'] == 'order_deadline'
    assert not winner['pairs_changed'] and winner['queues_changed']
    assert row['polish_gain'] > .88
    plan = next(t for t in rec['candidates'] if t['source'] == row['source'])
    for k in ('assignment', 'e1_trips', 'container_pool_size'):
        assert plan['before'][k] == plan['after'][k]


def test_distinct_handoffs_on_one_map_are_both_priced():
    p, j, rec = data('tight_CS4_020_R03_10', ROOT, 'forward')
    row, trials = audit_v11.examine(p, j, 'forward', rec)
    same = [t for t in trials if t['slot'] == 1]
    assert {t['source'] for t in same} == {'joint', 'transport'}
    assert len({t['home'] for t in same}) == 1
    assert len({t['before'] for t in same}) == 2
    assert row['source'] == 'transport' and row['selected'] == 1
    assert row['joint_polished']-row['first_polished'] > 4.


def test_solve_from_raw_input_with_no_reference_reads(monkeypatch):
    j = next(t for t in run_v11.settings()['tasks'] if t['key'] == 'mixed_CS4_020_R01_24_joint')
    p = problem(j).with_options(free_assignment=True, pool_max=j['cap'])

    def forbid(*args, **kwargs):
        pytest.fail('No control result, losing-key list or historical assignment in the search')

    monkeypatch.setattr(v11_supply, 'read', forbid)
    monkeypatch.setattr(run_v11, 'read', forbid)
    monkeypatch.setattr(audit_v11, 'references', forbid)
    monkeypatch.setattr(v11_supply.panel.panel_search, 'freight', forbid)
    rec = v11_search.schedule(p)
    row, choices = audit_v11.examine(p, j, 'forward', dict(rec, job=j, arm='forward'))
    assert row['cost'] <= 36.212 and row['prefix']-row['cost'] > 5.41
    assert row['slots'] == 2 and len({x['home'] for x in choices}) == 2
    assert row['source'] == 'transport' and not row['cutoff'] and row['wall'] <= j['seconds']
    assert row['iterations'] == v11_search.spent(Counter(rec['result']['info']['dispatch']))


def test_early_feasible_dispatch_survives_full_quota():
    p, j, r = data('tight_CS3_050_R04_30')
    row, choices = audit_v11.examine(p, j, 'normal', r)
    assert row['early'] and row['attempts'] == row['planned'] == 32
    assert not row['seed_cut'] and row['cost'] < 91.561
    assert min(t['cost'] for t in choices) == pytest.approx(row['cost'])


def test_stress_includes_elapsed_pause_and_preserves_work():
    assert read(STRESS/'plan.json') == v11_pressure.settings()
    pairs = rows(STRESS/'audit/stress.csv')
    assert len(pairs) == 7
    for pair in pairs:
        assert pair['legacy_cutoff'] == '1' and pair['legacy_timeout'] == 'trials'
        assert pair['paused_seed_cutoff'] == pair['paused_cutoff'] == '0'
        assert float(pair['paused_wall']) >= float(pair['paused_seed_seconds']) >= .70
        assert pair['paused_attempts'] == pair['paused_planned'] == '32'
        assert all(pair['same_'+k] == '1' for k in ('initial', 'work', 'final', 'cost'))


def test_outer_deadline_and_iteration_limit_are_still_enforced():
    p, _, _ = data('tight_CS3_050_R04_30')
    work = Counter()
    _, _, log = v11_search.construct(p, None, perf_counter()-1, work, 100000)
    assert log['cutoff'] and not work['wave_plans']
    _, _, log = v11_search.construct(p, None, perf_counter()+4, work, 0)
    assert log['cutoff'] and not work['wave_plans']
    _, evidence = v11_proposal.proposal(p, perf_counter()-1, 100000)
    assert evidence['cutoff']


def test_pause_hook_restores_build_on_failure(monkeypatch):
    p, _, _ = data('mixed_CS4_020_R06_24')
    original = stable_seed.build

    def fail(p):
        raise ValueError('deliberate stress failure')

    monkeypatch.setattr(v11_search, 'schedule', fail)
    with pytest.raises(ValueError, match='deliberate'):
        v11_pressure.timed(p, False, 0)
    assert stable_seed.build is original


@pytest.mark.parametrize('bad', ['slot', 'cost', 'assignment', 'work', 'seed', 'choice', 'final'])
def test_replay_rejects_inconsistent_claims(bad):
    p, j, raw = data('mixed_CS3_020_R07_24')
    rec = deepcopy(raw)
    if bad == 'slot':
        rec['candidates'][1]['slot'] = 1
    elif bad == 'cost':
        rec['candidates'][0]['cost'] -= 1
    elif bad == 'assignment':
        rec['candidates'][1]['before']['assignment'] = rec['candidates'][0]['before']['assignment']
    elif bad == 'work':
        rec['proposal']['counts']['evaluated'] += 1
    elif bad == 'seed':
        rec['prefix']['seed']['planned'][0] -= 1
    elif bad == 'choice':
        rec['source'] = 'joint'
    else:
        rec['final_id'] = 'tampered'
    with pytest.raises(ValueError):
        audit_v11.examine(p, j, 'normal', rec)


@pytest.mark.parametrize('load,busy,slow,width', [(5, 18, False, 3), (5, 45, False, 2), (9, 10, True, 1),
                                                   (11, 40, False, 1), (17, 30, False, 0), (2, None, False, 0)])
def test_admission_limits(load, busy, slow, width):
    assert run_v11.width(dict(load=load, busy=busy, cores=8), slow) == width


def test_guard_defers_a_busy_batch_and_reacts_to_cpu_starvation():
    reading = dict(load=12.24, busy=19.6, cores=8)
    assert run_v11.width(reading, False) == 2
    assert guard_v11.width(reading, False) == 0
    assert guard_v11.width(reading, False, reading) == 1
    assert guard_v11.width(reading, False, dict(reading, busy=41.)) == 0
    assert guard_v11.width(dict(reading, load=16.), False, reading) == 0
    slow = guard_v11.slow_after([dict(wall=2.46, cpu=1.42, cutoff=False)])
    assert slow and guard_v11.width(dict(reading, load=5.), slow) == 1
    assert guard_v11.width(dict(reading, load=5.), False) == 3


def test_locked_comparator_keeps_charged_assignment_and_objective():
    j = next(t for t in run_v11.settings()['tasks'] if t['orders'] == 50 and t['labels'] == [100])
    index = read(v11_supply.REFERENCE/'evidence/files.json')
    q, prior, _ = v11_control.inputs(j, 'forward', index)
    original = prior['result']
    rec = v11_control.extend(q, prior)
    assert rec['extra'] > 0 and prior['wall']+rec['extra'] <= j['seconds']
    final = rec['result'] or original
    assert not q.free_assignment and final['assignment'] == original['assignment']
    after = audit_v11.measure(q, final, j, True)
    assert after['objective'] <= original['info']['objective']+1e-6


def test_both_trials_and_control_are_independently_replayed():
    cfg = run_v11.settings()
    stats = read(ROOT/'audit/stability.json')
    assert stats['runs'] == stats['feasible'] == 1960
    assert stats['iterations'] <= cfg['iterations']
    assert stats['pairs'] == 980 and stats['focus'] == 310 and stats['same_map_focus'] == 164
    data = rows(ROOT/'audit/runs.csv')
    assert len({(t['arm'], t['key']) for t in data}) == 1960
    for r in data:
        assert float(r['cost']) <= float(r['prefix'])+1e-6
        assert float(r['cost']) <= float(r['first_polished'])+1e-6
        assert float(r['first_polished']) <= float(r['joint_polished'])+1e-6
        assert float(r['before_polish']) <= float(r['first_initial'])+1e-6
        assert float(r['map_and_seed_gain']) >= -1e-6
        assert float(r['polish_gain']) >= -1e-6
        if not int(r['cutoff']):
            assert int(r['attempts']) == int(r['planned'])
    for arm in ('forward', 'reverse'):
        groups = [r for r in rows(ROOT/'audit/panel.csv') if r['arm'] == arm and r['pct'] != '0']
        assert len(groups) == 36 and all(r['matched'] == '35' for r in groups)
        d = {(r['scope'], r['stage']): r for r in rows(ROOT/'audit/diagnostics.csv') if r['arm'] == arm}
        assert d['same_map', 'previous']['loss'] == '82'
        assert d['different_map', 'previous']['loss'] == '73'
        assert d['full20', 'cost']['n'] == '105'
        assert d['orders20', 'cost']['n'] == '420'
