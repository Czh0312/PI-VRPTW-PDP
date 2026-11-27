"""The M2 work-time rows strengthen the relaxation and preserve its integer optimum."""

import pytest

from models.common.cycle import load_instance
from models.common.cycle.single_batch_cost import SingleBatchCostInstance
from models.routing.exact.single_batch.formulation import build_single_batch_model
from models.routing.model_2.exact.model import build_model
from models.routing.model_2.exact.parameters import prepare_parameters
from models.routing.model_2.exact.variables import ModelVariables
from models.routing.service import solve_routing
from tools.configuration.loader import load_json, load_routing_case


@pytest.mark.parametrize('formulation', ['expanded', 'compact'])
def test_priced_m2_work_time_bounds(formulation):
    gp = pytest.importorskip('gurobipy')
    config, fleet = load_routing_case('S01', model=2)
    instance = load_instance(config, fleet)
    rates = {**load_json(config['economic_config']),
             'e1_work_cost_per_minute': 0.8,
             'e2_work_cost_per_minute': 0.6}
    problem = SingleBatchCostInstance(
        instance.network, instance.orders[:3], instance.operating_policy, rates, model=2,
    )
    compressed = formulation == 'compact'

    baseline, _ = build_single_batch_model(
        problem, prepare_parameters=prepare_parameters, variables_cls=ModelVariables,
        compress_routes=compressed,
    )
    with baseline:
        with baseline.relax() as relaxed:
            relaxed.optimize()
            assert relaxed.Status == gp.GRB.OPTIMAL
            assert relaxed.ObjVal < 0
        baseline.Params.TimeLimit = 10
        baseline.optimize()
        assert baseline.Status == gp.GRB.OPTIMAL
        expected_cost = baseline.ObjVal
        packaging_floor = baseline.ObjCon

    strengthened, context = build_model(problem, compress_routes=compressed)
    with strengthened:
        with strengthened.relax() as relaxed:
            relaxed.optimize()
            assert relaxed.Status == gp.GRB.OPTIMAL
            assert packaging_floor < relaxed.ObjVal <= expected_cost + 1e-6
        bounds = context['strengthening']
        assert bounds['e1'] == len(context['e1'])
        assert bounds['e2'] == len(context['e2'])
        assert bool(bounds.get('e2_shared_arcs')) == compressed

    result = solve_routing(model=2, method='exact', problem=problem, exact_time=10,
                           milp_options={'formulation': formulation})
    assert result['audit']['valid'] and result['audit']['periodic_replay']['valid']
    assert result['info']['proven_optimal']
    assert result['info']['objective'] == pytest.approx(expected_cost)
    assert result['info']['best_bound'] == pytest.approx(expected_cost)
    assert result['info']['solver_config']['work_time_bounds'] == bounds
