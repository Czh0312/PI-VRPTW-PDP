"""Optional M5 calendar MIP start. No variable is fixed by the proposal."""
from collections import defaultdict
import time

from .van_savings import savings_tours
from .van_links import changes, revise
from .wave_choices import candidates


def _waves(orders):
    """Connected components of the delivery windows, for one initial calendar."""
    groups, through = [], None
    for o in sorted(orders, key=lambda o: (o.delivery_window, o.id)):
        left, right = o.delivery_window
        if through is None or left > through:
            groups.append([])
        groups[-1].append(o.id)
        through = max(through, right) if through is not None else right
    return groups


def _tour(problem, group, direction):
    sites = {o.satellite for o in group}
    path, node = [], problem.depot
    while sites:
        node = min(sites, key=lambda s: (problem.distance(node, s), s))
        path.append(node)
        sites.remove(node)
    if direction == 1:
        path.reverse()
    if direction == 2:
        path.sort(key=lambda s:(problem.distance(problem.depot, s), s))
    return path


def _profile(problem, groups, paths):
    """Reserve a return and wash before each new load. Work back from the last wave."""
    p, depot = problem.operating_policy, problem.depot
    phase, grid = problem.minimum_phase_ticks, problem.calendar_decision_step
    latest = p.cycle_end
    offsets = []
    for group, routes in reversed(list(zip(groups, paths))):
        supply = {}
        back = 0
        for path in routes:
            travel, node = p.e1_load_time, depot
            for site in path:
                travel += problem.travel(node, site) + problem.service(site)
                supply[site] = travel
                node = site
            duration = p.depot_return_unload_time + max(p.cleaning_duration, p.e1_turnaround_time)
            for site in reversed(path):
                duration += problem.travel(node, site) + problem.service(site)
                node = site
            back = max(back, duration + problem.travel(node, depot))
        limit = (latest-max(phase, back))//grid*grid
        latest = limit-max(phase, max(supply.values()))
        for o in group:
            out = supply[o.satellite] + p.e2_dispatch_prep_time + problem.travel(o.satellite, o.customer)
            inward = o.service_time + problem.travel(o.customer, o.satellite) + p.e2_return_unload_time
            pick = min(o.pickup_window[1], limit-inward)
            due = min(o.delivery_window[1], pick-o.service_time-o.min_use_time)
            if pick < o.pickup_window[0] or due < o.delivery_window[0]:
                return None
            latest = min(latest, due-out)
        latest = latest//grid*grid
        if latest < max(p.cycle_start, max(o.release_time for o in group)):
            return None
        offsets.append((supply, limit, back))
    return list(reversed(offsets))


