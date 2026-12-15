"""M5 stock-dependent truck and van relaxations in the original distance units.

These are continuous witnesses inside the same Gurobi model. No auxiliary
optimization, price assumptions or incumbent-dependent cutoff is needed.
See docs/model5_fleet_paths.md for the lift from any integer route plan.
"""
from collections import defaultdict
from itertools import combinations

from models.common.gurobi_disjunction import check_deadline
from .return_windows import service_window
from .stock_envelope import StockEnvelope
from .van_chains import add_chains, needs_clock
from .van_covers import add_cover_rows
from .van_segments import Boundary, add_fleet_rows, add_piece_rows
from .van_windows import add_window_rows
from .routing_bounds import Window, _clusters, _required_trips, _thresholds, _visits


def _components(problem):
    """Integrate the components of the distance threshold graph on each leg."""
    depot = problem.depot
    nodes = (depot, *problem.satellites)
    parts = {frozenset((s,)) for s in nodes}
    bottom = 0.
    edges = sorted((min(problem.distance(i, j), problem.distance(j, i)), i, j)
                   for i, j in combinations(nodes, 2))
    for length, i, j in edges:
        left = next(g for g in parts if i in g)
        right = next(g for g in parts if j in g)
        if left == right:
            continue
        if length > bottom:
            yield length-bottom, sorted(tuple(sorted(g)) for g in parts if depot not in g)
        parts.remove(left)
        parts.remove(right)
        parts.add(left | right)
        bottom = length


def _joint_visits(groups, parts, stock):
    """A missed visit consumes the same stock as a missed visit of another site."""
    qty = [[sum(o.count for o in group if o.satellite in component) for component in parts]
           for group in groups]
    hits = 2*sum(q > 0 for row in qty for q in row)
    for g, group in enumerate(groups):
        slack = stock - sum(o.count for o in group)
        # Missing last group's pickup and advancing next group's delivery
        # both tie up boxes here. The two sets of orders are disjoint.
        sizes = (qty[g-1] if g else []) + (qty[g+1] if g+1 < len(groups) else [])
        for size in sorted(q for q in sizes if q):
            slack -= size
            if slack < 0:
                break
            hits -= 1
    return hits


def _truck_curve(problem, envelope, lo, hi, deadline, groups):
    """For each threshold layer count mandatory inbound and outbound crossings."""
    orders = [Window(o.satellite, o.count, envelope['latest'][o.id],
                     envelope['satellite'][o.id], envelope['clean'][o.id]) for o in problem.orders]
    level = dict.fromkeys(range(lo, hi+1), 0.)
    base = {}
    for weight, parts in _components(problem):
        check_deadline(deadline)
        for component in parts:
            if component in base:
                continue
            if not any(r.site in component for r in orders):
                base[component] = dict.fromkeys(level, 0)
                continue
            table = _thresholds(orders, component)
            base[component] = {n: sum(_visits(table, n)) for n in level}
        for n in level:
            visits = sum(base[component][n] for component in parts)
            if groups:
                visits = max(visits, _joint_visits(groups, parts, n))
            level[n] += weight*visits
    return level


def _windows(problem, env):
    """Only use strictly separated task intervals with an occupancy witness."""
    groups, through = [], None
    for o in sorted(problem.orders, key=lambda o: (o.delivery_window[0], o.id)):
        if through is None or o.delivery_window[0] > through:
            groups.append([])
        groups[-1].append(o)
        end = max(o.delivery_window[1], o.pickup_window[1])
        through = max(through, end) if through is not None else end
    if len(groups) < 2:
        return []
    p = problem.operating_policy
    tick = p.cycle_start-1
    for group in groups:
        t = max(env['latest'][o.id] for o in group)
        if t <= tick:
            return []
        for o in group:
            s = o.satellite
            # Even an earlier empty on a van serving the first task here
            # cannot return and be cleaned by this group's load witness.
            back = (o.delivery_window[0] + o.service_time
                    + problem.travel_bounds['inward'][s][o.customer] + p.e2_return_unload_time
                    + problem.service(s) + problem.travel_bounds['outward'][s][problem.depot]
                    + p.depot_return_unload_time + p.cleaning_duration)
            if env['satellite'][o.id] <= t or back <= t:
                return []
        tick = t
    return groups


