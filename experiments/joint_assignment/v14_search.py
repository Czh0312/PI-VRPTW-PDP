"""Protect independent M6 freight and the last timetable passes inside the V13 clock."""
from contextlib import contextmanager
from time import perf_counter
from types import FunctionType

from models.routing.model_6.alns import evaluator, release, state
from . import (acceptance_search, cache_retained, v13_reclaim as previous, v13_search as search,
               v12_search as base, wash_schedule)
from .common import EPS
from .gap_panel import require

# V13's prefix deadlines are unchanged. Only a final dispatch can spend the
# first half of the old export reserve. Every policy still leaves 150 ms.
EXPORT = .15
TAIL = search.MARGIN-EXPORT
original_budgets = search.budgets
original_guard = search.protected
original_solve = previous.parent_solve


def local_copy(fn, **names):
    """Give a model routine private lookups without writing to any model module."""
    return FunctionType(fn.__code__, dict(fn.__globals__, **names), fn.__name__, fn.__defaults__, fn.__closure__)


def screened(evaluate, distance, stats):
    """A release candidate only changes timing in improve_pool, never its mileage."""
    incumbent = float('inf')

    def visit(q, routes):
        nonlocal incumbent
        require(q.objective_mode == 'transport' and q.pool_max == q.total, 'Release bound outside freight')
        stats['release_checked'] += 1
        if incumbent < float('inf'):
            fare = sum(q.distance_cost[layer]*sum(distance(q, r) for r in trips)
                       for layer, trips in routes.routes.items())
            # Keep ties, including a different pool at identical mileage.
            if fare > incumbent+EPS:
                stats['release_pruned'] += 1
                return None
        value = evaluate(q, routes)
        if value and value['result']['feasible']:
            incumbent = min(incumbent, value['objective'])
        return value

    return visit


def van_builder(stats):
    """Replay an identical site visit from a fresh copy of its routes and vehicle clock."""
    saved = {}

    def build(q, draft, site, orders, ready, vehicles, mode):
        # A visit reads only this site's orders, handoff and incoming van fleet.
        key = site, tuple(o.id for o in orders), ready, tuple(vehicles), mode
        if key in saved:
            stats['site_hits'] += 1
            end, fleet, trips = saved[key]
            vehicles[:] = fleet
            draft.routes['e2'].extend(state.Route('e2', site, v, list(seq)) for v, seq in trips)
            return end
        start = len(draft.routes['e2'])
        end = release._vans(q, draft, site, orders, ready, vehicles, mode)
        trips = tuple((r.vehicle, tuple(r.actions)) for r in draft.routes['e2'][start:])
        saved[key] = end, tuple(vehicles), trips
        return end

    return build


@contextmanager
def acceleration(p, stats):
    """Local to one solve. Preserve full M6 decoding and independent periodic audits."""
    distance = cache_retained.van_value(state.route_distance, p)
    capacity = cache_retained.van_value(state.capacity_ok, p)
    groups = cache_retained.van_value(state.groups, p)
    decode = local_copy(evaluator.evaluate, groups=groups, capacity_ok=capacity)
    build = local_copy(release._build, _vans=van_builder(stats))
    streams = local_copy(release.release_states, _build=build)
    normal = local_copy(release.release_seed, release_states=streams, evaluate=decode)

    def generate(q, deadline):
        if q.objective_mode != 'transport' or not q.free_assignment or q.pool_max != q.total:
            return normal(q, deadline)
        visit = screened(decode, distance, stats)
        result, checked = local_copy(normal, evaluate=visit)(q, deadline)
        require(checked == stats['release_checked'], 'Missing release trial')
        return result, checked

    with search.bindings((base, 'release_seed', generate), (acceptance_search, '_build', build),
                         (search.v11_proposal, 'release_states', streams), (search.joint, 'release_states', streams),
                         (wash_schedule, 'capacity_ok', capacity), (wash_schedule, 'groups', groups),
                         (wash_schedule, 'evaluate', decode), (base, 'evaluate', decode)):
        yield


def budgets(end, n):
    return original_budgets(end-TAIL, n)


@contextmanager
def guarded(policy, events, end):
    """Hold the extension back until all seeds, assignments and locked jobs have run."""
    with original_guard(policy, events, end):
        dispatch = search.joint.dispatch
        propose = search.v11_proposal.proposal

        def prefix(q, stop, limit, prior=None):
            return dispatch(q, min(stop, end-TAIL), limit, prior)

        def proposal(q, stop, limit):
            return propose(q, min(stop, end-TAIL), limit)

        margin = EXPORT+TAIL+search.FINAL
        with search.bindings((search.joint, 'dispatch', prefix), (search.v11_proposal, 'proposal', proposal),
                             (search.van_dispatch, 'MARGIN', margin), (search.locked_repair, 'MARGIN', margin)):
            yield


def timed_freight(log):
    """Trace supply, layout enumeration and local search on the real paid clock."""
    freight = base.panel_search.freight

    def paid(p):
        begin = perf_counter()

        def measure(fn, name):
            def stage(*args, **kwargs):
                tick = perf_counter()
                result = fn(*args, **kwargs)
                log.append(dict(stage=name, start=tick-begin, end=perf_counter()-begin))
                return result
            return stage

        local = base.stable_search
        with search.bindings((base.phase5, 'supply_seed', measure(base.phase5.supply_seed, 'supply')),
                             (local, 'trajectory', measure(local.trajectory, 'trajectory')),
                             (local, 'van_search', measure(local.van_search, 'vans'))):
            return freight(p)

    return paid


def solve(p, policy):
    parent = base.local_search
    stages = []

    @contextmanager
    def tables(q, start, stats):
        with parent(q, start, stats), acceleration(q, stats):
            with search.bindings((base.panel_search, 'freight', timed_freight(stages))):
                yield

    with search.bindings((base, 'local_search', tables), (search, 'MARGIN', EXPORT),
                         (search, 'protected', guarded), (search, 'budgets', budgets)):
        raw = original_solve(p, policy)
    raw['paid_trace'] = stages
    return raw
