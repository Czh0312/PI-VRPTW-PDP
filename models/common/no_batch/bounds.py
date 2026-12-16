"""Optimistic physical time bounds, valid also for nonmetric road matrices."""


def _via(problem, dist, o, satellite):
    p = problem.operating_policy
    release = max(p.cycle_start, o.release_time or p.cycle_start)
    service = problem.service(satellite)
    issue_to_delivery = p.e1_load_time + dist[problem.depot, satellite]
    transfer_to_customer = service + p.e2_dispatch_prep_time + dist[satellite, o.customer]
    pickup_to_ready = o.service_time + dist[o.customer, satellite] + p.e2_return_unload_time
    ready_to_clean = service + dist[satellite, problem.depot] + p.depot_return_unload_time + p.cleaning_duration
    delivery_lb = max(o.delivery_window[0], release + issue_to_delivery + transfer_to_customer)
    pickup_lb = max(o.pickup_window[0], delivery_lb + o.service_time + o.min_use_time)
    ready_lb = pickup_lb + pickup_to_ready
    return dict(issue_lb=release, issue_ub=o.delivery_window[1] - issue_to_delivery - transfer_to_customer,
                delivery_lb=delivery_lb, pickup_lb=pickup_lb, ready_lb=ready_lb,
                clean_lb=ready_lb + ready_to_clean, e1_delivery_lb=release + issue_to_delivery,
                e1_delivery_ub=o.delivery_window[1] - transfer_to_customer,
                e1_pickup_ub=min(p.cycle_end - ready_to_clean,
                                 p.vehicle_deadline - p.e1_turnaround_time - ready_to_clean + p.cleaning_duration),
                issue_to_delivery=issue_to_delivery, transfer_to_customer=transfer_to_customer,
                pickup_to_ready=pickup_to_ready, ready_to_clean=ready_to_clean)


def physical_bounds(problem):
    sites = list(problem.network.nodes)
    dist = {(a, b): problem.travel(a, b) for a in sites for b in sites}
    # A shortest-path relaxation can traverse even nodes forbidden to a layer.
    for k in sites:
        for a in sites:
            for b in sites:
                dist[a, b] = min(dist[a, b], dist[a, k] + dist[k, b])
    bounds, by_site, problems, events = {}, {}, [], []
    for o in problem.orders:
        candidates = problem.satellites if problem.free_assignment else (o.satellite,)
        options = {s: _via(problem, dist, o, s) for s in candidates}
        if problem.free_assignment:
            by_site[o.id] = options
        # Arc pruning, reuse links and mandatory stock intervals must be safe
        # for every choice. The MILP also enforces the chosen site's offsets.
        bounds[o.id] = {key: (max if key.endswith('_ub') else min)(b[key] for b in options.values())
                        for key in next(iter(options.values()))}
        if all(b['delivery_lb'] > o.delivery_window[1] or b['pickup_lb'] > o.pickup_window[1]
               or b['clean_lb'] > problem.operating_policy.cycle_end for b in options.values()):
            problems.append(dict(code='INDIVIDUAL_TIME_INFEASIBLE', order=o.id))
        w, v = problem.task(o.id, 'd')[1:]
        f = problem.fleet
        if w > min(f.e1_weight_cap, f.e2_weight_cap)+1e-7 or v > min(f.e1_volume_cap, f.e2_volume_cap)+1e-7:
            problems.append(dict(code='INDIVIDUAL_CAPACITY_INFEASIBLE', order=o.id))
        issue_ub, clean_lb = bounds[o.id]['issue_ub'], bounds[o.id]['clean_lb']
        if issue_ub < clean_lb:
            events.extend(((issue_ub, o.count), (clean_lb, -o.count)))
    now = peak = 0
    for _, delta in sorted(events):
        now += delta
        peak = max(peak, now)
    result = dict(orders=bounds, pool_lower_bound=max(peak, max(o.count for o in problem.orders)), infeasibility=problems)
    if problem.free_assignment:
        result['by_site'] = by_site
    return result
