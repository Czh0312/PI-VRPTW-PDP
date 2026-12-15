"""M5: direct Gurobi solve of the complete mathematical model."""
import time
from functools import partial
from models.common.cycle.scope import validate_problem, finish_result
from models.common.solver_config import record_strategy

UNIFIED_BATCH_COUNT = True


def _root_presolve(requested, order_count, time_limit, transport, start):
    """Target short warm runs. Keep the default for cold and longer solves."""
    if requested is not None:
        return requested
    if (50 <= order_count <= 100 and time_limit <= 60 and start.get('supplied')
            and transport.get('windows', 0) >= 3 and len(transport.get('bands', ())) == 2):
        return 0
    return -1


def solve_exact(problem, time_limit=60, seed=42, verbose=False, *, strategy='milp', milp_options=None,
                strengthening='physical_time', preprocessing=True, vehicle_symmetry=True, fleet_paths=None,
                shared_calendar=None, routing_cuts=None, stock_timing=None, calendar_start=None,
                transport_bounds=None, gurobi_presolve=None):
    begun = time.perf_counter()
    validate_problem(problem, 5)
    if strategy not in ('milp', 'auto'):
        raise ValueError('Only direct Gurobi is supported; custom exact strategies were retired')
    from models.common.cycle.unified_milp import solve_unified_milp
    from models.routing.model_5.exact.formulation import build_model
    from models.routing.model_5.exact.constraints import validate_strengthening
    from models.routing.model_5.exact.preprocessing import (
        validate_preprocessing_options, infeasible_time_domain_certificate)
    validate_strengthening(strengthening)
    validate_preprocessing_options(preprocessing, vehicle_symmetry)
    from models.routing.model_5.exact.solution import extract_solution
    # Explicit expanded/compact options reproduce the vehicle-slot diagnostics.
    automatic = milp_options is None or (isinstance(milp_options, dict) and 'formulation' not in milp_options)
    if fleet_paths is None:
        fleet_paths = automatic and vehicle_symmetry
    if not isinstance(fleet_paths, bool):
        raise ValueError('fleet_paths must be boolean')
    if shared_calendar is None:
        shared_calendar = fleet_paths and preprocessing and len(problem.orders) > 9
    if not isinstance(shared_calendar, bool) or (shared_calendar and not (fleet_paths and preprocessing)):
        raise ValueError('shared_calendar requires preprocessing and fleet_paths')
    if gurobi_presolve is not None:
        if type(gurobi_presolve) is not int or gurobi_presolve not in (-1, 0, 1, 2):
            raise ValueError('gurobi_presolve must be None, -1, 0, 1 or 2')
        if not shared_calendar:
            raise ValueError('gurobi_presolve requires shared_calendar')
    from .parameters import resolve_calendar_options, resolve_routing_cuts, resolve_transport_bounds
    routing_cuts = resolve_routing_cuts(problem, routing_cuts, shared_calendar, strengthening)
    stock_timing, calendar_start = resolve_calendar_options(
        problem, shared_calendar, routing_cuts, stock_timing, calendar_start)
    transport_bounds = resolve_transport_bounds(
        problem, transport_bounds, shared_calendar, routing_cuts, stock_timing, calendar_start)
    transport = {}
    timing = {}
    start = dict(supplied=False, reason='build_incomplete')
    assembly = {}
    cut_counts = {}
    presolve = -1
    if shared_calendar:
        from .calendar_prefix import build_shared_calendar

        def assemble(*args, **kwargs):
            nonlocal presolve
            model, context = build_shared_calendar(*args, routing_cuts=routing_cuts,
                                                   stock_timing=stock_timing,
                                                   transport_bounds=transport_bounds, **kwargs)
            transport.update(context.get('transport_bounds', {}))
            timing.update(context.get('stock_timing', {}))
            cut_counts.update(context.get('routing_cut_counts', {}))
            try:
                if calendar_start:
                    from .calendar_start import initialize
                    start.update(initialize(problem, model, context, kwargs['deadline']))
                presolve = _root_presolve(gurobi_presolve, len(problem.orders), time_limit,
                                          transport, start)
                if presolve != -1:
                    model.Params.Presolve = presolve
            except BaseException:
                model.dispose()
                raise
            return model, context

        assembly['assemble'] = assemble
    if automatic:
        milp_options = dict(milp_options or {}, formulation='compact')
    result = solve_unified_milp(problem, build_fixed=partial(build_model, strengthening=strengthening,
                                    preprocessing=preprocessing, vehicle_symmetry=vehicle_symmetry,
                                    fleet_paths=fleet_paths),
                                extract_fixed=extract_solution,
                                time_limit=time_limit, seed=seed, verbose=verbose, milp_options=milp_options,
                                count_screening=preprocessing,
                                count_certificate=infeasible_time_domain_certificate if preprocessing else None, **assembly)
    result['solver_module'] = __name__
    result['info']['runtime'] = time.perf_counter()-begun
    record_strategy(result, 'milp', time_limit=time_limit, seed=seed)
    result['info']['exact_strategy_requested'] = strategy
    result['info']['solver_config']['formulation_options']['strengthening'] = strengthening
    result['info']['solver_config']['formulation_options'].update(
        preprocessing=preprocessing, vehicle_symmetry=vehicle_symmetry, fleet_paths=fleet_paths)
    config = result['info']['solver_config']
    config['gurobi_presolve'] = 'default' if presolve == -1 else presolve
    config['formulation_options'].update(shared_calendar=shared_calendar, routing_cuts=routing_cuts,
                                         calendar_start=calendar_start, stock_timing=stock_timing,
                                         transport_bounds=bool(transport))
    if transport:
        result['info']['transport_bounds'] = transport
    if stock_timing:
        result['info']['stock_timing'] = timing
    if calendar_start:
        result['info']['calendar_start'] = start
        result['info']['mip_start_supplied'] = config['mip_start'] = start['supplied']
        if start['supplied']:
            config['mip_start_source'] = 'audited_calendar_proposal'
    if routing_cuts:
        result['info']['routing_cut_counts'] = cut_counts
    if shared_calendar:
        config['batch_count_formulation'] = 'shared_productive_prefix_MILP'
        rates = problem.cost_profile.rates
        paid = rates['e1_work_cost_per_minute'] or rates['e2_work_cost_per_minute']
        config['formulation_options']['time_representation'] = (
            'selected_integer_clock' if paid else 'integral_difference_projection')
        config['formulation_options']['count_certificate'] = 'model5_productive_calendar_and_temporal_domains'
    return result
