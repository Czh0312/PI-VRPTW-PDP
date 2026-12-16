"""Independent distance relaxation and delivery schedules for the Jakarta paper models."""
from collections import defaultdict
from functools import lru_cache
from itertools import combinations_with_replacement, permutations
from math import isclose

import numpy as np
from scipy.optimize import LinearConstraint, milp
from scipy.sparse import csc_matrix

from models.common.cycle.single_batch_cost import attach_single_batch_cost
from models.common.cycle.state import empty_result
from models.routing.model_6.exact.free_bounds import _safe
from .common import EPS, K1, K2, replay


def busy_span(p, s, ids):
    """Intersection of vehicle-busy intervals even when trips can wait or reverse."""
    day = p.operating_policy
    starts, ends = [], []
    for seq in permutations(ids):
        at, now = s, day.cycle_start + day.e2_dispatch_prep_time
        for i in seq:
            o = p.orders[i]
            now = max(o.delivery_window[0], now + p.travel(at, o.customer))
            if now > o.delivery_window[1]:
                break
            at, now = o.customer, now + o.service_time
        else:
            ends.append(now+p.travel(at, s)+day.e2_return_unload_time+day.e2_turnaround_time)
            at, now = s, day.cycle_end
            for i in reversed(seq):
                o = p.orders[i]
                now = min(o.delivery_window[1], now-p.travel(o.customer, at)-o.service_time)
                at = o.customer
            starts.append(now-p.travel(s, at)-day.e2_dispatch_prep_time)
    if starts:
        return max(starts), min(ends)


def matching(p, sites):
    """Cover each order once, imposing necessary simultaneous van occupancy."""
    edges = []
    groups = []
    occupied = defaultdict(list)
    for i, j in combinations_with_replacement(range(p.total), 2):
        a, b = p.orders[i], p.orders[j]
        if not p.free_assignment and a.satellite != b.satellite:
            continue
        allowed = sites if p.free_assignment else [a.satellite]
        # We check symmetry in paper_reference. Both orders of a pair cost the same.
        ids = (i,) if i == j else (i, j)
        for s in allowed:
            span = busy_span(p, s, ids)
            if span is None:
                continue
            if span[0] < span[1]:
                occupied[s].append((*span, len(edges)))
            edges.append(p.distance(s, a.customer) + p.distance(a.customer, b.customer) + p.distance(b.customer, s))
            groups.append((s, ids))
    overlaps = []
    for spans in occupied.values():
        previous = set()
        for t in sorted({a for a, _, _ in spans}):
            active = {j for a, b, j in spans if a <= t < b}
            if len(active) <= p.fleet.e2_per_sat_count:
                continue
            if previous and previous <= active:
                overlaps.pop()
            overlaps.append(list(active))
            previous = active
    matrix = np.zeros((p.total+len(overlaps), len(edges)))
    for col, (_, ids) in enumerate(groups):
        matrix[list(ids), col] = 1
    for i, cols in enumerate(overlaps, p.total):
        matrix[i, cols] = 1
    lo = np.r_[np.ones(p.total), np.zeros(len(overlaps))]
    hi = np.r_[np.ones(p.total), np.full(len(overlaps), p.fleet.e2_per_sat_count)]
    result = milp(edges, integrality=np.ones(len(edges)),
                  constraints=LinearConstraint(csc_matrix(matrix), lo, hi),
                  options={'mip_rel_gap': 0.})
    if (not result.success or abs(result.fun-result.mip_dual_bound) > EPS
            or not np.all(matrix[:p.total] @ np.rint(result.x) == 1)):
        raise ValueError('Unclosed van matching')
    return _safe(result.mip_dual_bound), [groups[i] for i in np.flatnonzero(result.x > .5)]


def truck_path(p, sites):
    @lru_cache(None)
    def visit(node, remaining):
        if not remaining:
            return p.distance(node, p.depot), ()
        return min((p.distance(node, s) + cost, (s,) + path)
                   for i, s in enumerate(remaining)
                   for cost, path in [visit(s, remaining[:i]+remaining[i+1:])])
    return visit(p.depot, tuple(sites))


