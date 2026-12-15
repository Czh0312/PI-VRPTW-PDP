"""Bounded deterministic route descent on an ALNS incumbent; no solver backend."""
import time
from models.routing.model_5.alns.state import clone_joint_state, state_key
from models.routing.model_5.alns.neighborhoods import _polish_cutoff, _with_cutoff


def _resegment(problem, state, rates, deadline):
    """Repartition task chains so a pickup can share the next delivery trip.

    One-task descent can get stuck: moving a delivery first adds distance,
    whereas moving its pickup first violates precedence. A bounded dynamic
    beam proposes whole partitions; the joint decoder checks timing and stock.
    """
    groups = {}
    for i, route in enumerate(state["e2"]):
        if route["tasks"]:
            groups.setdefault((route["satellite"], route["vehicle"]), []).append(i)
    for (site, vehicle), indices in groups.items():
        tasks = [task for i in indices for task in state["e2"][i]["tasks"]]
        if len(tasks) > 32:
            continue
        segments = {}
        # For a growing segment the departure load is the sum of deliveries.
        # Peak load is this sum plus the largest signed prefix change.
        amounts = [problem.task(oid, kind)[1:] for oid, kind in tasks]
        stops = [problem.order_map[oid].customer for oid, _ in tasks]
        for left in range(len(tasks)):
            if time.perf_counter() >= deadline:
                return
            batches = set()
            start_w = start_v = net_w = net_v = peak_w = peak_v = 0.
            previous, outbound = site, 0.
            for right in range(left+1, len(tasks)+1):
                oid, kind = tasks[right-1]
                w, v = amounts[right-1]
                if kind == "d":
                    batches.add(problem.order_map[oid].batch)
                    if len(batches) > 1:
                        break
                    start_w += w
                    start_v += v
                    net_w -= w
                    net_v -= v
                else:
                    net_w += w
                    net_v += v
                peak_w, peak_v = max(peak_w, net_w), max(peak_v, net_v)
                if (start_w + peak_w > problem.fleet.e2_weight_cap + 1e-6 or
                        start_v + peak_v > problem.fleet.e2_volume_cap + 1e-6):
                    # Appending more tasks cannot reduce the existing maximum.
                    break
                current = stops[right-1]
                outbound += problem.distance(previous, current)
                previous = current
                distance = outbound + problem.distance(current, site)
                segments[left, right] = (distance*rates["distance_scale_to_km"]
                                        * rates["e2_distance_cost_per_km"]+rates["e2_trip_cost"])
        paths = {(0, 0): [(0., ())]}
        cap = min(problem.operating_policy.e2_max_trips_per_vehicle, len(tasks))
        for end in range(1, len(tasks)+1):
            if time.perf_counter() >= deadline:
                return
            for count in range(1, min(end, cap)+1):
                proposed = [(score+segments[start, end], cuts+(end,))
                            for start in range(end) if (start, end) in segments
                            for score, cuts in paths.get((start, count-1), ())]
                if proposed:
                    paths[end, count] = sorted(proposed)[:16]
        candidates = sorted(path for count in range(1, cap+1)
                            for path in paths.get((len(tasks), count), ()))
        for _, cuts in candidates[:128]:
            rows, start = [], 0
            for end in cuts:
                rows.append(dict(satellite=site, vehicle=vehicle, tasks=list(tasks[start:end])))
                start = end
            trial = clone_joint_state(state)
            trial["e2"] = [r for i, r in enumerate(trial["e2"]) if i not in indices]
            trial["e2"][indices[0]:indices[0]] = rows
            yield trial


def _e1_neighbors(problem, state):
    for bid, rows in state["deliveries"].items():
        # Relocating only one stop can miss a joint outward/return saving.
        active = [s for sites in rows for s in sites]
        if len(active) > 1 and len(active) == len(set(active)):
            ordered = sorted(active, key=lambda s: problem.distance(problem.depot, s))
            others = [s for s in state['pickup_order'][bid] if s not in active]
            target = next(i for i, sites in enumerate(rows) if sites)
            for stops in (ordered, ordered[::-1]):
                trial = clone_joint_state(state)
                trial['deliveries'][bid] = [list(stops) if i == target else [] for i in range(len(rows))]
                trial['pickup_order'][bid] = stops[::-1] + others
                trial['pickup_vehicle'][bid].update(dict.fromkeys(stops, target))
                yield trial
        for vehicle, sites in enumerate(rows):
            for index, site in enumerate(sites):
                for target, sequence in enumerate(rows):
                    for pos in range(len(sequence)+1):
                        trial = clone_joint_state(state)
                        trial["deliveries"][bid][vehicle].pop(index)
                        insertion = pos-int(vehicle == target and pos > index)
                        trial["deliveries"][bid][target].insert(insertion, site)
                        yield trial
                        paired = clone_joint_state(trial)
                        paired["pickup_vehicle"][bid][site] = target
                        yield paired
        sites = state["pickup_order"][bid]
        for i in range(len(sites)):
            for j in range(i+1, len(sites)):
                trial = clone_joint_state(state)
                trial["pickup_order"][bid][i], trial["pickup_order"][bid][j] = sites[j], sites[i]
                yield trial
        for site in sites:
            for vehicle in range(problem.fleet.e1_count):
                trial = clone_joint_state(state)
                trial["pickup_vehicle"][bid][site] = vehicle
                yield trial


