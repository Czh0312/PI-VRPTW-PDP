"""Configure the shared single-batch MILP builder for M2."""
from models.routing.exact.single_batch.formulation import build_single_batch_model

from .parameters import prepare_parameters
from .strengthening import add_work_time_bounds
from .variables import ModelVariables


def build_model(
    problem,
    *,
    verbose=False,
    deadline=None,
    share_e2=True,
    travel_bounds=None,
    domain_check=None,
    compress_routes=None,
    linear_e2_links=None,
    factor_e2_loads=None,
):
    return build_single_batch_model(
        problem, prepare_parameters=prepare_parameters, variables_cls=ModelVariables,
        verbose=verbose, deadline=deadline, share_e2=share_e2, travel_bounds=travel_bounds,
        domain_check=domain_check, compress_routes=compress_routes,
        linear_e2_links=linear_e2_links, factor_e2_loads=factor_e2_loads,
        strengthen=add_work_time_bounds,
    )