def van_schedule(p, site, jobs, ready):
    """Try earliest-deadline packing, backtracking over the order of the trips."""
    day = p.operating_policy

    def trip(seq, free):
        at, now = site, free + day.e2_dispatch_prep_time
        events = []
        for i in seq:
            o = p.orders[i]
            now = max(o.delivery_window[0], now + p.travel(at, o.customer))
            if now > o.delivery_window[1]:
                return None
            if not events:
                departure = now-p.travel(site, o.customer)
            events.append(dict(order_id=o.id, kind='d', start=now))
            at, now = o.customer, now + o.service_time
        end = now + p.travel(at, site) + day.e2_return_unload_time
        if end + day.e2_turnaround_time <= day.cycle_end:
            return end, departure, events

    failed = set()

    def pack(left, vehicles):
        if not left:
            return []
        key = left, tuple((t, n) for t, n, _ in vehicles)
        if key in failed or len(failed) > 3000 or not vehicles:
            return None
        available, count, v = vehicles[0]
        options = []
        for i, job in enumerate(left):
            choices = [x for seq in permutations(job) if (x := trip(seq, available))]
            if not choices:
                return None
            end, dep, events = min(choices, key=lambda x: x[:2])
            due = min(p.orders[j].delivery_window[1] for j in job)
            options.append((due, end, dep, i, events))
        for _, end, dep, i, events in sorted(options):
            rest = list(vehicles[1:])
            if count+1 < day.e2_max_trips_per_vehicle:
                rest.append((end+day.e2_turnaround_time, count+1, v))
            tail = pack(left[:i]+left[i+1:], sorted(rest))
            if tail is not None:
                row = dict(satellite_id=site, events=events, departure=dep, return_complete=end,
                           vehicle_id=v, trip_index=count)
                return [row, *tail]
        failed.add(key)
        return None

    return pack(tuple(jobs), [(ready, 0, v) for v in range(p.fleet.e2_per_sat_count)])


def construct(p, groups):
    day = p.operating_policy
    orders = defaultdict(list)
    for s, ids in groups:
        orders[s].append(ids)
    _, line = truck_path(p, sorted(orders))
    for route in (line, line[::-1]):
        start = day.cycle_start + day.e1_load_time
        now, at, drops, vans = start, p.depot, [], []
        for s in route:
            now += p.travel(at, s)
            drops.append(dict(site_id=s, kind='d', start=now, quantity=sum(map(len, orders[s]))))
            now += p.service(s)
            trips = van_schedule(p, s, orders[s], now)
            if trips is None:
                break
            vans.extend(trips)
            at = s
        else:
            r = empty_result(p, 'matched_delivery')
            if p.free_assignment:
                r['assignment'] = {p.orders[i].customer: s for s, ids in groups for i in ids}
            r['e1_trips'] = [dict(trip_id='truck', vehicle_id=0, batch_id=day.batches[0].id,
                                  departure=start, events=drops,
                                  return_complete=now+p.travel(at, p.depot)+day.depot_return_unload_time)]
            r['e2_trips'] = [dict(t, trip_id=f'V{i}') for i, t in enumerate(vans)]
            r['info']['status'] = 'FEASIBLE'
            attach_single_batch_cost(p, r)
            replay(p, r)
            return r


def paper_reference(p, floors):
    """Bound every active set by a closed truck tour and optimal van partition.

    The M6 transport-only floors use the same physical delivery relaxation at
    full stock. They screen subsets before solving the integer matching.
    A failure to pack a matching never removes its bound.
    """
    f = p.fleet
    if (p.model_number not in (1, 2) or p.total != len(p.orders) or len(set(o.customer for o in p.orders)) != p.total
            or not 2*f.container_volume <= f.e2_volume_cap < 3*f.container_volume-EPS
            or p.total*f.container_volume > f.e1_volume_cap+EPS
            or sum(o.goods_weight+f.container_weight for o in p.orders) > f.e1_weight_cap+EPS
            or any(not isclose(p.distance(i, j), p.distance(j, i), rel_tol=0, abs_tol=1e-10)
                   or (i == j and p.distance(i, j) != 0) for i in p.network.nodes for j in p.network.nodes)):
        raise ValueError('Expected Jakarta single-box orders and a symmetric network')
    # Concatenating all closed truck trips then shortcutting is a relaxation
    # only in a metric. Check the truck nodes instead of assuming this.
    nodes = (p.depot, *p.satellites)
    if any(p.distance(a, b) > p.distance(a, c)+p.distance(c, b)+1e-10
           for a in nodes for b in nodes for c in nodes):
        raise ValueError('Nonmetric site distances')
    fixed_sites = {o.satellite for o in p.orders}
    relevant = [(est, tuple(s for j, s in enumerate(p.satellites) if mask & (1 << j)))
                for mask, _, _, est, _ in floors[1]]
    if not p.free_assignment:
        relevant = [(est, sites) for est, sites in relevant if set(sites) == fixed_sites]
    lower, candidate, tested = float('inf'), None, 0
    for est, sites in sorted(relevant):
        if candidate is not None and est >= candidate['info']['objective']-p.total*p.cost_profile.rates['single_use_package_price']:
            break
        truck, _ = truck_path(p, sites)
        van, groups = matching(p, sites)
        bound = _safe(K1*truck+K2*van)
        lower = min(lower, bound)
        tested += 1
        if est > bound+EPS:
            raise ValueError('Paper relaxation disagrees with the site floor')
        r = construct(p, groups)
        if r and (candidate is None or r['info']['objective'] < candidate['info']['objective']):
            candidate = r
    if not tested:
        raise ValueError('No active site set')
    return dict(transport_lower=lower, matched_sets=tested, sets=len(relevant), schedule=candidate)