def _trips(orders, fleet):
    q = sum(o.count for o in orders)
    goods = sum(o.goods_weight for o in orders)
    back = max(1, _required_trips(q*fleet.container_volume, fleet.e2_volume_cap),
               _required_trips(q*fleet.container_weight, fleet.e2_weight_cap))
    send = max(back, _required_trips(goods+q*fleet.container_weight, fleet.e2_weight_cap))
    return send, back


def _pair_limit(problem, orders):
    # In a single segment all deliveries must precede the last delivery
    # deadline. Only the final delivery's wait can fall beyond that limit.
    front = min(o.delivery_window[0] for o in orders)
    back = max(min(o.delivery_window[1], o.pickup_window[1]-o.min_use_time-o.service_time)
               for o in orders)
    steps = []
    for o in orders:
        hop = min(problem.travel(o.customer, j.customer) for j in orders if j.id != o.id)
        steps.append(o.service_time + hop)
    budget = back-front-sum(steps)+max(steps)
    if budget < 0:
        return 0
    pairs = 1
    for cost in sorted(o.service_time+o.min_use_time for o in orders)[:-1]:
        budget -= cost
        if budget < 0:
            break
        pairs += 1
    return pairs


def _segment_rows(problem, model, orders, ids, degree, x, active, cache, deadline,
                  exemptions=None):
    """All tasks in one time cluster. Count contiguous pieces of their routes."""
    import gurobipy as gp

    items = [orders[i] for i in ids]
    internal = [(i, j) for i in ids for j in ids if i != j]
    pieces = gp.quicksum(degree[i] for i in ids) - gp.quicksum(x[a] for a in internal)
    # A degree-one order must have been served delivery -> pickup in
    # immediate succession. Its use time cannot serve other customers.
    paired = gp.quicksum(2*active-degree[i] for i in ids)
    add_window_rows(problem, model, items, ids, degree, x, active, pieces, paired, cache, deadline)
    # The first point of the window hull already includes the one-piece
    # delivery-span test. Its interpolation dominates a second pair-limit row.
    width = (max(o.pickup_window[1]+o.service_time for o in items)
             - min(o.delivery_window[0] for o in items))
    usage = gp.quicksum(2*orders[i].service_time*active +
                        orders[i].min_use_time*(2*active-degree[i]) for i in ids)
    usage += gp.quicksum(problem.travel(orders[i].customer, orders[j].customer)*x[i, j]
                         for i, j in internal)
    model.addConstr(usage <= width*pieces)
    room, slots = width, 0
    for duration in sorted(2*o.service_time+o.min_use_time for o in items):
        room -= duration
        if room < 0:
            break
        slots += 1
    # A pickup-only entry and a delivery-only exit require distinct
    # pieces. Neither can contain an adjacent delivery/pickup pair.
    mixed = pieces
    if exemptions is not None:
        mixed = pieces - gp.quicksum(exemptions[0][i]+exemptions[1][i] for i in ids)
        if len(ids) <= 4:
            for i in ids:
                model.addConstr(mixed >= 2*active-degree[i])
    if slots < len(ids):
        model.addConstr(paired <= slots*mixed)
    return pieces


