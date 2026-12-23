"""Independent initial topologies with several consolidation time scales."""
from bisect import bisect_right
from collections import defaultdict
import time

from .consolidation import _tour, consolidated_states
from .replenishment import replenishment_states
from .state import Route, State, capacity_ok, route_distance


def priority(problem, layer, action):
    o=problem.order_map[action[0]];p=problem.operating_policy
    if action[1]=='d':
        return max(p.cycle_start,o.delivery_window[0]-problem.travel(o.satellite,o.customer)-p.e2_dispatch_prep_time-
                   (problem.travel(problem.depot,o.satellite)+problem.service(o.satellite)+p.e1_load_time if layer=='e1' else 0))
    pickup=max(o.pickup_window[0],o.delivery_window[0]+o.service_time+o.min_use_time)
    return pickup+(o.service_time+problem.travel(o.customer,o.satellite)+p.e2_return_unload_time if layer=='e1' else -problem.travel(o.satellite,o.customer))


def local_windows_ok(problem,route):
    if route.layer=='e1': return True
    p=problem.operating_policy
    t=p.cycle_start+(p.e2_dispatch_prep_time if any(k=='d' for _,k in route.actions) else 0)
    site=route.base
    for oid,k in route.actions:
        o=problem.order_map[oid];lo,hi=o.delivery_window if k=='d' else o.pickup_window
        t=max(t+problem.travel(site,o.customer),lo)
        if t>hi: return False
        t+=o.service_time;site=o.customer
    return t+problem.travel(site,route.base)+p.e2_return_unload_time<=p.vehicle_deadline


def _paired_trip_end(problem, route, ready):
    """Schedule a customer tour that carries both actions of each order."""
    p = problem.operating_policy
    t, site = ready + p.e2_dispatch_prep_time, route.base
    pickup_ready = {}
    for oid, kind in route.actions:
        order = problem.order_map[oid]
        lower, upper = order.delivery_window if kind == 'd' else order.pickup_window
        t = max(t + problem.travel(site, order.customer), lower)
        if kind == 'p':
            t = max(t, pickup_ready[oid])
        if t > upper:
            return None
        t += order.service_time
        if kind == 'd':
            pickup_ready[oid] = t + order.min_use_time
        site = order.customer
    end = t + problem.travel(site, route.base) + p.e2_return_unload_time
    return end if end + p.e2_turnaround_time <= p.vehicle_deadline else None


def _pack_customer_trips(problem, satellite, orders, ready, deadline, span=None, *, return_by=None):
    routes = []
    for order in orders:
        if deadline is not None and time.perf_counter() >= deadline:
            return None
        delivery, pickup = (order.id, 'd'), (order.id, 'p')
        best = Route('e2', satellite, 0, [delivery, pickup])
        end = _paired_trip_end(problem, best, ready)
        if end is None or (return_by is not None and end > return_by) or not capacity_ok(problem, best):
            return None
        best_at, best_key = len(routes), (route_distance(problem, best), end)
        for i, previous in enumerate(routes):
            if span is not None and any(abs(problem.order_map[oid].delivery_window[0] - order.delivery_window[0]) > span
                                        for oid, kind in previous.actions if kind == 'd'):
                continue
            old_distance = route_distance(problem, previous)
            for at in range(len(previous.actions) + 1):
                with_delivery = previous.actions[:at] + [delivery] + previous.actions[at:]
                for later in range(at + 1, len(with_delivery) + 1):
                    actions = with_delivery[:later] + [pickup] + with_delivery[later:]
                    route = Route('e2', satellite, 0, actions)
                    if not capacity_ok(problem, route):
                        continue
                    end = _paired_trip_end(problem, route, ready)
                    if end is not None and (return_by is None or end <= return_by):
                        key = (route_distance(problem, route) - old_distance, end)
                        if key < best_key:
                            best, best_at, best_key = route, i, key
        routes[best_at:best_at + 1] = [best]
    return routes


def _delivery_groups(problem, boundaries, split_site):
    groups = defaultdict(list)
    for order in sorted(problem.orders, key=lambda o: (o.delivery_window[1], o.id)):
        wave = bisect_right(boundaries, order.delivery_window[0]) if split_site in (None, order.satellite) else 0
        groups[wave, order.satellite].append(order)
    waves = defaultdict(list)
    f = problem.fleet
    for (wave, satellite), orders in groups.items():
        chunk, weight, volume = [], 0., 0.
        for order in orders:
            _, w, v = problem.task(order.id, 'd')
            if w > f.e1_weight_cap + 1e-7 or v > f.e1_volume_cap + 1e-7:
                return None
            if weight + w > f.e1_weight_cap + 1e-7 or volume + v > f.e1_volume_cap + 1e-7:
                waves[wave].append((satellite, chunk))
                chunk, weight, volume = [], 0., 0.
            chunk.append(order)
            weight += w
            volume += v
        waves[wave].append((satellite, chunk))
    return waves


