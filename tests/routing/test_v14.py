"""V14 regression checks for independent pricing, micro-caches and last-pass protection."""
from collections import Counter
from types import SimpleNamespace
from time import perf_counter

import pytest

from experiments.joint_assignment import (audit_v14 as audit, run_v12, run_v14 as run, v14_final as final,
                                           v14_final_check as review, v14_pressure as pressure, v14_search as v)
from experiments.joint_assignment.gap_panel import ARCHIVE, problem, read, route
from models.routing.model_6.alns.state import State, Route
from tools.data.build_jakarta_v2 import rows

ROOT = ARCHIVE.parent/'m6_v14_fair_20261219'
LOAD = ARCHIVE.parent/'m6_v14_load_20261219'
PANEL = ARCHIVE.parent/'m6_v14_final_20261219'
PAUSED = ARCHIVE.parent/'m6_v14_final_load_20261219'
BOUNDARY = ARCHIVE.parent/'m6_v14_final_boundary_20261219'
F20 = 'tight_CS3_020_R02_16_sequential'
F50 = 'tight_CS1_050_R05_25_sequential'
LATE = 'tight_CS1_050_R06_40_joint'
LARGE = 'mixed_CS1_050_R06_48_joint'


def sample(key, arm='forward', root=ROOT):
    raw = read(route(root, arm, dict(key=key)))
    return problem(raw['job']), raw['job'], raw


def test_equal_external_budget_and_lane_rotation():
    cfg = run.settings()
    prior = read(audit.PREVIOUS/'plan.json')
    assert cfg == read(ROOT/'plan.json')
    assert {k for k in cfg if cfg[k] != prior.get(k)} == {'margin', 'version', 'reserves', 'sources', 'freeze'}
    assert cfg['seconds'] == 6 and cfg['freight_seconds'] == 3
    assert cfg['iterations'] == 100000 and cfg['freight_iterations'] == 50000
    jobs = list(run_v12.tasks(cfg))
    assert len(jobs) == 2520 and cfg['workers'] == 3 and cfg['threads'] == 1
    assert set(Counter((lane, j['policy']) for _, group in jobs for lane, j in enumerate(group)).values()) == {840}


def test_release_filter_needs_a_feasible_incumbent_and_keeps_price_ties():
    q = SimpleNamespace(objective_mode='transport', pool_max=4, total=4, distance_cost={'e1': 2., 'e2': 1.})
    seen, stats = [], Counter()

    def test(q, r):
        value = r.routes['e2'][0]
        seen.append(value)
        return dict(objective=value+4., result=dict(feasible=len(seen) > 1))

    visit = v.screened(test, lambda q, val: val, stats)
    def attempt(km):
        return visit(q, SimpleNamespace(routes={'e1': [2.], 'e2': [km]}))

    assert not attempt(1.)['result']['feasible']
    assert attempt(5.) and attempt(5.) and attempt(5.+v.EPS/2)
    assert attempt(8.) is None and attempt(4.)
    assert len(seen) == 5 and stats == {'release_checked': 6, 'release_pruned': 1}
    q.pool_max = 2
    with pytest.raises(ValueError):
        attempt(4.)
    q.pool_max, q.objective_mode = 4, 'total_cost'
    with pytest.raises(ValueError):
        attempt(4.)


def test_van_reuse_restores_copies_and_distinguishes_readiness(monkeypatch):
    records, stats = [], Counter()

    def vans(q, draft, site, orders, ready, fleet, mode):
        records.append(ready)
        draft.routes['e2'].append(Route('e2', site, 0, [(orders[0].id, 'd')]))
        fleet[0] = ready+5, 1
        return ready+5

    monkeypatch.setattr(v.release, '_vans', vans)
    build = v.van_builder(stats)

    def run_one(ready=100, initial=0, mode='fast'):
        s, vehicles = State(), [(initial, 0)]
        assert build(None, s, 'S', [SimpleNamespace(id=1)], ready, vehicles, mode) == ready+5
        assert vehicles == [(ready+5, 1)]
        return s

    run_one().routes['e2'][0].actions.clear()
    assert run_one().routes['e2'][0].actions == [(1, 'd')]
    run_one(101)
    run_one(initial=1)
    run_one(mode='auto')
    assert records == [100, 101, 100, 100] and stats['site_hits'] == 1


