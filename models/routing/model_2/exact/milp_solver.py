"""Direct Gurobi adapter for M2."""
from models.common.cycle.audit import audit_solution
from models.routing.exact.single_batch.solver import solve_single_batch_milp

from .formulation import build_model
from .preprocessing.domains import assignment_domains, public_domain_check
from .solution import extract_solution


def _record_work_time_bounds(config, context, _hook_data):
    config['work_time_bounds'] = context['strengthening']


def solve_milp(problem, time_limit=60, seed=42, verbose=False, *, milp_options=None):
    return solve_single_batch_milp(
        2, problem, time_limit=time_limit, seed=seed, verbose=verbose,
        milp_options=milp_options, build_fn=build_model, extract_fn=extract_solution,
        domains_fn=assignment_domains, public_domain_fn=public_domain_check, audit_fn=audit_solution,
        finish_config_hook=_record_work_time_bounds,
    )