def _request_sequences(tasks, deadline):
    """Move a closed request block, optionally returning via the last drop first."""
    deliveries = {oid for oid, kind in tasks if kind == 'd'}
    if len(deliveries) < 2 or deliveries != {oid for oid, kind in tasks if kind == 'p'}:
        return
    pending = set()
    for j, (oid, kind) in enumerate(tasks):
        if time.perf_counter() >= deadline:
            return
        if kind == 'd':
            pending.add(oid)
        else:
            pending.discard(oid)
        if pending:
            continue
        rotated = tasks[j+1:] + tasks[:j+1]
        nested = rotated.copy()
        positions = {oid: k for k, (oid, kind) in enumerate(rotated) if kind == 'd'}
        left = 0
        for right in range(len(rotated)+1):
            if right == len(rotated) or rotated[right][1] == 'd':
                nested[left:right] = sorted(rotated[left:right],
                                            key=lambda t: positions[t[0]], reverse=True)
                left = right + 1
        if nested != tasks:
            yield nested
        if rotated != tasks and rotated != nested:
            yield rotated


def _rotate_requests(state, deadline):
    for i, route in enumerate(state['e2']):
        for sequence in _request_sequences(route['tasks'], deadline):
            trial = clone_joint_state(state)
            trial['e2'][i]['tasks'] = sequence
            yield trial


def _neighbors(problem, state, rates, deadline):
    yield from _rotate_requests(state, deadline)
    yield from _e1_neighbors(problem, state)
    yield from _resegment(problem, state, rates, deadline)
    routes = state["e2"]
    for i, route in enumerate(routes):
        for left in range(len(route["tasks"])):
            for right in range(left+2, len(route["tasks"])+1):
                trial = clone_joint_state(state)
                trial["e2"][i]["tasks"][left:right] = reversed(route["tasks"][left:right])
                yield trial
    positions = [(i, j) for i, route in enumerate(routes) for j in range(len(route["tasks"]))]
    for i, j in positions:
        for target, route in enumerate(routes):
            if route["satellite"] != routes[i]["satellite"]:
                continue
            for pos in range(len(route["tasks"])+1):
                trial = clone_joint_state(state)
                task = trial["e2"][i]["tasks"].pop(j)
                insertion = pos-int(i == target and pos > j)
                trial["e2"][target]["tasks"].insert(insertion, task)
                yield trial
    for index, (i, j) in enumerate(positions):
        for target, pos in positions[index+1:]:
            if routes[i]["satellite"] != routes[target]["satellite"]:
                continue
            trial = clone_joint_state(state)
            a, b = trial["e2"][i]["tasks"], trial["e2"][target]["tasks"]
            a[j], b[pos] = b[pos], a[j]
            yield trial


def polish_routes(problem, evaluator, assignment, state, deadline):
    best = clone_joint_state(state)
    score, result, _ = evaluator(assignment, best)
    if result is None:
        return best, 0, 0
    def key_of(candidate):
        return state_key(candidate), tuple(sorted(candidate.get("cutoffs", {}).items()))
    seen = {key_of(best)}
    evaluations = improvements = 0
    while time.perf_counter() < deadline:
        improved = False
        for trial in _neighbors(problem, best, evaluator.problem.cost_profile.rates, deadline):
            if time.perf_counter() >= deadline:
                return best, evaluations, improvements
            key = key_of(trial)
            if key in seen:
                continue
            seen.add(key)
            value, candidate, issues = evaluator(assignment, trial)
            evaluations += 1
            if (candidate is None and evaluator.problem.optimize_cutoffs
                    and any(code in issues for code in
                            ("E1_RETURN_DEADLINE", "E1_TERMINAL_VEHICLE",
                             "E1_VEHICLE_OVERLAP", "TERMINAL_DIRTY"))):
                # Merging E1 trips can need an earlier cutoff immediately.
                # Explore the incumbent's physical pickup-return breakpoints,
                # including when the route-only intermediate is infeasible.
                for bid in best["deliveries"]:
                    changed = (trial["deliveries"][bid] != best["deliveries"][bid]
                        or trial["pickup_vehicle"][bid] != best["pickup_vehicle"][bid]
                        or trial["pickup_order"][bid] != best["pickup_order"][bid])
                    if not changed:
                        continue
                    lo, hi = evaluator.problem.cutoff_bounds[bid]
                    targets = {trip["return_complete"] for trip in result["e2_trips"]
                               if any(e["kind"] == "p" for e in trip["events"])
                               and lo <= trip["return_complete"] < trial["cutoffs"][bid]}
                    for target in sorted(targets, reverse=True)[:4]:
                        if time.perf_counter() >= deadline:
                            return best, evaluations, improvements
                        rescued = _with_cutoff(evaluator.problem, trial, bid, target)
                        rescued_value, rescued_result, _ = evaluator(assignment, rescued)
                        evaluations += 1
                        if rescued_result is not None and rescued_value < value:
                            trial, value, candidate = rescued, rescued_value, rescued_result
            if (candidate is not None and evaluator.problem.optimize_cutoffs
                    and (candidate["cost_components"]["e2_distance"]
                         + candidate["cost_components"]["e1_distance"])
                    < (result["cost_components"]["e2_distance"]
                       + result["cost_components"]["e1_distance"])-1e-8):
                # Route boundaries and return cutoffs must move together.
                # Replaying just the route can temporarily increase pool use.
                trial = _polish_cutoff(evaluator.problem, evaluator, assignment,
                                       trial, deadline, limit=24)
                value, candidate, _ = evaluator(assignment, trial)
            if candidate is not None and value < score-1e-8:
                best, score, result = trial, value, candidate
                improvements += 1
                improved = True
                break
        if not improved:
            break
    return best, evaluations, improvements