def _transitions(problem, model, orders, rank, x, degree, inbound, outbound, active, clocks):
    """Charge impossible pickup-to-delivery arcs to split customer visits."""
    import gurobipy as gp

    used_in, used_out = defaultdict(list), defaultdict(list)
    for (i, j), arc in x.items():
        if rank[i] != rank[j] or i in clocks:
            continue
        a, b = orders[i], orders[j]
        ready = max(a.pickup_window[0], a.delivery_window[0]+a.service_time+a.min_use_time)
        due = min(b.delivery_window[1], b.pickup_window[1]-b.service_time-b.min_use_time)
        if ready + a.service_time + problem.travel(a.customer, b.customer) > due:
            # The arc either leaves a delivery or enters a pickup.
            # Each of these can only occur once at a split visit.
            from_delivery = model.addVar()
            model.addConstr(from_delivery <= arc)
            used_out[i].append(from_delivery)
            used_in[j].append(arc-from_delivery)
    pickup_only, delivery_only = {}, {}
    final = max(rank.values(), default=-1)
    for i in rank:
        enters = gp.quicksum(x[j, i] for j in rank if rank[j] < rank[i])
        leaves = gp.quicksum(x[i, j] for j in rank if rank[j] > rank[i])
        # Materialize these two nonnegative remainders once. Substituting
        # the local flow balance into every price row makes it much denser.
        pickup_only[i] = model.addVar() if rank[i] else 0
        delivery_only[i] = model.addVar() if rank[i] < final else 0
        model.addConstr(inbound[i]+pickup_only[i] == enters)
        model.addConstr(outbound[i]+delivery_only[i] == leaves)
        if i not in clocks:
            model.addConstr(pickup_only[i]+gp.quicksum(used_in[i]) <= degree[i]-active)
            model.addConstr(delivery_only[i]+gp.quicksum(used_out[i]) <= degree[i]-active)
    return pickup_only, delivery_only


def _window_clusters(problem, orders, radial):
    """Extra subsets in the lowest stock band, with bounded cut growth."""
    groups = set(_clusters(problem, orders))
    if radial and 4 <= len(orders) <= 10:
        site = orders[0].satellite
        nodes = [o.customer for o in orders]
        radius = [problem.distance(site, a)+problem.distance(a, site) for a in nodes]
        for i, a in enumerate(nodes):
            # Prefer neighbors that save a long return to the satellite.
            hops = [problem.distance(a, b)+problem.distance(b, a) for b in nodes]
            near = sorted(range(len(nodes)), key=lambda j: (i != j, hops[j]-radius[j]))
            for size in (3, 4):
                groups.add(tuple(sorted(near[:size])))
    return sorted(groups)


def _carry_rows(model, rank, g, ids, x, inbound, outbound, advance, delayed, slack):
    """Account for a pickup on a trip that skips an intermediate wave."""
    import gurobipy as gp

    following = [i for i in rank if rank[i] == g+1]
    # Entering deliveries either used a box early, carry a pickup
    # from before this wave or carry a pickup made in this wave.
    model.addConstr(gp.quicksum(inbound[j] for j in following)
                    <= advance[g]+delayed[g]+gp.quicksum(outbound[i] for i in ids))
    full = max((r for r in range(g) if slack[r] == 0), default=0)
    # A crossing from before the last full wave could neither carry
    # a delivery for g+1 nor a pickup still outstanding at that wave.
    if full:
        for j in following:
            model.addConstr(inbound[j] <= gp.quicksum(
                x[i, j] for i in rank if full <= rank[i] <= g))