def _coordinated_state(problem, boundaries, combine, deadline, *, split_site=None, early_returns=False):
    p, f = problem.operating_policy, problem.fleet
    waves = _delivery_groups(problem, boundaries, split_site)
    if waves is None:
        return None
    state = State()
    available = defaultdict(lambda: p.cycle_start)
    counts = defaultdict(int)
    remaining_empties = defaultdict(list)

    def choose(layer, base):
        vehicles = f.e1_count if layer == 'e1' else f.e2_per_sat_count
        limit = problem.e1_max_trips if layer == 'e1' else p.e2_max_trips_per_vehicle
        choices = ((layer, base, v) for v in range(vehicles) if counts[layer, base, v] < limit)
        return min(choices, key=lambda k: (available[k], counts[k], k[2]), default=None)

    def book(route, vehicle, end, turn):
        route.vehicle = vehicle[2]
        state.routes[route.layer].append(route)
        available[vehicle] = end + turn
        counts[vehicle] += 1

    def collect(satellite, actions, ready):
        truck = choose('e1', problem.depot)
        if truck is None:
            return False
        pickup = max(ready, available[truck] + problem.travel(problem.depot, satellite))
        end = (pickup + problem.service(satellite) + problem.travel(satellite, problem.depot)
               + p.depot_return_unload_time)
        route = Route('e1', problem.depot, 0, actions)
        if (end + p.cleaning_duration > p.cycle_end or end + p.e1_turnaround_time > p.vehicle_deadline
                or not capacity_ok(problem, route)):
            return False
        book(route, truck, end, p.e1_turnaround_time)
        return True

    for wave in sorted(waves):
        pending_returns = []
        later = [o for k, groups in waves.items() if k > wave for _, group in groups for o in group]
        wash_by = min((o.delivery_window[1] - p.e1_load_time - problem.travel(problem.depot, o.satellite)
                       - problem.service(o.satellite) - p.e2_dispatch_prep_time - problem.travel(o.satellite, o.customer)
                       for o in later), default=p.cycle_end)
        for satellite, orders in waves[wave]:
            truck = choose('e1', problem.depot)
            if truck is None:
                return None
            load = max(available[truck], max(o.release_time or p.cycle_start for o in orders))
            supply = load + p.e1_load_time + problem.travel(problem.depot, satellite) + problem.service(satellite)
            span = p.ticks(90) if early_returns and later else None
            tours = _pack_customer_trips(problem, satellite, orders, supply, deadline, span)
            if tours is None:
                return None
            returned = supply
            tours.sort(key=lambda r: min(problem.order_map[oid].delivery_window[1] for oid, k in r.actions if k == 'd'))
            for tour in tours:
                van = choose('e2', satellite)
                if van is None:
                    return None
                end = _paired_trip_end(problem, tour, max(supply, available[van]))
                if end is None:
                    return None
                book(tour, van, end, p.e2_turnaround_time)
                returned = max(returned, end)
                if early_returns:
                    remaining_empties[satellite].extend((end, oid) for oid, kind in tour.actions if kind == 'p')
            actions = [(o.id, 'd') for o in orders]
            empty = [(o.id, 'p') for o in orders]
            back = problem.travel(satellite, problem.depot) + p.depot_return_unload_time
            if combine:
                if early_returns:
                    latest_pickup = wash_by - p.cleaning_duration - problem.service(satellite) - back
                    ready_pickup = sorted((t, oid) for t, oid in remaining_empties[satellite] if t <= latest_pickup)
                    empty = [(oid, 'p') for _, oid in ready_pickup]
                    returned = ready_pickup[-1][0] if ready_pickup else supply
                    remaining_empties[satellite] = [(t, oid) for t, oid in remaining_empties[satellite] if t > latest_pickup]
                actions += empty
                end = supply + back
                if empty:
                    end = max(returned, supply + problem.travel(satellite, satellite)) + problem.service(satellite) + back
                if (end + (p.cleaning_duration if empty else 0) > p.cycle_end
                        or end + p.e1_turnaround_time > p.vehicle_deadline):
                    return None
            else:
                end = supply + back
                pending_returns.append((returned, satellite, empty))
                if end + p.e1_turnaround_time > p.vehicle_deadline:
                    return None
            book(Route('e1', problem.depot, 0, actions), truck, end, p.e1_turnaround_time)
        for returned, satellite, empty in sorted(pending_returns):
            if not collect(satellite, empty, returned):
                return None
    for satellite, returns in remaining_empties.items():
        if returns and not collect(satellite, [(oid, 'p') for _, oid in returns], max(t for t, _ in returns)):
            return None
    return state


