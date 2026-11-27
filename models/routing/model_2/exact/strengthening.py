"""Valid occupied-time bounds for the single-batch delivery model."""


def _local_travel_terms(problem, route, check_budget):
    arcs, nodes, base = route['x'], route['nodes'], route['base']
    if route['global_internal_arcs']:
        # A shared internal arc is charged by the echelon-wide row below.
        local = ((edge, arcs[edge]) for i in range(len(nodes))
                 for edge in ((-1, i), (i, -2)) if edge in arcs)
    else:
        local = arcs.items()
    for index, ((left, right), arc) in enumerate(local):
        if index % 64 == 0:
            check_budget()
        origin = base if left == -1 else nodes[left]['site']
        target = base if right == -2 else nodes[right]['site']
        yield problem.travel(origin, target) * arc


def add_work_time_bounds(parameters, variables, check_budget):
    """Sum timed activity along each complete route to bound its paid duration."""
    problem, policy = parameters.problem, parameters.policy
    profile = getattr(problem, 'cost_profile', None)
    if problem.model_number != 2 or profile is None:
        return {}

    import gurobipy as gp

    bounds = {}
    for layer, routes in variables.routes.items():
        if not routes or not profile.rates[layer + '_work_cost_per_minute']:
            continue
        unload = policy.depot_return_unload_time if layer == 'e1' else policy.e2_return_unload_time
        shared_arcs = variables.global_arcs if layer == 'e2' else {}
        remaining_times = []
        for route in routes:
            check_budget()
            service = gp.quicksum(node['service'] * route['visit'][i]
                                  for i, node in enumerate(route['nodes']))
            minimum = gp.quicksum(_local_travel_terms(problem, route, check_budget))
            minimum += service + unload * route['used']
            duration = route['end'] - route['start']
            variables.model.addConstr(duration >= minimum, name=f"{route['label']}_min_duration")
            if shared_arcs:
                remaining_times.append(duration - minimum)

            # Every enabled M2 trip serves a delivery. E1 departures have a fixed batch time.
            variables.model.addConstr(route['has_delivery'] == route['used'],
                                      name=f"{route['label']}_delivery_activation")
            if layer == 'e1':
                departure = route['batch'].start + policy.e1_load_time
                variables.model.addConstr(route['start'] == departure * route['used'],
                                          name=f"{route['label']}_scheduled_departure")
        bounds[layer] = len(routes)
        if shared_arcs:
            internal = gp.LinExpr()
            for index, ((left, right), arc) in enumerate(shared_arcs.items()):
                if index % 64 == 0:
                    check_budget()
                origin = problem.order_map[left[0]].customer
                target = problem.order_map[right[0]].customer
                internal.addTerms(problem.travel(origin, target), arc)
            variables.model.addConstr(gp.quicksum(remaining_times) >= internal, name='e2_shared_travel_time')
            bounds['e2_shared_arcs'] = len(shared_arcs)
    return bounds
