"""Missing solutions and different pools must stay visible in tight-pool comparisons."""
import pytest

from experiments.analysis.jakarta_pool import write
from experiments.analysis.jakarta_tight import compare, key, recorded_m6, summary


def result(seed, model, cost, pool=11):
    r = dict(case='CS1_020', model=model, orders=20, cap=11, cap_pct=55, seed=seed, seconds=20,
             status='NO_SOLUTION_FOUND' if cost is None else 'FEASIBLE')
    if cost is not None:
        r.update(two_cycles=True, pool=pool, cost_cny=cost, e1_trips=6, m6_initial_cny=cost+5)
    return r


def test_direct_savings_and_stock_matched_subsets_use_their_own_denominators():
    old = [result(42, 6, 100), result(17, 6, None), result(97, 6, 95)]
    rows = [result(42, 5, None), result(42, 6, 75), result(17, 5, 120, pool=10),
            result(17, 6, 90), result(97, 5, 100), result(97, 6, 110)]
    pairs = list(compare(rows, {key(r): r for r in old}))
    assert pairs[0]['saving_vs_m5_pct'] is None
    assert pairs[1]['saving_vs_before_pct'] is None
    group, = summary(pairs)
    assert group['m6_found'] == group['m6_initial_found'] == 3
    assert group['before_found'] == group['paired_with_m5'] == 2
    assert group['wins_vs_m5'] == group['losses_vs_m5'] == 1
    assert group['median_saving_vs_m5_pct'] == pytest.approx(7.5)
    assert group['same_pool_with_m5'] == 1
    assert group['same_pool_median_saving_vs_m5_pct'] == pytest.approx(-10)


def test_no_shared_solution_does_not_create_a_zero_cost_comparison():
    old = result(42, 6, None)
    rows = [result(42, 5, None), result(42, 6, 110)]
    group, = summary(compare(rows, {key(old): old}))
    assert group['paired_with_before'] == group['paired_with_m5'] == 0
    assert group['median_saving_vs_before_pct'] is group['median_saving_vs_m5_pct'] is None


def test_reference_rejects_duplicates_unverified_schedules_and_wrong_budget(tmp_path):
    row = result(42, 6, 100)
    wanted = {key(row)}
    path = tmp_path / 'reference.csv'
    write(path, [row])
    assert set(recorded_m6([path], wanted)) == wanted
    with pytest.raises(ValueError, match='Duplicate'):
        recorded_m6([path, path], wanted)
    with pytest.raises(ValueError, match='Missing'):
        recorded_m6([path], {key(dict(row, seconds=5))})
    wrong = tmp_path / 'unchecked.csv'
    write(wrong, [dict(row, two_cycles=False)])
    with pytest.raises(ValueError, match='Unexpected'):
        recorded_m6([wrong], wanted)
