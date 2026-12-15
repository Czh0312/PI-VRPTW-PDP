"""Independent checks of M5 time bounds and van start candidates."""
from itertools import permutations
from types import SimpleNamespace

import gurobipy as gp
import pytest

from models.routing.model_5.alns.wave_seeds import _simulate
from models.routing.model_5.exact.van_savings import _catalog, savings_tours
from models.routing.model_5.exact.van_windows import _ranks, _small_patterns, add_window_rows


def sample(n=3, due=10, finish=18, same_address=False):
    # Asymmetric hops, unequal service and use times. The first n nodes
    # represent customers. The last is the satellite.
    site = n
    times = [[0 if i == j else 1+(i*5+j*3) % 4 for j in range(n+1)] for i in range(n+1)]
    orders = [SimpleNamespace(id=i, satellite=site, customer=0 if same_address else i,
                              release_time=0, service_time=1+i % 2, min_use_time=2+i,
                              delivery_window=(0, due), pickup_window=(3+i, finish),
                              count=1, goods_weight=2) for i in range(n)]
    policy = SimpleNamespace(cycle_start=0, cycle_end=150, e1_load_time=0,
                             e2_dispatch_prep_time=0, e2_return_unload_time=2, e2_turnaround_time=1)
    fleet = SimpleNamespace(e2_weight_cap=12, e2_volume_cap=4, container_weight=1, container_volume=1)
    # Zero access time is a safe relaxation. Internal hops retain their direction.
    return SimpleNamespace(orders=orders, operating_policy=policy, fleet=fleet, depot='D',
                           travel_bounds={'outward': {'D': {site: 0}, site: [0]*n}},
                           service=lambda s: 0, travel=lambda a, b: times[a][b],
                           distance=lambda a, b: 1.25*times[a][b])


def schedules(p):
    """Independent event permutations with every possible set of piece breaks."""
    n = len(p.orders)
    for seq in permutations(range(2*n)):
        if any(seq.index(i) > seq.index(i+n) for i in range(n)):
            continue
        for cuts in range(1 << (2*n-1)):
            ready = {}
            now = mask = transit = 0
            for pos, event in enumerate(seq):
                order = p.orders[event % n]
                if pos and cuts & (1 << (pos-1)):
                    now = 0
                elif pos:
                    prev = p.orders[seq[pos-1] % n]
                    hop = p.travel(prev.customer, order.customer)
                    now += hop
                    transit += hop
                    if prev.id == order.id:
                        mask |= 1 << order.id
                if event < n:
                    lo, hi = order.delivery_window
                else:
                    lo, hi = order.pickup_window
                    now = max(now, ready[order.id])
                now = max(now, lo)
                if now > hi:
                    break
                now += order.service_time
                if event < n:
                    ready[order.id] = now+order.min_use_time
            else:
                yield cuts.bit_count()+1, mask, transit


@pytest.mark.parametrize('due,finish,same', [(10, 18, False), (5, 16, False), (3, 10, True),
                                             (18, 30, False), (0, 18, True)])
def test_time_rank_and_pattern_table_against_event_permutations(due, finish, same):
    p = sample(due=due, finish=finish, same_address=same)
    hull = _ranks(p, p.orders)
    table, seen = {}, set()
    for r, mask, travel in schedules(p):
        seen.add(r)
        assert r >= hull[0][0]
        for (a, u), (b, v) in zip(hull, hull[1:]):
            assert (b-a)*mask.bit_count() <= (b-a)*u + (v-u)*(r-a)
        if r == 1:
            table[mask] = min(table.get(mask, travel), travel)
    assert 3 in seen and 6 in seen
    assert _small_patterns(p, p.orders) == table


def test_window_equality_and_unfinished_search_are_distinct():
    p = sample(2, due=1, same_address=True)
    assert _small_patterns(p, p.orders)
    p.orders[1].delivery_window = (0, 0)
    assert _small_patterns(p, p.orders) == {}
    p = sample(5, due=60, finish=120)
    assert _small_patterns(p, p.orders, max_prefixes=20) is None
    assert _small_patterns(p, p.orders[:2], max_prefixes=2) is None


@pytest.mark.parametrize('active,pieces,feasible', [(1., 1, False), (1., 2, True),
                                                    (.25, 2, True), (0., 1, True)])
def test_impossible_single_piece_only_restricts_the_active_stock_band(active, pieces, feasible):
    p = sample(2, due=0, same_address=True)
    with gp.Model() as m:
        m.Params.OutputFlag = 0
        degree = m.addVars(2, lb=active, ub=active)
        x = m.addVars([(0, 1), (1, 0)], ub=0)
        runs = m.addVar(lb=active*pieces, ub=active*pieces)
        add_window_rows(p, m, p.orders, [0, 1], degree, x, active, runs,
                        4*active-degree.sum(), {}, None)
        m.optimize()
        assert m.Status == (gp.GRB.OPTIMAL if feasible else gp.GRB.INFEASIBLE)
        assert m.NumIntVars == 0


def test_cached_timing_profiles_match_the_physical_simulator():
    p = sample(4, due=30, finish=45)
    site = p.orders[0].satellite
    routes = _catalog(p, site, p.orders, float('inf'))
    assert {t.mask.bit_count() for t in routes} == {1, 2, 3, 4}
    for tour in routes:
        for r in (0, 5, tour.latest, tour.latest+1):
            result = _simulate(p, site, tour.visits, r)
            if r > tour.latest:
                assert result is None
            else:
                assert result == (tour.distance, max(tour.floor, r+tour.offset))
    assert _catalog(p, site, p.orders, 0) is None


def test_savings_start_respects_dispatch_capacity_and_return_target():
    p = sample(4, due=30, finish=45)
    site = p.orders[0].satellite
    p.fleet.e2_weight_cap = 6
    cache = {}
    for r in (0, 4, 8):
        tours = savings_tours(p, site, p.orders, r, 45, float('inf'), cache)
        for kind in ('d', 'p'):
            assert sorted(o.id for tour in tours for o, k in tour if k == kind) == list(range(4))
        assert all(len(tour) <= 4 and _simulate(p, site, tour, r)[1] <= 45 for tour in tours)
        assert len(tours) < 4
    assert len(cache) == 1
    assert savings_tours(p, site, p.orders, 0, 0, float('inf'), cache) == []
