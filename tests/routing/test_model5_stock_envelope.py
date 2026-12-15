"""Independent checks of M5's continuous, stock-weighted transport bounds."""
from itertools import product
from types import SimpleNamespace

import gurobipy as gp
import pytest

from models.routing.model_5.exact.stock_envelope import StockEnvelope
from models.routing.model_5.exact.transport_bounds import _same_stock


def example(capacity=3):
    fleet = SimpleNamespace(container_volume=1, e2_volume_cap=capacity,
                            container_weight=0, e2_weight_cap=100)
    groups = [[SimpleNamespace(satellite=site, count=q)] for site, q in
              [('A', 4), ('A', 4), ('B', 4)]]
    problem = SimpleNamespace(total=12, fleet=fleet, depot='D', satellites=('A', 'B'),
                              distance=lambda i, j: 0 if i == j else 1)
    return problem, groups


def make_envelope(m, p, groups, scale, weights):
    m.Params.OutputFlag = 0
    m.Params.Threads = 1
    m.Params.Seed = 42
    m.Params.FeasibilityTol = 1e-8
    table = StockEnvelope(p, m, groups, scale, weights)
    credits = {}
    for site in p.satellites:
        credits[site] = (m.addVars(len(groups)), m.addVars(len(groups)))
        table.register(site, *credits[site])
    for g, load in enumerate(table.loads):
        m.addConstr(gp.quicksum(a[g]+b[g] for a, b in credits.values())
                    <= sum((n-load)*w for n, w in weights.items()))
    table.add_packing(None)
    return table, credits


@pytest.mark.parametrize('scale', [0., .4, 1.])
@pytest.mark.parametrize('threshold,top,expected', [(2, 7, .5), (3, 9, .5), (4, 11, .5)])
def test_early_and_late_cannot_spend_the_same_spare_boxes(scale, threshold, top, expected):
    # The middle wave needs four boxes. Five boxes allow neither claim.
    # The other pool can pay for either one but never for both.
    p, groups = example()
    with gp.Model() as m:
        table, _ = make_envelope(m, p, groups, scale, {5: scale/2, top: scale/2})
        a = table.levels['A', 1, 1]
        b = table.levels['B', 1, 0]
        m.setObjective(a[threshold]+b[threshold], gp.GRB.MAXIMIZE)
        m.optimize()
        assert m.NumIntVars == 0 and m.Status == gp.GRB.OPTIMAL
        assert m.ObjVal == pytest.approx(scale*expected)


@pytest.mark.parametrize('scale', [.4, 1.])
def test_tail_cannot_borrow_units_from_the_small_pool(scale):
    # At 5 boxes there is no spare beyond the first. At 8 boxes a
    # single claim of four can use three positions beyond the first.
    p, groups = example()
    with gp.Model() as m:
        table, _ = make_envelope(m, p, groups, scale, {5: scale/2, 8: scale/2})
        m.setObjective(gp.quicksum(z for (_, g, _), row in table.levels.items() if g == 1
                                   for k, z in row.items() if k > 1), gp.GRB.MAXIMIZE)
        m.optimize()
        assert m.Status == gp.GRB.OPTIMAL
        assert m.ObjVal == pytest.approx(1.5*scale)


@pytest.mark.parametrize('scale', [.25, 1.])
def test_every_split_of_four_spare_boxes_has_an_integer_witness(scale):
    # Independently vary the delayed pickups of A, the early deliveries
    # of B and older delayed returns of A. Capacity is three boxes.
    p, groups = example()
    with gp.Model() as m:
        for late, early, prior in product(range(5), range(5), range(3)):
            if late+early > 4:
                continue
            table, credits = make_envelope(m, p, groups, scale, {8: scale})
            counts = {('A', 1, 1): late, ('B', 1, 0): early, ('A', 2, 1): prior}
            for (site, g, side), row in table.levels.items():
                n = counts.get((site, g, side), 0)
                m.addConstr(credits[site][side][g] == n*scale)
                for j, z in row.items():
                    m.addConstr(z == (scale if j <= n else 0.))
            # A local pickup end is needed for each group of <=3
            # non-delayed boxes. A van entering from before may do a
            # delivery without a local start if carrying older pickups.
            table.add_endpoints('A', 0, 4, 2*scale, ((4-late+2)//3)*scale, True)
            table.add_endpoints('B', 2, 4, ((4-early+2)//3)*scale, 2*scale, True)
        m.optimize()
        assert m.Status == gp.GRB.OPTIMAL and m.NumIntVars == 0


@pytest.mark.parametrize('scale', [.5, 1.])
def test_prior_pickup_can_pay_for_an_entering_van(scale):
    p, groups = example()
    with gp.Model() as m:
        table, credits = make_envelope(m, p, groups, scale, {5: scale})
        m.addConstr(credits['A'][1][1] == scale)
        m.addConstr(credits['A'][0][0] == 0)
        starts = m.addVar()
        table.add_endpoints('A', 1, 4, starts, 2*scale, True)
        m.setObjective(starts)
        m.optimize()
        assert m.Status == gp.GRB.OPTIMAL
        assert m.ObjVal == pytest.approx(scale)


@pytest.mark.parametrize('split,expected', [((4, 0), 6.), ((2, 2), 5.)])
def test_one_visit_needs_every_affected_sites_threshold(split, expected):
    p, groups = example()
    groups[0] = [SimpleNamespace(satellite=s, count=2) for s in p.satellites]
    p.distance = lambda i, j: 0 if 'D' not in (i, j) else 1
    with gp.Model() as m:
        table, credits = make_envelope(m, p, groups, 1., {8: 1.})
        # The two sites form one distance component. Claiming all four
        # boxes at A cannot remove the need to visit B for its two.
        for s, (advance, delayed) in credits.items():
            m.addConstr(advance.sum() == 0)
            m.addConstr(delayed[1] == split[p.satellites.index(s)])
            m.addConstr(delayed[2] == 0)
        truck = _same_stock(p, m, groups, 1., {8: 1.}, credits, envelope=table)
        m.setObjective(truck)
        m.optimize()
        assert m.Status == gp.GRB.OPTIMAL
        assert m.ObjVal == pytest.approx(expected)