def test_scope_restores_bindings_after_an_exception():
    p, _, _ = sample(F20, root=audit.PREVIOUS)
    refs = [(v.base, 'release_seed'), (v.base, 'evaluate'), (v.wash_schedule, 'evaluate'),
            (v.acceptance_search, '_build'), (v.search.joint, 'dispatch'), (v.search.v11_pairs, 'polish'),
            (v.search.joint, 'MARGIN'), (v.search.locked_repair, 'MARGIN')]
    orig = [getattr(m, k) for m, k in refs]
    with pytest.raises(RuntimeError):
        with v.acceleration(p, Counter()), v.guarded('joint', [], perf_counter()+5.85):
            assert v.base.release_seed is not orig[0]
            raise RuntimeError()
    assert orig == [getattr(m, k) for m, k in refs]


@pytest.mark.parametrize('n', [0, 1, 2])
def test_prefix_cannot_use_terminal_reserve(n):
    assert v.budgets(5.85, n) == pytest.approx(v.original_budgets(5.70, n))
    assert v.budgets(5.85, n)['locked'] == pytest.approx(5.70-(n+1)*.15)


@pytest.mark.parametrize('key', [F20, F50, LATE, LARGE, 'strict_CS2_050_R04_50_joint',
                                 'strict_CS1_007_R01_7_fixed', 'mixed_CS1_050_R06_48_sequential'])
def test_real_schedule_boundaries(key):
    cfg = run.settings()
    p, j, raw = sample(key)
    r, f, spans, choices = audit.examine(p, j, 'forward', raw, cfg)
    assert spans[-1]['limit'] == pytest.approx(5.85)
    assert all(t['end'] <= r['wall'] for t in spans)
    if j['policy'] == 'joint':
        assert sum(1-t['cached'] for t in choices) == r['passes']
    if key in (F20, F50):
        assert 0 < f['release_pruned'] < f['release_checked']
        assert f['layouts'] == f['local_steps'] == 48
    if key == LATE:
        assert [t['limit'] for t in spans] == pytest.approx([5.25, 5.25, 5.25, 5.7, 5.85])


def test_historical_resume_instant_leaves_time_for_both_candidates(monkeypatch):
    # Check the budget decision at the instant the V13 pause actually ended.
    # This isolates the clock logic from variable host speed.
    _, _, raw = sample(LATE, 'reverse', audit.DELAY/'observed')
    t = next(e for e in raw['protection'] if e['stage'] == 'polish')
    resume = t['end']-raw['origin']
    assert 5.55 < resume < 5.70
    monkeypatch.setattr(v.search, 'perf_counter', lambda: resume)
    monkeypatch.setattr(v.search.joint, 'retain', lambda: [('a', [('initial', None, 'x')]),
                                                         ('b', [('runner', None, 'y')])])
    monkeypatch.setattr(v.search.joint, 'capture', lambda q, r: r)
    monkeypatch.setattr(v.search, 'identity', lambda r, q: r)
    monkeypatch.setattr(v.search.v11_pairs, 'polish', lambda planner, q, r, stop, counts, limit: stop)
    events = []
    with v.guarded('joint', events, 5.85):
        v.search.joint.retain()
        times = [v.search.v11_pairs.polish(None, None, r, 5.85, Counter(), 100) for r in ('x', 'y')]
    assert times == pytest.approx([5.70, 5.85])
    assert not any(e['cutoff'] for e in events)


