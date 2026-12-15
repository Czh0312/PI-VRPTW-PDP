"""Whole-window cost and crossing cuts in both stock bands of M5.

These coefficients relax vehicle identity, payload and some timing links.
Only the original model decides which orders, trips and batches are used.
"""
from typing import NamedTuple

import numpy as np

from models.common.gurobi_disjunction import check_deadline
from .return_windows import service_window
from .van_chains import _cover_costs


def _minimum_clean(problem, order):
    o = service_window(problem, order)
    site = o.satellite
    p = problem.operating_policy
    ready = max(o.pickup_window[0], o.delivery_window[0]+o.service_time+o.min_use_time)
    return (ready + o.service_time + problem.travel_bounds['inward'][site][o.customer]
            + p.e2_return_unload_time + problem.service(site)
            + problem.travel_bounds['outward'][site][problem.depot]
            + p.depot_return_unload_time + p.cleaning_duration)


def _single_pickups(problem, model, groups, slack, g, ids, following, orders,
                    first, degree, x, inbound, outbound, active, advance=None, delayed=None):
    """Identify a first pickup that can account for both sides of a crossing."""
    import gurobipy as gp

    if not following or slack[g+1] <= 0:
        return {}
    forced = slack[g] == 0 and slack[g+1] == 1
    if not forced and (advance is None or delayed is None):
        return {}
    if forced:
        # A full wave has no spare box for the later delivery until at
        # least one of its boxes is clean. Equality at the deadline is OK.
        site = orders[ids[0]].satellite
        p = problem.operating_policy
        travel = problem.travel_bounds['outward']
        lead = (p.e1_load_time + travel[problem.depot][site] + problem.service(site)
                + p.e2_dispatch_prep_time)
        clean = min(_minimum_clean(problem, o) for o in groups[g])

    single = {}
    for i in ids:
        o = orders[i]
        if o.count != 1:
            continue
        if forced and clean+lead+travel[site][o.customer] > o.pickup_window[1]:
            continue
        z = single[i] = model.addVar()
        model.addConstr(z <= first[i])
        model.addConstr(z <= outbound[i])
        model.addConstr(z <= degree[i]-active)
        if g+2 < len(groups):
            model.addConstr(z <= gp.quicksum(x[i, j] for j in following))

    solo = gp.quicksum(single.values())
    incoming = gp.quicksum(inbound[j] for j in following)
    if forced:
        # No earlier delivery or still-outstanding older pickup can
        # coexist with the full wave. One pickup is all that fits next.
        model.addConstr(solo == incoming)
        for j in following:
            model.addConstr(inbound[j] <= gp.quicksum(x[i, j] for i in single))
    else:
        # On a trip counted twice, an earlier delivery uses advance[g].
        # Otherwise two or more pickups use at least two delayed boxes.
        # Only a sole one-box pickup here can justify both counts with one.
        outgoing = gp.quicksum(outbound[i] for i in ids)
        model.addConstr(solo <= incoming)
        model.addConstr(incoming+outgoing <= advance[g]+delayed[g+1]+solo)
    return single


def _group_minimum(values, rows, index):
    out = values[rows]
    np.minimum.at(out, index, values)
    return out


