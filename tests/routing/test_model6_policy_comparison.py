"""The three policies must use the same scheduling rules and disjoint time budgets."""
from time import perf_counter

import pytest

from experiments.joint_assignment import phase5
from experiments.joint_assignment.phase5_bounds import policy_bounds
from experiments.joint_assignment.verify_phase5 import share_schedules, summarize, verified_run
from models.common.cycle.assignment import input_assignment
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.alns.supply import supply_seed


def test_locked_construction_respects_nearest_and_a_single_site():
    p = phase5.scenario(phase5.paths(7)[3]).with_options(pool_max=5)
    nearest = input_assignment(p)
    colocated = min(p.satellites, key=lambda s: p.distance(p.depot, s))
    free, bound = policy_bounds(p)
    assert len(set(nearest.values())) > 1
    for assignment in (nearest, dict.fromkeys(nearest, colocated)):
        (actual, plan), _ = supply_seed(p.assigned(assignment), perf_counter()+5)
        assert actual == assignment
        audit = audit_solution(p, dict(plan, assignment=actual))
        assert audit['valid'] and audit['periodic_replay']['valid']
        assert free['total_cost'] <= bound(actual) <= audit['objective'] + 1e-6
        if assignment != nearest:
            assert audit['objective'] == pytest.approx(free['total_cost'], abs=1e-6)
            assert bound(nearest) > audit['objective']


@pytest.mark.parametrize('size', [7, 20, 50])
def test_an_unrestricted_warehouse_set_cannot_exceed_a_locked_cost_bound(size):
    p = phase5.scenario(phase5.paths(size)[0])
    free, bound = policy_bounds(p)
    assert 0 < free['transport'] < free['total_cost'] <= bound(input_assignment(p))


def test_staged_time_and_iterations_are_charged_and_over_cap_warm_start_is_rejected(monkeypatch):
    p = phase5.scenario(phase5.paths(7)[0]).with_options(pool_max=5)
    mapping = dict.fromkeys(input_assignment(p), p.satellites[-1])
    first = dict(wall=3.01, cpu=2.9, result=dict(assignment=mapping, container_pool_size=7,
                                                info={'iterations': 12345}))
    ticks = iter([100., 100.2, 102.99])
    monkeypatch.setattr(phase5, 'perf_counter', lambda: next(ticks))
    monkeypatch.setattr(phase5, 'supply_seed', lambda *args: (None, 0))

    def solve(q, **kwargs):
        assert input_assignment(q) == mapping and not q.free_assignment
        assert q.pool_max == 5 and q.objective_mode == 'total_cost'
        assert kwargs['max_time'] == pytest.approx(2.79)
        assert kwargs['max_iterations'] == 87655 and kwargs['initial_result'] is None
        return dict(feasible=False, info=dict(status='NO_SOLUTION_FOUND'))

    monkeypatch.setattr(phase5, 'solve_alns', solve)
    entry = phase5.schedule(p, 'sequential', 42, 6, first)
    assert entry['wall'] == pytest.approx(6)
    assert entry['result']['assignment'] == mapping
    entry['result']['assignment'] = input_assignment(p)
    with pytest.raises(ValueError, match='Assignment changed'):
        verified_run(p, 'sequential', entry, 42, first)


def test_equal_assignment_diagnostic_leaves_raw_costs_and_misses_unchanged():
    row = dict(fixed=12., sequential=10., joint=9., fixed_mapping=('a',),
               sequential_mapping=('b',), joint_mapping=('b',))
    share_schedules([row])
    assert row['joint_shared'] == row['sequential_shared'] == 9.
    assert row['fixed_shared'] == 12. and row['sequential'] == 10.
    missing = dict(row, size=7, cap=5, cap_pct=60, joint=None)
    s = summarize([missing])
    assert s['complete'] == s['joint_found'] == 0 and s['fixed_found'] == 1
    assert s['fixed_gain_pct'] is None and s['sequential_gain_pct'] is None