def _joint_wave_trips(problem, state, cuts, deadline):
    """Join same-wave deliveries across satellites and collect on the way back."""
    waves = defaultdict(list)
    for truck in state.routes['e1']:
        # The caller supplies coordinated round trips, each for one site and wave.
        orders = [problem.order_map[oid] for oid, kind in truck.actions if kind == 'd']
        if not orders or any(o.satellite != orders[0].satellite for o in orders):
            return
        wave = bisect_right(cuts, orders[0].delivery_window[0])
        waves[wave].append(truck)
    if not any(len(trucks) > 1 for trucks in waves.values()):
        return
    alternatives = []
    for wave in sorted(waves):
        if deadline is not None and time.perf_counter() >= deadline:
            return
        trucks = waves[wave]
        by_site = {problem.order_map[t.actions[0][0]].satellite: t for t in trucks}
        if len(by_site) != len(trucks):
            return
        path = _tour(problem, by_site)
        choices = []
        for stops in (path, path[::-1]):
            actions = [a for kind, sites in (('d', stops), ('p', stops[::-1]))
                       for site in sites for a in by_site[site].actions if a[1] == kind]
            route = Route('e1', problem.depot, trucks[0].vehicle, actions)
            if not capacity_ok(problem, route):
                return
            choices.append(route)
        alternatives.append(choices)
    for index in (0, 1):
        # Copy even the unchanged tours. Later repair may mutate the returned state.
        yield State(dict(e1=[pair[index] for pair in alternatives], e2=state.routes['e2'])).copy()


def coordinated_initial_states(problem, deadline=None):
    """Try coupled supply and customer routes at several delivery time scales."""
    times = sorted({o.delivery_window[0] for o in problem.orders})
    gaps = sorted(((b - a, b) for a, b in zip(times, times[1:])
                   if b - a >= problem.operating_policy.ticks(30)), reverse=True)
    boundaries = [b for _, b in gaps[:3]]
    choices = [((), True, None), *[((b,), True, None) for b in boundaries], ((), False, None)]
    sites = tuple(dict.fromkeys(o.satellite for o in problem.orders))
    if len(sites) > 1:
        choices.extend(((b,), True, site) for b in boundaries for site in sites)
    if len(boundaries) > 1:
        choices.append((tuple(sorted(boundaries)), True, None))
    for cuts, combine, site in choices:
        if deadline is not None and time.perf_counter() >= deadline:
            break
        state = _coordinated_state(problem, cuts, combine, deadline, split_site=site)
        if state is not None:
            yield state
            if cuts and combine and site is None and len(sites) > 1:
                yield from _joint_wave_trips(problem, state, cuts, deadline)
    for boundary in boundaries:
        if deadline is not None and time.perf_counter() >= deadline:
            break
        state = _coordinated_state(problem, (boundary,), True, deadline, early_returns=True)
        if state is not None:
            yield state


def lean_initial_states(problem, deadline):
    """Use a smaller stock only to propose schedules, never to score or reject them."""
    if (problem.objective_mode != 'total_cost' or problem.pool_max < problem.total
            or problem.cost_profile.rates['container_pool_cost_per_period'] <= 0
            or time.perf_counter() >= deadline):
        return
    # A direct-trip estimate of simultaneously needed boxes. On a nonmetric
    # network this need not be a bound. It never changes the allowed domain.
    p = problem.operating_policy
    events = []
    for o in problem.orders:
        if time.perf_counter() >= deadline:
            return
        site = o.satellite
        out = (p.e1_load_time + problem.travel(problem.depot, site) + problem.service(site)
               + p.e2_dispatch_prep_time + problem.travel(site, o.customer))
        back = (o.service_time + problem.travel(o.customer, site) + p.e2_return_unload_time
                + problem.service(site) + problem.travel(site, problem.depot)
                + p.depot_return_unload_time + p.cleaning_duration)
        issue = o.delivery_window[1] - out
        clean = max(o.pickup_window[0], o.delivery_window[0] + o.service_time + o.min_use_time) + back
        if issue < clean:
            events.extend(((issue, o.count), (clean, -o.count)))
    needed, stock = 0, max(o.count for o in problem.orders)
    for _, delta in sorted(events):
        needed += delta
        stock = max(stock, needed)
    if stock >= problem.total or time.perf_counter() >= deadline:
        return
    proposal = problem.with_options(pool_max=stock)
    for state in consolidated_states(proposal):
        if time.perf_counter() >= deadline:
            return
        yield state
    yield from replenishment_states(proposal, deadline)