def _site_projection(problem, model, site, groups, active, stock, deadline, cache=None,
                     *, radial=True, credited=None, stock_cap=None, envelope=None):
    """Project each van trip onto visits to orders in time-window order."""
    import gurobipy as gp

    if cache is None:
        cache = {}
    orders = [service_window(problem, o) for group in groups for o in group if o.satellite == site]
    index = {o.id: i for i, o in enumerate(orders)}
    rank = {index[o.id]: g for g, group in enumerate(groups) for o in group if o.id in index}
    nodes = range(len(orders))
    ng = len(groups)
    # Keep distinct orders even if they use the same customer address.
    direct = [(i, j) for i in nodes for j in nodes if i != j and rank[i] <= rank[j]]
    first, last, degree = (model.addVars(nodes) for _ in range(3))
    x = model.addVars(direct)
    inbound, outbound = model.addVars(nodes), model.addVars(nodes)
    advance, delayed = model.addVars(ng), model.addVars(ng)
    if envelope is not None:
        envelope.register(site, advance, delayed)
    if credited is not None:
        credited[site] = (advance, delayed)
    slack = [float('inf') if stock_cap is None else stock_cap-sum(o.count for o in group)
             for group in groups]
    for g in range(ng):
        stock[g] += advance[g] + delayed[g]
        if slack[g] <= 0:
            advance[g].UB = delayed[g].UB = 0
    for i in nodes:
        model.addConstr(degree[i] == first[i] + x.sum('*', i))
        model.addConstr(degree[i] == last[i] + x.sum(i, '*'))
        model.addConstr(degree[i] >= active)
        model.addConstr(degree[i] <= 2*active)
    # The minimum-stock overlay uses whole-wave prices in place of the
    # small arc clocks. Larger waves keep their original clock constraints.
    covers = (radial and envelope is not None and min(slack) == 0 and max(slack) <= 1)
    # The higher band can reuse wave prices without replacing its subset rows.
    share_prices = envelope is not None and not radial
    local_subsets = set()
    counts = [sum(rank[i] == g for i in nodes) for g in range(ng)]
    clocks = {i for i in nodes if needs_clock(counts[rank[i]], radial and not covers)}
    exemptions = _transitions(problem, model, orders, rank, x, degree, inbound, outbound,
                              active, clocks)
    for g in range(ng):
        check_deadline(deadline)
        ids = [i for i in nodes if rank[i] == g]
        if not ids:
            continue
        # A van entering from an earlier group and doing a delivery here
        # either carried that order from a prior delivery batch, or has
        # an earlier pickup which cannot be clean by this group's witness.
        if g and (slack[g-1] > 0 or slack[g] > 0):
            model.addConstr(gp.quicksum(inbound[i] for i in ids) <= advance[g-1]+delayed[g])
        else:
            for i in ids:
                inbound[i].UB = 0
        if g+1 < ng and slack[g+1] > 0:
            model.addConstr(gp.quicksum(outbound[i] for i in ids) <= delayed[g+1])
        else:
            for i in ids:
                outbound[i].UB = 0
        boundary = Boundary(*exemptions, g == 0, g == ng-1)
        local = [orders[i] for i in ids]
        if not covers or len(ids) > 7:
            add_chains(problem, model, local, ids, degree, x, first, last, inbound, outbound,
                       boundary, active, cache, deadline, lowest=radial)
        if covers or share_prices:
            add_cover_rows(problem, model, groups, slack, g, orders, ids, rank, degree, x,
                           first, last, inbound, outbound, boundary, active, deadline,
                           cache=cache, advance=advance, delayed=delayed, low=covers)
        if covers and g and g+1 < ng and slack[g] and slack[g+1]:
            _carry_rows(model, rank, g, ids, x, inbound, outbound, advance, delayed, slack)
        # With no local trip end, ALL pickups here are still outstanding
        # at the next witness. A crossing count alone would charge one box.
        q = sum(o.count for o in local)
        if g+1 < ng:
            late = delayed[g+1] if slack[g+1] >= q else 0
            model.addConstr(q*(active-gp.quicksum(last[i] for i in ids)) <= late)
        # Without a local start or earlier pickup on a through trip,
        # every delivery shares its batch with an earlier delivery.
        if g:
            early = advance[g-1] if slack[g-1] >= q else 0
            model.addConstr(q*(active-gp.quicksum(first[i] for i in ids)-delayed[g]) <= early)
        # Keep the whole group and tiny neighborhoods in priced waves.
        # The general entrance bound below still covers omitted subsets.
        priced = covers and 4 <= len(ids) <= 7
        for subset in _window_clusters(problem, local, radial and not priced):
            if priced and 4 <= len(subset) < len(ids):
                continue
            group = [ids[a] for a in subset]
            local_subsets.add(tuple(group))
            outside = sorted(set(ids)-set(group))
            send, back = _trips([orders[i] for i in group], problem.fleet)
            if len(group) > 1:
                pieces = _segment_rows(problem, model, orders, group, degree, x, active, cache, deadline,
                                       exemptions if radial else None)
                if not priced or len(group) <= 3:
                    add_piece_rows(problem, model, orders, group, outside, degree, x, active,
                                   pieces, boundary, cache, deadline)
            inc = gp.quicksum(x[j, i] for j in outside for i in group)
            out = gp.quicksum(x[i, j] for j in outside for i in group)
            model.addConstr(inc + gp.quicksum(first[i]+inbound[i] for i in group) >= send*active)
            model.addConstr(out + gp.quicksum(last[i]+outbound[i] for i in group) >= back*active)
            if envelope is not None:
                # Only local entrances and exits count here. The shared
                # thresholds cover the exceptions for through trips.
                envelope.add_endpoints(site, g, sum(orders[i].count for i in group),
                                       inc + gp.quicksum(first[i] for i in group),
                                       out + gp.quicksum(last[i] for i in group), not outside)
    for k, subset in enumerate(_clusters(problem, orders)):
        if k % 32 == 0:
            check_deadline(deadline)
        # A local entry already requires this many starts or inbound
        # crossings. The global count also credits all pickup-only entries.
        if subset in local_subsets:
            continue
        required, _ = _trips([orders[i] for i in subset], problem.fleet)
        # Internal degree minus internal arcs counts all entries.
        internal = gp.quicksum(x[j, i] for j in subset for i in subset if (j, i) in x)
        model.addConstr(gp.quicksum(degree[i] for i in subset)-internal >= required*active)
    add_fleet_rows(problem, model, orders, rank, first, degree, x, active)
    dist = gp.quicksum(problem.distance(site, o.customer)*first[i] +
                       problem.distance(o.customer, site)*last[i] for i, o in enumerate(orders))
    dist += gp.quicksum(problem.distance(orders[i].customer, orders[j].customer)*x[i, j]
                        for i, j in direct)
    return dist


