"""Known inputs and safe derived bounds for M2."""
from dataclasses import dataclass

from models.routing.exact.single_batch.parameters import BaseModelParameters
from models.routing.exact.single_batch.parameters import prepare_parameters as prepare_single_batch_parameters


@dataclass(frozen=True)
class ModelParameters(BaseModelParameters):
    """Parameters returned by the numbered model builder."""


def prepare_parameters(domain_check, linear_e2_links, problem, share_e2, travel_bounds):
    return prepare_single_batch_parameters(
        domain_check, linear_e2_links, problem, share_e2, travel_bounds, parameter_cls=ModelParameters,
    )
