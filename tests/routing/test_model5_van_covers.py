"""Independent checks of M5's full-wave timing and one-box crossover bounds."""
from dataclasses import replace
from itertools import permutations, product

import gurobipy as gp
import numpy as np
import pytest

from models.routing.model_5.exact.van_covers import (
    _EndFees, _cross_prices, _outer_row, _single_pickups, _supports, _timed_labels, add_cover_rows)
from models.routing.model_5.exact.transport_bounds import _carry_rows
from models.routing.model_5.exact.van_chains import _split_blocks
from models.routing.model_5.exact.van_segments import Boundary
from tests.routing.test_model5_van_segments import replay
from tests.routing.test_model5_van_windows import sample
from tests.routing.test_productive_batches import productive_fixture


@pytest.mark.parametrize('same', [False, True])
def test_clocks_retain_every_short_feasible_walk(same):
    p = sample(3, due=11, finish=16, same_address=same)
    paid, free, approach, back = _timed_labels(p, p.orders, None)
    for n in range(1, 7):
        for path in permutations(range(6), n):
            km = replay(p, path)
            if km is None:
                continue
            mask = sum(1 << j for j in path)
            source, target = path[0] % 3, path[-1] % 3
            assert free[mask, path[-1]] <= km+1e-7
            assert paid[mask, path[-1]] <= km+approach[source]+1e-7
            assert back[target] == p.distance(p.orders[target].customer, 3)


def walks(p):
    """List local pieces by direct event replay, independently of the price tables."""
    tasks = range(2*len(p.orders))
    for n in range(1, len(tasks)+1):
        for path in permutations(tasks, n):
            km = replay(p, path)
            if km is not None:
                yield path, km


def partitions(p):
    full = frozenset(range(2*len(p.orders)))
    options = list(walks(p))

    def visit(todo):
        if not todo:
            yield ()
            return
        for path, km in options:
            if min(todo) in path and todo.issuperset(path):
                for rest in visit(todo.difference(path)):
                    yield ((path, km),)+rest
    yield from visit(full)


@pytest.mark.parametrize('first,last', list(product([False, True], repeat=2)))
def test_open_ends_and_one_box_supports_for_every_partition(first, last):
    p = sample(3, due=10, finish=16)
    crossing = _EndFees(np.array([6., 1., 4.]), np.array([.5, 8., 2.]))
    covers = list(_supports(p, p.orders, Boundary({}, {}, first, last), True, None, crossing))
    assert sum(isinstance(c[0], _EndFees) for c in covers) == 3
    for pieces in partitions(p):
        # Open either, both or neither boundary when the piece permits it.
        for expose_in, expose_out in product([False, True], repeat=2):
            opens, cost = 0, 0.
            entries, exits = [], []
            for path, km in pieces:
                left = expose_in and not first and min(path) >= 3
                right = expose_out and not last and max(path) < 3
                if left:
                    entries.append(path[0] % 3)
                if right:
                    exits.append(path[-1] % 3)
                opens += left+right
                cost += km + (0 if left else p.distance(3, path[0] % 3))
                cost += 0 if right else p.distance(path[-1] % 3, 3)
            for fee, base, through, alone in covers:
                if isinstance(fee, _EndFees):
                    adjusted = cost + sum(fee.enter[i] for i in entries)
                    adjusted += sum(fee.leave[i] for i in exits)
                else:
                    adjusted = cost + opens*fee
                assert adjusted >= base-1e-7
                for path, _ in pieces:
                    pickups = [k-3 for k in path if k >= 3]
                    if len(pickups) != 1:
                        continue
                    i = path[-1] % 3
                    assert adjusted >= base+through[i]-1e-7
                    if len(path) == 1 and (first or not expose_in):
                        assert adjusted >= base+alone[i]-1e-7


def test_carrying_a_pickup_can_end_at_another_customers_delivery():
    p = sample(4, same_address=True)
    p.fleet.e2_weight_cap = p.fleet.e2_volume_cap = 100
    p.distance = p.travel = lambda a, b: 5 if a != b else 0
    for i, o in enumerate(p.orders):
        o.delivery_window = (12, 14) if i == 1 else (5, 5)
        o.pickup_window = (20, 20) if i == 1 else (12, 12)
    # D0 P0 D1 leaves with box 0 at customer 1. In the other two
    # pieces P1 is performed after P2, and D3 is followed by P3.
    paths = [(0, 4, 1), (2, 6, 5), (3, 7)]
    assert [replay(p, path) for path in paths] == [0., 0., 0.]
    prices = list(_supports(p, p.orders, Boundary({}, {}, True, False), True, None))
    assert len(prices) == 4
    for _, base, through, _ in prices:
        assert base+through[1] == pytest.approx(30.)


