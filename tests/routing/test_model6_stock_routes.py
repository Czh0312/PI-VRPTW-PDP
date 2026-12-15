"""Tightened work bounds and clean-box reissues in the full Model 6 domain."""
from dataclasses import replace
from time import perf_counter

import pytest

from models.common.domain.instance import ProblemInstance
from models.common.domain.node import Customer, Depot, Satellite
from models.common.no_batch import NoBatchInstance, load_instance
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact import solve_exact
from models.routing.model_6.exact.paid_routes import local_network
from models.routing.model_6.exact.segments import _cost, _graph
from models.routing.model_6.exact.work_bounds import _ordered_cover, service_bound
from tests.routing.test_model6_no_batch import tiny
from tests.routing.test_model6_segment_network import _paths, _replay
from tools.configuration.loader import load_routing_case
from tools.data.build_jakarta import ROOT


def _two_sites(pool, fee, first, last, *, four=False):
    base = tiny(objective='total_cost', pool=pool, cycle_end=195)
    network = ProblemInstance(
        {'D': Depot('D', 0, 0), 'X': Satellite('X', 1, 0, 2), 'Y': Satellite('Y', 0, 2, 2),
         'A': Customer('A', 2, 0, 0, 1, (0, 195), (0, 195), 'X'),
         'B': Customer('B', 0, 3, 0, 1, (0, 195), (0, 195), 'Y')},
        dict(E1_vehicle_count=1, vehicles_per_satellite=1, E1_Qk=12, E1_Ck=6,
             E2_Qv=10, E2_Cv=2, container_weight=1, container_volume=1, speed=1))
    jobs = [('X', 'A', 12), ('Y', 'B', first), ('X', 'A', last)]
    if four:
        jobs.append(('Y', 'B', 123))
    orders = [replace(base.orders[0], id=str(i), satellite=s, customer=c,
                      delivery_window=(t, t+9), pickup_window=(129, 145) if not four and s == 'Y' else (t+6, t+22))
              for i, (s, c, t) in enumerate(jobs)]
    rates = dict(base.cost_profile.config, e1_work_cost_per_minute=.75, e2_work_cost_per_minute=.8,
                 e1_vehicle_cost_per_cycle=5, e2_vehicle_cost_per_cycle=3,
                 e1_trip_cost=fee, e2_trip_cost=.2, container_pool_cost_per_period=.1)
    return NoBatchInstance(network, orders, base.operating_policy, base.options, economic_config=rates)


@pytest.mark.parametrize('args', [(3, 0, 51, 106), (2, 0, 51, 106),
                                  (2, 1, 19, 79), (2, 20, 51, 106)])
def test_full_arc_optimum_validates_reissue_costs(args):
    p = _two_sites(*args)
    ref = solve_exact(p, seed=42, time_limit=10, milp_options={'segment_network': False})
    enhanced = solve_exact(p, seed=42, time_limit=10, milp_options={'segment_network': True})
    assert ref['info']['proven_optimal'] and enhanced['info']['proven_optimal']
    assert ref['info']['objective'] == pytest.approx(enhanced['info']['objective'])
    floor = enhanced['info']['work_bound']
    fixed = sum(p.cost_profile.constant_cost(p.total).values())
    assert floor['total'] + fixed <= ref['info']['objective'] + 1e-6
    assert floor['reuse_extra'] > 0
    assert enhanced['info']['reuse_total_floor'] == pytest.approx(floor['with_reuse'] + fixed)
    if p.pool_max < p.total:
        assert floor['total'] == floor['with_reuse']
    else:
        assert floor['total'] == min(floor['with_reuse'], floor['without_reuse'])
    assert enhanced['audit']['periodic_replay']['valid']


def test_cross_window_singles_do_not_subsidize_a_mixed_trip():
    # A long mixed trip costs 16. Separate single drops (4+4) are
    # cheaper than the waiting implicit in the double drop (30).
    p = tiny()
    prices = {1: 4., 2: 4., 4: 4., 8: 4., 5: 30., 7: 16.}
    assert _ordered_cover(prices, {7: 16.}, p.orders, perf_counter()+5) == pytest.approx(16.)


def test_one_van_prefix_time_and_surcharge():
    from models.routing.model_6.exact.return_span import _minimum_span, forced_span
    p = _two_sites(2, 0, 51, 106)
    job = p.orders[0]
    pair = [job, replace(job, id='extra')]
    end = perf_counter()+5
    # Prep 1, drive 1, drops at 2 and 3, pickups at 5 and 6,
    # then one minute of service, travel and unloading each.
    assert _minimum_span(p, 'X', pair, 1e3, end) == 9
    assert _minimum_span(p, 'X', pair, 0., end) == float('inf')
    info = physical_bounds(p)['orders']
    info['extra'] = info[job.id]
    fee = p.cost_profile.rates['e2_vehicle_cost_per_cycle']
    assert forced_span(p, 'X', pair, info, 2, 50, {'X': 1e3}, end, {}) == (fee, 9)
    # An additional potentially eligible order makes the prefix optional.
    other = replace(job, id='optional')
    info[other.id] = info[job.id]
    assert forced_span(p, 'X', pair+[other], info, 2, 50, {'X': 1e3}, end, {}) == (0., 0)


