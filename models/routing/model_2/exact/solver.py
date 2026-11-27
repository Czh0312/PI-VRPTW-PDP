"""M2: direct Gurobi solve of the complete mathematical model."""
from models.routing.exact.single_batch.solver import solve_single_batch_exact


def solve_exact(problem, time_limit=60, seed=42, verbose=False, *, strategy='milp', milp_options=None):
    from .milp_solver import solve_milp

    return solve_single_batch_exact(
        2, problem, time_limit=time_limit, seed=seed, verbose=verbose,
        strategy=strategy, milp_options=milp_options, solve_milp_fn=solve_milp,
    )
