"""Independent paid solves, timing guards, and replay invariants for the V12 panel."""
from collections import Counter
from copy import deepcopy
from time import perf_counter

import pytest

from experiments.joint_assignment import (audit_v12 as audit, run_v12 as run, v12_pressure as pressure,
                                           v12_recheck as recheck, v12_reserve, v12_search as solver,
                                           wash_schedule)
from experiments.joint_assignment.gap_panel import ARCHIVE, problem, read, route
from experiments.joint_assignment.stable_seed import identity
from models.routing.model_6.alns.warm_start import from_result
from tools.data.build_jakarta_v2 import rows

ROOT = ARCHIVE.parent/'m6_v12_fair_20261218'
LOAD = ARCHIVE.parent/'m6_v12_load_20261218'
RECHECK = ARCHIVE.parent/'m6_v12_recheck_20261218'
RESERVE = ARCHIVE.parent/'m6_v12_reserve_20261218'


@pytest.fixture(scope='module')
def plan():
    return run.settings()


@pytest.fixture(scope='module')
def refs():
    return audit.history()[-1]


def load(key, arm='forward'):
    rec = read(route(ROOT, arm, dict(key=key)))
    j = rec['job']
    p = problem(j).with_options(free_assignment=True, pool_max=j['cap'])
    return p, j, rec


def test_full_matched_protocol(plan):
    assert read(ROOT/'plan.json') == plan
    jobs = list(run.tasks(plan))
    assert len(jobs) == 2520
    assert Counter(j['orders'] for j in plan['tasks']) == {7: 420, 20: 420, 50: 420}
    assert len({j['key'] for j in plan['tasks']}) == 1260
    assert all(j['case'][-2:] in {f'{i:02d}' for i in range(1, 8)} for j in plan['tasks'])
    for (a, left), (b, right) in zip(jobs[:1260], jobs[:1259:-1], strict=True):
        assert a == 'forward' and b == 'reverse'
        assert {x['key'] for x in left} == {x['key'] for x in right}
        assert all(x['policy'] != y['policy'] for x, y in zip(left, right))
        assert all(x['sha256'] == left[0]['sha256'] and x['seconds'] == 6 and x['seed'] == 42 for x in left)
    assert all(n == 840 for n in Counter((r['policy'], lane) for _, group in jobs
                                         for lane, r in enumerate(group)).values())


@pytest.mark.parametrize('busy,load_value,slow,allowed', [(None, 0, False, False), (60, 0, False, False),
                          (40, 7, False, True), (40, 7, True, False), (24, 14, False, False),
                          (23, 10, True, True), (25, 11, True, False), (45, 11, False, False)])
def test_admission(busy, load_value, slow, allowed):
    assert run.permit(dict(busy=busy, load=load_value, cores=8), slow) is allowed


def test_load_after_slow_job():
    job = dict(cutoff=False, wall=2., cpu=1.9, freight=.9)
    assert not run.slowed([job])
    for change in (dict(wall=4.), dict(cpu=1.), dict(freight=2.5), dict(cutoff=True)):
        assert run.slowed([job, dict(job, **change)])


def test_projection_cache_charges_hits_and_respects_deadline():
    p, _, raw = load('strict_CS1_007_R01_7_joint')
    r = raw['result']
    q = p.assigned(r['assignment'])
    state = from_result(q, r)
    stats, one, two = Counter(), Counter(), Counter()
    timed = solver.cached_retime(stats)
    deadline = perf_counter()+5.
    value = timed(q, state, 100, deadline, one)
    assert value and timed(q, state, 100, deadline, two) == value
    assert one == two and stats == {'hits': 1, 'misses': 1}
    assert timed(q, state, 100, perf_counter()-1, two) is None
    assert timed(q, state, two['evaluated'], deadline, two) is None
    assert one == two
    assert timed(q, state, 100, deadline, two, 0) is None
    timed(q.with_options(pool_max=6), state, 100, deadline, two)
    timed(q.with_options(objective='transport'), state, 100, deadline, two)
    assert stats == {'hits': 1, 'misses': 4}