def _timed_labels(problem, items, deadline, legs=None):
    """Keep optimistic clocks for short, intermediate and longer prefixes.

    The state records served tasks, final task and one cost class. Inside a
    class take componentwise minima for distance, finish and pickup readiness.
    Merging can admit extra continuations but never removes a real prefix.
    """
    n = len(items)
    if not 1 <= n <= (8 if legs is not None else 7):
        raise ValueError('unexpected number of orders for wave pricing')
    site = items[0].satellite
    bits = 1 << np.arange(n)
    low = np.array([o.delivery_window[0] for o in items])
    high = np.array([min(o.delivery_window[1], o.pickup_window[1]-o.service_time-o.min_use_time)
                     for o in items])
    until = np.array([o.pickup_window[1] for o in items])
    service = np.array([o.service_time for o in items])
    wait = np.array([o.min_use_time for o in items])
    ready = np.maximum([o.pickup_window[0] for o in items], low+service+wait)[None, :]
    nodes = [o.customer for o in items]
    distance = np.array([[problem.distance(a, b) if i != j else 0.
                          for j, b in enumerate(nodes)] for i, a in enumerate(nodes)])
    travel = np.array([[problem.travel(a, b) if i != j else 0
                        for j, b in enumerate(nodes)] for i, a in enumerate(nodes)])
    if legs is None:
        access = np.array([problem.distance(site, node) for node in nodes])
        back = np.array([problem.distance(node, site) for node in nodes])
    else:
        access, back = legs
    paid = np.full((1 << (2*n), 2*n), np.inf)
    free = paid.copy()
    mask = tail = finish = np.array([0])
    entered = internal = np.zeros(1)
    margin = max(1e-6, .25*float(back.mean()))
    bands = 2 if n == 8 else 3
    lookup = np.empty(bands*paid.size, dtype=np.intp)
    for depth in range(2*n):
        check_deadline(deadline)
        taken = mask >> n
        send = ((mask | taken)[:, None] & bits) == 0
        take = (taken[:, None] & bits) == 0
        if depth:
            arrival = finish[:, None]+travel[tail]
            send &= arrival <= high
            take &= (arrival <= until) & (ready <= until)
        row, task = np.nonzero(np.concatenate((send, take), axis=1))
        if not len(row):
            break
        i = task % n
        start = np.where(task < n, low[i], ready[row, i])
        if depth:
            start = np.maximum(start, arrival[row, i])
        end = start+service[i]
        served = mask[row] | (1 << task)
        km = internal[row]+distance[tail[row], i] if depth else np.zeros(len(row))
        cost = entered[row]+distance[tail[row], i] if depth else access[i]
        np.minimum.at(paid, (served, task), cost)
        np.minimum.at(free, (served, task), km)
        if depth == 2*n-1:
            break

        # The tolerance only decides how to merge labels, never feasibility.
        key = bands*(served*(2*n)+task)
        key += cost > paid[served, task]+1e-6
        if bands == 3:
            key += cost > paid[served, task]+margin
        indices = np.arange(len(key))
        lookup[key] = indices
        rows = np.flatnonzero(lookup[key] == indices)
        lookup[key[rows]] = np.arange(len(rows))
        index = lookup[key]
        mask, tail = served[rows], i[rows]
        entered = _group_minimum(cost, rows, index)
        internal = _group_minimum(km, rows, index)
        finish = _group_minimum(end, rows, index)
        clocks = ready[row]
        d = np.flatnonzero(task < n)
        clocks[d, i[d]] = np.maximum(clocks[d, i[d]], end[d]+wait[i[d]])
        ready = _group_minimum(clocks, rows, index)
    return paid, free, access, back


def _outer_row(problem, model, orders, ids, degree, x, boundary, active, deadline):
    """Price one large terminal neighborhood with a single inequality."""
    import gurobipy as gp

    site = orders[ids[0]].satellite
    node = {i: orders[i].customer for i in ids}
    dist = problem.distance
    outer = sorted(ids, key=lambda i: dist(site, node[i]))[-8:]
    rest = [i for i in ids if i not in outer]

    # The same leg coefficients are used on both sides. A local
    # entry may come from another customer or from the satellite.
    def rate(a, b, others):
        leg = dist(a, b)
        return .5*(leg+min(leg, min(others, default=leg)))

    access = np.array([rate(site, node[i], (dist(node[j], node[i]) for j in rest))
                       for i in outer])
    back = np.array([rate(node[i], site, (dist(node[i], node[j]) for j in rest))
                     for i in outer])
    items = [orders[i] for i in outer]
    paid, free, _, _ = _timed_labels(problem, items, deadline, (access, back))
    if not boundary.first_window:
        # A piece starting on an exempt incoming arc can only collect.
        stride = 1 << len(outer)
        paid[::stride] = free[::stride]
    table = (paid+np.tile(back, 2)).min(axis=1)
    base = float(_cover_costs(table, len(outer), deadline)[-1])
    # Start with both legs per visit, then replace each internal pair of
    # legs by the actual arc. No leaving arc crosses beyond the last wave.
    price = gp.quicksum((access[k]+back[k])*degree[i]-access[k]*boundary.pickup_only[i]
                        for k, i in enumerate(outer))
    price += gp.quicksum((dist(node[i], node[j])-back[k]-access[h])*x[i, j]
                         for k, i in enumerate(outer) for h, j in enumerate(outer) if i != j)
    model.addConstr(price >= base*active)


class _EndFees(NamedTuple):
    enter: np.ndarray
    leave: np.ndarray


def _first_pickup_cost(fees):
    """Minimum entry charge for each pickup subset and possible final task."""
    n = len(fees)
    masks = np.arange(1 << n)[:, None]
    # A singleton must start at its last pickup. Otherwise the first
    # customer is among the other pickups, even for repeated addresses.
    bits = 1 << np.arange(n)
    others = masks & ~bits
    heads = np.where(others == 0, masks, others)
    values = np.where((heads[:, :, None] & bits) != 0, fees, np.inf)
    return np.tile(values.min(axis=2), (1, 2))


