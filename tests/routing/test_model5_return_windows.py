"""Independent checks of M5 service windows, first eligible cutoff and van returns."""
from copy import copy
from dataclasses import replace
from math import nextafter
from types import SimpleNamespace

import gurobipy as gp
import pytest

from models.routing.model_5.exact.fleet_paths import _weight_redundant
from models.routing.model_5.exact.return_windows import recovery_limit, service_window
from models.routing.model_5.exact.transport_bounds import _site_projection
from tests.routing.test_model5_fleet_paths import compare, forced_trips
from tests.routing.test_model5_stock_timing import assembled, two_loads
from tests.routing.test_model5_transport_bounds import separated


@pytest.mark.parametrize('limit,removable', [(17., True), (nextafter(17., 0.), False)])
def test_only_drop_weight_when_the_heaviest_possible_load_fits(limit, removable):
    fleet = SimpleNamespace(e2_weight_cap=limit, container_weight=2)
    items = [SimpleNamespace(goods_weight=w, count=1) for w in (5, 6, 7)]
    assert _weight_redundant(items, fleet, 2) is removable


def test_windows_include_release_use_and_final_cleaning_without_mutation():
    p = separated()
    raw = replace(p.orders[0], release_time=9, service_time=3, min_use_time=5,
                  delivery_window=(0, 132), pickup_window=(0, 132))
    tightened = service_window(p, raw)
    assert recovery_limit(p, raw.satellite) == 126
    assert tightened.delivery_window == (9, 115)
    assert tightened.pickup_window == (17, 123)
    assert raw.delivery_window == raw.pickup_window == (0, 132)
    impossible = replace(raw, release_time=120)
    assert service_window(p, impossible) is impossible


@pytest.mark.parametrize('endpoint', ['cutoff', 'truck'])
@pytest.mark.parametrize('slack', [-1, 0])
def test_first_recovery_deadline_also_holds_without_indicators(endpoint, slack):
    # Remove every indicator. The common ready clock still links a first
    # collection to both the cutoff and the actual E1 pickup at the site.
    full, meta = assembled(two_loads())
    with full:
        ctx = meta['blocks'][2]['context']
        v = ctx['variables']
        full.update()
        with full.relax() as lp:
            def var(x):
                return lp.getVarByName(x.VarName)

            lp.Params.OutputFlag = 0
            lp.Params.Seed = 42
            lp.Params.Threads = 1
            lp.addConstr(var(v.calendar['recovered']['o0', 'b1']) == 1)
            lp.addConstr(var(v.pickup_returns['o0']) == 15)
            truck = gp.quicksum(var(r['times'][i]) for r in ctx['e1'] if r['batch'].id == 'b1'
                                for i, node in enumerate(r['nodes']) if node['kind'] == 'p')
            when = truck if endpoint == 'truck' else var(ctx['cutoffs']['b1'])
            lp.addConstr(when <= 15+slack)
            lp.setObjective(0.)
            lp.optimize()
            assert lp.Status == (gp.GRB.INFEASIBLE if slack < 0 else gp.GRB.OPTIMAL)


@pytest.mark.parametrize('cap', [None, 3])
@pytest.mark.parametrize('active', [1., .4])
@pytest.mark.parametrize('delayed', [0, 1, 3])
def test_no_local_trip_end_charges_every_box(active, delayed, cap):
    p = copy(separated(n=2))
    a, b = p.orders
    groups = [[replace(a, count=3)], [b]]
    # Only the return leg from the first customer costs anything. A
    # fraction z of through trips saves z but carries 3*z unwashed boxes.
    p.distance = lambda i, j: float((i, j) == (a.customer, a.satellite))
    with gp.Model() as model:
        model.Params.OutputFlag = 0
        model.Params.Seed = 42
        model.Params.Threads = 1
        credit = {}
        km = _site_projection(p, model, a.satellite, groups, active,
                              [gp.LinExpr(), gp.LinExpr()], None, credited=credit, stock_cap=cap)
        model.addConstr(credit[a.satellite][1][1] <= delayed*active)
        model.setObjective(km)
        model.optimize()
        assert model.Status == gp.GRB.OPTIMAL
        # If the next wave needs one box out of a maximum of three,
        # there can be no complete crossing with all three pickups.
        expected = active if cap else active*(1-delayed/3)
        assert model.ObjVal == pytest.approx(expected)


@pytest.mark.parametrize('capacity', [1, 2])
def test_pickup_followed_by_delivery_reserves_both_boxes(capacity):
    p = forced_trips(limit=1)
    f = p.network.fleet
    f.e2_volume_cap = capacity
    assert _weight_redundant(p.orders, f, capacity)
    result = compare(p, feasible=capacity == 2)
    if capacity == 2:
        trip, = result['e2_trips']
        assert [e['kind'] for e in trip['events']] == ['d', 'p', 'd', 'p']
