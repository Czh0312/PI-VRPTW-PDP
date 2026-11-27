"""Decision variables and grouped handles for M1."""
from dataclasses import dataclass

from models.routing.exact.single_batch.variables import BaseModelVariables


@dataclass
class ModelVariables(BaseModelVariables):
    """Decision variables returned by the numbered model builder."""
