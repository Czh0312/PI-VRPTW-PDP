"""Build linked truck loads and early pickups for small fixed assignments.

The truck path minimises distance for the proposed two sets of sites. It
is a proposal only. Vehicle clocks, whole orders, stock, washing and the
cost of the complete schedule are checked again by the regular decoder.
"""
from collections import defaultdict
from functools import lru_cache
from heapq import nsmallest
from itertools import combinations, islice
from time import perf_counter

from models.routing.model_6.alns.state import Route, State, capacity_ok
from . import acceptance_search, route_search
from .common import EPS
from .gap_search import Planner
from .strict_experiment import require
from .wash_schedule import retime

MAX_PLANS = 1024
KEEP = 24
MODES = ((False, False), (True, False), (False, True), (True, True))


def trips(q):
    """Directed shortest paths from the depot and back, cached for this call only."""
    d, depot = q.distance, q.depot
    site = {o.id: o.satellite for o in q.orders}

    @lru_cache(None)
    def path(others, x, back):
        if not others:
            return (d(x, depot) if back else d(depot, x)), (x,)

        def through(y):
            cost, stops = path(others-{y}, y, back)
            return cost+(d(x, y) if back else d(y, x)), stops+(x,)
        return min(through(y) for y in sorted(others))

    @lru_cache(None)
    def join(drops, returns):
        return min((u+d(x, y)+w, out, tail[::-1])
                   for x in sorted(drops) for u, out in [path(drops-{x}, x, False)]
                   for y in sorted(returns) for w, tail in [path(returns-{y}, y, True)])

    def truck(load, sweep):
        km, out, back = join(frozenset(map(site.get, load)), frozenset(map(site.get, sweep)))
        actions = [(i, k) for k, orders, stops in (('d', load, out), ('p', sweep, back))
                   for s in stops for i in sorted(orders) if site[i] == s]
        return km, Route('e1', depot, 0, actions)
    return truck


def sizes(q):
    cap = min(q.pool_max, int((q.fleet.e1_volume_cap+EPS)/q.fleet.container_volume))
    rest = q.total-cap
    if not rest:
        yield (cap,)
        return
    if 0 < rest <= cap:
        yield cap, rest
    # Send part of the last load later so the first truck can return early.
    for second in dict.fromkeys((round(.8*cap), round(.6*cap))):
        if 0 < rest-second <= second:
            yield cap, second, rest-second


def plans(q, sizes, stop):
    """Only choose from whole orders already supplied. Vary the boundary window by site."""
    def take(orders, amount, kind):
        if q.boxes(orders) == amount:
            yield orders
            return

        def due(i):
            o = q.order_map[i]
            return (o.delivery_window if kind == 'd' else o.pickup_window)[1]

        urgent = frozenset()
        for end in sorted(set(map(due, orders))):
            band = sorted(i for i in orders if due(i) == end)
            if q.boxes(band) < amount:
                urgent = urgent.union(band)
                amount -= q.boxes(band)
                continue
            seen = set()
            for n in range((amount+1)//2, min(amount, len(band))+1):
                if not q.multi_box and n != amount:
                    continue
                for subset in combinations(band, n):
                    if perf_counter() >= stop:
                        return
                    if q.boxes(subset) != amount:
                        continue
                    token = tuple(sorted((q.order_map[i].satellite, q.order_map[i].count) for i in subset))
                    if token not in seen:
                        seen.add(token)
                        yield urgent.union(subset)
            break

    def walk(rest, loads, pickups, left, available):
        if len(rest) == 1:
            yield loads+(left,), pickups+(left|available,)
            return
        for load in take(left, rest[0], 'd'):
            for sweep in take(available|load, rest[1], 'p'):
                yield from walk(rest[1:], loads+(load,), pickups+(sweep,), left-load, (available|load)-sweep)

    yield from walk(sizes, (), (), frozenset(o.id for o in q.orders), frozenset())


def search(q, stop, counts, limit, offer):
    require(not q.free_assignment and q.partial_collection and q.order_count <= 20
            and max(o.count for o in q.orders) <= 2, 'Small locked assignment')
    planner, menu, truck = Planner(q), acceptance_search.bounded_menu(q), trips(q)
    log = []

    def active():
        return counts['evaluated']+counts['plans'] < limit and perf_counter() < stop

    for shape in sizes(q):
        if not active():
            break
        ranked = []
        detail = dict(shape=list(shape), generated=0, tested=0, feasible=0, best=None)
        log.append(detail)
        for loads, picks in islice(plans(q, shape, stop), MAX_PLANS):
            if not active():
                break
            detail['generated'] += 1
            counts['plans'] += 1
            legs = [truck(a, b) for a, b in zip(loads, picks)]
            if all(capacity_ok(q, r) for _, r in legs):
                ranked.append((sum(km for km, _ in legs), [r for _, r in legs], loads, picks))
        for _, trucks, loads, picks in nsmallest(KEEP, ranked, key=lambda t: t[0]):
            if not active():
                break
            detail['tested'] += 1
            # A van pair must be available on the same supply and pickup trips.
            groups = {i: (a, b) for a, load in enumerate(loads)
                      for b, sweep in enumerate(picks) for i in load & sweep}

            def pick(site, ids):
                part = defaultdict(list)
                for i in ids:
                    part[groups[i]].append(i)
                return None, tuple(job for block in part.values() for job in menu(site, tuple(block))[1])

            for fast, within in MODES:
                if not active():
                    break
                vans = route_search.make_vans(planner, q, pick, within, fast, stop)
                if vans:
                    trial = retime(q, State(dict(e1=trucks, e2=vans)), limit-counts['plans'], stop, counts)
                    if trial:
                        detail['feasible'] += 1
                        if detail['best'] is None or trial['objective'] < detail['best']-EPS:
                            detail['best'] = trial['objective']
                            offer(trial['result'], 'turnover')
                        break
    return log, not active()