def test_queue_move_skipped_by_expired_pass_is_recoverable():
    from models.common.no_batch.audit import audit_solution
    p, j, raw = sample(LATE, 'reverse', audit.DELAY/'observed')
    option = raw['core']['candidates'][0]
    free = p.with_options(free_assignment=True, pool_max=j['cap'])
    q = free.assigned(option['before']['assignment'])
    r = dict(option['before'], audit=audit_solution(q, option['before']))
    planner = v.search.repair_search.Planner(free)
    # Contrast an expired deadline with a complete replay of the original input.
    now = perf_counter()
    first, none = v.search.v11_pairs.polish(planner, q, r, now-.067, Counter(), 100000)
    assert first is r and not none
    # Use an untimed replay to verify the exact move lost in V13. The live
    # deadline itself is checked against the recorded phase limits above.
    best, moves = v.search.v11_pairs.polish(planner, q, r, perf_counter()+5, Counter(), 100000)
    assert moves[0]['stage'] == 'queue'
    assert first['audit']['objective']-best['audit']['objective'] == pytest.approx(.0097950732)


@pytest.mark.parametrize('fault', ['refund', 'prefix', 'polish', 'elapsed', 'missing', 'cache', 'quota',
                                   'timing', 'invalid_order', 'unpaid', 'counter'])
def test_invalid_records_rejected(fault):
    key = LARGE if fault == 'refund' else F20
    p, j, raw = sample(key)
    if fault == 'refund':
        raw['released'] = 0.
    elif fault == 'prefix':
        raw['protection'][0]['stop'] += .15
    elif fault == 'polish':
        raw['protection'][-1]['stop'] += .15
    elif fault == 'elapsed':
        raw['protection'][-1]['end'] += 10
    elif fault == 'missing':
        raw['protection'].pop()
    elif fault == 'cache':
        raw['cache']['release_pruned'] = 10**6
    elif fault == 'quota':
        raw['freight']['result']['info']['dispatch']['layouts'] -= 1
    elif fault == 'timing':
        raw['paid_trace'][-1]['end'] += 3
    elif fault == 'invalid_order':
        raw['paid_trace'].reverse()
    elif fault == 'unpaid':
        raw['freight']['result']['info']['objective'] += 1
    else:
        raw['iterations'] += 1
    with pytest.raises(ValueError):
        audit.examine(p, j, 'forward', raw, run.settings())


def test_extra_wait_is_inside_freight_budget():
    cfg = pressure.settings()
    assert read(LOAD/'plan.json') == cfg
    batches = list(pressure.order(cfg))
    assert len(batches) == 68 and len(cfg['tasks']) == 14
    for key in (F20, F50):
        p, job, raw = sample(key, 'reverse', LOAD/'observed')
        r, f, _, _ = audit.examine(p, job, 'reverse', raw, cfg)
        wait = cfg['delay'][key.removesuffix('sequential')+'joint']
        assert pressure.verify_pause(raw, r, f, wait, 'freight', cfg['shares']) >= wait-.001
        with pytest.raises(ValueError):
            pressure.verify_pause(raw, r, dict(f, supply_end=0.), wait, 'freight', cfg['shares'])


def test_decision_includes_cost_and_stability_checks():
    from experiments.joint_assignment.report_v14 import decision
    result = decision(ROOT, LOAD)
    cfg = run.settings()
    assert list(result['checks']) == cfg['freeze'] and result['passed'] == all(result['checks'].values())
    full, load = read(ROOT/'audit/stability.json'), read(LOAD/'audit/summary.json')
    assert full['runs'] == full['initial'] == full['feasible'] == 7560
    assert full['freight']['n'] == 2520 and len(rows(ROOT/'audit/inputs.csv')) == 315
    assert len(rows(ROOT/'audit/stages.csv')) >= 7560 and full['accepted'] == all(full['gates'].values())
    assert load['runs'] == len(rows(LOAD/'audit/runs.csv')) == 136
    assert load['passed'] == result['checks'][cfg['freeze'][-1]]


def test_same_matched_protocol_for_both_allocations():
    cfg = final.settings()
    prior = run.settings()
    assert cfg == read(PANEL/'plan.json')
    assert {k for k in cfg if cfg[k] != prior.get(k)} == {'version', 'sources', 'reserves', 'boundary_required'}
    assert cfg['reserves'] == dict(prior['reserves'], pending_tight50=.10)
    assert cfg['boundary_required'] and cfg['seconds'] == 6
    with review.check_final():
        assert pressure.settings() == read(PAUSED/'plan.json')
        assert review.settings() == read(BOUNDARY/'plan.json')
        assert audit.run is pressure.run is final
    assert audit.run is pressure.run is run


