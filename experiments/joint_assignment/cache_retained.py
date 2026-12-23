"""Per-solve memoization of repeated V10 van calculations in an isolated worker.

Only the experimental call sites are rebound. M6, both decoders, objective
evaluation, budget checks and the historical modules on disk stay unchanged.
The worker runs one solve at a time and drops every cache between jobs.
"""
from contextlib import ExitStack, contextmanager
from functools import cache
from threading import active_count, current_thread, main_thread
from time import perf_counter

from . import (acceptance_search, dispatch_v2, gap_search, repair_search, retained_search,
               route_search, van_queue, van_screen)
from .gap_panel import require


def van_value(original, p):
    """An E2 trip sees the given base, service sequence and optional ready time.

    Its length, loading and service times do not depend on the vehicle number
    or on which satellites supply *other* orders. E1 stops do depend on the map.
    """
    @cache
    def value(site, actions, args):
        return original(p, gap_search.Route('e2', site, 0, list(actions)), *args)

    def lookup(q, route, *args):
        if route.layer != 'e2':
            return original(q, route, *args)
        return value(route.base, tuple(route.actions), args)
    return lookup


def queue_type():
    class Queue(van_queue.Queue):
        # The same satellite can recur with a different truck handoff.
        options = {}
        moves = {}

        def choices(self, ids):
            ids = tuple(sorted(ids))
            if ids not in self.cache:
                key = (self.site, ids, max(self.ready[i] for i in ids), min(self.due[i] for i in ids))
                if key not in self.options:
                    self.options[key] = super().choices(ids)
                self.cache[ids] = self.options[key]
            return self.cache[ids]

        def alternatives(self, fleet, allow_pairs):
            # A re-pair can change the binding order in either window.
            windows = tuple((i, self.ready[i], self.due[i]) for row in fleet for trip in row
                            for i, kind in trip[1] if kind == 'd')
            key = self.site, fleet, allow_pairs, windows
            if key not in self.moves:
                self.moves[key] = super().alternatives(fleet, allow_pairs)
            return self.moves[key]

    return Queue


@contextmanager
def local_tables(p, start):
    """Scope substitutions to a dedicated single-threaded experimental process."""
    require(current_thread() is main_thread() and active_count() == 1, 'Use one V10 job per process')
    planner_type = gap_search.Planner
    require(retained_search.Planner is planner_type, 'Nested V10 caches')
    build = route_search._jobs

    @cache
    def jobs(site, ids):
        return tuple(build(p, site, [p.order_map[i] for i in ids]))

    def pair(q, site, orders):
        return jobs(site, tuple(o.id for o in orders))

    @cache
    def planner(q):
        obj = planner_type(q)
        # The two free-assignment passes share exactly the same problem and
        # deadline. LockedPlanner has a different menu and remains separate.
        obj.menu = cache(obj.menu)
        return obj

    with ExitStack() as stack:
        def bind(modules, name, fn):
            for module in modules:
                stack.callback(setattr, module, name, getattr(module, name))
                setattr(module, name, fn)

        bind((retained_search, repair_search), 'Planner', planner)
        # Both pairing routines take the base explicitly. Assignment changes
        # neither the travel matrix nor the weight and windows of an order.
        bind((route_search, gap_search, acceptance_search), '_jobs', pair)
        menu = acceptance_search.bounded_menu(p)
        bind((acceptance_search,), 'bounded_menu', lambda q: menu)
        bind((van_queue,), 'Queue', queue_type())
        bind((dispatch_v2, gap_search, van_screen), 'route_distance', van_value(dispatch_v2.route_distance, p))
        bind((dispatch_v2, gap_search), 'capacity_ok', van_value(dispatch_v2.capacity_ok, p))
        bind((dispatch_v2, gap_search, route_search), '_paired_trip_end', van_value(dispatch_v2._paired_trip_end, p))
        # Charge preparation to the same 5.4 s search clock as the unmodified
        # search. The outer wall measurement includes restoring the bindings.
        setup = perf_counter() - start
        bind((retained_search,), 'SECONDS', retained_search.SECONDS - setup)
        yield setup


def schedule(p):
    start = perf_counter()
    with local_tables(p, start) as setup:
        rec = retained_search.schedule(p)
    rec['wall'] = perf_counter() - start
    rec['table_seconds'] = setup
    return rec
