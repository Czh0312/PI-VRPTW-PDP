"""Valid inequalities and symmetry breaking for the arc-based MILP."""

from collections import Counter, defaultdict

from .linear import Expr


def _box_visit_bound(model, quantity, pool, pool_sizes, visits):
    """Add the lower convex envelope of ceil(quantity / pool_size)."""
    hull = []
    for size in pool_sizes:
        trips = (quantity + size - 1) // size
        while len(hull) >= 2:
            left, middle = hull[-2:]
            if (middle[1] - left[1]) * (size - middle[0]) < (trips - middle[1]) * (middle[0] - left[0]):
                break
            hull.pop()
        hull.append((size, trips))
    if len(hull) == 1:
        model.ge(visits, hull[0][1])
    for (a, k), (b, l) in zip(hull, hull[1:]):
        model.ge((b - a) * visits + (k - l) * pool, (b - a) * k + (k - l) * a)


def _reuse_orders(model, group, links, prefix, local_coverage=None):
    """Share cumulative action counts without relaxing the per-position order cuts."""
    if not links:
        return
    cache = {}

    def cumulative(action):
        if action not in cache:
            totals = [Expr()]
            for i, route in enumerate(group):
                total = totals[-1] + route['order_assignments'][action]
                # The final prefix equals the action's coverage at this base.
                if prefix and i == len(group)-1:
                    total = Expr(constant=1.) if local_coverage is None else local_coverage[action[0]]
                elif prefix and i:
                    y = model.var(f'prefix_{route["label"]}_{action}', 0, 1, False)
                    model.eq(y, total)
                    total = y
                totals.append(total)
            cache[action] = totals
        return cache[action]

    for (a, b), link in links.items():
        model.budget()
        collected, issued = cumulative((a, 'p')), cumulative((b, 'd'))
        # Cross-warehouse reuse orders E1 trips, not unrelated van fleets.
        limit = 1 if local_coverage is None else 2 - local_coverage[a]
        for i in range(len(group)):
            model.le(issued[i+1] - collected[i] + link, limit)


def _add_e2_reuse_conflicts(model, routes, bounds, outgoing, incoming):
    """A box's reuse window can prevent two actions from sharing a trip."""
    orders = [oid for oid, kind in routes[0]['assignments'] if kind == 'd']
    conflicts = []
    for oid in orders:
        for other in orders:
            if other == oid:
                continue
            # The truck unloads all its empties only after the last pickup.
            clean_after = bounds[other]['ready_lb'] + bounds[oid]['ready_to_clean']
            late_reuses = [link for successor, link in outgoing[oid]
                           if clean_after > bounds[successor]['issue_ub']]
            if late_reuses:
                conflicts.append(((oid, 'p'), (other, 'p'), sum(late_reuses)))

            # All full boxes must be at the satellite before the truck prepares.
            unload_by = bounds[other]['e1_delivery_ub']
            early_reuses = [link for predecessor, link in incoming[oid]
                            if bounds[predecessor]['clean_lb'] + bounds[oid]['issue_to_delivery'] > unload_by]
            if early_reuses:
                conflicts.append(((oid, 'd'), (other, 'd'), sum(early_reuses)))
    # Each order has at most one predecessor and successor, so alternatives can be summed.
    for route in routes:
        for a, b, link_sum in conflicts:
            model.le(route['assignments'][a] + route['assignments'][b] + link_sum, 2)


def _add_saturated_pool_cuts(model, problem, e2_groups, pool, physical, outgoing, incoming, issue, clean):
    """When the mandatory intervals occupy the whole pool, no other box can be out."""
    p = problem.operating_policy
    pool_min = physical['pool_lower_bound']
    pool_max = min(problem.total, problem.pool_max)
    if pool_min > pool_max:
        return
    bounds = physical['orders']
    times = sorted({t for b in bounds.values() if b['issue_ub'] < b['clean_lb']
                    for t in (b['issue_ub'], b['clean_lb'] - 1) if p.cycle_start <= t < p.cycle_end})
    issue_after, clean_by = {}, {}
    for t in times:
        occupied = {oid for oid, b in bounds.items() if b['issue_ub'] <= t < b['clean_lb']}
        if len(occupied) != pool_min:
            continue
        for oid, b in bounds.items():
            if oid in occupied:
                continue
            if b['issue_ub'] <= t:
                clean_by.setdefault(oid, t)
            elif b['clean_lb'] > t:
                issue_after[oid] = t + 1
    if not (issue_after or clean_by):
        return

    above_minimum = Expr()
    if pool_max > pool_min:
        above_minimum = model.var('pool_above_mandatory_bound')
        model.ge(pool, pool_min + above_minimum)
        model.le(pool, pool_min + (pool_max - pool_min) * above_minimum)
    for oid, limit in clean_by.items():
        model.le(clean[oid], limit - p.cycle_start + (p.cycle_end - limit) * above_minimum)
        # A chain ending before the saturated interval would leave one box idle there.
        model.ge(sum(link for _, link in outgoing[oid]), 1 - above_minimum)
        for successor, link in outgoing[oid]:
            if limit < issue_after.get(successor, p.cycle_start):
                model.le(link, above_minimum)
    for oid, lower in issue_after.items():
        release = bounds[oid]['issue_lb']
        model.ge(issue[oid], lower - p.cycle_start - max(0, lower - release) * above_minimum)
        model.ge(sum(link for _, link in incoming[oid]), 1 - above_minimum)

    for group in e2_groups:
        _add_pool_trip_conflicts(model, problem, group, bounds, issue_after, clean_by, above_minimum)


