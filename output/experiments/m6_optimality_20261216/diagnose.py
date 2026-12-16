"""Run as a module from the project root. Change only the native LP tolerance."""
from unittest.mock import patch

import gurobipy as gp

from experiments.joint_assignment.common import assign_six
from experiments.joint_assignment.small import samples
from models.common.no_batch.audit import audit_solution
from models.routing.model_6.exact.formulation import build_model
from models.routing.model_6.exact.solution import extract_solution


class PreviousSettings(gp.Model):
    def optimize(self, *args, **kwargs):
        self.Params.OptimalityTol = 1e-6
        return super().optimize(*args, **kwargs)


def diagnose():
    base = next(p for name, p in samples() if name == 'CS3')
    p = assign_six(base, {o.customer: s for o, s in zip(base.orders, ('S01', 'S05', 'S02'))})
    tight, _ = build_model(p.with_options(pool_max=2))
    wide, ctx = build_model(p.with_options(pool_max=3))
    if [v[0] for v in tight.variables] != [v[0] for v in wide.variables]:
        raise ValueError('Column layout changed')
    with patch.object(gp, 'Model', PreviousSettings):
        witness = tight.solve('gurobi', 15)
        old = wide.solve('gurobi', 15, verbose=True)
    new = wide.solve('gurobi', 15, verbose=True)
    x = witness['x']
    violation = 0.
    for value, (_, lo, hi, integer) in zip(x, wide.variables):
        violation = max(violation, lo-value, value-hi, abs(round(value)-value) if integer else 0.)
    for terms, lo, hi in wide.rows:
        value = sum(c*x[i] for i, c in terms.items())
        violation = max(violation, lo-value, value-hi)
    checked = audit_solution(p, extract_solution(ctx, x))
    if violation > 1e-6 or not checked['valid'] or not checked['periodic_replay']['valid']:
        raise ValueError('Invalid witness')
    print('cap 2 in cap 3:', wide.objective.value(x), 'max violation:', violation,
          'replay:', checked['objective'])
    for result in [old, new]:
        print(result['metrics']['gurobi_optimality_tol'], result['status'],
              'objective:', wide.objective.value(result['x']), 'bound:', result['bound'])


if __name__ == '__main__':
    diagnose()