@pytest.mark.parametrize('scale', [.4, 1.])
@pytest.mark.parametrize('case,valid', [
    ('equal', True), ('early', False), ('multibox', False), ('no_start', False),
    ('no_outbound', False), ('paired', False), ('wrong_arc', False),
    ('empty', True), ('another_slot', True),
])
def test_mixed_crossing_requires_a_single_pickup_at_the_trip_start(scale, case, valid):
    p = productive_fixture(5, orders=3)
    policy = p.operating_policy
    # Zero road and site service times. The other order can release its
    # clean box at the earliest instant consistent with a pickup at 10.
    ready = (10+policy.e2_return_unload_time+policy.depot_return_unload_time
             + policy.cleaning_duration+policy.e1_load_time+policy.e2_dispatch_prep_time)
    due = ready-int(case == 'early')
    a, b, c = p.orders
    orders = [replace(a, delivery_window=(5, 7), pickup_window=(10, 10)),
              replace(b, delivery_window=(5, 7), pickup_window=(10, due),
                      count=2 if case == 'multibox' else 1),
              replace(c, delivery_window=(90, 95), pickup_window=(98, 105))]
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        m.Params.Threads = 1
        m.Params.Seed = 42

        def fixed(v):
            return m.addVar(lb=v*scale, ub=v*scale)

        first = {0: fixed(0), 1: fixed(case not in ('no_start', 'another_slot'))}
        degree = {0: fixed(1), 1: fixed(1 if case == 'paired' else 2)}
        arcs = {(0, 2): fixed(case == 'wrong_arc'), (1, 2): fixed(case != 'wrong_arc')}
        incoming = {2: fixed(case != 'empty')}
        outgoing = {0: fixed(0), 1: fixed(case not in ('no_outbound', 'empty'))}
        slack = [0, 2 if case == 'another_slot' else 1]
        _single_pickups(p, m, [orders[:2], orders[2:]], slack, 0, [0, 1], [2],
                        orders, first, degree, arcs, incoming, outgoing, scale)
        m.optimize()
        assert m.NumIntVars == 0
        assert m.Status == (gp.GRB.OPTIMAL if valid else gp.GRB.INFEASIBLE)


@pytest.mark.parametrize('scale', [.4, 1.])
@pytest.mark.parametrize('case,valid', [
    ('single', True), ('multibox', False), ('paired', False), ('wrong_arc', False),
    ('no_start', False), ('two_pickups', True), ('earlier_delivery', True),
    ('in_only', True), ('out_only', True), ('none', True),
])
def test_joint_stock_charge_for_both_sides_of_a_crossing(scale, case, valid):
    p = productive_fixture(5, orders=4)
    orders = list(p.orders)
    if case == 'multibox':
        orders[0] = replace(orders[0], count=2)
    groups = [orders[:2], orders[2:3], orders[3:]]
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        m.Params.Threads = 1
        m.Params.Seed = 42

        def fixed(v):
            return m.addVar(lb=v*scale, ub=v*scale)

        may_start = case not in ('no_start', 'two_pickups', 'earlier_delivery')
        first = {0: fixed(may_start), 1: fixed(1)}
        degree = {0: fixed(1 if case == 'paired' else 2), 1: fixed(2)}
        incoming = {2: fixed(case not in ('out_only', 'none'))}
        outgoing = {0: fixed(case not in ('in_only', 'none')), 1: fixed(0)}
        # For wrong_arc the only crossing to wave 1 leaves order 1, which
        # has no outbound pickup. Order 0 instead skips this wave.
        x = {(0, 2): fixed(case != 'wrong_arc'), (1, 2): fixed(case == 'wrong_arc'),
             (0, 3): fixed(case == 'wrong_arc')}
        earlier = {0: fixed(case == 'earlier_delivery')}
        later = {1: fixed(2 if case == 'two_pickups' else 1)}
        _single_pickups(p, m, groups, [2, 2, 2], 0, [0, 1], [2], orders,
                        first, degree, x, incoming, outgoing, scale, earlier, later)
        m.optimize()
        assert m.NumIntVars == 0
        assert m.Status == (gp.GRB.OPTIMAL if valid else gp.GRB.INFEASIBLE)


def test_stock_bands_reuse_only_numeric_coefficients(monkeypatch):
    from models.routing.model_5.exact import van_covers

    p = sample(4)
    orders = p.orders
    ids = list(range(4))
    rank = dict.fromkeys(ids, 0)
    zeros = dict.fromkeys(ids, 0.)
    cache, calls = {}, []
    original = van_covers._timed_labels

    def track(*args):
        calls.append(True)
        return original(*args)

    monkeypatch.setattr(van_covers, '_timed_labels', track)
    for scale in (1., .3):
        with gp.Model() as m:
            m.Params.OutputFlag = 0
            m.Params.Threads = 1
            m.Params.Seed = 42
            degree = {i: m.addVar(lb=scale, ub=scale) for i in ids}
            x = {(i, j): 0. for i in ids for j in ids if i != j}
            add_cover_rows(p, m, [orders], [0], 0, orders, ids, rank, degree, x,
                           degree, degree, zeros, zeros, Boundary(zeros, zeros, True, True),
                           scale, None, cache=cache)
            m.optimize()
            assert m.Status == gp.GRB.OPTIMAL
    assert len(calls) == 1


