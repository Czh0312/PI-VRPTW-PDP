"""Necessary time inequalities on the continuous M5 van projection.

Each subset contains both tasks of each selected order. A piece is a maximal
uninterrupted run of these tasks on one trip. Times are original input ticks.
"""
from itertools import accumulate, combinations

from models.common.gurobi_disjunction import check_deadline


def _prefix(values):
    return list(accumulate(sorted(values), initial=0))


def _ranks(problem, items):
    """Upper concave hull of possible adjacent pairs by number of pieces."""
    n = len(items)
    p = problem.operating_policy
    site = items[0].satellite
    travel = problem.travel_bounds['outward']
    lead = (p.e1_load_time + travel[problem.depot][site] + problem.service(site)
            + p.e2_dispatch_prep_time)
    earliest = [max(o.delivery_window[0], max(p.cycle_start, o.release_time)
                    + lead + travel[site][o.customer]) for o in items]
    latest = [min(o.delivery_window[1], o.pickup_window[1]-o.service_time-o.min_use_time)
              for o in items]
    finish = [max(o.pickup_window[0], t+o.service_time+o.min_use_time) + o.service_time
              for o, t in zip(items, earliest)]
    end = max(o.pickup_window[1]+o.service_time for o in items)
    dspan, pspan, width = max(latest)-min(earliest), end-min(finish), end-min(earliest)

    outgoing = [min(problem.travel(o.customer, j.customer) for j in items if j.id != o.id)
                for o in items]
    incoming = [min(problem.travel(j.customer, o.customer) for j in items if j.id != o.id)
                for o in items]
    depart = _prefix(o.service_time+h for o, h in zip(items, outgoing))
    arrive = _prefix(o.service_time+h for o, h in zip(items, incoming))
    wait = _prefix(o.service_time+o.min_use_time for o in items)
    service = sum(2*o.service_time for o in items)
    pause = _prefix(o.min_use_time for o in items)
    traffic = _prefix(outgoing*2)
    hull = []
    for r in range(1, n+1):
        best = -1
        for m in range(n+1):
            # Between delivery starts (resp. pickup completions) at most
            # one last delivery (first pickup) per piece escapes the sum.
            extra = wait[max(0, m-r)]
            if depart[n-r]+extra > r*dspan or arrive[n-r]+extra > r*pspan:
                break
            # Each adjacent pair removes a hop, so this test is not monotone in m.
            if service+pause[m]+traffic[2*n-m-r] <= r*width:
                best = m
        if best < 0:
            continue
        while len(hull) >= 2:
            (a, x), (b, y) = hull[-2:]
            if (y-x)*(r-b) > (best-y)*(b-a):
                break
            hull.pop()
        hull.append((r, best))
        if best == n:
            break
    return hull


def _small_patterns(problem, items, deadline=None, *, max_prefixes=100000):
    """Map adjacency masks to minimum inter-order travel on one local piece.

    Drop approach, return and load restrictions. An unfinished check yields
    None (no cut), distinct from an empty map (one piece impossible).
    """
    n = len(items)
    if not 2 <= n <= 5:
        return None
    travel = [[problem.travel(a.customer, b.customer) if i != j else 0
               for j, b in enumerate(items)] for i, a in enumerate(items)]
    d_due = max(o.delivery_window[1] for o in items)
    p_due = max(o.pickup_window[1] for o in items)
    shortest = min(o.service_time for o in items)
    masks = {}
    done = object()
    ready = [None]*n  # undelivered, earliest pickup time, or done
    prefixes = 0

    def visit(last, now, mask, left, transit):
        nonlocal prefixes
        prefixes += 1
        if prefixes > max_prefixes:
            return
        if prefixes % 512 == 0:
            check_deadline(deadline)
        if not left:
            masks[mask] = min(masks.get(mask, transit), transit)
            return
        deliveries = ready.count(None)
        if deliveries and now+(deliveries-1)*shortest > d_due:
            return
        if now+(left-1)*shortest > p_due:
            return
        for j, order in enumerate(items):
            previous = ready[j]
            if previous is done:
                continue
            hop = travel[last][j] if last is not None else 0
            bits = mask
            if previous is None:
                start = max(now+hop, order.delivery_window[0])
                if start > order.delivery_window[1]:
                    continue
                ready[j] = start+order.service_time+order.min_use_time
            else:
                start = max(now+hop, previous, order.pickup_window[0])
                if start > order.pickup_window[1]:
                    continue
                if j == last:
                    bits |= 1 << j
                ready[j] = done
            visit(j, start+order.service_time, bits, left-1, transit+hop)
            ready[j] = previous
            if prefixes > max_prefixes:
                return

    visit(None, min(o.delivery_window[0] for o in items), 0, 2*n, 0)
    return masks if prefixes <= max_prefixes else None


def _single_piece_rows(problem, model, items, ids, degree, x, active, pieces, masks):
    import gurobipy as gp

    if masks is None:
        return
    if not masks:
        model.addConstr(pieces >= 2*active)
        return
    # At two or more pieces these inequalities follow from nonnegativity
    # and the per-order degree bounds. Scale every constant by the band.
    single = 2*active-pieces
    transit = gp.quicksum(problem.travel(a.customer, b.customer)*x[i, j]
                          for a, i in zip(items, ids) for b, j in zip(items, ids) if i != j)
    model.addConstr(transit >= min(masks.values())*single)
    barred = []
    for k in range(1, len(ids)+1):
        for subset in combinations(range(len(ids)), k):
            bits = sum(1 << i for i in subset)
            maximum = max((mask & bits).bit_count() for mask in masks)
            if maximum == k:
                continue
            # A smaller forbidden set already enforces a deficit of one.
            if maximum == k-1 and any(bits & b == b for b in barred):
                continue
            barred.append(bits)
            pairs = gp.quicksum(2*active-degree[ids[i]] for i in subset)
            model.addConstr(pairs <= k*active - (k-maximum)*single)


def add_window_rows(problem, model, items, ids, degree, x, active, pieces, paired, cache, deadline):
    """Reuse time-only tests across both stock bands, never across instances."""
    key = tuple(o.id for o in items)
    if key not in cache:
        check_deadline(deadline)
        cache[key] = _ranks(problem, items), _small_patterns(problem, items, deadline)
    hull, masks = cache[key]
    _single_piece_rows(problem, model, items, ids, degree, x, active, pieces, masks)
    if hull and hull[0][0] > 1:
        model.addConstr(pieces >= hull[0][0]*active)
    for (a, u), (b, v) in zip(hull, hull[1:]):
        model.addConstr((b-a)*paired <= (b-a)*u*active + (v-u)*(pieces-a*active))
