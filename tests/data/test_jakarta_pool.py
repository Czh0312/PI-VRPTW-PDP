"""Pool and time contrasts must use the same case, seed and feasible cohort."""
from copy import deepcopy
import csv
import json
from zipfile import ZipFile

import pytest

from experiments.analysis.jakarta_pool import (
    comparisons, fixed_panel, instance, inventory_peak, main as analyze, replay, summarize, time_effects,
)
from experiments.runs.run_jakarta_pool import design, main
from tools.configuration.loader import PROJECT_ROOT
from tools.data.build_jakarta import ROOT


def test_jobs_round_up_and_keep_the_models_paired():
    cases = [dict(base_case_id=f'CS1_{q:03}', customer_count=str(q), file='case.csv')
             for q in (7, 20, 50)]
    jobs = list(design(cases))
    assert len(jobs) == len({j['path'] for j in jobs}) == 3 * 2 * 3 * 4 * 2
    for a, b in zip(jobs[::2], jobs[1::2]):
        assert {a['model'], b['model']} == {5, 6}
        assert all(a[k] == b[k] for k in ('case', 'seed', 'seconds', 'pct', 'cap'))
    for q, expected in [(7, [4, 5, 6, 7]), (20, [10, 12, 16, 20]), (50, [25, 30, 40, 50])]:
        assert sorted({j['cap'] for j in jobs if j['orders'] == q}) == expected


def test_duplicate_jobs_and_overwriting_a_study_are_rejected(tmp_path):
    marker = tmp_path / 'keep.txt'
    marker.write_text('preserved')
    for extra in ([], ['--seeds', '17', '17'], ['--caps', '101'], ['--cases', 'missing']):
        with pytest.raises(SystemExit):
            main(['--output', str(tmp_path), *extra])
    assert list(tmp_path.iterdir()) == [marker]


def test_same_tick_returns_are_reusable_and_unbalanced_flows_fail():
    issues = [(0, 2), (10, 1), (10, 2)]
    assert inventory_peak(issues, [(10, 2), (30, 3)], 5) == 3
    assert inventory_peak(issues, [(11, 2), (30, 3)], 5) == 5
    with pytest.raises(ValueError):
        inventory_peak(issues, [(10, 2)], 5)


def test_small_cold_start_can_be_replayed_and_paired(tmp_path):
    raw, tables = tmp_path / 'raw', tmp_path / 'tables'
    main(['--output', str(raw), '--workers', '2', '--budgets', '1', '--cases', 'CS1_007',
          '--caps', '100', '--seeds', '42'])
    analyze([str(raw), '--output', str(tables)])
    with (tables / 'paired.csv').open(encoding='utf-8') as file:
        pair, = csv.DictReader(file)
    assert (pair['case'], pair['seed'], pair['cap']) == ('CS1_007', '42', '7')
    both = pair['m5_status'] == pair['m6_status'] == 'FEASIBLE'
    assert bool(pair['m6_saving_pct']) == both
    with (tables / 'best_compatible.csv').open(encoding='utf-8') as file:
        by_model = list(csv.DictReader(file))
    assert len(by_model) == 2
    for row in by_model:
        assert row['trials'] == '1'
        assert row.get('direct_cost_cny') == row.get('cost_cny')

    saved_input = next(raw.glob('**/inputs/*.csv'))
    saved_input.write_bytes(saved_input.read_bytes() + b' ')
    with pytest.raises(ValueError, match='Frozen inputs'):
        analyze([str(raw), '--output', str(tmp_path / 'changed')])