@pytest.mark.parametrize('scale', [0., .25, 1.])
def test_one_window_with_a_loaded_crossover_keeps_a_real_walk(scale):
    p = productive_fixture(5, orders=5)
    # Order 0 is delivered by one trip. A later trip with next-wave
    # deliveries on board starts by picking up 0. The other three
    # orders are each delivered and collected on a closed round trip.
    orders = [replace(o, delivery_window=(4, 7), pickup_window=(10, 40))
              for o in p.orders[:4]]
    orders.append(replace(p.orders[4], delivery_window=(90, 95), pickup_window=(98, 105)))
    ids = list(range(4))
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        m.Params.Threads = 1
        m.Params.Seed = 42

        def fixed(n):
            return m.addVar(lb=n*scale, ub=n*scale)

        degree = {i: fixed(1+(i == 0)) for i in ids}
        first = {i: fixed(1+(i == 0)) for i in ids}
        last = {i: fixed(1) for i in ids}
        rank = {i: int(i == 4) for i in range(5)}
        x = {(i, j): fixed((i, j) == (0, 4)) for i in ids for j in rank if i != j}
        inward = {i: fixed(i == 4) for i in rank}
        outward = {i: fixed(i == 0) for i in rank}
        zeros = dict.fromkeys(ids, 0.)
        add_cover_rows(p, m, [orders[:4], orders[4:]], [0, 1], 0, orders, ids, rank, degree, x,
                       first, last, inward, outward, Boundary(zeros, zeros, True, False), scale, None)
        m.optimize()
        assert m.Status == gp.GRB.OPTIMAL
        assert m.NumIntVars == 0


def test_directed_prices_consider_even_nonadjacent_waves():
    p = sample(5)
    rank = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4}
    p.distance = lambda a, b: 10*a + 6-b
    fees = _cross_prices(p, p.orders, rank, 2, [p.orders[2]])
    assert fees.enter.tolist() == [p.distance(0, 2)]
    assert fees.leave.tolist() == [p.distance(2, 4)]


@pytest.mark.parametrize('scale', [.25, 1.])
@pytest.mark.parametrize('origin,full,advance,delayed,outgoing,valid', [
    (0, True, 0, 1, 0, False),   # Skipping a full wave.
    (0, False, 0, 1, 0, True),   # A carried box can survive a non-full wave.
    (1, True, 0, 1, 0, True),    # Starting at the full wave is allowed.
    (2, True, 1, 0, 0, True),    # An earlier delivery on this trip.
    (2, True, 0, 0, 1, True),    # A pickup made in the preceding wave.
    (2, True, 0, 0, 0, False),   # The next witness alone cannot explain it.
])
def test_skipped_wave_requires_a_real_source(scale, origin, full, advance, delayed,
                                            outgoing, valid):
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        m.Params.Threads = 1
        m.Params.Seed = 42

        def fixed(q):
            return m.addVar(lb=q*scale, ub=q*scale)

        x = {(i, 3): fixed(i == origin) for i in range(3)}
        _carry_rows(m, dict(enumerate(range(4))), 2, [2], x, {3: fixed(1)},
                    {2: fixed(outgoing)}, {2: fixed(advance)}, {2: fixed(delayed)},
                    [0, int(not full), 1, 1])
        m.optimize()
        assert m.NumIntVars == 0
        assert m.Status == (gp.GRB.OPTIMAL if valid else gp.GRB.INFEASIBLE)


def test_eight_order_mask_pairs_are_streamed_in_complete_bounded_blocks():
    total = 0
    for target, left, right in _split_blocks(8):
        assert left.size <= 1 << 18
        assert np.all((left | right) == target[:, None])
        assert np.all((left & right) == 0)
        assert np.all(right & (target & -target)[:, None])
        assert np.all(np.diff(left, axis=1) > 0)
        total += left.size
    assert total == (3**16-1)//2


@pytest.mark.parametrize('scale,cycle', [(0., False), (.3, False), (1., False), (1., True)])
def test_terminal_neighborhood_requires_real_legs(scale, cycle):
    p = sample(9, same_address=True)
    p.distance = p.travel = lambda a, b: 5 if a != b else 0
    for o in p.orders:
        o.delivery_window, o.pickup_window = (5, 5), (20, 20)
    ids = list(range(9))
    # Each selected delivery needs its own piece. All eight full return
    # trips are legal. Replacing two by a disconnected cycle saves two
    # pairs of artificial legs but violates the new bound.
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        m.Params.Threads = 1
        m.Params.Seed = 42
        degree = {i: m.addVar(lb=scale, ub=scale) for i in ids}
        x = {(i, j): scale*int(cycle and {i, j} == {2, 3})
             for i in ids for j in ids if i != j}
        zeros = dict.fromkeys(ids, 0.)
        _outer_row(p, m, p.orders, ids, degree, x, Boundary(zeros, zeros, False, True),
                   scale, None)
        m.optimize()
        assert m.NumIntVars == 0 and m.NumConstrs == 1
        assert m.Status == (gp.GRB.INFEASIBLE if cycle else gp.GRB.OPTIMAL)
