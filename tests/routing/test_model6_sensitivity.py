"""M6 sensitivity design, physical counterfactuals and matched aggregation."""
from time import perf_counter

import pytest

from experiments.joint_assignment.common import BOX, K1, K2, PROFILE
from experiments.joint_assignment.phase5 import scenario, paths
from experiments.joint_assignment.phase6 import CAPS, LEVELS, RATIOS, WASHES, caps, jobs, variant
from experiments.joint_assignment.phase6_analysis import balanced_panel, benefit, compare, panels
from experiments.joint_assignment.phase6_small import edge_cases
from experiments.joint_assignment.verify_phase6 import catalog_point, physical_plan, reprice
from models.routing.model_6.alns.supply import supply_seed


@pytest.mark.parametrize('size', [7, 20, 50])
def test_single_factor_overrides_leave_the_reference_unchanged(size):
    p = scenario(paths(size)[0])
    for level in LEVELS:
        q = variant(p, level)
        assert p.operating_policy.cleaning_duration == 900 and p.cost_profile.hash == PROFILE.hash
        assert p.distance_cost == {'e1': K1, 'e2': K2}
        assert q.total == p.total and q.objective_mode == 'total_cost' and q.free_assignment
        assert q.operating_policy.cleaning_duration == WASHES.get(level, 15)*60
        assert q.distance_cost['e2'] == K2
        assert q.distance_cost['e1'] == (K2*RATIOS[level] if level in RATIOS else K1)
        assert q.cost_profile.rates['container_pool_cost_per_period'] == BOX
        assert q.with_options(objective='transport').cost_profile.hash == q.cost_profile.hash
        if level != 'away':
            assert p.network is q.network and q.orders == p.orders
        else:
            assert set(p.satellites)-set(q.satellites) == {s for s in p.satellites if p.distance(p.depot, s)==0}
            assert all(q.distance(q.depot,s) > 0 for s in q.satellites)
            for o in q.orders:
                assert q.distance(o.satellite, o.customer) == min(q.distance(s, o.customer) for s in q.satellites)
            assert q.fleet.e2_per_sat_count == p.fleet.e2_per_sat_count
            for x in q.network.nodes:
                for y in q.network.nodes:
                    assert q.distance(x, y) == p.distance(x, y) and q.travel(x, y) == p.travel(x, y)


def test_cap_rounding_produces_distinct_cases_and_one_anchor_per_level():
    assert len(dict(jobs())) == 360
    for size in (7, 20, 50):
        caps_tested = [*CAPS, *caps(size, 'stock')]
        assert len({(size*k+99)//100 for k in caps_tested}) == len(caps_tested)
        assert set(caps_tested) == {x[1] for x in panels(size) if x[0]=='stock'}
        assert all(caps(size, k) == (60,) for k in (*RATIOS, *WASHES))


def test_frozen_times_recompute_pool_and_reject_a_missing_satellite():
    p = scenario(paths(7)[0])
    (assignment, r), _ = supply_seed(p, perf_counter()+5)
    plan = physical_plan(dict(r, assignment=assignment))
    assert 'container_pool_size' not in plan
    original = reprice(p, plan)
    longer = reprice(variant(p, 'wash30'), plan)
    assert original['pool'] == 2 and longer['pool'] == 4
    assert longer['cost']-original['cost'] == pytest.approx(2*BOX)
    assert reprice(variant(p, 'away'), plan) is None


def test_common_library_keeps_transport_ties_and_separates_no_match_from_zero_gain():
    p = scenario(paths(7)[0]).with_options(pool_max=5)
    a = dict(mapping='a', pool=6, km1=0, km2=10)
    b = dict(mapping='b', pool=5, km1=0, km2=11)
    outcome = catalog_point(p, 'case', 'stock', 60, [a, b])
    assert outcome['sequential'] is None and outcome['joint'] and outcome['saving_pct'] is None
    c = dict(mapping='c', pool=5, km1=0, km2=10)
    outcome = catalog_point(p, 'case', 'stock', 60, [a, b, c])
    assert outcome['first_maps'] == 2 and outcome['saving_pct'] == pytest.approx(0.)


def test_reference_pairing_distinguishes_a_site_removal_from_a_rate_change():
    def example(level, pct, cost):
        return dict(case='a', seed=42, level=level, cap_pct=pct, sequential=cost, joint=8,
                    saving=cost-8, sequential_map='A')
    rows = [example('stock', 100, 10), example('stock', 80, 12), example('stock', 60, 16),
            example('away', 80, 13), example('ratio1', 60, 8)]
    compare(rows)
    assert rows[3]['gain_change'] == 1 and rows[4]['gain_change'] == -8
    assert benefit(rows[:2]) == pytest.approx(100*6/22)
    rows[1]['sequential_map'] = 'B'
    with pytest.raises(ValueError, match='cap'):
        compare(rows)


def test_wash_and_rate_boundaries_are_derived_from_the_controlled_network():
    cases = {label: p for _, label, p, _ in edge_cases()}
    assert {label for label in cases if label.startswith('sec')} == {'sec808', 'sec809', 'sec1005', 'sec1006'}
    assert cases['crossing'].distance_cost['e1']/K2 == pytest.approx(2.325081144)


def test_wash_subsamples_keep_identical_pairs_across_levels_and_repeat():
    points = [('stock', 60), ('wash30', 60), ('repeat', 60)]
    rows = [dict(size=50, case='X', seed=seed, level=level, cap_pct=pct, saving=seed,
                 sequential=10, joint=10-seed, sequential_map='A', first_supply=1,
                 sequential_wall=6., joint_wall=6.)
            for seed in (1, 2, 3, 4) for level, pct in points]
    rows[1]['first_supply'] = 0
    rows[5]['sequential_map'] = 'B'
    rows[6]['joint_wall'] = 6.2
    rows.pop()
    panel = list(balanced_panel(rows, 'wash', points))
    expected = {'complete': 20, 'supply_evaluated': 25, 'unchanged_first': 20, 'within_100ms': 15}
    assert len(panel) == 3*len(expected)
    for r in panel:
        assert r['gain_pct'] == pytest.approx(expected[r['sample']])
        assert 'X_4' not in r['members']
        if r['sample'] == 'unchanged_first':
            assert r['members'] == 'X_1|X_3'
