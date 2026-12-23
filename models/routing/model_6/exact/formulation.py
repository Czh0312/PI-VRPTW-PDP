"""Arc-based M6 MILP with multi-trip shared fleets and container reuse chains."""
from collections import defaultdict
from math import ceil, fsum, inf
from time import perf_counter

from .linear import LinearModel, Expr
from .strengthening import add_route_cuts
from .mileage import add_mileage_bounds
from models.common.no_batch.bounds import physical_bounds


def _can_group_e1_visits(problem, model):
    """Check whether consolidation can shortcut removed visits at no extra cost or time."""
    satellites = problem.satellites if problem.free_assignment else dict.fromkeys(o.satellite for o in problem.orders)
    if len(satellites) == 1:
        return True
    sites = (problem.depot, *satellites)
    for metric in (problem.distance, problem.travel):
        direct = {(a, b): metric(a, b) for a in sites for b in sites}
        for a in sites:
            model.budget()
            if any(direct[a, c] > direct[a, b] + direct[b, c] for b in sites for c in sites):
                return False
    return True


def _collect_all_ready(model, problem, routes, pickup_times, ready, horizon, assignment):
    """Every satellite visit takes all empties unloaded at or before its start.

    For each local pair a,b, either a is collected before b is available,
    b is collected before a is available, or they use the same truck event.
    Times are integral. Unloading at exactly the pickup tick counts as ready.
    """
    sites = defaultdict(list)
    for order in problem.orders:
        sites[None if assignment else order.satellite].append(order.id)
    for ids in sites.values():
        if len(ids) < 2:
            continue
        slot = {}
        for oid in ids:
            model.budget()
            slot[oid] = model.var(f'pickup_trip_{oid}', 0, len(routes)-1, False)
            model.eq(slot[oid], sum(r*row['order_assignments'][oid, 'p']
                                    for r, row in enumerate(routes) if r))
        for i, a in enumerate(ids):
            for b in ids[i+1:]:
                ab = model.var(f'collect_before_{a}_{b}')
                ba = model.var(f'collect_before_{b}_{a}')
                ta, tb = pickup_times[a, 'p'], pickup_times[b, 'p']
                apart = 0
                ca, cb = problem.order_map[a].customer, problem.order_map[b].customer
                if assignment and ca != cb:
                    # A shared warehouse forces apart=0. Distinct warehouses
                    # can set it to 1 and have independent collection events.
                    apart = model.var(f'apart_{a}_{b}', integer=False)
                    for s in problem.satellites:
                        model.le(apart, 2 - assignment[ca, s] - assignment[cb, s])
                model.le(ab + ba + apart, 1)
                model.conditional_ge(ab, ready[b], ta + 1, horizon + 1)
                model.conditional_ge(ba, ready[a], tb + 1, horizon + 1)
                model.le(tb-ta, horizon * (ab + apart))
                model.le(ta-tb, horizon * (ba + apart))
                separate = (len(routes)-1) * (ab + ba + apart)
                model.le(slot[a]-slot[b], separate)
                model.le(slot[b]-slot[a], separate)