def test_long_nearest_routes_use_native_decoder():
    p, _, raw = load('tight_CS3_050_R07_40_fixed')
    r = raw['core']['seed']['initial']
    assert len(r['e1_trips']) > 10
    q = p.assigned(r['assignment'])
    state = from_result(q, r)
    assert wash_schedule.project(q, state) is None
    stats, work = Counter(), Counter()
    value = solver.cached_retime(stats)(q, state, 100, perf_counter()+5., work)
    assert value['result']['feasible'] and work['direct_decodes'] == 1 and not stats
    # from_result orders each fleet by loading time and the decoder renumbers
    # its trips. Compare every vehicle, stop and timestamp in that same order.
    expected = dict(r)
    for layer in ('e1', 'e2'):
        trips = sorted(r[layer+'_trips'], key=lambda t: t['loading_start'])
        expected[layer+'_trips'] = [dict(t, trip_id=f'{layer}_{i}') for i, t in enumerate(trips)]
    assert identity(value['result'], q) == identity(expected, q)
    assert value['pool'] == r['container_pool_size']
    assert abs(value['objective']-solver.audit_solution(q, r)['objective']) < solver.EPS


def test_native_decodes_are_charged_once_in_retained_search(plan, refs):
    p, j, raw = load('strict_CS3_050_R02_40_joint')
    original = deepcopy(raw)
    counters = raw['core']['v9']['counts']
    assert counters['direct_decodes'] > 0
    row, _ = audit.examine(p, j, 'forward', raw, plan, refs)
    assert row['iterations'] == raw['iterations'] and raw == original
    counters['direct_decodes'] += 1
    with pytest.raises(ValueError):
        audit.examine(p, j, 'forward', raw, plan, refs)


@pytest.mark.parametrize('key', ['strict_CS1_007_R01_7_joint', 'strict_CS1_020_R01_20_joint',
                                  'mixed_CS4_020_R01_24_joint', 'tight_CS3_050_R07_40_joint'])
def test_mileage_screen_preserves_original_seed_and_counts(key):
    p, _, _ = load(key)
    p = p.with_options(objective='transport', pool_max=p.total)
    expected, n = solver._supply_seed(p, perf_counter()+12.)
    stats = Counter()
    got, count = solver.freight_seed(p, perf_counter()+12., stats)
    assert got == expected and count == n
    if p.order_count <= 20:
        assert stats['dominated_freight'] > 0


def test_local_tables_restore_after_failure():
    p, _, _ = load('strict_CS1_007_R01_7_joint')
    old = solver.phase5.supply_seed, solver.joint.retime, solver.van_queue.Queue
    with pytest.raises(RuntimeError):
        with solver.local_search(p, perf_counter(), Counter()):
            assert solver.joint.retime is not old[1]
            raise RuntimeError
    assert old == (solver.phase5.supply_seed, solver.joint.retime, solver.van_queue.Queue)


def test_no_history_or_shared_freight(monkeypatch):
    p, j, _ = load('strict_CS1_007_R01_7_sequential')
    paid, old = [], solver.panel_search.freight

    def solve(q):
        assert q.free_assignment and q.objective_mode == 'transport' and q.pool_max == q.total
        result = old(q)
        paid.append(result)
        return result

    def forbidden(*args, **kw):
        pytest.fail('Historical evidence must not enter the timed policy')

    monkeypatch.setattr(audit, 'history', forbidden)
    monkeypatch.setattr(run, 'read', forbidden)
    monkeypatch.setattr(solver.panel_search, 'freight', solve)
    for cap in (j['boxes'], j['boxes']-1):
        raw = solver.solve(p.with_options(pool_max=cap), 'sequential')
        assert raw['freight'] is paid[-1]
        assert raw['result']['assignment'] == paid[-1]['result']['assignment']
        assert raw['wall'] > paid[-1]['wall'] and raw['iterations'] > paid[-1]['result']['info']['iterations']
    assert len(paid) == 2 and paid[0] is not paid[1]
    solver.solve(p, 'joint')
    assert len(paid) == 2


