"""Known inputs and safe derived bounds shared across single-batch exact models."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from models.common.cycle.precheck import travel_lower_bounds
from .domains import assignment_domains
from .model_bounds import single_batch_bounds


@dataclass(frozen=True)
class BaseModelParameters:
    """Reuse the public instance data and keep safe derived bounds separately."""

    problem: Any
    policy: Any
    fleet: Any
    free_assignment: bool
    share_e2: bool
    linear_link_mode: Any
    task_windows: dict
    site_windows: dict
    assignment_domains: dict | None
    travel_bounds: dict
    domain_check: dict | None
    bounds: dict
    horizon: int
    total_containers: int


def _fixed_task_windows(problem, p, travel_bounds):
    windows = {}
    outward = travel_bounds["outward"][problem.depot]
    for s in problem.satellites:
        travel_out = travel_bounds["outward"][s]
        travel_in = travel_bounds["inward"][s]
        for o in problem.orders:
            if o.satellite != s:
                continue
            batch = problem.batch_map[o.batch]
            supplied = (
                problem.e1_loading_start(batch, [s])
                + p.e1_load_time
                + outward[s]
                + problem.service(s)
                + p.e2_dispatch_prep_time
            )
            delivered = max(o.delivery_window[0], supplied + travel_out[o.customer])
            delivery_due = min(o.delivery_window[1], p.cycle_end)
            return_deadline = p.cycle_end - p.e2_turnaround_time
            if batch.cutoff is not None:
                delivery_due = min(delivery_due, batch.cutoff - o.service_time)
                return_deadline = batch.cutoff
            windows[o.id, "d"] = (delivered, delivery_due)
            windows[o.id, "p"] = (
                max(o.pickup_window[0], delivered + o.service_time + o.min_use_time),
                min(
                    o.pickup_window[1],
                    return_deadline
                    - o.service_time
                    - travel_in[o.customer]
                    - p.e2_return_unload_time,
                ),
            )
    return windows


def prepare_parameters(
    domain_check,
    linear_e2_links,
    problem,
    share_e2,
    travel_bounds,
    *,
    parameter_cls=BaseModelParameters,
    domains_fn=assignment_domains,
    bounds_fn=single_batch_bounds,
):
    """Prepare derived single-batch bounds and task windows."""
    domains = None
    p, f = problem.operating_policy, problem.fleet
    if len(p.batches) != 1:
        raise ValueError("Single-batch formulation requires B=1")
    free = problem.free_assignment
    compact = share_e2
    linear_mode = "complete" if linear_e2_links is True else linear_e2_links or False
    if linear_mode not in (False, "identity", "internal", "all", "complete"):
        raise ValueError("Unknown single-batch linear link mode")
    windows, site_windows = {}, {}
    travel_bounds = travel_bounds or travel_lower_bounds(problem)
    if free:
        domain_check = domain_check or domains_fn(problem, travel_bounds)
        if not domain_check["passed"]:
            raise ValueError("Joint model requires nonempty necessary assignment domains")
        domains = domain_check["domains"]
        site_windows = domain_check["windows"]
        for o in problem.orders:
            for kind in problem.task_kinds:
                choices = [site_windows[s, o.id, kind] for s in domains[o.customer]]
                windows[o.id, kind] = (min(w[0] for w in choices), max(w[1] for w in choices))
    else:
        windows = _fixed_task_windows(problem, p, travel_bounds)
    tightened = bounds_fn(problem, travel_bounds, domains if free else None)
    horizon, total = p.cycle_end, max(1, problem.total)
    return parameter_cls(
        problem,
        p,
        f,
        free,
        compact,
        linear_mode,
        windows,
        site_windows,
        domains,
        travel_bounds,
        domain_check,
        tightened,
        horizon,
        total,
    )