def _schedule(problem, groups, paths, offsets, slack, prefer_early, deadline, cache, *, savings=False):
    from models.routing.model_5.alns.wave_seeds import _pack, _simulate
    p, f = problem.operating_policy, problem.fleet
    grid = problem.calendar_decision_step
    def ceil(tick):
        return -(-tick//grid)*grid

    start = p.cycle_start
    if problem.parent.no_work_window:
        start = ceil(max(start, max(o.release_time for o in groups[0])))
    bounds, assigned = [start], {}
    state = dict(deliveries={}, pickup_order={}, pickup_vehicle={}, cutoffs={}, e2=[])
    available = defaultdict(lambda: p.cycle_start)
    visits = defaultdict(int)
    for j, (batch, group, routes, profile) in enumerate(zip(p.batches, groups, paths, offsets)):
        supply, limit, back = profile
        local = defaultdict(list)
        for o in group:
            local[o.satellite].append(o)
            assigned[o.id] = batch.id
        start = bounds[-1]
        bid = batch.id
        path = list(supply)
        trucks = {(j+k) % f.e1_count: segment for k, segment in enumerate(routes)}
        state['deliveries'][bid] = [trucks.get(k, []) for k in range(f.e1_count)]
        hints = dict.fromkeys(problem.satellites, j % f.e1_count)
        hints.update({s: k for k, segment in trucks.items() for s in segment})
        state['pickup_vehicle'][bid] = hints
        state['pickup_order'][bid] = path[::-1] + [s for s in problem.satellites if s not in path]
        last = start + max(problem.minimum_phase_ticks, max(supply.values()))
        for site in path:
            ready = start+supply[site]
            if time.perf_counter() >= deadline:
                return None
            direct = [_simulate(problem, site, [(o, 'd'), (o, 'p')], ready) for o in local[site]]
            if not all(direct):
                return None
            last = max(last, max(t for _, t in direct))
        if last > limit:
            return None
        target = last + int(slack*(limit-last))
        for site in path:
            ready = start+supply[site]
            trials = []
            if savings:
                trials.append(savings_tours(problem, site, local[site], ready, target, deadline, cache))
            else:
                for backward in (False, True):
                    key = j, site, ready, backward, target
                    if key not in cache:
                        cache[key] = _pack(problem, site, local[site], ready, backward, deadline, target)
                    trials.append(cache[key])
            choices = []
            for tours in trials:
                if not tours:
                    continue
                visits_here = [_simulate(problem, site, tour, ready) for tour in tours]
                if all(visits_here):
                    distance = sum(x[0] for x in visits_here)
                    finish = max(x[1] for x in visits_here)
                    choices.append((distance, finish, tours))
            if not choices:
                return None
            tours = min(choices, key=lambda x:(x[1], x[0]) if prefer_early else (x[0], x[1]))[2]
            for tour in tours:
                vans = [v for v in range(f.e2_per_sat_count) if visits[site, v] < p.e2_max_trips_per_vehicle]
                if not vans:
                    return None
                v = min(vans, key=lambda i:(available[site, i], visits[site, i], i))
                actual = _simulate(problem, site, tour, max(ready, available[site, v]))
                if actual is None or actual[1] > limit:
                    return None
                last = max(last, actual[1])
                visits[site, v] += 1
                available[site, v] = actual[1] + p.e2_turnaround_time
                state['e2'].append(dict(satellite=site, vehicle=v, tasks=[(o.id,k) for o,k in tour]))
        cutoff = ceil(last)
        state['cutoffs'][bid] = cutoff
        following = cutoff + max(back, problem.minimum_phase_ticks)
        if j+1 < len(groups):
            following = ceil(max(following, max(o.release_time for o in groups[j+1])))
        else:
            following = p.cycle_end
        bounds.append(following)
    return bounds, assigned, state


def _options(variable, ids, deadline):
    groups = [[variable.order_map[o] for o in group] for group in ids]
    cache, profiles = {}, []
    for trucks in range(1, min(variable.fleet.e1_count, 2)+1):
        for direction in range(3):
            paths = []
            for group in groups:
                tour = _tour(variable, group, direction)
                size = len(tour)
                split = size - 1 if direction == 0 else size//2
                paths.append([tour] if trucks == 1 or size < 2 else [tour[:split], tour[split:]])
            if any(paths == other[0] for other in profiles):
                continue
            profile = _profile(variable, groups, paths)
            if profile:
                profiles.append((paths, profile))
        if profiles:
            break
    def mileage(item):
        paths, _ = item
        depot = variable.depot
        return sum(variable.distance(a, b) + variable.distance(b, a)
                   for routes in paths for path in routes
                   for a, b in zip([depot]+path, path))

    # Spend most of the calendar slack on van consolidation, leaving time
    # for the next wave. Try the shortest truck layout first.
    layouts = sorted(profiles, key=mileage)
    large = 50 <= len(variable.orders) <= 100
    largest = max((sum(o.satellite == site for o in group)
                   for group in groups for site in variable.satellites), default=0)
    for index, (paths, profile) in enumerate(layouts):
        produced = False
        explore = (large and index == 0 and largest <= 12 and variable.fleet.e2_per_sat_count
                   and all(len(routes) == 1 for routes in paths))
        # Keep an inexpensive fallback before sampling longer van tours.
        for slack, early in ((.75, False), (.5, False), (1., True)):
            if time.perf_counter() >= deadline:
                return
            trial = _schedule(variable, groups, paths, profile, slack, early, deadline, cache)
            if trial is not None:
                produced = True
                yield trial
                if explore:
                    break
        if explore:
            width = 6 if largest > 7 else 16
            for trial in candidates(variable, groups, layouts, deadline, cache, width):
                produced = True
                yield trial
        if large:
            # Reuse the catalogue. Leave time for trip changes if possible.
            for slack in (1., .8, .6, .9, .7, .5, .4):
                if time.perf_counter() >= deadline-(.1 if explore and produced else 0.):
                    return
                trial = _schedule(variable, groups, paths, profile, slack, False, deadline,
                                  cache, savings=True)
                if trial is not None:
                    produced = True
                    yield trial
        if produced:
            break


def propose(problem, blocks, deadline):
    from models.routing.model_5.alns.evaluator import JointEvaluator
    from models.common.cycle.calendar import attach_calendar_decisions
    from models.common.cycle.audit import audit_solution

    ids = _waves(problem.orders)
    k = len(ids)
    if k not in blocks:
        return None
    variable = blocks[k]['problem']

    def evaluate(child, bounds, assignment, state, incumbent):
        score, plan, _ = JointEvaluator(child)(assignment, state)
        if plan is None or (incumbent and score >= incumbent[0]-1e-7):
            return None
        attach_calendar_decisions(problem, plan, k, bounds)
        audit = audit_solution(problem, plan)
        if not audit['valid'] or not audit['periodic_replay']['valid']:
            return None
        if incumbent and audit['objective'] >= incumbent[0]-1e-7:
            return None
        return audit['objective'], plan

    best = None
    for bounds, assignment, state in _options(variable, ids, deadline):
        if time.perf_counter() >= deadline:
            break
        try:
            child = problem.fixed_calendar(k, bounds)
        except ValueError:
            continue
        if any(b not in child.legal_batches[oid] for oid, b in assignment.items()):
            continue
        proposal = evaluate(child, bounds, assignment, state, best)
        if proposal:
            best = proposal
            source = child, bounds, assignment, state
    if best and 50 <= len(variable.orders) <= 100 and time.perf_counter() < deadline:
        child, bounds, assignment, state = source
        # Changes refer to the original trip indices, even after removing a trip.
        taken = {}
        for _, patch, _ in changes(child, assignment, state, best[1], deadline):
            if time.perf_counter() >= deadline:
                break
            if patch.keys() & taken.keys():
                continue
            merged = {**taken, **patch}
            proposal = evaluate(child, bounds, assignment, revise(state, merged), best)
            if proposal:
                best, taken = proposal, merged
    return best


def install(model, context, plan):
    """Map an audited schedule into a partial Gurobi start, leaving auxiliary values free."""
    from gurobipy import GRB
    k = plan['cycle_batch_count']
    ctx = context['blocks'][k]['context']
    scale = 1/ctx['time_scale']
    policy = ctx['parameters'].policy
    free = not policy.e1_turnaround_time and not ctx['parameters'].problem.cost_profile.rates[
        'e1_vehicle_cost_per_cycle']
    values = {}

    def put(x, value):
        if not isinstance(x, (int, float)):
            values[x] = value

    for count, select in context['selectors'].items():
        put(select, int(count == k))
    put(context['pool'], plan['container_pool_size'])
    for (oid, bid), y in ctx['assignments'].items():
        put(y, int(plan['order_batch_assignment'][oid] == bid))
    for batch in plan['batches']:
        bid = batch['id']
        put(ctx['batch_starts'][bid], batch['start']*scale)
        put(ctx['batch_ends'][bid], batch['end']*scale)
        put(ctx['cutoffs'][bid], batch['cutoff']*scale)
        trips = [t for t in plan['e1_trips'] if t['batch_id'] == bid]
        routes = [r for r in ctx['e1'] if r['batch'].id == bid]
        index = {(n['site'], n['kind']): i for i, n in enumerate(routes[0]['nodes'])}
        if free:
            trips.sort(key=lambda t: index[t['events'][0]['site_id'], t['events'][0]['kind']])
        activity = {j if free else t['vehicle_id']: t for j, t in enumerate(trips)}
        for r in routes:
            t = activity.get(r['vehicle'])
            put(r['used'], int(t is not None))
            if t is None:
                continue
            put(r['start'], t['departure']*scale)
            put(r['end'], t['return_complete']*scale)
            last = -1
            for event in t['events']:
                pos = index[event['site_id'], event['kind']]
                put(r['x'][last, pos], 1)
                put(r['times'][pos], event['start']*scale)
                put(r['nodes'][pos]['quantity'], event['quantity'])
                last = pos
            put(r['x'][last, -2], 1)

    for site, path in ctx['e2_paths'].items():
        index = {task: i for i, task in enumerate(path['tasks'])}
        for link in path['turns'].values():
            put(link, 0)
        prior = {}
        trips = sorted((t for t in plan['e2_trips'] if t['satellite_id'] == site),
                       key=lambda t: (t['vehicle_id'], t['trip_index']))
        for trip in trips:
            v = trip['vehicle_id']
            indices = []
            for event in trip['events']:
                key = (event['order_id'], event['kind'])
                indices.append(index[key])
                put(ctx['variables'].task_times[key], event['start']*scale)
            first, last = indices[0], indices[-1]
            put(path['first'][first], 1)
            put(path['last'][last], 1)
            put(path['depart'][first], trip['departure']*scale)
            put(path['finish'][last], trip['return_complete']*scale)
            if v in prior:
                put(path['turns'][prior[v], first], 1)
            for a, b in zip(indices, indices[1:]):
                put(path['direct'][a, b], 1)
            prior[v] = last

    model.setAttr(GRB.Attr.Start, list(values), list(values.values()))
    model.update()
    return len(values)


def initialize(problem, model, context, deadline):
    begun = time.perf_counter()
    # Only the initial proposal uses an early-return calendar. No route,
    # count, bound or objective coefficient in the actual MILP is changed.
    # Preserve the 15% ceiling. Only the large-window proposal runs the
    # final cross-window repairs, which can exceed one second under load.
    cap = 3. if 50 <= len(problem.orders) <= 100 else 1.
    allotted = min(cap, max(0., (deadline-begun)*.15))
    result = dict(supplied=False, proposal_limit=allotted, source='delivery_windows',
                  reason='no_time_or_retained_count')
    if allotted > .01 and context['blocks']:
        result['reason'] = 'no_audited_proposal_in_budget'
        candidate = propose(problem, context['blocks'], begun+allotted)
        if candidate and time.perf_counter() < deadline:
            cost, plan = candidate
            size = install(model, context, plan)
            result.update(supplied=True, objective=cost, entries=size, audited=True, reason='submitted',
                          pool=plan['container_pool_size'], count=plan['cycle_batch_count'])
    result['seconds'] = time.perf_counter()-begun
    return result