def _shared_van_returns(problem, deadline):
    """Allow a van to collect orders from multiple inbound truckloads."""
    f, p = problem.fleet, problem.operating_policy
    if (not problem.partial_collection or problem.pool_max < problem.total
            or (f.e1_volume_cap >= f.e2_volume_cap and f.e1_weight_cap >= f.e2_weight_cap)):
        return
    loads = _delivery_groups(problem, (), None)[0]
    sites = defaultdict(list)
    for site, orders in loads:
        sites[site].extend(orders)
    if len(sites) == len(loads):
        return
    state = State()
    for site, orders in sites.items():
        tours = _pack_customer_trips(problem, site, orders, p.cycle_start, deadline)
        if not tours or len(tours) > f.e2_per_sat_count*p.e2_max_trips_per_vehicle:
            return
        for i, tour in enumerate(tours):
            tour.vehicle = i % f.e2_per_sat_count
            state.routes['e2'].append(tour)
    # Each outbound load also fits on the return after the goods are removed.
    # The event scheduler enforces all supply and unloading dependencies.
    trucks = state.routes['e1']
    for kind in ('d', 'p'):
        for _, orders in loads:
            trucks.append(Route('e1', problem.depot, len(trucks) % f.e1_count,
                                [(o.id, kind) for o in orders]))
    yield state


def initial_states(problem, deadline=None):
    yield from _shared_van_returns(problem, deadline)
    yield from consolidated_states(problem)
    yield from replenishment_states(problem, deadline)
    if deadline is None or time.perf_counter() < deadline:
        yield from split_states(problem)


def split_states(problem):
    """Alternative dispatch spans, including split supply for tight pools."""
    p,f=problem.operating_policy,problem.fleet
    for span in (0,60,180,100000):
        for delivery_first in (False,True):
            state=State()
            for layer in ('e1','e2'):
                pending=[]
                for s in problem.satellites:
                    for kind in ('d','p'):
                        actions=sorted([(o.id,kind) for o in problem.orders if o.satellite==s],
                                       key=lambda a:priority(problem,layer,a))
                        chunk=[]
                        base=problem.depot if layer=='e1' else s
                        for a in actions:
                            proposed=Route(layer,base,0,chunk+[a])
                            close=not chunk or (span>0 and abs(priority(problem,layer,a)-priority(problem,layer,chunk[0]))<=p.ticks(span))
                            if chunk and (not close or not capacity_ok(problem,proposed) or not local_windows_ok(problem,proposed)):
                                pending.append(Route(layer,base,0,chunk));chunk=[]
                            chunk.append(a)
                        if chunk:pending.append(Route(layer,base,0,chunk))
                pending.sort(key=lambda r:((0 if r.actions[0][1]=='d' else 1) if delivery_first and layer=='e1' else 0,
                                           min(priority(problem,layer,a) for a in r.actions)))
                available=defaultdict(lambda:p.cycle_start);counts=defaultdict(int)
                for r in pending:
                    n=f.e1_count if layer=='e1' else f.e2_per_sat_count
                    cap=problem.e1_max_trips if layer=='e1' else p.e2_max_trips_per_vehicle
                    choices=[v for v in range(n) if counts[r.base,v]<cap] or list(range(n))
                    r.vehicle=min(choices,key=lambda v:(available[r.base,v],counts[r.base,v],v))
                    key=(r.base,r.vehicle);counts[key]+=1
                    t=max(available[key],min(priority(problem,layer,a) for a in r.actions))
                    # Used only to distribute initial jobs; evaluator rebuilds all actual times.
                    available[key]=t+p.ticks(route_distance(problem,r)/f.speed)+sum(problem.order_map[a[0]].service_time for a in r.actions)
                    state.routes[layer].append(r)
            yield state
