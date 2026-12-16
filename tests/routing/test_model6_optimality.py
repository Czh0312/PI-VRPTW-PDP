"""Regressions for Gurobi root bounds above attainable Jakarta schedules."""
import pytest

from experiments.joint_assignment.bounds import floor
from experiments.joint_assignment.common import BOX, WASH, assign_six
from experiments.joint_assignment.small import samples
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.exact import solve_exact


@pytest.mark.parametrize('case,sites,mode', [
    ('CS3', ('S01', 'S05', 'S02'), 'total_cost'),  # one full box charge
    ('CS3', ('S01', 'S02', 'S04'), 'total_cost'),  # small route cost difference
    ('CS4', ('S03', 'S05', 'S05'), 'transport'),   # about 4e-5 CNY
    ('CS4', ('S03', 'S05', 'S05'), 'total_cost'),
])
def test_native_bound_respects_attained_distance_floor(case, sites, mode):
    base = next(p for name, p in samples() if name == case)
    fixed = assign_six(base, {o.customer: s for o, s in zip(base.orders, sites)})
    previous = None
    for cap in ((3,) if mode == 'transport' else (1, 2, 3)):
        p = fixed.with_options(objective=mode, pool_max=cap)
        result = solve_exact(p, backend='gurobi', time_limit=10)
        info = result['info']
        assert info['proven_optimal'] and result['audit']['periodic_replay']['valid']
        assert info['gurobi_optimality_tol'] == 1e-9
        expected = floor(p, sites, mode, cap)
        if mode == 'transport':
            expected -= (BOX+WASH)*p.total
        assert info['objective'] == pytest.approx(expected, abs=1e-6)
        assert info['bound'] == pytest.approx(expected, abs=1e-6)
        if previous is not None:
            witness = audit_solution(p, previous)
            assert witness['valid'] and witness['periodic_replay']['valid']
            assert info['bound'] <= witness['objective'] + 1e-6
        previous = result