@pytest.mark.parametrize('field', ['fee', 'source', 'wall', 'clock', 'iterations', 'prior', 'feasibility', 'assignment'])
def test_tampering_is_detected(plan, refs, field):
    p, j, saved = load('strict_CS1_007_R01_7_sequential')
    audit.examine(p, j, 'forward', saved, plan, refs)
    r = deepcopy(saved)
    if field == 'fee':
        r['result']['info']['objective'] += 1.
    elif field == 'source':
        r['freight']['result']['info']['objective_mode'] = 'total_cost'
    elif field == 'wall':
        r['wall'] = r['freight']['wall']/2.
    elif field == 'clock':
        r['end'] = r['begin']
    elif field == 'iterations':
        r['iterations'] -= 1
    elif field == 'prior':
        r.pop('freight')
    elif field == 'feasibility':
        r['result']['feasible'] = False
    else:
        r['result']['assignment'].clear()
    with pytest.raises(ValueError):
        audit.examine(p, j, 'forward', r, plan, refs)


def test_pressure_scenario_and_hooks():
    cfg = pressure.settings()
    assert len(cfg['tasks']) == 6 and len(list(pressure.order(cfg))) == 36
    assert min(cfg['delay'].values()) > 3 and sum(pressure.FRACTIONS) == 1.
    old = solver.stable_search.trajectory, solver.joint.dispatch, solver.v11_pairs.polish
    with pytest.raises(RuntimeError):
        with pressure.inject(0., []):
            assert solver.joint.dispatch is not old[1]
            raise RuntimeError
    assert old == (solver.stable_search.trajectory, solver.joint.dispatch, solver.v11_pairs.polish)


def test_coverage_and_decision():
    summary = read(ROOT/'audit/stability.json')
    assert summary['runs'] == summary['feasible'] == 7560
    assert summary['pairs'] == 3780 and summary['inputs'] == summary['groups'] == 2520
    assert summary['accepted'] == all(summary['gates'].values())
    assert len(rows(ROOT/'audit/freight.csv')) == 2520
    assert len(rows(ROOT/'audit/inputs.csv')) == 315
    tight = rows(ROOT/'audit/tight50.csv')
    assert len(tight) == 280 and sum(int(t['v11_cut']) for t in tight) == 6
    assert sum(int(t['high']) for t in tight) == summary['high_tight']
    for arm in run.ARMS:
        groups = [r for r in rows(ROOT/'audit/groups.csv') if r['arm'] == arm and r['pct'] != '0']
        assert len(groups) == 72 and all(r['matched'] == '35' for r in groups)


@pytest.mark.parametrize('folder', [LOAD, RESERVE])
def test_real_pause_was_charged(folder):
    data = rows(folder/'audit/runs.csv')
    assert len(data) == 72
    for r in data:
        assert float(r['paused']) <= float(r['wall'])
        if not int(r['cutoff']):
            assert float(r['paused'])+.005 >= float(r['requested'])


def test_smaller_reserve_has_same_budget_and_inputs():
    orig = pressure.settings()
    cfg = v12_reserve.settings()
    assert cfg == read(RESERVE/'plan.json')
    assert orig == read(LOAD/'plan.json')
    assert {k for k in cfg if cfg[k] != orig.get(k)} == {'margin', 'reserve_source'}
    assert cfg['seconds'] == 6. and cfg['iterations'] == 100000
    with pytest.raises(RuntimeError):
        with v12_reserve.reserve():
            assert solver.MARGIN == solver.joint.MARGIN == cfg['margin'] == .3
            raise RuntimeError
    assert solver.MARGIN == solver.joint.MARGIN == orig['margin'] == .6


def test_extra_polish_keeps_incumbent_when_time_is_spent():
    p, _, base = load('strict_CS2_050_R04_50_joint')
    assert list(recheck.options(p, base['core']))
    r = recheck.expanded(p, base, perf_counter()-solver.SECONDS)
    assert r['result'] is base['result'] and r['iterations'] == base['iterations']
    assert r['cutoff'] and not r['trials'] and r['selected'] == -1


def test_recheck_scope_and_selection():
    plan = recheck.settings()
    assert plan == read(RECHECK/'plan.json')
    data = rows(RECHECK/'audit/runs.csv')
    assert len(data) == 6*len(plan['tasks'])
    assert all(float(t['cost']) <= float(t['baseline'])+solver.EPS for t in data)
    key = 'strict_CS2_050_R04_50_joint'
    record = read(route(RECHECK, 'forward', dict(key=key)))
    p, j, _ = load(key)
    recheck.verify(p, j, record, record['base'])
    record['selected'] = 99
    with pytest.raises(ValueError):
        recheck.verify(p, j, record, record['base'])
