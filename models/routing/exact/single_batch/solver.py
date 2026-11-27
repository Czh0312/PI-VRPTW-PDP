"""Shared B=1 MILP solver orchestration for Models 1 through 4."""
from __future__ import annotations

import time

from models.common.cycle.audit import audit_solution
from models.common.cycle.precheck import check_necessary_conditions, rejected_result, travel_lower_bounds
from models.common.cycle.scope import finish_result, validate_problem
from models.common.cycle.state import empty_result
from models.common.solver_config import (
    MilpOptions,
    accept_milp_audit,
    read_milp_info,
    record_strategy,
    validate_budget,
)


def solve_single_batch_exact(
    model_number,
    problem,
    *,
    time_limit=60,
    seed=42,
    verbose=False,
    strategy="milp",
    milp_options=None,
    solve_milp_fn,
    **extra_kwargs,
):
    """Validate single-batch exact inputs, dispatch solve_milp, and record strategy metadata."""
    begun = time.perf_counter()
    validate_problem(problem, model_number)
    if strategy not in ("milp", "auto"):
        raise ValueError("Only direct Gurobi is supported; custom exact strategies were retired")
    result = solve_milp_fn(
        problem,
        time_limit=time_limit,
        seed=seed,
        verbose=verbose,
        milp_options=milp_options,
        **extra_kwargs,
    )
    result = finish_result(problem, result, solver_module=solve_milp_fn.__module__)
    result["info"]["runtime"] = time.perf_counter() - begun
    record_strategy(result, "milp", time_limit=time_limit, seed=seed)
    result["info"]["exact_strategy_requested"] = strategy
    return result


def solve_single_batch_milp(
    model_number,
    problem,
    *,
    time_limit=60,
    seed=42,
    verbose=False,
    milp_options=None,
    build_fn,
    extract_fn,
    domains_fn,
    public_domain_fn,
    audit_fn=audit_solution,
    formulation_options=None,
    default_compact=False,
    prepare_hook=None,
    finish_config_hook=None,
    finish_info_hook=None,
):
    """Run direct Gurobi solve, precheck, optional strengthening hook, extraction, and audit."""
    validate_problem(problem, model_number)
    validate_budget(time_limit, seed)
    options = MilpOptions.resolve(milp_options)
    if default_compact and (
        milp_options is None or (isinstance(milp_options, dict) and "formulation" not in milp_options)
    ):
        options = MilpOptions(threads=options.threads, formulation="compact")
    begun = time.perf_counter()
    config = options.metadata(time_limit, seed)

    def finish(result):
        result["info"].update(solver_config=config, runtime=time.perf_counter() - begun)
        return result

    travel = travel_lower_bounds(problem)
    domains = None
    if problem.free_assignment:
        domains = domains_fn(problem, travel)
        precheck = public_domain_fn(domains)
    else:
        precheck = check_necessary_conditions(problem, travel)
    if not precheck["passed"]:
        return finish(rejected_result(problem, "exact", precheck, time.perf_counter() - begun))
    result = empty_result(problem, "exact")
    result["precheck"] = precheck
    formulation = dict(compress_routes=options.formulation == "compact")
    if formulation_options:
        formulation.update(formulation_options)
    config["formulation_options"] = formulation
    try:
        model, ctx = build_fn(
            problem,
            verbose=verbose,
            deadline=begun + time_limit,
            travel_bounds=travel,
            domain_check=domains,
            **formulation,
        )
    except TimeoutError:
        result["info"].update(status="TIME_LIMIT_BUILD")
        return finish(result)
    build_time = time.perf_counter() - begun
    try:
        hook_data = prepare_hook(problem, model, ctx, begun, time_limit, options, seed) if prepare_hook else {}
        model.Params.Threads = options.threads
        model.Params.Seed = seed
        preparation_time = time.perf_counter() - begun
        if prepare_hook is None:
            build_time = preparation_time
        model.Params.TimeLimit = max(0.0, time_limit - preparation_time)
        model.optimize()
        result["info"] = read_milp_info(
            model, build_time=build_time, proof_scope=f"full_model_{model_number}_integer_time_MILP"
        )
        config["compressed_routes"] = bool(ctx.get("compressed_e2_routes"))
        if finish_config_hook:
            finish_config_hook(config, ctx, hook_data)
        if finish_info_hook:
            finish_info_hook(result["info"], ctx, hook_data, preparation_time)
        extraction_begun = time.perf_counter()
        if model.SolCount:
            extract_fn(problem, model, ctx, result)
            audit = audit_fn(problem, result)
            result.update(
                audit=audit,
                cutoff_snapshots=audit.get("cutoff_snapshots", []),
                depot_releases=audit.get("depot_releases", []),
            )
            accept_milp_audit(result, float(model.ObjVal))
        result["info"]["extraction_audit_time"] = time.perf_counter() - extraction_begun
        return finish(result)
    finally:
        model.dispose()