def build_model(problem, *, deadline=None, verbose=False, compact_e2=None, reuse_prefix=None,
                mileage_bounds=None, segment_network=False, paid_routes=True, work_bounds=True,
                free_bounds=None, build_info=None):
    if problem.model_number != 6:
        raise ValueError('M6 entry requires a no-batch instance')
    p, f = problem.operating_policy, problem.fleet
    H, Q = p.cycle_end-p.cycle_start, problem.total
    if any(x is not None and type(x) is not bool for x in (compact_e2, reuse_prefix, mileage_bounds, free_bounds)):
        raise ValueError('M6 formulation switches must be booleans or None')
    if any(type(flag) is not bool for flag in (segment_network, paid_routes, work_bounds)):
        raise ValueError('segment_network, paid_routes and work_bounds must be boolean')
    # Segment columns and the specialized mileage proof rely on unit
    # demands and the original full-day calendar. Keep the general arc MILP.
    if problem.multi_box or p.vehicle_deadline < p.cycle_end:
        segment_network = mileage_bounds = False
    compact_e2 = problem.order_count >= 10 if compact_e2 is None else compact_e2
    reuse_prefix = Q >= 10 if reuse_prefix is None else reuse_prefix
    free = problem.free_assignment
    free_bounds = free if free_bounds is None else free_bounds
    if free_bounds and not free:
        raise ValueError('free_bounds requires free assignment')
    mileage_bounds = (Q >= 50 and not free) if mileage_bounds is None else mileage_bounds
    if free and (mileage_bounds or segment_network):
        raise ValueError('M6 mileage_bounds and segment_network require fixed assignment')
    m = LinearModel(deadline)
    physical = physical_bounds(problem)
    floors = None
    if free_bounds:
        # Finish the inexpensive relaxation before allocating the arc model.
        # A construction timeout still leaves a reproducible lower bound.
        from .free_bounds import bound_info, site_floors
        floors = site_floors(problem, physical, m.budget)
        if floors and build_info is not None:
            build_info['free_bounds'] = bound_info(problem, floors)
    assignment = {}
    if free:
        for customer in dict.fromkeys(o.customer for o in problem.orders):
            for s in problem.satellites:
                assignment[customer, s] = m.var(f'y_{customer}_{s}')
            m.eq(sum(assignment[customer, s] for s in problem.satellites), 1)

    def selected(oid, site):
        return assignment[problem.order_map[oid].customer, site] if free else 1

    def warehouse(action):
        return action[2] if free else problem.order_map[action[0]].satellite

    max_duration = max([p.e1_load_time, p.e2_dispatch_prep_time, p.cleaning_duration,
                        p.e1_turnaround_time, p.e2_turnaround_time, p.depot_return_unload_time,
                        p.e2_return_unload_time]+list(problem._service.values())+[o.service_time for o in problem.orders])
    M = H+max(problem._travel.values())+4*max_duration+1
    nodes = tuple((o.id, k) for o in problem.orders for k in ('d','p'))
    # E1 trucks can visit several warehouses. A van's base already
    # identifies its warehouse. Both layers share one clock per action.
    e1_actions = tuple((i, k, s) for i, k in nodes for s in problem.satellites) if free else nodes
    order_bounds = physical['orders']
    windows = {'e1': {}, 'e2': {}}
    for o in problem.orders:
        b = order_bounds[o.id]
        windows['e1'][o.id, 'd'] = (b['e1_delivery_lb'], b['e1_delivery_ub'])
        windows['e1'][o.id, 'p'] = (b['ready_lb'], b['e1_pickup_ub'])
        windows['e2'][o.id, 'd'] = (b['delivery_lb'], o.delivery_window[1])
        windows['e2'][o.id, 'p'] = (b['pickup_lb'], o.pickup_window[1])
    times = {layer:{a:m.var(f'{layer}_time_{a}', 0, H) for a in nodes} for layer in ('e1','e2')}
    issue = {o.id:m.var('issue_'+o.id, 0, H) for o in problem.orders}
    ready = {o.id:m.var('empty_ready_'+o.id, 0, H) for o in problem.orders}
    clean = {o.id:m.var('clean_'+o.id, 0, H) for o in problem.orders}
    routes = dict(e1=[], e2=[])
    coverage = {layer:{a:[] for a in e1_actions} for layer in routes}
    # Each route arc owns a distinct variable. Assemble each sparse vector once.
    distance_terms = {layer: {} for layer in routes}

    def add_distance(layer, variable, cost):
        if cost:
            index, = variable.terms
            distance_terms[layer][index] = cost

    vehicle_counts = {layer: 0 for layer in routes}
    # Move deliveries to the first delivery visit and collections to the last collection visit.
    # This relaxes intermediate loads and preserves supply and return times. The metric check
    # lets us shortcut any visit left empty by the move.
    grouped_e1_visits = _can_group_e1_visits(problem, m)

    priced_network = (segment_network and (paid_routes or work_bounds)
                      and problem.objective_mode == 'total_cost'
                      and problem.cost_profile.rates['e2_work_cost_per_minute'] > 0)
    full_truck_fits = (priced_network and grouped_e1_visits
                       and all(problem.service(o.satellite) > 0 for o in problem.orders)
                       and fsum(problem.task(o.id, 'd')[1] for o in problem.orders) <= f.e1_weight_cap
                       and Q * f.container_volume <= f.e1_volume_cap)

    def route_group(layer, actions, base, vehicles, trip_cap):
        count = min(2*problem.order_count, len(actions), vehicles*trip_cap)
        cap_w = f.e1_weight_cap if layer == 'e1' else f.e2_weight_cap
        cap_v = f.e1_volume_cap if layer == 'e1' else f.e2_volume_cap
        action_weights = {a: problem.task(*a[:2])[1] for a in actions}
        big_w = 2*cap_w+sum(action_weights.values())+1
        action_volumes = {a: problem.task(*a[:2])[2] for a in actions}
        big_v = 2*cap_v+sum(action_volumes.values())+1
        turn = p.e1_turnaround_time if layer == 'e1' else p.e2_turnaround_time
        prep = p.e1_load_time if layer == 'e1' else p.e2_dispatch_prep_time
        unload = p.depot_return_unload_time if layer == 'e1' else p.e2_return_unload_time
        grouped = layer == 'e1' and grouped_e1_visits
        visit_actions = defaultdict(list)
        for a in actions:
            visit = (warehouse(a), a[1]) if grouped else a
            visit_actions[visit].append(a)
        visit_sites, visit_durations, visit_windows = {}, {}, {}
        for visit, covered in visit_actions.items():
            order = problem.order_map[covered[0][0]]
            site = warehouse(covered[0]) if layer == 'e1' else order.customer
            visit_sites[visit] = site
            visit_durations[visit] = problem.service(site) if layer == 'e1' else order.service_time
            visit_windows[visit] = (min(windows[layer][a[:2]][0] for a in covered),
                                    max(windows[layer][a[:2]][1] for a in covered))
        visits = tuple(visit_actions)

        # A strictly positive visit time rules out directed cycles. Each
        # order is delivered before its empty is collected, so it can
        # contribute at most its full weight and volume on any leg.
        implicit_load = grouped and full_truck_fits

        def load_variables(label):
            if implicit_load:
                return None, None, None
            rank = {a: m.var(f'rank_{label}_{a}', 1, len(visits)) for a in visits}
            weight = {a: m.var(f'weight_{label}_{a}', 0, cap_w, False) for a in visits}
            volume = {a: m.var(f'volume_{label}_{a}', 0, cap_v, False) for a in visits}
            return rank, weight, volume

        if not grouped:
            shared_load = load_variables(f'{layer}_{base}')
        group = []
        visit_order = {a: i for i, a in enumerate(visits)}
        arc_times = {}
        predecessors, successors = defaultdict(list), defaultdict(list)
        for a in visits:
            m.budget()
            lower_a, upper_a = visit_windows[a]
            for b in visits:
                # E1 may return with empties, but never deliver after starting collection.
                if a == b or (layer == 'e1' and a[1] == 'p' and b[1] == 'd'):
                    continue
                lower_b, upper_b = visit_windows[b]
                same_operation = layer == 'e1' and a[1] == b[1] and visit_sites[a] == visit_sites[b]
                if same_operation and (visit_order[a] > visit_order[b] or lower_b > upper_a):
                    continue
                advance = 0 if same_operation else visit_durations[a] + problem.travel(visit_sites[a], visit_sites[b])
                if lower_a + advance > upper_b:
                    continue
                if layer == 'e2' and a[0] == b[0] and a[1] == 'p':
                    o = problem.order_map[a[0]]
                    if advance + o.service_time + o.min_use_time > 0:
                        continue
                forward_m = upper_a + advance - lower_b
                reverse_m = upper_b - lower_a if same_operation else 0
                arc_times[a, b] = (advance, forward_m, reverse_m, same_operation)
                successors[a].append(b)
                predecessors[b].append(a)
        shared = layer == 'e2' and compact_e2
        if shared:
            # A customer action occurs once, hence has just one physical
            # predecessor and successor over the entire satellite fleet.
            common_arcs = {pair: m.var(f'arc_e2_{base}_{pair}') for pair in arc_times}
            slot = {a: m.var(f'slot_e2_{base}_{a}', 0, count-1, False) for a in visits}
        for r in range(count):
            m.budget()
            label = f'{layer}_{base}_{r}'
            used = m.var('used_'+label)
            has_delivery = m.var('delivery_'+label)
            start, depart, end = (m.var(key+'_'+label, 0, H) for key in ('load','depart','end'))
            assigned = {a:m.var(f'z_{label}_{a}') for a in actions}
            vehicle = [m.var(f'vehicle_{label}_{v}') for v in range(vehicles)]
            first = {a:m.var(f'first_{label}_{a}') for a in visits}
            last = {a:m.var(f'last_{label}_{a}') for a in visits}
            arcs = common_arcs if shared else {(a, b): m.var(f'arc_{label}_{a}_{b}') for a, b in arc_times}
            if grouped:
                rank, weight, volume = load_variables(label)
                served, visit_times, visit_weights, visit_volumes = {}, {}, {}, {}
                for visit, covered in visit_actions.items():
                    active = m.var(f'served_{label}_{visit}')
                    lower, upper = visit_windows[visit]
                    lower = max(0, lower - p.cycle_start)
                    upper = min(H, upper - p.cycle_start)
                    # Empty order windows are proved infeasible by the order constraints below.
                    if lower > upper:
                        lower, upper = 0, H
                    visit_time = m.var(f'time_{label}_{visit}', lower, upper)
                    m.le(active, has_delivery if visit[1] == 'd' else used)
                    m.le(active, sum(assigned[a] for a in covered))
                    for a in covered:
                        m.le(assigned[a], active)
                        m.conditional_eq(assigned[a], times[layer][a[:2]], visit_time, M)
                    served[visit], visit_times[visit] = active, visit_time
                    if not implicit_load:
                        visit_weights[visit] = sum(action_weights[a] * assigned[a] for a in covered)
                        visit_volumes[visit] = sum(action_volumes[a] * assigned[a] for a in covered)
            else:
                rank, weight, volume = shared_load
                served, visit_weights = assigned, action_weights
                visit_times = {a: times[layer][a[:2]] for a in visits}
                visit_volumes = action_volumes
            m.eq(sum(vehicle), used)
            m.eq(sum(first.values()), used); m.eq(sum(last.values()), used)
            m.ge(start, H*(1-used)); m.ge(end, H*(1-used))
            m.eq(depart, start+prep*has_delivery)
            m.le(end, H-(turn + p.cycle_end - p.vehicle_deadline)*used)
            m.le(has_delivery, sum(z for a, z in served.items() if a[1] == 'd'))
            m.le(has_delivery, used)
            initial_w = sum(action_weights[a]*z for a,z in assigned.items() if a[1]=='d')
            initial_v = sum(action_volumes[a]*z for a,z in assigned.items() if a[1]=='d')
            if shared:
                # All first-stop load rows of one trip use the same two sums.
                load_w = m.var('init_w_'+label, 0, cap_w, False)
                load_v = m.var('init_v_'+label, 0, cap_v, False)
                m.eq(load_w, initial_w)
                m.eq(load_v, initial_v)
                initial_w, initial_v = load_w, load_v
            m.le(initial_w, cap_w * has_delivery)
            m.le(initial_v, cap_v * has_delivery)
            for a,z in assigned.items():
                key = (*a, base) if free and layer == 'e2' else a
                coverage[layer][key].append(z)
                m.le(z, used)
                o = problem.order_map[a[0]]
                if a[1] == 'd':
                    m.le(z, has_delivery)
                    if layer == 'e1':
                        m.conditional_eq(z, issue[o.id], start, M)
                    else:
                        m.conditional_ge(z, start, times['e1'][a]+problem.service(base), M)
                elif layer == 'e1':
                    m.conditional_eq(z, clean[o.id], end+p.cleaning_duration, M)
                else:
                    m.conditional_eq(z, ready[o.id], end, M)
            for a, z in served.items():
                if shared:
                    m.le(first[a], z)
                    m.le(last[a], z)
                else:
                    m.eq(first[a] + sum(arcs[b, a] for b in predecessors[a]), z)
                    m.eq(last[a] + sum(arcs[a, b] for b in successors[a]), z)
                site, t = visit_sites[a], visit_times[a]
                m.conditional_ge(first[a], t, depart + problem.travel(base, site), M)
                m.conditional_ge(last[a], end, t + visit_durations[a] + problem.travel(site, base) + unload, M)
                if not implicit_load:
                    sign = -1 if a[1] == 'd' else 1
                    m.conditional_eq(first[a], weight[a], initial_w + sign * visit_weights[a], big_w)
                    m.conditional_eq(first[a], volume[a], initial_v + sign * visit_volumes[a], big_v)
                add_distance(layer, first[a], problem.distance(base, site))
                add_distance(layer, last[a], problem.distance(site, base))
            for (a,b), x in (() if shared and r else arcs.items()):
                if shared:
                    m.conditional_eq(x, slot[b], slot[a], count-1)
                if not implicit_load:
                    m.conditional_ge(x, rank[b], rank[a]+1, len(visits)+1)
                advance, forward_m, reverse_m, same_operation = arc_times[a, b]
                # A nonpositive M means the time windows already enforce this direction.
                if forward_m > 0:
                    m.conditional_ge(x, visit_times[b], visit_times[a] + advance, forward_m)
                if reverse_m > 0:
                    m.conditional_ge(x, visit_times[a], visit_times[b], reverse_m)
                if not implicit_load:
                    sign = -1 if b[1]=='d' else 1
                    m.conditional_eq(x, weight[b], weight[a] + sign * visit_weights[b], big_w)
                    m.conditional_eq(x, volume[b], volume[a] + sign * visit_volumes[b], big_v)
                if not same_operation:
                    add_distance(layer, x, problem.distance(visit_sites[a], visit_sites[b]))
            order_assignments = assigned
            if free and layer == 'e1':
                order_assignments = {(i, k): sum(assigned[i, k, s] for s in problem.satellites)
                                     for i, k in nodes}
            route = dict(label=label, base=base, used=used, has_delivery=has_delivery,
                         start=start, departure=depart, end=end,
                         order_assignments=order_assignments,
                         assignments=assigned, first=first, last=last, arcs=arcs, vehicle=vehicle,
                         visit_actions=visit_actions, visit_sites=visit_sites, shared_arcs=shared)
            routes[layer].append(route); group.append(route)
        if shared:
            for a in visits:
                target = selected(a[0], base)
                m.eq(slot[a], sum(i * row['assignments'][a] for i, row in enumerate(group)))
                m.eq(sum(row['first'][a] for row in group)
                     + sum(common_arcs[b,a] for b in predecessors[a]), target)
                m.eq(sum(row['last'][a] for row in group)
                     + sum(common_arcs[a,b] for b in successors[a]), target)
        # Every outbound item is aboard at departure. Round the two aggregate
        # capacity inequalities on integer trips, independently for each base.
        # The E1 fleet always serves Q boxes. A free E2 base can be idle.
        deliveries = [a for a in (nodes if layer == 'e1' else actions) if a[1] == 'd']
        need = 0
        for load, capacity in ((fsum(problem.task(*a)[1] for a in deliveries), cap_w),
                               (fsum(problem.task(*a)[2] for a in deliveries), cap_v)):
            if capacity > 0:
                need = max(need, ceil((load - 1e-7 * len(deliveries)) / capacity))
        if need > 1 and not (free and layer == 'e2'):
            m.ge(sum(r['has_delivery'] for r in group), need)
        for before, after in zip(group, group[1:]):
            m.ge(before['used'], after['used'])
            m.le(before['start'], after['start'])
        for v in range(vehicles):
            uses = [r['vehicle'][v] for r in group]
            m.le(sum(uses), trip_cap)
            if group and problem.cost_profile.rates[f'{layer}_vehicle_cost_per_cycle']:
                active = m.var(f'active_{layer}_{base}_{v}')
                m.le(active, sum(uses))
                m.le(sum(uses), trip_cap*active)
                vehicle_counts[layer] += active
            for i, a in enumerate(group):
                for b in group[i+1:]:
                    m.ge(b['start'], a['end']+turn-M*(2-a['vehicle'][v]-b['vehicle'][v]))
        if group:
            m.eq(group[0]['vehicle'][0],group[0]['used'])

    route_group('e1', e1_actions, problem.depot, f.e1_count, problem.e1_max_trips)
    for s in problem.satellites:
        actions = nodes if free else tuple(a for a in nodes if problem.order_map[a[0]].satellite == s)
        if actions:
            route_group('e2', actions, s, f.e2_per_sat_count, p.e2_max_trips_per_vehicle)
    for layer in routes:
        for a, zs in coverage[layer].items():
            m.eq(sum(zs), selected(a[0], warehouse(a)))
    for o in problem.orders:
        bounds = order_bounds[o.id]
        # Separate inequalities preserve an infeasibility certificate for an empty window.
        for layer, layer_times in times.items():
            for kind in ('d', 'p'):
                action = o.id, kind
                lo, hi = windows[layer][action]
                m.ge(layer_times[action], lo - p.cycle_start)
                m.le(layer_times[action], hi - p.cycle_start)
        m.ge(issue[o.id], bounds['issue_lb'] - p.cycle_start)
        m.le(issue[o.id], bounds['issue_ub'] - p.cycle_start)
        m.ge(clean[o.id],bounds['clean_lb']-p.cycle_start)
        m.ge(ready[o.id],bounds['ready_lb']-p.cycle_start)
        def offset(name):
            if not free:
                return bounds[name]
            return sum(selected(o.id, s) * b[name] for s, b in physical['by_site'][o.id].items())

        m.ge(times['e1'][o.id, 'd'], issue[o.id] + offset('issue_to_delivery'))
        m.ge(times['e2'][o.id, 'd'], times['e1'][o.id, 'd'] + offset('transfer_to_customer'))
        m.ge(times['e2'][o.id,'p'], times['e2'][o.id,'d']+o.service_time+o.min_use_time)
        m.ge(ready[o.id], times['e2'][o.id, 'p'] + offset('pickup_to_ready'))
        m.ge(times['e1'][o.id,'p'], ready[o.id])
        m.ge(clean[o.id], times['e1'][o.id, 'p'] + offset('ready_to_clean'))
    # Coverage chooses a single pickup for each whole order. The per-order
    # release constraint above and the route loads suffice for partial pickup.
    if not problem.partial_collection:
        _collect_all_ready(m, problem, routes['e1'], times['e1'], ready, H, assignment)
    links = {(a.id,b.id):m.var(f'reuse_{a.id}_{b.id}') for a in problem.orders for b in problem.orders
             if a.id != b.id and physical['orders'][a.id]['clean_lb']<=physical['orders'][b.id]['issue_ub']}
    # One binary arc orders the two trips in time. Integer flow counts
    # interchangeable washed boxes, never extra customer visits. A donor
    # may supply several later orders, and one order may have several donors.
    reuse = {}
    for (a, b), active in links.items():
        capacity = min(problem.order_map[a].count, problem.order_map[b].count)
        units = active
        if capacity > 1:
            units = m.var(f'washed_units_{a}_{b}', 0, capacity)
            m.le(units, capacity*active)
            m.ge(units, active)
        reuse[a, b] = units
    chain_rank = {o.id:m.var('chain_rank_'+o.id, 1, problem.order_count) for o in problem.orders}
    for o in problem.orders:
        m.le(sum(x for (a,b),x in reuse.items() if a == o.id), o.count)
        m.le(sum(x for (a,b),x in reuse.items() if b == o.id), o.count)
    for (a,b),x in links.items():
        m.conditional_ge(x, issue[b], clean[a], M)
        m.conditional_ge(x, chain_rank[b], chain_rank[a]+1, Q+1)
    pool = m.var('container_pool', 0, min(Q, problem.pool_max))
    m.eq(pool, Q-sum(reuse.values()))
    m.ge(pool,physical['pool_lower_bound'])
    add_route_cuts(m, problem, routes, pool, physical, links, issue=issue, clean=clean,
                   reuse_prefix=reuse_prefix, assignment=assignment)
    distances = {layer: Expr(terms) for layer, terms in distance_terms.items()}
    limits = None
    joint_limits = None
    if floors:
        from .free_bounds import add_free_bounds
        joint_limits = add_free_bounds(m, problem, assignment, distances, pool, floors)
    if mileage_bounds:
        limits = add_mileage_bounds(m, problem, pool, distances, physical['pool_lower_bound'])
    profile = problem.cost_profile
    parts = profile.period_components(
        distances=distances,
        working_minutes={layer: sum(r['end']-r['start'] for r in group)*p.minutes(1)
                         for layer, group in routes.items()},
        vehicles=vehicle_counts, trips={layer: sum(r['used'] for r in group) for layer, group in routes.items()},
        pool=pool, issued=Q, returned=Q)
    transport_cost = sum(parts[layer+'_distance'] for layer in routes)
    if problem.transport_budget is not None:
        m.le(transport_cost, problem.transport_budget)
    if limits is not None and problem.objective_mode == 'total_cost':
        # This is the same bill, with its lower bound respecting the tradeoff
        # between holding more boxes and paying for additional truck trips.
        bill = m.var('truck_and_pool_cost', limits['truck_and_pool'], inf, False)
        m.eq(bill, parts.pop('container_pool') + parts.pop('e1_distance'))
        parts['truck_and_pool'] = bill
    m.objective = problem.objective(transport_cost, pool, sum(parts.values()))
    if joint_limits and problem.objective_mode != 'min_pool':
        # Expose the global floor even before the root relaxation finishes.
        bill = m.var('free_objective', joint_limits[problem.objective_mode], inf, False)
        m.eq(bill, m.objective)
        m.objective = bill
    ctx = dict(routes=routes, assignment=assignment, times=times, issue=issue, clean=clean, pool=pool,
               links=links, reuse_units=reuse, transport_cost=transport_cost, problem=problem, physical_bounds=physical,
               grouped_e1_visits=grouped_e1_visits, compact_e2=compact_e2, reuse_prefix=reuse_prefix,
               mileage_bounds=limits, free_bounds=joint_limits, implicit_e1_load=full_truck_fits)
    if segment_network:
        from .segments import add_segments
        start = perf_counter()
        allowance = 3.5 if priced_network else 2.
        fraction = .18 if priced_network else .12
        budget = allowance if deadline is None else min(allowance, max(0., deadline-start) * fraction)
        add_segments(m, ctx, start + budget, paid_routes=paid_routes, work_bounds=work_bounds)
        ctx['segment_seconds'] = perf_counter() - start
    return m, ctx