@pytest.mark.parametrize('trips', [2, 3])
def test_multiple_reissues_against_unmodified_arc_milp(trips):
    # Tiny fleets with either two or three truck trips. Both formulations
    # receive the same fleet. The two policies have different optima.
    p = _two_sites(2, 0, 17, 106, four=True).with_options(e1_max_trips_per_vehicle=trips)
    ref = solve_exact(p, seed=42, time_limit=10, milp_options={'segment_network': False})
    assert ref['info']['proven_optimal']
    enhanced = solve_exact(p, seed=42, time_limit=10, milp_options={'segment_network': True})
    assert enhanced['info']['proven_optimal']
    assert ref['info']['objective'] == pytest.approx(enhanced['info']['objective'])
    floor = enhanced['info']['work_bound']
    assert floor['separate_tours']
    fixed = sum(p.cost_profile.constant_cost(p.total).values())
    assert floor['with_reuse'] + fixed <= ref['info']['objective'] + 1e-6
    assert ref['audit']['periodic_replay']['valid']


@pytest.mark.parametrize('case', ['CS1_050', 'CS5_050'])
@pytest.mark.parametrize('cap', [50, 47, 46, 45, 44])
def test_retimed_columns_are_physical_and_charge_only_the_actual_peak(case, cap):
    config, fleet = load_routing_case(ROOT / 'large' / (case+'.csv'), model=6, use_pool_config=False)
    p = load_instance({**config, 'economic_config': str(ROOT / 'economic.json')}, fleet).with_options(pool_max=cap)
    patterns = {}
    floor = service_bound(p, physical_bounds(p), perf_counter()+10, patterns)
    assert set(patterns) == {o.satellite for o in p.orders}
    graph = local_network(p, perf_counter()+10, patterns)
    assert graph
    for path in _paths(graph):
        _replay(p, path)
        peak = path[-1][1][2]
        assert peak <= cap
        variable = sum(_cost(p, data, v[2]-u[2])[1] for u, v, data in path)
        branch = 'with_reuse' if peak < p.total else 'without_reuse'
        assert floor['total'] <= floor[branch] + 1e-6 <= variable + 2e-6
        if cap == 50:
            assert floor['with_reuse'] > variable
            continue
        first, second, last = [truck for _, _, seg in path for truck in seg.trucks]
        assert first['return_complete'] + p.operating_policy.cleaning_duration <= second['loading_start']
        assert last['loading_start'] >= second['return_complete'] + p.operating_policy.e1_turnaround_time
        assert sum(e['quantity'] for e in first['events'] if e['kind'] == 'p') == p.total-peak
        if cap == 45:
            counts = sorted(e['quantity'] for e in first['events'] if e['kind'] == 'p')
            assert counts == ([5] if case == 'CS1_050' else [2, 3])
            fixed = sum(p.cost_profile.constant_cost(p.total).values())
            assert (variable - floor['total']) / (variable + fixed) < .01
        if cap == 44:
            assert len([e for e in first['events'] if e['kind'] == 'p']) == 2


def test_insufficient_trips_or_stock_only_disables_extra_branch():
    p = _two_sites(2, 0, 51, 106)
    assert not local_network(p.with_options(e1_max_trips_per_vehicle=2), perf_counter()+5)
    assert not local_network(p.with_options(pool_max=1), perf_counter()+5)
    assert not local_network(p, 0)


@pytest.mark.parametrize('args', [(4, 0, 51, 106), (3, 0, 51, 106), (3, 1, 19, 79),
                                  (3, 20, 51, 106), (2, 0, 17, 106)])
def test_four_order_bounds_against_all_paths_in_both_auxiliary_graphs(args):
    p = _two_sites(*args, four=True)
    patterns = {}
    bound = service_bound(p, physical_bounds(p), perf_counter()+5, patterns)
    time_graph = _graph(p, perf_counter()+5)
    assert time_graph
    for graph in (time_graph, local_network(p, perf_counter()+5, patterns)):
        if not graph:
            continue
        for path in _paths(graph):
            _replay(p, path)
            price = sum(_cost(p, seg, v[2]-u[2])[1] for u, v, seg in path)
            branch = 'with_reuse' if path[-1][1][2] < p.total else 'without_reuse'
            assert bound['total'] <= bound[branch] + 1e-6
            assert bound[branch] <= price + 1e-6
