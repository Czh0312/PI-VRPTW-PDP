"""Separate audited plans from proof and compare savings with certified intervals."""
import pytest

from experiments.analysis.thesis_results import economics, measure, quality


def row(solver='exact', value=12., bound=9., optimal=False, replay=True):
    info = dict(status='OPTIMAL' if optimal else 'TIME_LIMIT', seed=42, backend='gurobi',
                objective_mode='total_cost', objective=value, bound=bound, proven_optimal=optimal)
    result = dict(model=6, solver=solver, info=info, economic_profile_hash='profile',
                  cost_components={'e1_distance': value}, e1_trips=[], e2_trips=[],
                  audit=dict(valid=True, objective=value, periodic_replay={'valid': replay}))
    return measure('fixture', 6, solver, dict(seconds_per_case=30, seed=42), result,
                   dict(economic_profile_hash='profile'), info['status'])


def test_no_incumbent_keeps_gurobi_bound_and_missing_exact_reference():
    exact = row(value=None)
    assert not exact['audited'] and not exact['optimal'] and not exact['infeasible']
    paired = quality(exact, row('alns', value=10.))
    assert paired['best_ub'] == 10 and paired['lb'] == 9
    assert paired['deviation_optimum_pct'] is None
    assert paired['alns_bound_gap_pct'] == pytest.approx(10.)


def test_proven_optimum_and_gap_use_different_denominators():
    paired = quality(row(value=10., bound=10., optimal=True), row('alns', value=12.))
    assert paired['deviation_optimum_pct'] == pytest.approx(20.)
    assert paired['alns_bound_gap_pct'] == pytest.approx(100/6)
    assert row(value=10., bound=10., optimal=True, replay=False)['ub'] is None
    assert row('alns', optimal=True)['lb'] is None
    with pytest.raises(ValueError, match='contradicts'):
        quality(row(value=10., bound=10., optimal=True), row('alns', value=9.))


def test_savings_interval_does_not_turn_heuristic_costs_into_proofs():
    x = quality(row(), row('alns', value=10.))
    y = quality(row(value=9., bound=7.), row('alns', value=8.))
    result, = economics({5:x, 6:y})
    assert result['best_plans_saved'] == 2.
    assert (result['savings_lb'], result['savings_ub']) == (1., 3.)
    assert not result['both_optimal']
    with pytest.raises(ValueError, match='profiles'):
        list(economics({5:x, 6:{**y,'profile':'other'}}))