@pytest.mark.parametrize('model', [5, 6])
def test_replay_verifies_actual_peak_and_rejects_a_forged_total(model):
    p = instance('small/CS1_007.csv', model, 7)
    # The old schedules use paid working time and M6 also interleaves E1 stops.
    with ZipFile(ROOT / 'validation/schedules.zip') as archive:
        old = json.loads(archive.read(f'CS1_007/M{model}.json'))['solution']
    with pytest.raises(ValueError):
        replay(p, old)
    selected = PROJECT_ROOT / 'output/experiments/jakarta_single_period_20261215/selected/CS1_007'
    result = json.loads((selected / f'M{model}.json').read_bytes())['result']
    assert replay(p, result)['minimum_pool_for_schedule'] == result['container_pool_size']
    forged = deepcopy(result)
    forged['cost']['total'] += 0.01
    with pytest.raises(ValueError):
        replay(p, forged)


def sample(seed, m, cost, seconds=5, cap=100, n=10):
    row = dict(case='example', orders=10, seconds=seconds, cap_pct=cap, seed=seed, model=m,
               status='NO_SOLUTION_FOUND' if cost is None else 'FEASIBLE', cap=cap // 10)
    if cost is not None:
        row.update(pool=n, reuse_pct=10*(10-n), cost_cny=cost, initial_investment_cny=14*n,
                   e1_work_cny=5, e2_work_cny=3)
    return row


def test_model_savings_exclude_missing_values_and_reuse_uses_actual_stock():
    runs = [sample(1, 5, 100), sample(1, 6, 80), sample(2, 5, None), sample(2, 6, 50),
            sample(1, 5, 120, cap=80, n=7), sample(1, 6, 90, cap=80, n=8)]
    pairs, effects = comparisons(runs)
    overall = next(summarize(pairs, effects))
    assert (overall['trials'], overall['both'], overall['m6_wins']) == (2, 1, 1)
    assert overall['same_pool_pairs'] == overall['same_pool_m6_wins'] == 1
    assert overall['median_m6_saving_pct'] == pytest.approx(20)
    restricted = next(r for r in summarize(pairs, effects) if r['cap_pct'] == 80)
    assert restricted['both'] == restricted['m5_below_cap'] == 1
    assert restricted['same_pool_pairs'] == 0
    assert restricted['same_pool_median_m6_saving_pct'] is None
    assert pairs[1]['m6_saving_pct'] is None
    tight = next(e for e in effects if e['model'] == 5 and e['cap_pct'] == 80)
    assert tight['boxes_saved'] == 3 and tight['investment_saved_cny'] == 42
    assert tight['reuse_delta_pp'] == 30
    assert tight['daily_delta_per_box_saved'] == pytest.approx(20/3)


def test_budget_effects_separate_coverage_changes_from_paired_cost_changes():
    runs = []
    for seed, costs in enumerate([(100, 90, 80, 60), (None, 75, 95, 90), (60, 70, None, None)]):
        for seconds, segment in [(5, costs[:2]), (20, costs[2:])]:
            runs.extend(sample(seed, m, x, seconds) for m, x in zip((5, 6), segment))
    result = next(time_effects(comparisons(runs)[0]))
    assert result['common_four'] == 1
    assert result['short_median_m6_saving_pct'] == pytest.approx(10)
    assert result['long_median_m6_saving_pct'] == pytest.approx(25)
    assert result['m5_found_only_long'] == result['m5_found_only_short'] == 1
    assert result['m5_median_change_pct'] == pytest.approx(-20)
    assert result['m6_costlier_long'] == result['m6_cheaper_long'] == 1


def test_fixed_panel_excludes_a_missed_seed_at_every_budget_for_that_model():
    rows = [sample(seed, m, 100 if pct == 100 else 120, t, pct, pct // 10)
            for seed in [1, 2] for m in [5, 6] for t in [5, 20] for pct in [100, 80]]
    rows[-1] = sample(2, 6, None, seconds=20, cap=80)
    panel = list(fixed_panel(rows, comparisons(rows)[1]))
    assert {r['n'] for r in panel if r['model'] == 5} == {2}
    assert {r['n'] for r in panel if r['model'] == 6} == {1}
    for r in panel:
        assert r['median_daily_change_pct'] == pytest.approx(20 if r['cap_pct'] == 80 else 0)