def _cross_prices(problem, orders, rank, g, items):
    """Cheapest directed hop to another wave on the indicated side."""
    before = [orders[i].customer for i in rank if rank[i] < g]
    after = [orders[i].customer for i in rank if rank[i] > g]
    d = problem.distance
    entry = [min((d(j, o.customer) for j in before), default=0.) for o in items]
    exit_ = [min((d(o.customer, j) for j in after), default=0.) for o in items]
    return _EndFees(np.asarray(entry), np.asarray(exit_))


def _supports(problem, items, boundary, one_return, deadline, crossing=None):
    """Reprice open ends, then lift the cost of a forced one-box pickup."""
    paid, free, access, back = _timed_labels(problem, items, deadline)
    n = len(items)
    masks = np.arange(len(paid))
    pickup = masks % (1 << n) == 0
    delivery = masks < 1 << n
    radius = float(back.mean())
    fees = (0., -.5*radius, .5*radius, radius) if radius else (0.,)
    both = np.tile(back, 2)
    if one_return:
        blocks = ((1 << np.arange(n, 2*n))[:, None]+np.arange(1 << n)).ravel()
    if crossing is not None:
        fees += tuple(_EndFees(r*crossing.enter, r*crossing.leave) for r in (.25, .5, .75))
    for fee in fees:
        start = paid.copy()
        finish = np.broadcast_to(both, paid.shape).copy()
        if not boundary.first_window:
            offset = _first_pickup_cost(fee.enter) if isinstance(fee, _EndFees) else fee
            start[pickup] = np.minimum(paid[pickup], free[pickup]+offset)
        if not boundary.last_window:
            offset = np.tile(fee.leave, 2) if isinstance(fee, _EndFees) else fee
            finish[delivery] = np.minimum(finish[delivery], offset)
        costs = _cover_costs((start+finish).min(axis=1), n, deadline)
        base = float(costs[-1])
        alone, through = [], []
        if one_return:
            # The exit customer and the sole pickup can be different. Either
            # task of k can be last on a piece containing one pickup.
            best = (start[blocks]+both+costs[-1-blocks, None]).min(axis=0)
            for k in range(n):
                bit = 1 << (k+n)
                through.append(float(min(best[k], best[k+n]))-base)
                # In the loaded crossing case the local piece is just P_k.
                alone.append(float(costs[-1-bit]+access[k]+back[k])-base)
        yield fee, base, through, alone


def add_cover_rows(problem, model, groups, slack, g, orders, ids, rank, degree, x,
                   first, last, inbound, outbound, boundary, active, deadline,
                   *, cache=None, advance=None, delayed=None, low=False):
    """Share local timing and mileage coefficients across stock bands."""
    import gurobipy as gp

    following = [j for j in rank if rank[j] == g+1]
    single = _single_pickups(problem, model, groups, slack, g, ids, following, orders,
                             first, degree, x, inbound, outbound, active, advance, delayed)
    if low and boundary.last_window and 8 <= len(ids) <= 10:
        _outer_row(problem, model, orders, ids, degree, x, boundary, active, deadline)
    if not 4 <= len(ids) <= 7:
        return
    one_return = g+1 < len(slack) and slack[g+1] == 1
    items = [orders[i] for i in ids]
    site = items[0].satellite
    km = gp.quicksum(problem.distance(site, o.customer)*(first[i]+inbound[i])
                     + problem.distance(o.customer, site)*(last[i]+outbound[i])
                     for i, o in zip(ids, items))
    km += gp.quicksum(problem.distance(orders[i].customer, orders[j].customer)*x[i, j]
                      for i in ids for j in ids if i != j)
    open_ends = gp.quicksum(boundary.pickup_only[i]+boundary.delivery_only[i] for i in ids)
    # Use a single distance column in all supporting inequalities.
    price = model.addVar()
    model.addConstr(price == km)
    # Store coefficients only. Each band has its own Gurobi expressions.
    if cache is None:
        cache = {}
    key = ('wave_prices', tuple(o.id for o in items), boundary.first_window, boundary.last_window)
    if key not in cache or (low and not isinstance(cache[key][-1][0], _EndFees)):
        crossing = _cross_prices(problem, orders, rank, g, items) if low else None
        cache[key] = list(_supports(problem, items, boundary, not boundary.last_window,
                                    deadline, crossing))
    for fee, base, through, alone in cache[key]:
        if isinstance(fee, _EndFees):
            if not low:
                continue
            charge = gp.quicksum(fee.enter[k]*boundary.pickup_only[i]
                                 + fee.leave[k]*boundary.delivery_only[i]
                                 for k, i in enumerate(ids))
        else:
            charge = fee*open_ends
        rhs = base*active
        if one_return:
            rhs += gp.quicksum(through[k]*outbound[i]
                               + (alone[k]-through[k])*single.get(i, 0.)
                               for k, i in enumerate(ids))
        model.addConstr(price+charge >= rhs)
