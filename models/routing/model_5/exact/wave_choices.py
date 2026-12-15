"""Bounded alternatives for a Gurobi calendar MIP start."""
from collections import defaultdict
import time

from .van_savings import savings_tours


def _front(problem, site, items, ready, limit, cache, deadline):
    from models.routing.model_5.alns.wave_seeds import _simulate

    key = ('front', site, tuple(o.id for o in items), ready, limit)
    if key in cache:
        return cache[key]
    options = []
    for _ in range(10):
        if time.perf_counter() >= deadline:
            break
        tours = savings_tours(problem, site, items, ready, limit, deadline, cache)
        if not tours:
            break
        vals = [_simulate(problem, site, t, ready) for t in tours]
        if not all(vals):
            break
        finish = max(t for _, t in vals)
        if finish > limit:
            break
        options.append((sum(k for k, _ in vals), finish, tours))
        limit = finish - 1
    cache[key] = options
    return options


def _trim(states, width):
    """Sample the time/cost frontier, keeping both extremes for width >= 2."""
    kept = []
    for item in sorted(states, key=lambda v: (v[1], v[0])):
        if not kept or item[0] < kept[-1][0] - 1e-7:
            kept.append(item)
    if len(kept) <= width:
        return kept
    if width == 1:
        return [kept[-1]]
    return [kept[round(i * (len(kept) - 1) / (width - 1))] for i in range(width)]


def candidates(problem, groups, layouts, deadline, cache, width=6):
    """Keep a few partial calendars with low mileage or an early next load."""
    pol = problem.operating_policy
    fleet = problem.fleet
    rates = problem.cost_profile.rates
    grid = problem.calendar_decision_step

    def ceil(x):
        return -(-x // grid) * grid

    start = pol.cycle_start
    if problem.parent.no_work_window:
        start = ceil(max(start, max(o.release_time for o in groups[0])))
    initial = start
    beam = [(0.0, initial, [])]
    assigned = {}
    for j, (batch, group) in enumerate(zip(pol.batches, groups)):
        local = defaultdict(list)
        for o in group:
            assigned[o.id] = batch.id
            local[o.satellite].append(o)
        next_states = []
        paths = {}
        for routes, offsets in layouts:
            if len(routes[j]) == 1:
                key = tuple(routes[j][0])
                if key not in paths or paths[key][1] < offsets[j][1]:
                    paths[key] = offsets[j]
        for path, (supply, limit, back) in paths.items():
            e1 = sum(
                problem.distance(a, b) + problem.distance(b, a)
                for a, b in zip((problem.depot,) + path, path)
            )
            for price, start, steps in beam:
                if time.perf_counter() >= deadline:
                    return
                opts = {
                    s: _front(problem, s, local[s], start + supply[s], limit, cache, deadline)
                    for s in path
                }
                if not all(opts.values()):
                    continue
                for t in sorted({z[1] for v in opts.values() for z in v}):
                    if any(v[-1][1] > t for v in opts.values()):
                        continue
                    choice = {
                        s: min((e for e in v if e[1] <= t), key=lambda e: e[:2])
                        for s, v in opts.items()
                    }
                    cut = ceil(
                        max(
                            start + problem.minimum_phase_ticks,
                            start + max(supply.values()),
                            max(finish for _, finish, _ in choice.values()),
                        )
                    )
                    if cut > limit:
                        continue
                    following = cut + max(back, problem.minimum_phase_ticks)
                    if j + 1 < len(groups):
                        following = ceil(max(following, max(o.release_time for o in groups[j + 1])))
                    else:
                        following = pol.cycle_end
                    cost = (
                        price
                        + rates['e1_distance_cost_per_km'] * e1
                        + rates['e2_distance_cost_per_km'] * sum(x[0] for x in choice.values())
                    )
                    next_states.append((cost, following, steps + [(path, choice, cut, following)]))
        if not next_states:
            return
        if j + 1 < len(groups):
            beam = _trim(next_states, width)
        else:
            beam = sorted(next_states, key=lambda x: x[0])[:4]
    seen = set()
    for _, _, steps in beam:
        state = dict(deliveries={}, pickup_order={}, pickup_vehicle={}, cutoffs={}, e2=[])
        bounds = [initial]
        counts = defaultdict(int)
        for j, (batch, (path, choice, cut, following)) in enumerate(zip(pol.batches, steps)):
            bid = batch.id
            truck = j % fleet.e1_count
            state['deliveries'][bid] = [
                list(path) if a == truck else [] for a in range(fleet.e1_count)
            ]
            state['pickup_vehicle'][bid] = dict.fromkeys(problem.satellites, truck)
            state['pickup_order'][bid] = list(path[::-1]) + [
                s for s in problem.satellites if s not in path
            ]
            state['cutoffs'][bid] = cut
            for s in path:
                for tour in choice[s][2]:
                    v = counts[s] % fleet.e2_per_sat_count
                    counts[s] += 1
                    state['e2'].append(
                        dict(satellite=s, vehicle=v, tasks=[(o.id, k) for o, k in tour])
                    )
            bounds.append(following)
        key = tuple(bounds), tuple(tuple(t['tasks']) for t in state['e2'])
        if key not in seen:
            seen.add(key)
            yield bounds, assigned, state