def _stock_knots(curve, levels):
    """Keep the lower convex envelope only, within one stock band."""
    from fractions import Fraction

    # Compare slopes exactly for the stored input floats. A discarded point
    # must be on or above the chord joining its retained neighbors.
    cost = {n: Fraction(curve[n]) for n in levels}
    knots = []
    for n in levels:
        while len(knots) >= 2:
            a, b = knots[-2:]
            if (cost[b]-cost[a])*(n-b) < (cost[n]-cost[b])*(b-a):
                break
            knots.pop()
        knots.append(n)
    return knots


def _stock_bands(curve, groups, order_count):
    """Two perspectives, or just the truck envelope if no time split is safe."""
    levels = sorted(curve)
    if not groups:
        return [_stock_knots(curve, levels)]
    # A peak with exactly the minimum stock has no capacity to advance
    # deliveries or delay returns. Keep that face separate on large cases.
    peak = max(sum(o.count for o in group) for group in groups)
    split = 1 if order_count >= 50 and levels[0] == peak else 2
    return [_stock_knots(curve, band) for band in (levels[:split], levels[split:]) if band]


def _same_stock(problem, model, groups, active, tokens, credited, deadline=None, *, envelope=None):
    """Charge a skipped truck visit to the same occupied boxes as van crossings."""
    import gurobipy as gp

    distances = []
    counts = [sum(o.count for o in group) for group in groups]
    top = max(tokens)
    for width, parts in _components(problem):
        check_deadline(deadline)
        level = model.addVar()
        distances.append(width*level)
        model.addConstr(level >= gp.quicksum(_joint_visits(groups, parts, n)*w
                                             for n, w in tokens.items()))
        savings = []
        hits = 0
        for component in parts:
            for g, group in enumerate(groups):
                q = sum(o.count for o in group if o.satellite in component)
                if not q:
                    continue
                hits += 2
                # No new inbound trip requires all q deliveries to be early.
                # No timely outbound trip requires all q returns to be late.
                for witness, direction in ((g-1, 0), (g+1, 1)):
                    if not 0 <= witness < len(groups) or counts[witness]+q > top:
                        continue
                    if envelope is not None:
                        levels = envelope.truck_levels(group, component, witness, direction)
                        if len(levels) == 1:
                            savings.append(levels[0])
                            continue
                    credit = model.addVar()
                    if envelope is not None:
                        for marker in levels:
                            model.addConstr(credit <= marker)
                    savings.append(credit)
                    allowed = gp.quicksum(w for n, w in tokens.items() if n >= counts[witness]+q)
                    used = gp.quicksum(credited[s][direction][witness]
                                       for s in component if s in credited)
                    model.addConstr(credit <= allowed)
                    model.addConstr(credit*q <= used)
        model.addConstr(level >= active*hits-gp.quicksum(savings))
    return gp.quicksum(distances)


