"""Packaging break-even points and independent paper-delivery certificates."""
import pytest

from experiments.joint_assignment.common import BOX, EPS, WASH, problems, replay
from experiments.joint_assignment.phase7 import SEEDS, SIZES, jobs, limits, paths, pool, tight_caps, tight_jobs
from experiments.joint_assignment.phase7_analysis import (
    BUY, PAPER, Plan, cheapest, days, life_check, metrics, price_grid, rent_limit, summarize,
)
from experiments.joint_assignment.phase7_paper import busy_span, paper_reference
from experiments.joint_assignment.phase7_waves import search
from experiments.joint_assignment.verify_phase7 import check_cases
from models.common.no_batch.audit import audit_solution
from models.common.no_batch.bounds import physical_bounds
from models.routing.model_6.exact.free_bounds import site_floors


def test_unique_cap_and_one_delivery_run_per_packaging_rule():
    assert len(dict(jobs())) == 285 and len(dict(tight_jobs())) == 360
    for q in SIZES:
        pct = [*limits(q), *tight_caps(q)]
        assert len(set(pool(q, k) for k in pct)) == len(pct)
        assert {pool(q, k) for k in pct} == {pool(q, k) for k in (100, 90, 80, 70, 60, 50, 45, 40, 35, 30, 25)}
        paper = [key for key, (f, seed, m, k) in jobs() if m in (1, 2) and f in paths(q)]
        assert len(paper) == 2*5*len(SEEDS)


@pytest.mark.parametrize('q, boxes, delta', [(7, 3, 1.2), (20, 10, 65.), (50, 25, 140.)])
def test_price_rent_and_wash_equalities(q, boxes, delta):
    ref = Plan('paper', 5., 4., 0)
    use = Plan('cycle', 5.+delta, 4., boxes)
    a = metrics(q, [ref], [use])
    assert a['paper_star'] == pytest.approx(WASH + (delta+boxes*BOX)/q)
    assert ref.transport+a['paper_star']*q == pytest.approx(use.cost(q))
    assert a['per_order'] == pytest.approx(PAPER-a['paper_star'])
    assert a['turns'] == pytest.approx(q/boxes)
    if a['rent_star'] is None:
        assert a['life_periods'] is None and rent_limit([[use]], q, a['paper']) is None
    else:
        assert use.cost(q, a['rent_star']) == pytest.approx(a['paper'])
        life = a['life_periods']
        assert use.cost(q, BUY/life) <= a['paper'] + EPS
        if life > 1:
            assert use.cost(q, BUY/(life-1)) > a['paper']
    if a['wash_star'] is not None:
        assert use.transport+boxes*BOX+q*a['wash_star'] == pytest.approx(a['paper'])


def test_pool_is_a_cap_and_rent_may_change_selected_plan():
    paper = Plan('paper', 0, 0, 0)
    full = Plan('one load', 0, 0, 10)
    small = Plan('return', 4, 0, 2)
    plans = [full, small]
    assert cheapest(plans, 10) == full
    result = summarize(10, 10, [(paper, plans, 1)])
    assert result['paper_star'] == pytest.approx(BOX+WASH)
    assert result['life_periods'] == 5 and result['reselect_life'] == 2
    assert result['reselect_rent'] == pytest.approx((10*(PAPER-WASH)-4)/2)
    limited = summarize(10, 8, [(paper, [small], 1)])
    assert limited['boxes'] == 2
    assert limited['reselect_life'] == 2
    with pytest.raises(ValueError, match='Cap'):
        summarize(10, 8, [(paper, plans, 1)])


def test_uncovered_hubs_do_not_get_a_free_schedule_or_an_aggregate():
    ref = Plan('paper', 1, 1, 0)
    inputs = [(ref, [Plan('ok', 1, 1, 3)], 2.), (ref, [], 2.)]
    row = summarize(7, 4, inputs)
    assert row['found'] == 1 and row['no_route'] == 1 and row['cheaper'] == 1
    assert row.get('paper_star') is None and row.get('saving_pct') is None
    assert all(r['saving_per_hub'] is None and r['no_route'] == 1 for r in price_grid({}, 7, inputs))


def test_life_threshold_is_for_the_combined_bill():
    p = Plan('paper', 0., 0., 0)
    a = life_check(7, [(2, p, [Plan('X', 2., 0., 2)]), (3, p, [Plan('Y', 1., 0., 3)])])
    assert a['one_day_excess_lower'] > 0
    assert a['certified'] and a['periods_found'] == 2 and a['cost_at_found'] < a['paper_sum']
    assert days(7) == 2 and days(0.) is None


@pytest.mark.parametrize('q', [7, 20, 50])
def test_certified_paper_witness_and_van_occupancy(q):
    ps = problems(paths(q)[1])
    check_cases(ps)
    free = ps[6].with_options(free_assignment=True, pool_max=q)
    floors = site_floors(free, physical_bounds(free))
    for model in (1, 2):
        p = ps[model]
        r = paper_reference(p, floors)
        audit = replay(p, r['schedule'])
        assert audit['objective'] - PAPER*q == pytest.approx(r['transport_lower'], abs=EPS)
        assert r['schedule']['container_pool_size'] == 0
        by_id = {o.id: i for i, o in enumerate(p.orders)}
        for t in r['schedule']['e2_trips']:
            ids = tuple(by_id[e['order_id']] for e in t['events'])
            start, end = busy_span(p, t['satellite_id'], ids)
            assert start >= t['departure']-p.operating_policy.e2_dispatch_prep_time
            assert end <= t['return_complete']+p.operating_policy.e2_turnaround_time


def test_narrow_pool_witness_replays_under_the_actual_cap():
    p = problems(paths(7)[0])[6].with_options(free_assignment=True)
    r = search(p, False)[2]
    audit = audit_solution(p.with_options(pool_max=2), r)
    assert audit['valid'] and audit['periodic_replay']['valid']
    assert audit['minimum_pool_for_schedule'] == 2
    assert not audit_solution(p.with_options(pool_max=1), r)['valid']