@pytest.mark.parametrize('key', [F20, F50, LARGE, 'strict_CS2_050_R04_50_joint',
                                 'tight_CS3_020_R02_16_joint', 'tight_CS1_050_R06_40_fixed',
                                 LATE, 'tight_CS3_050_R07_50_joint'])
def test_only_pending_tight_50_joint_passes_get_new_deadlines(key):
    p, job, raw = sample(key, root=PANEL)
    _, _, old = sample(key)
    with review.check_final():
        _, _, spans, _ = audit.examine(p, job, 'forward', raw, final.settings())
    if key == LATE:
        expected = [5.25, 5.25, 5.25, 5.75, 5.85]
    elif key == 'tight_CS3_050_R07_50_joint':
        expected = [5.25, 5.25, 5.25, 5.65, 5.75, 5.85]
    else:
        expected = [e['stop']-old['origin'] for e in old['protection']]
    assert [e['limit'] for e in spans] == pytest.approx(expected)
    assert audit.deadlines is review.ordinary_limits


@pytest.mark.parametrize('index, delta', [(0, .05), (-2, -.05), (-1, .10)])
def test_budget_cannot_be_reallocated_outside_the_final_passes(index, delta):
    p, j, raw = sample(LATE, root=PANEL)
    raw['protection'][index]['stop'] += delta
    with pytest.raises(ValueError), review.check_final():
        audit.examine(p, j, 'forward', raw, final.settings())
    assert audit.deadlines is review.ordinary_limits


def test_final_hook_does_not_leak_on_failure(monkeypatch):
    polish = v.search.v11_pairs.polish

    def fail(*args):
        assert v.search.FINAL == .10
        raise RuntimeError()

    with monkeypatch.context() as hooks:
        hooks.setattr(v.search.v11_pairs, 'polish', fail)
        with pytest.raises(RuntimeError), final.share('joint', [], perf_counter()+5.85):
            assert v.search.FINAL == .15
            v.search.v11_pairs.polish(None, SimpleNamespace(order_count=50), None,
                                      perf_counter()+5.85, Counter(), 100)
    assert v.search.FINAL == .15 and v.search.v11_pairs.polish is polish


def test_paired_pricing_delay_is_inside_both_versions_clocks():
    from experiments.joint_assignment import v14_freight_pair as paired
    root = ARCHIVE.parent/'m6_v14_freight_pair_20261219'
    assert paired.settings() == read(root/'plan.json')
    records = rows(root/'audit/runs.csv')
    assert len(records) == 16
    for key in (F20, F50):
        for mode in ('normal', 'observed'):
            trials = [t for t in records if t['key'] == key and t['mode'] == mode]
            assert len({(t['version'], t['lane']) for t in trials}) == len(trials) == 4
            assert len({t['delay'] for t in trials}) == 1
            for t in trials:
                assert (float(t['delay']) > 0) == (mode == 'observed')
                assert float(t['paused'])+.001 >= float(t['delay'])
                assert float(t['paused'])+float(t['cpu']) <= float(t['freight'])+.03
                assert float(t['remaining']) == pytest.approx(3.-float(t['freight']))


def test_final_verdict_uses_both_stress_tests_and_the_full_panel():
    result = review.decision(PANEL, PAUSED, BOUNDARY)
    assert list(result['checks']) == [*final.settings()['freeze'], 'late_resumption']
    assert result['passed'] == all(result['checks'].values())
    assert [t['n'] for t in result['results'] if t['group'] == 'all'] == [1260, 1260]
    assert read(PAUSED/'audit/summary.json')['runs'] == 136
    pairs = rows(BOUNDARY/'audit/runs.csv')
    assert len(pairs) == 4
    for r in pairs:
        assert float(r['deadline']) == pytest.approx(5.75 if r['variant'] == 'V14-final' else 5.70)
        assert float(r['resume']) >= review.settings()['target']-.001
