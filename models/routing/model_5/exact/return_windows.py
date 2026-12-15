"""Physical bounds on M5 service and return times, in the caller's ticks."""
from dataclasses import replace


def recovery_limit(problem, site):
    """After an E1 pickup there must still be time to reach the depot and wash."""
    p = problem.operating_policy
    tail = (problem.service(site) + problem.travel_bounds['outward'][site][problem.depot]
            + p.depot_return_unload_time + p.cleaning_duration)
    return max(0, p.cycle_end - tail)


def service_window(problem, order):
    """Optimistic D/P windows. Keep infeasible inputs for the main model to reject."""
    p = problem.operating_policy
    s, customer = order.satellite, order.customer
    outward = problem.travel_bounds['outward']
    supply = (max(p.cycle_start, order.release_time) + p.e1_load_time
              + outward[problem.depot][s] + problem.service(s)
              + p.e2_dispatch_prep_time + outward[s][customer])
    back = (order.service_time + problem.travel_bounds['inward'][s][customer]
            + p.e2_return_unload_time)
    gap = order.service_time + order.min_use_time
    d0 = max(order.delivery_window[0], supply)
    p0 = max(order.pickup_window[0], d0 + gap)
    p1 = min(order.pickup_window[1], recovery_limit(problem, s) - back)
    d1 = min(order.delivery_window[1], p1 - gap)
    if d0 > d1 or p0 > p1:
        return order
    return replace(order, delivery_window=(d0, d1), pickup_window=(p0, p1))