def _add_pool_trip_conflicts(model, problem, routes, bounds, issue_after, clean_by, above_minimum):
    actions = routes[0]['assignments']
    conflicts = {}
    for a in actions:
        oid, kind = a
        if (kind == 'p' and oid not in clean_by) or (kind == 'd' and oid not in issue_after):
            continue
        for b in actions:
            if a == b:
                continue
            other, other_kind = b
            other_bounds = bounds[other]
            if kind == 'p':
                earliest = other_bounds['delivery_lb' if other_kind == 'd' else 'pickup_lb']
                clean_after = earliest + other_bounds['pickup_to_ready'] + bounds[oid]['ready_to_clean']
                impossible = clean_after > clean_by[oid]
            else:
                order = problem.order_map[other]
                due = (order.delivery_window if other_kind == 'd' else order.pickup_window)[1]
                unload_by = due - other_bounds['transfer_to_customer']
                impossible = issue_after[oid] + bounds[oid]['issue_to_delivery'] > unload_by
            if impossible:
                conflicts[tuple(sorted((a, b)))] = None
    for a, b in conflicts:
        for route in routes:
            model.le(route['assignments'][a] + route['assignments'][b], 1 + above_minimum)
        # Shared van arcs describe one physical connection, even when several
        # trip slots reference the same dictionary during decoding.
        owners = routes[:1] if routes[0].get('shared_arcs') else routes
        arcs = [route['arcs'][pair] for route in owners for pair in ((a, b), (b, a)) if pair in route['arcs']]
        if arcs:
            model.le(sum(arcs), above_minimum)


def add_route_cuts(model, problem, routes, pool, physical, reuse_links, *, issue, clean,
                   reuse_prefix=False, assignment=None):
    pool_sizes = range(physical['pool_lower_bound'], min(problem.total, problem.pool_max) + 1)
    outgoing, incoming = defaultdict(list), defaultdict(list)
    e2_groups = []
    for (a, b), link in reuse_links.items():
        outgoing[a].append((b, link))
        incoming[b].append((a, link))
    for layer, layer_routes in routes.items():
        groups = defaultdict(list)
        sites = {o.id: o.satellite if layer == 'e1' else o.customer for o in problem.orders}
        for route in layer_routes:
            groups[route['base']].append(route)
        for group in groups.values():
            earlier_vehicle_uses = [Expr() for _ in group[0]['vehicle']]
            entries = defaultdict(dict)
            order_counts = Counter()
            for oid, kind in group[0]['order_assignments']:
                if kind == 'd':
                    order_counts[sites[oid]] += problem.order_map[oid].count
            for route in group:
                model.budget()
                visit_sites = route['visit_sites']
                for visit, first in route['first'].items():
                    entries[visit_sites[visit]].update(first.terms)
                if not route.get('shared_arcs') or route is group[0]:
                    for (a, b), arc in route['arcs'].items():
                        if visit_sites[a] != visit_sites[b]:
                            entries[visit_sites[b]].update(arc.terms)
                for kind in ('d', 'p'):
                    # Full boxes coexist at departure and empties coexist at return.
                    model.le(sum(problem.order_map[a[0]].count*x for a, x in route['assignments'].items()
                                 if a[1] == kind), pool)
                for v, selected in enumerate(route['vehicle'][1:], 1):
                    model.le(selected, earlier_vehicle_uses[v - 1])
                earlier_vehicle_uses = [old + new for old, new in zip(earlier_vehicle_uses, route['vehicle'])]
            delivery_trips = sum(route['has_delivery'] for route in group)
            if layer == 'e1' or not assignment:
                _box_visit_bound(model, sum(order_counts.values()), pool, pool_sizes, delivery_trips)
            if layer == 'e1':
                if assignment:
                    for (_, site), selected in assignment.items():
                        model.ge(Expr(entries[site]), selected)
                else:
                    for site, quantity in order_counts.items():
                        _box_visit_bound(model, quantity, pool, pool_sizes, Expr(entries[site]))
            else:
                e2_groups.append(group)
                base = group[0]['base']
                for site in order_counts:
                    model.ge(Expr(entries[site]), assignment[site, base] if assignment else 1)
                # Only unit orders have at most one predecessor and one successor.
                if not problem.multi_box:
                    _add_e2_reuse_conflicts(model, group, physical['orders'], outgoing, incoming)
                if problem.operating_policy.cleaning_duration > 0:
                    actions = group[0]['assignments']
                    local = {(a,b): link for (a,b), link in reuse_links.items()
                             if (a,'p') in actions and (b,'d') in actions}
                    coverage = ({o.id: assignment[o.customer, base] for o in problem.orders}
                                if assignment else None)
                    _reuse_orders(model, group, local, reuse_prefix, coverage)

    if problem.operating_policy.cleaning_duration > 0:
        _reuse_orders(model, routes['e1'], reuse_links, reuse_prefix)
    if not problem.multi_box:
        _add_saturated_pool_cuts(model, problem, e2_groups, pool, physical, outgoing, incoming, issue, clean)
