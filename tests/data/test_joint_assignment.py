"""Regressions for the paired small-instance study."""
import pytest

from experiments.joint_assignment.small import (
    check_native, compare, controlled, jobs, no_reissue_ledger, third_stop_bound,
)


def test_transport_tie_gives_sequential_policy_the_best_locked_choice():
    rows = [dict(case='example', assignment=key, mode='transport', cost=c, cap=3)
            for key, c in [('a', 2), ('b', 2), ('c', 3)]]
    rows += [dict(case='example', assignment=key, mode='total_cost', cost=c, cap=2, pool=2)
             for key, c in [('a', None), ('b', 5), ('c', 4)]]
    x = compare(rows, 2)
    assert x['transport_choices'] == 'a|b'
    assert x['sequential_choice'] == 'b' and x['joint_choices'] == 'c'
    assert x['saving'] == 1 and x['status'] == 'cost_gain'
    rows[-2]['cost'] = None
    assert compare(rows, 2)['status'] == 'feasibility_gain'
    assert compare(rows, 2)['saving'] is None
    rows[-1]['cost'] = None
    assert compare(rows, 2)['status'] == 'both_infeasible'


def test_no_reissue_ledger_holds_cleaned_returns_until_close():
    p = controlled()
    def trip(t, ids):
        return dict(loading_start=t, return_complete=t+10000,
                    events=[dict(kind=kind, order_ids=ids) for kind in ('d', 'p')])
    a, b, c = (o.id for o in p.orders)
    trips = [trip(25200, [a, b]), trip(41000, [c])]
    ledger = no_reissue_ledger(p, dict(e1_trips=trips))
    assert [(row['unused'], row['held']) for row in ledger] == [(1, 0), (1, 2), (0, 2), (0, 3)]
    with pytest.raises(ValueError):
        no_reissue_ledger(p, dict(e1_trips=trips[:1]))


def test_projection_keeps_all_customer_tasks_and_rejects_unproved_status():
    p = controlled()
    runs = list(jobs(p))
    assert len(runs) == 8*4
    for sites, fixed in runs:
        assert tuple(o.satellite for o in fixed.orders) == sites
        assert fixed.cost_profile.hash == p.cost_profile.hash and not fixed.restricted_trip_domain
        assert fixed.operating_policy == p.operating_policy
    r = dict(feasible=False, info=dict(status='NO_SOLUTION_FOUND', objective_mode='total_cost',
                                       pool_max=3, restricted_trip_domain=False))
    with pytest.raises(ValueError, match='Uncertified'):
        check_native(p, r)


def test_earliest_return_bound_excludes_slow_warehouse():
    p = controlled(b=2, gap=132)
    due = p.orders[-1].delivery_window[1]
    assert due - third_stop_bound(p, 'AAA') == -92
    assert due - third_stop_bound(p, 'BBB') == 105
    assert controlled(gap=130).orders[-1].delivery_window[1] - third_stop_bound(controlled(gap=130), 'BBA') == -24


def test_distance_bound_counts_separate_round_trips_and_coalesced_visits():
    from experiments.joint_assignment.bounds import floor
    from experiments.joint_assignment.common import BOX, K1, K2, WASH
    p = controlled()
    price = BOX + 3*WASH + sum(2*(K1*p.distance('D', 'B') + K2*p.distance('B', o.customer))
                              for o in p.orders)
    assert floor(p, 'BBB', 'total_cost', 1) == pytest.approx(price)
    assert floor(p, 'BBB', 'transport', 3) == pytest.approx(3.537647221)


def test_independent_policy_proof_rejects_unresolved_tie_and_false_native_bound():
    from experiments.joint_assignment.small import require_attainment, check_caps
    a, b = dict(assignment='A', cost=5, lower=5), dict(assignment='B', cost=8, lower=5)
    assert require_attainment([a, b]) == [a]
    with pytest.raises(ValueError, match='tie'):
        require_attainment([a, b], all_ties=True)
    with pytest.raises(ValueError, match='Cannot certify'):
        require_attainment([a, dict(b, lower=4)])
    rows = [dict(mode='total_cost', assignment='AAA', cap=cap, cost=x) for cap, x in enumerate([4, 5, 3], 1)]
    assert check_caps(rows, 'cost') == ['AAA']