def _bands(problem, ctx, curve, groups, deadline):
    """Use one shared set of continuous weights for stock and both distances."""
    import gurobipy as gp

    model = ctx['variables'].model
    knots = _stock_bands(curve, groups, len(problem.orders))
    share = (len(knots) == 2 and 50 <= len(problem.orders) <= 100
             and len(groups) <= 8 and len(problem.satellites) <= 6 and len(curve) <= 129)
    if share:
        # Eligibility changes at integer thresholds even on a linear
        # portion of the truck curve. Keep all levels in the linked band.
        knots[1] = list(range(knots[1][0], knots[1][-1]+1))
    weights = model.addVars([n for band in knots for n in band], ub=1, name='transport_weight')
    model.addConstr(weights.sum() == 1)
    model.addConstr(ctx['pool'] >= gp.quicksum(n*w for n, w in weights.items()))
    truck = gp.quicksum(t['distance'] for t in ctx['e1'])
    model.addConstr(truck >= gp.quicksum(curve[n]*w for n, w in weights.items()),
                    name='truck_joint')
    if not groups:
        return []
    pieces, bands, cache = [], [], {}
    for index, band in enumerate(knots):
        credited = {} if share and index == 1 else None
        bands.append((band[0], band[-1]))
        active = model.addVar(ub=1, name=f'transport_band_{band[0]}')
        model.addConstr(active == gp.quicksum(weights[n] for n in band))
        size = gp.quicksum(n*weights[n] for n in band)
        stock = [sum(o.count for o in group)*active for group in groups]
        tokens = {n: weights[n] for n in band}
        # At most 128 boxes so that threshold tables stay small. The
        # previous aggregate formulation remains available outside this range.
        envelope = (StockEnvelope(problem, model, groups, active, tokens)
                    if share and problem.total <= 128 else None)
        for site in ctx['e2_paths']:
            pieces.append(_site_projection(
                problem, model, site, groups, active, stock, deadline, cache, radial=index == 0,
                credited=credited, stock_cap=band[-1], envelope=envelope))
        if envelope is not None:
            envelope.add_packing(deadline)
        if credited is not None:
            base = gp.quicksum(curve[n]*weights[n] for n in knots[0])
            linked = _same_stock(problem, model, groups, active, tokens, credited, deadline,
                                 envelope=envelope)
            model.addConstr(truck >= base + linked, name='truck_shared_stock')
        for expr in stock:
            model.addConstr(expr <= size)
    vans = gp.quicksum(d['distance'] for d in ctx['e2_paths'].values())
    model.addConstr(vans >= gp.quicksum(pieces), name='van_joint')
    return bands


def add_transport_bounds(problem, ctx, envelope, retained, deadline, requested):
    """Return enough information to distinguish requested and applied rows."""
    if requested is False:
        return {}
    lo = min(b['pool_lower_bound'] for _, b in retained.values())
    hi = max(lo, min(problem.total, problem.pool_max))
    groups = _windows(problem, envelope)
    if requested is None:
        loads = [sum(o.count for o in g) for g in groups]
        if (len(groups) < 3 or max(loads)-min(loads) > 1 or hi-lo > 128
                or len(problem.orders) > 100):
            return {}
    curve = _truck_curve(problem, envelope, lo, hi, deadline, groups)
    bands = _bands(problem, ctx, curve, groups, deadline)
    return dict(pool_floor=lo, truck_distance_at_floor=curve[lo], windows=len(groups), bands=bands)
